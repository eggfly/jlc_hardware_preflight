"""Synthetic regression tests for direct CAD (.kicad_pcb / .epro2) & AI-hallucination rules."""

import contextlib
import io
import json
import tempfile
import unittest
from unittest.mock import patch
import zipfile
from pathlib import Path

from jlc_hardware_preflight.cli import main


OVERLAP_KICAD = """(kicad_pcb
  (version 20260206)
  (generator "pcbnew")
  (general (thickness 1.6))
  (layers
    (0 "F.Cu" signal)
    (4 "In1.Cu" signal)
    (6 "In2.Cu" signal)
    (2 "B.Cu" signal)
    (25 "Edge.Cuts" user)
  )
  (setup
    (stackup (layer "F.Cu" (type "copper") (thickness 0.035)))
    (pad_to_mask_clearance 0)
    (capping yes)
    (filling yes)
  )
  (gr_rect (start 0 0) (end 40 40) (layer "Edge.Cuts"))
  (footprint "Package_SO:SOIC-8"
    (layer "F.Cu")
    (at 20 20 0)
    (property "Reference" "U1" (layer "F.SilkS"))
    (property "Value" "DEMO" (layer "F.Fab"))
    (pad "1" smd rect (at -2 0) (size 0.6 1.5) (layers "F.Cu" "F.Mask" "F.Paste") (net "SIG_A"))
    (pad "2" smd rect (at 2 0) (size 0.6 1.5) (layers "F.Cu" "F.Mask" "F.Paste") (net "GND"))
  )
  (footprint "Capacitor_SMD:C_0402"
    (layer "F.Cu")
    (at 22 20 0)
    (property "Reference" "C1" (layer "F.SilkS"))
    (property "Value" "100n" (layer "F.Fab"))
    (pad "1" smd rect (at -0.5 0) (size 0.5 0.5) (layers "F.Cu" "F.Mask" "F.Paste") (net "SIG_A"))
    (pad "2" smd rect (at 0.5 0) (size 0.5 0.5) (layers "F.Cu" "F.Mask" "F.Paste") (net "GND"))
  )
  (segment (start 18 20) (end 21.5 20) (width 0.25) (layer "F.Cu") (net "SIG_A"))
  (via (at 22.5 20) (size 0.45) (drill 0.20) (layers "F.Cu" "B.Cu") (net "GND"))
)
"""


# Preserve the original 0.05 mm overlap as a regression case.
CLEAN_KICAD_10 = (OVERLAP_KICAD.replace("(at 22 20 0)", "(at 19 20 0)")
                  .replace("(end 21.5 20)", "(end 18.5 20)")
                  .replace("(at 22.5 20)", "(at 19.5 20)")
                  .replace("(via ", '(segment (start 19.5 20) (end 22 20) (width 0.25) (layer "F.Cu") (net "GND")) (via '))


class CadAndAiGateTests(unittest.TestCase):
    def setUp(self):
        # Only synthetic parser fixtures. The real environment gate has separate tests.
        probe = patch("jlc_hardware_preflight.eda.inspect", return_value={"rule": "EDA001", "backend": "synthetic"})
        probe.start()
        self.addCleanup(probe.stop)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.p = Path(self.temp.name)

    def run_cli(self, *args):
        with contextlib.redirect_stdout(io.StringIO()) as buf:
            rc = main(list(args))
        return rc, buf.getvalue()

    def test_overlapping_pads(self):
        pcb = self.p / "overlap.kicad_pcb"
        pcb.write_text(OVERLAP_KICAD)
        rc, out = self.run_cli(str(pcb), "--format", "json")
        self.assertEqual(rc, 1)
        self.assertIn("JLC-003B", out)
        self.assertIn("U1.2", out)
        self.assertIn("C1.1", out)

    def test_kicad_drc_short_and_invalid(self):
        pcb = self.p / "short.kicad_pcb"
        pcb.write_text(CLEAN_KICAD_10)
        drc = self.p / "drc.json"
        for data, want in [
            ({"violations": [{"type": "shorting_items", "severity": "error"}], "unconnected_items": []}, 1),
            ({"violations": [], "unconnected_items": []}, 0),
            ({"violations": [{}], "unconnected_items": []}, 2),
            ([], 2),
        ]:
            with self.subTest(data=data):
                drc.write_text(json.dumps(data))
                rc, out = self.run_cli(str(pcb), "--format", "json")
                self.assertEqual(rc, want, out)
                self.assertIn("drc.json", json.loads(out)["sha256"])

    def test_tier_mismatch(self):
        pcb = self.p / "four.kicad_pcb"
        pcb.write_text(CLEAN_KICAD_10)
        rc, out = self.run_cli(str(pcb), "--tier", "jlc_8l_0p8mm_standard", "--format", "json")
        self.assertEqual(rc, 1, out)
        self.assertIn("JLC-000", out)

    def test_unrelated_symbol_library(self):
        pcb = self.p / "clean.kicad_pcb"
        pcb.write_text(CLEAN_KICAD_10)
        (self.p / "other.kicad_sym").write_text("(pin passive line)" * 60)
        rc, out = self.run_cli(str(pcb), "--format", "json")
        self.assertEqual(rc, 0, out)
        self.assertNotIn("other.kicad_sym", json.loads(out)["sha256"])

    def test_missing_pad_geometry(self):
        pcb = self.p / "missing.epru"
        pcb.write_text('{"type":"DOCHEAD"}||{"docType":"PCB","uuid":"a"}|\n'
                       '{"type":"COMPONENT","id":"c"}||{"layerId":1,"x":0,"y":0}|\n'
                       '{"type":"LAYER","id":"top"}||{"layerType":"TOP","use":true}|\n'
                       '{"type":"LAYER"}||{"layerType":"BOTTOM","use":true}|\n')
        rc, out = self.run_cli(str(pcb), "--format", "json", "--tier", "jlc_2l_standard")
        self.assertEqual(rc, 2, out)
        self.assertIn("JLC-002", out)

    def test_clean_kicad_passes(self):
        pcb = self.p / "clean.kicad_pcb"
        pcb.write_text(CLEAN_KICAD_10, encoding="utf-8")
        rc, out = self.run_cli(str(pcb), "--tier", "jlc_4l_6l_standard", "--format", "json")
        rep = json.loads(out)
        self.assertEqual(rc, 0, rep["findings"])
        self.assertEqual(rep["status"], "PASS")

    def test_shapely_cross_net_short_blocked(self):
        pcb = self.p / "short.kicad_pcb"
        # Add a second net SIG_B only 0.03mm edge-to-edge away from SIG_A on F.Cu
        bad = CLEAN_KICAD_10.rsplit(")", 1)[0] + (
            '\n  (segment (start 18 20.22) (end 21.5 20.22) (width 0.20) (layer "F.Cu") (net "SIG_B"))\n)\n'
        )
        pcb.write_text(bad, encoding="utf-8")
        rc, out = self.run_cli(str(pcb), "--format", "json")
        rep = json.loads(out)
        self.assertEqual(rc, 1)
        self.assertIn("JLC-003B", [f["rule"] for f in rep["findings"]])

    def test_wlcsp_0p4mm_blocked_on_standard_but_allowed_on_hdi(self):
        balls = []
        idx = 1
        for r in range(6):
            for c in range(6):
                x = -1.0 + c * 0.40
                y = -1.0 + r * 0.40
                balls.append(
                    f'(pad "{idx}" smd circle (at {x:.2f} {y:.2f}) (size 0.23 0.23) (layers "F.Cu" "F.Mask" "F.Paste") (net "N{idx}"))'
                )
                idx += 1
        fp = (
            '(footprint "Package_CSP:WLCSP-36" (layer "F.Cu") (at 10 10 0) '
            '(property "Reference" "U9" (layer "F.SilkS")) '
            '(property "Value" "WLCSP36" (layer "F.Fab")) '
            + " ".join(balls)
            + ")"
        )
        pcb = self.p / "wlcsp.kicad_pcb"
        eight = CLEAN_KICAD_10.replace("(2 \"B.Cu\"", ' '.join(f'({n} "In{n}.Cu" signal)' for n in range(7,11)) + '(2 "B.Cu"').replace("thickness 1.6", "thickness 0.8")
        pcb.write_text(eight.rsplit(")", 1)[0] + "\n" + fp + "\n)\n", encoding="utf-8")

        rc_std, out_std = self.run_cli(str(pcb), "--tier", "jlc_8l_0p8mm_standard", "--format", "json")
        rep_std = json.loads(out_std)
        self.assertEqual(rc_std, 1)
        self.assertIn("JLC-005", [f["rule"] for f in rep_std["findings"]])

        rc_hdi, out_hdi = self.run_cli(str(pcb), "--tier", "jlc_hdi_1step", "--format", "json")
        rep_hdi = json.loads(out_hdi)
        self.assertEqual(rc_hdi, 0, rep_hdi["findings"])

    def test_ai_passive_masquerade_scattered_btst_and_cold_boot_deadlock(self):
        pcb = self.p / "ai_trap.kicad_pcb"
        extra = """
  (footprint "Package_QFN:QFN-24" (layer "F.Cu") (at 10 10 0)
    (property "Reference" "U2" (layer "F.SilkS"))
    (pad "1" smd rect (at 0 0) (size 0.5 0.5) (layers "F.Cu" "F.Mask") (net "PWR_BTST"))
    (pad "2" smd rect (at 1 0) (size 0.5 0.5) (layers "F.Cu" "F.Mask") (net "VBUS_ALLOW"))
    (pad "25" smd rect (at 0 2) (size 2.0 2.0) (layers "F.Cu" "F.Mask") (net "BIAS_VNEG"))
  )
  (footprint "Package_QFN:QFN-24" (layer "F.Cu") (at 15 10 0)
    (property "Reference" "U3" (layer "F.SilkS"))
    (pad "1" smd rect (at 0 0) (size 0.5 0.5) (layers "F.Cu" "F.Mask") (net "VBUS_ALLOW"))
  )
  (footprint "Resistor_SMD:R_0402" (layer "F.Cu") (at 14 12 0)
    (property "Reference" "R9" (layer "F.SilkS"))
    (pad "1" smd rect (at -0.5 0) (size 0.5 0.5) (layers "F.Cu" "F.Mask") (net "VBUS_ALLOW"))
    (pad "2" smd rect (at 0.5 0) (size 0.5 0.5) (layers "F.Cu" "F.Mask") (net "GND"))
  )
  (footprint "Capacitor_SMD:C_0402" (layer "F.Cu") (at 35 35 0)
    (property "Reference" "C9" (layer "F.SilkS"))
    (pad "1" smd rect (at -0.5 0) (size 0.5 0.5) (layers "F.Cu" "F.Mask") (net "PWR_BTST"))
    (pad "2" smd rect (at 0.5 0) (size 0.5 0.5) (layers "F.Cu" "F.Mask") (net "SW"))
  )
  (via (at 10 12) (size 0.45) (drill 0.20) (layers "F.Cu" "B.Cu") (net "GND"))
"""
        pcb.write_text(CLEAN_KICAD_10.rsplit(")", 1)[0] + extra + "\n)\n", encoding="utf-8")
        sym = pcb.with_suffix(".kicad_sch")
        sym.write_text("\n".join(["(pin passive line)"] * 60), encoding="utf-8")

        rc1, out1 = self.run_cli(str(pcb), "--model", "claude", "--format", "json")
        rep1 = json.loads(out1)
        rules = {f["rule"] for f in rep1["findings"]}
        self.assertEqual(rc1, 1)
        self.assertTrue({"AI-101", "AI-102", "AI-103", "AI-105"} <= rules, rules)
        self.assertIn("Claude Code", rep1.get("model_hint", ""))

        # Verify --previous triggers ESCALATE (exit code 3) + E19 on repeated failure
        prev = self.p / "run1.json"
        prev.write_text(out1, encoding="utf-8")
        rc2, out2 = self.run_cli(str(pcb), "--model", "claude", "--previous", str(prev), "--format", "json")
        rep2 = json.loads(out2)
        self.assertEqual(rc2, 3)
        self.assertEqual(rep2["status"], "ESCALATE")
        self.assertIn("E19", {f["rule"] for f in rep2["findings"]})

    def test_rotated_two_rows_are_not_a_ball_array(self):
        pads = "".join(f'(pad "{i}" smd rect (at {i%12*0.4} {i//12*2.4} 45) '
                       f'(size 0.23 0.50) (layers "F.Cu") (net "N{i}"))' for i in range(24))
        fp = '(footprint "socket" (layer "F.Cu") (at 8 8 45) (property "Reference" "J9") ' + pads + ')'
        pcb = self.p / "two_rows.kicad_pcb"
        pcb.write_text(CLEAN_KICAD_10.rsplit(")", 1)[0] + fp + ")")
        rc, out = self.run_cli(str(pcb), "--format", "json")
        self.assertNotIn("JLC-005", out)
        self.assertEqual(rc, 0, out)

    def test_multi_pcb_epro2_board_id_selection(self):
        def rec(t, k, **v):
            return json.dumps({"type": t, "id": k}) + "||" + json.dumps(v) + "|\n"

        epru = (
            rec("DOCHEAD", "d1", docType="PCB", uuid="pcb_good")
            + rec("LAYER", '["LAYER",1]', layerId=1, layerType="TOP", use=True)
            + rec("LAYER", '["LAYER",2]', layerId=2, layerType="BOTTOM", use=True)
            + rec("COMPONENT", "c1", x=400, y=400, layerId=1, angle=0, attrs={"Designator": "U1", "Footprint": "foot"})
            + rec("PAD_NET", json.dumps(["PAD_NET", "c1", "1", "p"]), padNet="VCC")
            + rec("LINE", "l1", layerId=1, startX=400, startY=400, endX=600, endY=400, lineWidth=10, netName="VCC")
            + rec("VIA", "v1", centerX=600, centerY=400, viaDiameter=20, holeDiameter=12, netName="VCC")
            + rec("DOCHEAD", "df", docType="FOOTPRINT", uuid="foot")
            + rec("PAD", "p", num="1", centerX=0, centerY=0, layerId=1,
                  defaultPad={"padType":"RECT", "width":20, "height":20})
            + rec("DOCHEAD", "d2", docType="PCB", uuid="pcb_bad_via")
            + rec("LAYER", '["LAYER",1]', layerId=1, layerType="TOP", use=True)
            + rec("LAYER", '["LAYER",2]', layerId=2, layerType="BOTTOM", use=True)
            + rec("COMPONENT", "c2", x=400, y=400, layerId=1, angle=0, attrs={"Designator": "U1"})
            + rec("LINE", "l2", layerId=1, startX=400, startY=400, endX=600, endY=400, lineWidth=10, netName="VCC")
            + rec("VIA", "v2", centerX=600, centerY=400, viaDiameter=10, holeDiameter=9, netName="VCC")
        )
        zpath = self.p / "multi.epro2"
        with zipfile.ZipFile(zpath, "w") as zf:
            zf.writestr("multi.epru", epru)

        rc_good, out_good = self.run_cli(str(zpath), "--board-id", "pcb_good", "--tier", "jlc_2l_standard", "--format", "json")
        self.assertEqual(rc_good, 0, out_good)
        self.assertEqual(json.loads(out_good)["metrics"]["pads"], 1)
        self.assertEqual(self.run_cli(str(zpath), "--format", "json")[0], 2)

        rc_bad, out_bad = self.run_cli(str(zpath), "--board-id", "pcb_bad_via", "--format", "json")
        rep_bad = json.loads(out_bad)
        self.assertEqual(rc_bad, 1)
        self.assertIn("JLC-004", [f["rule"] for f in rep_bad["findings"]])
