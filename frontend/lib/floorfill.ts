import type { Point } from "./types";

/**
 * "Fill floor": the room around a clicked point, found from the drawing itself.
 * The printed lines of the plan and the walls the estimator traced are barriers; the fill spreads from the click
 * until it meets them. A room that is not closed (an open doorway with no wall across it) leaks, and then nothing is
 * filled: the estimator traces a wall across the gap and tries again.
 */

const MAX_SIDE = 1500; // the plan is looked at this big at most, so a click answers fast
const DARK = 150; // brightness below this is ink (a wall, a line, a dimension)
const MAX_SHARE = 0.45; // a region bigger than this share of the sheet is the whole sheet, not a room
const DX = [1, 1, 0, -1, -1, -1, 0, 1];
const DY = [0, 1, 1, 1, 0, -1, -1, -1];

export type FloorResult = { points: Point[] } | { error: string };

function simplify(points: Point[], tolerance: number): Point[] {
  if (points.length < 4) return points;
  const keep = new Array(points.length).fill(false);
  keep[0] = keep[points.length - 1] = true;
  const stack: [number, number][] = [[0, points.length - 1]];
  while (stack.length) {
    const [a, b] = stack.pop()!;
    let far = -1;
    let max = tolerance;
    const [ax, ay] = points[a];
    const [bx, by] = points[b];
    const len = Math.hypot(bx - ax, by - ay) || 1;
    for (let i = a + 1; i < b; i++) {
      const d = Math.abs((by - ay) * points[i][0] - (bx - ax) * points[i][1] + bx * ay - by * ax) / len;
      if (d > max) { max = d; far = i; }
    }
    if (far >= 0) { keep[far] = true; stack.push([a, far], [far, b]); }
  }
  return points.filter((_, i) => keep[i]);
}

/** The closed outline moved outward by `d`, corner by corner (so the fill's own 1-pixel margin does not shrink the area). */
function grow(points: Point[], d: number): Point[] {
  const n = points.length;
  let twice = 0;
  for (let i = 0; i < n; i++) {
    const [x1, y1] = points[i];
    const [x2, y2] = points[(i + 1) % n];
    twice += x1 * y2 - x2 * y1;
  }
  const out = twice > 0 ? 1 : -1;
  const normal = (a: Point, b: Point): Point => {
    const dx = b[0] - a[0], dy = b[1] - a[1], len = Math.hypot(dx, dy) || 1;
    return out > 0 ? [dy / len, -dx / len] : [-dy / len, dx / len];
  };
  return points.map((p, i) => {
    const a = normal(points[(i + n - 1) % n], p);
    const b = normal(p, points[(i + 1) % n]);
    let nx = a[0] + b[0], ny = a[1] + b[1];
    const len = Math.hypot(nx, ny);
    if (len < 1e-6) { nx = a[0]; ny = a[1]; } else { nx /= len; ny /= len; }
    const miter = Math.max(0.5, nx * a[0] + ny * a[1]);
    return [p[0] + (nx * d) / miter, p[1] + (ny * d) / miter] as Point;
  });
}

export function floodRoom(img: HTMLImageElement, width: number, height: number, walls: Point[][], at: Point): FloorResult {
  const s = Math.min(1, MAX_SIDE / Math.max(width, height));
  const w = Math.max(2, Math.round(width * s));
  const h = Math.max(2, Math.round(height * s));
  const canvas = document.createElement("canvas");
  canvas.width = w;
  canvas.height = h;
  const ctx = canvas.getContext("2d", { willReadFrequently: true });
  if (!ctx) return { error: "This browser cannot read the drawing." };
  ctx.fillStyle = "#fff";
  ctx.fillRect(0, 0, w, h);
  ctx.drawImage(img, 0, 0, w, h);
  ctx.strokeStyle = "#000";
  ctx.lineWidth = Math.max(3, 4 * s + 2);
  ctx.lineCap = "round";
  ctx.lineJoin = "round";
  for (const wall of walls) {
    if (wall.length < 2) continue;
    ctx.beginPath();
    wall.forEach((p, i) => (i ? ctx.lineTo(p[0] * s, p[1] * s) : ctx.moveTo(p[0] * s, p[1] * s)));
    ctx.stroke();
  }
  const rgba = ctx.getImageData(0, 0, w, h).data;
  const ink = new Uint8Array(w * h);
  for (let i = 0; i < w * h; i++) {
    const lum = 0.299 * rgba[i * 4] + 0.587 * rgba[i * 4 + 1] + 0.114 * rgba[i * 4 + 2];
    ink[i] = rgba[i * 4 + 3] > 20 && lum < DARK ? 1 : 0;
  }
  // Thicken the lines by one pixel so a hairline gap in a printed wall does not leak.
  const wall = new Uint8Array(w * h);
  for (let y = 0; y < h; y++) {
    for (let x = 0; x < w; x++) {
      if (!ink[y * w + x]) continue;
      for (let dy = -1; dy <= 1; dy++) for (let dx = -1; dx <= 1; dx++) {
        const nx = x + dx, ny = y + dy;
        if (nx >= 0 && ny >= 0 && nx < w && ny < h) wall[ny * w + nx] = 1;
      }
    }
  }

  let sx = Math.round(at[0] * s);
  let sy = Math.round(at[1] * s);
  if (sx < 0 || sy < 0 || sx >= w || sy >= h) return { error: "Click inside the sheet." };
  if (wall[sy * w + sx]) { // clicked on a line: use the nearest open pixel
    let found = false;
    for (let r = 1; r <= 8 && !found; r++) {
      for (let dy = -r; dy <= r && !found; dy++) for (let dx = -r; dx <= r && !found; dx++) {
        const nx = sx + dx, ny = sy + dy;
        if (nx >= 0 && ny >= 0 && nx < w && ny < h && !wall[ny * w + nx]) { sx = nx; sy = ny; found = true; }
      }
    }
    if (!found) return { error: "Click inside the room, not on a wall line." };
  }

  const mask = new Uint8Array(w * h);
  const stack = [sy * w + sx];
  mask[sy * w + sx] = 1;
  let count = 0;
  let touchesEdge = false;
  while (stack.length) {
    const i = stack.pop()!;
    count++;
    const x = i % w, y = (i - x) / w;
    if (x === 0 || y === 0 || x === w - 1 || y === h - 1) touchesEdge = true;
    if (count > w * h * MAX_SHARE) break;
    if (x > 0 && !mask[i - 1] && !wall[i - 1]) { mask[i - 1] = 1; stack.push(i - 1); }
    if (x < w - 1 && !mask[i + 1] && !wall[i + 1]) { mask[i + 1] = 1; stack.push(i + 1); }
    if (y > 0 && !mask[i - w] && !wall[i - w]) { mask[i - w] = 1; stack.push(i - w); }
    if (y < h - 1 && !mask[i + w] && !wall[i + w]) { mask[i + w] = 1; stack.push(i + w); }
  }
  if (count > w * h * MAX_SHARE || touchesEdge) {
    return { error: "This space is not closed (a doorway or gap lets the fill escape). Trace a wall across the gap, then fill again." };
  }
  if (count < 30) return { error: "That space is too small to be a room." };

  // Walk round the edge of the filled region (Moore neighbour tracing), then keep only the corners.
  let x0 = -1, y0 = -1;
  for (let y = 0; y < h && y0 < 0; y++) for (let x = 0; x < w; x++) if (mask[y * w + x]) { x0 = x; y0 = y; break; }
  const inside = (x: number, y: number) => x >= 0 && y >= 0 && x < w && y < h && mask[y * w + x] === 1;
  const edge: Point[] = [];
  let x = x0, y = y0, d = 4;
  for (let guard = 0; guard < w * h * 4; guard++) {
    edge.push([x, y]);
    let moved = false;
    for (let k = 0; k < 8; k++) {
      const nd = (d + k) % 8;
      const nx = x + DX[nd], ny = y + DY[nd];
      if (inside(nx, ny)) { x = nx; y = ny; d = (nd + 6) % 8; moved = true; break; }
    }
    if (!moved || (x === x0 && y === y0)) break;
  }
  // The outline runs through the middle of the edge pixels, after the walls were thickened by a pixel: give both back.
  const corners = grow(simplify(edge, 1.6), 1.5).map((p) => [(p[0] + 0.5) / s, (p[1] + 0.5) / s] as Point);
  if (corners.length < 3) return { error: "Could not outline that space." };
  return { points: corners };
}
