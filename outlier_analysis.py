import argparse
import csv
import math
import sqlite3
import statistics as st
from collections import defaultdict
from pathlib import Path

DB = "data/recipes.db"
OUT = "data/outlier_candidates.csv"
REVIEW = Path("data/outlier_review.csv")
MIN_GROUP = 20
BANDS = [2.0, 2.5, 3.0, 3.5, 4.0, 5.0]
LABELS = ["<2", "2-2.5", "2.5-3", "3-3.5", "3.5-4", "4-5", ">5"]

# properties measured one consistent way; the others mix different measures
CORE = {"thickness", "tensile_strength", "elongation_at_break", "water_vapour_permeability",
        "water_solubility", "contact_angle", "youngs_modulus", "swelling",
        "moisture_content", "opacity"}

parser = argparse.ArgumentParser()
parser.add_argument("--cutoff", type=float, default=3.5)
parser.add_argument("--all", action="store_true", help="score every property, not just core ones")
args = parser.parse_args()

# values already reviewed are not shown again
reviewed = set()
if REVIEW.exists():
    with REVIEW.open(encoding="utf-8") as f:
        reviewed = {(r["pmcid"], r["property"]) for r in csv.DictReader(f)
                    if r["decision"] in ("keep", "flag")}

con = sqlite3.connect(DB)
rows = con.execute("""
    SELECT pmcid, name, COALESCE(value_std, value), COALESCE(unit_std, unit), quote
    FROM properties
    WHERE flag IS NULL AND COALESCE(value_std, value) > 0
""").fetchall()

# group by property and unit
groups = defaultdict(list)
for pmcid, name, value, unit, quote in rows:
    if args.all or name in CORE:
        groups[(name, unit)].append((pmcid, value, quote))

# robust z-score on log10 values within each group
scored = []
for (name, unit), items in groups.items():
    if len(items) < MIN_GROUP:
        continue
    logs = [math.log10(v) for _, v, _ in items]
    med = st.median(logs)
    mad = st.median(abs(x - med) for x in logs)
    if mad == 0:
        continue
    for pmcid, value, quote in items:
        z = 0.6745 * (math.log10(value) - med) / mad
        scored.append({"property": name, "unit": unit, "pmcid": pmcid, "value": value,
                       "median": 10 ** med, "z": z, "quote": quote})


def band(z):
    for label, edge in zip(LABELS, BANDS):
        if abs(z) < edge:
            return label
    return LABELS[-1]


# band table
print(f"{'property':<28}{'n':>5}" + "".join(f"{l:>7}" for l in LABELS))
total = defaultdict(int)
for prop in sorted({s["property"] for s in scored}):
    counts = defaultdict(int)
    subset = [s for s in scored if s["property"] == prop]
    for s in subset:
        counts[band(s["z"])] += 1
        total[band(s["z"])] += 1
    print(f"{prop:<28}{len(subset):>5}" + "".join(f"{counts[l]:>7}" for l in LABELS))
print(f"{'all':<28}{len(scored):>5}" + "".join(f"{total[l]:>7}" for l in LABELS))

# candidates per threshold
print()
for t in (2.5, 3.0, 3.5, 4.0):
    print(f"|z| > {t}: {sum(abs(s['z']) > t for s in scored)}")

# new candidates above the cutoff, plus a watch list just below it
new = [s for s in scored if (s["pmcid"], s["property"]) not in reviewed]
found = sorted([s for s in new if abs(s["z"]) > args.cutoff], key=lambda s: -abs(s["z"]))
watch = sorted([s for s in new if args.cutoff - 0.5 < abs(s["z"]) <= args.cutoff],
               key=lambda s: -abs(s["z"]))

print(f"\nTo review (|z| > {args.cutoff}):")
for s in found:
    print(f"  {s['property']:<26}{s['pmcid']:<13}{s['value']:<10.4g} median {s['median']:<8.3g} z={s['z']:+.1f}")
print(f"\nWatch ({args.cutoff - 0.5} < |z| <= {args.cutoff}):")
for s in watch:
    print(f"  {s['property']:<26}{s['pmcid']:<13}{s['value']:<10.4g} median {s['median']:<8.3g} z={s['z']:+.1f}")

with open(OUT, "w", newline="", encoding="utf-8") as f:
    w = csv.writer(f)
    w.writerow(["property", "unit", "pmcid", "value", "group_median", "z", "quote"])
    for s in found:
        w.writerow([s["property"], s["unit"], s["pmcid"], s["value"],
                    round(s["median"], 4), round(s["z"], 1), s["quote"]])
print(f"\n{len(found)} candidates written to {OUT}")
