import json
import os
import sqlite3
import urllib.request
import uuid
from datetime import date
from pathlib import Path

import streamlit as st

DB_PATH = Path("data") / "recipes.db"
USAGE_PATH = Path("data") / "usage.json"
MAX_PER_SESSION = 5
MAX_PER_DAY = 150

EXAMPLES = [
    "Which starch film stretches the most before breaking?",
    "How do I make an edible film from fruit or vegetable waste?",
    "Why does adding glycerol make films more flexible?",
]


def secret(name):
    # streamlit secrets in the cloud, environment or .env locally
    try:
        return st.secrets[name]
    except Exception:
        return os.environ.get(name)


def ensure_db():
    # in the cloud the database is downloaded from the GitHub release on first start
    if DB_PATH.exists():
        return True
    url = secret("DB_URL")
    if not url:
        return False
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    urllib.request.urlretrieve(url, DB_PATH)
    return True


def used_today():
    # one small file holds today's count of answered questions
    try:
        usage = json.loads(USAGE_PATH.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return 0
    return usage["count"] if usage.get("date") == str(date.today()) else 0


def count_use():
    USAGE_PATH.parent.mkdir(parents=True, exist_ok=True)
    USAGE_PATH.write_text(json.dumps({"date": str(date.today()), "count": used_today() + 1}))


@st.cache_data(ttl=24 * 3600, show_spinner=False)
def answer(question, _session=None):
    # cached, so a repeated question costs nothing; _session is not part of the cache key
    import agent
    import tracing

    with tracing.question(question, session_id=_session, tags=("app",)) as span:
        result = agent.build_graph().invoke({"question": question})
        tracing.record(span, result)
    cited = [p for p in result.get("papers", []) if p in result.get("answer", "")]
    return {
        "route": result.get("route"),
        "answer": result.get("answer"),
        "note": result.get("note"),
        "cited": cited,
        "problems": result.get("problems", []),
    }


def fallback_records(question):
    # when gemini is unavailable, show the matching recipes without a written answer
    import rag

    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    records = [rag.paper_record(conn, p) for p in rag.find_papers(conn, question)]
    conn.close()
    return records


def show_sources(pmcids):
    conn = sqlite3.connect(DB_PATH)
    for p in pmcids:
        title, doi = conn.execute("SELECT title, doi FROM papers WHERE pmcid = ?", (p,)).fetchone()
        link = f"https://doi.org/{doi}" if doi else f"https://pmc.ncbi.nlm.nih.gov/articles/{p}/"
        st.markdown(f"- [{title}]({link}) · `{p}`")
    conn.close()


def ask_tab():
    st.write("Ask about bio-based packaging films and their formulations. Every fact in the answer cites its source paper.")

    # example questions, one per row; clicking one fills the box
    st.session_state.setdefault("question", "")
    st.write("Try an example:")
    for example in EXAMPLES:
        if st.button(example, key=f"ex_{example}", width="content"):
            st.session_state.question = example

    question = st.text_input("Your question", key="question")
    st.caption("Questions and answers are logged anonymously to improve the tool. Please don't enter personal information.")
    st.session_state.setdefault("session_id", uuid.uuid4().hex)
    asked = st.session_state.setdefault("asked", 0)

    if not st.button("Ask", type="primary") or not question.strip():
        return

    # limits before any api call
    if asked >= MAX_PER_SESSION:
        st.warning(f"You've reached the limit of {MAX_PER_SESSION} questions for this session.")
        return
    if used_today() >= MAX_PER_DAY:
        st.warning("The daily question limit has been reached. Please try again tomorrow.")
        return

    with st.spinner("Searching the recipes and writing an answer..."):
        try:
            result = answer(question.strip(), _session=st.session_state.session_id)
        except Exception as e:
            st.warning("The language model is busy or unavailable, so here are the matching recipes without a written answer.")
            st.caption(f"{type(e).__name__}")
            for record in fallback_records(question):
                st.code(record, language=None)
            return

    st.session_state.asked = asked + 1
    count_use()

    if not result["answer"]:
        st.info("No matching papers were found. Try different words, such as a polymer or ingredient name.")
        return

    st.caption(f"Route: {result['route']}")
    st.markdown(result["answer"])
    if result["note"]:
        st.info(result["note"])
    if result["cited"]:
        st.subheader("Sources")
        show_sources(result["cited"])
    for problem in result["problems"]:
        st.warning(f"Citation check: {problem}")

    st.caption(f"{MAX_PER_SESSION - st.session_state.asked} questions left this session.")


def query(sql, params=()):
    # small read-only helper for the browse tab
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    rows = [dict(r) for r in conn.execute(sql, params)]
    conn.close()
    return rows


@st.cache_data(show_spinner=False)
def polymer_options():
    # every base polymer name, split out of the "a; b" lists
    names = set()
    for r in query("SELECT base_polymers FROM recipes WHERE base_polymers IS NOT NULL"):
        names.update(n.strip().lower() for n in r["base_polymers"].split(";") if n.strip())
    return sorted(names)


@st.cache_data(show_spinner=False)
def property_options():
    return [r["name"] for r in query("SELECT DISTINCT name FROM properties WHERE name != 'other' ORDER BY name")]


def show_recipe(pmcid):
    # one recipe in full: film, ingredients, steps, properties, gaps and the source paper
    paper = query("SELECT * FROM papers WHERE pmcid = ?", (pmcid,))[0]
    recipe = query("SELECT * FROM recipes WHERE pmcid = ?", (pmcid,))[0]
    link = f"https://doi.org/{paper['doi']}" if paper["doi"] else f"https://pmc.ncbi.nlm.nih.gov/articles/{pmcid}/"

    st.subheader(recipe["code"])
    st.write(recipe["description"] or "")
    st.markdown(f"**Paper:** [{paper['title']}]({link}) ({paper['year'] or 'n.d.'}) · `{pmcid}`")
    st.markdown(f"**Base polymers:** {recipe['base_polymers']}  \n**Application:** {paper['intended_application'] or '-'}")
    st.caption(f"Chosen as the best film ({recipe['chosen_by']}): {recipe['criterion'] or ''}")

    st.markdown("**Ingredients**")
    st.dataframe(
        query("SELECT name, amount, unit, role, feedstock FROM ingredients WHERE pmcid = ? ORDER BY position", (pmcid,)),
        hide_index=True, width="stretch",
    )

    st.markdown("**Steps**")
    steps = query(
        "SELECT step_order AS step, description, temperature_c AS temp_c, duration_value AS time, duration_unit AS unit "
        "FROM steps WHERE pmcid = ? ORDER BY step_order",
        (pmcid,),
    )
    st.dataframe(steps, hide_index=True, width="stretch")

    st.markdown("**Properties**")
    props = query(
        "SELECT name_reported AS property, value, value_min AS min, value_max AS max, std_dev, unit, test_details, flag "
        "FROM properties WHERE pmcid = ?",
        (pmcid,),
    )
    st.dataframe(props, hide_index=True, width="stretch")
    if any(p["flag"] for p in props):
        st.warning("Values with a flag are as reported by the paper but look doubtful.")

    gaps = query("SELECT gap FROM gaps WHERE pmcid = ?", (pmcid,))
    if gaps:
        st.markdown("**Not stated in the paper**")
        for g in gaps:
            st.markdown(f"- {g['gap']}")


def browse_tab():
    st.write(
        "Each row is the film formulation approach from a research paper, the one its authors found worked best. "
        "Select a row to see what goes in it, how it is made and how it tested."
    )
    # filters
    c1, c2 = st.columns(2)
    polymers = c1.multiselect("Base polymer", polymer_options())
    keyword = c2.text_input("Keyword (title, film or ingredient)")
    c3, c4 = st.columns(2)
    prop = c3.selectbox("Sort by property", ["(none)"] + property_options())
    order = c4.radio("Order", ["highest", "lowest"], horizontal=True, disabled=prop == "(none)")

    sql = """SELECT r.pmcid, r.code AS film, r.base_polymers, pa.intended_application AS application,
                    pa.year, pa.title
             FROM recipes r JOIN papers pa ON pa.pmcid = r.pmcid WHERE 1 = 1"""
    params = []
    for name in polymers:
        sql += " AND LOWER(r.base_polymers) LIKE ?"
        params.append(f"%{name}%")
    if keyword.strip():
        sql += """ AND (LOWER(pa.title) LIKE ? OR LOWER(r.code) LIKE ? OR LOWER(r.description) LIKE ?
                   OR r.pmcid IN (SELECT pmcid FROM ingredients WHERE LOWER(name) LIKE ?))"""
        params += [f"%{keyword.strip().lower()}%"] * 4
    rows = query(sql, params)

    # optional property column and sort; flagged values are not used for sorting
        # optional property column and sort; converted values where the property has them, flagged values left out
    if prop != "(none)":
        has_std = query("SELECT 1 FROM properties WHERE name = ? AND value_std IS NOT NULL LIMIT 1", (prop,))
        col, unit_col = ("value_std", "unit_std") if has_std else ("value", "unit")
        values = {
            r["pmcid"]: (r["v"], r["u"])
            for r in query(
                f"SELECT pmcid, {col} AS v, {unit_col} AS u FROM properties "
                f"WHERE name = ? AND {col} IS NOT NULL AND flag IS NULL",
                (prop,),
            )
        }
        for r in rows:
            v = values.get(r["pmcid"])
            r[prop] = v[0] if v else None
            r["unit"] = v[1] if v else None
        rows.sort(key=lambda r: (r[prop] is None, -(r[prop] or 0) if order == "highest" else (r[prop] or 0)))
        if has_std:
            st.caption("Values are converted to one unit; papers whose unit could not be converted are listed last.")
        else:
            st.caption("Units can differ between papers; compare values only within the same unit.")
            
    st.caption(f"{len(rows)} recipes")
    if not rows:
        return
    # display names only; the row data keeps the database names
    labels = {
        "pmcid": st.column_config.TextColumn("Paper ID"),
        "film": st.column_config.TextColumn("Film name"),
        "base_polymers": st.column_config.TextColumn("Base polymers"),
        "application": st.column_config.TextColumn("Intended application"),
        "year": st.column_config.NumberColumn("Published year", format="%d"),
        "title": st.column_config.TextColumn("Paper title"),
    }
    if prop != "(none)":
        labels[prop] = st.column_config.NumberColumn(prop.replace("_", " ").capitalize())
        labels["unit"] = st.column_config.TextColumn("Unit")
    picked = st.dataframe(
        rows, hide_index=True, width="stretch", column_config=labels,
        on_select="rerun", selection_mode="single-row", key="browse_table",
    )
    selected = picked.selection.rows if picked else []
    if selected:
        st.divider()
        show_recipe(rows[selected[0]]["pmcid"])
    else:
        st.caption("Select a row to see the full recipe.")


def main():
    st.set_page_config(page_title="Research Papers to ", page_icon="🧪", layout="wide")
    st.title("Paper to Recipe")

    key = secret("GEMINI_API_KEY")
    if key:
        os.environ["GEMINI_API_KEY"] = key
    if not ensure_db():
        st.error("The material database is not available.")
        return

    papers, recipes = query("SELECT COUNT(*) AS p, SUM(in_scope) AS r FROM papers")[0].values()
    st.caption(
        f"{recipes} various film formulation methods from {papers} open-access papers. "
        "Formulation, method and test results for each film, every value quoted from its source paper."
    )
    ask, browse = st.tabs(["Ask", "Browse biodegradable film making processes"])
    with ask:
        ask_tab()
    with browse:
        browse_tab()


main()