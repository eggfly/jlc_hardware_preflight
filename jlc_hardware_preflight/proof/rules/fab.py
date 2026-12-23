"""F rules: can the fab manufacture this bare board? Input is only the Gerber/drill package and [order].

Every limit comes from the capability profile through ctx.cap(); the constants below are measuring
tolerances of this program, not fab limits.
"""
from __future__ import annotations

import math

import numpy as np
import shapely
from shapely import Point, Polygon, STRtree, box
from shapely.ops import nearest_points

from ..core import ERROR, INFO, WARN, Context, Finding, NotApplicable, Unverified, rule
from ..loaders.gerber import GerberError, Hole, Layer, polygons, quad_segs

MEASURE_TOL_MM = 0.001  # arcs are polylines (<= 0.0005 mm off per side), so "too small" means below limit - this
RING_TOL_MM = 0.005  # annular ring and pad diameter
PASTE_REGISTRATION_TOL_MM = 0.01  # paste may exceed copper / mask opening by this much on each side
MAX_PASTE_OFF_MASK = 0.10  # up to this share of an aperture may lie on solder mask (corner overhang): WARN, more: ERROR
MIN_PASTE_ON_COPPER = 0.5  # an aperture with less of its area on copper has no pad; more is an overprint
MIN_REPORTED_AREA_MM2 = 1e-4  # overlap slivers below this are rounding noise
CORNER_REACH = 1.0  # unreachable material closer than this many bit radii is a corner fillet, not a slot
MAX_LOCATIONS = 20

FINISHES = ("HASL", "LF-HASL", "ENIG", "OSP")
VIA_PROCESSES = ("tented", "plugged", "pofv", "open")


# --------------------------------------------------------------------------- helpers
def _limit(ctx: Context, key: str) -> float:
    value = ctx.cap(key).value
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise Unverified(f"capability {key!r} must be a number, the profile has {value!r}")
    return float(value)


def _list(ctx: Context, key: str) -> list:
    value = ctx.cap(key).value
    if not isinstance(value, list):
        raise Unverified(f"capability {key!r} must be a list, the profile has {value!r}")
    return value


def _is_outer(layer: Layer) -> bool:
    return layer.name in ("F.Cu", "B.Cu")


def _per_side_limit(ctx: Context, layers: list[Layer], stem: str) -> dict[str, float]:
    """{'outer': ..., 'inner': ...}, looking up only what this board needs."""
    kinds = {"outer" if _is_outer(la) else "inner" for la in layers}
    return {k: _limit(ctx, f"{stem}_{k}_mm") for k in sorted(kinds)}


def _both_sides(layers: dict[str, Layer | None], what: str, export: str) -> dict[str, Layer]:
    missing = [s for s in "FB" if layers[s] is None]
    if missing:
        raise Unverified(f"{what} Gerber missing for side {' and '.join(missing)} "
                         f"({export}); export it even when it is empty")
    return layers  # type: ignore[return-value]


def _capped(rule_id: str, findings: list[Finding], what: str) -> list[Finding]:
    """Worst MAX_LOCATIONS findings plus one that states how many were left out."""
    findings.sort(key=lambda f: (f.measured if f.measured is not None else 0.0, f.layer or "", f.x or 0, f.y or 0))
    rest = findings[MAX_LOCATIONS:]
    if rest:
        n = len(rest)
        findings = findings[:MAX_LOCATIONS] + [Finding(
            rule_id, ERROR, f"{n} further {what} violations are not listed individually", ref=f"+{n} more",
            fix="fix the listed ones and run again")]
    return findings


def _xy(point) -> dict:
    return {"x": round(point.x, 4), "y": round(point.y, 4)}


def _hole_name(h: Hole) -> str:
    return {"via": "via", "pth": "plated hole", "npth": "non-plated hole"}[h.kind] + (" slot" if h.slot_end else "")


def _vias_unknown(ctx: Context) -> bool:
    return not ctx.board.vias_separated and any(h.kind == "pth" for h in ctx.board.holes)


def _need_via_marking(what: str) -> Unverified:
    return Unverified(f"{what}: the drill files do not say which plated holes are vias; export vias separately "
                      f"(EasyEDA Drill_PTH_Through_Via.DRL) or with X2 attributes (KiCad ViaDrill)")


def _close_pairs(shapes: list, distance: float) -> list[tuple[int, int]]:
    """Index pairs i < j whose shapes are within `distance`, in deterministic order."""
    if len(shapes) < 2:
        return []
    arr = np.array(shapes, dtype=object)
    i, j = STRtree(arr).query(arr, predicate="dwithin", distance=distance)
    keep = i < j
    return sorted(zip(i[keep].tolist(), j[keep].tolist()))


# --------------------------------------------------------------------------- F001 / F002
@rule("F001", "Layer stack and board outline are complete", needs=("gerber", "order"), source="board.layer_counts")
def layer_stack(ctx: Context) -> list[Finding]:
    ordered, board = ctx.order_value("layers"), ctx.board
    out = []
    names = [la.name for la in board.copper]
    expected = ["F.Cu", *(f"In{i}.Cu" for i in range(1, ordered - 1)), "B.Cu"][:max(ordered, 1)]
    if len(names) != ordered:
        out.append(Finding("F001", ERROR, f"{len(names)} copper layers found ({', '.join(names)}) but the order "
                           f"says {ordered}", ref="layer count", measured=len(names), limit=ordered,
                           fix=f"export all copper layers or set order.layers = {len(names)}"))
    elif names != expected:
        out.append(Finding("F001", ERROR, f"copper layers are {', '.join(names)}, expected {', '.join(expected)}",
                           ref="layer names", fix="export every copper layer exactly once"))
    for la in board.copper:
        if la.geom.is_empty:
            out.append(Finding("F001", ERROR, f"copper layer {la.name} ({la.source_file}) is empty", layer=la.name,
                               ref="empty layer", fix="check the export, or order fewer layers"))
    offered = _list(ctx, "board.layer_counts")
    if ordered not in offered:
        out.append(Finding("F001", ERROR, f"the fab does not offer {ordered} layers (offered: {offered})",
                           ref="layers offered", measured=ordered, fix="order option: layers"))
    try:
        board.outline
    except GerberError as e:
        out.append(Finding("F001", ERROR, f"no usable board outline: {e.need}", ref="outline",
                           fix="design: draw one closed outline on the board outline layer"))
    return out


@rule("F002", "Board size, thickness and finish are offered", needs=("gerber", "order"),
      source="board.min_size_mm, board.max_size_mm, board.thickness_options_mm, finish.options")
def board_size(ctx: Context) -> list[Finding]:
    x0, y0, x1, y1 = ctx.board.outline.bounds
    size = sorted((x1 - x0, y1 - y0))
    out = []
    for key, bad, word in (("board.min_size_mm", lambda a, b: a < b - MEASURE_TOL_MM, "below the minimum"),
                           ("board.max_size_mm", lambda a, b: a > b + MEASURE_TOL_MM, "above the maximum")):
        limit = sorted(map(float, _list(ctx, key)))  # the fab may rotate the board
        worst = [i for i in (0, 1) if bad(size[i], limit[i])]
        if worst:
            i = worst[0]
            out.append(Finding("F002", ERROR, f"board is {size[0]:.2f} x {size[1]:.2f} mm, {word} of "
                               f"{limit[0]:g} x {limit[1]:g} mm", ref=key, measured=round(size[i], 3), limit=limit[i],
                               fix="design: change the board size or panelize"))
    thickness = ctx.order_value("thickness_mm")
    options = _list(ctx, "board.thickness_options_mm")
    if not any(math.isclose(thickness, o, abs_tol=1e-6) for o in options):
        out.append(Finding("F002", ERROR, f"thickness {thickness} mm is not offered for {ctx.order_value('layers')} "
                           f"layers (offered: {options} mm)", ref="thickness", measured=thickness,
                           fix="order option: thickness_mm"))
    finish = ctx.order_value("finish")
    options = _list(ctx, "finish.options")
    if finish not in (*FINISHES, *options):
        raise Unverified(f"[order].finish = {finish!r} is not one of {', '.join(FINISHES)}")
    if finish not in options:
        out.append(Finding("F002", ERROR, f"finish {finish} is not offered for this order (offered: {options})",
                           ref="finish", fix="order option: finish"))
    return out


# --------------------------------------------------------------------------- F003 / F004
def _narrow_draws(layer: Layer, limit: float) -> list:
    """Draws thinner than the limit that really leave thin copper.

    A thin stroke that is part of wider copper (pours and text painted with a fine pen) is not a thin
    trace, so the layer copper is opened with a disk of the limit width; what survives is wide enough.
    """
    thin = [t for t in layer.tracks if t.width_mm < limit - MEASURE_TOL_MM]
    if not thin:
        return []
    r = limit / 2 - MEASURE_TOL_MM
    wide = layer.geom.buffer(-r, quad_segs(r)).buffer(r + MEASURE_TOL_MM, quad_segs(r))
    shapely.prepare(wide)
    out = []
    for t in thin:
        axis = t.geom if t.geom.length else Point(t.geom.coords[0])
        if wide.covers(axis):
            continue
        exposed = axis.difference(wide)
        if axis.geom_type == "Point" or exposed.length > limit / 10:
            out.append((t.width_mm, exposed.representative_point()))
    return out


@rule("F003", "Trace width", needs=("gerber",), source="trace.min_width_outer_mm, trace.min_width_inner_mm")
def trace_width(ctx: Context) -> list[Finding]:
    layers, out = ctx.board.copper, []
    limits = _per_side_limit(ctx, layers, "trace.min_width")
    for la in layers:
        limit = limits["outer" if _is_outer(la) else "inner"]
        narrow = _narrow_draws(la, limit)
        if narrow:
            w, at = min(narrow, key=lambda n: (n[0], n[1].x, n[1].y))
            out.append(Finding("F003", ERROR, f"{len(narrow)} trace segments on {la.name} are narrower than "
                               f"{limit:g} mm, the narrowest is {w:.4f} mm", layer=la.name, ref=f"{len(narrow)} segments",
                               **_xy(at), measured=round(w, 4), limit=limit, fix="design: widen the trace"))
    return out


@rule("F004", "Copper to copper spacing", needs=("gerber",),
      source="trace.min_spacing_outer_mm, trace.min_spacing_inner_mm")
def copper_spacing(ctx: Context) -> list[Finding]:
    """Two copper islands of one layer that do not touch must be at least the limit apart.

    Gerber has no nets. When a design file is available, islands are labelled by the vias and pads that sit on them:
    a gap between two islands proven to be the same net (pour fragments, thermal spokes) cannot short and is a WARN;
    every other gap, including one whose nets cannot be established, is an ERROR.
    """
    layers, out, same_net = ctx.board.copper, [], []
    limits = _per_side_limit(ctx, layers, "trace.min_spacing")
    try:
        design = ctx.design
    except Unverified:
        design = None
    for la in layers:
        limit = limits["outer" if _is_outer(la) else "inner"]
        parts = la.parts
        pairs = [(i, j, shapely.shortest_line(parts[i], parts[j])) for i, j in _close_pairs(parts, limit - MEASURE_TOL_MM)]
        pairs = [(i, j, g) for i, j, g in pairs if g.length > 0]
        nets = _island_nets(design, la, parts, {k for i, j, _ in pairs for k in (i, j)}) if design and pairs else {}
        for i, j, gap_line in pairs:
            gap = gap_line.length
            a, b = nets.get(i, set()), nets.get(j, set())
            if len(a) == 1 and a == b:
                same_net.append((gap, la.name, gap_line.centroid, next(iter(a))))
                continue
            known = f" between {'/'.join(sorted(a)) or '?'} and {'/'.join(sorted(b)) or '?'}" if design else ""
            out.append(Finding("F004", ERROR, f"copper gap on {la.name}{known} is {gap:.4f} mm, the minimum is {limit:g} mm",
                               layer=la.name, **_xy(gap_line.centroid), measured=round(gap, 4), limit=limit,
                               fix="design: move the copper apart, or join it if it is the same net"))
    found = _capped("F004", out, "spacing")
    if same_net:
        gap, layer, at, net = min(same_net, key=lambda t: t[0])
        found.append(Finding("F004", WARN, f"{len(same_net)} gaps between copper of the same net are below the minimum "
                             f"(narrowest {gap:.4f} mm on {layer}, net {net}); they cannot short but may etch closed "
                             f"or leave slivers", layer=layer, **_xy(at), ref=f"{len(same_net)} same-net gaps",
                             measured=round(gap, 4), fix="design: re-pour with a larger same-net clearance, or accept it"))
    return found


def _island_nets(design, layer: Layer, parts: list, wanted: set[int]) -> dict[int, set[str]]:
    """Nets of the vias (all layers) and pads (their own side, or all layers when plated through) lying on each island."""
    side = {"F.Cu": "top", "B.Cu": "bottom"}.get(layer.name)
    points = [(v.x, v.y, v.net) for v in design.vias if v.net]
    for comp in design.components.values():
        for p in comp.pads:
            if p.net and (p.plated_hole or p.side == side):
                points.append((p.x, p.y, p.net))
    if not points:
        return {}
    tree = STRtree([Point(x, y) for x, y, _ in points])
    nets: dict[int, set[str]] = {}
    for k in wanted:
        nets[k] = {points[i][2] for i in tree.query(parts[k], predicate="intersects")}
    return nets


# --------------------------------------------------------------------------- F005 .. F008 drills
@rule("F005", "Drill and slot sizes", needs=("drill",),
      source="via.min_drill_mm, drill.min_pth_mm, drill.min_npth_mm, drill.max_mm, drill.min_slot_width_mm")
def drill_sizes(ctx: Context) -> list[Finding]:
    board, out = ctx.board, []
    unknown = _vias_unknown(ctx)
    ambiguous = False
    groups = {
        "via.min_drill_mm": [h for h in board.holes if h.kind == "via" and not h.slot_end],
        "drill.min_pth_mm": [h for h in board.holes if h.kind == "pth" and not h.slot_end],
        "drill.min_npth_mm": [h for h in board.holes if h.kind == "npth" and not h.slot_end],
        "drill.min_slot_width_mm": [h for h in board.holes if h.slot_end],
        "drill.max_mm": board.holes,
    }
    for key, holes in groups.items():
        if not holes:
            continue
        cap, limit = ctx.cap(key), _limit(ctx, key)
        is_max = key == "drill.max_mm"
        if cap.surcharge:
            out.append(Finding("F005", WARN, f"the limit {key} = {limit:g} mm used for {len(holes)} holes is a paid "
                               f"option: {cap.note or 'see ' + cap.source}", ref=f"paid {key}", limit=limit,
                               fix="confirm the paid option in the order, or use larger holes"))
        bad = [h for h in holes if (h.d > limit + MEASURE_TOL_MM if is_max else h.d < limit - MEASURE_TOL_MM)]
        if key == "drill.min_pth_mm" and unknown and bad:
            via_limit = _limit(ctx, "via.min_drill_mm")
            ambiguous = ambiguous or any(h.d >= via_limit - MEASURE_TOL_MM for h in bad)
            bad = [h for h in bad if h.d < min(via_limit, limit) - MEASURE_TOL_MM]
        for d in sorted({round(h.d, 4) for h in bad}):
            same = [h for h in bad if round(h.d, 4) == d]
            h = same[0]
            out.append(Finding("F005", ERROR, f"{len(same)} {_hole_name(h)}(s) of {d:g} mm, the "
                               f"{'maximum' if is_max else 'minimum'} is {limit:g} mm ({key})",
                               **_xy(Point(h.x, h.y)), ref=f"{len(same)} x {h.kind} {d:g}", measured=d, limit=limit,
                               fix="design: change the drill size"))
    if ambiguous and not any(f.severity == ERROR for f in out):
        raise _need_via_marking("some plated holes are large enough for a via but too small for a component hole")
    return out


def _covered_radius(layer: Layer, holes: list[Hole]) -> list[float]:
    """Radius of the largest circle (stadium for a slot) around each hole that is completely copper."""
    disks = [h.axis.buffer(h.d / 2 + MEASURE_TOL_MM, quad_segs(h.d / 2)) for h in holes]
    tree = STRtree(disks)
    filled = []
    for p in layer.parts:
        keep = []
        for ring in p.interiors:  # an opening that the drill removes anyway (donut pads) is not missing copper
            hole = Polygon(ring)
            if not len(tree.query(hole, predicate="covered_by")):
                keep.append(ring)
        filled.append(Polygon(p.exterior, keep) if len(keep) != len(p.interiors) else p)
    if not filled:
        return [0.0] * len(holes)
    parts = STRtree(filled)
    edges = [p.boundary for p in filled]
    for e in edges:
        shapely.prepare(e)
    out = []
    for h in holes:
        inside = parts.query(h.axis, predicate="covered_by")
        out.append(max((float(shapely.distance(edges[i], h.axis)) for i in inside), default=0.0))
    return out


@rule("F006", "Annular ring and via pad size", needs=("gerber", "drill"),
      source="via.min_annular_mm, via.min_pad_mm, drill.min_pth_annular_mm")
def annular_ring(ctx: Context) -> list[Finding]:
    board = ctx.board
    holes = [h for h in board.holes if h.plated]
    if not holes:
        return []
    outer = [la for la in board.copper if _is_outer(la)]
    if not outer:
        raise Unverified("the outer copper layers F.Cu / B.Cu are not in the Gerber package")
    unknown = _vias_unknown(ctx)
    kinds = {h.kind for h in holes}
    via_ring = _limit(ctx, "via.min_annular_mm") if "via" in kinds or unknown else 0.0
    via_pad = _limit(ctx, "via.min_pad_mm") if "via" in kinds or unknown else 0.0
    pth_ring = _limit(ctx, "drill.min_pth_annular_mm") if "pth" in kinds else 0.0
    out, ambiguous = [], False
    for la in outer:
        for h, r in zip(holes, _covered_radius(la, holes)):
            ring = r - h.d / 2
            as_via = ring >= via_ring - RING_TOL_MM and 2 * r >= via_pad - 2 * RING_TOL_MM
            as_pth = ring >= pth_ring - RING_TOL_MM
            if h.kind == "via" and as_via or h.kind == "pth" and as_pth:
                continue
            if h.kind == "pth" and unknown and as_via:
                ambiguous = True
                continue
            limit = pth_ring if h.kind == "pth" and not (unknown and via_ring < pth_ring) else via_ring
            if ring < limit - RING_TOL_MM:
                message = (f"annular ring of the {h.d:g} mm {_hole_name(h)} on {la.name} is {ring:.3f} mm, "
                           f"the minimum is {limit:g} mm")
                measured = ring
            else:
                message = (f"pad of the {h.d:g} mm {_hole_name(h)} on {la.name} is {2 * r:.3f} mm, "
                           f"the minimum is {via_pad:g} mm")
                measured, limit = 2 * r, via_pad
            out.append(Finding("F006", ERROR, message, layer=la.name, x=round(h.x, 4), y=round(h.y, 4), ref=h.kind,
                               measured=round(measured, 4), limit=limit, fix="design: larger pad or smaller drill"))
    if ambiguous and not out:
        raise _need_via_marking("some rings are wide enough for a via but not for a component hole")
    return _capped("F006", out, "annular ring")


@rule("F007", "Hole to hole spacing", needs=("drill",), source="drill.min_hole_to_hole_mm, via.min_via_to_via_mm")
def hole_spacing(ctx: Context) -> list[Finding]:
    """Wall to wall. A pair with a via uses via.min_via_to_via_mm, two non-via holes drill.min_hole_to_hole_mm."""
    holes = ctx.board.holes
    if len(holes) < 2:
        return []
    unknown = _vias_unknown(ctx)
    hole_limit = _limit(ctx, "drill.min_hole_to_hole_mm")
    via_limit = _limit(ctx, "via.min_via_to_via_mm") if unknown or any(h.kind == "via" for h in holes) else 0.0
    walls = [h.axis.buffer(h.d / 2, quad_segs(h.d / 2)) for h in holes]
    out, ambiguous = [], False
    for i, j in _close_pairs(walls, max(hole_limit, via_limit)):
        a, b = holes[i], holes[j]
        if a.route is not None and (a.route, a.source_file) == (b.route, b.source_file):
            continue  # consecutive segments of one routed path
        line = shapely.shortest_line(a.axis, b.axis)
        gap = a.axis.distance(b.axis) - (a.d + b.d) / 2
        # The fab publishes 0.45 mm for "pad hole to hole" (component holes) and 0.2 mm for via holes.
        # A pair that involves a via is held to the via figure; only two component / mounting holes use the larger one.
        limit = via_limit if "via" in (a.kind, b.kind) else hole_limit
        if gap >= limit - MEASURE_TOL_MM:
            continue
        if unknown and a.kind == b.kind == "pth" and gap >= via_limit - MEASURE_TOL_MM:
            ambiguous = True
            continue
        at = line.centroid if line.length else Point(a.x, a.y)
        what = f"the wall between a {a.d:g} mm {_hole_name(a)} and a {b.d:g} mm {_hole_name(b)} is {gap:.3f} mm"
        if gap <= 0:
            what = f"a {a.d:g} mm {_hole_name(a)} and a {b.d:g} mm {_hole_name(b)} overlap by {-gap:.3f} mm"
        out.append(Finding("F007", ERROR, f"{what}, the minimum is {limit:g} mm", **_xy(at), ref=f"{a.kind}-{b.kind}",
                           measured=round(gap, 4), limit=limit, fix="design: move the holes apart"))
    if ambiguous and not out:
        raise _need_via_marking("some holes are far enough apart for vias but not for component holes")
    return _capped("F007", out, "hole spacing")


@rule("F008", "Copper and holes to board edge", needs=("gerber", "drill"),
      source="edge.min_copper_clearance_mm, edge.min_hole_clearance_mm")
def edge_clearance(ctx: Context) -> list[Finding]:
    board, outline = ctx.board, ctx.board.outline
    edge = outline.boundary
    shapely.prepare(outline)
    shapely.prepare(edge)
    limit = _limit(ctx, "edge.min_copper_clearance_mm")
    out = []
    safe = outline.buffer(-(limit - MEASURE_TOL_MM), quad_segs(limit))
    shapely.prepare(safe)
    for la in board.copper:
        for part in la.parts:
            if safe.covers(part):
                continue
            for piece in polygons(part.difference(safe)):
                if outline.covers(piece):
                    gap = float(shapely.distance(edge, piece))
                    at = nearest_points(piece, edge)[0]
                    if gap >= limit - MEASURE_TOL_MM:
                        continue  # sliver from approximating the offset curve
                    message = f"copper on {la.name} is {gap:.3f} mm from the board edge, the minimum is {limit:g} mm"
                else:
                    gap, at = 0.0, piece.difference(outline).representative_point()
                    message = f"copper on {la.name} reaches over the board edge, the minimum clearance is {limit:g} mm"
                out.append(Finding("F008", ERROR, message, layer=la.name, **_xy(at), measured=round(gap, 4),
                                   limit=limit, fix="design: pull the copper back from the edge"))
    if board.holes:
        limit = _limit(ctx, "edge.min_hole_clearance_mm")
        for h in board.holes:
            inside = outline.covers(h.axis)
            gap = float(shapely.distance(edge, h.axis)) - h.d / 2
            if inside and gap >= limit - MEASURE_TOL_MM:
                continue
            message = (f"wall of the {h.d:g} mm {_hole_name(h)} is {gap:.3f} mm from the board edge" if inside and gap > 0
                       else f"the {h.d:g} mm {_hole_name(h)} cuts through or lies outside the board edge")
            out.append(Finding("F008", ERROR, f"{message}, the minimum is {limit:g} mm", x=round(h.x, 4),
                               y=round(h.y, 4), ref=h.kind, measured=round(gap if inside else min(gap, 0.0), 4),
                               limit=limit, fix="design: move the hole away from the edge"))
    return _capped("F008", out, "edge clearance")


# --------------------------------------------------------------------------- F009
@rule("F009", "Via in pad needs a filled-and-capped via process", needs=("gerber", "drill", "order"),
      source="via_in_pad.allowed_processes, via_in_pad.min_drill_mm, via_in_pad.max_drill_mm")
def via_in_pad(ctx: Context) -> list[Finding]:
    """A via, or any plated hole small enough to be one, under a paste aperture.

    A known component hole larger than via_in_pad.max_drill_mm under paste is pin-in-paste: WARN only.
    """
    board = ctx.board
    holes = [h for h in board.holes if h.plated]
    if not holes:
        return []
    paste = _both_sides(board.paste, "solder paste", "*.GTP/*.GBP, *-F_Paste/-B_Paste")
    process = ctx.order_value("via_process")
    allowed = _list(ctx, "via_in_pad.allowed_processes")
    if process not in (*VIA_PROCESSES, *allowed):  # a profile may know further processes
        raise Unverified(f"[order].via_process = {process!r} is not one of {', '.join(VIA_PROCESSES)}")
    out = []
    windows: dict[str, list[Hole]] = {}
    for side, la in paste.items():
        if not la.parts:
            continue
        copper = "F.Cu" if side == "F" else "B.Cu"
        apertures = STRtree(la.parts)
        mask = board.mask[side]
        openings = STRtree(mask.parts) if mask and mask.parts else None
        for h in holes:
            if not len(apertures.query(Point(h.x, h.y), predicate="intersects")):
                # between the paste windows of a split thermal pad
                if h.kind == "via" and openings is not None:
                    for i in openings.query(Point(h.x, h.y), predicate="intersects"):
                        if mask.parts[i].intersection(la.geom).area > MIN_REPORTED_AREA_MM2:
                            windows.setdefault(copper, []).append(h)
                            break
                continue
            at = dict(layer=copper, x=round(h.x, 4), y=round(h.y, 4), ref=h.kind)
            hi = _limit(ctx, "via_in_pad.max_drill_mm")
            if h.kind == "pth" and board.vias_separated and h.d > hi + MEASURE_TOL_MM:
                out.append(Finding("F009", WARN, f"{h.d:g} mm {_hole_name(h)} under a paste aperture on {copper}: "
                                   f"fine only for pin-in-paste soldering", **at, measured=h.d, limit=hi,
                                   fix="confirm pin-in-paste, or remove the paste"))
            elif process not in allowed:
                out.append(Finding("F009", ERROR, f"{h.d:g} mm {_hole_name(h)} inside a soldered pad on {copper}, but "
                                   f"via_process is {process!r} (via-in-pad needs one of {allowed})", **at, measured=h.d,
                                   fix=f"order option: via_process={allowed[0] if allowed else 'n/a'} or move the via"))
            else:
                lo = _limit(ctx, "via_in_pad.min_drill_mm")
                if not lo - MEASURE_TOL_MM <= h.d <= hi + MEASURE_TOL_MM:
                    out.append(Finding("F009", ERROR, f"via-in-pad drill on {copper} is {h.d:g} mm, {process} supports "
                                       f"{lo:g} to {hi:g} mm", **at, measured=h.d, limit=lo if h.d < lo else hi,
                                       fix="design: change the via drill"))
    if process not in allowed:
        for copper, hs in windows.items():
            out.append(Finding("F009", ERROR, f"{len(hs)} vias on {copper} are inside a soldered pad, between its paste "
                               f"windows: they are via-in-pad too and wick solder unless filled and capped",
                               layer=copper, x=hs[0].x, y=hs[0].y, ref=f"{len(hs)} windowed vias",
                               fix=f"order option: via_process={allowed[0] if allowed else 'n/a'} or move the vias"))
    errors = [f for f in out if f.severity == ERROR]
    return _capped("F009", errors, "via-in-pad") + [f for f in out if f.severity != ERROR]


# --------------------------------------------------------------------------- F010 outline routing
@rule("F010", "Outline can be routed", needs=("gerber",), source="outline.min_router_bit_mm")
def outline_routing(ctx: Context) -> list[Finding]:
    """Material outside the board that a round bit cannot reach without cutting the board.

    removable = surroundings - board; reachable = removable opened by the bit.
    """
    bit = _limit(ctx, "outline.min_router_bit_mm")
    r, outline = bit / 2, ctx.board.outline
    # the outer frame has corners of its own, so only look well inside it
    frame = box(*outline.bounds).buffer(4 * bit, join_style="mitre")
    window = box(*outline.bounds).buffer(bit, join_style="mitre")
    removable = frame.difference(outline)
    reachable = removable.buffer(-r + MEASURE_TOL_MM, quad_segs(r)).buffer(r, quad_segs(r))
    out, corners = [], []
    for left in polygons(removable.difference(reachable).intersection(window)):
        points = shapely.points(shapely.get_coordinates(left))
        distances = shapely.distance(reachable, points)
        k = int(np.argmax(distances))
        depth = float(distances[k])
        if left.area < 0.02 * r * r or depth < 0.02:
            continue  # flattening noise
        if depth <= CORNER_REACH * r:
            corners.append((depth, points[k]))
            continue
        width = 2 * shapely.maximum_inscribed_circle(left).length
        cutout = next((c for c in map(Polygon, outline.interiors) if c.covers(left)), None)
        where = "cutout" if cutout is not None else "slot or notch"
        is_round = cutout is not None and cutout.area > 0.98 * math.pi * (cutout.length / math.tau) ** 2
        out.append(Finding("F010", ERROR, f"a {where} in the outline is about {width:.3f} mm wide, the smallest router "
                           f"bit is {bit:g} mm", **_xy(left.representative_point()), measured=round(width, 4), limit=bit,
                           fix="design: make it a non-plated drill hole" if is_round else "design: widen the slot"))
    out = _capped("F010", out, "outline")
    if corners:
        depth, at = max(corners, key=lambda c: (c[0], c[1].x, c[1].y))
        out.append(Finding("F010", WARN, f"{len(corners)} inside corners will be rounded to r={r:g} mm by the "
                           f"{bit:g} mm router bit (up to {depth:.3f} mm of material stays)", **_xy(at),
                           ref=f"{len(corners)} corners", measured=round(depth, 4), limit=r,
                           fix="design: add a corner radius or relief if a part must fit"))
    return out


# --------------------------------------------------------------------------- F011 .. F013 mask, silk, paste
@rule("F011", "Solder mask dam", needs=("gerber",), source="mask.min_dam_mm")
def mask_dam(ctx: Context) -> list[Finding]:
    mask = _both_sides(ctx.board.mask, "solder mask", "*.GTS/*.GBS, *-F_Mask/-B_Mask")
    limit, out = _limit(ctx, "mask.min_dam_mm"), []
    for side, la in mask.items():
        gaps = [shapely.shortest_line(la.parts[i], la.parts[j])
                for i, j in _close_pairs(la.parts, limit - MEASURE_TOL_MM)]
        gaps = [g for g in gaps if g.length > 0]
        if gaps:
            g = min(gaps, key=lambda g: (round(g.length, 6), g.centroid.x, g.centroid.y))
            out.append(Finding("F011", WARN, f"{len(gaps)} solder mask dams on side {side} are narrower than {limit:g} mm "
                               f"(narrowest {g.length:.4f} mm); the fab will merge the openings", layer=f"{side}.Mask",
                               ref=f"{len(gaps)} dams", **_xy(g.centroid), measured=round(g.length, 4), limit=limit,
                               fix="design: smaller mask expansion or larger pad spacing"))
    return out


@rule("F012", "Silkscreen", needs=("gerber",), source="silk.min_line_mm")
def silkscreen(ctx: Context) -> list[Finding]:
    board, out = ctx.board, []
    if not any(board.silk.values()):
        return [Finding("F012", INFO, "the package has no silkscreen layer, the board will be unmarked")]
    limit = _limit(ctx, "silk.min_line_mm")
    for side, la in board.silk.items():
        if la is None:
            continue
        thin = [t for t in la.tracks if t.width_mm < limit - MEASURE_TOL_MM]
        if thin:
            t = min(thin, key=lambda t: (t.width_mm, t.geom.coords[0]))
            out.append(Finding("F012", WARN, f"{len(thin)} silkscreen lines on side {side} are thinner than {limit:g} mm "
                               f"(thinnest {t.width_mm:.4f} mm) and may not print", layer=f"{side}.Silk",
                               ref=f"{len(thin)} lines", **_xy(Point(t.geom.coords[0])), measured=round(t.width_mm, 4),
                               limit=limit, fix="design: use thicker silkscreen lines"))
        if la.geom.is_empty:
            continue
        mask = board.mask[side]
        if mask is None:
            raise Unverified(f"solder mask Gerber missing for side {side}, needed to check silkscreen on pads")
        overlap = la.geom.intersection(mask.geom)
        if overlap.area > MIN_REPORTED_AREA_MM2:
            out.append(Finding("F012", INFO, f"{overlap.area:.3f} mm2 of silkscreen on side {side} lies on solder mask "
                               f"openings and will be clipped", layer=f"{side}.Silk",
                               **_xy(overlap.representative_point()), measured=round(overlap.area, 4)))
    return out


@rule("F013", "Paste apertures sit on exposed copper", needs=("gerber", "order"), source="geometry only")
def paste_on_copper(ctx: Context) -> list[Finding]:
    """ERROR: paste outside the mask opening, or an aperture without a pad under it.

    An aperture inside its mask opening that is somewhat larger than the pad (deliberate overprint on
    fine-pitch parts) is a WARN.
    """
    board = ctx.board
    if ctx.order_value("assembly") == "none" and not any(board.paste.values()):
        raise NotApplicable("no assembly and no paste layers")
    paste = _both_sides(board.paste, "solder paste", "*.GTP/*.GBP, *-F_Paste/-B_Paste")
    out, warnings = [], []
    for side, la in paste.items():
        if not la.parts:
            continue
        mask, copper = board.mask[side], next((c for c in board.copper if c.name == f"{side}.Cu"), None)
        if mask is None or copper is None:
            raise Unverified(f"solder mask or copper Gerber missing for side {side}, needed to check its paste layer")
        for what, target in (("inside a solder mask opening", mask), ("on copper", copper)):
            near = STRtree(target.parts) if target.parts else None
            overprint, on_mask = [], []
            for p in la.parts:
                reach = box(*p.bounds).buffer(1.0)
                idx = near.query(reach) if near is not None else []
                local = shapely.union_all([target.parts[i].intersection(reach) for i in idx])
                miss = p.difference(local.buffer(PASTE_REGISTRATION_TOL_MM, 16))
                if miss.area <= MIN_REPORTED_AREA_MM2:
                    continue
                if target is copper and miss.area / p.area < 1 - MIN_PASTE_ON_COPPER:
                    overprint.append((miss.area / p.area, miss.representative_point()))
                    continue
                if target is mask and miss.area / p.area <= MAX_PASTE_OFF_MASK:
                    on_mask.append((miss.area / p.area, miss.representative_point()))
                    continue
                out.append(Finding("F013", ERROR, f"{miss.area:.4f} mm2 ({miss.area / p.area:.0%}) of a paste aperture on "
                                   f"side {side} is not {what}", layer=f"{side}.Paste", ref=what,
                                   **_xy(miss.representative_point()), measured=round(miss.area, 4), limit=0.0,
                                   fix="design: remove the paste or fix the pad's mask/copper"))
            if on_mask:
                share, at = max(on_mask, key=lambda o: (o[0], o[1].x, o[1].y))
                warnings.append(Finding("F013", WARN, f"{len(on_mask)} paste apertures on side {side} overhang their "
                                        f"solder mask opening slightly (up to {share:.0%} of an aperture)",
                                        layer=f"{side}.Paste", ref=f"{len(on_mask)} mask overhangs", **_xy(at),
                                        measured=round(share, 4), fix="design: shrink the paste or open the mask"))
            if overprint:
                share, at = max(overprint, key=lambda o: (o[0], o[1].x, o[1].y))
                warnings.append(Finding("F013", WARN, f"{len(overprint)} paste apertures on side {side} are larger than "
                                        f"their pads, up to {share:.0%} of an aperture prints beside the copper",
                                        layer=f"{side}.Paste", ref=f"{len(overprint)} overprints", **_xy(at),
                                        measured=round(share, 4), fix="confirm the overprint is intended"))
    out.sort(key=lambda f: (-f.measured, f.layer, f.x, f.y))
    listed = out[:MAX_LOCATIONS]
    if len(out) > MAX_LOCATIONS:
        n = len(out) - MAX_LOCATIONS
        listed.append(Finding("F013", ERROR, f"{n} further paste violations are not listed individually",
                              ref=f"+{n} more", fix="fix the listed ones and run again"))
    return listed + warnings


@rule("F014", "Paid via options are declared", needs=("gerber", "drill", "order"),
      source="cost.via_free_min_drill_mm, cost.via_free_min_pad_mm")
def paid_vias(ctx: Context) -> list[Finding]:
    """Small vias are makeable but cost extra and must be selected on the order form; an undeclared one is found at
    order review and delays the order. [order].small_via_paid = true acknowledges it."""
    vias = [h for h in ctx.board.holes if h.kind == "via" and h.slot_end is None]
    if not vias:
        return []
    free_drill = _limit(ctx, "cost.via_free_min_drill_mm")
    free_pad = _limit(ctx, "cost.via_free_min_pad_mm")
    outer = [la for la in ctx.board.copper if _is_outer(la)]
    radius = [min(rs) for rs in zip(*(_covered_radius(la, vias) for la in outer))]
    small_drill = [h for h in vias if h.d < free_drill - MEASURE_TOL_MM]
    small_pad = [h for h, r in zip(vias, radius)
                 if h.d >= free_drill - MEASURE_TOL_MM and h.d <= 0.25 + MEASURE_TOL_MM and 2 * r < free_pad - 2 * RING_TOL_MM]
    if not small_drill and not small_pad:
        return []
    declared = bool(ctx.order.get("small_via_paid"))
    out = []
    for hs, why in ((small_drill, f"drill below {free_drill:g} mm"),
                    (small_pad, f"drill of 0.2-0.25 mm with a pad below {free_pad:g} mm")):
        if hs:
            out.append(Finding("F014", INFO if declared else ERROR,
                               f"{len(hs)} vias have a {why}: the fab makes them only as a paid option",
                               x=hs[0].x, y=hs[0].y, ref=f"{len(hs)} vias", measured=min(h.d for h in hs),
                               fix="order option: select the small-via option and set [order].small_via_paid = true, "
                                   "or enlarge the vias"))
    return out
