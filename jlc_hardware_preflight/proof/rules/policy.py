"""Policy rules (P0xx): the project's own hard constraints. A rule is n/a when its key is absent.

    [policy]
    via_sizes = [[0.45, 0.20]]                 allowed [pad, drill] in mm
    min_trace_mm = 0.1143
    power_nets = { "VBAT" = 0.20 }             regex that must match the whole net name -> minimum width in mm
    locked_refs = "locked.json"                { "J2": { "x": 1, "y": 2, "rotation": 90, "side": "top" } }

    [[policy.keepouts]]
    name = "battery"
    side = "top"                               "top" | "bottom" | "both" (both includes inner layers)
    polygon = [[0, 0], [10, 0], [10, 10]]      mm, CPL coordinates
    allow = ["BT1"]                            optional
    copper = true                              optional: also vias and tracks
"""
from __future__ import annotations

import json
import re
from collections import defaultdict

from shapely.geometry import LineString, Point, Polygon

from ..core import ERROR, Finding, NotApplicable, Unverified, rule
from ..loaders.design import design_for
from .assembly import pad_shape

VIA_TOL_MM = 0.005
WIDTH_TOL_MM = 1e-4  # mil-to-mm rounding
MOVE_TOL_MM = 0.005
MOVE_TOL_DEG = 0.01


def _policy(ctx, *keys):
    values = [ctx.cfg.get("policy", {}).get(k) for k in keys]
    if all(v is None for v in values):
        raise NotApplicable
    return values if len(keys) > 1 else values[0]


def _supplied(design, section: str) -> list:
    if section in design.missing:
        raise Unverified(f"the design file has no {section!r} section; export it")
    return getattr(design, section)


@rule("P001", "Only the allowed via sizes are used", needs=("design",), source="[policy].via_sizes")
def p001(ctx):
    allowed = _policy(ctx, "via_sizes")
    try:
        allowed = [(float(p), float(d)) for p, d in allowed]
    except (TypeError, ValueError):
        raise Unverified("[policy].via_sizes must be a list of [pad, drill] pairs in mm") from None
    groups = defaultdict(list)
    for v in _supplied(design_for(ctx), "vias"):
        if not any(abs(v.pad_d - p) <= VIA_TOL_MM and abs(v.drill_d - d) <= VIA_TOL_MM for p, d in allowed):
            groups[round(v.pad_d, 3), round(v.drill_d, 3)].append(v)
    names = ", ".join(f"{p:g}/{d:g}" for p, d in allowed)
    return [Finding("P001", ERROR, f"{len(vs)} vias are {p:g}/{d:g} mm (pad/drill); allowed: {names}.",
                    ref=f"via {p:g}/{d:g}", x=vs[0].x, y=vs[0].y, measured=p, fix="change the via size")
            for (p, d), vs in sorted(groups.items())]


@rule("P002", "Tracks keep the project's minimum widths", needs=("design",),
      source="[policy].min_trace_mm, [policy].power_nets")
def p002(ctx):
    minimum, power = _policy(ctx, "min_trace_mm", "power_nets")
    design = design_for(ctx)
    tracks = _supplied(design, "tracks")
    if not tracks:
        raise Unverified("the design has no copper tracks; supply the routed board")
    out = []

    def report(limit: float, chosen, label: str):
        groups = defaultdict(list)
        for t in chosen:
            if t.width < limit - WIDTH_TOL_MM:
                groups[t.net].append(t)
        for net, ts in sorted(groups.items()):
            w = min(t.width for t in ts)
            out.append(Finding("P002", ERROR, f"{label} {net or '(no net)'} has {sum(t.length for t in ts):.2f} mm of track "
                               f"in {len(ts)} segments narrower than {limit:g} mm (narrowest {w:.4g} mm).",
                               layer=ts[0].layer, ref=net, x=ts[0].x1, y=ts[0].y1, measured=w, limit=limit,
                               fix="widen the tracks"))

    if minimum is not None:
        report(float(minimum), tracks, "Net")
    nets = {t.net for t in tracks} | {p.net for c in design.all_components for p in c.pads}
    for pattern, limit in (power or {}).items():
        try:
            rx = re.compile(pattern)
        except re.error as e:
            raise Unverified(f"[policy].power_nets key {pattern!r} is not a valid regular expression: {e}") from None
        if not any(rx.fullmatch(n) for n in nets if n):
            out.append(Finding("P002", ERROR, f"[policy].power_nets pattern {pattern!r} matches no net in the design.",
                               ref=pattern, fix="correct the pattern (it must match the whole net name)"))
        report(float(limit), (t for t in tracks if rx.fullmatch(t.net)), "Power net")
    return out


@rule("P003", "Locked parts have not moved", needs=("design",), source="[policy].locked_refs")
def p003(ctx):
    rel = _policy(ctx, "locked_refs")
    path = ctx.dir / rel
    try:
        locked = json.loads(path.read_text(encoding="utf-8"))
        locked = {ref: {"side": v["side"], **{k: float(v[k]) for k in ("x", "y", "rotation")}}
                  for ref, v in locked.items()}
    except OSError:
        raise Unverified(f"[policy].locked_refs = {rel!r} cannot be read") from None
    except (ValueError, KeyError, TypeError, AttributeError) as e:
        raise Unverified(f"{rel} must map each ref to x, y, rotation and side ({e!r})") from None
    if not locked:
        raise Unverified(f"{rel} lists no parts")
    design = design_for(ctx)
    out = []
    for ref, want in sorted(locked.items()):
        c = design.components.get(ref)
        if c is None:
            out.append(Finding("P003", ERROR, f"Locked part {ref} is missing from the design.", ref=ref,
                               fix="restore the part"))
            continue
        move = max(abs(c.x - want["x"]), abs(c.y - want["y"]))
        turn = abs((c.rotation - want["rotation"] + 180) % 360 - 180)
        if move > MOVE_TOL_MM or turn > MOVE_TOL_DEG or c.side != want["side"]:
            out.append(Finding("P003", ERROR, f"Locked part {ref} moved: now ({c.x:.3f}, {c.y:.3f}) mm, {c.rotation:g}°, "
                               f"{c.side}; locked at ({want['x']:.3f}, {want['y']:.3f}) mm, {want['rotation']:g}°, "
                               f"{want['side']}.", ref=ref, x=c.x, y=c.y, measured=move, limit=MOVE_TOL_MM,
                               fix="put the part back, or have its owner update the lock file"))
    return out


@rule("P004", "Keep-out areas are empty", needs=("design",), source="[policy].keepouts")
def p004(ctx):
    keepouts = _policy(ctx, "keepouts")
    design = design_for(ctx)
    out = []
    for i, k in enumerate(keepouts):
        name, side = k.get("name") or f"#{i + 1}", k.get("side")
        try:
            area = Polygon(k.get("polygon") or [])
        except (TypeError, ValueError):
            area = Polygon()
        if side not in ("top", "bottom", "both") or area.is_empty or not area.is_valid:
            raise Unverified(f'keep-out {name}: needs side = "top" | "bottom" | "both" and a simple polygon with at least '
                             f"3 points")
        allow = set(k.get("allow", []))

        def hit(shape):
            return area.intersects(shape) and not area.touches(shape)

        def add(ref, what, x, y):
            out.append(Finding("P004", ERROR, f"Keep-out {name} ({side}) contains {what}.", layer=side, ref=ref, x=x, y=y,
                               fix="move it out of the keep-out"))

        for c in design.all_components:
            if c.ref in allow:
                continue
            inside = [p for p in c.pads if (side == "both" or p.side == side or p.plated_hole) and hit(pad_shape(p))]
            if inside:
                add(c.ref, f"{len(inside)} pads of {c.ref or 'an unnamed part'}", inside[0].x, inside[0].y)
        if k.get("copper"):
            nets = defaultdict(list)
            for v in _supplied(design, "vias"):
                if hit(Point(v.x, v.y).buffer(v.pad_d / 2)):
                    nets[v.net].append(("via", v.x, v.y))
            for t in _supplied(design, "tracks"):
                if side in ("both", t.layer) and hit(LineString([(t.x1, t.y1), (t.x2, t.y2)]).buffer(t.width / 2)):
                    nets[t.net].append(("track", t.x1, t.y1))
            for net, items in sorted(nets.items()):
                n = sum(kind == "via" for kind, *_ in items)
                add(net, f"{n} vias and {len(items) - n} tracks of net {net or '(none)'}", *items[0][1:])
    return out
