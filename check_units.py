import re
import sqlite3

# units with a positive power of ten, likely a lost minus sign in a superscript
SUSPECT = re.compile(r"(^|[×x·∙]\s*)10(1[0-9]|9)\b")

conn = sqlite3.connect("data/recipes.db")
rows = conn.execute("SELECT pmcid, name, value, unit_raw FROM properties WHERE unit_raw IS NOT NULL")
for pmcid, name, value, unit in rows:
    if SUSPECT.search(unit):
        print(pmcid, name, value, unit, sep="  |  ")
conn.close()