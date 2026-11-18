"""Try scope rules on the benchmark walls and report precision / kept-recall per rule set.
Reads data/benchmark/<slug>/<sheet>_walls.json (written by markup_overlay.py)."""
import glob
import json
import math

PPF = {"1/8": 75 * 0.125, "1/4": 75 * 0.25}


def seg_dist(p, a, b):
    vx, vy = b[0] - a[0], b[1] - a[1]
    L2 = vx * vx + vy * vy or 1e-9
    t = max(0.0, min(1.0, ((p[0] - a[0]) * vx + (p[1] - a[1]) * vy) / L2))
    return math.hypot(p[0] - a[0] - t * vx, p[1] - a[1] - t * vy)


def clusters(walls, reach):
    """Union walls whose end touches another wall (within reach px). Returns cluster id per wall."""
    parent = list(range(len(walls)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    for i, w in enumerate(walls):
        for j, o in enumerate(walls):
            if i < j and any(seg_dist(p, *o["points"]) < reach for p in w["points"]) or \
               (i < j and any(seg_dist(p, *w["points"]) < reach for p in o["points"])):
                parent[find(i)] = find(j)
    return [find(i) for i in range(len(walls))]


def viewport_keep(walls, ppf, share=0.15):
    """Keep walls in big connected networks (the plan); drop small islands (tables, borders, legends)."""
    cid = clusters(walls, reach=ppf * 1.5)
    lf = {}
    for c, w in zip(cid, walls):
        lf[c] = lf.get(c, 0) + w["length_ft"]
    top = max(lf.values()) if lf else 0
    return [lf[c] >= share * top for c in cid]


RULES = {
    "none": lambda w: True,
    "thin<0.2": lambda w: (w.get("stroke_pt") or 0) >= 0.2,
    "grey": lambda w: (w.get("pen_lum") or 0) <= 0.05,
    "thick>12": lambda w: w["thickness_in"] <= 12,
}

files = sorted(glob.glob("/app/data/benchmark/*/*_walls.json"))
sheets = []
for f in files:
    walls = json.load(open(f))
    ppf = 75 * (0.25 if "A-104.00" in f and "p2" in f else 0.125)
    vp = viewport_keep(walls, ppf) if walls else []
    for w, k in zip(walls, vp):
        w["viewport"] = k
    sheets.append((f.split("/")[-2][:2] + ":" + f.split("/")[-1].split("_")[0], walls))

combos = [["none"], ["thin<0.2"], ["grey"], ["thick>12"], ["viewport"], ["thin<0.2", "grey"],
          ["thin<0.2", "grey", "thick>12"], ["thin<0.2", "grey", "viewport"], ["thin<0.2", "grey", "thick>12", "viewport"]]
print(f"{'rules':40s} {'precision':>9s} {'in-scope LF kept':>17s} {'LF kept':>8s}")
for combo in combos:
    tot_in = tot_all = kept_in = kept_all = 0.0
    for _, walls in sheets:
        for w in walls:
            ok = all((w["viewport"] if r == "viewport" else RULES[r](w)) for r in combo)
            tot_all += w["length_ft"]
            tot_in += w["length_ft"] if w["in_scope"] else 0
            if ok:
                kept_all += w["length_ft"]
                kept_in += w["length_ft"] if w["in_scope"] else 0
    print(f"{'+'.join(combo):40s} {kept_in / kept_all:9.1%} {kept_in / tot_in:17.1%} {kept_all:8.0f}")
print("\nPer sheet, all four rules:")
for name, walls in sheets:
    ok = [w for w in walls if w["viewport"] and all(RULES[r](w) for r in ("thin<0.2", "grey", "thick>12"))]
    a = sum(w["length_ft"] for w in walls); ai = sum(w["length_ft"] for w in walls if w["in_scope"])
    k = sum(w["length_ft"] for w in ok); ki = sum(w["length_ft"] for w in ok if w["in_scope"])
    print(f"  {name:12s} precision {ai / a if a else 0:5.1%} -> {ki / k if k else 0:5.1%}   in-scope kept {ki / ai if ai else 0:5.1%}   LF {a:5.0f} -> {k:5.0f}")
