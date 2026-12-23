"""Small synthetic archives. No customer exports or production-release evidence."""

import contextlib
import io
import json
import tempfile
import unittest
from unittest.mock import patch
import zipfile
from pathlib import Path

from jlc_hardware_preflight.cli import main, sha
from jlc_hardware_preflight.design import table
from jlc_hardware_preflight.fab import limits
from jlc_hardware_preflight.gerber import outline, parse

HEADER = "%FSLAX45Y45*%\n%MOMM*%\n%ADD10C,0.2*%\nG75*\nG54D10*\n"
END = "M02*\n"
TRACE = "G01X200000Y200000D02*\nG01X600000Y200000D01*\n"
FRAME = "G01X0Y0D02*\nG01X1000000Y0D01*\nG01X1000000Y1000000D01*\nG01X0Y1000000D01*\nG01X0Y0D01*\n"
DRILL = "M48\nMETRIC,LZ,0000.00000\nT01C0.80000\n%\nG05\nG90\nT01\nX5.0Y6.0\nM30"


def line(t, k, **v):
    return (
        json.dumps({"type": t, "id": k}, separators=(",", ":"))
        + "||"
        + json.dumps(v)
        + "|\n"
    )


def write_json(f, obj):
    f.write_text(json.dumps(obj))


class Gate(unittest.TestCase):
    def setUp(self):
        # Only synthetic parser fixtures. The real environment gate has separate tests.
        probe = patch("jlc_hardware_preflight.eda.inspect", return_value={"rule": "EDA001", "backend": "synthetic"})
        probe.start()
        self.addCleanup(probe.stop)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.p = Path(self.temp.name)
        self.policy = self.p / "rules.toml"
        self.policy.write_text("""board_id="demo"
[order]
layers=2
thickness=1.6
material="FR4"
via="standard"
process="through"
edge="routed"
copper_oz=1
finish="ENIG"
assembly="top"
[files]
gerber="fab.zip"
pcb="pcb.json"
sch="sch.json"
project="board.epro2"
manifest="manifest.json"
step="board.step"
solid="solid.json"
connectivity="nets.json"
bom="bom.csv"
cpl="cpl.csv"
erc="erc.json"
drc="drc.json"
review="review.json"
[locks]
J1=["u",2,2,0,1]
[pinout]
J1=["VIN"]
[required_sources]
"J1.1"="VIN"
[anchors.J1]
1=[0.0,0.0]
[paste.J1]
1=true
""")
        self.layers = {
            "GKO": FRAME,
            "GTL": TRACE,
            "GBL": TRACE,
            "GTP": "G01X200000Y200000D03*\n",
            "GBP": "",
            "GTO": "",
            "GBO": "",
            "GTS": "G01X200000Y200000D03*\n",
            "GBS": "G01X200000Y200000D03*\n",
        }
        self.gerber()
        self.board()
        self.net = {
            "components": {
                "u": {
                    "props": {
                        "Designator": "J1",
                        "Supplier Part": "C1",
                        "Add into BOM": "yes",
                        "Convert to PCB": "yes",
                        "Footprint": "foot",
                    },
                    "pinInfoMap": {"1": {"net": "VIN"}},
                }
            }
        }
        for name in ("sch", "pcb"):
            write_json(self.p / (name + ".json"), self.net)
        for name in ("drc", "erc"):
            write_json(self.p / (name + ".json"), [])
        (self.p / "bom.csv").write_text("Designator,Supplier Part,Quantity\nJ1,C1,1\n")
        (self.p / "cpl.csv").write_text(
            "Designator,Mid X,Mid Y,Ref X,Ref Y,Rotation,Layer\nJ1,2mm,2mm,2mm,2mm,0,T\n"
        )
        (self.p / "board.step").write_text("Synthetic fixture only")
        write_json(
            self.p / "solid.json",
            {
                "stage": "after",
                "sha": sha(self.p / "board.step"),
                "pairs": [],
                "missing": [],
                "mechanical": [],
                "checked": 1,
            },
        )
        write_json(
            self.p / "nets.json",
            {
                "nets": 1,
                "pads": 1,
                "opens": {},
                "shorts": {},
                "NC_bridges": {},
                "unassigned_copper": [],
                "vias": 0,
                "layers": {
                    k: {"features": 1, "file": "x." + k} for k in ["GTL", "GBL"]
                },
            },
        )
        review = {
            k: {"accepted": True, "reviewer": "synthetic", "evidence": "fixture"}
            for k in (
                "stackup",
                "pin_mating",
                "power",
                "return_path",
                "mechanical",
                "assembly",
                "independent",
            )
        }
        write_json(self.p / "review.json", dict(review, unresolved=[]))
        self.seal()

    def board(self, x=0, locked=True, *, second=False, geometry=True, angle=0):
        s = line("DOCHEAD", "b", docType="PCB", uuid="demo")
        for layer, kind in ((1, "TOP"), (2, "BOTTOM")):
            s += line("LAYER", str(layer), layerId=layer, layerType=kind, use=True)
        if second:
            s += line("PAD_NET", json.dumps(["PAD_NET", "c", "2", "aux"]), padNet="")
        s += line(
            "COMPONENT",
            "c",
            x=2 / 0.0254,
            y=2 / 0.0254,
            attrs={"Unique ID": "u"},
            layerId=1,
            locked=locked,
            angle=angle,
        )
        s += line("ATTR", "a", key="Footprint", value="foot", parentId="c")
        s += line("PAD_NET", json.dumps(["PAD_NET", "c", "1", "pad"]), padNet="VIN")
        s += line(
            "LINE",
            "l",
            startX=2 / 0.0254,
            startY=2 / 0.0254,
            endX=6 / 0.0254,
            endY=2 / 0.0254,
            width=0.2 / 0.0254,
            layerId=1,
            netName="VIN",
        )
        s += line("DOCHEAD", "f", docType="FOOTPRINT", uuid="foot")
        rect = {"padType": "RECT", "width": 0.4 / 0.0254, "height": 0.4 / 0.0254}
        s += line("PAD", "pad", num="1", centerX=x, centerY=0, layerId=1,
                  defaultPad=rect if geometry else {}, padAngle=0)
        if second:
            s += line("PAD", "aux", num="2", centerX=40, centerY=0, layerId=1,
                      defaultPad=rect, padAngle=0)
        with zipfile.ZipFile(self.p / "board.epro2", "w") as z:
            z.writestr("demo.epru", s)

    def gerber(self, drill=DRILL):
        with zipfile.ZipFile(self.p / "fab.zip", "w") as z:
            for k, v in self.layers.items():
                z.writestr("x." + k, HEADER + v + END)
            z.writestr("Drill_NPTH_Through.DRL", drill)

    def seal(self):
        write_json(
            self.p / "manifest.json",
            {
                "artifacts": {
                    q.name: sha(q)
                    for q in self.p.iterdir()
                    if q.name not in ("manifest.json", "rules.toml")
                }
            },
        )
        self.pins = [
            "--policy-sha256",
            sha(self.policy),
            "--manifest-sha256",
            sha(self.p / "manifest.json"),
        ]

    def check(self, code=1, rule=None, pin=True):
        with contextlib.redirect_stdout(io.StringIO()) as stream:
            rc = main(
                [str(self.p), "--policy", str(self.policy), "--format", "json"]
                + (self.pins if pin else [])
            )
        report = json.loads(stream.getvalue())
        self.assertEqual(rc, code, report["findings"])
        if rule:
            self.assertIn(rule, [m["rule"] for m in report["findings"]], report)
        return report

    def test_full(self):
        self.check(0)

    def test_unauthenticated(self):
        self.check(2, "E15", False)

    def test_policy_tamper(self):
        self.policy.write_text(self.policy.read_text().replace("VIN", "GND"))
        self.check(2, "E00")

    def test_missing_drill(self):
        self.gerber("M48\nINCH\nM30")
        self.seal()
        self.check(2, "E00")

    def test_mirror_same_nets(self):
        self.board(40)
        self.seal()
        self.check(1, "D12")

    def test_empty_anchors_do_not_approve_moved_pad(self):
        self.policy.write_text(self.policy.read_text().replace("1=[0.0,0.0]", ""))
        self.board(40)
        self.layers["GTP"] = "G01X301600Y200000D03*\n"
        self.gerber()
        self.seal()
        self.check(2, "D20")

    def test_partial_anchors_need_explicit_mechanical_pin(self):
        self.board(second=True)
        self.net["components"]["u"]["pinInfoMap"]["2"] = {"net": ""}
        for name in ("sch", "pcb"):
            write_json(self.p / (name + ".json"), self.net)
        self.policy.write_text(self.policy.read_text().replace('J1=["VIN"]', 'J1=["VIN",""]'))
        self.seal()
        self.check(2, "D20")
        self.policy.write_text(self.policy.read_text() + '\n[mechanical_pins]\nJ1=["2"]\n')
        self.seal()
        self.check(0)

    def test_nonfinite_anchor(self):
        self.policy.write_text(self.policy.read_text().replace("1=[0.0,0.0]", "1=[nan,0.0]"))
        self.seal()
        self.check(2, "D20")

    def test_same_netlist_path(self):
        self.policy.write_text(self.policy.read_text().replace('sch="sch.json"', 'sch="pcb.json"'))
        (self.p / "sch.json").unlink()
        self.seal()
        self.check(1, "D01")

    def test_netlist_hardlink(self):
        sch = self.p / "sch.json"
        sch.unlink()
        sch.hardlink_to(self.p / "pcb.json")
        self.seal()
        self.check(1, "D01")

    def test_midpoint_requires_independent_offset(self):
        cpl = self.p / "cpl.csv"
        cpl.write_text(cpl.read_text().replace("J1,2mm", "J1,8mm"))
        self.seal()
        self.check(2, "A13")
        self.policy.write_text(self.policy.read_text() + "\n[pickup_mm]\nJ1=[0,0]\n")
        self.seal()
        self.check(1, "A13")
        cpl.write_text(cpl.read_text().replace("J1,8mm", "J1,2.1mm"))
        self.policy.write_text(self.policy.read_text().replace("J1=[0,0]", "J1=[0.1,0]"))
        self.seal()
        self.check(0)

    def test_rotated_pickup_offset(self):
        self.board(angle=90)
        self.policy.write_text(
            self.policy.read_text().replace('J1=["u",2,2,0,1]', 'J1=["u",2,2,90,1]')
            + "\n[pickup_mm]\nJ1=[0.1,0]\n"
        )
        cpl = self.p / "cpl.csv"
        cpl.write_text(cpl.read_text().replace("J1,2mm,2mm", "J1,2mm,2.1mm").replace(",0,T", ",90,T"))
        self.seal()
        self.check(0)

    def test_forbidden_paste_intersection(self):
        self.policy.write_text(self.policy.read_text().replace("1=true", "1=false"))
        self.layers["GTP"] = "G01X215000Y200000D03*\n"
        self.gerber()
        self.seal()
        self.check(1, "A12")
        self.layers["GTP"] = "G01X240000Y200000D03*\n"
        self.gerber()
        self.seal()
        self.check(0)
        self.board(geometry=False)
        self.seal()
        self.check(2, "A12")

    def test_forbidden_paste_center_even_without_dimensions(self):
        self.policy.write_text(self.policy.read_text().replace("1=true", "1=false"))
        self.board(geometry=False)
        self.seal()
        self.check(1, "A12")

    def test_locked(self):
        self.board(locked=False)
        self.seal()
        self.check(1, "D09")

    def test_two_nets(self):
        self.net["components"]["u"]["pinInfoMap"]["1"]["net"] = "GND"
        write_json(self.p / "sch.json", self.net)
        self.check(1, "D02")

    def test_omitted_power(self):
        self.net["components"]["u"]["props"]["Convert to PCB"] = "no"
        for name in ("sch", "pcb"):
            write_json(self.p / (name + ".json"), self.net)
        self.check(1, "D06")

    def test_offboard_silk(self):
        self.layers["GTO"] = "G01X1800000Y8080000D03*\n"
        self.gerber()
        self.check(1, "F05")

    def test_bottom_paste(self):
        self.layers["GBP"] = TRACE
        self.gerber()
        self.check(1, "A02")

    def test_no_paste(self):
        self.layers["GTP"] = "G01X400000Y200000D03*\n"
        self.gerber()
        self.check(1, "A12")

    def test_missing_layer(self):
        del self.layers["GBL"]
        self.gerber()
        self.check(1, "F03")

    def test_nested_drc(self):
        write_json(
            self.p / "drc.json",
            [{"list": [{"list": [{"errorType": "short", "visible": False}]}]}],
        )
        self.check(1, "E05")

    def test_same_revision_stale_step(self):
        (self.p / "board.step").write_text("changed")
        self.check(1, "E09")

    def test_hash_mix(self):
        (self.p / "erc.json").write_text("[]\n")
        self.check(1, "E03")

    def test_resealed(self):
        (self.p / "erc.json").write_text("[]\n")
        old = self.pins
        self.seal()
        self.pins = old
        self.check(1, "E16")

    def test_csv_utf16(self):
        path = self.p / "bom.csv"
        path.write_text("Designator\tQuantity\nR1,R2\t2\n", encoding="utf-16")
        self.assertEqual(set(table(path)), {"R1", "R2"})

    def test_open_outline(self):
        with self.assertRaises(ValueError):
            outline(parse((HEADER + FRAME.rsplit("G01", 1)[0] + END).encode()))

    def test_negative_unsupported(self):
        with self.assertRaises(ValueError):
            parse((HEADER + "%LPC*%\n" + TRACE + END).encode())

    def test_thick(self):
        import tomllib

        o = tomllib.loads(self.policy.read_text())["order"]
        self.assertEqual(
            [
                limits(dict(o, layers=n, copper_oz=c))
                for n, c in ((2, 1), (6, 1), (2, 2), (6, 2))
            ],
            [0.1, 0.09, 0.16, 0.15],
        )

    def test_hasl(self):
        self.policy.write_text(
            self.policy.read_text()
            .replace("layers=2", "layers=6")
            .replace("ENIG", "HASL")
        )
        self.seal()
        self.check(1, "F02")

    def test_escalate(self):
        self.board(locked=False)
        first = self.check()
        previous = self.p / "last.json"
        write_json(previous, first)
        self.pins += ["--previous", str(previous)]
        self.check(3, "E19")

    def test_gap(self):
        self.layers["GTL"] += TRACE.replace("Y200000", "Y228000")
        self.gerber()
        self.check(1, "F10")

    def test_via_spacing_and_duplicate_table(self):
        self.gerber()
        drill = DRILL.replace("0.80000", "0.20000").replace(
            "X5.0Y6.0", "X5.0Y4.0\nX5.3Y4.0"
        )
        with zipfile.ZipFile(self.p / "fab.zip", "a") as z:
            z.writestr("Drill_PTH_Through.DRL", drill)
            z.writestr("Drill_PTH_Through_Via.DRL", drill)
        report = self.check(1, "F15")
        self.assertEqual(report["metrics"]["vias"], 2)
        self.assertEqual(report["metrics"]["pth_other"], 0)

    def test_pofv_large(self):
        self.policy.write_text(self.policy.read_text().replace("standard", "POFV"))
        with zipfile.ZipFile(self.p / "fab.zip", "a") as z:
            for name in ("Through", "Through_Via"):
                z.writestr("Drill_PTH_" + name + ".DRL", DRILL.replace("Y6.0", "Y4.0"))
        self.seal()
        self.check(1, "F14")

    def test_route_freeze(self):
        self.policy.write_text(
            self.policy.read_text() + '\n[protect]\nVIN="different"\n'
        )
        self.seal()
        self.check(1, "D19")

    def test_stale_evidence_and_missing_review(self):
        (self.p / "review.json").unlink()
        (self.p / "erc.json").write_text(" []")
        self.check(1, "E03")

    def test_slot(self):
        from jlc_hardware_preflight.gerber import drills

        self.assertEqual(
            list(drills(DRILL.replace("Y6.0", "Y6.0G85X5.0Y7.0").encode())),
            [(0.8, (5.0, 6.0, 5.0, 7.0))],
        )

    def test_geometry_only_never_approves(self):
        self.pins += ["--fab-only"]
        self.check(2, "E14")

    def test_duplicate_key(self):
        (self.p / "pcb.json").write_text('{"components":{},"components":{}}')
        self.seal()
        self.check(2, "E00")
