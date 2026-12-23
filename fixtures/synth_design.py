"""Synthetic 30 x 20 mm board as neutral design JSON, BOM and CPL text. Everything here is invented.

`good_design()` returns plain data; tests mutate it and turn it into inputs with `bom_csv` / `cpl_csv` / `write_project`.
"""
from __future__ import annotations

import json
import math
from pathlib import Path

PARTS = {  # ref: (comment, supplier part)
    "U1": ("MCU", "C1001"), "R1": ("10k", "C1002"), "C1": ("100nF", "C1003"), "C2": ("1uF", "C1004"),
    "J1": ("FPC 6P", "C1005"),
}


def component(ref, footprint, x, y, local_pads, *, side="top", rotation=0, in_bom=True, nets=None, paste=True):
    """Place local pads [(number, x, y, w, h)], given as seen from above the part, on either side of the board."""
    a, flip = math.radians(rotation), -1 if side == "bottom" else 1
    pads = []
    for number, px, py, w, h in local_pads:
        py *= flip  # bottom: mirror in y, then turn
        pads.append({"number": number, "net": (nets or {}).get(number, f"{ref}_{number}"),
                     "x": x + px * math.cos(a) - py * math.sin(a), "y": y + px * math.sin(a) + py * math.cos(a),
                     "w": w, "h": h, "rotation": rotation, "has_paste": paste})
    return {"ref": ref, "footprint": footprint, "side": side, "x": x, "y": y, "rotation": rotation, "in_bom": in_bom,
            "pads": pads}


def dual_row(n, pitch=0.5, gap=2.0, order="ccw"):
    """n contacts in two rows. ccw: 1 top left, down the left column, up the right one; cw: its mirror image;
    zigzag: 1-2 / 3-4 / ..."""
    half, pads = n // 2, []
    for i in range(n):
        if order == "zigzag":
            row, x = i // 2, (-1 if i % 2 == 0 else 1)
        else:
            row, x = (i, -1) if i < half else (n - 1 - i, 1)
            if order == "cw":
                x = -x
        pads.append((str(i + 1), x * gap / 2, ((half - 1) / 2 - row) * pitch, 0.6, 0.25))
    return pads


def qfn(n=16, size=3.0, pitch=0.5, ep=True):
    """Counter-clockwise quad package, pin 1 at the top of the left side, exposed pad numbered n + 1."""
    k, r, pads = n // 4, size / 2, []
    for i in range(n):
        s, d = i // k, ((k - 1) / 2 - i % k) * pitch
        x, y = [(-r, d), (-d, -r), (r, -d), (d, r)][s]
        pads.append((str(i + 1), x, y, *((0.6, 0.25) if s % 2 == 0 else (0.25, 0.6))))
    return pads + ([(str(n + 1), 0, 0, 1.6, 1.6)] if ep else [])


def row(n, pitch=0.5):
    return [(str(i + 1), (i - (n - 1) / 2) * pitch, 0, 0.3, 1.0) for i in range(n)]


CHIP = [("1", -0.5, 0, 0.5, 0.5), ("2", 0.5, 0, 0.5, 0.5)]


def good_design() -> dict:
    u1 = {str(i): f"N{i}" for i in range(1, 18)} | {"1": "VDD", "17": "GND"}
    return {
        "preflight_design": 1,
        "components": [
            component("U1", "QFN-16_3x3", 15, 10, qfn(), rotation=90, nets=u1),
            component("R1", "R0402", 8, 10, CHIP, nets={"1": "VDD", "2": "N2"}),
            component("C1", "C0402", 15, 15, CHIP, nets={"1": "VDD", "2": "GND"}),
            component("C2", "C0402", 20, 5, CHIP, side="bottom", rotation=30, nets={"1": "VDD", "2": "GND"}),
            component("J1", "FPC-6P", 24, 10, row(6), rotation=90, nets={str(i): f"N{i + 2}" for i in range(1, 7)}),
            component("TP1", "TestPoint", 5, 5, [("1", 0, 0, 1, 1)], in_bom=False, paste=False, nets={"1": "N3"}),
        ],
        "vias": [{"x": 12, "y": 5, "pad_d": 0.45, "drill_d": 0.2, "net": "GND"}],
        "tracks": [
            {"layer": "top", "width": 0.15, "net": "N2", "x1": 8.5, "y1": 10, "x2": 12, "y2": 10},
            {"layer": "bottom", "width": 0.3, "net": "VDD", "x1": 19.5, "y1": 5, "x2": 15, "y2": 5},
        ],
    }


def part(design: dict, ref: str) -> dict:
    return next(c for c in design["components"] if c["ref"] == ref)


def bom_csv(design: dict, parts: dict = PARTS) -> str:
    lines = ["Comment,Designator,Footprint,LCSC Part #"]
    for c in design["components"]:
        if c["in_bom"]:
            comment, number = parts.get(c["ref"], ("part", "C9999"))
            lines.append(f'{comment},{c["ref"]},{c["footprint"]},{number}')
    return "\n".join(lines) + "\n"


def cpl_csv(design: dict) -> str:
    lines = ["Designator,Mid X,Mid Y,Layer,Rotation"]
    lines += [f'{c["ref"]},{c["x"]:.4f}mm,{c["y"]:.4f}mm,{c["side"].title()},{c["rotation"]}'
              for c in design["components"]]
    return "\n".join(lines) + "\n"


def write_project(folder: Path, design: dict, bom: str | None = None, cpl: str | None = None) -> dict:
    """Write the inputs and return the matching [inputs] table."""
    (folder / "board.design.json").write_text(json.dumps(design), encoding="utf-8")
    (folder / "bom.csv").write_text(bom_csv(design) if bom is None else bom, encoding="utf-8")
    (folder / "cpl.csv").write_text(cpl_csv(design) if cpl is None else cpl, encoding="utf-8")
    return {"design": "board.design.json", "bom": "bom.csv", "cpl": "cpl.csv"}
