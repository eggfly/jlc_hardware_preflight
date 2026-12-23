"""Capability exam: calibrate a model before it is trusted to change a board on its own.

This is a calibration, not a security boundary. Answers are stored only as salted hashes so that an
agent does not see them by accident; an agent that brute-forces them is cheating and the ledger
will still stop it when its boards keep failing. The exam decides how much autonomy AGENTS.md grants:

  tier A  every topic passed            may edit the design and loop on `jlc-preflight check` (ledger limits apply)
  tier B  process passed, a topic failed  may edit, but changes in failed topics need human review before ordering
  tier C  process failed or no exam     read-only: run `jlc-preflight check`, relay the report, change nothing
"""
from __future__ import annotations

import hashlib
import json
import sys
import time
import tomllib
from pathlib import Path

HERE = Path(__file__).resolve().parent
QUESTIONS = HERE / "questions.toml"
STORE = Path.home() / ".config" / "jlc-preflight"


def norm(s) -> str:
    return "".join(str(s).lower().split())


def digest(qid: str, answer) -> str:
    return hashlib.sha256(f"{qid}:{norm(answer)}".encode()).hexdigest()


def load() -> list[dict]:
    return tomllib.loads(QUESTIONS.read_text(encoding="utf-8"))["question"]


def tier_of(agent: str) -> tuple[str, dict | None]:
    p = STORE / f"exam-{norm(agent).replace('/', '_')}.json"
    if not p.exists():
        return "C (no exam on record)", None
    rec = json.loads(p.read_text(encoding="utf-8"))
    return rec["tier"], rec


def grade(answers: dict, agent: str) -> dict:
    qs = load()
    per_topic: dict[str, list[bool]] = {}
    wrong = []
    for q in qs:
        ok = q["id"] in answers and digest(q["id"], answers[q["id"]]) == q["answer_sha256"]
        per_topic.setdefault(q["topic"], []).append(ok)
        if not ok:
            wrong.append(q["id"])
    topics = {t: all(v) for t, v in per_topic.items()}
    if not topics.get("process", False):
        tier = "C"
    elif all(topics.values()):
        tier = "A"
    else:
        tier = "B"
    return {"agent": agent, "time": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "tier": tier, "topics": topics,
            "wrong": wrong, "questions": len(qs)}


def main(a) -> int:
    qs = load()
    if a.action == "list":
        for q in qs:
            print(f"{q['id']:<6} {q['topic']:<12} {q['title']}")
        print(f"\n{len(qs)} questions. `jlc-preflight exam show <id>` prints one; answer all in a TOML file "
              f"(id = \"answer\") and run `jlc-preflight exam grade <file> --agent <model-id>`.")
        return 0
    if a.action == "show":
        for q in qs:
            if a.target in (None, "all", q["id"]):
                print(f"## {q['id']} · {q['topic']} · {q['title']}\n{q['prompt'].strip()}\nanswer format: {q['format']}\n")
        return 0
    if not a.target or not a.agent:
        print("usage: jlc-preflight exam grade <answers.toml> --agent <model-id>", file=sys.stderr)
        return 1
    answers = tomllib.loads(Path(a.target).read_text(encoding="utf-8"))
    rec = grade(answers, a.agent)
    STORE.mkdir(parents=True, exist_ok=True)
    (STORE / f"exam-{norm(a.agent).replace('/', '_')}.json").write_text(json.dumps(rec, indent=1), encoding="utf-8")
    print(json.dumps(rec, ensure_ascii=False, indent=1))
    print({"A": "tier A: may edit and loop on `jlc-preflight check` within the ledger limits.",
           "B": "tier B: may edit; changes touching the failed topics need human review before ordering.",
           "C": "tier C: read-only. Run `jlc-preflight check`, relay the report, change nothing."}[rec["tier"]])
    if rec["wrong"]:
        print("If you believe a question or its answer is wrong, open an issue upstream with your reasoning "
              "(do not post the answers).")
    return 0 if rec["tier"] == "A" else 1
