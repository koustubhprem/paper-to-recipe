import argparse
import os
import sqlite3
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

import tracing

DB_PATH = Path("data") / "recipes.db"
MODEL = "gemini-3.1-flash-lite"

INSTRUCTIONS = """Turn the question into a query over film properties.
property: the measured property the question ranks by, chosen from the allowed names.
If the question names no property (for example only "best", "top" or "strongest overall"), use tensile_strength.
polymer: a base polymer the question asks about, in lower case, or null for all films.
order: highest or lowest. For tensile strength, elongation and modulus, best means highest.
For permeability, solubility, swelling or moisture, best means lowest.
limit: how many films to return; 5 unless the question says otherwise."""


def property_names(conn):
    # names that actually occur in the db; "other" is too vague to rank by
    rows = conn.execute("SELECT DISTINCT name FROM properties WHERE name IS NOT NULL AND name != 'other'")
    return sorted(r[0] for r in rows)


def query_model(names):
    # the allowed property names come from the db, so the model can only pick real ones
    class PropertyQuery(BaseModel):
        property: Literal[tuple(names)]  # pyright: ignore[reportInvalidTypeForm]
        polymer: str | None = None
        order: Literal["highest", "lowest"]
        limit: int = Field(5, ge=1, le=20)

    return PropertyQuery


def parse_question(question, model_cls):
    # imported here so the direct mode works without the api
    from dotenv import load_dotenv
    from google import genai
    from google.genai import types

    load_dotenv(Path(__file__).parent / ".env")
    client = genai.Client(
        api_key=os.environ["GEMINI_API_KEY"],
        http_options=types.HttpOptions(timeout=60_000),
    )
    reply = tracing.generate(
        client, "sql_form",
        model=MODEL,
        contents=question,
        config=types.GenerateContentConfig(
            system_instruction=INSTRUCTIONS,
            response_mime_type="application/json",
            response_schema=model_cls,
        ),
    )
    return reply.parsed


def run_query(conn, q):
    # rows for this property and polymer, with a value we can rank
    where = "p.name = ? AND p.value IS NOT NULL"
    params = [q.property]
    if q.polymer:
        where += " AND LOWER(r.base_polymers) LIKE ?"
        params.append(f"%{q.polymer.lower()}%")
    base = f"FROM properties p JOIN recipes r ON r.pmcid = p.pmcid WHERE {where}"

    # converted properties rank on the standard value; others within their most common unit
    std_unit = conn.execute(f"SELECT p.unit_std {base} AND p.value_std IS NOT NULL LIMIT 1", params).fetchone()
    if std_unit:
        unit = std_unit[0]
        value_col, std_col = "p.value_std", "p.std_dev_std"
        unit_clause, unit_params = "p.value_std IS NOT NULL", []
        other_units = conn.execute(f"SELECT COUNT(*) {base} AND p.value_std IS NULL", params).fetchone()[0]
    else:
        units = conn.execute(f"SELECT p.unit, COUNT(*) {base} GROUP BY p.unit ORDER BY COUNT(*) DESC", params).fetchall()
        if not units:
            return None, [], 0, 0
        unit = units[0][0]
        value_col, std_col = "p.value", "p.std_dev"
        unit_clause = "p.unit IS NULL" if unit is None else "p.unit = ?"
        unit_params = [] if unit is None else [unit]
        other_units = sum(n for u, n in units[1:])

    # flagged values stay in the db but are left out of rankings
    flagged = conn.execute(f"SELECT COUNT(*) {base} AND p.flag IS NOT NULL", params).fetchone()[0]

    direction = "DESC" if q.order == "highest" else "ASC"
    rows = conn.execute(
        f"""SELECT r.pmcid, r.code, r.base_polymers, p.name_reported, {value_col} AS value, {std_col} AS std_dev,
                   p.test_details, pa.title
            FROM properties p
            JOIN recipes r ON r.pmcid = p.pmcid
            JOIN papers pa ON pa.pmcid = p.pmcid
            WHERE {where} AND {unit_clause} AND p.flag IS NULL
            ORDER BY {value_col} {direction}
            LIMIT ?""",
        params + unit_params + [q.limit],
    ).fetchall()
    return unit, rows, other_units, flagged


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("question", nargs="?", help="question in plain English (uses the api)")
    parser.add_argument("--property", help="skip the api: property name, e.g. tensile_strength")
    parser.add_argument("--polymer", help="skip the api: base polymer filter, e.g. chitosan")
    parser.add_argument("--order", choices=["highest", "lowest"], default="highest")
    parser.add_argument("--limit", type=int, default=5)
    args = parser.parse_args()

    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    model_cls = query_model(property_names(conn))

    # direct mode for testing, question mode for real use
    if args.property:
        q = model_cls(property=args.property, polymer=args.polymer, order=args.order, limit=args.limit)
    elif args.question:
        q = parse_question(args.question, model_cls)
    else:
        parser.error("give a question or --property")
    print(f"query: {q.model_dump()}")

    unit, rows, other_units, flagged = run_query(conn, q)
    if not rows:
        print("no matching films")
        return

    print(f"\n{q.order} {q.property} ({unit or 'no unit'}):")
    for i, r in enumerate(rows, start=1):
        value = f"{r['value']:g}" + (f" ± {r['std_dev']:g}" if r["std_dev"] is not None else "")
        print(f"{i}. {value}  {r['code']}  [{r['pmcid']}]  {r['base_polymers']}")
        print(f"   {r['title']}")
    if other_units:
        print(f"\n{other_units} values not converted to {unit} were left out")
    if flagged:
        print(f"{flagged} flagged values were left out (see properties.flag)")
    conn.close()


if __name__ == "__main__":
    main()