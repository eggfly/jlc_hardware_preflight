import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from shapely.geometry import MultiPolygon, box
from shapely.ops import unary_union

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from jlc_hardware_preflight.proof.core import WARN, Context, Unverified, run  # noqa: E402
from jlc_hardware_preflight.proof.loaders.bomcpl import load_bom, load_cpl  # noqa: E402
from fixtures import synth_design as sd  # noqa: E402

RULES = [f"A00{i}" for i in range(1, 10)]


def stub_board(design, paste_for=("U1", "R1", "C1", "C2", "J1"), sides=("F", "B")):
    """Outline 30 x 20 mm and paste openings on the pads of the given parts."""
    paste = {}
    for key, side in (("F", "top"), ("B", "bottom")):
        if key in sides:
            pads = [box(p["x"] - .2, p["y"] - .2, p["x"] + .2, p["y"] + .2) for c in design["components"]
                    if c["side"] == side and c["ref"] in paste_for for p in c["pads"]]
            paste[key] = SimpleNamespace(geom=unary_union(pads) if pads else MultiPolygon())
    return SimpleNamespace(outline=box(0, 0, 30, 20), paste=paste, holes=[])


class Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.design = sd.good_design()
        self.assembly = {"dnp": ["TP1"], "sides": "both"}
        self.order = {"fab": "test", "assembly": "standard"}

    def results(self, bom=None, cpl=None, board=True, inputs=None):
        found = sd.write_project(self.dir, self.design, bom, cpl)
        ctx = Context(self.dir, {"inputs": found if inputs is None else inputs, "order": self.order,
                                 "assembly": self.assembly, "profile_file": str(ROOT / "tests/profile_asm.toml")})
        if board:
            ctx.__dict__["board"] = stub_board(self.design) if board is True else board
        return {r.id: r for r in run(ctx, RULES)}

    def assertOnly(self, results, rule_id, outcome="fail"):
        self.assertEqual({k: r.outcome for k, r in results.items()},
                         {k: outcome if k == rule_id else "pass" for k in RULES},
                         [f.message for r in results.values() for f in r.findings])
        return results[rule_id]


class TestRules(Case):
    def test_good(self):
        res = self.results()
        self.assertEqual({r.outcome for r in res.values()}, {"pass"})
        self.assertEqual([f for r in res.values() for f in r.findings], [])

    def test_not_applicable_without_assembly(self):
        self.order["assembly"] = "none"
        self.assertEqual({r.outcome for r in self.results(inputs={}).values()}, {"n/a"})

    def test_assembly_option_missing(self):
        del self.order["assembly"]
        self.assertEqual({r.outcome for r in self.results().values()}, {"unverified"})

    def test_missing_inputs_are_unverified(self):
        self.assertEqual({r.outcome for r in self.results(inputs={}, board=False).values()}, {"unverified"})

    def test_a001_duplicate_in_two_bom_lines(self):
        r = self.assertOnly(self.results(bom=sd.bom_csv(self.design) + "10k,R1,R0402,C1002\n"), "A001")
        self.assertEqual(r.findings[0].ref, "R1")

    def test_a001_duplicate_cpl_row(self):
        self.assertOnly(self.results(cpl=sd.cpl_csv(self.design) + "R1,8mm,10mm,Top,0\n"), "A001")

    def test_a001_bad_cpl_row(self):
        self.assertOnly(self.results(cpl=sd.cpl_csv(self.design) + "R7,oops,10mm,Top,0\n"), "A001")

    def test_a002(self):
        cpl = "".join(x for x in sd.cpl_csv(self.design).splitlines(True) if not x.startswith("R1,"))
        self.assertEqual(self.assertOnly(self.results(cpl=cpl), "A002").findings[0].ref, "R1")

    def test_a003_undeclared(self):
        self.assembly["dnp"] = []
        self.assertEqual(self.assertOnly(self.results(), "A003").findings[0].ref, "TP1")

    def test_a003_dnp_still_in_bom(self):
        self.assembly["dnp"] = ["TP1", "R1"]
        board = stub_board(self.design, ("U1", "C1", "C2", "J1"))
        self.assertIn("still orders", self.assertOnly(self.results(board=board), "A003").findings[0].message)

    def test_a003_unknown_ref_warns(self):
        self.assembly["consigned"] = ["U99"]
        self.assertEqual(self.results()["A003"].findings[0].severity, WARN)

    def test_a004(self):
        bom = sd.bom_csv(self.design).replace("C1005", "")
        self.assertEqual(self.assertOnly(self.results(bom=bom), "A004").findings[0].ref, "J1")
        self.assembly["consigned"] = ["J1"]
        self.assertEqual(self.results(bom=bom)["A004"].outcome, "pass")

    def test_a005_outside(self):
        for p in sd.part(self.design, "R1")["pads"]:
            p["x"] -= 10
        sd.part(self.design, "R1")["x"] = -2
        self.assertAlmostEqual(self.assertOnly(self.results(), "A005").findings[0].measured, -2)

    def test_a005_near_edge_warns(self):
        c = sd.part(self.design, "R1")
        for p in c["pads"]:
            p["x"] -= 7.5
        c["x"] = 0.5
        r = self.results()["A005"]
        self.assertEqual((r.outcome, r.findings[0].severity), ("pass", WARN))

    def test_a006_gerber(self):
        board = stub_board(self.design, ("U1", "TP1"))
        self.assertEqual(self.assertOnly(self.results(board=board), "A006").findings[0].ref, "TP1")
        self.assembly["paste_ok"] = ["TP1"]
        self.assertEqual(self.results(board=board)["A006"].outcome, "pass")

    def test_a006_falls_back_to_design(self):
        board = stub_board(self.design, sides=())
        self.assertEqual(self.results(board=board)["A006"].outcome, "pass")
        sd.part(self.design, "TP1")["pads"][0]["has_paste"] = True
        self.assertOnly(self.results(board=board), "A006")
        sd.part(self.design, "TP1")["pads"][0]["has_paste"] = None
        self.assertOnly(self.results(board=board), "A006", "unverified")

    def test_a007(self):
        good = sd.cpl_csv(self.design)
        for old, new, word in (("R1,8.0000mm", "R1,8.2000mm", "position"), ("Top,90", "Top,270", "rotation"),
                               ("R1,8.0000mm,10.0000mm,Top", "R1,8.0000mm,10.0000mm,Bottom", "side")):
            self.assertIn(old, good)
            r = self.assertOnly(self.results(cpl=good.replace(old, new, 1)), "A007")
            self.assertIn(word, r.findings[0].message)

    def test_a007_first_pad(self):
        rows = sd.cpl_csv(self.design).splitlines()
        cpl = "\n".join([rows[0] + ",Pad X,Pad Y"] + [r + (",7.5mm,10mm" if r.startswith("R1,") else ",,")
                                                     for r in rows[1:]])
        self.assertEqual(self.results(cpl=cpl)["A007"].outcome, "pass")
        self.assertOnly(self.results(cpl=cpl.replace("7.5mm", "7.8mm")), "A007")

    def test_a008(self):
        self.assembly["sides"] = "top"
        self.assertEqual(self.assertOnly(self.results(), "A008").findings[0].ref, "C2")
        del self.assembly["sides"]
        self.assertOnly(self.results(), "A008", "unverified")

    def test_a009(self):
        sd.part(self.design, "R1")["footprint"] = "R01005"
        self.assertEqual(self.assertOnly(self.results(), "A009").findings[0].ref, "R1")
        self.order["assembly"] = "economic"  # the test profile marks this combination as surcharge
        self.assertEqual(self.results()["A009"].findings[0].severity, WARN)

    def test_a009_kicad_metric_name(self):
        sd.part(self.design, "R1")["footprint"] = "R_0603_1608Metric"
        self.assertEqual(self.results()["A009"].outcome, "pass")
        sd.part(self.design, "R1")["footprint"] = "R_01005_0402Metric"
        self.assertEqual(self.results()["A009"].outcome, "fail")


class TestLoaders(Case):
    def write(self, name, text, encoding="utf-8"):
        p = self.dir / name
        p.write_bytes(text.encode(encoding))
        return p

    def test_easyeda_bom(self):
        text = ('No.\tQuantity\tComment\tDesignator\tFootprint\tValue\tManufacturer Part\tManufacturer\tSupplier Part\t'
                'Supplier\tAdd into BOM\r\n'
                '1\t2\t1uF\tC1,C2\tC0402\t1uF\tABC\t村田\tC123\tLCSC\tyes\r\n'
                '2\t1\t"5.1k, 1%"\tR1\tR0402\t\tXYZ\t\t\t\tyes\r\n')
        for enc in ("utf-16", "utf-16-le", "utf-8", "gb18030"):
            bom = load_bom(self.write("b.csv", text, enc))
            self.assertEqual([x.designators for x in bom.lines], [["C1", "C2"], ["R1"]], enc)
            line = bom.by_ref["C2"]
            self.assertEqual((line.supplier_part, line.mpn, line.supplier, line.raw["Manufacturer"]),
                             ("C123", "ABC", "LCSC", "村田"))
            self.assertEqual((bom.lines[1].comment, bom.problems, bom.duplicates), ("5.1k, 1%", [], []))

    def test_easyeda_cpl(self):
        text = ('Designator\tDevice\tFootprint\tMid X\tMid Y\tRef X\tRef Y\tPad X\tPad Y\tPins\tLayer\tRotation\tSMD\r\n'
                '"U1"\t"D"\t"QFN"\t"12.34mm"\t"-7.65mm"\t"12.34mm"\t"-7.65mm"\t"14.9mm"\t"-7mm"\t"2"\t"T"\t"180"\t"Yes"\r\n'
                '"H1"\t"D"\t"HDR"\t"100mil"\t"0mil"\t""\t""\t""\t""\t"2"\t"B"\t"22.5"\t"No"\r\n')
        cpl = load_cpl(self.write("c.csv", text, "utf-16"))
        u, h = cpl.parts["U1"], cpl.parts["H1"]
        self.assertEqual((u.x, u.y, u.layer, u.rotation, u.smd, u.pad1, u.footprint),
                         (12.34, -7.65, "top", 180, True, (14.9, -7), "QFN"))
        self.assertAlmostEqual(h.x, 2.54)
        self.assertEqual((h.layer, h.rotation, h.smd, h.pad1), ("bottom", 22.5, False, None))

    def test_jlc_upload_format(self):
        bom = load_bom(self.write("b.csv", 'Comment,Designator,Footprint,LCSC Part #\n10k,"R1,R2",R0402,C25744\n'))
        self.assertEqual((bom.lines[0].designators, bom.lines[0].supplier_part), (["R1", "R2"], "C25744"))
        cpl = load_cpl(self.write("c.csv", "\ufeffDesignator,Mid X,Mid Y,Layer,Rotation\nR1,1.5,-2,Top,90\nR2,1,2,Bottom,0\n"))
        self.assertEqual([(p.x, p.y, p.layer) for p in cpl.parts.values()], [(1.5, -2, "top"), (1, 2, "bottom")])

    def test_quantity_mismatch_is_a_problem(self):
        bom = load_bom(self.write("b.csv", 'Quantity,Designator\n3,"R1,R2"\n'))
        self.assertEqual(len(bom.problems), 1)

    def test_unreadable(self):
        for name, text, word in (("b.xlsx", "x", "CSV"), ("b.csv", "a,b\n1,2\n", "designator"), ("b.csv", "", "")):
            with self.assertRaises(Unverified) as e:
                load_bom(self.write(name, text))
            self.assertIn(word, e.exception.need)
        with self.assertRaises(Unverified):
            load_cpl(self.write("c.csv", "Designator,Mid X\nR1,1\n"))

    def test_real_bom(self):
        path = os.environ.get("PREFLIGHT_REAL_BOM")
        if not path:
            self.skipTest("PREFLIGHT_REAL_BOM not set")
        bom = load_bom(path)
        self.assertEqual((bom.problems, bom.duplicates), ([], []))
        self.assertGreater(len(bom.by_ref), len(bom.lines))

    def test_real_cpl(self):
        path = os.environ.get("PREFLIGHT_REAL_CPL")
        if not path:
            self.skipTest("PREFLIGHT_REAL_CPL not set")
        cpl = load_cpl(path)
        self.assertEqual((cpl.problems, cpl.duplicates), ([], []))
        self.assertTrue(all(p.pad1 for p in cpl.parts.values()))


if __name__ == "__main__":
    unittest.main()
