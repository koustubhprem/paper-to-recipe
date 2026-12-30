import json
from pathlib import Path

from eval_rag import load_questions, summary

RUNS = Path("evals") / "runs"
OUT = RUNS / "merged.jsonl"
API_ERRORS = ("503", "UNAVAILABLE", "429", "RESOURCE_EXHAUSTED", "overloaded", "ServerError", "ClientError")


def failed(row):
    # a row is a failure only when the api errored, not when the answer was wrong
    problems = " ".join(row["detail"].get("problems") or [])
    return any(s in problems for s in API_ERRORS)


def main():
    # newest good row per question, reading run files oldest first
    best = {}
    files = sorted(p for p in RUNS.glob("*.jsonl") if p.name != OUT.name)
    for path in files:
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                row = json.loads(line)
                if not failed(row):
                    best[row["id"]] = row

    # keep the order of the question file and list what is still missing
    ids = [q["id"] for q in load_questions()]
    rows = [best[i] for i in ids if i in best]
    missing = [i for i in ids if i not in best]

    OUT.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    print(f"{len(files)} run files read; {len(rows)} of {len(ids)} questions have a result")
    if missing:
        print("still missing:", " ".join(missing))
        print("rerun with: uv run eval_rag.py --only " + " ".join(missing))
    summary(rows)
    print(f"\nSaved to {OUT}")


if __name__ == "__main__":
    main()