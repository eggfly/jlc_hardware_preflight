"""`jlc-preflight <subcommand>` (hard-rule engine) command line. Exit codes are the contract (see core.py)."""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

from .. import eda
from . import __version__, ledger, report
from .core import EXIT_ESCALATE, EXIT_FAIL, EXIT_OK, FAIL, RULES, Context, exit_code, run

TEMPLATE = '''# JLC Hardware Preflight project file. Every value here is part of the proof: fill it from the real order, never guess.
[project]
name = "{name}"
revision = ""

[inputs]            # paths relative to this file
{inputs}

[order]             # exactly what you will select on the fab's order page
fab = "jlcpcb"
# layers = 2
# thickness_mm = 1.6
# finish = "LF-HASL"          # HASL | LF-HASL | ENIG | OSP
# via_process = "tented"      # tented | plugged | pofv | open
# outer_cu_oz = 1
# inner_cu_oz = 0.5
# assembly = "none"           # none | economic | standard

[assembly]
dnp = []            # refs that are in the pick-and-place file but must NOT be placed
consigned = []      # refs you supply yourself (no fab part number)
hand_solder = []
sides = "top"
paste_ok = []       # unpopulated refs whose stencil openings are intentional

[design]
# connector_prefixes = ["J", "CN", "P", "FPC", "X", "CON"]

# Prove pin order of every mating connector against the physical part (datasheet drawing / photo).
# [[pinmap]]
# ref = "J2"
# winding = "ccw"             # pin 1 -> N as seen from the side the part is mounted on
# source = "datasheet p5; photo docs/j2.jpg"
# verified_by = "your name"

[policy]            # your own hard constraints (optional)
# via_sizes = [[0.45, 0.20]]
# min_trace_mm = 0.1143

# A waiver is signed by a named human, for one finding fingerprint. Agents must not add these.
# [[waiver]]
# rule = "F008"
# fingerprint = "abc123def456"
# by = "your name"
# reason = "castellated edge, confirmed with fab"
# date = "2026-01-01"
'''


def cmd_init(a) -> int:
    d = Path(a.dir).resolve()
    target = d / "preflight.toml"
    if target.exists() and not a.force:
        print(f"{target} already exists (use --force to overwrite)", file=sys.stderr)
        return 1
    found = {}
    for p in sorted(d.iterdir()):
        n = p.name.lower()
        if n.endswith(".zip") and ("gerber" in n or "clean" in n) and "gerber" not in found:
            found["gerber"] = p.name
        elif n.startswith("bom") and n.endswith((".csv", ".tsv")) and "bom" not in found:
            found["bom"] = p.name
        elif (n.startswith("cpl") or "pickplace" in n or "pos" in n) and n.endswith((".csv", ".tsv")) and "cpl" not in found:
            found["cpl"] = p.name
        elif n.endswith((".epro2", ".design.json")) and "design" not in found:
            found["design"] = p.name
    lines = [f'{k} = "{found[k]}"' if k in found else f'# {k} = ""' for k in ("gerber", "bom", "cpl", "design")]
    target.write_text(TEMPLATE.format(name=d.name, inputs="\n".join(lines)), encoding="utf-8")
    if a.json:
        print(json.dumps({"file": target.name, "inputs": found}))
        return 0
    print(f"wrote {target}\ndetected inputs: {found or 'none'}\nNow fill [order] from the real order page, then run: jlc-preflight check {a.dir}")
    return 0


def cmd_check(a) -> int:
    ctx = Context(a.dir)
    target = ctx.cfg.get("inputs", {}).get("design") or ""
    required = eda.backend(target) if target else eda.project_backend(ctx.dir)
    ctx.environment = eda.gate(ctx.dir, required, a.json)
    if not ctx.environment:
        return 2
    agent = ledger.agent_name(a.agent)
    only = a.only.split(",") if a.only else None
    results = run(ctx, only)
    code = exit_code(results)
    esc = None
    if not only and not a.no_ledger:
        ledger.record(ctx.dir, agent, ctx.digest, results)
        esc = ledger.escalation(ctx.dir)
        if esc and code != EXIT_OK:
            code = EXIT_ESCALATE
    out_dir = ctx.dir / ".preflight"
    if not only:
        out_dir = report.write_reports(ctx, results, code, agent)
    if a.json:
        print(json.dumps(report.to_json(ctx, results, code, agent), ensure_ascii=False, indent=1))
    else:
        print(f"JLC Hardware Preflight {__version__}  agent={agent}  digest={ctx.digest}\n")
        text = report.to_text(results, code)
        if only:  # a subset proves nothing about the board: never print a verdict for it
            text = text.rsplit("\n", 1)[0] + f"\nPARTIAL RUN ({len(results)} of {len(RULES)} rules) — not a verdict. Run without --only before ordering."
        print(text)
        if agent == "undeclared":
            print("\nnote: declare who is running this with --agent <model-id> or PREFLIGHT_AGENT (it goes in the ledger).")
    if code == EXIT_ESCALATE:
        path = out_dir / f"escalation-{time.strftime('%Y%m%d-%H%M%S')}.md"
        path.write_text(report.escalation_markdown(ctx, results, esc, agent), encoding="utf-8")
        print(f"\nESCALATION: stop editing. Show this file to the user: {path}", file=sys.stderr)
    return code


def cmd_rules(a) -> int:
    from . import rules  # noqa: F401
    for s in sorted(RULES.values(), key=lambda s: s.id):
        pit = f"  pitfalls: {', '.join(s.pitfalls)}" if s.pitfalls else ""
        print(f"{s.id}  {s.title}{pit}")
    return 0


def cmd_caps(a) -> int:
    from .profile import load_profile
    prof = load_profile(a.fab, None, Path("."))
    m = prof.get("meta", {})
    print(f"# {m.get('name', a.fab)}  checked {m.get('checked', '?')}")
    for c in prof.get("cap", []):
        when = f"  when {c['when']}" if c.get("when") else ""
        sur = "  [surcharge]" if c.get("surcharge") else ""
        print(f"{c['key']:<38} {str(c['value']):<22} {c.get('confidence', 'unverified'):<10}{sur}{when}\n    {c['source']}")
    return 0


def cmd_ledger(a) -> int:
    d = Path(a.dir).resolve()
    if a.reset:
        if not a.by or not a.reason:
            print("--reset needs --by <human name> and --reason <text>", file=sys.stderr)
            return 1
        ledger.reset(d, a.by, a.reason)
        print("ledger reset recorded")
        return 0
    for e in ledger.read(d):
        print(json.dumps(e, ensure_ascii=False))
    esc = ledger.escalation(d)
    print("escalation:", json.dumps({k: esc[k] for k in ("rules", "total", "agents")}) if esc else "no")
    return 0


def cmd_selftest(a) -> int:
    """Run JLC Hardware Preflight's own regression suite. If this fails the tool is broken: report upstream, do not trust a verdict."""
    root = Path(__file__).resolve().parents[2]
    if not (root / "tests").is_dir():
        print("selftest needs the repository checkout (tests/ and fixtures/): install with `pip install -e .`", file=sys.stderr)
        return 1
    r = subprocess.run([sys.executable, "-B", "-m", "unittest", "discover", "-s", "tests"], cwd=root)
    if r.returncode:
        print(f"\nSELFTEST FAILED: JLC Hardware Preflight itself is broken on this machine. Report it: {report.UPSTREAM}/issues", file=sys.stderr)
    return r.returncode


def cmd_exam(a) -> int:
    from . import exam
    return exam.main(a)


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="jlc-preflight", description="Hard pre-fab gate for AI-assisted PCB design.")
    p.add_argument("--version", action="version", version=__version__)
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("init", help="create preflight.toml in a design directory"); s.add_argument("dir"); s.add_argument("--json", action="store_true"); s.add_argument("--force", action="store_true"); s.set_defaults(f=cmd_init)
    s = sub.add_parser("check", help="run every hard rule; exit 0 only when the board is proven orderable")
    s.add_argument("dir"); s.add_argument("--agent"); s.add_argument("--json", action="store_true")
    s.add_argument("--only", help="comma separated rule ids (does not touch the ledger)"); s.add_argument("--no-ledger", action="store_true"); s.set_defaults(f=cmd_check)
    s = sub.add_parser("rules", help="list rules"); s.set_defaults(f=cmd_rules)
    s = sub.add_parser("caps", help="print the fab capability profile with sources"); s.add_argument("--fab", default="jlcpcb"); s.set_defaults(f=cmd_caps)
    s = sub.add_parser("ledger", help="show or (human only) reset the attempt ledger"); s.add_argument("dir"); s.add_argument("--reset", action="store_true"); s.add_argument("--by"); s.add_argument("--reason"); s.set_defaults(f=cmd_ledger)
    s = sub.add_parser("selftest", help="run JLC Hardware Preflight's own regression suite"); s.set_defaults(f=cmd_selftest)
    s = sub.add_parser("exam", help="calibrate a model: list / grade the capability exam")
    s.add_argument("action", choices=["list", "show", "grade"]); s.add_argument("target", nargs="?"); s.add_argument("--agent"); s.set_defaults(f=cmd_exam)
    a = p.parse_args(argv)
    try:
        if a.cmd == "init" or (a.cmd == "check" and not (Path(a.dir) / "preflight.toml").is_file()):
            if not eda.gate(Path(a.dir), eda.project_backend(Path(a.dir)), a.json):
                return 2
        return a.f(a)
    except FileNotFoundError as e:
        print(f"error: {e}", file=sys.stderr)
        return EXIT_FAIL


if __name__ == "__main__":
    sys.exit(main())
