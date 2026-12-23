"""Public CLI tests using only synthetic archives."""
import contextlib
import io
import json
import unittest
from pathlib import Path

import test_gate
from jlc_hardware_preflight.cli import main


class Integration(unittest.TestCase):
    def setUp(self):
        self.case = test_gate.Gate()
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)
        self.root = self.case.p

    def invoke(self, *args):
        with contextlib.redirect_stdout(io.StringIO()) as buf:
            code = main([*map(str, args), "--format", "json"])
        return code, json.loads(buf.getvalue())

    def full(self, *args):
        return self.invoke(self.root, "--policy", self.case.policy, *self.case.pins, *args)

    def test_full_includes_cad(self):
        code, report = self.full("--model", "gpt")
        self.assertEqual(code, 0, report["findings"])
        self.assertIn("cad", report["metrics"])
        self.assertEqual(report["metrics"]["cad"]["board_uuid"], "demo")
        self.assertEqual(report["tier"], "jlc_2l_standard")
        self.assertIn("cad_policy", report["sha256"])

    def test_conflicting_selectors(self):
        for arg, value in [("--tier", "jlc_8l_0p8mm_standard"), ("--board-id", "other")]:
            with self.subTest(arg=arg):
                code, report = self.full(arg, value)
                self.assertEqual(code, 1, report)
                self.assertIn("E21", {f["rule"] for f in report["findings"]})

    def test_cad_escalation_scoped_to_project_and_finding(self):
        pcb = self.root / "a.kicad_pcb"
        other = self.root / "b.kicad_pcb"
        previous = self.root / "previous.json"
        for path in (pcb, other):
            path.write_text("(kicad_pcb (version 20240108))")
        code, first = self.invoke(pcb)
        self.assertEqual(code, 1)
        previous.write_text(json.dumps(first))
        self.assertEqual(self.invoke(other, "--previous", previous)[0], 1)
        self.assertEqual(self.invoke(pcb, "--previous", previous)[0], 3)
        for finding in first["findings"]:
            finding["message"] = "different problem"
        previous.write_text(json.dumps(first))
        self.assertEqual(self.invoke(pcb, "--previous", previous)[0], 1)

    def test_cad_block_propagates_into_full(self):
        import zipfile
        path = self.root / "board.epro2"
        with zipfile.ZipFile(path) as z:
            data = z.read("demo.epru").decode()
        data = data.replace('"width": ' + str(0.2 / 0.0254), '"width": 1.0')
        with zipfile.ZipFile(path, "w") as z:
            z.writestr("demo.epru", data)
        self.case.seal()
        code, report = self.full()
        self.assertEqual(code, 1)
        self.assertTrue(any(x["rule"] == "JLC-003" for x in report["findings"]))
