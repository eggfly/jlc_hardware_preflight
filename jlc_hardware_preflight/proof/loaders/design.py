"""Neutral model of the PCB as designed (components, pads, nets, vias, tracks).

Coordinates are absolute, in mm, y up, in the same system as the CPL and the Gerbers, seen from the TOP for both
sides (bottom-side parts are not flipped). `rotation` is the angle a pick-and-place file of the same EDA tool gives.

Format 1: neutral JSON, `*.design.json` (what the tests use and what other EDA tools can export to)
-----------------------------------------------------------------------------------------------
    {
      "preflight_design": 1,                    required, schema version
      "components": [                          required
        { "ref": "U1",                         required; "" = component without designator (rule D003)
          "side": "top",                       required; "top" | "bottom"
          "x": 10.0, "y": -5.0,                required; same origin as the CPL
          "rotation": 90,                      required; same convention as the CPL
          "footprint": "QFN-24",               optional
          "in_bom": true,                      optional; true | false | null (unknown)
          "attrs": {"Value": "1uF"},           optional
          "pads": [                            required, may be empty
            { "number": "1", "net": "GND",     required; "" = no number / no net
              "x": 9.0, "y": -5.0,             required; absolute centre
              "w": 0.3, "h": 0.8,              required; size before `rotation`
              "rotation": 0,                   optional; absolute angle of the pad shape, counter-clockwise
              "side": "top",                   optional; default = side of the component
              "shape": "rect",                 optional; "rect" | "oval" | "circle" | "polygon"
              "has_paste": true,               optional; true | false | null (unknown)
              "plated_hole": 0.6 } ] } ],      optional; finished hole diameter, null for SMD pads
      "vias":   [ { "x":0, "y":0, "pad_d":0.45, "drill_d":0.2, "net":"GND" } ],
      "tracks": [ { "layer":"top", "width":0.15, "net":"GND", "x1":0, "y1":0, "x2":1, "y2":0 } ],
      "free_pads": [ ... ]                     optional; pads that belong to no component (same fields as above)
    }
`layer` is "top", "bottom" or "inner<N>". Leave out "vias" / "tracks" if the exporter cannot supply them: rules that
need them then say "unverified". An empty list means "there are none".

Format 2: EasyEDA Pro `.epro2`
------------------------------
A zip with one `*.epru` text file: a concatenation of documents. Each record is `<head-json>||<data-json>|`; the
highest `ticket` of an id wins and a record with empty data is a deletion. Lengths are in mil, y up.
Pose of a top part: turn the footprint counter-clockwise by `angle`, then move it to (x, y). Checked against the
"Pad X / Pad Y" columns of a real EasyEDA pick-and-place export (see tests, PREFLIGHT_REAL_EPRO2).
Pose of a bottom part: mirror the footprint in y first, then the same. This agrees with KiCad's EasyEDA Pro importer and
with the export we checked, but that export does not exercise every angle of a multi-row bottom part. Rule A007 compares
"Pad X / Pad Y" with the pads on every board, so a wrong pose shows up there.
`Component.x/y` is the footprint origin, which is the CPL's "Ref X/Y"; "Mid X/Y" is the centre of the pads' extent.
"""
from __future__ import annotations

import json
import math
import zipfile
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from ..core import Unverified

MIL = 0.0254
SIDES = {1: "top", 2: "bottom"}


@dataclass
class Pad:
    number: str
    net: str
    x: float
    y: float
    side: str
    w: float
    h: float
    shape: str = "rect"
    has_paste: bool | None = None
    plated_hole: float | None = None
    rotation: float = 0.0


@dataclass
class Component:
    ref: str
    footprint: str
    side: str
    x: float
    y: float
    rotation: float
    in_bom: bool | None = None
    attrs: dict = field(default_factory=dict)
    pads: list[Pad] = field(default_factory=list)


@dataclass
class Via:
    x: float
    y: float
    pad_d: float
    drill_d: float
    net: str


@dataclass
class Track:
    layer: str
    width: float
    net: str
    x1: float
    y1: float
    x2: float
    y2: float

    @property
    def length(self) -> float:
        return math.hypot(self.x2 - self.x1, self.y2 - self.y1)


@dataclass
class Design:
    source: str
    components: dict[str, Component] = field(default_factory=dict)
    vias: list[Via] = field(default_factory=list)
    tracks: list[Track] = field(default_factory=list)
    free_pads: list[Pad] = field(default_factory=list)
    duplicates: list[Component] = field(default_factory=list)  # further components with a ref already in `components`
    unnamed: list[Component] = field(default_factory=list)  # components without a designator
    missing: set[str] = field(default_factory=set)  # sections the source did not supply ("vias", "tracks")

    def add(self, c: Component) -> None:
        if not c.ref:
            self.unnamed.append(c)
        elif c.ref in self.components:
            self.duplicates.append(c)
        else:
            self.components[c.ref] = c

    @property
    def all_components(self) -> list[Component]:
        return [*self.components.values(), *self.duplicates, *self.unnamed]


def load_design(path: str | Path, doc: str | None = None) -> Design:
    """`doc` = uuid or title of the PCB document, needed only when an .epro2 holds more than one PCB."""
    path = Path(path)
    suffix = path.suffix.lower()
    if suffix == ".kicad_pcb":
        raise Unverified("KiCad loader not implemented yet; export a *.design.json or "
                         "contribute jlc_hardware_preflight/proof/loaders/kicad.py")
    if suffix == ".json":
        return _load_json(path)
    if suffix == ".epro2":
        return _load_epro2(path, doc)
    raise Unverified(f"[inputs].design: unknown format {path.name!r}; supply a *.design.json or an EasyEDA Pro .epro2")


def design_for(ctx) -> Design:
    """ctx.design, honouring [inputs].design_doc (core's lazy loader does not pass it on)."""
    if "design" not in ctx.__dict__:
        doc = ctx.cfg.get("inputs", {}).get("design_doc")
        ctx.__dict__["design"] = load_design(ctx.path("design"), doc)
    return ctx.design


# ---- neutral JSON -----------------------------------------------------------

def _load_json(path: Path) -> Design:
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as e:
        raise Unverified(f"{path.name} is not valid JSON: {e}") from None
    if not isinstance(data, dict) or data.get("preflight_design") != 1:
        raise Unverified(f'{path.name}: expected "preflight_design": 1 at the top level')

    def pad(p: dict, side: str | None) -> Pad:
        side = p.get("side", side)
        _check_side(side)
        hole = p.get("plated_hole")
        return Pad(str(p["number"]), p["net"] or "", float(p["x"]), float(p["y"]), side, float(p["w"]), float(p["h"]),
                   p.get("shape", "rect"), p.get("has_paste"), None if hole is None else float(hole),
                   float(p.get("rotation", 0)))

    d = Design("preflight-json", missing={k for k in ("vias", "tracks") if k not in data})
    where = "components"
    try:
        for i, c in enumerate(data["components"]):
            where = f"components[{i}] ({c.get('ref')!r})"
            _check_side(c["side"])
            d.add(Component(c["ref"] or "", c.get("footprint", ""), c["side"], float(c["x"]), float(c["y"]),
                            float(c["rotation"]), c.get("in_bom"), c.get("attrs", {}),
                            [pad(p, c["side"]) for p in c["pads"]]))
        for i, v in enumerate(data.get("vias", [])):
            where = f"vias[{i}]"
            d.vias.append(Via(*(float(v[k]) for k in ("x", "y", "pad_d", "drill_d")), v.get("net") or ""))
        for i, t in enumerate(data.get("tracks", [])):
            where = f"tracks[{i}]"
            d.tracks.append(Track(t["layer"], float(t["width"]), t.get("net") or "",
                                  *(float(t[k]) for k in ("x1", "y1", "x2", "y2"))))
        for i, p in enumerate(data.get("free_pads", [])):
            where = f"free_pads[{i}]"
            d.free_pads.append(pad(p, None))
    except KeyError as e:
        raise Unverified(f"{path.name}: {where} lacks the required field {e}") from None
    except (TypeError, ValueError, AttributeError) as e:
        raise Unverified(f"{path.name}: {where} is malformed: {e}") from None
    return d


def _check_side(side) -> None:
    if side not in ("top", "bottom"):
        raise ValueError(f'side must be "top" or "bottom", not {side!r}')


# ---- EasyEDA Pro --------------------------------------------------------------

@dataclass
class _Doc:
    type: str
    records: dict[tuple[str, str], tuple[int, dict | None]] = field(default_factory=dict)

    def all(self, type_: str):
        """(id, data) of the live records of one type."""
        return [(i, d) for (t, i), (_, d) in self.records.items() if t == type_ and d is not None]

    @property
    def meta(self) -> dict:
        return next((d for _, d in self.all("META")), {})


def _read_epru(path: Path) -> dict[str, _Doc]:
    try:
        with zipfile.ZipFile(path) as z:
            names = [n for n in z.namelist() if n.endswith(".epru")]
            if len(names) != 1:
                raise Unverified(f"{path.name} must contain exactly one .epru file, found {len(names)}")
            text = z.read(names[0]).decode("utf-8")
    except (zipfile.BadZipFile, UnicodeDecodeError) as e:
        raise Unverified(f"{path.name} is not a readable EasyEDA Pro .epro2 archive: {e}") from None
    return parse_epru(text, path)


def parse_epru(text: str, path: Path) -> dict[str, _Doc]:
    """Collapse revisions and deletion records before any CAD or evidence checks."""
    docs: dict[str, _Doc] = {}
    doc = None
    for n, line in enumerate(text.split("\n"), 1):
        line = line.rstrip("\r")
        if not line.strip():
            continue
        head, sep, data = line.partition("||")
        try:
            head = json.loads(head)
            data = data.removesuffix("|")
            data = json.loads(data) if data.strip() else None
        except json.JSONDecodeError:
            raise Unverified(f"{path.name}: line {n} of the .epru is not a `head||data|` record; "
                             f"unsupported EasyEDA Pro version?") from None
        if head.get("type") == "DOCHEAD":
            doc = docs.setdefault(data["uuid"], _Doc(data["docType"]))
        elif doc is None or not sep:
            raise Unverified(f"{path.name}: line {n} of the .epru lies outside a document")
        else:
            key, ticket = (head["type"], str(head.get("id"))), head.get("ticket", 0)
            old = doc.records.get(key)
            if old is None or ticket >= old[0]:
                doc.records[key] = (ticket, data)
    return docs


def _pick_pcb(docs: dict[str, _Doc], want: str | None) -> _Doc:
    pcbs = {u: d for u, d in docs.items() if d.type == "PCB"}
    listing = ", ".join(f"{d.meta.get('title', '?')} ({u})" for u, d in pcbs.items()) or "none"
    if want:
        hits = [d for u, d in pcbs.items() if want in (u, d.meta.get("title"))]
        if len(hits) != 1:
            raise Unverified(f"[inputs].design_doc = {want!r} matches {len(hits)} PCB documents; available: {listing}")
        return hits[0]
    if len(pcbs) != 1:
        raise Unverified(f"the project holds {len(pcbs)} PCB documents; "
                         f"set [inputs].design_doc to the uuid or name of one of: {listing}")
    return next(iter(pcbs.values()))


def _layer_name(layer_id) -> str | None:
    if layer_id in SIDES:
        return SIDES[layer_id]
    return f"inner{layer_id - 14}" if isinstance(layer_id, int) and 15 <= layer_id <= 46 else None


def _yes_no(v) -> bool | None:
    return {"yes": True, "no": False}.get(str(v).strip().lower())


def _pad_geometry(d: dict) -> tuple[float, float, float, float, str]:
    """(x, y, w, h, shape) in footprint-local mil."""
    s = d.get("defaultPad") or {}
    kind = s.get("padType")
    if kind == "POLYGON":
        box = _path_bbox(s.get("path") or [])
        if box:
            x0, y0, x1, y1 = box
            return (x0 + x1) / 2, (y0 + y1) / 2, x1 - x0, y1 - y0, "polygon"
    w, h = float(s.get("width") or 0), float(s.get("height") or 0)
    shape = {"RECT": "rect", "OVAL": "oval"}.get(kind, "circle" if kind == "ELLIPSE" and w == h else "oval")
    return d["centerX"], d["centerY"], w, h, shape


def _path_bbox(path: list) -> tuple[float, float, float, float] | None:
    """Bounding box of the vertices of an EasyEDA path (x, y, "L", x, y, ..., "ARC", angle, x, y); arc bulge ignored."""
    pts, i, mode = [], 0, "L"
    while i < len(path):
        if isinstance(path[i], str):
            mode = path[i]
            i += 1
            if mode not in ("L", "ARC"):
                return None
            continue
        if mode == "ARC":
            i += 1  # the angle
            if i + 1 >= len(path):
                break
        pts.append((path[i], path[i + 1]))
        i += 2
    if not pts:
        return None
    xs, ys = zip(*pts)
    return min(xs), min(ys), max(xs), max(ys)


def _make_pad(d: dict, net: str, pose: tuple[float, float, float, bool] | None) -> Pad:
    x, y, w, h, shape = _pad_geometry(d)
    layer, angle = d.get("layerId"), float(d.get("padAngle") or 0)
    if shape == "polygon":
        angle = 0.0  # the path is already drawn in footprint coordinates
    side = SIDES.get(layer, "top")
    if pose:
        x0, y0, rot, bottom = pose
        if bottom:  # the footprint is mirrored in y, then turned by the pose angle
            y, angle = -y, -angle
            side = "bottom" if side == "top" else "top"
        a = math.radians(rot)
        x, y = x0 + x * math.cos(a) - y * math.sin(a), y0 + x * math.sin(a) + y * math.cos(a)
        angle += rot
    hole = d.get("hole") or {}
    drill = min(hole.get("width") or 0, hole.get("height") or 0) * MIL
    # A paste expansion at least as negative as half the pad removes the opening. None = the design-rule default.
    exp = d.get("bottomPasteExpansion" if layer == 2 else "topPasteExpansion")
    paste = False if drill else (None if exp is None else min(w, h) + 2 * exp > 0)
    return Pad(str(d.get("num") or ""), net, x * MIL, y * MIL, side, w * MIL, h * MIL, shape, paste,
               drill if drill and d.get("plated", True) else None, angle % 360)


def _load_epro2(path: Path, want: str | None) -> Design:
    docs = _read_epru(path)
    pcb = _pick_pcb(docs, want)
    canvas = next((d for _, d in pcb.all("CANVAS")), {})
    if canvas.get("originX") or canvas.get("originY"):
        raise Unverified("the PCB canvas origin is not (0, 0) and its effect on exported coordinates is not verified; "
                         "reset the origin in EasyEDA Pro, then export the project, Gerber and CPL again")
    out = Design("easyeda-pro")
    attrs: dict[str, dict] = defaultdict(dict)
    for _, d in pcb.all("ATTR"):
        attrs[d.get("parentId")][d["key"]] = d.get("value")
    nets: dict[str, dict[str, str]] = defaultdict(dict)
    for ident, d in pcb.all("PAD_NET"):
        _, owner, _, pad_id = json.loads(ident)
        nets[owner][pad_id] = d.get("padNet") or ""

    for cid, c in pcb.all("COMPONENT"):
        own = {**c.get("attrs", {}), **attrs[cid]}
        device = docs.get(own.get("Device") or "")
        merged = {**(device.meta.get("attributes") or {} if device else {}), **own}
        ref = str(own.get("Designator") or "")
        if c.get("layerId") not in SIDES:
            raise Unverified(f"component {ref or cid} is on unknown layer {c.get('layerId')}")
        fp = docs.get(merged.get("Footprint") or "")
        if fp is None:
            raise Unverified(f"component {ref or cid}: its footprint document is not in {path.name}; "
                             f"export the project again with libraries included")
        pose = (c["x"], c["y"], float(c.get("angle") or 0), c["layerId"] == 2)
        pads = [_make_pad(d, nets[cid].get(pid, ""), pose) for pid, d in fp.all("PAD")]
        out.add(Component(ref, fp.meta.get("title", ""), SIDES[c["layerId"]], c["x"] * MIL, c["y"] * MIL,
                          pose[2] % 360, _yes_no(merged.get("Add into BOM")), merged, pads))
    for _, d in pcb.all("PAD"):
        out.free_pads.append(_make_pad(d, d.get("netName") or "", None))
    for _, d in pcb.all("VIA"):
        out.vias.append(Via(d["centerX"] * MIL, d["centerY"] * MIL, d["viaDiameter"] * MIL, d["holeDiameter"] * MIL,
                            d.get("netName") or ""))
    for kind in ("LINE", "ARC"):  # an arc is kept as its chord: width, net and layer are exact, length is not
        for _, d in pcb.all(kind):
            layer = _layer_name(d.get("layerId"))
            if layer:
                out.tracks.append(Track(layer, d["width"] * MIL, d.get("netName") or "",
                                        *(d[k] * MIL for k in ("startX", "startY", "endX", "endY"))))
    return out
