import argparse
import os
import re
import sqlite3
from pathlib import Path

import tracing

DB_PATH = Path("data") / "recipes.db"
MODEL = "gemini-3.1-flash-lite"
TOP_PAPERS = 5

STOPWORDS = {
    "the", "and", "for", "with", "what", "which", "how", "does", "are", "was", "were", "that",
    "this", "from", "into", "about", "have", "has", "can", "give", "show", "best", "film", "films",
    "made", "make", "use", "used", "using", "paper", "papers", "any", "all", "most", "more",
}

INSTRUCTIONS = """Answer the question using only the paper records below.
After every fact, cite the paper it came from in square brackets, like [PMC8124804].
If the records do not answer the question, say so. Do not use outside knowledge.
Keep values and units exactly as they appear in the records."""

RECIPE_NOTE = 'For each recipe, also say what the paper does not state, from its "Not stated in the paper" line.'
RANKING_NOTE = "This is a ranking: list the films in the order given, with their base polymers and values."


def fts_query(question):
    # keep meaningful words and search for any of them
    words = re.findall(r"[a-z0-9]+", question.lower())
    terms = [w for w in words if len(w) > 2 and w not in STOPWORDS]
    return " OR ".join(f'"{t}"' for t in dict.fromkeys(terms))


def find_papers(conn, question):
    # best-ranked rows from in-scope papers first; keep the first TOP_PAPERS distinct papers
    query = fts_query(question)
    if not query:
        return []
    rows = conn.execute(
        """SELECT pmcid FROM search
           WHERE search MATCH ? AND pmcid IN (SELECT pmcid FROM papers WHERE in_scope = 1)
           ORDER BY rank LIMIT 200""",
        (query,),
    ).fetchall()
    papers = []
    for (pmcid,) in rows:
        if pmcid not in papers:
            papers.append(pmcid)
        if len(papers) == TOP_PAPERS:
            break
    return papers


def fmt_value(p):
    # single value, range, or one-sided limit, with std dev when given
    if p["value"] is not None:
        text = f"{p['value']:g}"
        if p["std_dev"] is not None:
            text += f" ± {p['std_dev']:g}"
    elif p["value_min"] is not None and p["value_max"] is not None:
        text = f"{p['value_min']:g}–{p['value_max']:g}"
    elif p["value_min"] is not None:
        text = f"> {p['value_min']:g}"
    elif p["value_max"] is not None:
        text = f"< {p['value_max']:g}"
    else:
        text = "?"
    return f"{text} {p['unit'] or ''}".strip()


def paper_record(conn, pmcid):
    # one paper's recipe as plain text, labelled with its pmcid
    paper = conn.execute("SELECT * FROM papers WHERE pmcid = ?", (pmcid,)).fetchone()
    recipe = conn.execute("SELECT * FROM recipes WHERE pmcid = ?", (pmcid,)).fetchone()
    lines = [f"[{pmcid}] {paper['title'] or 'untitled'} ({paper['year'] or 'n.d.'})"]
    if recipe is None:
        lines.append(f"Out of scope: {paper['out_of_scope_reason']}")
        return "\n".join(lines)

    lines.append(f"Application: {paper['intended_application']}")
    lines.append(f"Best film: {recipe['code']} - {recipe['description']}")
    lines.append(f"Base polymers: {recipe['base_polymers']}")

    lines.append("Ingredients:")
    for i in conn.execute("SELECT * FROM ingredients WHERE pmcid = ? ORDER BY position", (pmcid,)):
        amount = f"{i['amount']:g} {i['unit'] or ''}".strip() if i["amount"] is not None else "amount not given"
        lines.append(f"  - {i['name']}: {amount} ({i['role']})")

    lines.append("Steps:")
    for s in conn.execute("SELECT * FROM steps WHERE pmcid = ? ORDER BY step_order", (pmcid,)):
        extra = []
        if s["temperature_c"] is not None:
            extra.append(f"{s['temperature_c']:g} °C")
        if s["duration_value"] is not None:
            extra.append(f"{s['duration_value']:g} {s['duration_unit']}")
        lines.append(f"  {s['step_order']}. {s['description']}" + (f" ({', '.join(extra)})" if extra else ""))

    lines.append("Properties:")
    for p in conn.execute("SELECT * FROM properties WHERE pmcid = ?", (pmcid,)):
        # test details tell repeated measurements apart (concentration, storage day...)
        details = f" [{p['test_details'][:80]}]" if p["test_details"] else ""
        flag = f" (doubtful: {p['flag']})" if p["flag"] else ""
        lines.append(f"  - {p['name_reported'] or p['name']}: {fmt_value(p)}{details}{flag}")

    gaps = [g["gap"] for g in conn.execute("SELECT gap FROM gaps WHERE pmcid = ?", (pmcid,))]
    if gaps:
        lines.append("Not stated in the paper: " + "; ".join(gaps))
    return "\n".join(lines)


def ask_gemini(question, context, note=""):
    # imported here so --context works without the api
    from dotenv import load_dotenv
    from google import genai
    from google.genai import types

    load_dotenv()
    client = genai.Client(
        api_key=os.environ["GEMINI_API_KEY"],
        http_options=types.HttpOptions(timeout=120_000),
    )
    reply = tracing.generate(
        client, "answer",
        model=MODEL,
        contents=f"Question: {question}\n\nPaper records:\n\n{context}",
        config=types.GenerateContentConfig(system_instruction=INSTRUCTIONS + (f"\n{note}" if note else "")),
    )
    return reply.text


def check_citations(answer, papers):
    # every cited id must be one of the retrieved papers, and there must be at least one
    cited = set(re.findall(r"PMC\d+", answer))
    problems = [f"cites {c}, which was not retrieved" for c in sorted(cited - set(papers))]
    if not cited:
        problems.append("no citations in the answer")
    return problems


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("question")
    parser.add_argument("--context", action="store_true", help="show the retrieved records, no api call")
    args = parser.parse_args()

    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row

    papers = find_papers(conn, args.question)
    if not papers:
        print("no matching papers")
        return
    context = "\n\n".join(paper_record(conn, p) for p in papers)

    if args.context:
        print(context)
        return

    answer = ask_gemini(args.question, context, RECIPE_NOTE)
    print(answer)

    # sources the answer can point to, then any citation problems
    print("\nSources:")
    for p in papers:
        row = conn.execute("SELECT title, doi FROM papers WHERE pmcid = ?", (p,)).fetchone()
        print(f"  {p}  {row['title']}  {row['doi'] or ''}")
    for problem in check_citations(answer, papers):
        print("WARN", problem)


if __name__ == "__main__":
    main()