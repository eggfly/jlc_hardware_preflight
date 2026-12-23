"""Attempt ledger and escalation.

Why: an agent that keeps editing a board to satisfy a rule it does not understand is the most
expensive failure mode. After a bounded number of real attempts JLC Hardware Preflight stops the loop and makes
the agent tell the human one of two things is true:
  (a) this model is not capable enough for this rule on this design, or
  (b) the rule (or the fab capability data) is wrong  -> open an issue / PR upstream.

An "attempt" is a run on a design state (digest) that differs from the previous run's.
Re-running on an unchanged design does not count.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

from .core import FAIL, UNVERIFIED, RuleResult

MAX_ATTEMPTS_PER_RULE = 3  # distinct design states on which the same rule failed, consecutively
MAX_ATTEMPTS_TOTAL = 8  # distinct design states since the last all-pass / human reset


def agent_name(cli_value: str | None) -> str:
    return cli_value or os.environ.get("PREFLIGHT_AGENT") or "undeclared"


def _path(project_dir: Path) -> Path:
    d = project_dir / ".preflight"
    d.mkdir(exist_ok=True)
    return d / "ledger.jsonl"


def read(project_dir: Path) -> list[dict]:
    p = _path(project_dir)
    if not p.exists():
        return []
    return [json.loads(line) for line in p.read_text(encoding="utf-8").splitlines() if line.strip()]


def record(project_dir: Path, agent: str, digest: str, results: list[RuleResult]) -> dict:
    entry = {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "agent": agent,
        "digest": digest,
        "fail": sorted(r.id for r in results if r.outcome == FAIL),
        "unverified": sorted(r.id for r in results if r.outcome == UNVERIFIED),
    }
    with _path(project_dir).open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    return entry


def reset(project_dir: Path, by: str, reason: str) -> None:
    """Only a human resets the ledger (after reading the escalation report)."""
    with _path(project_dir).open("a", encoding="utf-8") as f:
        f.write(json.dumps({"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "reset_by": by,
                            "reason": reason}, ensure_ascii=False) + "\n")


def _attempts(entries: list[dict]) -> list[dict]:
    """Entries since the last reset or all-pass, collapsed so consecutive runs on one digest count once."""
    out: list[dict] = []
    for e in entries:
        if "reset_by" in e or (not e["fail"] and not e["unverified"]):
            out = []
            continue
        if out and out[-1]["digest"] == e["digest"]:
            out[-1] = e
        else:
            out.append(e)
    return out


def escalation(project_dir: Path) -> dict | None:
    """Return {'rules': {rule: n_attempts}, 'total': n, 'agents': [...]} when the loop must stop, else None."""
    attempts = _attempts(read(project_dir))
    if not attempts:
        return None
    stuck = {}
    for rid in attempts[-1]["fail"]:
        n = 0
        for e in reversed(attempts):
            if rid not in e["fail"]:
                break
            n += 1
        if n >= MAX_ATTEMPTS_PER_RULE:
            stuck[rid] = n
    if stuck or len(attempts) >= MAX_ATTEMPTS_TOTAL:
        return {"rules": stuck, "total": len(attempts),
                "agents": sorted({e["agent"] for e in attempts}),
                "history": attempts[-MAX_ATTEMPTS_TOTAL:]}
    return None
