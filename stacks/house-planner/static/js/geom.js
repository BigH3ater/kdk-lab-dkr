// Plan geometry helpers. Plan coordinates: inches, x = along the front,
// y = toward the rear, rotation counter-clockwise seen from above.

export const DEG = Math.PI / 180;

export function rotPt(lx, ly, rotDeg) {
  const a = rotDeg * DEG, c = Math.cos(a), s = Math.sin(a);
  return [lx * c - ly * s, lx * s + ly * c];
}

// Local footprint of an item as convex polygons (item-local coords, centre 0,0;
// local -y is the front). A sectional is two rectangles.
export function localPolys(it) {
  const w = it.w / 2, d = it.d / 2;
  if (it.shape === "sectional-L") {
    const sd = Math.min(it.params?.seat_d || 38, it.d), lw = Math.min(it.params?.leg_w || 38, it.w);
    return [
      [[-w, d - sd], [w, d - sd], [w, d], [-w, d]],          // run along the back
      [[-w, -d], [-w + lw, -d], [-w + lw, d - sd], [-w, d - sd]], // leg toward the front, left
    ];
  }
  return [[[-w, -d], [w, -d], [w, d], [-w, d]]];
}

export function footprint(it) {
  return localPolys(it).map(p => p.map(([lx, ly]) => {
    const [rx, ry] = rotPt(lx, ly, it.rot_deg || 0);
    return [it.x + rx, it.y + ry];
  }));
}

export function bboxOfPolys(polys) {
  let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
  for (const p of polys) for (const [x, y] of p) {
    x0 = Math.min(x0, x); y0 = Math.min(y0, y); x1 = Math.max(x1, x); y1 = Math.max(y1, y);
  }
  return [x0, y0, x1, y1];
}

export function pointInPoly([x, y], poly) {
  let inside = false;
  for (let i = 0, j = poly.length - 1; i < poly.length; j = i++) {
    const [xi, yi] = poly[i], [xj, yj] = poly[j];
    if ((yi > y) !== (yj > y) && x < ((xj - xi) * (y - yi)) / (yj - yi) + xi) inside = !inside;
  }
  return inside;
}

export function pointInFloor(pt, f) {
  return pointInPoly(pt, f.poly) && !(f.holes || []).some(h => pointInPoly(pt, h));
}

export function closestOnSeg([px, py], [ax, ay], [bx, by]) {
  const dx = bx - ax, dy = by - ay, L = dx * dx + dy * dy;
  let t = L ? ((px - ax) * dx + (py - ay) * dy) / L : 0;
  t = Math.max(0, Math.min(1, t));
  return [ax + t * dx, ay + t * dy];
}

const dist = (a, b) => Math.hypot(a[0] - b[0], a[1] - b[1]);

function segsCross(a, b, c, d) {
  const o = (p, q, r) => Math.sign((q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0]));
  return o(a, b, c) !== o(a, b, d) && o(c, d, a) !== o(c, d, b);
}

// Closest points between two segments: {d, p, q}.
export function segSeg(a, b, c, d) {
  if (segsCross(a, b, c, d)) return { d: 0, p: a, q: a };
  let best = null;
  for (const [p, s0, s1, flip] of [[a, c, d, 0], [b, c, d, 0], [c, a, b, 1], [d, a, b, 1]]) {
    const q = closestOnSeg(p, s0, s1), dd = dist(p, q);
    if (!best || dd < best.d) best = flip ? { d: dd, p: q, q: p } : { d: dd, p, q };
  }
  return best;
}

// Distance from a convex polygon to a segment: {d, p (on poly), q (on seg)}; d = 0 if they touch.
export function polySeg(poly, a, b) {
  if (pointInPoly(a, poly)) return { d: 0, p: a, q: a };
  let best = null;
  for (let i = 0; i < poly.length; i++) {
    const r = segSeg(poly[i], poly[(i + 1) % poly.length], a, b);
    if (!best || r.d < best.d) best = r;
  }
  return best;
}

// Separating-axis test for two convex polygons (true = interiors overlap).
export function convexOverlap(A, B, eps = 0.01) {
  for (const P of [A, B]) {
    for (let i = 0; i < P.length; i++) {
      const [x1, y1] = P[i], [x2, y2] = P[(i + 1) % P.length];
      const nx = y1 - y2, ny = x2 - x1;
      let aMin = Infinity, aMax = -Infinity, bMin = Infinity, bMax = -Infinity;
      for (const [x, y] of A) { const v = x * nx + y * ny; aMin = Math.min(aMin, v); aMax = Math.max(aMax, v); }
      for (const [x, y] of B) { const v = x * nx + y * ny; bMin = Math.min(bMin, v); bMax = Math.max(bMax, v); }
      const len = Math.hypot(nx, ny) || 1;
      if (aMax - eps * len <= bMin || bMax - eps * len <= aMin) return false;
    }
  }
  return true;
}

// Split a wall along its length at its openings. Each piece: {s0, s1, zb, zt,
// a, b} with absolute z (opening sill/head are above the wall's z0).
export function wallPieces(w) {
  const len = dist(w.p0, w.p1), top = w.z0 + w.h;
  const ops = (w.openings || []).map(o => ({ ...o, s0: Math.max(0, o.s0), s1: Math.min(len, o.s1) }))
    .filter(o => o.s1 > o.s0).sort((p, q) => p.s0 - q.s0);
  const out = [];
  let s = 0;
  const push = (s0, s1, zb, zt, kind = "solid", op = null) => {
    if (s1 - s0 > 0.01 && zt - zb > 0.01) out.push({ s0, s1, zb, zt, kind, op });
  };
  for (const o of ops) {
    if (o.s0 > s) push(s, o.s0, w.z0, top);
    push(Math.max(o.s0, s), o.s1, w.z0, w.z0 + Math.max(0, o.sill), "below", o);
    push(Math.max(o.s0, s), o.s1, w.z0 + Math.min(w.h, o.head), top, "above", o);
    s = Math.max(s, o.s1);
  }
  if (s < len) push(s, len, w.z0, top);
  const ux = len ? (w.p1[0] - w.p0[0]) / len : 1, uy = len ? (w.p1[1] - w.p0[1]) / len : 0;
  for (const p of out) {
    p.a = [w.p0[0] + ux * p.s0, w.p0[1] + uy * p.s0];
    p.b = [w.p0[0] + ux * p.s1, w.p0[1] + uy * p.s1];
    p.t = w.t; p.wall = w;
  }
  return out;
}

export function pieceRect(p) {
  const dx = p.b[0] - p.a[0], dy = p.b[1] - p.a[1], L = Math.hypot(dx, dy) || 1;
  const nx = (-dy / L) * p.t / 2, ny = (dx / L) * p.t / 2;
  return [[p.a[0] + nx, p.a[1] + ny], [p.b[0] + nx, p.b[1] + ny], [p.b[0] - nx, p.b[1] - ny], [p.a[0] - nx, p.a[1] - ny]];
}

// Absolute z range an item occupies.
export function itemZ(it, plan) {
  const z = (plan.levels[it.level]?.z || 0) + (it.z || 0);
  return [z, z + it.h];
}

// Wall pieces (of the given levels) whose height range overlaps [zb, zt].
export function piecesInZ(pieces, zb, zt) {
  return pieces.filter(p => p.zt > zb + 0.5 && p.zb < zt - 0.5);
}

// Nearest wall face to an item: {d, p, q} (d < 0 when the item cuts into a wall).
export function clearance(it, plan, pieces) {
  const [zb, zt] = itemZ(it, plan);
  let best = null;
  for (const poly of footprint(it)) {
    for (const p of piecesInZ(pieces, zb, zt)) {
      const r = polySeg(poly, p.a, p.b);
      const d = r.d - p.t / 2;
      if (!best || d < best.d) {
        // move q from the centreline to the wall face, toward the item
        const vx = r.p[0] - r.q[0], vy = r.p[1] - r.q[1], L = Math.hypot(vx, vy);
        const q = L > 0.01 ? [r.q[0] + (vx / L) * p.t / 2, r.q[1] + (vy / L) * p.t / 2] : r.q;
        best = { d, p: r.p, q };
      }
    }
  }
  return best;
}

export function itemsOverlap(a, b, plan) {
  if (a.shape === "rug" || b.shape === "rug") return false;
  const [az0, az1] = itemZ(a, plan), [bz0, bz1] = itemZ(b, plan);
  if (az1 <= bz0 + 0.1 || bz1 <= az0 + 0.1) return false;
  const A = footprint(a), B = footprint(b);
  return A.some(pa => B.some(pb => convexOverlap(pa, pb)));
}

export function polyCentroid(poly) {
  let x = 0, y = 0;
  for (const p of poly) { x += p[0]; y += p[1]; }
  return [x / poly.length, y / poly.length];
}
