import csv
import re
import sqlite3
import unicodedata
from pathlib import Path

DB_PATH = Path("data") / "recipes.db"
TABLE_PATH = Path("data") / "units_table.csv"
COLUMNS = ["property", "unit", "values", "min", "max", "example_pmcid", "factor", "target", "min_std", "max_std", "decision", "note"]

# water vapour permeability is stored in this unit, scaled so typical films read 0.1 to 10
WVP = "water_vapour_permeability"
WVP_UNIT = "× 10−10 g/(m·s·Pa)"
WVP_SHOW = 1e10
WVP_DIMS = (1, -1, -1, -1)

# simple properties: tidied unit -> factor to the standard unit
SIMPLE = {
    "tensile_strength": ("MPa", {"mpa": 1, "kpa": 1e-3, "gpa": 1e3, "pa": 1e-6, "n/mm2": 1, "kg/cm2": 0.0980665}),
    "youngs_modulus": ("MPa", {"mpa": 1, "kpa": 1e-3, "gpa": 1e3, "pa": 1e-6, "n/mm2": 1, "kg/cm2": 0.0980665}),
    "thickness": ("mm", {"mm": 1, "μm": 1e-3, "um": 1e-3, "nm": 1e-6, "cm": 10, "m": 1e3}),
    "elongation_at_break": ("%", {"%": 1}),
}
CONVERTED = list(SIMPLE) + [WVP]

# symbol (lower case) -> (factor to g, m, s or Pa, dimensions as mass, length, time, pressure)
PARTS = {
    "g": (1, (1, 0, 0, 0)), "kg": (1e3, (1, 0, 0, 0)), "mg": (1e-3, (1, 0, 0, 0)), "mol": (18.015, (1, 0, 0, 0)),
    "m": (1, (0, 1, 0, 0)), "cm": (1e-2, (0, 1, 0, 0)), "mm": (1e-3, (0, 1, 0, 0)),
    "μm": (1e-6, (0, 1, 0, 0)), "um": (1e-6, (0, 1, 0, 0)), "nm": (1e-9, (0, 1, 0, 0)),
    "s": (1, (0, 0, 1, 0)), "sec": (1, (0, 0, 1, 0)), "min": (60, (0, 0, 1, 0)),
    "h": (3600, (0, 0, 1, 0)), "hr": (3600, (0, 0, 1, 0)), "d": (86400, (0, 0, 1, 0)), "day": (86400, (0, 0, 1, 0)),
    "pa": (1, (0, 0, 0, 1)), "hpa": (100, (0, 0, 0, 1)), "kpa": (1e3, (0, 0, 0, 1)), "mpa": (1e6, (0, 0, 0, 1)),
    "bar": (1e5, (0, 0, 0, 1)), "atm": (101325, (0, 0, 0, 1)), "mmhg": (133.322, (0, 0, 0, 1)),
}

# rough ranges for bio-based films in the standard unit; outside means a likely unit error
PLAUSIBLE = {
    "tensile_strength": (0.01, 300),
    "youngs_modulus": (0.01, 20000),
    "thickness": (0.001, 5),
    "elongation_at_break": (0.1, 2000),
    WVP: (0.005, 100),
}

SCALE_START = re.compile(r"^[×xX·∙*]?\s*10\s*(-?\s*\d+)\s*")
SCALE_END = re.compile(r"\s*[×xX·∙*]\s*10\s*(-?\s*\d+)\s*$")
TOKEN = re.compile(r"([A-Za-zμ]+)(\s*-\s*\d+|\d+)?|(\S)")


def tidy(unit):
    # one spelling for minus signs, dots and brackets; markdown links reduced to their text
    u = unicodedata.normalize("NFKC", unit)
    u = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", u)
    u = u.replace("−", "-").replace("–", "-").replace("^", "").replace("H2O", "")
    u = re.sub(r"\(([^()]*)\)\s*-\s*1\b", r"/ \1", u)
    return u.strip()


def split_scale(u):
    # a "× 10-10" at the start or end of the unit; returns the scale and the rest
    scale = 1.0
    for pattern in (SCALE_START, SCALE_END):
        m = pattern.search(u)
        if m:
            scale *= 10.0 ** int(m.group(1).replace(" ", ""))
            u = u[: m.start()] + u[m.end():]
    return scale, u.strip()


def wvp_factor(unit):
    # factor from this unit to g/(m·s·Pa), or None if it does not parse to a permeability
    scale, rest = split_scale(tidy(unit))
    for sign in "·∙⋅*×()":
        rest = rest.replace(sign, " ")
    rest = re.sub(r"(?<![0-9])\.|\.(?![0-9])", " ", rest)
    rest = re.sub(r"-(?!\s*\d)", " ", rest)
    top, _, bottom = rest.partition("/")
    factor, dims = scale, [0, 0, 0, 0]
    for part, sign in [(top, 1), (bottom.replace("/", " "), -1)]:
        for sym, exp, stray in TOKEN.findall(part):
            if stray or sym.lower() not in PARTS:
                return None
            f, d = PARTS[sym.lower()]
            e = sign * int((exp or "1").replace(" ", ""))
            factor *= f ** e
            dims = [a + b * e for a, b in zip(dims, d)]
    return factor if tuple(dims) == WVP_DIMS else None


def suggest(name, unit):
    # a proposed (factor, standard unit) for review, or (None, None)
    if not unit:
        return None, None
    if name in SIMPLE:
        target, table = SIMPLE[name]
        scale, rest = split_scale(tidy(unit))
        f = table.get(rest.replace(" ", "").lower())
        return (f * scale, target) if f is not None else (None, None)
    if name == WVP:
        f = wvp_factor(unit)
        return (f * WVP_SHOW, WVP_UNIT) if f is not None else (None, None)
    return None, None


def in_range(name, value):
    low, high = PLAUSIBLE[name]
    return low <= value <= high


def range_flag(name, value_std):
    # a note when a converted value falls outside the plausible range
    if value_std is None or name not in PLAUSIBLE or in_range(name, value_std):
        return None
    low, high = PLAUSIBLE[name]
    return f"{value_std:g} is outside the usual range {low:g}-{high:g}; check the unit in the paper"


def load_table(path=TABLE_PATH):
    # reviewed conversions: (property, unit) -> (factor, standard unit), only rows marked convert
    if not path.exists():
        return {}
    with path.open(encoding="utf-8-sig", newline="") as f:
        return {
            (r["property"], r["unit"]): (float(r["factor"]), r["target"])
            for r in csv.DictReader(f)
            if r["decision"].strip().lower() == "convert" and r["factor"]
        }


def convert(table, name, unit):
    # (factor, standard unit) from the reviewed table, or (None, None)
    return table.get((name, unit or ""), (None, None))


def main():
    # write units_table.csv for review; decisions and notes already made are kept
    old = {}
    if TABLE_PATH.exists():
        with TABLE_PATH.open(encoding="utf-8-sig", newline="") as f:
            old = {(r["property"], r["unit"]): r for r in csv.DictReader(f)}

    conn = sqlite3.connect(DB_PATH)
    marks = ",".join("?" * len(CONVERTED))
    rows = conn.execute(
        f"""SELECT name, COALESCE(unit, ''), COUNT(*), MIN(value), MAX(value), MIN(pmcid) FROM properties
            WHERE name IN ({marks}) AND value IS NOT NULL GROUP BY name, unit ORDER BY name, 3 DESC""",
        CONVERTED,
    ).fetchall()
    conn.close()

    out, counts = [], {}
    for name, unit, n, low, high, example in rows:
        kept = old.get((name, unit))
        if kept and kept["decision"]:
            factor = float(kept["factor"]) if kept["factor"] else None
            target, decision, note = kept["target"], kept["decision"], kept["note"]
        else:
            factor, target = suggest(name, unit)
            if factor is None:
                decision, note = "skip", "not a recognised unit for this property"
            elif in_range(name, low * factor) or in_range(name, high * factor):
                ok = in_range(name, low * factor) and in_range(name, high * factor)
                decision, note = "convert", "" if ok else "some values outside the usual range; flagged one by one"
            else:
                decision, note = "check", "all values fall outside the usual range; unit may be wrong"
        counts[decision] = counts.get(decision, 0) + n
        out.append({
            "property": name, "unit": unit, "values": n, "min": low, "max": high, "example_pmcid": example,
            "factor": f"{factor:.6g}" if factor is not None else "", "target": target or "",
            "min_std": f"{low * factor:.4g}" if factor is not None else "",
            "max_std": f"{high * factor:.4g}" if factor is not None else "",
            "decision": decision, "note": note,
        })

    with TABLE_PATH.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=COLUMNS)
        writer.writeheader()
        writer.writerows(out)
    print(f"{len(out)} units written to {TABLE_PATH}")
    for decision, n in sorted(counts.items()):
        print(f"  {decision:<8} {n} values")


if __name__ == "__main__":
    main()