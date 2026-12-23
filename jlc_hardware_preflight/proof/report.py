"""Human / machine reports. The markdown report is what an agent pastes to the user; it must not be paraphrased into 'ready'."""
from __future__ import annotations

import json
import time
from pathlib import Path

from . import __version__
from .core import (ERROR, EXIT_ESCALATE, EXIT_FAIL, EXIT_OK, EXIT_UNVERIFIED, FAIL, NA, PASS,
                   UNVERIFIED, WAIVED, Context, RuleResult)

UPSTREAM = "https://github.com/eggfly/jlc_hardware_preflight"
MARK = {PASS: "PASS", FAIL: "FAIL", UNVERIFIED: "UNVERIFIED", WAIVED: "WAIVED", NA: "n/a"}
VERDICT = {
    EXIT_OK: "READY — every hard rule passed (or is waived by a named human).",
    EXIT_FAIL: "NOT READY — at least one hard rule fails. Do not order.",
    EXIT_UNVERIFIED: "NOT PROVEN — nothing fails, but some rules could not be verified. Do not order until they are.",
    EXIT_ESCALATE: "STOP — repeated attempts did not converge. A human must decide (see escalation report).",
}


def to_json(ctx: Context, results: list[RuleResult], code: int, agent: str) -> dict:
    return {"preflight": __version__, "time": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "agent": agent,
            "environment": getattr(ctx, "environment", None),
            "project": ctx.cfg.get("project", {}), "order": ctx.order, "digest": ctx.digest,
            "exit": code, "verdict": VERDICT[code], "rules": [r.to_json() for r in results]}


def to_text(results: list[RuleResult], code: int, limit: int = 6) -> str:
    out = []
    for r in results:
        line = f"{MARK[r.outcome]:<10} {r.id}  {r.title}"
        if r.outcome == UNVERIFIED:
            line += f"\n           need: {r.need}"
        out.append(line)
        shown = [f for f in r.findings if f.severity == ERROR or r.outcome != PASS] or r.findings
        for f in shown[:limit]:
            loc = f" @({f.x:.3f},{f.y:.3f})" if f.x is not None and f.y is not None else ""
            lay = f" [{f.layer}]" if f.layer else ""
            wv = f"  (waived: {f.waived_by})" if f.waived_by else ""
            out.append(f"           {f.severity:<5} {f.fingerprint}{lay}{loc} {f.message}{wv}")
        if len(shown) > limit:
            out.append(f"           … {len(shown) - limit} more in .preflight/report.json")
    n = {k: sum(r.outcome == k for r in results) for k in MARK}
    out.append("")
    out.append("  ".join(f"{MARK[k]}={v}" for k, v in n.items() if v))
    out.append(VERDICT[code])
    return "\n".join(out)


def to_markdown(ctx: Context, results: list[RuleResult], code: int, agent: str) -> str:
    p = ctx.cfg.get("project", {})
    md = [f"# JLC Hardware Preflight report — {p.get('name', ctx.dir.name)} {p.get('revision', '')}".rstrip(), "",
          f"- verdict: **{VERDICT[code]}**", f"- agent: `{agent}`  ·  jlc-preflight {__version__}  ·  design digest `{ctx.digest}`",
          f"- EDA001: {getattr(ctx, 'environment', {}).get('backend', 'unverified')}",
          f"- order: `{json.dumps(ctx.order, ensure_ascii=False)}`", "",
          "| rule | outcome | title | detail |", "|---|---|---|---|"]
    for r in results:
        if r.outcome == UNVERIFIED:
            detail = f"need: {r.need}"
        else:
            errs = [f for f in r.findings if f.severity == ERROR]
            detail = "; ".join(f.message for f in (errs or r.findings)[:3])
            extra = len(errs or r.findings) - 3
            if extra > 0:
                detail += f" … (+{extra})"
        md.append(f"| {r.id} | {MARK[r.outcome]} | {r.title} | {detail.replace('|', '/')} |")
    return "\n".join(md) + "\n"


def write_reports(ctx: Context, results, code, agent) -> Path:
    d = ctx.dir / ".preflight"
    d.mkdir(exist_ok=True)
    (d / "report.json").write_text(json.dumps(to_json(ctx, results, code, agent), ensure_ascii=False, indent=1), encoding="utf-8")
    (d / "report.md").write_text(to_markdown(ctx, results, code, agent), encoding="utf-8")
    return d


def escalation_markdown(ctx: Context, results: list[RuleResult], esc: dict, agent: str) -> str:
    """The message the agent must relay to the human verbatim-in-substance. Two hypotheses, no third."""
    by_id = {r.id: r for r in results}
    stuck = esc["rules"] or {r.id: esc["total"] for r in results if r.outcome == FAIL}
    md = ["# JLC Hardware Preflight 升級報告 / Escalation", "",
          f"**停止修改。** 代理 `{agent}`（本輪參與：{', '.join(esc['agents'])}）在 {esc['total']} 個不同的設計狀態上嘗試後，"
          "下列硬規則仍然不過。繼續讓模型自己改，只會把板子改壞或把規則繞掉。", "",
          "只有兩種可能，請人來判斷：", "",
          "1. **這個模型的能力不夠**處理這條規則（換更強的模型、縮小任務，或由人來改這一段）。",
          "2. **規則或加工能力資料有問題**（誤報、嘉立創能力已更新、規則不適用這種板子）——請到上游提 issue 或 PR：",
          f"   {UPSTREAM}/issues/new?template=model-or-rule-report.md", "",
          "| 規則 | 連續失敗的設計狀態數 | 標題 | 目前第一條發現 |", "|---|---|---|---|"]
    for rid, n in stuck.items():
        r = by_id.get(rid)
        first = next((f.message for f in r.findings if f.severity == ERROR and not f.waived_by), "") if r else ""
        md.append(f"| {rid} | {n} | {r.title if r else ''} | {first.replace('|', '/')} |")
    md += ["", "## 嘗試紀錄", "", "| 時間 | 代理 | 設計摘要 | 失敗規則 | 未驗證 |", "|---|---|---|---|---|"]
    for e in esc["history"]:
        md.append(f"| {e['ts']} | {e['agent']} | `{e['digest']}` | {' '.join(e['fail']) or '—'} | {' '.join(e['unverified']) or '—'} |")
    md += ["", "## 給人的下一步", "",
           "- 判斷是 1：換模型或自己改，改完後執行 `jlc-preflight ledger <專案目錄> --reset --by <你的名字> --reason <原因>` 再繼續。",
           "- 判斷是 2：先確認 `jlc-preflight selftest` 的結果；用 `fixtures/` 的合成板做一個最小重現（**不要上傳你的私有設計檔**），"
           "附上這份報告和 `.preflight/report.json` 中該規則的片段提 PR。規則修好前，可由具名的人在 preflight.toml 加 `[[waiver]]`。",
           "- 代理不得自行加 waiver、不得自行重設帳本、不得改 `jlc_hardware_preflight/` 內的規則或能力資料來讓檢查通過。", ""]
    return "\n".join(md)
