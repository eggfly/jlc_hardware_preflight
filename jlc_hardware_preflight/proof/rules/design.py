"""Design rules (D0xx): mistakes that DRC, ERC and netlist comparison cannot see.

Config, all in preflight.toml:
    [design]
    connector_prefixes = ["J", "CN", ...]      designator prefixes of connectors
    pinmap_min_pins = 6                        multi-row connectors from this size on need a [[pinmap]]
    pinmap_exempt = [{ ref = "J9", reason = "...", by = "a human name" }]
    power_net_regex = "VCC|VDD|..."            nets that D002 treats as power rails

    [[pinmap]]                                 evidence for the pin order of one part
    ref = "J2"
    winding = "ccw"                            "ccw" | "cw" | "zigzag", seen from above the mounted part
    source = "datasheet.pdf p.5"               where the order was read from
    verified_by = "a human name"
    anchors = { "1" = [2.2, 1.2], "12" = [-2.2, 1.2], "24" = [2.2, -1.2] }   optional, mm, y up, seen from the
                                               mounting side; any origin and rotation, never mirrored
    anchor_tol_mm = 0.05                       optional
"""
from __future__ import annotations

import math
import re
from collections import defaultdict
from statistics import median

from ..core import ERROR, WARN, Finding, Unverified, rule
from ..loaders.design import Component, design_for

CONNECTOR_PREFIXES = ["J", "CN", "P", "FPC", "X", "CON"]
PINMAP_MIN_PINS = 6
POWER_NET_REGEX = r"VCC|VDD|VBAT|VBUS|3V3|5V|GND"
ROW_TOL_MM = 0.15  # pads closer than this to one straight line form a single row
SPECIAL_PAD_RATIO = 1.5  # area ratio to the median pad that marks an exposed pad or a fixing tab


# ---- geometry -------------------------------------------------------------------

def _seen_from_mounting_side(c: Component) -> dict[str, tuple[float, float, float]]:
    """number -> (x, y, area) relative to the component; pads sharing a number are merged to their mean position."""
    groups = defaultdict(list)
    for p in c.pads:
        if p.number:
            groups[p.number].append(p)
    flip = -1 if c.side == "bottom" else 1
    return {n: (flip * (sum(p.x for p in g) / len(g) - c.x), sum(p.y for p in g) / len(g) - c.y,
                sum(p.w * p.h for p in g)) for n, g in groups.items()}


def _single_row(pts) -> bool:
    """True if all points lie within ROW_TOL_MM of the line through the two most distant ones."""
    a = pts[0]
    b = max(pts, key=lambda p: math.dist(a[:2], p[:2]))
    a = max(pts, key=lambda p: math.dist(b[:2], p[:2]))
    length = math.dist(a[:2], b[:2])
    if length == 0:
        return True
    return all(abs((b[0] - a[0]) * (p[1] - a[1]) - (b[1] - a[1]) * (p[0] - a[0])) / length <= ROW_TOL_MM for p in pts)


def _ring(pts) -> str | None:
    """'ccw' / 'cw' if the sequence walks exactly once around its centre without turning back."""
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    cx, cy = (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2
    if any(math.hypot(x - cx, y - cy) < 0.02 for x, y in zip(xs, ys)):
        return None
    ang = [math.atan2(y - cy, x - cx) for x, y in zip(xs, ys)]
    steps = [(b - a + math.pi) % math.tau - math.pi for a, b in zip(ang, ang[1:] + ang[:1])]
    if abs(abs(sum(steps)) - math.tau) > 0.01:
        return None
    sign = 1 if sum(steps) > 0 else -1
    if any(s * sign < -0.01 for s in steps):
        return None
    return "ccw" if sign > 0 else "cw"


def winding(c: Component) -> str | None:
    """Pin order of a part seen from above the part.

    None      fewer than 4 numbered pads, or all in one row: nothing to check
    ccw / cw  the numbers run once around the part
    zigzag    numbered pads in several rows, any other order (dual-row headers 1-2/3-4, grids)
    other     the pads mostly carry non-integer numbers (BGA, USB-C), so there is no sequence
    """
    pins = _seen_from_mounting_side(c)
    if len(pins) < 4 or _single_row(list(pins.values())):
        return None
    ints = sorted((int(n), p) for n, p in pins.items() if n.isascii() and n.isdigit() and int(n) > 0)
    if len(ints) < 4 or len(ints) * 2 < len(pins):
        return "other"
    pts = [p for _, p in ints]
    if _single_row(pts):
        return None
    return _ring(_without_trailing_special_pads(pts)) or _ring(pts) or "zigzag"


def _without_trailing_special_pads(pts):
    """Drop exposed pads and fixing tabs numbered after the contacts, unless too little would remain."""
    typical = median(p[2] for p in pts)
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    cx, cy, hw, hh = (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2, (max(xs) - min(xs)) / 2, (max(ys) - min(ys)) / 2
    core = list(pts)
    while core:
        x, y, area = core[-1]
        odd = area > SPECIAL_PAD_RATIO * typical or area * SPECIAL_PAD_RATIO < typical
        inside = abs(x - cx) < 0.6 * hw and abs(y - cy) < 0.6 * hh
        if not (odd or inside):
            break
        core.pop()
    return pts if len(core) < 4 or _single_row(core) else core


def _fit_error(got: list[tuple[float, float]], want: list[tuple[float, float]]) -> float:
    """Largest distance left after the best rotation and shift of `want` onto `got`."""
    n = len(got)
    gx, gy = sum(p[0] for p in got) / n, sum(p[1] for p in got) / n
    wx, wy = sum(p[0] for p in want) / n, sum(p[1] for p in want) / n
    g = [(x - gx, y - gy) for x, y in got]
    w = [(x - wx, y - wy) for x, y in want]
    a = math.atan2(sum(p[0] * q[1] - p[1] * q[0] for p, q in zip(w, g)),
                   sum(p[0] * q[0] + p[1] * q[1] for p, q in zip(w, g)))
    c, s = math.cos(a), math.sin(a)
    return max(math.hypot(c * x - s * y - u, s * x + c * y - v) for (x, y), (u, v) in zip(w, g))


# ---- D001 -------------------------------------------------------------------------

def _is_connector(ref: str, prefixes: list[str]) -> bool:
    m = re.match(r"[A-Za-z]+", ref)
    return bool(m) and m.group(0).upper() in {p.upper() for p in prefixes}


def _check_pinmap(c: Component, computed: str, pm: dict) -> str | None:
    """Problem with the evidence for this part, or None if it proves the footprint."""
    missing = [k for k in ("source", "verified_by") if not str(pm.get(k) or "").strip()]
    if missing:
        return f"its [[pinmap]] lacks {' and '.join(missing)}, so it proves nothing"
    declared = pm.get("winding")
    if declared not in ("ccw", "cw", "zigzag"):
        return f'its [[pinmap]] has winding {declared!r}; expected "ccw", "cw" or "zigzag"'
    unordered = computed in ("zigzag", "other")
    if declared != ("zigzag" if unordered else computed):
        word = "MIRRORED: " if {declared, computed} == {"ccw", "cw"} else ""
        return f"{word}the footprint is numbered {computed}, but {pm['source']} says {declared}"
    anchors = pm.get("anchors") or {}
    pins = _seen_from_mounting_side(c)
    unknown = sorted(set(anchors) - set(pins))
    if unknown:
        return f"its [[pinmap]] has anchors for pins the footprint does not have: {', '.join(unknown)}"
    try:
        want = [(float(x), float(y)) for x, y in anchors.values()]
    except (TypeError, ValueError):
        return "its [[pinmap]] anchors must have the form { \"1\" = [x, y] }"
    if unordered and (len(want) < 3 or _single_row(want)):
        return (f"its numbering is {computed}, which looks the same when mirrored; the [[pinmap]] needs anchors for at "
                f"least 3 pins that are not in one line")
    if len(want) < 2:
        return None if not want else "its [[pinmap]] has a single anchor, which proves nothing; give at least 2"
    got = [pins[n][:2] for n in anchors]
    tol = float(pm.get("anchor_tol_mm", 0.05))
    err = _fit_error(got, want)
    if err <= tol:
        return None
    if _fit_error(got, [(-x, y) for x, y in want]) <= tol:
        return f"MIRRORED: the footprint matches the anchors from {pm['source']} only as a mirror image"
    return f"its pads differ from the anchors in {pm['source']} by {err:.3f} mm (tolerance {tol:g} mm)"


@rule("D001", "Pin order is not mirrored", needs=("design",))
def d001(ctx):
    cfg = ctx.cfg.get("design", {})
    prefixes = cfg.get("connector_prefixes", CONNECTOR_PREFIXES)
    min_pins = cfg.get("pinmap_min_pins", PINMAP_MIN_PINS)
    design = design_for(ctx)
    pinmaps: dict[str, list[dict]] = defaultdict(list)
    for pm in ctx.cfg.get("pinmap", []):
        pinmaps[pm.get("ref", "")].append(pm)
    out, exempt = [], set()
    for e in cfg.get("pinmap_exempt", []):
        if all(str(e.get(k) or "").strip() for k in ("ref", "reason", "by")):
            exempt.add(e["ref"])
        else:
            out.append(Finding("D001", ERROR, f"[design].pinmap_exempt entry {e.get('ref')!r} needs ref, reason and by.",
                               ref=e.get("ref"), fix="complete the entry"))
    known = {c.ref for c in design.all_components}
    for ref in sorted(set(pinmaps) - known):
        out.append(Finding("D001", ERROR, f"[[pinmap]] refers to {ref!r}, which is not in the design.", ref=ref,
                           fix="correct the ref in preflight.toml"))

    for c in design.all_components:
        evidence = pinmaps.get(c.ref, [])
        computed = winding(c)
        if computed is None:
            if evidence:
                out.append(Finding("D001", WARN, f"{c.ref} has a [[pinmap]], but its pads form a single row or are fewer "
                                   f"than 4, so the pin order was not checked.", ref=c.ref, x=c.x, y=c.y,
                                   fix="check pin 1 by hand"))
            continue
        if c.ref in exempt:
            continue
        pins = len({p.number for p in c.pads if p.number})
        problem, fix = None, "check the pin order against the physical part, then add a [[pinmap]] entry"
        if len(evidence) > 1:
            problem = "it has more than one [[pinmap]] entry"
        elif evidence:
            problem = _check_pinmap(c, computed, evidence[0])
            fix = ("correct the pad numbers of the footprint (turning the part cannot repair a mirror image)"
                   if problem and "MIRRORED" in problem else "correct the [[pinmap]] entry or the footprint")
        elif computed == "cw":
            problem = "non-standard clockwise numbering: prove it against the physical part"
        elif _is_connector(c.ref, prefixes) and pins >= min_pins:
            problem = (f"connector pin order ({computed}) must be proven against the mating part's drawing or a photo; "
                       f"DRC cannot see mirroring")
        if problem:
            out.append(Finding("D001", ERROR, f"{c.ref} ({c.footprint or 'no footprint name'}, {pins} pins): {problem}.",
                               layer=c.side, ref=c.ref, x=c.x, y=c.y, fix=fix))
    return out


# ---- D002, D003 -------------------------------------------------------------------

@rule("D002", "No dangling pads or single-pad nets on placed parts", needs=("design",))
def d002(ctx):
    design = design_for(ctx)
    try:
        power = re.compile(ctx.cfg.get("design", {}).get("power_net_regex", POWER_NET_REGEX), re.I)
    except re.error as e:
        raise Unverified(f"[design].power_net_regex is not a valid regular expression: {e}") from None
    if ctx.cfg.get("inputs", {}).get("bom") or "bom" in ctx.__dict__:
        placed = set(ctx.bom.by_ref) - set(ctx.assembly.get("dnp", []))
    else:
        placed = {c.ref for c in design.all_components if c.in_bom is not False}

    # A pin may consist of several pads; pads without a number count by position.
    pins = defaultdict(dict)
    for c in design.all_components:
        for p in c.pads:
            pins[p.net][(id(c), p.number or (p.x, p.y))] = (c, p)
    for p in design.free_pads:
        pins[p.net][(None, p.x, p.y)] = (None, p)

    def name(c, p):
        return f"{c.ref}.{p.number or '?'}"

    out = []
    open_pads = [name(c, p) for c, p in pins.pop("", {}).values() if c is not None and c.ref in placed]
    if open_pads:
        out.append(Finding("D002", WARN, f"{len(open_pads)} pads of placed parts have no net: {', '.join(open_pads[:10])}"
                           f"{' …' if len(open_pads) > 10 else ''}.", ref="no net", measured=len(open_pads),
                           fix="confirm that these pins are meant to stay open"))
    single = []
    for net, members in sorted(pins.items()):
        if len(members) != 1:
            continue
        ((c, p),) = members.values()
        if power.search(net):
            out.append(Finding("D002", ERROR, f"Power net {net} reaches only one pad"
                               f"{f' ({name(c, p)})' if c else ''}.", ref=net, x=p.x, y=p.y, measured=1, limit=2,
                               fix="connect the rail or correct the net name"))
        elif c is not None and c.ref in placed:
            single.append(f"{net} ({name(c, p)})")
    if single:
        out.append(Finding("D002", WARN, f"{len(single)} nets reach only one pad: {', '.join(single[:10])}"
                           f"{' …' if len(single) > 10 else ''}.", ref="single-pad nets", measured=len(single),
                           fix="connect them or remove the net labels"))
    return out


@rule("D003", "Every component has a unique designator", needs=("design",))
def d003(ctx):
    design = design_for(ctx)
    out = [Finding("D003", ERROR, f"{c.ref} is used by more than one component.", ref=c.ref, x=c.x, y=c.y,
                   fix="give every component its own designator") for c in design.duplicates]
    out += [Finding("D003", ERROR, f"A component ({c.footprint or 'no footprint name'}) has no designator.", x=c.x, y=c.y,
                    fix="assign a designator") for c in design.unnamed]
    return out
