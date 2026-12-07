// 3D view: dollhouse (orbit) and walk mode. Plan (x, y, z) -> three (x, z, -y),
// so the front (y = 0) faces +z and nothing is mirrored against the 2D plan.
import * as THREE from "three";
import { OrbitControls } from "three/addons/OrbitControls.js";
import { wallPieces, pointInFloor, closestOnSeg, DEG } from "./geom.js";

const EYE = 64, RADIUS = 9, WALK = 54, RUN = 132, STEP_UP = 20;
const V = (x, y, z) => new THREE.Vector3(x, z, -y);

const WALL_COLORS = { ext: 0xe9e4da, int: 0xf4f1ea, garage: 0xd9d4c8, found: 0xc8c3b8 };
const FIX_COLORS = { cabinet: 0xb89b72, appliance: 0xcfd4d8, mech: 0x9aa3ab, fireplace: 0x8a6e5a };

function mat(color, extra = {}) {
  return new THREE.MeshStandardMaterial({ color, roughness: 0.85, metalness: 0, ...extra });
}

// A box in plan terms: centre (x, y), bottom z, size (sx along x, sy along y, h).
function box(sx, sy, h, material) {
  const m = new THREE.Mesh(new THREE.BoxGeometry(Math.max(sx, 0.1), Math.max(h, 0.1), Math.max(sy, 0.1)), material);
  m.castShadow = false;
  return m;
}
function place(m, lx, ly, lz, h) { m.position.set(lx, lz + h / 2, -ly); return m; }

export class View3D {
  // Throws when no WebGL context can be made; app.ensure3D shows the help panel.
  constructor(container, app) {
    this.app = app; this.container = container;
    this.renderer = new THREE.WebGLRenderer({ antialias: true, preserveDrawingBuffer: true });
    this.renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2));
    this.renderer.domElement.className = "gl";
    container.appendChild(this.renderer.domElement);
    // Every listener is tied to this signal, so dispose() removes them all.
    this.abort = new AbortController();
    this.renderer.domElement.addEventListener("webglcontextlost", e => {
      e.preventDefault();
      this.app.on3DLost();
    }, { signal: this.abort.signal });
    this.scene = new THREE.Scene();
    this.scene.background = new THREE.Color(0xdfe6ec);
    this.scene.add(new THREE.HemisphereLight(0xffffff, 0x8a8070, 1.3));
    const sun = new THREE.DirectionalLight(0xffffff, 1.9);
    sun.position.set(400, 900, 600);
    const fill = new THREE.DirectionalLight(0xfff4e0, 0.8);
    fill.position.set(-700, 400, -300);
    this.scene.add(sun, fill);
    this.edgeMat = new THREE.LineBasicMaterial({ color: 0x6d675d });
    this.camera = new THREE.PerspectiveCamera(55, 1, 2, 20000);
    this.controls = new OrbitControls(this.camera, this.renderer.domElement);
    this.controls.enableDamping = true;
    this.houseGroup = new THREE.Group(); this.furnGroup = new THREE.Group();
    this.scene.add(this.houseGroup, this.furnGroup);
    this.mode = "orbit"; this.cut = false; this.visible = false;
    this.hiddenLevels = new Set();
    this.keys = new Set();
    this.walk = { yaw: 0, pitch: 0, pos: null, feet: 0, joy: null, look: null };
    this.clock = new THREE.Clock();
    this.bindInput();
    this.observer = new ResizeObserver(() => this.resize());
    this.observer.observe(container);
    const loop = () => { this.raf = requestAnimationFrame(loop); if (this.visible) this.frame(); };
    loop();
  }

  // Stop the loop, drop listeners and GPU objects, remove the canvas.
  dispose() {
    this.visible = false;
    cancelAnimationFrame(this.raf);
    this.abort.abort();
    this.observer.disconnect();
    if (document.pointerLockElement === this.renderer.domElement) document.exitPointerLock?.();
    this.controls.dispose();
    this.scene.traverse(o => {
      o.geometry?.dispose();
      for (const m of [o.material].flat()) m?.dispose();
    });
    this.renderer.dispose();
    try { this.renderer.forceContextLoss(); } catch { /* context already lost */ }
    this.renderer.domElement.remove();
  }

  resize() {
    const r = this.container.getBoundingClientRect();
    if (!r.width || !r.height) return;
    this.renderer.setSize(r.width, r.height, false);
    this.camera.aspect = r.width / r.height;
    this.camera.updateProjectionMatrix();
  }

  show(on) { this.visible = on; if (on) { this.resize(); this.clock.getDelta(); } }

  // ---- house -----------------------------------------------------------
  buildHouse() {
    const plan = this.app.plan, g = this.houseGroup;
    g.clear();
    this.levelGroups = {}; this.stairGroups = [];
    const lg = lv => (this.levelGroups[lv] ||= (() => { const x = new THREE.Group(); x.name = lv; g.add(x); return x; })());
    this.pieces = plan.walls.flatMap(wallPieces);
    const glass = new THREE.MeshStandardMaterial({ color: 0x9ccbe8, transparent: true, opacity: 0.35, roughness: 0.1 });
    for (const p of this.pieces) {
      const lvz = plan.levels[p.wall.level]?.z ?? p.wall.z0;
      let zt = p.zt;
      if (this.cut && this.mode === "orbit") zt = Math.min(zt, lvz + 48);
      const len = Math.hypot(p.b[0] - p.a[0], p.b[1] - p.a[1]);
      const ang = Math.atan2(p.b[1] - p.a[1], p.b[0] - p.a[0]);
      const cx = (p.a[0] + p.b[0]) / 2, cy = (p.a[1] + p.b[1]) / 2;
      if (zt - p.zb > 0.1) {
        const m = box(len, p.t, zt - p.zb, mat(WALL_COLORS[p.wall.kind] || 0xeeeeee));
        place(m, cx, cy, p.zb, zt - p.zb);
        m.rotation.y = ang;
        m.add(new THREE.LineSegments(new THREE.EdgesGeometry(m.geometry), this.edgeMat));
        lg(p.wall.level).add(m);
      }
      if (p.kind === "below" && p.op.type === "window") {
        const top = Math.min(p.wall.z0 + p.op.head, zt);
        if (top > p.zt) {
          const m = box(len, 1, top - p.zt, glass);
          place(m, cx, cy, p.zt, top - p.zt);
          m.rotation.y = ang;
          lg(p.wall.level).add(m);
        }
      }
    }
    const garage = new Set(plan.walls.filter(w => w.kind === "garage").map(w => w.level));
    for (const f of plan.floors) {
      const shape = new THREE.Shape(f.poly.map(([x, y]) => new THREE.Vector2(x, y)));
      for (const h of f.holes || []) shape.holes.push(new THREE.Path(h.map(([x, y]) => new THREE.Vector2(x, y))));
      const geo = new THREE.ExtrudeGeometry(shape, { depth: 2, bevelEnabled: false });
      geo.rotateX(-Math.PI / 2);   // shape (x, y) -> (x, 0, -y); extrusion +z -> +y
      const m = new THREE.Mesh(geo, mat(garage.has(f.level) ? 0xb9b5ad : 0xcdb999));
      m.position.y = f.z - 2;
      lg(f.level).add(m);
    }
    for (const fx of plan.fixtures) {
      const [x0, y0, x1, y1] = fx.box;
      lg(fx.level).add(place(box(x1 - x0, y1 - y0, fx.h, mat(FIX_COLORS[fx.cat] || 0xb0a89a)), (x0 + x1) / 2, (y0 + y1) / 2, fx.z0, fx.h));
    }
    for (const st of plan.stairs || []) {
      // stairs belong to both levels they join: shown when either is shown
      const ends = Object.keys(plan.levels).filter(l => [st.z_top, st.z_bottom].some(z => Math.abs(plan.levels[l].z - z) < 1));
      const sg = new THREE.Group(); sg.userData.levels = ends; g.add(sg);
      (this.stairGroups ||= []).push(sg);
      const rise = (st.z_top - st.z_bottom) / st.risers, [x, yc] = st.top;
      for (let i = 0; i < st.risers - 1; i++) {
        const h = st.z_top - (i + 1) * rise - st.z_bottom;
        sg.add(place(box(st.tread, st.width, h, mat(0xa98b66)), x + (i + 0.5) * st.tread, yc, st.z_bottom, h));
      }
    }
    for (const rl of plan.railings || []) {
      const z = plan.levels[rl.level]?.z || 0, len = Math.hypot(rl.to[0] - rl.from[0], rl.to[1] - rl.from[1]);
      const m = place(box(len, 2, rl.h, mat(0x6b4f35)), (rl.from[0] + rl.to[0]) / 2, (rl.from[1] + rl.to[1]) / 2, z, rl.h);
      m.rotation.y = Math.atan2(rl.to[1] - rl.from[1], rl.to[0] - rl.from[0]);
      lg(rl.level).add(m);
    }
    this.applyLevelVisibility();
  }

  setCut(on) { this.cut = on; this.buildHouse(); }

  applyLevelVisibility() {
    for (const [lv, grp] of Object.entries(this.levelGroups || {})) grp.visible = !this.hiddenLevels.has(lv);
    for (const m of this.furnGroup.children) m.visible = !this.hiddenLevels.has(m.userData.level);
    for (const sg of this.stairGroups || []) sg.visible = !sg.userData.levels.length || sg.userData.levels.some(l => !this.hiddenLevels.has(l));
  }

  // ---- furniture -------------------------------------------------------
  buildFurniture() {
    const plan = this.app.plan;
    this.furnGroup.clear();
    for (const it of this.app.items()) {
      const g = furniture(it);
      g.userData.level = it.level;
      const z = (plan.levels[it.level]?.z || 0) + (it.z || 0);
      g.position.set(it.x, z, -it.y);
      g.rotation.y = (it.rot_deg || 0) * DEG;
      this.furnGroup.add(g);
    }
    this.applyLevelVisibility();
  }

  // ---- camera modes ----------------------------------------------------
  frameView() {
    const plan = this.app.plan, view = this.app.view();
    const lv = view.levels;
    let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
    for (const w of plan.walls.filter(w => lv.includes(w.level)))
      for (const [x, y] of [w.p0, w.p1]) { x0 = Math.min(x0, x); x1 = Math.max(x1, x); y0 = Math.min(y0, y); y1 = Math.max(y1, y); }
    if (!isFinite(x0)) { x0 = 0; x1 = 600; y0 = 0; y1 = 400; }
    const z = plan.levels[lv[0]]?.z || 0, cx = (x0 + x1) / 2, cy = (y0 + y1) / 2, span = Math.max(x1 - x0, y1 - y0);
    this.controls.target.copy(V(cx, cy, z));
    this.resize();
    const k = Math.max(1, 1.4 / (this.camera.aspect || 1));   // portrait screens: back off
    this.camera.position.copy(V(cx + span * 0.15 * k, cy - span * 1.0 * k, z + span * 0.9 * k));
    this.camera.near = 2; this.camera.fov = 55; this.camera.updateProjectionMatrix();
    this.controls.update();
  }

  setMode(mode) {
    this.mode = mode;
    if (this.cut) this.buildHouse();
    this.controls.enabled = mode === "orbit";
    if (mode === "walk") this.startWalk(); else { document.exitPointerLock?.(); this.frameView(); }
  }

  startWalk() {
    const plan = this.app.plan, lv = this.app.view().levels[0];
    const room = plan.rooms.find(r => r.level === lv);
    let pos = room ? [...room.at] : null;
    if (!pos) {
      const f = plan.floors.find(f => f.level === lv);
      pos = f ? f.poly.reduce((a, p) => [a[0] + p[0] / f.poly.length, a[1] + p[1] / f.poly.length], [0, 0]) : [0, 0];
    }
    this.walk.pos = pos;
    this.walk.feet = plan.levels[lv]?.z || 0;
    this.walk.feet = this.floorAt(pos, this.walk.feet + STEP_UP) ?? this.walk.feet;
    // face the middle of this level's floor (yaw 0 = toward the rear, +y)
    const f = plan.floors.filter(f => f.level === lv).sort((a, b) => b.poly.length - a.poly.length)[0];
    let yaw = 0;
    if (f) {
      const c = f.poly.reduce((a, p) => [a[0] + p[0] / f.poly.length, a[1] + p[1] / f.poly.length], [0, 0]);
      if (Math.hypot(c[0] - pos[0], c[1] - pos[1]) > 12) yaw = Math.atan2(-(c[0] - pos[0]), c[1] - pos[1]);
    }
    this.walk.yaw = yaw; this.walk.pitch = -0.12;
    this.camera.fov = 70; this.camera.near = 1; this.camera.updateProjectionMatrix();
    this.updateWalkCamera();
  }

  // Highest floor (in the current view's levels) under pt at or below maxZ.
  floorAt(pt, maxZ) {
    const lv = this.app.view().levels;
    let best = null;
    for (const f of this.app.plan.floors)
      if (lv.includes(f.level) && f.z <= maxZ && pointInFloor(pt, f) && (best === null || f.z > best)) best = f.z;
    return best;
  }

  updateWalkCamera() {
    const w = this.walk;
    this.camera.position.copy(V(w.pos[0], w.pos[1], w.feet + EYE));
    // yaw 0 = looking toward +y (rear); positive yaw turns left (CCW from above)
    const dir = [-Math.sin(w.yaw) * Math.cos(w.pitch), Math.cos(w.yaw) * Math.cos(w.pitch), Math.sin(w.pitch)];
    this.camera.lookAt(V(w.pos[0] + dir[0], w.pos[1] + dir[1], w.feet + EYE + dir[2]));
  }

  stepWalk(dt) {
    const w = this.walk, k = this.keys;
    let f = 0, s = 0;
    if (k.has("KeyW") || k.has("ArrowUp")) f += 1;
    if (k.has("KeyS") || k.has("ArrowDown")) f -= 1;
    if (k.has("KeyD")) s += 1;
    if (k.has("KeyA")) s -= 1;
    if (k.has("ArrowLeft")) w.yaw += 1.8 * dt;
    if (k.has("ArrowRight")) w.yaw -= 1.8 * dt;
    if (w.joy) { f += -w.joy.dy; s += w.joy.dx; }
    const mag = Math.hypot(f, s);
    if (mag > 1) { f /= mag; s /= mag; }
    const speed = (k.has("ShiftLeft") || k.has("ShiftRight")) ? RUN : WALK;
    if (mag > 0.01) {
      const fx = -Math.sin(w.yaw), fy = Math.cos(w.yaw), rx = Math.cos(w.yaw), ry = Math.sin(w.yaw);
      const mx = (fx * f + rx * s) * speed * dt, my = (fy * f + ry * s) * speed * dt;
      // sub-steps of <= 3 in so a slow frame cannot tunnel through a thin wall
      const n = Math.max(1, Math.ceil(Math.hypot(mx, my) / 3));
      for (let i = 0; i < n; i++) {
        const p = this.collide([w.pos[0] + mx / n, w.pos[1] + my / n]);
        const fz = this.floorAt(p, w.feet + STEP_UP);
        w.pos = p;
        if (fz !== null) w.feet = fz;   // off every floor (outside, stair hole): keep the height
      }
    }
    this.updateWalkCamera();
  }

  // Push the player circle out of every wall piece at body height. Doors and
  // openings are gaps (their pieces sit above head or below the knee); windows block.
  collide(p) {
    const zb = this.walk.feet + 12, zt = this.walk.feet + EYE;
    const segs = this.pieces.filter(q => this.app.view().levels.includes(q.wall.level) && q.zt > zb && q.zb < zt);
    for (let iter = 0; iter < 4; iter++) {
      for (const q of segs) {
        const c = closestOnSeg(p, q.a, q.b), dx = p[0] - c[0], dy = p[1] - c[1], d = Math.hypot(dx, dy);
        const min = RADIUS + q.t / 2;
        if (d < min) {
          if (d < 1e-6) continue;
          p = [c[0] + (dx / d) * min, c[1] + (dy / d) * min];
        }
      }
    }
    return p;
  }

  frame() {
    const dt = Math.min(this.clock.getDelta(), 0.1);
    if (this.mode === "walk") this.stepWalk(dt); else this.controls.update();
    this.renderer.render(this.scene, this.camera);
  }

  // ---- input (walk) ----------------------------------------------------
  bindInput() {
    const c = this.renderer.domElement, opt = { signal: this.abort.signal };
    addEventListener("keydown", e => { if (this.visible && this.mode === "walk" && !isTyping(e)) { this.keys.add(e.code); if (e.code.startsWith("Arrow") || e.code === "Space") e.preventDefault(); } }, opt);
    addEventListener("keyup", e => this.keys.delete(e.code), opt);
    addEventListener("blur", () => this.keys.clear(), opt);
    c.addEventListener("click", () => {
      if (this.mode === "walk" && matchMedia("(pointer: fine)").matches && !document.pointerLockElement) {
        try { const r = c.requestPointerLock?.(); r?.catch?.(() => {}); } catch { /* drag-to-look still works */ }
      }
    }, opt);
    document.addEventListener("mousemove", e => {
      if (document.pointerLockElement === c) this.look(e.movementX, e.movementY, 0.0025);
    }, opt);
    c.addEventListener("pointerdown", e => {
      if (this.mode !== "walk") return;
      const r = c.getBoundingClientRect();
      if (e.pointerType === "touch" && e.clientX - r.left < r.width / 2 && !this.walk.joy) {
        this.walk.joy = { id: e.pointerId, ox: e.clientX, oy: e.clientY, dx: 0, dy: 0 };
        this.app.showJoystick(e.clientX, e.clientY, 0, 0);
      } else if (!document.pointerLockElement) {
        this.walk.look = { id: e.pointerId, x: e.clientX, y: e.clientY };
      }
      try { c.setPointerCapture(e.pointerId); } catch { /* synthetic or already released */ }
    }, opt);
    c.addEventListener("pointermove", e => {
      const w = this.walk;
      if (w.joy && e.pointerId === w.joy.id) {
        const R = 50; let dx = e.clientX - w.joy.ox, dy = e.clientY - w.joy.oy;
        const m = Math.hypot(dx, dy); if (m > R) { dx *= R / m; dy *= R / m; }
        w.joy.dx = dx / R; w.joy.dy = dy / R;
        this.app.showJoystick(w.joy.ox, w.joy.oy, dx, dy);
      } else if (w.look && e.pointerId === w.look.id) {
        this.look(e.clientX - w.look.x, e.clientY - w.look.y, e.pointerType === "touch" ? 0.006 : 0.004);
        w.look.x = e.clientX; w.look.y = e.clientY;
      }
    }, opt);
    const up = e => {
      const w = this.walk;
      if (w.joy && e.pointerId === w.joy.id) { w.joy = null; this.app.showJoystick(null); }
      if (w.look && e.pointerId === w.look.id) w.look = null;
    };
    c.addEventListener("pointerup", up, opt);
    c.addEventListener("pointercancel", up, opt);
  }

  look(dx, dy, k) {
    this.walk.yaw -= dx * k;
    this.walk.pitch = Math.max(-1.3, Math.min(1.3, this.walk.pitch - dy * k));
  }
}

function isTyping(e) { return /INPUT|TEXTAREA|SELECT/.test(e.target?.tagName || ""); }

// ---- parametric furniture (local: x = width, plan y = depth (back = +y), z up)
function furniture(it) {
  const g = new THREE.Group(), w = it.w, d = it.d, h = it.h;
  const m = mat(it.color), dark = mat(new THREE.Color(it.color).multiplyScalar(0.75));
  const add = (sx, sy, sh, lx, ly, lz, material = m) => g.add(place(box(sx, sy, sh, material), lx, ly, lz, sh));
  switch (it.shape) {
    case "sofa": {
      const arm = Math.min(7, w / 6), seatH = h * 0.5, back = Math.min(10, d * 0.28);
      add(w - 2 * arm, d - back, seatH, 0, -back / 2, 0);
      add(w, back, h, 0, d / 2 - back / 2, 0, dark);
      add(arm, d, h * 0.7, -w / 2 + arm / 2, 0, 0, dark);
      add(arm, d, h * 0.7, w / 2 - arm / 2, 0, 0, dark);
      break;
    }
    case "sectional-L": {
      const sd = Math.min(it.params?.seat_d || 38, d), lw = Math.min(it.params?.leg_w || 38, w);
      const back = 9, seatH = h * 0.5;
      add(w, sd - back, seatH, 0, d / 2 - sd + (sd - back) / 2, 0);
      add(w, back, h, 0, d / 2 - back / 2, 0, dark);
      add(lw - back, d - sd, seatH, -w / 2 + back + (lw - back) / 2, -d / 2 + (d - sd) / 2, 0);
      add(back, d - back, h, -w / 2 + back / 2, -back / 2, 0, dark);
      break;
    }
    case "chair": {
      const back = Math.min(6, d * 0.2);
      add(w, d, h * 0.45, 0, 0, 0);
      add(w, back, h, 0, d / 2 - back / 2, 0, dark);
      break;
    }
    case "table": {
      const t = 1.5, leg = 2;
      add(w, d, t, 0, 0, h - t);
      for (const sx of [-1, 1]) for (const sy of [-1, 1])
        add(leg, leg, h - t, sx * (w / 2 - leg), sy * (d / 2 - leg), 0, dark);
      break;
    }
    case "round-table":
    case "stool": {
      const r = Math.min(w, d) / 2, top = it.shape === "stool" ? 2 : 1.5;
      const topM = new THREE.Mesh(new THREE.CylinderGeometry(r, r, top, 32), m);
      topM.position.y = h - top / 2; g.add(topM);
      const post = new THREE.Mesh(new THREE.CylinderGeometry(1.5, 1.5, h - top, 12), dark);
      post.position.y = (h - top) / 2; g.add(post);
      const foot = new THREE.Mesh(new THREE.CylinderGeometry(r * 0.6, r * 0.6, 1, 24), dark);
      foot.position.y = 0.5; g.add(foot);
      break;
    }
    case "bed": {
      const frameH = 14, head = 3;
      add(w, d - head, frameH, 0, -head / 2, 0, dark);
      add(w - 4, d - head - 4, 10, 0, -head / 2, frameH, mat(0xf3f1ec));
      add(w, head, h, 0, d / 2 - head / 2, 0, dark);
      add(w - 6, 14, 5, 0, d / 2 - head - 9, frameH + 10, mat(0xffffff));
      break;
    }
    case "rug": add(w, d, Math.max(h, 0.3), 0, 0, 0); break;
    case "tv": add(w, d, h, 0, 0, 0, mat(0x111111, { roughness: 0.3 })); break;
    default: add(w, d, h, 0, 0, 0);
  }
  return g;
}
