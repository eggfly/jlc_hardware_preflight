"""Gerber (RS-274X) + Excellon loader. Pure Python + shapely; every length it returns is in mm.

    board = load_board("gerber.zip")          # or a directory (not searched recursively)

Board
    .copper      list[Layer], top -> bottom, named "F.Cu", "In1.Cu", ..., "B.Cu"
    .mask        {"F": Layer|None, "B": Layer|None}   dark = mask OPENING
    .paste       {"F": Layer|None, "B": Layer|None}   dark = stencil aperture
    .silk        {"F": Layer|None, "B": Layer|None}
    .outline     shapely Polygon of the board material, cutouts are interior rings. Computed on first
                 access; raises GerberError when the outline layer is missing or not closed.
    .holes       list[Hole], sorted
    .vias_separated  True when the source says which plated holes are vias. When False every plated
                 hole has kind "pth", and a rule must not assume it really is a component hole.
    .ignored     file names present in the package that were not used
    .notes       assumptions made while loading, in words

Layer
    .tracks      list[Track(width_mm, geom)]   one per D01 draw, dark polarity only
    .flashes     list[Flash(x, y, geom)]       one per D03, dark polarity only
    .regions     list[Polygon|MultiPolygon]    one per G36 contour, dark polarity only
    .geom        cached union of everything, polarity applied in file order
    .parts       cached list of the disjoint polygons of .geom ("islands")
    .min_draw_width   smallest track width or None

Hole
    .x .y .d .plated .kind ("via"|"pth"|"npth") .slot_end .source_file
    .route       holes that belong to one multi-segment routed path share a number, else None
    .axis        Point, or LineString for a slot (the path of the tool centre)

Anything this module does not understand raises GerberError. GerberError is an `Unverified`, so the
gate reports "could not check" instead of passing a board whose features were silently dropped.
"""
from __future__ import annotations

import math
import re
import zipfile
from dataclasses import dataclass, field
from functools import cached_property
from itertools import groupby
from pathlib import Path

import numpy as np
import shapely
from shapely import LineString, MultiPolygon, Point, Polygon, STRtree
from shapely.affinity import rotate, translate

from ..core import Unverified

INCH = 25.4
CHORD_TOL_MM = 0.0005  # max distance between a true arc and the polyline that replaces it
STITCH_TOL_MM = 0.01  # outline / region end points closer than this are the same point
ARC_RADIUS_TOL_MM = 0.05  # allowed difference between start and end radius of one arc
SAME_HOLE_TOL_MM = 0.001  # one hole listed in both the PTH and the via drill file


class GerberError(Unverified):
    """The manufacturing files cannot be read completely, so nothing about them can be proven."""


class UnsupportedGerber(GerberError, NotImplementedError):
    """Valid Gerber/Excellon, but a construct this loader does not implement."""


# --------------------------------------------------------------------------- data model
@dataclass
class Track:
    width_mm: float
    geom: LineString
    shape: Polygon | None = None  # set only when the aperture is not a circle


@dataclass
class Flash:
    x: float
    y: float
    geom: Polygon | MultiPolygon


@dataclass
class Layer:
    name: str
    source_file: str = ""
    ops: list[tuple[bool, object]] = field(default_factory=list)  # (dark, Track|Flash|region geometry)

    def _dark(self, cls) -> list:
        return [o for dark, o in self.ops if dark and isinstance(o, cls)]

    @cached_property
    def tracks(self) -> list[Track]:
        return self._dark(Track)

    @cached_property
    def flashes(self) -> list[Flash]:
        return self._dark(Flash)

    @cached_property
    def regions(self) -> list:
        return self._dark((Polygon, MultiPolygon))

    @property
    def min_draw_width(self) -> float | None:
        return min((t.width_mm for t in self.tracks), default=None)

    @cached_property
    def geom(self):
        result = Polygon()
        for dark, group in groupby(self.ops, key=lambda o: o[0]):
            shape = shapely.union_all(_shapes([o for _, o in group]))
            result = result.union(shape) if dark else result.difference(shape)
        return shapely.union_all(polygons(result))

    @cached_property
    def parts(self) -> list[Polygon]:
        return polygons(self.geom)


@dataclass
class Hole:
    x: float
    y: float
    d: float
    plated: bool
    kind: str
    slot_end: tuple[float, float] | None = None
    source_file: str = ""
    route: int | None = None

    @property
    def axis(self):
        if self.slot_end is None:
            return Point(self.x, self.y)
        return LineString([(self.x, self.y), self.slot_end])


@dataclass
class Board:
    copper: list[Layer]
    mask: dict[str, Layer | None]
    paste: dict[str, Layer | None]
    silk: dict[str, Layer | None]
    outline_layer: Layer | None
    holes: list[Hole]
    vias_separated: bool
    ignored: list[str]
    notes: list[str]

    @cached_property
    def outline(self) -> Polygon:
        if self.outline_layer is None:
            raise GerberError("the board outline layer (EasyEDA *.GKO, KiCad *-Edge_Cuts.gbr) is not in the package")
        return _stitch_outline(self.outline_layer)


# --------------------------------------------------------------------------- geometry helpers
def polygons(g) -> list[Polygon]:
    """Polygonal parts of any geometry (lines and points that overlay operations leave behind are dropped)."""
    return [p for p in shapely.get_parts(shapely.get_parts(g)) if p.geom_type == "Polygon" and not p.is_empty]


def quad_segs(radius: float) -> int:
    """Segments per quarter circle that keep the chord error under CHORD_TOL_MM."""
    if radius <= CHORD_TOL_MM:
        return 8
    return max(8, math.ceil(math.pi / 4 / math.acos(1 - CHORD_TOL_MM / radius)))


def disk(x: float, y: float, d: float) -> Polygon:
    return Point(x, y).buffer(d / 2, quad_segs(d / 2))


def _shapes(ops: list) -> list:
    out, by_width = [], {}
    for o in ops:
        if isinstance(o, Track):
            if o.shape is not None:
                out.append(o.shape)
            elif o.width_mm > 0:
                # GEOS drops a zero-length line, but a zero-length draw does print a dot
                line = o.geom if o.geom.length > 0 else Point(o.geom.coords[0])
                by_width.setdefault(o.width_mm, []).append(line)
        else:
            out.append(o.geom if isinstance(o, Flash) else o)
    for w, lines in by_width.items():
        out.extend(shapely.buffer(np.array(lines, dtype=object), w / 2, quad_segs=quad_segs(w / 2)))
    return out


def _arc(start, end, centre, ccw: bool, where: str) -> list[tuple[float, float]]:
    """Points after `start` up to and including `end`. start == end is a full circle (G75)."""
    (x0, y0), (x1, y1), (cx, cy) = start, end, centre
    r0, r1 = math.hypot(x0 - cx, y0 - cy), math.hypot(x1 - cx, y1 - cy)
    if abs(r0 - r1) > ARC_RADIUS_TOL_MM:
        raise GerberError(f"{where}: arc start radius {r0:.4f} mm and end radius {r1:.4f} mm differ")
    a0, a1 = math.atan2(y0 - cy, x0 - cx), math.atan2(y1 - cy, x1 - cx)
    sweep = (a1 - a0 if ccw else a0 - a1) % math.tau
    if start == end:
        sweep = math.tau
    r = max(r0, r1)
    step = 2 * math.acos(1 - CHORD_TOL_MM / r) if r > CHORD_TOL_MM else math.pi / 4
    n = max(1, math.ceil(sweep / step))
    sign = 1 if ccw else -1
    pts = []
    for i in range(1, n):
        a, rr = a0 + sign * sweep * i / n, r0 + (r1 - r0) * i / n
        pts.append((cx + rr * math.cos(a), cy + rr * math.sin(a)))
    return pts + [end]


def _contour(points, where: str):
    """A G36 contour. Holes drawn as cut-ins (coincident edges) make the ring invalid; make_valid resolves them."""
    if math.dist(points[0], points[-1]) > STITCH_TOL_MM:
        raise GerberError(f"{where}: region contour is not closed at ({points[-1][0]:.3f}, {points[-1][1]:.3f})")
    if len(set(points)) < 3:
        return Polygon()  # a degenerate contour has no area and prints nothing
    p = Polygon(points)
    return p if p.is_valid else MultiPolygon(polygons(shapely.make_valid(p)))


# --------------------------------------------------------------------------- aperture macros
def _evaluate(expr: str, args: dict[int, float], where: str) -> float:
    tokens = re.findall(r"\$\d+|\d+\.?\d*|\.\d+|[-+xX/()]", expr)
    if "".join(tokens) != expr or not tokens:
        raise GerberError(f"{where}: cannot parse macro expression {expr!r}")
    pos = 0

    def peek():
        return tokens[pos] if pos < len(tokens) else ""

    def take():
        nonlocal pos
        pos += 1
        return tokens[pos - 1] if pos <= len(tokens) else ""

    def atom():
        t = take()
        if t == "(":
            v = additive()
            if take() != ")":
                raise GerberError(f"{where}: unbalanced parentheses in {expr!r}")
            return v
        if t in ("+", "-"):
            return -atom() if t == "-" else atom()
        if t.startswith("$"):
            return args.get(int(t[1:]), 0.0)
        try:
            return float(t)
        except ValueError:
            raise GerberError(f"{where}: cannot parse macro expression {expr!r}") from None

    def product():
        v = atom()
        while peek() in ("x", "X", "/") and peek():
            if take() == "/":
                v /= atom()
            else:
                v *= atom()
        return v

    def additive():
        v = product()
        while peek() in ("+", "-") and peek():
            v = v + product() if take() == "+" else v - product()
        return v

    value = additive()
    if pos != len(tokens):
        raise GerberError(f"{where}: cannot parse macro expression {expr!r}")
    return value


def _macro_shape(body: list[str], params: list[float], unit: float, where: str):
    """Geometry in mm of one aperture macro instance. Exposure 0 erases earlier primitives of the macro."""
    args = dict(enumerate(params, 1))
    shape = Polygon()
    for raw in body:
        stmt = re.sub(r"\s", "", raw)
        if not stmt or stmt[0] == "0":
            continue  # primitive 0 is a comment
        if m := re.fullmatch(r"\$(\d+)=(.+)", stmt):
            args[int(m[1])] = _evaluate(m[2], args, where)
            continue
        code, *exprs = stmt.split(",")
        v = [_evaluate(e, args, where) for e in exprs]

        def need(*counts):
            if len(v) not in counts:
                raise GerberError(f"{where}: macro primitive {code} has {len(v)} parameters")

        exposure = True
        if code == "1":
            need(4, 5)
            exposure, d, x, y = v[0], v[1] * unit, v[2] * unit, v[3] * unit
            g, angle = disk(x, y, d), v[4] if len(v) == 5 else 0
        elif code in ("2", "20"):
            need(7)
            exposure, w, x0, y0, x1, y1 = v[0], *(c * unit for c in v[1:6])
            g, angle = LineString([(x0, y0), (x1, y1)]).buffer(w / 2, cap_style="flat"), v[6]
        elif code in ("21", "22"):
            need(6)
            exposure, w, h, x, y = v[0], *(c * unit for c in v[1:5])
            if code == "21":  # 21: x, y is the centre; 22 (deprecated): the lower left corner
                x, y = x - w / 2, y - h / 2
            g, angle = shapely.box(x, y, x + w, y + h), v[5]
        elif code == "4":
            need(2 * int(v[1]) + 5)
            exposure = v[0]
            xy = [c * unit for c in v[2:-1]]
            g, angle = _contour(list(zip(xy[::2], xy[1::2])), where), v[-1]
        elif code == "5":
            need(6)
            exposure, n, x, y, d = v[0], int(v[1]), v[2] * unit, v[3] * unit, v[4] * unit
            g, angle = _regular_polygon(x, y, d, n), v[5]
        elif code == "7":
            need(6)
            x, y, outer, inner, gap = (c * unit for c in v[:5])
            cross = shapely.box(x - outer, y - gap / 2, x + outer, y + gap / 2).union(
                shapely.box(x - gap / 2, y - outer, x + gap / 2, y + outer))
            g, angle = disk(x, y, outer).difference(disk(x, y, inner)).difference(cross), v[5]
        else:
            raise UnsupportedGerber(f"{where}: aperture macro primitive {code} is not supported")
        if angle:
            g = rotate(g, angle, origin=(0, 0))
        shape = shape.union(g) if exposure else shape.difference(g)
    return shape


def _regular_polygon(x, y, d, n, angle=0.0) -> Polygon:
    a0 = math.radians(angle)
    return Polygon([(x + d / 2 * math.cos(a0 + math.tau * i / n), y + d / 2 * math.sin(a0 + math.tau * i / n))
                    for i in range(n)])


# --------------------------------------------------------------------------- RS-274X
@dataclass
class _Aperture:
    shape: object  # centred on the origin, mm
    diameter: float | None  # only for a solid circle


def _statements(text: str, name: str):
    """Yield (is_extended, statement). '%...%' blocks may hold several '*'-terminated commands."""
    i = 0
    while True:
        while i < len(text) and text[i].isspace():
            i += 1
        if i >= len(text):
            return
        end = text.find("%" if text[i] == "%" else "*", i + 1)
        if end < 0:
            raise GerberError(f"{name}: truncated, unterminated statement {text[i:i + 40]!r}")
        yield (True, text[i + 1:end]) if text[i] == "%" else (False, text[i:end])
        i = end + 1


class _GerberParser:
    OPERATION = re.compile(r"((?:G\d+)*)(?:X([+-]?\d+))?(?:Y([+-]?\d+))?(?:I([+-]?\d+))?(?:J([+-]?\d+))?(?:D(\d+))?")

    def __init__(self, text: str, layer_name: str, file_name: str):
        self.text, self.file = text, file_name
        self.layer = Layer(layer_name, file_name)
        self.unit: float | None = None
        self.fmt: dict[str, tuple[int, int]] | None = None
        self.trailing_omitted = False
        self.macros: dict[str, list[str]] = {}
        self.apertures: dict[int, _Aperture] = {}
        self.aperture: _Aperture | None = None
        self.mode = 1  # G01 / G02 / G03
        self.multi_quadrant: bool | None = None
        self.last_op: int | None = None
        self.dark = True
        self.pos = (0.0, 0.0)
        self.contour: list | None = None
        self.in_region = False

    def fail(self, what: str, cls=GerberError):
        raise cls(f"{self.file}: {what}")

    def parse(self) -> Layer:
        done = False
        for extended, stmt in _statements(self.text, self.file):
            if done:
                self.fail(f"data after the end-of-file command: {stmt[:40]!r}")
            if extended:
                self.extended(stmt)
            else:
                done = self.word(stmt)
        if not done:
            self.fail("no end-of-file command (M02), the file is truncated")
        if self.in_region:
            self.fail("file ends inside a region")
        return self.layer

    # ---- %...% commands
    def extended(self, block: str):
        commands = [c.strip() for c in block.split("*")]
        if commands[0].startswith("AM"):
            self.macros[commands[0][2:].strip()] = commands[1:]
            return
        for c in filter(None, commands):
            c = re.sub(r"\s", "", c)
            code = c[:2]
            if code in ("TF", "TA", "TO", "TD", "LN", "IN"):
                continue  # attributes and names carry no image data
            if code == "FS":
                m = re.fullmatch(r"FS([LTD]?)([AI])(?:N\d+)?(?:G\d+)?X(\d)(\d)Y(\d)(\d)(?:D\d+)?(?:M\d+)?", c)
                if not m or m[2] != "A" or m[1] == "D":
                    self.fail(f"unsupported coordinate format {c!r}", UnsupportedGerber)
                self.trailing_omitted = m[1] == "T"
                self.fmt = {"X": (int(m[3]), int(m[4])), "Y": (int(m[5]), int(m[6]))}
            elif c in ("MOMM", "MOIN"):
                self.set_unit(1.0 if c == "MOMM" else INCH)
            elif code == "AD":
                self.define_aperture(c)
            elif c in ("LPD", "LPC"):
                self.dark = c == "LPD"
            elif code == "SR":
                if not re.fullmatch(r"SR(X1)?(Y1)?(I[0.]+)?(J[0.]+)?", c):
                    self.fail("step and repeat (%SR) is not supported, export a single board", UnsupportedGerber)
            elif c in ("IPPOS", "LMN", "ASAXBY") or re.fullmatch(
                    r"LR[0.]+|LS1(\.0*)?|OF(A[0.]+)?(B[0.]+)?|MI(A0)?(B0)?|SF(A1(\.0*)?)?(B1(\.0*)?)?|IR0", c):
                continue  # explicit defaults
            else:
                self.fail(f"extended command %{c}*% is not supported", UnsupportedGerber)

    def set_unit(self, unit: float):
        if self.unit not in (None, unit):
            self.fail("the unit changes inside the file")
        self.unit = unit

    def define_aperture(self, c: str):
        m = re.fullmatch(r"ADD(\d+)([A-Za-z_.$][\w.$-]*)(?:,(.*))?", c)
        if not m:
            self.fail(f"cannot parse aperture definition {c!r}")
        if self.unit is None:
            self.fail("aperture defined before the unit (%MO)")
        number, kind, u = int(m[1]), m[2], self.unit
        try:
            p = [float(v) for v in m[3].split("X")] if m[3] else []
        except ValueError:
            self.fail(f"cannot parse aperture definition {c!r}")
        where, diameter, hole = f"{self.file} D{number}", None, None
        if kind == "C" and len(p) in (1, 2):
            shape, hole = disk(0, 0, p[0] * u) if p[0] else Polygon(), p[1:]
            diameter = p[0] * u if not hole else None
        elif kind == "R" and len(p) in (2, 3):
            w, h = p[0] * u / 2, p[1] * u / 2
            shape, hole = shapely.box(-w, -h, w, h), p[2:]
        elif kind == "O" and len(p) in (2, 3):
            w, h = p[0] * u, p[1] * u
            r = min(w, h) / 2
            axis = Point(0, 0) if w == h else LineString([(r - w / 2, r - h / 2), (w / 2 - r, h / 2 - r)])
            shape, hole = axis.buffer(r, quad_segs(r)), p[2:]
        elif kind == "P" and len(p) in (2, 3, 4):
            shape = _regular_polygon(0, 0, p[0] * u, int(p[1]), p[2] if len(p) > 2 else 0)
            hole = p[3:]
        elif kind in self.macros:
            shape = _macro_shape(self.macros[kind], p, u, where)
        else:
            self.fail(f"cannot interpret aperture definition {c!r}")
        if hole:
            shape = shape.difference(disk(0, 0, hole[0] * u))
        self.apertures[number] = _Aperture(shape, diameter)

    # ---- word commands
    def word(self, stmt: str) -> bool:
        """Returns True on end of file."""
        if re.match(r"\s*G0?4(?!\d)", stmt):
            return False
        s = re.sub(r"\s", "", stmt)
        if s in ("M02", "M2", "M00", "M0"):
            return True
        if not s or s in ("M01", "M1"):
            return False
        m = self.OPERATION.fullmatch(s)
        if not m:
            self.fail(f"cannot parse statement {s[:60]!r}")
        for g in map(int, re.findall(r"\d+", m[1])):
            self.g_code(g)
        d = int(m[6]) if m[6] else None
        has_xy = any(m[i] is not None for i in range(2, 6))
        if d is not None and d >= 10:
            if has_xy:
                self.fail(f"cannot parse statement {s[:60]!r}")
            if d not in self.apertures:
                self.fail(f"aperture D{d} is selected but never defined")
            self.aperture = self.apertures[d]
            return False
        if d is None and not has_xy:
            return False
        op = d if d is not None else self.last_op  # coordinates without a D code repeat the last one
        if op not in (1, 2, 3):
            self.fail(f"no valid operation code in {s[:60]!r}")
        self.last_op = op
        end = (self.coord(m[2], "X", self.pos[0]), self.coord(m[3], "Y", self.pos[1]))
        self.operate(op, end, (self.coord(m[4], "X", 0.0), self.coord(m[5], "Y", 0.0)))
        self.pos = end
        return False

    def g_code(self, g: int):
        if g in (1, 2, 3):
            self.mode = g
        elif g in (74, 75):
            self.multi_quadrant = g == 75
        elif g == 36:
            if self.in_region:
                self.fail("nested G36")
            self.in_region, self.contour = True, None
        elif g == 37:
            if not self.in_region:
                self.fail("G37 without G36")
            self.close_contour()
            self.in_region = False
        elif g in (70, 71):
            self.set_unit(INCH if g == 70 else 1.0)
        elif g not in (54, 55, 90):
            self.fail(f"G{g:02d} is not supported", UnsupportedGerber)

    def coord(self, digits: str | None, axis: str, default: float) -> float:
        if digits is None:
            return default
        if self.fmt is None or self.unit is None:
            self.fail("coordinates before the format (%FS) or unit (%MO)")
        whole, dec = self.fmt[axis]
        sign, body = (-1, digits[1:]) if digits[0] == "-" else (1, digits.lstrip("+"))
        if self.trailing_omitted:
            body = body.ljust(whole + dec, "0")
        return sign * int(body) / 10 ** dec * self.unit

    def close_contour(self):
        if self.contour and len(self.contour) > 1:
            g = _contour(self.contour, self.file)
            if not g.is_empty:
                self.layer.ops.append((self.dark, g))
        self.contour = None

    def path(self, end, ij) -> list:
        if self.mode == 1:
            return [end]
        if self.multi_quadrant is None:
            self.fail("arc without a preceding G74 or G75")
        x, y = self.pos
        ccw = self.mode == 3
        if self.multi_quadrant:
            return _arc(self.pos, end, (x + ij[0], y + ij[1]), ccw, self.file)
        if end == self.pos:
            return [end]
        best = None  # G74: offsets are unsigned; the centre is the candidate that gives an arc <= 90 deg
        for sx in (1, -1):
            for sy in (1, -1):
                c = (x + sx * abs(ij[0]), y + sy * abs(ij[1]))
                a0, a1 = math.atan2(y - c[1], x - c[0]), math.atan2(end[1] - c[1], end[0] - c[0])
                sweep = (a1 - a0 if ccw else a0 - a1) % math.tau
                error = abs(math.dist(self.pos, c) - math.dist(end, c))
                if sweep <= math.pi / 2 + 1e-3 and (best is None or error < best[0]):
                    best = (error, c)
        if best is None:
            self.fail("single-quadrant arc has no valid centre")
        return _arc(self.pos, end, best[1], ccw, self.file)

    def operate(self, op: int, end, ij):
        if self.in_region:
            if op == 3:
                self.fail("flash (D03) inside a region")
            if op == 2:
                self.close_contour()
                self.contour = [end]
            else:
                if self.contour is None:
                    self.contour = [self.pos]
                self.contour.extend(self.path(end, ij))
            return
        if op == 2:
            return
        if self.aperture is None:
            self.fail("draw or flash before any aperture is selected")
        ap = self.aperture
        if op == 3:
            self.layer.ops.append((self.dark, Flash(*end, translate(ap.shape, *end))))
            return
        line = LineString([self.pos, *self.path(end, ij)])
        if ap.diameter is not None:
            self.layer.ops.append((self.dark, Track(ap.diameter, line)))
            return
        if self.mode != 1:
            self.fail("arc drawn with a non-circular aperture", UnsupportedGerber)
        if not ap.shape.equals(ap.shape.convex_hull):
            self.fail("line drawn with a non-convex aperture", UnsupportedGerber)
        swept = shapely.union_all([translate(ap.shape, *self.pos), translate(ap.shape, *end)]).convex_hull
        dx, dy = end[0] - self.pos[0], end[1] - self.pos[1]
        n = math.hypot(dx, dy)
        pts = shapely.get_coordinates(ap.shape)
        across = np.ptp(pts @ np.array([-dy, dx]) / n) if n else min(np.ptp(pts, axis=0))
        self.layer.ops.append((self.dark, Track(float(across), line, swept)))


def parse_gerber(text: str, layer_name: str = "", file_name: str = "<gerber>") -> Layer:
    return _GerberParser(text, layer_name, file_name).parse()


# --------------------------------------------------------------------------- Excellon
def parse_excellon(text: str, file_name: str = "<drill>", *, plated: bool | None = None,
                   via_file: bool = False) -> tuple[list[Hole], bool, bool, tuple[int, int] | None]:
    """Returns (holes, plating_known, vias_marked, layer_span).

    Plating comes from, in this order: the tool attribute, the file attribute / ;TYPE= comment, `plated`
    (derived from the file name). Unknown plating is treated as plated, the stricter assumption.
    """
    unit, zeros, digits = None, None, None
    tools: dict[int, tuple[float, bool | None, bool]] = {}
    holes: list[Hole] = []
    tool_plated: bool | None = None
    tool_via = vias_marked = False
    known = True
    span = None
    tool = None
    in_header = started = ended = False
    x = y = 0.0
    routing = down = False
    route_no = 0

    def fail(what, cls=GerberError):
        raise cls(f"{file_name}: {what}")

    def number(s: str) -> float:
        if unit is None:
            fail("coordinates before METRIC or INCH")
        if "." in s:
            return float(s) * unit
        whole, dec = digits or ((3, 3) if unit == 1.0 else (2, 4))
        sign, body = (-1, s[1:]) if s[0] == "-" else (1, s.lstrip("+"))
        if zeros is None:
            fail(f"coordinate {s!r} has no decimal point and the header declares neither LZ nor TZ")
        if zeros == "LZ":  # leading zeros are present, trailing zeros were dropped
            body = body.ljust(whole + dec, "0")
        return sign * int(body) / 10 ** dec * unit

    def add(end=None, route=None):
        nonlocal known
        if tool is None:
            fail("drill hit before a tool is selected")
        d, plating, via = tools[tool]
        if plating is None:
            known, plating = False, True
        kind = "npth" if not plating else "via" if via or via_file else "pth"
        if end is not None and math.dist((x, y), end) < 1e-6:
            end = None
        holes.append(Hole(x, y, d, plating, kind, end, file_name, route))

    XY = r"(?:X([+-]?[\d.]+))?(?:Y([+-]?[\d.]+))?"
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if ended:
            fail(f"data after the end of program: {line[:40]!r}")
        if line.startswith(";"):
            c = line.replace(" ", "")
            if m := re.search(r"TF\.FileFunction,(\w+),L?(\d+),L?(\d+)", c):
                span = (int(m[2]), int(m[3]))
                plated = {"Plated": True, "NonPlated": False, "MixedPlating": None}.get(m[1], plated)
            elif m := re.search(r"TA\.AperFunction,(\w+)(?:,(\w+))?(?:,(\w+))?", c):
                tool_plated = {"Plated": True, "NonPlated": False}.get(m[1])
                tool_via = m[3] == "ViaDrill"
                vias_marked = vias_marked or m[3] in ("ViaDrill", "ComponentDrill")
            elif m := re.fullmatch(r";TYPE=(PLATED|NON_PLATED)", c):
                plated = m[1] == "PLATED"
                tool_plated = None
            elif m := re.fullmatch(r";FILE_FORMAT=(\d):(\d)", c):
                digits = (int(m[1]), int(m[2]))
            continue
        s = line.replace(" ", "")
        if s == "M48":
            in_header = started = True
        elif s in ("%", "M95"):
            in_header = False
        elif m := re.fullmatch(r"(METRIC|INCH)((?:,[^,]+)*)", s):
            unit = 1.0 if m[1] == "METRIC" else INCH
            for opt in filter(None, m[2].split(",")):
                if opt in ("LZ", "TZ"):
                    zeros = opt
                elif f := re.fullmatch(r"(0+)\.(0+)", opt):
                    digits = (len(f[1]), len(f[2]))
                else:
                    fail(f"unknown unit option {opt!r}")
        elif s in ("M71", "M72"):
            unit = 1.0 if s == "M71" else INCH
        elif in_header and (m := re.fullmatch(r"T(\d+)((?:[FSBHZ][+-]?[\d.]+)*)C([\d.]+)((?:[FSBHZ][+-]?[\d.]+)*)", s)):
            if unit is None:
                fail("tool defined before METRIC or INCH")
            tools[int(m[1])] = (float(m[3]) * unit, tool_plated if tool_plated is not None else plated, tool_via)
        elif re.fullmatch(r"FMAT,2|G90|ICI(,OFF)?|G05|G5|G40|VER,1|DETECT,ON|ATC,ON|G93X0*\.?0*Y0*\.?0*", s):
            routing = routing and s not in ("G05", "G5")
        elif in_header:
            fail(f"unknown header statement {s!r}")
        elif m := re.fullmatch(r"T(\d+)", s):
            n = int(m[1])
            if n == 0:
                tool = None
            elif n not in tools:
                fail(f"tool T{n} is used but not defined")
            else:
                tool = n
        elif s in ("M30", "M00"):
            ended = True
        elif s == "M15":
            down, route_no = True, route_no + 1
        elif s in ("M16", "M17"):
            down = False
        elif (m := re.fullmatch(XY + "G85" + XY, s)) and any(m.groups()):
            x, y = number(m[1]) if m[1] else x, number(m[2]) if m[2] else y
            end = (number(m[3]) if m[3] else x, number(m[4]) if m[4] else y)
            add(end)
            x, y = end
        elif (m := re.fullmatch(r"(G0?[01])?" + XY, s)) and any(m.groups()):
            nx, ny = number(m[2]) if m[2] else x, number(m[3]) if m[3] else y
            g = m[1]
            if g in ("G00", "G0"):
                routing = True
                if down:
                    fail("rapid move with the router down")
            elif g in ("G01", "G1") and not down:
                fail("routed move (G01) with the router up")
            elif down:
                add((nx, ny), route_no)
            elif routing:
                fail(f"coordinate without G00/G01 in routing mode: {s!r}")
            else:
                x, y = nx, ny
                add()
            x, y = nx, ny
        else:
            fail(f"statement {s[:40]!r} is not supported", UnsupportedGerber)
    if not started:
        fail("not an Excellon file (no M48 header)")
    if not ended:
        fail("no end of program (M30), the file is truncated")
    return holes, known, vias_marked, span


# --------------------------------------------------------------------------- outline
def _stitch_outline(layer: Layer) -> Polygon:
    if layer.flashes or layer.regions or any(not dark for dark, _ in layer.ops):
        raise GerberError(f"{layer.source_file}: the outline layer must contain only lines and arcs, "
                          f"found flashes, regions or clear polarity")
    lines, seen = [], set()
    for t in layer.tracks:
        pts = [tuple(c) for c in t.geom.coords]
        key = frozenset(((round(p[0], 4), round(p[1], 4)) for p in (pts[0], pts[len(pts) // 2], pts[-1])))
        if t.geom.length == 0 or (key, len(pts)) in seen:
            continue  # zero-length, or the same line drawn twice
        seen.add((key, len(pts)))
        lines.append(pts)
    if not lines:
        raise GerberError(f"{layer.source_file}: the outline layer is empty")

    rings = [pts for pts in lines if pts[0] == pts[-1]]
    lines = [pts for pts in lines if pts[0] != pts[-1]]
    # cluster end points that are the same within STITCH_TOL_MM
    ends = [p for pts in lines for p in (pts[0], pts[-1])]
    node = list(range(len(ends)))

    def root(i):
        while node[i] != i:
            i = node[i]
        return i

    if ends:
        points = shapely.points(ends)
        for i, j in STRtree(points).query(points, predicate="dwithin", distance=STITCH_TOL_MM).T:
            a, b = root(i), root(j)
            node[max(a, b)] = min(a, b)
    at: dict[int, list[int]] = {}
    for i in range(len(ends)):
        at.setdefault(root(i), []).append(i)
    for n, members in sorted(at.items()):
        if len(members) != 2:
            what = "is open" if len(members) == 1 else f"branches ({len(members)} lines meet)"
            raise GerberError(f"{layer.source_file}: the board outline {what} at "
                              f"({ends[n][0]:.3f}, {ends[n][1]:.3f}) mm")
    used = set()
    for first in range(len(lines)):
        if first in used:
            continue
        ring, end = [], 2 * first  # `end` = the end point through which the current line is entered
        while end // 2 not in used:
            used.add(end // 2)
            pts = lines[end // 2] if end % 2 == 0 else lines[end // 2][::-1]
            ring.extend(pts[:-1])
            leaving = end ^ 1
            end = next(i for i in at[root(leaving)] if i != leaving)
        rings.append(ring)

    polys = []
    for r in rings:
        p = Polygon(r) if len(set(r)) >= 3 else Polygon()
        if not p.is_valid or p.is_empty:
            raise GerberError(f"{layer.source_file}: an outline contour near ({r[0][0]:.3f}, {r[0][1]:.3f}) mm "
                              f"crosses itself or has no area")
        polys.append(p)
    polys.sort(key=lambda p: -p.area)
    outer, cutouts = polys[0], polys[1:]
    for i, c in enumerate(cutouts):
        if not outer.contains(c):
            raise GerberError(f"{layer.source_file}: the outline has contours outside each other; "
                              f"supply the Gerber of one single board")
        if any(c.intersects(o) for o in cutouts[:i]):
            raise GerberError(f"{layer.source_file}: board cutouts overlap or are nested")
    return Polygon(outer.exterior, [c.exterior for c in cutouts])


# --------------------------------------------------------------------------- package
def _inner(m) -> str:
    return f"In{int(m[1])}.Cu"


# Tried in order: descriptive names first, because KiCad's "In1_Cu.g2" and EasyEDA's ".G2" disagree.
_NAME_ROLES = [
    (r"[-_.]In(\d+)[_.]Cu\.\w+$", _inner), (r"[-_.]F[_.]Cu\.\w+$", "F.Cu"), (r"[-_.]B[_.]Cu\.\w+$", "B.Cu"),
    (r"[-_.]([FB])[_.]Mask\.\w+$", "mask"), (r"[-_.]([FB])[_.]Paste\.\w+$", "paste"),
    (r"[-_.]([FB])[_.]Silk(?:screen|S)\.\w+$", "silk"), (r"[-_.]Edge[_.]Cuts\.\w+$", "outline"),
    (r"Gerber_InnerLayer(\d+)\.G\w+$", _inner),
    (r"\.GTL$", "F.Cu"), (r"\.GBL$", "B.Cu"), (r"\.G(\d+)$", _inner),
    (r"\.G([TB])S$", "mask"), (r"\.G([TB])P$", "paste"), (r"\.G([TB])O$", "silk"),
    (r"\.GKO$", "outline"), (r"\.GM1$", "outline-fallback"),
]
_X2_ROLES = {"soldermask": "mask", "paste": "paste", "legend": "silk"}


def _role(name: str, text: str) -> str | None:
    for pattern, role in _NAME_ROLES:
        if m := re.search(pattern, name, re.I):
            if callable(role):
                return role(m)
            if role in ("mask", "paste", "silk"):
                return f"{role}:{'F' if m[1].upper() in 'FT' else 'B'}"
            return role
    m = re.search(r"TF\.FileFunction,([^*]+)\*", text)
    if not m or "%FS" not in text:
        return None
    f = m[1].split(",")
    if f[0] == "Copper" and len(f) > 2:
        n = int(f[1].lstrip("L"))
        return {"Top": "F.Cu", "Bot": "B.Cu"}.get(f[2], f"In{n - 1}.Cu")
    if f[0] == "Profile":
        return "outline"
    if f[0].lower() in _X2_ROLES and len(f) > 1:
        return f"{_X2_ROLES[f[0].lower()]}:{'F' if f[1] == 'Top' else 'B'}"
    return None


def _read_package(path: Path) -> dict[str, str]:
    raw: dict[str, bytes] = {}
    if path.is_dir():
        raw = {p.name: p.read_bytes() for p in sorted(path.iterdir()) if p.is_file() and p.name[0] != "."}
    elif zipfile.is_zipfile(path):
        with zipfile.ZipFile(path) as zf:
            for info in sorted(zf.infolist(), key=lambda i: i.filename):
                name = info.filename.rsplit("/", 1)[-1]
                if info.is_dir() or name.startswith(".") or "__MACOSX" in info.filename:
                    continue
                if name in raw:
                    raise GerberError(f"{path.name} contains two files named {name}; supply one board per zip")
                raw[name] = zf.read(info)
    else:
        raise GerberError(f"{path} is neither a directory nor a zip file")
    return {n: b.decode("utf-8", errors="replace") for n, b in raw.items()}


def _layer_order(name: str) -> int:
    return {"F.Cu": 0, "B.Cu": 10_000}[name] if name in ("F.Cu", "B.Cu") else int(name[2:-3])


def load_board(path: str | Path) -> Board:
    files = _read_package(Path(path))
    roles: dict[str, str] = {}
    drills: list[str] = []
    ignored: list[str] = []
    for name, text in files.items():
        if re.search(r"\.GP\d+$", name, re.I):
            raise UnsupportedGerber(f"{name}: negative plane layers (.GP*) are not supported, export positive copper")
        if re.search(r"\.(drl|txt|xln|exc|nc)$", name, re.I):
            # a .txt may be a readme; real Excellon always declares itself with M48
            if re.search(r"^M48\s*$", text, re.M):
                drills.append(name)
            elif re.search(r"\.(drl|xln|exc)$", name, re.I):
                raise GerberError(f"{name}: drill file without an M48 header")
            else:
                ignored.append(name)
            continue
        role = _role(name, text)
        if role is None:
            ignored.append(name)
        elif role in roles:
            raise GerberError(f"both {roles[role]} and {name} look like the {role} layer")
        else:
            roles[role] = name
    if "outline-fallback" in roles:  # Protel: .GM1 is the outline only when there is no .GKO
        name = roles.pop("outline-fallback")
        if "outline" in roles:
            ignored.append(name)
        else:
            roles["outline"] = name

    def layer(role: str) -> Layer | None:
        return parse_gerber(files[roles[role]], role, roles[role]) if role in roles else None

    copper = [layer(r) for r in sorted((r for r in roles if r.endswith(".Cu")), key=_layer_order)]
    if not copper:
        raise GerberError(f"no copper layer found in {Path(path).name}; files seen: {', '.join(files) or 'none'}")

    notes: list[str] = []
    holes: list[Hole] = []
    separated = bool(drills)
    if not drills:
        raise GerberError(f"no drill file found in {Path(path).name}; export the Excellon files into the same package")
    for name in drills:
        easyeda = re.match(r"Drill_N?PTH_", name, re.I)
        if easyeda and "through" not in name.lower():
            raise UnsupportedGerber(f"{name}: blind/buried drill files are not supported")
        via_file = bool(re.search(r"[-_]Via\.\w+$", name, re.I))
        plated = False if re.search(r"NPTH|Non-?Plated", name, re.I) else \
            True if re.search(r"PTH|Plated", name, re.I) else None
        found, known, marked, span = parse_excellon(files[name], name, plated=plated, via_file=via_file)
        if span and span != (1, len(copper)):
            raise UnsupportedGerber(f"{name}: drills from layer {span[0]} to {span[1]} of {len(copper)}; "
                                    f"blind/buried holes (or missing copper layers) are not supported")
        if not known:
            notes.append(f"{name} does not say whether its holes are plated; all were treated as plated")
        if any(h.plated for h in found) and not (easyeda or via_file or marked):
            separated = False
        holes.extend(found)
    if not separated:
        notes.append("the drill files do not distinguish vias from component holes")
    return Board(
        copper=copper,
        mask={s: layer(f"mask:{s}") for s in "FB"},
        paste={s: layer(f"paste:{s}") for s in "FB"},
        silk={s: layer(f"silk:{s}") for s in "FB"},
        outline_layer=layer("outline"),
        holes=_drop_repeated_vias(holes),
        vias_separated=separated,
        ignored=sorted(ignored),
        notes=notes,
    )


def _drop_repeated_vias(holes: list[Hole]) -> list[Hole]:
    """EasyEDA lists every via in Drill_PTH_Through.DRL and again in Drill_PTH_Through_Via.DRL.

    Each via cancels at most one hit of the other file, so a hole that really is drilled twice stays visible.
    """
    vias = [h for h in holes if h.kind == "via"]
    others = [h for h in holes if h.kind != "via"]
    dropped: set[int] = set()
    if vias and others:
        tree = STRtree([h.axis for h in others])
        for v in vias:
            for i in sorted(tree.query(v.axis, predicate="dwithin", distance=SAME_HOLE_TOL_MM)):
                o = others[i]
                if (i not in dropped and o.kind == "pth" and o.source_file != v.source_file
                        and o.slot_end is None and v.slot_end is None and abs(o.d - v.d) < SAME_HOLE_TOL_MM):
                    dropped.add(i)
                    break
    kept = vias + [o for i, o in enumerate(others) if i not in dropped]
    return sorted(kept, key=lambda h: (h.kind, h.x, h.y, h.d, h.slot_end or ()))
