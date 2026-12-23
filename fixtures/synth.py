"""Synthetic boards for the test suite: describe a board in Python, write real Gerber + Excellon files.

    board = good_board(layers=4)        # passes every F rule under tests/profile_test.toml
    mutants["F004"](board)              # breaks exactly one thing
    write(board, "out_dir")             # or "board.zip"; naming="kicad", unit="inch" also work

Adding a regression: when a rule is wrong on some geometry, build that geometry with the add_* methods
in a new test (or a new mutant) and assert the outcome you expect. Never paste data from a private board.
"""
from __future__ import annotations

import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

MASK_EXPANSION = 0.05  # mm per side

# A contour is a start point followed by ("L", x, y) and ("A", x, y, cx, cy, ccw) steps.
Contour = list


@dataclass
class Synth:
    layers: int
    outline: list[Contour]
    tracks: list[tuple] = field(default_factory=list)  # (layer, width, [(x, y), ...])
    pads: list[dict] = field(default_factory=list)  # side, shape, x, y, w, h, copper, mask, paste
    vias: list[tuple] = field(default_factory=list)  # (x, y, pad, drill)
    holes: list[dict] = field(default_factory=list)  # x, y, d, plated, pad, slot_end
    planes: list[tuple] = field(default_factory=list)  # (layer, (x0, y0, x1, y1), antipad diameter)
    silk: list[tuple] = field(default_factory=list)  # (side, width, [(x, y), ...])
    order: dict = field(default_factory=dict)

    @property
    def copper_names(self) -> list[str]:
        return ["F.Cu", *(f"In{i}.Cu" for i in range(1, self.layers - 1)), "B.Cu"]

    def add_track(self, layer, width, *points):
        self.tracks.append((layer, width, list(points)))

    def add_pad(self, x, y, w, h, side="F", shape="R", copper=True, mask=True, paste=True):
        self.pads.append(dict(side=side, shape=shape, x=x, y=y, w=w, h=h, copper=copper, mask=mask, paste=paste))

    def add_via(self, x, y, pad=0.5, drill=0.25):
        self.vias.append((x, y, pad, drill))

    def add_hole(self, x, y, d, plated=False, pad=0.0, slot_end=None):
        self.holes.append(dict(x=x, y=y, d=d, plated=plated, pad=pad, slot_end=slot_end))


def rounded_rect(x0, y0, x1, y1, r) -> Contour:
    """Counter-clockwise rectangle with corner radius r (r = 0: sharp corners)."""
    if r == 0:
        return [(x0, y0), ("L", x1, y0), ("L", x1, y1), ("L", x0, y1), ("L", x0, y0)]
    return [(x0 + r, y0), ("L", x1 - r, y0), ("A", x1, y0 + r, x1 - r, y0 + r, True),
            ("L", x1, y1 - r), ("A", x1 - r, y1, x1 - r, y1 - r, True),
            ("L", x0 + r, y1), ("A", x0, y1 - r, x0 + r, y1 - r, True),
            ("L", x0, y0 + r), ("A", x0 + r, y0, x0 + r, y0 + r, True)]


# --------------------------------------------------------------------------- the reference board
def good_board(layers: int = 2) -> Synth:
    """40 x 30 mm: two chip resistors, a 3-pin header, a shield slot, vias, one cutout, planes when 4 layers."""
    b = Synth(layers, [rounded_rect(0, 0, 40, 30, 2), rounded_rect(28, 20, 36, 23, 1)])
    b.order = dict(layers=layers, thickness_mm=1.6, finish="ENIG", via_process="tented",
                   outer_cu_oz=1, inner_cu_oz=0.5, assembly="economic")
    for x in (8, 14):  # two resistors
        b.add_pad(x, 10, 0.8, 0.9)
        b.add_pad(x + 1.6, 10, 0.8, 0.9)
    b.add_pad(20, 22, 1.5, 0.6, side="B", shape="O")
    b.add_track("F.Cu", 0.2, (9.6, 10), (14, 10))
    b.add_track("F.Cu", 0.15, (15.6, 10), (18, 10), (20, 12))
    b.add_via(20, 12)
    b.add_track("B.Cu", 0.2, (20, 12), (20, 22))
    b.add_track("F.Cu", 0.15, (8, 10), (8, 15))
    b.add_via(8, 15)
    for i in range(3):  # pin header
        b.add_hole(24 + 2.54 * i, 5, 1.0, plated=True, pad=1.7)
    b.add_hole(10, 24, 0.6, plated=True, pad=1.2, slot_end=(11, 24))
    b.add_hole(4, 4, 3.2)
    b.add_hole(36, 26, 3.2)
    b.silk.append(("F", 0.2, [(7, 11.5), (16, 11.5)]))
    b.silk.append(("B", 0.2, [(18, 24), (22, 24)]))
    for name in b.copper_names[1:-1]:
        b.planes.append((name, (1, 1, 39, 19), 0.9))
    return b


# --------------------------------------------------------------------------- one defect per rule
def _f001(b: Synth):
    b.order["layers"] = b.layers + 2


def _f002(b: Synth):
    b.outline[0] = rounded_rect(0, 0, 500, 30, 2)


def _f003(b: Synth):
    b.add_track("F.Cu", 0.07, (20, 15), (24, 15))


def _f004(b: Synth):
    b.add_track("F.Cu", 0.2, (20, 15), (24, 15))
    b.add_track("F.Cu", 0.2, (20, 15.27), (24, 15.27))  # gap 0.07


def _f005(b: Synth):
    b.add_hole(20, 5, 0.3)


def _f006(b: Synth):
    b.add_via(16, 15, pad=0.45, drill=0.35)  # ring 0.05


def _f007(b: Synth):
    b.add_via(16, 15)
    b.add_via(16.4, 15)  # wall 0.15, pads overlap so spacing is not involved


def _f008(b: Synth):
    b.add_track("F.Cu", 0.2, (15, 0.2), (20, 0.2))  # copper 0.1 from the edge


def _f009(b: Synth):
    b.add_via(8, 10)  # in the middle of a resistor pad, via_process is "tented"


def _f010(b: Synth):
    b.outline.append(rounded_rect(28, 12, 34, 12.6, 0.3))  # 0.6 mm slot, 1.0 mm bit
    b.planes = [(name, (1, 1, 20.8, 19), d) for name, _, d in b.planes]


def _f011(b: Synth):
    b.add_pad(20, 8, 0.4, 0.8)
    b.add_pad(20.55, 8, 0.4, 0.8)  # copper gap 0.15, mask gap 0.05


def _f012(b: Synth):
    b.silk.append(("F", 0.08, [(18, 17), (22, 17)]))


def _f013(b: Synth):
    b.add_pad(20, 17, 0.8, 0.8, copper=False, mask=False)


def _f014(b: Synth):
    b.add_via(12, 17, pad=0.5, drill=0.22)  # makeable (>= 0.2) but below the free drill size, not declared as paid


mutants: dict[str, Callable[[Synth], None]] = {
    "F001": _f001, "F002": _f002, "F003": _f003, "F004": _f004, "F005": _f005, "F006": _f006, "F007": _f007,
    "F008": _f008, "F009": _f009, "F010": _f010, "F011": _f011, "F012": _f012, "F013": _f013,
    "F014": _f014,
}
WARN_ONLY = {"F011", "F012"}  # these rules report warnings, the fab still builds the board


# --------------------------------------------------------------------------- Gerber writer
class GerberWriter:
    DECIMALS = 5

    def __init__(self, unit: str = "mm"):
        self.scale = 1.0 if unit == "mm" else 1 / 25.4
        self.unit = unit
        self.apertures: dict[str, int] = {}
        self.body: list[str] = []

    def _n(self, mm: float) -> str:
        return str(round(mm * self.scale * 10 ** self.DECIMALS))

    def _xy(self, x, y) -> str:
        return f"X{self._n(x)}Y{self._n(y)}"

    def select(self, shape: str, *sizes_mm: float):
        key = f"{shape},{'X'.join(f'{s * self.scale:.7f}' for s in sizes_mm)}"
        self.body.append(f"D{self.apertures.setdefault(key, 10 + len(self.apertures))}*")

    def flash(self, x, y):
        self.body.append(f"{self._xy(x, y)}D03*")

    def polyline(self, points):
        self.body.append(f"G01{self._xy(*points[0])}D02*")
        self.body.extend(f"G01{self._xy(*p)}D01*" for p in points[1:])

    def contour(self, contour: Contour):
        x, y = contour[0]
        self.body.append(f"G01{self._xy(x, y)}D02*")
        for step in contour[1:]:
            if step[0] == "L":
                self.body.append(f"G01{self._xy(*step[1:])}D01*")
            else:
                _, ex, ey, cx, cy, ccw = step
                self.body.append(f"G0{3 if ccw else 2}{self._xy(ex, ey)}I{self._n(cx - x)}J{self._n(cy - y)}D01*")
            x, y = step[1], step[2]

    def region(self, contour: Contour):
        self.body.append("G36*")
        self.contour(contour)
        self.body.append("G37*")

    def polarity(self, dark: bool):
        self.body.append(f"%LP{'D' if dark else 'C'}*%")

    def text(self) -> str:
        head = ["G04 synthetic board*", "%FSLAX45Y45*%", f"%MO{'MM' if self.unit == 'mm' else 'IN'}*%", "%LPD*%",
                "G75*", *(f"%ADD{n}{a}*%" for a, n in self.apertures.items())]
        return "\n".join([*head, *self.body, "M02*", ""])


def _copper(b: Synth, name: str, unit: str) -> str:
    g = GerberWriter(unit)
    plated = [h for h in b.holes if h["plated"]]
    for layer, (x0, y0, x1, y1), antipad in b.planes:
        if layer != name:
            continue
        g.region(rounded_rect(x0, y0, x1, y1, 0))
        g.polarity(dark=False)  # clearance around every hole
        g.select("C", antipad)
        for x, y, *_ in b.vias:
            g.flash(x, y)
        for h in b.holes:
            g.select("C", max(h["pad"], h["d"]) + 0.6)
            g.polyline([(h["x"], h["y"]), h["slot_end"] or (h["x"], h["y"])])
        g.polarity(dark=True)
    for layer, width, points in b.tracks:
        if layer == name:
            g.select("C", width)
            g.polyline(points)
    for p in b.pads:
        if p["copper"] and f"{p['side']}.Cu" == name:
            g.select(p["shape"], p["w"], p["h"])
            g.flash(p["x"], p["y"])
    for x, y, pad, _ in b.vias:
        g.select("C", pad)
        g.flash(x, y)
    for h in plated:
        g.select("C", h["pad"])
        if h["slot_end"]:
            g.polyline([(h["x"], h["y"]), h["slot_end"]])
        else:
            g.flash(h["x"], h["y"])
    return g.text()


def _pads_layer(b: Synth, side: str, what: str, unit: str) -> str:
    g, grow = GerberWriter(unit), 2 * MASK_EXPANSION if what == "mask" else 0.0
    for p in b.pads:
        if p["side"] == side and p[what]:
            g.select(p["shape"], p["w"] + grow, p["h"] + grow)
            g.flash(p["x"], p["y"])
    if what == "mask":
        for h in b.holes:
            g.select("C", max(h["pad"], h["d"]) + grow)
            g.polyline([(h["x"], h["y"]), h["slot_end"] or (h["x"], h["y"])])
    return g.text()


def _silk(b: Synth, side: str, unit: str) -> str:
    g = GerberWriter(unit)
    for s, width, points in b.silk:
        if s == side:
            g.select("C", width)
            g.polyline(points)
    return g.text()


def _outline(b: Synth, unit: str) -> str:
    g = GerberWriter(unit)
    g.select("C", 0.1)
    for c in b.outline:
        g.contour(c)
    return g.text()


# --------------------------------------------------------------------------- Excellon writer
def _drill(hits: list[tuple], unit: str, header: list[str], aperture_function: str = "") -> str:
    """hits: (x, y, d, slot_end, kind). `aperture_function` adds KiCad X2 tool attributes."""
    k = 1.0 if unit == "mm" else 1 / 25.4
    tools = sorted({(h[2], h[4]) for h in hits})
    out = ["M48", *header, "METRIC,LZ,0000.00000" if unit == "mm" else "INCH,LZ,00.000000"]
    for i, (d, kind) in enumerate(tools, 1):
        if aperture_function:
            out.append({"via": "; #@! TA.AperFunction,Plated,PTH,ViaDrill",
                        "pth": "; #@! TA.AperFunction,Plated,PTH,ComponentDrill",
                        "npth": "; #@! TA.AperFunction,NonPlated,NPTH,ComponentDrill"}[kind])
        out.append(f"T{i:02d}C{d * k:.6f}")
    out += ["%", "G05", "G90"]
    for i, tool in enumerate(tools, 1):
        out.append(f"T{i:02d}")
        for x, y, d, end, kind in hits:
            if (d, kind) == tool:
                slot = f"G85X{end[0] * k:.6f}Y{end[1] * k:.6f}" if end else ""
                out.append(f"X{x * k:.6f}Y{y * k:.6f}{slot}")
    return "\n".join([*out, "M30", ""])


def files(b: Synth, naming: str = "easyeda", unit: str = "mm") -> dict[str, str]:
    vias = [(x, y, d, None, "via") for x, y, _, d in b.vias]
    pth = [(h["x"], h["y"], h["d"], h["slot_end"], "pth") for h in b.holes if h["plated"]]
    npth = [(h["x"], h["y"], h["d"], h["slot_end"], "npth") for h in b.holes if not h["plated"]]
    out = {}
    if naming == "easyeda":
        names = {"F.Cu": "Gerber_TopLayer.GTL", "B.Cu": "Gerber_BottomLayer.GBL"}
        for n in b.copper_names:
            out[names.get(n) or "Gerber_InnerLayer{0}.G{0}".format(n[2:-3])] = _copper(b, n, unit)
        for side, word, c in (("F", "Top", "T"), ("B", "Bottom", "B")):
            out[f"Gerber_{word}SolderMaskLayer.G{c}S"] = _pads_layer(b, side, "mask", unit)
            out[f"Gerber_{word}PasteMaskLayer.G{c}P"] = _pads_layer(b, side, "paste", unit)
            out[f"Gerber_{word}SilkscreenLayer.G{c}O"] = _silk(b, side, unit)
        out["Gerber_BoardOutlineLayer.GKO"] = _outline(b, unit)
        # like the real exporter: vias are listed in both plated files
        out["Drill_PTH_Through.DRL"] = _drill(vias + pth, unit, [";TYPE=PLATED"])
        out["Drill_PTH_Through_Via.DRL"] = _drill(vias, unit, [";TYPE=PLATED"])
        out["Drill_NPTH_Through.DRL"] = _drill(npth, unit, [";TYPE=NON_PLATED"])
    elif naming == "kicad":
        for n in b.copper_names:
            out[f"synth-{n.replace('.', '_')}.gbr"] = _copper(b, n, unit)
        for side in "FB":
            out[f"synth-{side}_Mask.gbr"] = _pads_layer(b, side, "mask", unit)
            out[f"synth-{side}_Paste.gbr"] = _pads_layer(b, side, "paste", unit)
            out[f"synth-{side}_Silkscreen.gbr"] = _silk(b, side, unit)
        out["synth-Edge_Cuts.gbr"] = _outline(b, unit)
        out["synth-PTH.drl"] = _drill(vias + pth, unit, [f"; #@! TF.FileFunction,Plated,1,{b.layers},PTH"], "x2")
        out["synth-NPTH.drl"] = _drill(npth, unit, [f"; #@! TF.FileFunction,NonPlated,1,{b.layers},NPTH"], "x2")
        out["synth-job.gbrjob"] = "{}"
    else:
        raise ValueError(f"unknown naming {naming!r}")
    return out


def write(b: Synth, path: str | Path, naming: str = "easyeda", unit: str = "mm") -> Path:
    """Write to a .zip file or into a directory (created when missing)."""
    path, content = Path(path), files(b, naming, unit)
    if path.suffix == ".zip":
        with zipfile.ZipFile(path, "w") as zf:
            for name, text in content.items():
                zf.writestr(name, text)
    else:
        path.mkdir(parents=True, exist_ok=True)
        for name, text in content.items():
            (path / name).write_text(text, encoding="utf-8")
    return path
