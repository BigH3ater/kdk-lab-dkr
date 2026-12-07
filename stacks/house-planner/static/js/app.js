// house-planner frontend: state, API, top bar, palette, edit panel, shopping.
import { Plan2D, fmt } from "./plan2d.js";

const $ = s => document.querySelector(s);
const $$ = s => [...document.querySelectorAll(s)];
// Item ids only need to be unique within a layout; crypto avoids a CodeQL flag.
const uid = () => Array.from(crypto.getRandomValues(new Uint8Array(6)), b => b.toString(16).padStart(2, "0")).join("");
const money = n => "$" + Math.round(n || 0).toLocaleString();
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

async function api(method, path, body) {
  const r = await fetch(path, {
    method, headers: body ? { "Content-Type": "application/json" } : {},
    body: body ? JSON.stringify(body) : undefined, credentials: "same-origin",
  });
  let data = null;
  try { data = await r.json(); } catch { /* empty */ }
  if (!r.ok) { const e = new Error(data?.error || `HTTP ${r.status}`); e.status = r.status; e.data = data; throw e; }
  return data;
}

class App {
  constructor() {
    this.plan = null; this.catalog = []; this.layouts = []; this.layout = null;
    this.viewId = localStorage.getItem("hp.view") || null;
    this.selected = null; this.undoStack = []; this.redoStack = [];
    this.dirty = false; this.saving = false; this.conflict = null; this.saveTimer = null;
    this.tab = "plan"; this.v3d = null;
  }

  // ---- accessors used by Plan2D / View3D --------------------------------
  view() { return this.plan.views.find(v => v.id === this.viewId) || this.plan.views[0]; }
  items() { return this.layout?.items || []; }
  itemByUid(u) { return this.items().find(i => i.uid === u); }
  selectedItem() { return this.selected ? this.itemByUid(this.selected) : null; }
  snapshot() { return JSON.stringify(this.items()); }

  async start() {
    try {
      const [me, plan, cat] = await Promise.all([api("GET", "/api/me"), api("GET", "/api/plan"), api("GET", "/api/catalog")]);
      this.me = me; this.plan = plan; this.catalog = cat.items;
      // Field ranges come from the api (app.py LIMITS), so client and server agree.
      this.limits = cat.limits || {}; this.textLimits = cat.text_limits || {};
    } catch (e) {
      document.body.classList.add("fatal");
      this.banner(`Cannot load: ${esc(e.message)}`, []);
      return;
    }
    if (!this.plan.views?.length)
      this.plan.views = [{ id: "all", label: "All", levels: Object.keys(this.plan.levels) }];
    if (!this.plan.views.some(v => v.id === this.viewId)) this.viewId = this.plan.views[0].id;
    $("#me").textContent = this.me.name;
    $("#me").title = this.me.user;
    this.p2d = new Plan2D($("#plan"), this);
    this.bindUI();
    this.renderViews();
    this.renderPalette();
    await this.loadLayouts();
    this.p2d.drawBase(); this.p2d.fit(); this.p2d.drawItems();
    this.renderShop();
    document.body.classList.add("ready");
  }

  // ---- layouts ----------------------------------------------------------
  async loadLayouts(selectId) {
    this.layouts = (await api("GET", "/api/layouts")).layouts;
    if (!this.layouts.length) {
      const l = await api("POST", "/api/layouts", { name: "Option A", items: [] });
      this.layouts = [l];
    }
    const want = selectId || localStorage.getItem("hp.layout");
    const id = this.layouts.some(l => l.id === want) ? want : this.layouts[0].id;
    await this.openLayout(id);
  }

  async openLayout(id) {
    this.layout = await api("GET", `/api/layouts/${id}`);
    localStorage.setItem("hp.layout", id);
    this.selected = null; this.undoStack = []; this.redoStack = [];
    this.dirty = false; this.conflict = null; this.hideBanner();
    this.renderLayoutSelect(); this.setSave("Saved");
    this.refresh();
  }

  renderLayoutSelect() {
    $("#layout-select").innerHTML = this.layouts.map(l =>
      `<option value="${esc(l.id)}"${l.id === this.layout?.id ? " selected" : ""}>${esc(l.id === this.layout?.id ? this.layout.name : l.name)}</option>`).join("");
  }

  renderViews() {
    $("#view-select").innerHTML = this.plan.views.map(v =>
      `<option value="${esc(v.id)}"${v.id === this.viewId ? " selected" : ""}>${esc(v.label || v.id)}</option>`).join("");
  }

  setView(id) {
    this.viewId = id; localStorage.setItem("hp.view", id);
    this.selected = null;
    this.p2d.drawBase(); this.p2d.fit(); this.p2d.drawItems();
    this.renderEdit();
    if (this.v3d) {
      this.v3d.hiddenLevels = new Set(Object.keys(this.plan.levels).filter(l => !this.view().levels.includes(l)));
      this.renderLevelToggles(); this.v3d.applyLevelVisibility();
      this.v3d.setMode(this.v3d.mode);
    }
  }

  // ---- edits, undo, autosave -------------------------------------------
  commit(before) {
    if (before !== undefined && before !== this.snapshot()) {
      this.undoStack.push(before); this.redoStack = [];
      if (this.undoStack.length > 200) this.undoStack.shift();
    }
    this.changed();
  }

  // Clamp a numeric field to the api's range (app.py LIMITS).
  clamp(k, v) {
    const r = this.limits[k];
    return r ? Math.min(r[1], Math.max(r[0], v)) : v;
  }

  changed() {
    this.dirty = true;
    this.refresh();
    if (this.conflict) return;   // after a 409/404 nothing autosaves until the user picks
    this.setSave("Unsaved");
    clearTimeout(this.saveTimer);
    this.saveTimer = setTimeout(() => this.save(), 2000);
  }

  undo() { this.swap(this.undoStack, this.redoStack); }
  redo() { this.swap(this.redoStack, this.undoStack); }
  swap(from, to) {
    if (!from.length) return;
    to.push(this.snapshot());
    this.layout.items = JSON.parse(from.pop());
    if (!this.itemByUid(this.selected)) this.selected = null;
    this.changed();
  }

  // explicit = Save button / Ctrl+S (always a new revision); the 2 s timer sends
  // autosave: true, which the api folds into the person's last autosave revision.
  async save(explicit = false) {
    clearTimeout(this.saveTimer);
    if (!this.dirty || this.conflict) return;
    if (this.saving) { this.saveTimer = setTimeout(() => this.save(explicit), 500); return; }
    this.saving = true; this.setSave("Saving…");
    const sent = this.snapshot();
    try {
      const r = await api("PUT", `/api/layouts/${this.layout.id}`,
        { version: this.layout.version, name: this.layout.name, items: this.layout.items, autosave: !explicit });
      this.layout.version = r.version;
      if (this.saveError) { this.saveError = null; this.hideBanner(); }
      this.dirty = this.snapshot() !== sent;
      this.setSave(this.dirty ? "Unsaved" : "Saved");
      if (this.dirty) this.saveTimer = setTimeout(() => this.save(), 2000);
    } catch (e) {
      if (e.status === 409) this.onConflict(e.data);
      else if (e.status === 404) this.onGone();
      else if (e.status >= 400 && e.status < 500) {
        // The api refused the data (validation): retrying the same body cannot
        // work, so stop and say why. The next edit tries again.
        this.saveError = e.message;
        this.setSave("Not saved");
        this.banner(`Not saved: ${esc(e.message)}. Fix the value and it saves again.`,
          [["Dismiss", () => this.hideBanner()]]);
      } else { this.setSave("Save failed, retrying"); this.saveTimer = setTimeout(() => this.save(explicit), 10000); }
    } finally { this.saving = false; }
  }

  onGone() {
    this.conflict = { gone: true };
    this.setSave("Not saved");
    this.banner(`“${esc(this.layout.name)}” was deleted (maybe by the other person). Your changes are not saved.`, [
      ["Save mine as a copy", () => this.saveAsCopy()],
      ["Open another layout", () => this.loadLayouts()],
    ]);
  }

  onConflict(d) {
    this.conflict = d;
    this.setSave("Not saved");
    const who = d?.updated_name || d?.updated_by || "Someone";
    this.banner(`${esc(who)} saved a newer version of “${esc(this.layout.name)}”. Your changes are not saved.`, [
      ["Reload theirs", () => this.openLayout(this.layout.id)],
      ["Save mine as a copy", () => this.saveAsCopy()],
    ]);
  }

  async saveAsCopy() {
    const l = await api("POST", "/api/layouts", { name: `${this.layout.name} (my copy)`, items: this.layout.items });
    await this.loadLayouts(l.id);
  }

  setSave(t) { const s = $("#save-state"); s.textContent = t; s.dataset.state = t; }

  banner(html, actions) {
    const b = $("#banner");
    b.innerHTML = `<span>${html}</span>`;
    for (const [label, fn] of actions) {
      const btn = document.createElement("button"); btn.textContent = label; btn.onclick = fn; b.appendChild(btn);
    }
    b.hidden = false;
  }
  hideBanner() { $("#banner").hidden = true; }

  // ---- items ------------------------------------------------------------
  addFromCatalog(c) {
    const before = this.snapshot();
    const [x, y] = this.p2d.centre();
    const level = this.p2d.levelAt([x, y]) || this.view().levels[0];
    const it = {
      uid: uid(), catalog_key: c.key, name: c.name, shape: c.shape || "box", level,
      x: +x.toFixed(1), y: +y.toFixed(1), rot_deg: 0, w: c.w, d: c.d, h: c.h, z: c.z || 0,
      clearance: c.clearance || 0, params: { ...(c.params || {}) }, color: c.color || "#9a8f80",
      price: c.price || 0, url: c.url || "", status: c.status || "considering", note: "",
    };
    this.layout.items.push(it);
    this.selected = it.uid;
    this.commit(before);
    this.closeSheet("palette");
  }

  select(u) { this.selected = u; this.p2d.drawItems(); this.renderEdit(); }

  rotate(deg) {
    const it = this.selectedItem(); if (!it) return;
    const before = this.snapshot();
    it.rot_deg = (((Math.round((it.rot_deg + deg) / 15) * 15) % 360) + 360) % 360;
    this.commit(before);
  }

  duplicate() {
    const it = this.selectedItem(); if (!it) return;
    const before = this.snapshot();
    const c = { ...structuredClone(it), uid: uid(), x: it.x + 12, y: it.y - 12 };
    this.layout.items.push(c); this.selected = c.uid;
    this.commit(before);
  }

  remove() {
    const it = this.selectedItem(); if (!it) return;
    const before = this.snapshot();
    this.layout.items = this.items().filter(i => i.uid !== it.uid);
    this.selected = null;
    this.commit(before);
  }

  nudge(dx, dy) {
    const it = this.selectedItem(); if (!it) return;
    const before = this.snapshot();
    it.x += dx; it.y += dy;
    this.commit(before);
  }

  refresh() {
    this.p2d?.drawItems();
    this.renderEdit();
    this.renderShop();
    if (this.v3d) this.v3d.buildFurniture();
    $("#undo-btn").disabled = !this.undoStack.length;
    $("#redo-btn").disabled = !this.redoStack.length;
  }

  // ---- panels -----------------------------------------------------------
  renderPalette() {
    const q = $("#search").value.trim().toLowerCase();
    const groups = {};
    for (const c of this.catalog) {
      if (q && !`${c.name} ${c.category}`.toLowerCase().includes(q)) continue;
      (groups[c.category || "Other"] ||= []).push(c);
    }
    $("#palette-list").innerHTML = Object.entries(groups).map(([cat, list]) =>
      `<details open><summary>${esc(cat)}</summary>${list.map(c =>
        `<button class="pal" data-key="${esc(c.key)}"><span class="sw" style="background:${esc(c.color)}"></span>` +
        `<span class="nm">${esc(c.name)}</span><span class="sz">${fmt(c.w)} × ${fmt(c.d)}</span></button>`).join("")}</details>`).join("")
      || `<p class="muted">Nothing matches.</p>`;
  }

  renderEdit() {
    const it = this.selectedItem(), ed = $("#edit");
    if (!it) { ed.hidden = true; return; }
    ed.hidden = false;
    $("#edit-title").textContent = `${it.name} · ${fmt(it.w)} × ${fmt(it.d)}`;
    const f = $("#edit-form");
    for (const k of ["name", "w", "d", "h", "z", "rot_deg", "color", "price", "status", "url", "note"]) {
      const inp = f.elements[k];
      if (document.activeElement === inp) continue;
      inp.value = it[k] ?? "";
    }
  }

  onEditChange(e) {
    const it = this.selectedItem(); if (!it) return;
    const k = e.target.name, before = this.snapshot();
    let v = e.target.value;
    if (["w", "d", "h", "z", "rot_deg", "price"].includes(k)) {
      v = parseFloat(v);
      if (!isFinite(v)) { this.renderEdit(); return; }
      v = k === "rot_deg" ? ((v % 360) + 360) % 360 : this.clamp(k, v);
      e.target.value = v;   // show the clamped value
    }
    if (k === "url") {
      v = v.trim();
      if (v && !/^https?:\/\//.test(v)) { this.renderEdit(); return; }
    }
    if (typeof v === "string" && this.textLimits[k]) v = v.slice(0, this.textLimits[k]);
    it[k] = v;
    this.commit(before);
  }

  roomOf(it) {
    let best = null, bd = Infinity;
    for (const r of this.plan.rooms) {
      if (r.level !== it.level) continue;
      const d = Math.hypot(r.at[0] - it.x, r.at[1] - it.y);
      if (d < bd) { bd = d; best = r.name; }
    }
    return best || it.level;
  }

  renderShop() {
    if (!this.layout) return;
    const items = this.items(), sel = $("#shop-room"), room = sel.value;
    const rooms = [...new Set(items.map(i => this.roomOf(i)))].sort();
    sel.innerHTML = `<option value="">All rooms</option>` + rooms.map(r => `<option${r === room ? " selected" : ""}>${esc(r)}</option>`).join("");
    const rows = items.filter(i => !room || this.roomOf(i) === room);
    const tot = s => rows.filter(i => i.status === s).reduce((a, i) => a + (+i.price || 0), 0);
    $("#shop-totals").innerHTML = `<div><b>${money(tot("considering"))}</b><span>considering</span></div>` +
      `<div><b>${money(tot("bought"))}</b><span>bought</span></div><div><b>${rows.length}</b><span>items</span></div>`;
    $("#shop-table tbody").innerHTML = rows.map(i => `<tr data-uid="${esc(i.uid)}"><td>${esc(i.name)}</td><td>${esc(this.roomOf(i))}</td>` +
      `<td><span class="st st-${esc(i.status)}">${esc(i.status)}</span></td><td class="num">${i.price ? money(i.price) : ""}</td>` +
      `<td>${i.url ? `<a href="${esc(i.url)}" target="_blank" rel="noopener noreferrer">open</a>` : ""}</td></tr>`).join("")
      || `<tr><td colspan="5" class="muted">No furniture in this layout yet.</td></tr>`;
  }

  openSheet(id) { $("#" + id).classList.add("open"); }
  closeSheet(id) { $("#" + id).classList.remove("open"); if (id === "edit") this.select(null); }

  setTab(t) {
    this.tab = t;
    $$(".tabs button").forEach(b => b.classList.toggle("on", b.dataset.tab === t));
    $("#plan-pane").classList.toggle("on", t === "plan");
    $("#pane-3d").classList.toggle("on", t === "3d");
    $("#shop-pane").classList.toggle("on", t === "shop");
    document.body.dataset.tab = t;
    if (t === "3d") this.ensure3D(); else this.v3d?.show(false);
    if (t === "plan") requestAnimationFrame(() => this.p2d.applyVB());
  }

  async ensure3D() {
    if (!this.v3d) {
      $("#gl-wrap").innerHTML = `<p class="muted pad">Loading 3D…</p>`;
      try {
        const { View3D } = await import("./view3d.js");
        $("#gl-wrap").innerHTML = "";
        this.v3d = new View3D($("#gl-wrap"), this);
      } catch (e) {
        $("#gl-wrap").innerHTML = `<p class="muted pad">3D is not available here: ${esc(e.message)}</p>`;
        return;
      }
      this.v3d.hiddenLevels = new Set(Object.keys(this.plan.levels).filter(l => !this.view().levels.includes(l)));
      this.v3d.buildHouse(); this.v3d.buildFurniture();
      this.renderLevelToggles();
      this.v3d.setMode("orbit");
    }
    this.v3d.show(true);
  }

  renderLevelToggles() {
    $("#level-toggles").innerHTML = Object.keys(this.plan.levels).map(l =>
      `<label class="chk"><input type="checkbox" data-level="${esc(l)}"${this.v3d.hiddenLevels.has(l) ? "" : " checked"}> ${esc(l)}</label>`).join("");
  }

  set3DMode(m) {
    $("#orbit-btn").classList.toggle("on", m === "orbit");
    $("#walk-btn").classList.toggle("on", m === "walk");
    document.body.dataset.mode3d = m;
    this.v3d.setMode(m);
    const help = $("#walk-help");
    help.hidden = m !== "walk";
    help.textContent = matchMedia("(pointer: coarse)").matches
      ? "Left thumb: move · drag right side: look"
      : "Click to look with the mouse (Esc to release) or drag · WASD / arrows to move · Shift to run";
  }

  showJoystick(x, y, dx, dy) {
    const j = $("#joy");
    if (x === null) { j.hidden = true; return; }
    const r = $("#pane-3d").getBoundingClientRect();
    j.hidden = false;
    j.style.left = `${x - r.left - 50}px`; j.style.top = `${y - r.top - 50}px`;
    j.firstElementChild.style.transform = `translate(${dx}px, ${dy}px)`;
  }

  // ---- dialogs ----------------------------------------------------------
  dialog(title, bodyHtml, buttons) {
    return new Promise(res => {
      const d = $("#dlg");
      $("#dlg-title").textContent = title;
      $("#dlg-body").innerHTML = bodyHtml;
      $("#dlg-btns").innerHTML = buttons.map(([v, label, cls]) => `<button value="${v}" class="${cls || ""}">${esc(label)}</button>`).join("");
      d.onclose = () => res({ value: d.returnValue, form: $("#dlg-form") });
      d.returnValue = "";
      d.showModal();
      d.querySelector("input")?.focus();
    });
  }

  async layoutMenu() {
    const r = await this.dialog(`Layout: ${this.layout.name}`, `<p class="muted">A layout is a whole-house option. Duplicate it to try another one.</p>`,
      [["new", "New layout"], ["rename", "Rename"], ["dup", "Duplicate"], ["hist", "History"], ["del", "Delete", "danger"], ["", "Close"]]);
    const v = r.value;
    if (v === "new" || v === "rename" || v === "dup") {
      const def = v === "new" ? `Option ${String.fromCharCode(65 + this.layouts.length)}` : v === "dup" ? `${this.layout.name} (copy)` : this.layout.name;
      const n = await this.dialog(v === "rename" ? "Rename layout" : v === "dup" ? "Duplicate layout" : "New layout",
        `<label>Name <input name="nm" maxlength="80" value="${esc(def)}"></label>`, [["ok", "OK", "primary"], ["", "Cancel"]]);
      const name = n.form.elements.nm?.value.trim();
      if (n.value !== "ok" || !name) return;
      await this.save(true);
      if (v === "new") { const l = await api("POST", "/api/layouts", { name, items: [] }); await this.loadLayouts(l.id); }
      if (v === "dup") { const l = await api("POST", `/api/layouts/${this.layout.id}/duplicate`, { name }); await this.loadLayouts(l.id); }
      if (v === "rename") {
        try {
          const l = await api("PUT", `/api/layouts/${this.layout.id}`, { version: this.layout.version, name });
          this.layout.name = l.name; this.layout.version = l.version;
          this.layouts = (await api("GET", "/api/layouts")).layouts; this.renderLayoutSelect();
        } catch (e) { if (e.status === 409) this.onConflict(e.data); else alert(e.message); }
      }
    } else if (v === "del") {
      const c = await this.dialog("Delete layout?", `<p>Delete “${esc(this.layout.name)}”? It disappears for both of you (an admin can still recover it from the database).</p>`,
        [["yes", "Delete", "danger"], ["", "Cancel"]]);
      if (c.value !== "yes") return;
      await api("DELETE", `/api/layouts/${this.layout.id}`);
      localStorage.removeItem("hp.layout");
      await this.loadLayouts();
    } else if (v === "hist") {
      await this.save(true);
      const h = (await api("GET", `/api/layouts/${this.layout.id}/history`)).history;
      const rows = h.map(r => `<tr><td>${new Date(r.at * 1000).toLocaleString()}</td><td>${esc(r.who_name || r.who)}</td>` +
        `<td>${esc(r.note || "")}</td><td class="num">${r.item_count}</td><td><button value="rev:${r.rev}">Restore</button></td></tr>`).join("");
      const c = await this.dialog(`History: ${this.layout.name}`, `<div class="hist"><table><thead><tr><th>When</th><th>Who</th><th></th><th class="num">Items</th><th></th></tr></thead><tbody>${rows}</tbody></table></div>`,
        [["", "Close"]]);
      if (c.value.startsWith("rev:")) {
        try {
          await api("POST", `/api/layouts/${this.layout.id}/restore/${c.value.slice(4)}`, { version: this.layout.version });
          await this.openLayout(this.layout.id);
        } catch (e) { if (e.status === 409) this.onConflict(e.data); else alert(e.message); }
      }
    }
  }

  async customItem() {
    const shapes = ["box", "sofa", "chair", "table", "round-table", "bed", "cabinet", "rug", "tv", "stool"];
    const r = await this.dialog("Custom item", `
      <label>Name <input name="name" maxlength="120" required></label>
      <div class="three"><label>W (in) <input name="w" type="number" step="0.5" value="36"></label>
      <label>D (in) <input name="d" type="number" step="0.5" value="20"></label>
      <label>H (in) <input name="h" type="number" step="0.5" value="30"></label></div>
      <div class="three"><label>Shape <select name="shape">${shapes.map(s => `<option>${s}</option>`).join("")}</select></label>
      <label>Color <input name="color" type="color" value="#8b6b4a"></label>
      <label>Price <input name="price" type="number" step="1" value="0"></label></div>
      <div class="two"><label>Status <select name="status"><option>considering</option><option>bought</option><option>owned</option></select></label>
      <label>Link <input name="url" type="url" placeholder="https://"></label></div>`,
      [["ok", "Add to catalog", "primary"], ["", "Cancel"]]);
    if (r.value !== "ok") return;
    const f = r.form.elements, num = k => this.clamp(k, parseFloat(f[k].value) || 0);
    try {
      const c = await api("POST", "/api/catalog/custom", {
        name: f.name.value, w: num("w"), d: num("d"), h: num("h"), shape: f.shape.value,
        color: f.color.value, price: num("price"), status: f.status.value, url: f.url.value.trim(),
      });
      this.catalog.push(c); this.renderPalette();
    } catch (e) { alert(e.message); }
  }

  // ---- wiring -----------------------------------------------------------
  bindUI() {
    $("#view-select").onchange = e => this.setView(e.target.value);
    $("#layout-select").onchange = async e => { await this.save(true); await this.openLayout(e.target.value); };
    $("#layout-menu-btn").onclick = () => this.layoutMenu();
    $("#save-btn").onclick = () => this.save(true);
    $$(".tabs button").forEach(b => b.onclick = () => this.setTab(b.dataset.tab));
    $("#search").oninput = () => this.renderPalette();
    $("#palette-list").onclick = e => {
      const b = e.target.closest(".pal"); if (!b) return;
      this.addFromCatalog(this.catalog.find(c => c.key === b.dataset.key));
    };
    $("#custom-new").onclick = () => this.customItem();
    $("#add-btn").onclick = () => this.openSheet("palette");
    $$(".sheet-close").forEach(b => b.onclick = () => this.closeSheet(b.dataset.close));
    $("#undo-btn").onclick = () => this.undo();
    $("#redo-btn").onclick = () => this.redo();
    $("#fit-btn").onclick = () => this.p2d.fit();
    $("#grid-chk").onchange = e => { this.p2d.grid = e.target.checked; };
    $("#clear-chk").onchange = e => { this.p2d.showClear = e.target.checked; this.p2d.drawItems(); };
    $("#rot-l").onclick = () => this.rotate(15);
    $("#rot-r").onclick = () => this.rotate(-15);
    $("#dup-btn").onclick = () => this.duplicate();
    $("#del-btn").onclick = () => this.remove();
    $("#edit-form").addEventListener("change", e => this.onEditChange(e));
    for (const k of ["w", "d", "h", "z", "price"]) {
      const inp = $("#edit-form").elements[k], r = this.limits[k];
      if (r) { inp.min = r[0]; inp.max = r[1]; }
    }
    $("#edit-form").addEventListener("submit", e => e.preventDefault());
    $("#shop-room").onchange = () => this.renderShop();
    $("#shop-table").onclick = e => {
      const tr = e.target.closest("tr[data-uid]"); if (!tr || e.target.closest("a")) return;
      const it = this.itemByUid(tr.dataset.uid);
      if (!this.view().levels.includes(it.level)) {
        const v = this.plan.views.find(v => v.levels.includes(it.level));
        if (v) { $("#view-select").value = v.id; this.setView(v.id); }
      }
      this.setTab("plan"); this.select(it.uid);
    };
    $("#orbit-btn").onclick = () => this.set3DMode("orbit");
    $("#walk-btn").onclick = () => this.set3DMode("walk");
    $("#cut-chk").onchange = e => this.v3d?.setCut(e.target.checked);
    $("#level-toggles").onchange = e => {
      const l = e.target.dataset.level; if (!l) return;
      if (e.target.checked) this.v3d.hiddenLevels.delete(l); else this.v3d.hiddenLevels.add(l);
      this.v3d.applyLevelVisibility();
    };
    addEventListener("keydown", e => this.onKey(e));
    addEventListener("beforeunload", e => { if (this.dirty && !this.conflict) { this.save(); e.preventDefault(); } });
  }

  onKey(e) {
    if (/INPUT|TEXTAREA|SELECT/.test(e.target.tagName) || $("#dlg").open) return;
    const mod = e.ctrlKey || e.metaKey;
    if (mod && e.key.toLowerCase() === "z") { e.preventDefault(); e.shiftKey ? this.redo() : this.undo(); return; }
    if (mod && e.key.toLowerCase() === "y") { e.preventDefault(); this.redo(); return; }
    if (mod && e.key.toLowerCase() === "s") { e.preventDefault(); this.save(true); return; }
    if (this.tab !== "plan") return;
    if (mod && e.key.toLowerCase() === "d") { e.preventDefault(); this.duplicate(); return; }
    if (e.key === "r" || e.key === "R") { this.rotate(e.shiftKey ? 15 : -15); return; }
    if (e.key === "Delete" || e.key === "Backspace") { if (this.selected) { e.preventDefault(); this.remove(); } return; }
    if (e.key === "Escape") { this.select(null); return; }
    const step = e.shiftKey ? 12 : 1;
    const arrows = { ArrowLeft: [-step, 0], ArrowRight: [step, 0], ArrowUp: [0, step], ArrowDown: [0, -step] };
    if (arrows[e.key] && this.selected) { e.preventDefault(); this.nudge(...arrows[e.key]); }
  }
}

const app = new App();
window.hpApp = app;   // handy in the console and for the headless check
app.start();
