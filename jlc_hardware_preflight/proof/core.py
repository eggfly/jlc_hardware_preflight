"""JLC Hardware Preflight core contract. Everything else (loaders, rules, CLI) builds on this file.

Vocabulary
----------
rule      a hard, deterministic check with a stable id (F=fab, A=assembly, D=design, P=project policy)
finding   one concrete violation produced by a rule
outcome   what happened to a rule in this run:
            pass        ran, no error findings
            fail        ran, at least one unwaived error finding
            unverified  could not run (input or evidence missing). Never counts as pass.
            waived      every error finding is covered by a human-signed waiver
            n/a         rule does not apply to this order (e.g. assembly rules when assembly = "none")

Exit codes of `jlc-preflight check`
    0  every rule is pass / waived / n/a          -> the agent may say "ready to order"
    1  at least one rule fails                    -> fix the design (or the order options)
    2  nothing fails but something is unverified  -> supply the missing input / evidence
    3  escalation: the same rule kept failing across attempts (see ledger.py)
       -> stop editing; tell the user the model may not be capable enough OR the rule may be wrong
"""
from __future__ import annotations

import hashlib
import json
import tomllib
from dataclasses import asdict, dataclass, field
from functools import cached_property
from pathlib import Path
from typing import Any, Callable

ERROR, WARN, INFO = "error", "warn", "info"
PASS, FAIL, UNVERIFIED, WAIVED, NA = "pass", "fail", "unverified", "waived", "n/a"
EXIT_OK, EXIT_FAIL, EXIT_UNVERIFIED, EXIT_ESCALATE = 0, 1, 2, 3


class Unverified(Exception):
    """Raise inside a rule when it cannot run. `need` tells the user exactly what to supply."""

    def __init__(self, need: str):
        super().__init__(need)
        self.need = need


class NotApplicable(Exception):
    """Raise inside a rule when it does not apply to this order."""


@dataclass
class Finding:
    rule: str
    severity: str  # ERROR / WARN / INFO
    message: str  # one sentence, includes measured value and limit with units
    layer: str | None = None
    x: float | None = None  # mm, design coordinates
    y: float | None = None
    ref: str | None = None  # designator / net / hole id
    measured: float | None = None
    limit: float | None = None
    fix: str | None = None  # what to change: "design", "order option: via_process=pofv", ...
    waived_by: str | None = None

    @property
    def fingerprint(self) -> str:
        """Stable id used by waivers. Coordinates and the measured value are rounded to 0.01 so float noise does not
        break a waiver, while a finding that got worse needs a new signature."""
        key = [self.rule, self.layer, self.ref,
               None if self.x is None else round(self.x, 2),
               None if self.y is None else round(self.y, 2),
               None if self.measured is None else round(self.measured, 2)]
        return hashlib.sha256(json.dumps(key).encode()).hexdigest()[:12]


@dataclass
class RuleSpec:
    id: str
    title: str
    func: Callable[["Context"], list[Finding] | None]
    pitfalls: tuple[str, ...] = ()  # ids in docs/pitfalls/
    needs: tuple[str, ...] = ()  # informational: "gerber", "drill", "bom", "cpl", "design", "order"
    source: str = ""  # capability profile key(s) or doc this rule enforces


RULES: dict[str, RuleSpec] = {}


def rule(id: str, title: str, *, pitfalls: tuple[str, ...] = (), needs: tuple[str, ...] = (), source: str = ""):
    def deco(func):
        assert id not in RULES, f"duplicate rule id {id}"
        RULES[id] = RuleSpec(id, title, func, tuple(pitfalls), tuple(needs), source)
        return func
    return deco


@dataclass
class RuleResult:
    id: str
    title: str
    outcome: str
    findings: list[Finding] = field(default_factory=list)
    need: str | None = None  # for unverified
    pitfalls: tuple[str, ...] = ()

    def to_json(self) -> dict:
        d = asdict(self)
        for f, src in zip(d["findings"], self.findings):
            f["fingerprint"] = src.fingerprint
        return d


class Context:
    """One design + one intended order. Loaders are lazy; a missing input raises Unverified from the rule that asks for it."""

    def __init__(self, project_dir: str | Path, config: dict | None = None):
        self.dir = Path(project_dir).resolve()
        cfg_path = self.dir / "preflight.toml"
        if config is None:
            if not cfg_path.exists():
                raise FileNotFoundError(f"{cfg_path} not found. Run `jlc-preflight init {self.dir}` first.")
            config = tomllib.loads(cfg_path.read_text(encoding="utf-8"))
        self.cfg: dict[str, Any] = config

    # ---- config sections -------------------------------------------------
    @property
    def order(self) -> dict:
        return self.cfg.get("order", {})

    @property
    def assembly(self) -> dict:
        return self.cfg.get("assembly", {})

    def order_value(self, key: str):
        """Order options are part of the proof. A missing option is 'unverified', never a silent default."""
        if key not in self.order:
            raise Unverified(f"[order].{key} is not set in preflight.toml")
        return self.order[key]

    def path(self, key: str) -> Path:
        rel = self.cfg.get("inputs", {}).get(key)
        if not rel:
            raise Unverified(f"[inputs].{key} is not set in preflight.toml")
        p = (self.dir / rel).resolve()
        if not p.exists():
            raise Unverified(f"[inputs].{key} = {rel!r} does not exist")
        return p

    # ---- capability profile ----------------------------------------------
    @cached_property
    def profile(self) -> dict:
        from .profile import load_profile
        return load_profile(self.order.get("fab", "jlcpcb"), self.cfg.get("profile_file"), self.dir)

    def cap(self, dotted: str):
        """Look up a capability value, e.g. cap('via.min_drill_mm'). Missing key -> Unverified (never guess)."""
        from .profile import lookup
        return lookup(self.profile, dotted, self.order)

    # ---- lazy inputs (implemented in jlc_hardware_preflight/proof/loaders) ---------------------
    @cached_property
    def board(self):
        """loaders.gerber.Board: copper/mask/paste/silk/outline geometry + drills, all in mm."""
        from .loaders.gerber import load_board
        return load_board(self.path("gerber"))

    @cached_property
    def bom(self):
        from .loaders.bomcpl import load_bom
        return load_bom(self.path("bom"))

    @cached_property
    def cpl(self):
        from .loaders.bomcpl import load_cpl
        return load_cpl(self.path("cpl"))

    @cached_property
    def design(self):
        """loaders.design.Design: components, pads (with pad number, net, x, y, layer), from an EDA source file."""
        from .loaders.design import load_design
        return load_design(self.path("design"), self.cfg.get("inputs", {}).get("design_doc"))

    @cached_property
    def digest(self) -> str:
        """Hash of all input files + the whole config: identifies 'the same design state' in the attempt ledger."""
        h = hashlib.sha256()
        for k, rel in sorted(self.cfg.get("inputs", {}).items()):
            p = self.dir / str(rel)
            h.update(k.encode())
            h.update(p.read_bytes() if p.is_file() else b"<not a file>")
        h.update(json.dumps(self.cfg, sort_keys=True, default=str).encode())
        return h.hexdigest()[:16]

    # ---- waivers -----------------------------------------------------------
    @cached_property
    def waivers(self) -> dict[str, dict]:
        """[[waiver]] entries keyed by fingerprint. A waiver needs: fingerprint, by (a human name), reason, date."""
        out = {}
        for w in self.cfg.get("waiver", []):
            if all(w.get(k) for k in ("fingerprint", "by", "reason", "date")):
                out[w["fingerprint"]] = w
        return out


def run(ctx: Context, only: list[str] | None = None) -> list[RuleResult]:
    from . import rules  # noqa: F401  (imports register rules)
    results = []
    for spec in sorted(RULES.values(), key=lambda s: s.id):
        if only and spec.id not in only:
            continue
        try:
            found = spec.func(ctx) or []
        except Unverified as e:
            results.append(RuleResult(spec.id, spec.title, UNVERIFIED, need=e.need, pitfalls=spec.pitfalls))
            continue
        except NotApplicable:
            results.append(RuleResult(spec.id, spec.title, NA, pitfalls=spec.pitfalls))
            continue
        errors = [f for f in found if f.severity == ERROR]
        for f in errors:
            w = ctx.waivers.get(f.fingerprint)
            if w and w.get("rule", f.rule) == f.rule:
                f.waived_by = f"{w['by']} {w['date']}: {w['reason']}"
        open_errors = [f for f in errors if not f.waived_by]
        outcome = FAIL if open_errors else (WAIVED if errors else PASS)
        results.append(RuleResult(spec.id, spec.title, outcome, found, pitfalls=spec.pitfalls))
    return results


def exit_code(results: list[RuleResult]) -> int:
    if any(r.outcome == FAIL for r in results):
        return EXIT_FAIL
    if any(r.outcome == UNVERIFIED for r in results):
        return EXIT_UNVERIFIED
    return EXIT_OK
