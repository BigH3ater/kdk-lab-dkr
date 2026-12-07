// 2D plan editor (SVG). SVG x = plan x, SVG y = -plan y (front at the bottom).
import { footprint, localPolys, pointInFloor, pointInPoly, clearance, itemsOverlap, wallPieces, pieceRect, DEG } from "./geom.js";

const NS = "http://www.w3.org/2000/svg";
const el = (tag, attrs = {}, parent) => {
  const e = document.createElementNS(NS, tag);
  for (const [k, v] of Object.entries(attrs)) e.setAttribute(k, v);
  if (parent) parent.appendChild(e);
  return e;
};
const pts = poly => poly.map(([x, y]) => `${x.toFixed(2)},${(-y).toFixed(2)}`).join(" ");
const pathOf = polys => polys.map(p => "M" + p.map(([x, y]) => `${x.toFixed(2)},${(-y).toFixed(2)}`).join("L") + "Z").join("");

export class Plan2D {
  constructor(svg, app) {
    this.svg = svg; this.app = app;
    this.vb = { x: 0, y: -400, w: 600, h: 400 };
    this.grid = false; this.showClear = true;
    this.pointers = new Map();
    this.gBase = el("g", { class: "base" }, svg);
    this.gItems = el("g", { class: "items" }, svg);
    this.gOver = el("g", { class: "over" }, svg);
    svg.addEventListener("pointerdown", e => this.onDown(e));
    svg.addEventListener("pointermove", e => this.onMove(e));
    svg.addEventListener("pointerup", e => this.onUp(e));
    svg.addEventListener("pointercancel", e => this.onUp(e));
    svg.addEventListener("wheel", e => this.onWheel(e), { passive: false });
    new ResizeObserver(() => this.applyVB()).observe(svg);
  }

  // ---- view ------------------------------------------------------------
  levels() { return this.app.view()?.levels || []; }

  fit() {
    const plan = this.app.plan, lv = this.levels();
    let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
    for (const f of plan.floors.filter(f => lv.includes(f.level)))
      for (const [x, y] of f.poly) { x0 = Math.min(x0, x); x1 = Math.max(x1, x); y0 = Math.min(y0, y); y1 = Math.max(y1, y); }
    for (const w of plan.walls.filter(w => lv.includes(w.level)))
      for (const [x, y] of [w.p0, w.p1]) { x0 = Math.min(x0, x); x1 = Math.max(x1, x); y0 = Math.min(y0, y); y1 = Math.max(y1, y); }
    if (!isFinite(x0)) { x0 = 0; y0 = 0; x1 = 600; y1 = 400; }
    const m = 24;
    this.vb = { x: x0 - m, y: -y1 - m, w: x1 - x0 + 2 * m, h: y1 - y0 + 2 * m };
    this.applyVB();
  }

  applyVB() {
    const r = this.svg.getBoundingClientRect();
    if (!r.width || !r.height) return;
    // keep aspect: grow the viewBox to the element's aspect around its centre
    const a = r.width / r.height, v = this.vb;
    let w = v.w, h = v.h;
    if (w / h < a) w = h * a; else h = w / a;
    const cx = v.x + v.w / 2, cy = v.y + v.h / 2;
    this.vb = { x: cx - w / 2, y: cy - h / 2, w, h };
    this.svg.setAttribute("viewBox", `${this.vb.x} ${this.vb.y} ${this.vb.w} ${this.vb.h}`);
    this.scale = r.width / this.vb.w;   // px per inch
    this.svg.style.setProperty("--px", (1 / this.scale).toFixed(4));
    this.drawOverlay();
  }

  toPlan(e) {
    const r = this.svg.getBoundingClientRect();
    const sx = this.vb.x + ((e.clientX - r.left) / r.width) * this.vb.w;
    const sy = this.vb.y + ((e.clientY - r.top) / r.height) * this.vb.h;
    return [sx, -sy];
  }

  centre() { return [this.vb.x + this.vb.w / 2, -(this.vb.y + this.vb.h / 2)]; }

  zoomAt(px, py, f) {
    const v = this.vb, sy = -py;
    const w = Math.min(Math.max(v.w * f, 40), 20000), k = w / v.w;
    this.vb = { x: px - (px - v.x) * k, y: sy - (sy - v.y) * k, w, h: v.h * k };
    this.applyVB();
  }

  // ---- drawing ---------------------------------------------------------
  drawBase() {
    const plan = this.app.plan, lv = this.levels();
    this.gBase.replaceChildren();
    this.pieces = plan.walls.filter(w => lv.includes(w.level)).flatMap(wallPieces);
    // a level with garage-kind walls gets the garage floor tint (no level names hard-coded)
    const garage = new Set(plan.walls.filter(w => w.kind === "garage").map(w => w.level));
    for (const f of plan.floors.filter(f => lv.includes(f.level)))
      el("path", { d: pathOf([f.poly, ...(f.holes || [])]), class: `floor${garage.has(f.level) ? " garage" : ""}`, "fill-rule": "evenodd" }, this.gBase);
    for (const fx of plan.fixtures.filter(f => lv.includes(f.level))) {
      const [x0, y0, x1, y1] = fx.box;
      el("rect", { x: x0, y: -y1, width: x1 - x0, height: y1 - y0, class: `fixture cat-${fx.cat}` }, this.gBase);
    }
    const lvz = lv.map(l => plan.levels[l]?.z);
    for (const st of plan.stairs || []) {
      if (!lvz.some(z => Math.abs(z - st.z_top) < 1 || Math.abs(z - st.z_bottom) < 1)) continue;
      const [x, yc] = st.top, w = st.width, y0 = yc - w / 2;
      let end = Math.max(st.landing_to || 0, x + (st.risers - 1) * st.tread);
      const down = lvz.some(z => Math.abs(z - st.z_top) < 1);
      if (down) {
        // On the upper level the run is only visible through the floor opening:
        // clip it to the hole that holds the top tread (derived; plan@1 has no cut field).
        const probe = [x + st.tread / 2, yc];
        for (const f of plan.floors.filter(f => lv.includes(f.level) && Math.abs(f.z - st.z_top) < 1))
          for (const h of f.holes || [])
            if (pointInPoly(probe, h)) end = Math.min(end, Math.max(...h.map(p => p[0])));
      }
      const g = el("g", { class: "stair" }, this.gBase);
      el("rect", { x, y: -(y0 + w), width: end - x, height: w }, g);
      for (let i = 1; i < st.risers; i++) {
        const sx = x + i * st.tread;
        if (sx <= end) el("line", { x1: sx, y1: -y0, x2: sx, y2: -(y0 + w) }, g);
      }
      el("text", { x: x + 6, y: -yc + 4, class: "stair-label" }, g).textContent = down ? "DN" : "UP";
    }
    for (const p of this.pieces) {
      if (p.kind === "solid") el("polygon", { points: pts(pieceRect(p)), class: `wall k-${p.wall.kind}${p.wall.inferred ? " inferred" : ""}` }, this.gBase);
    }
    // openings: drawn once per opening (from its "below" or "above" piece)
    const seen = new Set();
    for (const p of this.pieces) {
      if (!p.op || seen.has(p.op)) continue;
      seen.add(p.op);
      const r = pieceRect(p), type = p.op.type;
      if (type === "window") el("polygon", { points: pts(r), class: "op-window" }, this.gBase);
      else {
        el("line", { x1: p.a[0], y1: -p.a[1], x2: p.b[0], y2: -p.b[1], class: `op-door op-${type}` }, this.gBase);
        if (type === "garage" || type === "slider") el("polygon", { points: pts(r), class: `op-fill op-${type}` }, this.gBase);
      }
    }
    for (const rl of (plan.railings || []).filter(r => lv.includes(r.level)))
      el("line", { x1: rl.from[0], y1: -rl.from[1], x2: rl.to[0], y2: -rl.to[1], class: "railing" }, this.gBase);
    for (const rm of plan.rooms.filter(r => lv.includes(r.level)))
      el("text", { x: rm.at[0], y: -rm.at[1], class: "room", "text-anchor": "middle" }, this.gBase).textContent = rm.name;
  }

  drawItems() {
    const app = this.app, plan = app.plan, lv = this.levels();
    const items = app.items().filter(it => lv.includes(it.level));
    this.gItems.replaceChildren();
    const bad = new Set();
    for (let i = 0; i < items.length; i++) {
      const c = clearance(items[i], plan, this.pieces || []);
      if (c && c.d < -0.25) bad.add(items[i].uid);
      for (let j = i + 1; j < items.length; j++)
        if (itemsOverlap(items[i], items[j], plan)) { bad.add(items[i].uid); bad.add(items[j].uid); }
    }
    this.bad = bad;
    const order = [...items].sort((a, b) => (a.shape === "rug" ? -1 : 0) - (b.shape === "rug" ? -1 : 0) || (a.z || 0) - (b.z || 0));
    for (const it of order) {
      const g = el("g", { class: `item s-${it.shape}${it.uid === app.selected ? " sel" : ""}${bad.has(it.uid) ? " bad" : ""}`,
        transform: `translate(${it.x} ${-it.y}) rotate(${-(it.rot_deg || 0)})`, "data-uid": it.uid }, this.gItems);
      if (this.showClear && it.clearance)
        el("rect", { x: -it.w / 2 - it.clearance, y: -it.d / 2 - it.clearance, width: it.w + 2 * it.clearance,
          height: it.d + 2 * it.clearance, rx: 6, class: "clear-zone" }, g);
      const round = it.shape === "round-table" || it.shape === "stool";
      if (!round) for (const poly of localPolys(it))
        el("polygon", { points: pts(poly), fill: it.color, class: "body" }, g);
      // back edge (local +y) marks which way the piece faces
      if (["sofa", "sectional-L", "chair", "bed", "tv", "cabinet"].includes(it.shape))
        el("line", { x1: -it.w / 2, y1: -it.d / 2, x2: it.w / 2, y2: -it.d / 2, class: "back" }, g);
      if (round) el("circle", { r: Math.min(it.w, it.d) / 2, fill: it.color, class: "body round" }, g);
      if (it.uid === app.selected) {
        el("line", { x1: 0, y1: -it.d / 2, x2: 0, y2: -it.d / 2 - 14 * (this.handleK()), class: "rot-stem" }, g);
        el("circle", { cx: 0, cy: -it.d / 2 - 14 * this.handleK(), r: 7 * this.handleK(), class: "rot-handle", "data-rot": it.uid }, g);
      }
    }
    this.drawOverlay();
  }

  handleK() { return Math.max(1, (1 / (this.scale || 1)) * 1.6); }

  // W x D and the distance to the nearest wall face for the selected item.
  drawOverlay() {
    if (!this.gOver) return;
    this.gOver.replaceChildren();
    const it = this.app.selectedItem();
    if (!it || !this.levels().includes(it.level)) return;
    const k = 1 / (this.scale || 1);
    const c = clearance(it, this.app.plan, this.pieces || []);
    if (c && c.d < 600) {
      el("line", { x1: c.p[0], y1: -c.p[1], x2: c.q[0], y2: -c.q[1], class: "dim" }, this.gOver);
      const t = el("text", { x: (c.p[0] + c.q[0]) / 2, y: -(c.p[1] + c.q[1]) / 2 - 4 * k, class: "dim-label",
        "font-size": 12 * k, "text-anchor": "middle" }, this.gOver);
      t.textContent = c.d < -0.25 ? "in wall" : `${Math.max(0, c.d).toFixed(0)} in`;
    }
    const fp = footprint(it).flat();
    const top = Math.max(...fp.map(p => p[1]));
    const t = el("text", { x: it.x, y: -top - 8 * k, class: "size-label", "font-size": 12 * k, "text-anchor": "middle" }, this.gOver);
    t.textContent = `${fmt(it.w)} × ${fmt(it.d)}`;
  }

  // ---- input -----------------------------------------------------------
  onDown(e) {
    try { this.svg.setPointerCapture(e.pointerId); } catch { /* synthetic or already released */ }
    const p = this.toPlan(e);
    this.pointers.set(e.pointerId, { x: e.clientX, y: e.clientY, p });
    if (this.pointers.size === 2) { this.drag = null; this.pinch = this.pinchState(); return; }
    const rot = e.target.closest?.("[data-rot]");
    const itemEl = e.target.closest?.(".item");
    if (rot) {
      this.drag = { kind: "rot", uid: rot.dataset.rot, start: this.app.snapshot() };
    } else if (itemEl) {
      const it = this.app.itemByUid(itemEl.dataset.uid);
      this.app.select(it.uid);
      this.drag = { kind: "move", uid: it.uid, dx: it.x - p[0], dy: it.y - p[1], start: this.app.snapshot(), moved: false };
    } else {
      this.app.select(null);
      this.drag = { kind: "pan", sx: e.clientX, sy: e.clientY, vb: { ...this.vb } };
    }
    e.preventDefault();
  }

  pinchState() {
    const [a, b] = [...this.pointers.values()];
    return { d: Math.hypot(a.x - b.x, a.y - b.y), vb: { ...this.vb }, mid: [(a.x + b.x) / 2, (a.y + b.y) / 2] };
  }

  onMove(e) {
    if (!this.pointers.has(e.pointerId)) return;
    this.pointers.set(e.pointerId, { x: e.clientX, y: e.clientY });
    if (this.pinch && this.pointers.size === 2) {
      const [a, b] = [...this.pointers.values()];
      const d = Math.hypot(a.x - b.x, a.y - b.y), f = this.pinch.d / (d || 1);
      this.vb = { ...this.pinch.vb };
      const r = this.svg.getBoundingClientRect();
      const px = this.vb.x + ((this.pinch.mid[0] - r.left) / r.width) * this.vb.w;
      const py = -(this.vb.y + ((this.pinch.mid[1] - r.top) / r.height) * this.vb.h);
      this.zoomAt(px, py, f);
      return;
    }
    const d = this.drag;
    if (!d) return;
    if (d.kind === "pan") {
      const r = this.svg.getBoundingClientRect(), k = d.vb.w / r.width;
      this.vb = { ...d.vb, x: d.vb.x - (e.clientX - d.sx) * k, y: d.vb.y - (e.clientY - d.sy) * k };
      this.applyVB();
    } else if (d.kind === "move") {
      const p = this.toPlan(e), it = this.app.itemByUid(d.uid);
      let x = p[0] + d.dx, y = p[1] + d.dy;
      if (this.grid) { x = Math.round(x); y = Math.round(y); }
      it.x = +x.toFixed(2); it.y = +y.toFixed(2);
      d.moved = true;
      this.drawItems();
    } else if (d.kind === "rot") {
      const p = this.toPlan(e), it = this.app.itemByUid(d.uid);
      // handle sits on the back (+y local); angle measured from +y
      const a = Math.atan2(p[1] - it.y, p[0] - it.x) / DEG - 90;
      it.rot_deg = ((Math.round(a / 15) * 15) % 360 + 360) % 360;
      d.moved = true;
      this.drawItems();
    }
  }

  onUp(e) {
    this.pointers.delete(e.pointerId);
    if (this.pointers.size < 2) this.pinch = null;
    const d = this.drag;
    this.drag = null;
    if (d && (d.kind === "move" || d.kind === "rot") && d.moved) {
      const it = this.app.itemByUid(d.uid);
      if (d.kind === "move") it.level = this.levelAt([it.x, it.y]) || it.level;
      this.app.commit(d.start);
    }
  }

  onWheel(e) {
    e.preventDefault();
    const [px, py] = this.toPlan(e);
    this.zoomAt(px, py, Math.exp(e.deltaY * 0.0015));
  }

  // Level whose floor contains the point (first match in the view's level order).
  levelAt(pt) {
    const plan = this.app.plan;
    for (const lv of this.levels())
      if (plan.floors.some(f => f.level === lv && pointInFloor(pt, f))) return lv;
    return null;
  }
}

export function fmt(inches) {
  const ft = Math.floor(inches / 12), inch = Math.round(inches - ft * 12);
  if (inch === 12) return `${ft + 1}'0"`;
  return ft ? `${ft}'${inch}"` : `${inch}"`;
}
