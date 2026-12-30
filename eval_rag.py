import argparse
import json
import re
import time
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv

load_dotenv(Path(__file__).parent / ".env")

import agent
import tracing

QUESTIONS = Path("evals") / "questions.jsonl"
RUNS = Path("evals") / "runs"
NO_DATA = [
    "do not contain", "don't contain", "does not contain", "no information",
    "not covered", "no data", "not mentioned", "cannot answer", "can't answer",
    "no matching", "not in the records", "do not cover", "does not cover",
]
API_ERRORS = ("503", "504", "UNAVAILABLE", "DEADLINE_EXCEEDED", "429", "RESOURCE_EXHAUSTED",
              "overloaded", "Timeout", "ServerError", "ClientError")


def failed(row):
    # a row is a failure only when the api errored, not when the answer was wrong
    problems = " ".join(row["detail"].get("problems") or [])
    return any(s in problems for s in API_ERRORS)

def load_questions(path=QUESTIONS):
    # one question per line, blank lines skipped
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def abstained(answer):
    # empty answer or a plain "no data" reply
    if not answer or not answer.strip():
        return True
    text = answer.lower()
    return any(p in text for p in NO_DATA)


def score(q, result, seconds):
    # one row of metrics; None means the metric does not apply
    answer = result.get("answer") or ""
    retrieved = set(result.get("papers") or [])
    cited = set(re.findall(r"PMC\d+", answer))
    row = {
        "id": q["id"],
        "group": q["group"],
        "route_ok": None,
        "retrieval_hit": None,
        "facts_found": None,
        "abstained_ok": None,
        "seconds": round(seconds, 1),
    }

    # an api error is not an answer: leave every metric empty so it is neither right nor wrong
    if any(s in " ".join(result.get("problems") or []) for s in API_ERRORS):
        row["detail"] = {"question": q["question"], "route": None, "retrieved": [], "cited": [],
                         "answer": "", "problems": result.get("problems") or []}
        return row
    
    if q["answerable"]:
        row["route_ok"] = result.get("route") == q["route"]
        if q.get("papers"):
            row["retrieval_hit"] = bool(retrieved & set(q["papers"]))
        if q.get("facts"):
            found = sum(f.lower() in answer.lower() for f in q["facts"])
            row["facts_found"] = round(found / len(q["facts"]), 2)
    else:
        row["abstained_ok"] = abstained(answer)
    row["detail"] = {
        "question": q["question"],
        "route": result.get("route"),
        "retrieved": sorted(retrieved),
        "cited": sorted(cited),
        "answer": answer,
        "problems": result.get("problems") or [],
    }
    return row


def mean(values):
    values = [float(v) for v in values if v is not None]
    return f"{sum(values) / len(values):.0%}" if values else "-"


def summary(rows):
    # one line per group, then the total
    groups = sorted({r["group"] for r in rows})
    print(f"\n{'group':<13}{'n':>3}{'route':>8}{'hit':>8}{'facts':>8}{'abstain':>9}{'avg s':>8}")
    for g in groups + ["all"]:
        part = rows if g == "all" else [r for r in rows if r["group"] == g]
        secs = sum(r["seconds"] for r in part) / len(part)
        print(f"{g:<13}{len(part):>3}{mean(r['route_ok'] for r in part):>8}{mean(r['retrieval_hit'] for r in part):>8}"
              f"{mean(r['facts_found'] for r in part):>8}{mean(r['abstained_ok'] for r in part):>9}{secs:>8.1f}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--only", nargs="*", help="question ids to run")
    parser.add_argument("--limit", type=int)
    parser.add_argument("--pause", type=float, default=4.0)
    args = parser.parse_args()

    questions = load_questions()
    if args.only:
        # accept "q06 q27" or "q06,q27"
        ids = {i for part in args.only for i in part.split(",") if i}
        questions = [q for q in questions if q["id"] in ids]
    if not questions:
        print("No matching questions.")
        return
    if args.limit:
        questions = questions[: args.limit]

    graph = agent.build_graph()
    RUNS.mkdir(parents=True, exist_ok=True)
    out = RUNS / f"{datetime.now():%Y%m%d-%H%M}.jsonl"
    rows = []

    # run each question; an error is recorded, not fatal
    for i, q in enumerate(questions, 1):
        start = time.time()
        with tracing.question(q["question"], session_id=f"eval-{out.stem}", tags=("eval", q["id"])) as span:
            try:
                result = graph.invoke({"question": q["question"]})
            except Exception as e:
                result = {"answer": "", "route": None, "papers": [], "problems": [f"{type(e).__name__}: {e}"]}
            tracing.record(span, result)
        row = score(q, result, time.time() - start)
        rows.append(row)
        with out.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
        flags = " ".join(f"{k}={v}" for k, v in row.items() if k.endswith(("_ok", "_hit", "_found")) and v is not None)
        print(f"[{i}/{len(questions)}] {q['id']} {q['group']:<12} route={row['detail']['route']} {flags} {row['seconds']}s")
        if row["detail"]["problems"]:
            print(f"    problems: {row['detail']['problems']}")
        if i < len(questions):
            time.sleep(args.pause)

    tracing.flush()
    summary(rows)
    print(f"\nSaved {len(rows)} results to {out}")


if __name__ == "__main__":
    main()