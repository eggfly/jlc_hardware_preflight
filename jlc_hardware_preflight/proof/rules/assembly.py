"""Assembly rules (A0xx): can the fab populate this board from the BOM and CPL as exported?

Config, all in preflight.toml:
    [assembly]
    dnp = ["R9"]             parts left unpopulated on purpose
    consigned = ["U3"]       parts the customer supplies to the fab
    hand_solder = ["J5"]     parts the customer solders after delivery
    sides = "top"            "top" | "both": the sides the fab populates
    paste_ok = ["TP1"]       unpopulated footprints that may keep their stencil openings
"""
from __future__ import annotations

import re

from shapely import affinity
from shapely.geometry import Point, box

from ..core import ERROR, WARN, Finding, NotApplicable, Unverified, rule
from ..loaders.design import design_for

POSITION_TOL_MM = 0.05  # CPL files are rounded; anything larger is a stale export
ROTATION_TOL_DEG = 0.5
PASTE_MIN_COVER = 0.05  # share of a pad covered by stencil openings that counts as "has paste"


def _require_assembly(ctx) -> None:
    if ctx.order_value("assembly") == "none":
        raise NotApplicable


def _refs(ctx, key: str) -> set[str]:
    v = ctx.assembly.get(key, [])
    if not isinstance(v, list):
        raise Unverified(f"[assembly].{key} must be a list of designators")
    return set(v)


def _some(refs, n: int = 10) -> str:
    refs = sorted(refs)
    return ", ".join(refs[:n]) + (f" and {len(refs) - n} more" if len(refs) > n else "")


def pad_shape(p):
    """Outline of a pad as a rotated rectangle (a polygon pad is represented by its extent)."""
    w, h = max(p.w, 0.01), max(p.h, 0.01)
    r = box(p.x - w / 2, p.y - h / 2, p.x + w / 2, p.y + h / 2)
    return affinity.rotate(r, p.rotation, origin=(p.x, p.y)) if p.rotation else r


@rule("A001", "BOM and CPL are readable and free of duplicate designators", needs=("bom", "cpl"))
def a001(ctx):
    _require_assembly(ctx)
    out = []
    for name, table in (("BOM", ctx.bom), ("CPL", ctx.cpl)):
        for p in table.problems:
            out.append(Finding("A001", ERROR, f"{name} {p}.", layer=name, ref=p, fix=f"export the {name} again"))
        for ref in sorted(set(table.duplicates)):
            out.append(Finding("A001", ERROR, f"{ref} is listed more than once in the {name}.", layer=name, ref=ref,
                               fix="give every part a unique designator, then export again"))
    return out


@rule("A002", "Every BOM designator has a CPL row", needs=("bom", "cpl"))
def a002(ctx):
    _require_assembly(ctx)
    return [Finding("A002", ERROR, f"{ref} is in the BOM but has no row in the CPL, so it cannot be placed.", ref=ref,
                    fix="export BOM and CPL from the same design state")
            for ref in ctx.bom.by_ref if ref not in ctx.cpl.parts]


@rule("A003", "Every CPL row without a BOM line is declared as not placed", needs=("bom", "cpl"))
def a003(ctx):
    _require_assembly(ctx)
    dnp, hand = _refs(ctx, "dnp"), _refs(ctx, "hand_solder")
    bom, cpl = ctx.bom.by_ref, ctx.cpl.parts
    out = []
    for ref, p in cpl.items():
        if ref not in bom and ref not in dnp | hand:
            out.append(Finding("A003", ERROR, f"{ref} is in the CPL but not in the BOM, and is not declared as "
                               f"unpopulated.", ref=ref, x=p.x, y=p.y,
                               fix="add it to the BOM, or list it in [assembly].dnp / hand_solder and drop the CPL row"))
    for ref in sorted(dnp & set(bom)):
        out.append(Finding("A003", ERROR, f"{ref} is in [assembly].dnp but the BOM still orders it.", ref=ref,
                           fix="remove it from the BOM or from [assembly].dnp"))
    for key in ("dnp", "consigned", "hand_solder", "paste_ok"):
        unknown = _refs(ctx, key) - set(bom) - set(cpl)
        if unknown:
            out.append(Finding("A003", WARN, f"[assembly].{key} names parts found in neither BOM nor CPL: "
                               f"{_some(unknown)}.", ref=key, fix="correct the designators in preflight.toml"))
    return out


@rule("A004", "Every BOM line has a part number the fab can order", needs=("bom",), source="smt.part_number_regex")
def a004(ctx):
    _require_assembly(ctx)
    pattern = str(ctx.cap("smt.part_number_regex").value)
    supplied = _refs(ctx, "consigned") | _refs(ctx, "hand_solder")
    out = []
    for line in ctx.bom.lines:
        if re.search(pattern, line.supplier_part):
            continue
        open_refs = [r for r in line.designators if r not in supplied]
        if open_refs:
            what = f"part number {line.supplier_part!r} is not orderable" if line.supplier_part else "no part number"
            out.append(Finding("A004", ERROR, f"BOM line {_some(open_refs)} ({line.mpn or line.comment or '?'}): {what} "
                               f"at the fab (expected {pattern}).", ref=open_refs[0],
                               fix="choose a part from the fab's library, or list the refs in [assembly].consigned / "
                                   "hand_solder"))
    return out


@rule("A005", "Every placed part lies on the board, away from the edge", needs=("bom", "cpl", "gerber"),
      source="smt.min_part_center_to_edge_mm")
def a005(ctx):
    _require_assembly(ctx)
    limit = float(ctx.cap("smt.min_part_center_to_edge_mm"))
    outline = ctx.board.outline
    if outline is None or outline.is_empty:
        raise Unverified("the Gerber set has no usable board outline")
    skip = _refs(ctx, "dnp") | _refs(ctx, "hand_solder")
    out = []
    for ref in ctx.bom.by_ref:
        p = ctx.cpl.parts.get(ref)
        if p is None or ref in skip:
            continue
        at = Point(p.x, p.y)
        dist = outline.boundary.distance(at)
        if not outline.covers(at):
            out.append(Finding("A005", ERROR, f"{ref} is placed {dist:.2f} mm outside the board outline.", ref=ref,
                               x=p.x, y=p.y, measured=-dist, limit=limit,
                               fix="use one origin for Gerber and CPL, or move the part onto the board"))
        elif dist < limit:
            out.append(Finding("A005", WARN, f"The centre of {ref} is {dist:.2f} mm from the board edge "
                               f"(recommended minimum {limit:g} mm).", ref=ref, x=p.x, y=p.y, measured=dist,
                               limit=limit, fix="move the part inwards or order edge rails"))
    return out


@rule("A006", "No solder paste on unpopulated footprints", needs=("bom", "design", "gerber"))
def a006(ctx):
    _require_assembly(ctx)
    design, board = design_for(ctx), ctx.board
    placed = set(ctx.bom.by_ref) - _refs(ctx, "dnp")
    paste_ok = _refs(ctx, "paste_ok")
    # A fab that cuts the stencil from its own part data ignores the paste Gerber for unselected parts
    # ([order].stencil = "fab", the JLCPCB assembly default): WARN. A stencil cut from this Gerber prints it: ERROR.
    severity = WARN if ctx.order.get("stencil", "gerber") == "fab" else ERROR
    out, unknown = [], []
    for c in design.all_components:
        if c.ref in placed or c.ref in paste_ok:
            continue
        hit = []
        for p in c.pads:
            layer = board.paste.get("F" if p.side == "top" else "B")
            if layer is not None:
                shape = pad_shape(p)
                has = shape.intersection(layer.geom).area > PASTE_MIN_COVER * shape.area
            elif p.has_paste is None:
                unknown.append(c.ref or "(unnamed)")
                continue
            else:
                has = p.has_paste
            if has:
                hit.append(p)
        if hit:
            out.append(Finding("A006", severity, f"{c.ref or '(unnamed part)'} is not populated but {len(hit)} of its "
                               f"{len(c.pads)} pads have stencil openings.", layer=f"paste {hit[0].side}", ref=c.ref,
                               x=hit[0].x, y=hit[0].y, measured=len(hit), limit=0,
                               fix="remove the paste opening from the footprint, or list the ref in "
                                   "[assembly].paste_ok"))
    if unknown and not out:
        raise Unverified(f"no paste Gerber layer for the side of {_some(set(unknown))}; add it to the Gerber set")
    return out


@rule("A007", "CPL matches the design (not a stale export)", needs=("cpl", "design"))
def a007(ctx):
    _require_assembly(ctx)
    design = design_for(ctx)
    out = []
    for ref, p in ctx.cpl.parts.items():
        c = design.components.get(ref)
        if c is None:
            out.append(Finding("A007", ERROR, f"{ref} is in the CPL but not in the design.", ref=ref, x=p.x, y=p.y,
                               fix="export the CPL again"))
            continue
        diffs = []
        if p.layer != c.side:
            diffs.append(f"side {p.layer} instead of {c.side}")
        # EDA tools report either the footprint origin or the centre of the pads.
        centres = [(c.x, c.y)]
        if c.pads:
            x0, y0, x1, y1 = zip(*(pad_shape(q).bounds for q in c.pads))
            xs, ys = [q.x for q in c.pads], [q.y for q in c.pads]
            centres += [((min(x0) + max(x1)) / 2, (min(y0) + max(y1)) / 2),
                        ((min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2)]
        off = min(max(abs(p.x - x), abs(p.y - y)) for x, y in centres)
        if off > POSITION_TOL_MM:
            diffs.append(f"position off by {off:.3f} mm")
        turn = abs((p.rotation - c.rotation + 180) % 360 - 180)
        if turn > ROTATION_TOL_DEG:
            diffs.append(f"rotation {p.rotation:g}° instead of {c.rotation:g}°")
        if p.pad1 and c.pads and not diffs:
            gap = min(max(abs(p.pad1[0] - q.x), abs(p.pad1[1] - q.y)) for q in c.pads)
            if gap > POSITION_TOL_MM:
                diffs.append(f"first pad is {gap:.3f} mm from every pad of the design")
        if diffs:
            out.append(Finding("A007", ERROR, f"{ref}: the CPL disagrees with the design ({'; '.join(diffs)}).", ref=ref,
                               x=c.x, y=c.y, measured=off, limit=POSITION_TOL_MM,
                               fix="export the CPL again from the current design"))
    return out


@rule("A008", "Parts are only on the sides the fab populates", needs=("cpl",))
def a008(ctx):
    _require_assembly(ctx)
    skip = _refs(ctx, "dnp") | _refs(ctx, "hand_solder")
    bottom = [p for p in ctx.cpl.parts.values() if p.layer == "bottom" and p.ref not in skip]
    if not bottom:
        return []
    sides = ctx.assembly.get("sides")
    if sides not in ("top", "both"):
        raise Unverified(f'the CPL has {len(bottom)} parts on the bottom; set [assembly].sides to "top" or "both"')
    if sides == "both":
        return []
    return [Finding("A008", ERROR, f"{p.ref} is on the bottom side but only the top side is assembled.", layer="bottom",
                    ref=p.ref, x=p.x, y=p.y,
                    fix='order option: [assembly].sides = "both", or move the part, or list it in dnp / hand_solder')
            for p in bottom]


# Imperial chip sizes, smallest first.
CHIP_SIZES = ("008004", "01005", "0201", "0402", "0603", "0805", "1206", "1210", "1812", "2010", "2512")
_CHIP = re.compile(r"(?<!\d)(" + "|".join(CHIP_SIZES) + r")(?!\d)")
_PASSIVE_REF = re.compile(r"^(R|C|L|FB)\d")
_PASSIVE_FOOTPRINT = re.compile(r"^(R|C|L|FB)[_-]?\d{4}")


def chip_size(ref: str, footprint: str) -> str | None:
    """Imperial size code of a passive; for names such as R_0201_0603Metric the first code is the imperial one."""
    if not (_PASSIVE_REF.match(ref) or _PASSIVE_FOOTPRINT.match(footprint)):
        return None
    m = _CHIP.search(footprint)
    return m.group(1) if m else None


@rule("A009", "Passives are not smaller than the fab can place", needs=("bom",), source="smt.min_passive_imperial")
def a009(ctx):
    _require_assembly(ctx)
    cap = ctx.cap("smt.min_passive_imperial")
    if cap.value not in CHIP_SIZES:
        raise Unverified(f"capability smt.min_passive_imperial = {cap.value!r} is not one of {', '.join(CHIP_SIZES)}")
    skip = _refs(ctx, "dnp") | _refs(ctx, "hand_solder")
    out = []
    for ref, line in ctx.bom.by_ref.items():
        size = None if ref in skip else chip_size(ref, line.footprint)
        if size and CHIP_SIZES.index(size) < CHIP_SIZES.index(cap.value):
            p = ctx.cpl.parts.get(ref) if ctx.cfg.get("inputs", {}).get("cpl") or "cpl" in ctx.__dict__ else None
            out.append(Finding("A009", WARN if cap.surcharge else ERROR,
                               f"{ref} is a {size} part; the smallest size the fab places "
                               f"{'without surcharge ' if cap.surcharge else ''}is {cap.value}.", ref=ref,
                               x=p and p.x, y=p and p.y, fix=f"use {cap.value} or larger"))
    return out
