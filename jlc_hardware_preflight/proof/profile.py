"""Fab capability profiles: every limit is data with a source, never a constant buried in a rule.

A profile is a TOML file with a [meta] table and a list of [[cap]] entries:

    [[cap]]
    key        = "via.min_drill_mm"
    value      = 0.15
    when       = { layers_min = 4 }        # optional; matched against [order] in preflight.toml
    surcharge  = true                      # optional; allowed but costs extra / needs a paid option
    note       = "..."                     # optional
    source     = "https://..."             # required
    confidence = "verified"                # verified | secondary | unverified
    checked    = "2026-12-23"

`when` matching, for each condition `k = v`:
    k = scalar        order[k] == v
    k = [a, b]        order[k] in list
    k_min / k_max     numeric bounds on order[k]
Entries are tried in file order; the first match wins, so put specific entries before general ones.
"""
from __future__ import annotations

import tomllib
from dataclasses import dataclass
from pathlib import Path

from .core import Unverified

HERE = Path(__file__).parent / "profiles"


@dataclass(frozen=True)
class Cap:
    key: str
    value: object
    source: str
    confidence: str = "unverified"
    surcharge: bool = False
    note: str = ""

    def __float__(self):
        return float(self.value)


def load_profile(fab: str, override: str | None, project_dir: Path) -> dict:
    path = (project_dir / override) if override else HERE / f"{fab}.toml"
    if not path.exists():
        raise Unverified(f"no capability profile for fab {fab!r} ({path})")
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    for c in data.get("cap", []):
        if not c.get("source"):
            raise ValueError(f"profile {path.name}: cap {c.get('key')} has no source")
    return data


def _match(when: dict, order: dict) -> bool:
    for k, v in when.items():
        if k.endswith("_min") or k.endswith("_max"):
            base = k[:-4]
            if base not in order:
                return False
            if k.endswith("_min") and not order[base] >= v:
                return False
            if k.endswith("_max") and not order[base] <= v:
                return False
        elif isinstance(v, list):
            if order.get(k) not in v:
                return False
        elif order.get(k) != v:
            return False
    return True


def lookup(profile: dict, key: str, order: dict) -> Cap:
    seen = False
    for c in profile.get("cap", []):
        if c["key"] != key:
            continue
        seen = True
        if _match(c.get("when", {}), order):
            return Cap(key, c["value"], c["source"], c.get("confidence", "unverified"),
                       bool(c.get("surcharge")), c.get("note", ""))
    if seen:
        raise Unverified(f"capability {key!r} has no entry matching this order {order}; "
                         f"the fab may not offer this combination")
    raise Unverified(f"capability {key!r} is not in the profile")
