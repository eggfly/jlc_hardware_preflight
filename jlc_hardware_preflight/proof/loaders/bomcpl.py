"""BOM and CPL (pick-and-place) readers.

Dialects: EasyEDA Pro exports (UTF-16, tab separated, values such as "12.34mm") and the JLCPCB upload format (UTF-8
CSV; BOM `Comment,Designator,Footprint,LCSC Part #`, CPL `Designator,Mid X,Mid Y,Layer,Rotation`). Encoding and
delimiter are detected, columns are found by name. A file that cannot be understood raises Unverified; a single bad
row or a duplicate is kept as data (`problems`, `duplicates`) so that a rule can report it.
"""
from __future__ import annotations

import codecs
import csv
import io
import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from ..core import Unverified

BOM_COLUMNS = {
    "designator": ("designator", "designators", "reference", "references", "ref"),
    "comment": ("comment",),
    "footprint": ("footprint", "package"),
    "value": ("value", "val"),
    "mpn": ("manufacturerpart", "manufacturerpartnumber", "mfrpart", "mpn"),
    "supplier_part": ("supplierpart", "lcscpart", "lcscpartnumber", "lcsc", "jlcpcbpart", "jlcpcbpartnumber"),
    "supplier": ("supplier",),
    "quantity": ("quantity", "qty"),
}
CPL_COLUMNS = {
    "designator": ("designator", "ref", "reference"),
    "x": ("midx", "posx", "centerx", "x"),
    "y": ("midy", "posy", "centery", "y"),
    "layer": ("layer", "side"),
    "rotation": ("rotation", "rot"),
    "footprint": ("footprint", "package"),
    "smd": ("smd",),
    "pad_x": ("padx",),
    "pad_y": ("pady",),
}
LAYERS = {"t": "top", "top": "top", "toplayer": "top", "f": "top", "front": "top", "fcu": "top",
          "b": "bottom", "bottom": "bottom", "bottomlayer": "bottom", "back": "bottom", "bcu": "bottom"}
UNITS = {"mm": 1.0, "mil": 0.0254, "mils": 0.0254, "in": 25.4, "inch": 25.4}


@dataclass
class BomLine:
    designators: list[str]
    comment: str = ""
    footprint: str = ""
    value: str = ""
    mpn: str = ""
    supplier_part: str = ""
    supplier: str = ""
    raw: dict = field(default_factory=dict)


@dataclass
class Bom:
    lines: list[BomLine]
    problems: list[str] = field(default_factory=list)

    @property
    def by_ref(self) -> dict[str, BomLine]:
        """First line that lists each designator."""
        out: dict[str, BomLine] = {}
        for line in self.lines:
            for ref in line.designators:
                out.setdefault(ref, line)
        return out

    @property
    def duplicates(self) -> list[str]:
        """Designators listed more than once, in one line or in several."""
        return sorted(r for r, n in Counter(r for line in self.lines for r in line.designators).items() if n > 1)


@dataclass
class CplPart:
    ref: str
    x: float
    y: float
    layer: str
    rotation: float
    footprint: str = ""
    smd: bool | None = None
    pad1: tuple[float, float] | None = None
    raw: dict = field(default_factory=dict)


@dataclass
class Cpl:
    parts: dict[str, CplPart]  # first row of each designator
    duplicates: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)


def _decode(path: Path) -> str:
    data = path.read_bytes()
    if path.suffix.lower() in (".xlsx", ".xls", ".ods") or data[:4] in (b"PK\x03\x04", b"\xd0\xcf\x11\xe0"):
        raise Unverified(f"{path.name} is a spreadsheet; export it as CSV and point preflight.toml at the CSV file")
    if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        tries = ["utf-16"]
    elif b"\0" in data[:200]:
        tries = ["utf-16-le" if data[1:2] == b"\0" else "utf-16-be"]
    else:
        tries = ["utf-8-sig", "gb18030"]
    for enc in tries:
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            pass
    raise Unverified(f"{path.name}: text encoding not recognised; save it as UTF-8 CSV")


def _norm(name: str) -> str:
    """'LCSC Part #' -> 'lcscpart', 'Mid X (mm)' -> 'midx'."""
    return re.sub(r"[^a-z0-9]", "", re.sub(r"\(.*?\)", "", name.lower()))


def _read_table(path: Path, columns: dict[str, tuple[str, ...]], required: tuple[str, ...]):
    """Returns ({field: column index}, header, [(line number, cells)])."""
    text = _decode(path)
    best = None
    for delim in ("\t", ",", ";"):
        rows = list(csv.reader(io.StringIO(text, newline=""), delimiter=delim))
        for n, header in enumerate(rows[:10]):  # some tools print a title above the header
            names = [_norm(h) for h in header]
            found = {}
            for key, aliases in columns.items():
                hit = next((names.index(a) for a in aliases if a in names), None)
                if hit is not None:
                    found[key] = hit
            score = (sum(k in found for k in required), len(found))
            if best is None or score > best[0]:
                best = (score, found, header, rows[n + 1:], n + 2)
    if best is None:
        raise Unverified(f"{path.name} is empty")
    _, found, header, body, first = best
    missing = [k for k in required if k not in found]
    if missing:
        raise Unverified(f"{path.name}: no column for {', '.join(missing)}; the header found is {header[:12]}")
    return found, header, [(i, r) for i, r in enumerate(body, first) if any(c.strip() for c in r)]


def _raw(header: list[str], row: list[str]) -> dict:
    return {h.strip(): c.strip() for h, c in zip(header, row)}


def _getter(found: dict, row: list[str]):
    return lambda key: row[found[key]].strip() if key in found and found[key] < len(row) else ""


def load_bom(path: str | Path) -> Bom:
    path = Path(path)
    found, header, rows = _read_table(path, BOM_COLUMNS, ("designator",))
    bom = Bom([])
    for n, row in rows:
        get = _getter(found, row)
        refs = [r for r in re.split(r"[,;\s]+", get("designator")) if r]
        if not refs:
            bom.problems.append(f"row {n} has no designator")
            continue
        qty = get("quantity")
        if qty and not (re.fullmatch(r"\d+(\.0+)?", qty) and int(float(qty)) == len(refs)):
            bom.problems.append(f"row {n} ({refs[0]}…) says quantity {qty} but lists {len(refs)} designators")
        bom.lines.append(BomLine(refs, get("comment"), get("footprint"), get("value"), get("mpn"),
                                 get("supplier_part"), get("supplier"), _raw(header, row)))
    if not bom.lines:
        raise Unverified(f"{path.name} lists no parts")
    return bom


def _length(text: str, default_unit: str) -> float:
    m = re.fullmatch(r"([-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)\s*([a-zA-Z]*)", text.strip())
    unit = (m.group(2).lower() or default_unit) if m else ""
    if unit not in UNITS:
        raise ValueError(f"{text!r} is not a length")
    return float(m.group(1)) * UNITS[unit]


def load_cpl(path: str | Path) -> Cpl:
    path = Path(path)
    found, header, rows = _read_table(path, CPL_COLUMNS, ("designator", "x", "y", "layer", "rotation"))
    unit = re.search(r"\((mm|mils?|in|inch)\)", header[found["x"]].lower())
    unit = unit.group(1) if unit else "mm"
    cpl = Cpl({})
    for n, row in rows:
        get = _getter(found, row)
        ref = get("designator")
        if not ref:
            cpl.problems.append(f"row {n} has no designator")
            continue
        try:
            layer = LAYERS.get(re.sub(r"[^a-z]", "", get("layer").lower()))
            if layer is None:
                raise ValueError(f"{get('layer')!r} is not a board side")
            pad1 = (_length(get("pad_x"), unit), _length(get("pad_y"), unit)) if get("pad_x") and get("pad_y") else None
            part = CplPart(ref, _length(get("x"), unit), _length(get("y"), unit), layer,
                           float(get("rotation").rstrip("°")), get("footprint"),
                           {"yes": True, "no": False}.get(get("smd").lower()), pad1, _raw(header, row))
        except ValueError as e:
            cpl.problems.append(f"row {n} ({ref}): {e}")
            continue
        if ref in cpl.parts:
            cpl.duplicates.append(ref)
        else:
            cpl.parts[ref] = part
    if not cpl.parts and not cpl.problems:
        raise Unverified(f"{path.name} lists no parts")
    return cpl
