import csv
import sqlite3
from pathlib import Path

DB_PATH = Path("data") / "recipes.db"
OUT_PATH = Path("data") / "units_review.csv"

SQL = """SELECT name, unit, COUNT(*) AS n, MIN(value) AS low, MAX(value) AS high, MIN(pmcid) AS example
         FROM properties
         WHERE name IS NOT NULL AND value IS NOT NULL
         GROUP BY name, unit
         ORDER BY name, n DESC"""


def main():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    rows = conn.execute(SQL).fetchall()
    conn.close()

    # one block per property, main unit first
    by_prop = {}
    for r in rows:
        by_prop.setdefault(r["name"], []).append(r)
    for name, items in by_prop.items():
        total = sum(r["n"] for r in items)
        print(f"\n{name}  ({total} values, {len(items)} units)")
        for r in items:
            unit = r["unit"] if r["unit"] is not None else "(no unit)"
            print(f"  {r['n']:>4}  {unit:<45} {r['low']:>12g} to {r['high']:<12g} e.g. {r['example']}")

    # full list for sorting and notes in Excel
    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    with OUT_PATH.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f)
        writer.writerow(["property", "unit", "values", "min", "max", "example_pmcid", "decision"])
        for r in rows:
            writer.writerow([r["name"], r["unit"], r["n"], r["low"], r["high"], r["example"], ""])
    print(f"\nSaved {len(rows)} rows to {OUT_PATH}")


if __name__ == "__main__":
    main()