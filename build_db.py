import csv
import json
import re
import sqlite3
import unicodedata
from pathlib import Path

from chunks import add_chunks
from schema import PaperExtraction
from units import convert, load_table, range_flag


OUT_DIR = Path("data") / "extractions"
PAPERS_FILE = Path("data") / "papers.jsonl"
DB_PATH = Path("data") / "recipes.db"
UNIT_TABLE = load_table()

# ways gemini writes "no unit"; stored as NULL so they all match
NO_UNIT = {"", "-", "_", "none", "n/a", "na", "dimensionless", "unitless", "unknown", "not stated", "not reported", "not given"}

# spellings of the same unit, mapped to one form; only exact equivalents, no conversions
UNIT_ALIASES = {
    "Mpa": "MPa", "N/mm2": "MPa", "N mm−2": "MPa",
    "um": "μm", "Um": "μm",
    "1/mm": "mm−1", "A/mm": "mm−1", "A600/mm": "mm−1", "Abs/mm": "mm−1", "Abs600/mm": "mm−1",
    "Abs600 mm−1": "mm−1", "A·mm−1": "mm−1", "A.mm−1": "mm−1", "A mm−1": "mm−1", "AU/mm": "mm−1",
    "log (CFU/g)": "log CFU/g", "lg CFU/g": "log CFU/g", "lgCFU/g": "log CFU/g", "lg(CFU/g)": "log CFU/g",
    "lg (CFU/g)": "log CFU/g", "Log10 CFU/g": "log CFU/g", "log10 cfu/g": "log CFU/g",
    "log cfu/mL": "log CFU/mL", "Log CFU/mL": "log CFU/mL",
    "wt %": "wt%", "days": "day", "deg.": "°",
    "g cm−3": "g/cm3", "g·cm−3": "g/cm3", "g∙cm−3": "g/cm3", "g/cm−3": "g/cm3",
    "Ɵ": "°", "% w/w": "%",
}

TABLES = """
CREATE TABLE papers (
    pmcid TEXT PRIMARY KEY,
    title TEXT,
    doi TEXT,
    journal TEXT,
    year INTEGER,
    licence TEXT,
    family TEXT,
    in_scope INTEGER NOT NULL,
    out_of_scope_reason TEXT,
    intended_application TEXT,
    model TEXT,
    prompt_version TEXT,
    extracted_at TEXT
);

CREATE TABLE recipes (
    pmcid TEXT PRIMARY KEY REFERENCES papers(pmcid),
    code TEXT NOT NULL,
    description TEXT,
    is_control INTEGER,
    base_polymers TEXT,
    chosen_by TEXT,
    criterion TEXT,
    best_section TEXT,
    best_quote TEXT
);

CREATE TABLE ingredients (
    id INTEGER PRIMARY KEY,
    pmcid TEXT NOT NULL REFERENCES recipes(pmcid),
    position INTEGER,
    name TEXT,
    role TEXT,
    amount REAL,
    unit TEXT,
    basis TEXT,
    origin TEXT,
    feedstock TEXT,
    from_waste INTEGER,
    section TEXT,
    table_label TEXT,
    quote TEXT
);

CREATE TABLE steps (
    id INTEGER PRIMARY KEY,
    pmcid TEXT NOT NULL REFERENCES recipes(pmcid),
    step_order INTEGER,
    stage TEXT,
    type TEXT,
    description TEXT,
    temperature_c REAL,
    duration_value REAL,
    duration_unit TEXT,
    ph REAL,
    section TEXT,
    table_label TEXT,
    quote TEXT
);

CREATE TABLE properties (
    id INTEGER PRIMARY KEY,
    pmcid TEXT NOT NULL REFERENCES recipes(pmcid),
    name TEXT,
    name_reported TEXT,
    value REAL,
    value_min REAL,
    value_max REAL,
    std_dev REAL,
    n_samples INTEGER,
    unit TEXT,
    unit_raw TEXT,
    value_std REAL,
    std_dev_std REAL,
    unit_std TEXT,
    test_standard TEXT,
    test_details TEXT,
    rh_pct REAL,
    temperature_c REAL,
    flag TEXT,
    section TEXT,
    table_label TEXT,
    quote TEXT
);

CREATE TABLE gaps (
    id INTEGER PRIMARY KEY,
    pmcid TEXT NOT NULL REFERENCES recipes(pmcid),
    gap TEXT
);

CREATE VIRTUAL TABLE search USING fts5(pmcid UNINDEXED, kind UNINDEXED, text);
"""

# fills the search index from the loaded tables; IFNULL keeps a missing value from blanking the whole text
SEARCH = """
INSERT INTO search (pmcid, kind, text)
    SELECT pmcid, 'paper', IFNULL(title, '') || ' ' || IFNULL(intended_application, '') FROM papers;
INSERT INTO search (pmcid, kind, text)
    SELECT pmcid, 'recipe', code || ' ' || IFNULL(base_polymers, '') || ' ' || IFNULL(description, '') || ' ' || IFNULL(criterion, '') || ' ' || IFNULL(best_quote, '')
    FROM recipes;
INSERT INTO search (pmcid, kind, text)
    SELECT pmcid, 'ingredient', IFNULL(name, '') || ' ' || IFNULL(role, '') || ' ' || IFNULL(feedstock, '') || ' ' || IFNULL(quote, '')
    FROM ingredients;
INSERT INTO search (pmcid, kind, text)
    SELECT pmcid, 'step', IFNULL(description, '') || ' ' || IFNULL(quote, '') FROM steps;
INSERT INTO search (pmcid, kind, text)
    SELECT pmcid, 'property', IFNULL(name_reported, '') || ' ' || IFNULL(value, '') || ' ' || IFNULL(unit, '') || ' ' || IFNULL(quote, '')
    FROM properties;
"""


# units written as a table header ("WVP × 10^10"): the value was printed multiplied by 10^n,
# so the unit is restated with the usual negative exponent; value unchanged, checked by hand
UNIT_FIXES = {
    ("PMC11083475", "1010 g·m/m2⋅Pa·s"): "× 10−10 g·m/m2⋅Pa·s",
    ("PMC11511533", "× 1013 cm3∙m−1∙s−1∙Pa−1"): "× 10−13 cm3∙m−1∙s−1∙Pa−1",
    ("PMC12733185", "× 1010 (g/s·m·Pa)"): "× 10−10 (g/s·m·Pa)",
    ("PMC12733185", "× 109 (g/s·mm2)"): "× 10−9 (g/s·mm2)",
    ("PMC6696009", "1010 g mm h−1 cm−1 Pa−1"): "× 10−10 g mm h−1 cm−1 Pa−1",
    ("PMC9655154", "× 1010(g·m–1·s–1·Pa–1)"): "× 10−10 (g·m−1·s−1·Pa−1)",
    ("PMC9655154", "× 109(g·m–1·s–1)"): "× 10−9 (g·m−1·s−1)",
}

# values copied correctly from the paper but physically implausible; kept as written, marked for users
FLAGGED = {
    ("PMC9823535", "tensile_strength"): "398.64 MPa is implausible for an alginate film; likely a unit error in the paper",
}

# reviewed outliers from outlier_analysis.py: rows marked "flag" are left out of rankings
REVIEW = Path("data/outlier_review.csv")
if REVIEW.exists():
    with REVIEW.open(encoding="utf-8") as f:
        for row in csv.DictReader(f):
            if row["decision"] == "flag":
                FLAGGED[(row["pmcid"], row["property"])] = row["reason"]

def clean_unit(unit):
    # one spelling per unit: unicode tidied, minus signs unified, placeholders to NULL
    if unit is None:
        return None
    u = unicodedata.normalize("NFKC", unit).strip()
    u = u.replace("^", "")
    u = re.sub(r"[–-](?=\d)", "−", u)
    if u.lower() in NO_UNIT:
        return None
    return UNIT_ALIASES.get(u, u)


# paper details from the search step (title, journal, year...), keyed by pmcid
def load_paper_info():
    if not PAPERS_FILE.exists():
        return {}
    with PAPERS_FILE.open(encoding="utf-8") as f:
        rows = [json.loads(line) for line in f if line.strip()]
    return {row["pmcid"]: row for row in rows}


def insert_paper(conn, record, info):
    pmcid = record["pmcid"]
    ex = PaperExtraction.model_validate(record["extraction"])

    conn.execute(
        """INSERT INTO papers (pmcid, title, doi, journal, year, licence, family, in_scope,
                               out_of_scope_reason, intended_application, model, prompt_version, extracted_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (pmcid, info.get("title"), info.get("doi"), info.get("journal"), info.get("year"),
         info.get("licence"), info.get("family"), ex.in_scope, ex.out_of_scope_reason,
         ex.intended_application, record.get("model"), record.get("prompt_version"), record.get("extracted_at")),
    )
    if not ex.in_scope:
        return

    # only the best recipe is stored; pmcid is its key, so a paper can have only one recipe
    best = ex.best_recipes[0]
    recipe = next(r for r in ex.recipes if r.code == best.code)
    conn.execute(
        """INSERT INTO recipes (pmcid, code, description, is_control, base_polymers,
                                chosen_by, criterion, best_section, best_quote)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (pmcid, recipe.code, recipe.description, recipe.is_control, "; ".join(recipe.base_polymers),
         best.chosen_by, best.criterion, best.source.section, best.source.quote),
    )

    for position, ing in enumerate(recipe.ingredients, start=1):
        conn.execute(
            """INSERT INTO ingredients (pmcid, position, name, role, amount, unit, basis, origin,
                                        feedstock, from_waste, section, table_label, quote)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (pmcid, position, ing.name, ing.role, ing.amount, ing.unit, ing.basis, ing.origin,
             ing.feedstock, ing.from_waste, ing.source.section, ing.source.table_label, ing.source.quote),
        )

    for step in ex.steps_for(best.code):
        conn.execute(
            """INSERT INTO steps (pmcid, step_order, stage, type, description, temperature_c,
                                  duration_value, duration_unit, ph, section, table_label, quote)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (pmcid, step.order, step.stage, step.type, step.description, step.temperature_c,
             step.duration_value, step.duration_unit, step.ph, step.source.section,
             step.source.table_label, step.source.quote),
        )

    for prop in recipe.properties:
        # cleaned unit, then the value in the property's standard unit if the reviewed table says so
        unit = UNIT_FIXES.get((pmcid, prop.unit), clean_unit(prop.unit))
        factor, unit_std = convert(UNIT_TABLE, prop.name, unit)
        value_std = prop.value * factor if factor is not None and prop.value is not None else None
        std_std = prop.std_dev * factor if factor is not None and prop.std_dev is not None else None
        # hand-written flag first, otherwise a flag when the converted value is implausible
        flag = FLAGGED.get((pmcid, prop.name)) or range_flag(prop.name, value_std)
        conn.execute(
            """INSERT INTO properties (pmcid, name, name_reported, value, value_min, value_max, std_dev,
                                       n_samples, unit, unit_raw, value_std, std_dev_std, unit_std,
                                       test_standard, test_details, rh_pct, temperature_c,
                                       flag, section, table_label, quote)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (pmcid, prop.name, prop.name_reported, prop.value, prop.value_min, prop.value_max,
             prop.std_dev, prop.n_samples, unit, prop.unit, value_std, std_std, unit_std,
             prop.test_standard, prop.test_details, prop.rh_pct, prop.temperature_c,
             flag, prop.source.section, prop.source.table_label, prop.source.quote),
        )

    for gap in recipe.gaps:
        conn.execute("INSERT INTO gaps (pmcid, gap) VALUES (?, ?)", (pmcid, gap))


def main():
    files = sorted(OUT_DIR.glob("PMC*.json"))
    if not files:
        print(f"no extractions found in {OUT_DIR}")
        return
    info = load_paper_info()

    # rebuilt from scratch every run, so it always matches the extraction files
    DB_PATH.unlink(missing_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(TABLES)

    # one transaction per paper: a bad file is rolled back and skipped, the rest still load
    skipped = []
    for path in files:
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
            with conn:
                insert_paper(conn, record, info.get(record["pmcid"], {}))
        except Exception as e:
            skipped.append((path.stem, f"{type(e).__name__}: {str(e).splitlines()[0][:100]}"))

    # fill the search index from the tables just loaded
    conn.executescript(SEARCH)

    # paper text, split into paragraphs and tables, for "why" questions
    _, _, no_chunks = add_chunks(conn)

    for table in ["papers", "recipes", "ingredients", "steps", "properties", "gaps", "search", "chunks"]:
        count = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        print(f"{table:<12} {count}")
    conn.close()

    # papers without chunks, then papers that could not be loaded
    if no_chunks:
        print(f"\nno chunks for {len(no_chunks)} papers:")
        for pmcid, reason in no_chunks:
            print(f"  {pmcid}  {reason}")
    if skipped:
        print(f"\nskipped {len(skipped)} papers:")
        for pmcid, reason in skipped:
            print(f"  {pmcid}  {reason}")
    print(f"\nsaved {DB_PATH}")


if __name__ == "__main__":
    main()