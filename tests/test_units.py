import sqlite3

# how many values of each converted property now have a standard value
conn = sqlite3.connect("data/recipes.db")
rows = conn.execute(
    """SELECT name, COUNT(value_std), COUNT(*), unit_std
       FROM properties
       WHERE name IN ('tensile_strength', 'youngs_modulus', 'thickness', 'elongation_at_break', 'water_vapour_permeability')
       GROUP BY name"""
).fetchall()
for name, converted, total, unit in rows:
    print(f"{name:<28}{converted:>4} of {total:<4} converted to {unit}")

# values flagged by the range check
flagged = conn.execute(
    "SELECT name, pmcid, value, unit, flag FROM properties WHERE flag LIKE '%usual range%' ORDER BY name"
).fetchall()
print(f"\n{len(flagged)} values outside the usual range:")
for name, pmcid, value, unit, flag in flagged:
    print(f"  {name:<28}{pmcid:<14}{value:g} {unit}")
conn.close()