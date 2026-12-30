import argparse
import os
import sqlite3
from pathlib import Path
from typing import Literal, TypedDict

from langgraph.graph import END, START, StateGraph
from pydantic import BaseModel

import rag
import sql_query
import chunks
import tracing

MAX_RETRIES = 1
COMPARE_TOP = 5
GRAPH_PNG = Path("docs") / "figures" / "agent_graph.png"
ABOUT_PATH = Path(__file__).parent / "docs" / "about.md"
README_PATH = Path(__file__).parent / "README.md"
MAX_ABOUT_CHARS = 20_000

ROUTE_INSTRUCTIONS = """Decide how to answer a question about bio-based film recipes.
sql: the question ranks or compares films by a measured property (highest, lowest, strongest, best barrier, top 5).
explain: the question asks why or how something happens, such as the effect of an ingredient or the reason a property changes.
about: the question is about this project or tool itself, such as what it covers, where the data comes from, how accurate it is, or who made it.
search: anything else, such as how to make a film, which films use an ingredient, or what a paper did."""

EXPLAIN_NOTE = "These are excerpts from the papers. Explain using them, say which paper each point comes from, and say so if the papers disagree."

ABOUT_NOTE = """This question is about the project itself. Answer from the project description and the live figures only.
Use plain language for a non-technical reader. Do not give install or command-line steps unless asked.
No paper citations are needed. If the description does not answer the question, say so."""

ABOUT_FALLBACK = "Paper to Recipe turns open-access research papers on bio-based packaging films into structured recipes and answers questions over them, citing each source paper."

Route = Literal["sql", "explain", "about", "search"]


class State(TypedDict, total=False):
    question: str
    route: str
    context: str
    papers: list[str]
    answer: str
    note: str
    problems: list[str]
    retries: int


class RouteChoice(BaseModel):
    route: Route


def connect():
    conn = sqlite3.connect(rag.DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def route_node(state):
    # skip the api when the route was given on the command line
    if state.get("route"):
        return {}
    from dotenv import load_dotenv
    from google import genai
    from google.genai import types

    load_dotenv(Path(__file__).parent / ".env")
    client = genai.Client(api_key=os.environ["GEMINI_API_KEY"], http_options=types.HttpOptions(timeout=60_000))
    reply = tracing.generate(
        client, "route",
        model=rag.MODEL,
        contents=state["question"],
        config=types.GenerateContentConfig(
            system_instruction=ROUTE_INSTRUCTIONS,
            response_mime_type="application/json",
            response_schema=RouteChoice,
        ),
    )
    return {"route": reply.parsed.route}


def compare_table(conn, papers, codes):
    # properties measured for at least two of the ranked films, each in its standard or most common unit
    marks = ",".join("?" * len(papers))
    rows = conn.execute(
        f"""SELECT pmcid, name, COALESCE(value_std, value) AS value, COALESCE(unit_std, unit) AS unit, flag
            FROM properties
            WHERE pmcid IN ({marks}) AND value IS NOT NULL AND name != 'other'""",
        papers,
    ).fetchall()
    by_name = {}
    for r in rows:
        by_name.setdefault(r["name"], []).append(r)

    lines = ["Comparison table (- means not measured or in another unit):"]
    lines.append(" | ".join(["property"] + [f"{codes[p]} [{p}]" for p in papers]))
    for name, items in sorted(by_name.items()):
        if len({r["pmcid"] for r in items}) < 2:
            continue
        units = [r["unit"] for r in items]
        unit = max(set(units), key=units.count)
        cells = []
        for p in papers:
            hit = next((r for r in items if r["pmcid"] == p and r["unit"] == unit), None)
            if hit is None:
                cells.append("-")
            else:
                cells.append(f"{hit['value']:g}" + (" (doubtful)" if hit["flag"] else ""))
        lines.append(" | ".join([f"{name} ({unit or 'no unit'})"] + cells))
    return "\n".join(lines)


def sql_node(state):
    # ranked rows for the property, a comparison table, and the full records of the ranked papers
    conn = connect()
    model_cls = sql_query.query_model(sql_query.property_names(conn))
    q = sql_query.parse_question(state["question"], model_cls)
    unit, rows, other_units, flagged = sql_query.run_query(conn, q)
    if not rows:
        conn.close()
        return {"papers": []}

    lines = [
        f"Ranking by {q.order} {q.property} ({unit or 'no unit'}); {other_units} values in other units were not compared; "
        f"{flagged} doubtful values were left out."
    ]
    for i, r in enumerate(rows, start=1):
        std = f" ± {r['std_dev']:g}" if r["std_dev"] is not None else ""
        lines.append(f"{i}. [{r['pmcid']}] {r['code']}: {r['value']:g}{std} {unit or ''} ({r['base_polymers']})")
    papers = list(dict.fromkeys(r["pmcid"] for r in rows))
    codes = {r["pmcid"]: r["code"] for r in rows}
    top = papers[:COMPARE_TOP]
    table = compare_table(conn, top, codes)
    records = [rag.paper_record(conn, p) for p in top]
    conn.close()

    # note printed by code: which property ranked the films and what was left out
    parts = [f"{n} {what}" for n, what in [(other_units, "values in other units"), (flagged, "doubtful values")] if n]
    note = f"Ranked by {q.property}, compared in {unit or 'no unit'}" + (f"; {' and '.join(parts)} were left out." if parts else ".")
    if len(rows) < q.limit and other_units > len(rows):
        note += f" Only {len(rows)} values share one unit; papers report {q.property} in many units, so most could not be ranked."
    context = "\n".join(lines) + "\n\n" + table + "\n\n" + "\n\n".join(records)
    return {"papers": papers, "context": context, "note": note}


def search_node(state):
    # word search over the recipes, as in rag.py
    conn = connect()
    papers = rag.find_papers(conn, state["question"])
    context = "\n\n".join(rag.paper_record(conn, p) for p in papers)
    conn.close()
    return {"route": "search", "papers": papers, "context": context}


def explain_node(state):
    # paper text: the best-matching paragraphs and tables, at most two per paper
    conn = connect()
    rows = chunks.find_chunks(conn, state["question"])
    conn.close()
    if not rows:
        return {"papers": []}
    blocks = [f"[{pmcid}] {section} ({kind})\n{text}" for _, pmcid, section, kind, text in rows]
    papers = list(dict.fromkeys(r[1] for r in rows))
    return {"papers": papers, "context": "\n\n".join(blocks)}


def live_figures(conn):
    # counts read from the database, so they stay right when the data changes
    papers, recipes = conn.execute("SELECT COUNT(*), SUM(in_scope) FROM papers").fetchone()
    first, last = conn.execute("SELECT MIN(year), MAX(year) FROM papers").fetchone()
    families = conn.execute(
        "SELECT family, COUNT(*) FROM papers WHERE in_scope = 1 GROUP BY family ORDER BY family"
    ).fetchall()
    props = conn.execute(
        "SELECT name, COUNT(DISTINCT pmcid) AS n FROM properties WHERE name != 'other' GROUP BY name ORDER BY n DESC LIMIT 10"
    ).fetchall()
    lines = [
        f"Papers read: {papers}. Recipes extracted: {recipes}. Publication years: {first} to {last}.",
        "Recipes per family: " + ", ".join(f"{f} {n}" for f, n in families) + ".",
        "Most measured properties (recipes with a value): " + ", ".join(f"{p['name']} {p['n']}" for p in props) + ".",
    ]
    return "\n".join(lines)


def about_node(state):
    # project description from about.md (README if missing) plus live figures
    if ABOUT_PATH.exists():
        description = ABOUT_PATH.read_text(encoding="utf-8")
    elif README_PATH.exists():
        description = README_PATH.read_text(encoding="utf-8")[:MAX_ABOUT_CHARS]
    else:
        description = ABOUT_FALLBACK
    conn = connect()
    figures = live_figures(conn)
    conn.close()
    context = f"Project description:\n{description}\n\nLive figures from the database:\n{figures}"
    return {"papers": [], "context": context}


def answer_node(state):
    # each route gets its own extra instruction; on a retry, the citation problems are passed back
    question = state["question"]
    if state.get("problems"):
        question += "\n\nYour previous answer had these problems; fix them: " + "; ".join(state["problems"])
    note = {"sql": rag.RANKING_NOTE, "explain": EXPLAIN_NOTE, "about": ABOUT_NOTE}.get(state["route"], rag.RECIPE_NOTE)
    return {"answer": rag.ask_gemini(question, state["context"], note)}


def check_node(state):
    problems = rag.check_citations(state["answer"], state["papers"])
    retries = state.get("retries", 0) + (1 if problems else 0)
    return {"problems": problems, "retries": retries}


def after_route(state):
    return state["route"]


def after_sql(state):
    # no rows for that property: fall back to word search
    return "answer" if state.get("papers") else "search"


def after_explain(state):
    # no matching paper text: fall back to the recipe search
    return "answer" if state.get("papers") else "search"


def after_search(state):
    return "answer" if state.get("papers") else END


def after_answer(state):
    # about answers cite no papers, so they skip the citation check
    return END if state["route"] == "about" else "check"


def after_check(state):
    if state["problems"] and state["retries"] <= MAX_RETRIES:
        return "answer"
    return END


def build_graph():
    graph = StateGraph(State)
    graph.add_node("route", route_node)
    graph.add_node("sql", sql_node)
    graph.add_node("explain", explain_node)
    graph.add_node("about", about_node)
    graph.add_node("search", search_node)
    graph.add_node("answer", answer_node)
    graph.add_node("check", check_node)

    graph.add_edge(START, "route")
    graph.add_conditional_edges(
        "route", after_route, {"sql": "sql", "explain": "explain", "about": "about", "search": "search"}
    )
    graph.add_conditional_edges("sql", after_sql, {"answer": "answer", "search": "search"})
    graph.add_conditional_edges("explain", after_explain, {"answer": "answer", "search": "search"})
    graph.add_conditional_edges("search", after_search, {"answer": "answer", END: END})
    graph.add_edge("about", "answer")
    graph.add_conditional_edges("answer", after_answer, {"check": "check", END: END})
    graph.add_conditional_edges("check", after_check, {"answer": "answer", END: END})
    return graph.compile()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("question", nargs="?")
    parser.add_argument("--route", choices=["sql", "explain", "about", "search"], help="skip the routing call")
    parser.add_argument("--graph", action="store_true", help="print the graph as mermaid and stop")
    parser.add_argument("--png", action="store_true", help="save the graph as a png and stop")
    args = parser.parse_args()

    app = build_graph()
    if args.graph:
        print(app.get_graph().draw_mermaid())
        return
    if args.png:
        # rendered by the mermaid.ink web service; only node names and edges are sent
        GRAPH_PNG.parent.mkdir(parents=True, exist_ok=True)
        GRAPH_PNG.write_bytes(app.get_graph().draw_mermaid_png())
        print(f"saved {GRAPH_PNG}")
        return
    if not args.question:
        parser.error("give a question")

    state = {"question": args.question}
    if args.route:
        state["route"] = args.route
    with tracing.question(args.question) as span:
        result = app.invoke(state)
        tracing.record(span, result)
    tracing.flush()

    if not result.get("answer"):
        print("no matching papers")
        return
    print(f"route: {result['route']}\n")
    print(result["answer"])
    # printed by code, so it always appears
    if result.get("note"):
        print(f"\nNote: {result['note']}")

    # sources the answer actually cites, then any citation problems left after the retry
    cited = [p for p in result["papers"] if p in result["answer"]]
    if cited:
        conn = connect()
        print("\nSources:")
        for p in cited:
            row = conn.execute("SELECT title, doi FROM papers WHERE pmcid = ?", (p,)).fetchone()
            print(f"  {p}  {row['title']}  {row['doi'] or ''}")
        conn.close()
    for problem in result.get("problems", []):
        print("WARN", problem)


if __name__ == "__main__":
    main()