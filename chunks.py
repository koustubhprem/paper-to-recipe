import re
import sqlite3
import xml.etree.ElementTree as ET
from pathlib import Path

RAW_DIR = Path("data") / "raw"
DB_PATH = Path("data") / "recipes.db"
MAX_CHARS = 1500
SKIP_SECTIONS = {"supplementary-material", "data-availability", "supplementary"}

TABLES = """
CREATE TABLE IF NOT EXISTS chunks (
    id INTEGER PRIMARY KEY,
    pmcid TEXT NOT NULL REFERENCES papers(pmcid),
    position INTEGER,
    section TEXT,
    kind TEXT,
    text TEXT
);
CREATE VIRTUAL TABLE IF NOT EXISTS chunk_search USING fts5(chunk_id UNINDEXED, pmcid UNINDEXED, text);
"""


def tag(el):
    # tag name without any namespace
    return el.tag.split("}")[-1] if isinstance(el.tag, str) else ""


def text_of(el):
    # readable text: superscripts keep a ^, citations and formulas are dropped
    parts = [el.text or ""]
    for child in el:
        t = tag(child)
        if t == "sup":
            parts.append("^" + text_of(child))
        elif t == "xref" and child.get("ref-type") == "bibr":
            pass
        elif t in {"disp-formula", "inline-formula", "table-wrap", "fig"}:
            parts.append(" [formula] " if "formula" in t else "")
        else:
            parts.append(text_of(child))
        parts.append(child.tail or "")
    text = re.sub(r"\s+", " ", "".join(parts))
    return re.sub(r"\s*\[[\s,–-]*\]", "", text).strip()


def split_long(text):
    # long paragraphs split at sentence ends, so no chunk is much over MAX_CHARS
    if len(text) <= MAX_CHARS:
        return [text]
    pieces, current = [], ""
    for sentence in re.split(r"(?<=[.!?])\s+(?=[A-Z(])", text):
        if current and len(current) + len(sentence) > MAX_CHARS:
            pieces.append(current.strip())
            current = ""
        current += sentence + " "
    if current.strip():
        pieces.append(current.strip())
    return pieces


def section_chunks(sec, path):
    # paragraphs directly in this section, then its subsections
    if sec.get("sec-type") in SKIP_SECTIONS:
        return
    title = sec.find("title")
    path = path + [text_of(title)] if title is not None else path
    for child in sec:
        if tag(child) == "p":
            for piece in split_long(text_of(child)):
                if piece:
                    yield " > ".join(path), "paragraph", piece
        elif tag(child) == "sec":
            yield from section_chunks(child, path)


def table_chunks(root):
    # each table whole: label, caption, then rows with | between cells
    for wrap in root.iter():
        if tag(wrap) != "table-wrap":
            continue
        label = wrap.find("label")
        caption = wrap.find("caption")
        head = " ".join(text_of(x) for x in (label, caption) if x is not None)
        rows = []
        for tr in wrap.iter():
            if tag(tr) == "tr":
                rows.append(" | ".join(text_of(cell) for cell in tr if tag(cell) in {"td", "th"}))
        if rows:
            yield text_of(label) if label is not None else "table", "table", (head + "\n" + "\n".join(rows)).strip()


def paper_chunks(path):
    # abstract, body sections and tables of one jats xml file
    root = ET.parse(path).getroot()
    for abstract in root.iter():
        if tag(abstract) == "abstract":
            text = text_of(abstract)
            if text:
                yield "Abstract", "abstract", text
            break
    body = next((el for el in root.iter() if tag(el) == "body"), None)
    if body is not None:
        for sec in body:
            if tag(sec) == "sec":
                yield from section_chunks(sec, [])
    yield from table_chunks(root)


def add_chunks(conn):
    # chunks for in-scope papers only; returns (papers chunked, chunks, files that failed)
    conn.executescript(TABLES)
    pmcids = [r[0] for r in conn.execute("SELECT pmcid FROM recipes")]
    n_papers, n_chunks, failed = 0, 0, []
    for pmcid in pmcids:
        path = RAW_DIR / f"{pmcid}.xml"
        if not path.exists():
            failed.append((pmcid, "no xml file"))
            continue
        try:
            rows = list(paper_chunks(path))
        except ET.ParseError as e:
            failed.append((pmcid, f"ParseError: {e}"))
            continue
        with conn:
            for position, (section, kind, text) in enumerate(rows, start=1):
                cur = conn.execute(
                    "INSERT INTO chunks (pmcid, position, section, kind, text) VALUES (?, ?, ?, ?, ?)",
                    (pmcid, position, section, kind, text),
                )
                conn.execute(
                    "INSERT INTO chunk_search (chunk_id, pmcid, text) VALUES (?, ?, ?)",
                    (cur.lastrowid, pmcid, f"{section} {text}"),
                )
        n_papers += 1
        n_chunks += len(rows)
    return n_papers, n_chunks, failed


def find_chunks(conn, question, k=6):
    # best-matching paragraphs and tables for a question, at most two per paper
    from rag import fts_query

    query = fts_query(question)
    if not query:
        return []
    rows = conn.execute(
        """SELECT c.id, c.pmcid, c.section, c.kind, c.text FROM chunk_search s
           JOIN chunks c ON c.id = s.chunk_id
           WHERE chunk_search MATCH ? ORDER BY rank LIMIT 100""",
        (query,),
    ).fetchall()
    picked, per_paper = [], {}
    for row in rows:
        if per_paper.get(row[1], 0) < 2:
            picked.append(row)
            per_paper[row[1]] = per_paper.get(row[1], 0) + 1
        if len(picked) == k:
            break
    return picked


def main():
    # rebuild only the chunk tables in an existing recipes.db
    conn = sqlite3.connect(DB_PATH)
    conn.executescript("DROP TABLE IF EXISTS chunks; DROP TABLE IF EXISTS chunk_search;")
    n_papers, n_chunks, failed = add_chunks(conn)
    conn.close()
    print(f"chunked {n_papers} papers into {n_chunks} chunks")
    for pmcid, reason in failed:
        print(f"  skipped {pmcid}: {reason}")


if __name__ == "__main__":
    main()