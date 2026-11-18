"""Compare drawing features of our walls that the estimator took off vs the ones they did not.
Reads data/benchmark/<slug>/<sheet>_walls.json written by markup_overlay.py."""
import glob
import json

import numpy as np

rows = []
for f in sorted(glob.glob("/app/data/benchmark/*/*_walls.json")):
    for w in json.load(open(f)):
        rows.append((f.split("/")[-2][:2] + ":" + f.split("/")[-1].split("_")[0], w))
print(f"{len(rows)} walls on {len({r[0] for r in rows})} sheets")
for name, key in (("pen width pt", "stroke_pt"), ("pen lightness", "pen_lum"), ("thickness in", "thickness_in"), ("length ft", "length_ft")):
    for scope in (True, False):
        v = np.array([w.get(key) or 0 for _, w in rows if w["in_scope"] == scope], float)
        lf = np.array([w["length_ft"] for _, w in rows if w["in_scope"] == scope])
        if v.size:
            q = np.percentile(v, [10, 25, 50, 75, 90])
            print(f"{name:14s} {'IN ' if scope else 'OUT'} n={v.size:4d} LF={lf.sum():7.0f}  p10/25/50/75/90 = {np.round(q, 2)}")
# LF share by pen width bucket
print("\nLF by pen width (in scope / total):")
for lo, hi in ((0, .2), (.2, .35), (.35, .5), (.5, .8), (.8, 1.5), (1.5, 99)):
    sel = [w for _, w in rows if lo <= (w.get("stroke_pt") or 0) < hi]
    tot = sum(w["length_ft"] for w in sel); inn = sum(w["length_ft"] for w in sel if w["in_scope"])
    print(f"  {lo:4}-{hi:<4} pt: {inn:6.0f} / {tot:6.0f}  ({inn / tot:.0%})" if tot else f"  {lo}-{hi}: none")
print("\nLF by pen lightness:")
for lo, hi in ((0, .05), (.05, .3), (.3, .6), (.6, 1.01)):
    sel = [w for _, w in rows if lo <= (w.get("pen_lum") or 0) < hi]
    tot = sum(w["length_ft"] for w in sel); inn = sum(w["length_ft"] for w in sel if w["in_scope"])
    print(f"  {lo}-{hi}: {inn:6.0f} / {tot:6.0f}  ({inn / tot:.0%})" if tot else f"  {lo}-{hi}: none")
