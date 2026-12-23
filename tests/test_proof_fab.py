"""Run from the repository root: python3 -m unittest discover -s tests"""
import math
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import jlc_hardware_preflight.proof.rules.fab as fab  # noqa: E402
from jlc_hardware_preflight.proof.core import ERROR, INFO, RULES, WARN, Context, NotApplicable, Unverified  # noqa: E402
from jlc_hardware_preflight.proof.loaders.gerber import GerberError, load_board, parse_excellon, parse_gerber  # noqa: E402
from fixtures import synth  # noqa: E402

F_RULES = [f"F{i:03d}" for i in range(1, 15)]
PROFILE = str(ROOT / "tests" / "profile_test.toml")


class TempDir(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def context(self, board, extra_caps="", drop=(), **kw) -> Context:
        """Write the board and return a Context for it. `extra_caps` goes before the test profile (first match wins)."""
        package = synth.write(board, self.dir / "gerber", **kw)
        for name in drop:
            (package / name).unlink()
        base = Path(PROFILE).read_text()
        (self.dir / "profile.toml").write_text(extra_caps + "\n" + base.replace("[meta]\nname = \"test profile\"\n", ""))
        return Context(self.dir, {"order": board.order, "inputs": {"gerber": "gerber"}, "profile_file": "profile.toml"})


def findings(ctx, rule_id, severity=ERROR):
    return [f for f in RULES[rule_id].func(ctx) or [] if f.severity == severity]


def failing(ctx) -> dict:
    return {r: f for r in F_RULES if (f := findings(ctx, r))}


class TestBoards(TempDir):
    def test_all_rules_registered(self):
        self.assertEqual([r for r in sorted(RULES) if r.startswith("F")], F_RULES)

    def test_good_boards_pass(self):
        for layers in (2, 4):
            for naming, unit in (("easyeda", "mm"), ("kicad", "mm"), ("kicad", "inch")):
                with self.subTest(layers=layers, naming=naming, unit=unit), tempfile.TemporaryDirectory() as d:
                    self.dir = Path(d)
                    ctx = self.context(synth.good_board(layers), naming=naming, unit=unit)
                    for r in F_RULES:
                        self.assertEqual([f.message for f in RULES[r].func(ctx) or []], [], r)

    def test_each_mutant_fails_only_its_rule(self):
        self.assertEqual(sorted(synth.mutants), F_RULES)
        for layers in (2, 4):
            for rule_id, mutate in synth.mutants.items():
                with self.subTest(rule=rule_id, layers=layers), tempfile.TemporaryDirectory() as d:
                    self.dir = Path(d)
                    board = synth.good_board(layers)
                    mutate(board)
                    ctx = self.context(board)
                    if rule_id in synth.WARN_ONLY:
                        self.assertEqual(failing(ctx), {})
                        self.assertEqual(len(findings(ctx, rule_id, WARN)), 1)
                    else:
                        self.assertEqual(list(failing(ctx)), [rule_id])


class TestRules(TempDir):
    """Details that the one-mutant-per-rule test does not cover."""

    def one(self, ctx, rule_id, severity=ERROR):
        found = findings(ctx, rule_id, severity)
        self.assertEqual(len(found), 1, [f.message for f in found])
        return found[0]

    def test_measured_values_and_locations(self):
        b = synth.good_board()
        synth.mutants["F004"](b)
        f = self.one(self.context(b), "F004")
        self.assertAlmostEqual(f.measured, 0.07, delta=0.001)
        self.assertEqual((f.layer, f.limit), ("F.Cu", 0.1))
        self.assertAlmostEqual(f.y, 15.135, delta=0.01)

        b = synth.good_board()
        synth.mutants["F008"](b)
        self.assertAlmostEqual(self.one(self.context(b), "F008").measured, 0.1, delta=0.001)

        b = synth.good_board()
        synth.mutants["F007"](b)
        self.assertAlmostEqual(self.one(self.context(b), "F007").measured, 0.15, delta=0.001)

        b = synth.good_board()
        synth.mutants["F010"](b)
        self.assertAlmostEqual(self.one(self.context(b), "F010").measured, 0.6, delta=0.02)

    def test_values_exactly_at_the_limit_pass(self):
        b = synth.good_board()
        b.add_track("F.Cu", 0.1, (20, 15), (24, 15))
        b.add_track("F.Cu", 0.1, (20, 15.2), (24, 15.2))  # width 0.1, gap 0.1
        b.add_via(16, 15, pad=0.45, drill=0.25)  # ring 0.1, pad 0.45
        b.add_via(16.45, 15, pad=0.45, drill=0.25)  # wall 0.2
        self.assertEqual(failing(self.context(b)), {})

    def test_outline_missing_or_open(self):
        ctx = self.context(synth.good_board(), drop=["Gerber_BoardOutlineLayer.GKO"])
        self.assertIn("outline", self.one(ctx, "F001").message)
        with self.assertRaises(Unverified):
            RULES["F008"].func(ctx)
        b = synth.good_board()
        b.outline[0] = b.outline[0][:-1]
        self.assertIn("open", self.one(self.context(b), "F001").message)

    def test_missing_order_option_and_capability_are_unverified(self):
        b = synth.good_board()
        del b.order["via_process"]
        with self.assertRaises(Unverified):
            RULES["F009"].func(self.context(b))
        cap = '[[cap]]\nkey = "trace.min_width_outer_mm"\nvalue = 0.1\nsource = "test"\nwhen = {outer_cu_oz = 2}\n'
        ctx = self.context(synth.good_board(), cap)
        ctx.profile["cap"] = [c for c in ctx.profile["cap"] if c["key"] != "trace.min_width_outer_mm" or c.get("when")]
        with self.assertRaises(Unverified):
            RULES["F003"].func(ctx)

    def test_missing_paste_and_mask(self):
        ctx = self.context(synth.good_board(), drop=["Gerber_BottomPasteMaskLayer.GBP", "Gerber_TopSolderMaskLayer.GTS"])
        for r in ("F009", "F011", "F012", "F013"):
            with self.subTest(r), self.assertRaises(Unverified):
                RULES[r].func(ctx)

    def test_paste_not_applicable_without_assembly(self):
        b = synth.good_board()
        b.order["assembly"] = "none"
        ctx = self.context(b, drop=["Gerber_TopPasteMaskLayer.GTP", "Gerber_BottomPasteMaskLayer.GBP"])
        with self.assertRaises(NotApplicable):
            RULES["F013"].func(ctx)

    def test_thin_strokes_inside_wide_copper_are_not_thin_traces(self):
        b = synth.good_board()
        for i in range(10):  # a 0.5 mm wide bar painted with a 0.06 mm pen
            b.add_track("F.Cu", 0.06, (20, 15 + 0.05 * i), (24, 15 + 0.05 * i))
        self.assertEqual(failing(self.context(b)), {})

    def test_surcharge_is_a_warning(self):
        cap = '[[cap]]\nkey = "via.min_drill_mm"\nvalue = 0.2\nsurcharge = true\nnote = "small via option"\nsource = "test"\n'
        ctx = self.context(synth.good_board(), cap)
        self.assertEqual(findings(ctx, "F005"), [])
        self.assertIn("small via option", self.one(ctx, "F005", WARN).message)

    def test_missing_pad_on_one_side(self):
        b = synth.good_board()
        b.add_hole(20, 5, 1.0, plated=True, pad=0.001)
        self.assertEqual({f.layer for f in findings(self.context(b), "F006")}, {"F.Cu", "B.Cu"})

    def test_hole_near_and_across_the_edge(self):
        b = synth.good_board()
        b.add_hole(20, 0.9, 1.5)  # wall 0.15 from the edge
        b.add_hole(0, 15, 1.0)
        found = findings(self.context(b), "F008")
        self.assertEqual(len(found), 2)
        self.assertAlmostEqual(found[1].measured, 0.15, delta=0.001)

    def test_via_in_pad_with_pofv(self):
        b = synth.good_board()
        synth.mutants["F009"](b)
        b.order["via_process"] = "pofv"
        self.assertEqual(failing(self.context(b)), {})
        b.add_via(14, 10, pad=0.85, drill=0.6)  # too large to fill
        self.assertEqual(list(failing(self.context(b))), ["F009"])
        b.order["via_process"] = "tentd"  # a typo must not be read as "not allowed" or "allowed"
        with self.assertRaises(Unverified):
            RULES["F009"].func(self.context(b))

    def test_component_hole_with_paste_is_a_warning(self):
        b = synth.good_board()
        b.add_pad(24, 5, 1.7, 1.7, shape="O")
        ctx = self.context(b)
        self.assertEqual(findings(ctx, "F009"), [])
        self.assertIn("pin-in-paste", self.one(ctx, "F009", WARN).message)

    def test_via_between_paste_windows_is_via_in_pad(self):
        b = synth.good_board()
        b.add_pad(20, 17, 3, 3, paste=False)
        for dx in (-0.8, 0.8):
            b.add_pad(20 + dx, 17, 1, 2.5, copper=False, mask=False)
        b.add_via(20, 17)
        ctx = self.context(b)
        self.assertEqual(list(failing(ctx)), ["F009"])
        self.assertIn("between its paste", self.one(ctx, "F009").message)

    def test_sharp_inside_corner_is_a_warning(self):
        b = synth.good_board()
        b.outline[1] = synth.rounded_rect(28, 20, 36, 23, 0)
        ctx = self.context(b)
        self.assertEqual(findings(ctx, "F010"), [])
        self.assertIn("4 inside corners", self.one(ctx, "F010", WARN).message)

    def test_paste_overprint_is_a_warning_but_paste_on_mask_fails(self):
        b = synth.good_board()
        b.add_pad(20, 17, 0.30, 0.30, copper=False, mask=False)
        b.add_pad(20, 17, 0.24, 0.24, paste=False)
        ctx = self.context(b)
        self.assertEqual(findings(ctx, "F013"), [])
        self.assertEqual(len(findings(ctx, "F013", WARN)), 1)
        b.add_pad(20, 15, 0.8, 0.8, mask=False)
        self.assertIn("mask opening", self.one(self.context(b), "F013").message)

    def test_silk_on_pad_is_info(self):
        b = synth.good_board()
        b.silk.append(("F", 0.2, [(7, 10), (9, 10)]))
        self.assertEqual(len(findings(self.context(b), "F012", INFO)), 1)

    def test_long_lists_are_capped_but_counted(self):
        b = synth.good_board()
        for i in range(25):
            b.add_hole(3 + i, 28, 0.6)
            b.add_hole(3.7 + i, 28, 0.6)
        found = findings(self.context(b), "F007")
        self.assertEqual(len(found), fab.MAX_LOCATIONS + 1)
        self.assertIn("further", found[-1].message)

    def test_unmarked_vias_are_unverified_not_failed(self):
        """KiCad without X2 attributes: a 0.25 mm hole may be a via (fine) or a component hole (too small)."""
        ctx = self.context(synth.good_board(), naming="kicad")
        drill = self.dir / "gerber" / "synth-PTH.drl"
        drill.write_text("\n".join(ln for ln in drill.read_text().splitlines() if "AperFunction" not in ln))
        self.assertFalse(ctx.board.vias_separated)
        for r in ("F005", "F006"):
            with self.subTest(r), self.assertRaises(Unverified):
                RULES[r].func(ctx)

    def test_deterministic(self):
        def run():
            b = synth.good_board(4)
            for m in synth.mutants.values():
                m(b)
            b.outline[0] = synth.rounded_rect(0, 0, 40, 30, 2)
            ctx = self.context(b)
            return [f for r in F_RULES for f in RULES[r].func(ctx) or []]
        self.assertEqual(run(), run())


def gerber(body: str, head="%FSLAX24Y24*%%MOMM*%G75*", tail="M02*"):
    return parse_gerber(head + body + tail)


class TestGerber(unittest.TestCase):
    def test_inch_equals_mm(self):
        mm = parse_gerber("%FSLAX35Y35*%%MOMM*%%ADD10R,2.54X1.27*%D10*X254000Y508000D03*M02*").geom
        inch = parse_gerber("%FSLAX25Y25*%%MOIN*%%ADD10R,0.1X0.05*%D10*X10000Y20000D03*M02*").geom
        self.assertLess(mm.symmetric_difference(inch).area, 1e-9)
        self.assertAlmostEqual(mm.centroid.x, 2.54)

    def test_trailing_zero_omission(self):
        g = parse_gerber("%FSTAX24Y24*%%MOMM*%%ADD10C,1*%D10*X015Y02D03*M02*")
        self.assertEqual((g.flashes[0].x, g.flashes[0].y), (1.5, 2.0))

    def test_arcs(self):
        circle = gerber("%ADD10C,0.2*%D10*X10000Y0D02*G03X10000Y0I-10000J0D01*").tracks[0].geom
        self.assertAlmostEqual(circle.length, math.tau, delta=0.002)
        quarter = "G36*X0Y0D02*G01X10000Y0D01*G03X0Y10000I-10000J0D01*G01X0Y0D01*G37*"
        self.assertAlmostEqual(gerber(quarter).geom.area, math.pi / 4, delta=0.001)
        three_quarters = "G36*X0Y0D02*G01X10000Y0D01*G02X0Y10000I-10000J0D01*G01X0Y0D01*G37*"
        self.assertAlmostEqual(gerber(three_quarters).geom.area, 3 * math.pi / 4, delta=0.002)
        single = quarter.replace("I-10000J0", "I10000J0")
        self.assertAlmostEqual(gerber(single, "%FSLAX24Y24*%%MOMM*%G74*").geom.area, math.pi / 4, delta=0.001)

    def test_clear_polarity_follows_file_order(self):
        body = ("%ADD10R,4X4*%%ADD11C,2*%%ADD12C,1*%D10*X0Y0D03*%LPC*%D11*X0Y0D03*%LPD*%D12*X0Y0D03*")
        layer = gerber(body)
        self.assertAlmostEqual(layer.geom.area, 16 - math.pi + math.pi / 4, delta=0.01)
        self.assertEqual((len(layer.flashes), len(layer.parts)), (2, 2))

    def test_region_with_cut_in(self):
        body = ("G36*X0Y0D02*G01X40000Y0D01*X40000Y40000D01*X0Y40000D01*X0Y10000D01*X10000Y10000D01*"
                "X10000Y30000D01*X30000Y30000D01*X30000Y10000D01*X10000Y10000D01*X0Y10000D01*X0Y0D01*G37*")
        self.assertAlmostEqual(gerber(body).geom.area, 12)

    def test_standard_apertures(self):
        area = lambda ap: gerber(f"%ADD10{ap}*%D10*X0Y0D03*").geom.area  # noqa: E731
        self.assertAlmostEqual(area("O,3X1"), 2 + math.pi / 4, delta=0.002)
        self.assertAlmostEqual(area("O,1X1"), math.pi / 4, delta=0.002)
        self.assertAlmostEqual(area("P,2X4"), 2)
        self.assertAlmostEqual(area("C,2X1"), math.pi * 0.75, delta=0.004)

    def test_macros(self):
        def area(macro, params=""):
            return gerber(f"%AMM1*{macro}*%%ADD10M1{params}*%D10*X10000Y0D03*").geom.area
        self.assertAlmostEqual(area("21,1,$1,$2,0,0,$3", ",2X1X30"), 2)
        self.assertAlmostEqual(area("4,1,3,0,0,1,0,0,1,0,0,0"), 0.5)
        self.assertAlmostEqual(area("20,1,0.5,0,0,2,0,45"), 1)
        self.assertAlmostEqual(area("5,1,4,0,0,2,0"), 2)
        self.assertAlmostEqual(area("0 a comment*$3=$1x0.5*1,1,$1,0,0*1,0,$3,0,0", ",2"), math.pi * 0.75, delta=0.004)
        # RoundRect as exported by EasyEDA / KiCad: outline plus four corner circles and edges
        round_rect = ("1,1,$1,$2,$3*1,1,$1,$4,$5*1,1,$1,0-$2,0-$3*1,1,$1,0-$4,0-$5*20,1,$1,$2,$3,$4,$5,0*"
                      "20,1,$1,$4,$5,0-$2,0-$3,0*20,1,$1,0-$2,0-$3,0-$4,0-$5,0*20,1,$1,0-$4,0-$5,$2,$3,0*"
                      "4,1,4,$2,$3,$4,$5,0-$2,0-$3,0-$4,0-$5,$2,$3,0")
        self.assertAlmostEqual(area(round_rect, ",0.2X0.9X0.4X0.9X-0.4"), 2 - 0.04 + math.pi * 0.01, delta=0.001)

    def test_macro_scales_with_inch(self):
        g = parse_gerber("%FSLAX24Y24*%%MOIN*%%AMR*21,1,$1,$2,0,0,90*%%ADD10R,1X2*%D10*X0Y0D03*M02*")
        self.assertEqual([round(v, 3) for v in g.geom.bounds], [-12.7, -25.4, 12.7, 25.4])
        g = parse_gerber("%FSLAX24Y24*%%MOIN*%%AMQQ*21,1,$1,$2,0,0,90*%%ADD10QQ,1X2*%D10*X0Y0D03*M02*")
        self.assertEqual([round(v, 3) for v in g.geom.bounds], [-25.4, -12.7, 25.4, 12.7])

    def test_rectangular_pen_and_zero_length_draw(self):
        g = gerber("%ADD10R,1X0.5*%D10*X0Y0D02*X20000Y0D01*")
        self.assertAlmostEqual(g.geom.area, 1.5)
        self.assertAlmostEqual(g.tracks[0].width_mm, 0.5)
        dot = gerber("%ADD10C,1*%D10*X0Y0D02*X0Y0D01*")
        self.assertAlmostEqual(dot.geom.area, math.pi / 4, delta=0.002)

    def test_unknown_constructs_raise(self):
        ap = "%ADD10C,1*%D10*"
        for name, body, kw in (
                ("step and repeat", "%SRX2Y1I5J0*%", {}), ("negative image", "%IPNEG*%", {}),
                ("moire", "%AMX*6,0,0,1,1,1,1,1,1,0*%%ADD10X*%", {}), ("unknown aperture", "%ADD10NOPE,1*%", {}),
                ("undefined tool", "D99*", {}), ("garbage", ap + "HELLO*", {}), ("unknown G", "G12*", {}),
                ("block aperture", "%ABD12*%", {}), ("no end of file", ap, {"tail": ""}),
                ("open region", "G36*X0Y0D02*X10000Y0D01*X10000Y10000D01*G37*", {}),
                ("scaling", "%LS2*%", {}), ("incremental", "", {"head": "%FSLIX24Y24*%%MOMM*%"})):
            with self.subTest(name), self.assertRaises(GerberError):
                gerber(body, **kw)


class TestExcellon(unittest.TestCase):
    def holes(self, header, body, **kw):
        return parse_excellon(f"M48\n{header}\n%\nG90\nT1\n{body}\nM30\n", **kw)[0]

    def test_number_formats(self):
        for header, body in (("METRIC,LZ,000.000\nT1C1.0", "X0015Y002"), ("METRIC,TZ,000.000\nT1C1.0", "X1500Y2000"),
                             ("METRIC\nT1C1.0", "X1.5Y2.0"), ("METRIC,TZ\nT1F00S00C1.0", "X1500Y2000")):
            with self.subTest(header):
                h, = self.holes(header, body)
                self.assertEqual((h.x, h.y, h.d), (1.5, 2.0, 1.0))
        for header, body in (("INCH,TZ\nT1C0.1", "X10000Y5000"), ("INCH,LZ\nT1C0.1", "X01Y005"),
                             ("INCH\nT1C0.1", "X1.0Y.5")):
            with self.subTest(header):
                h, = self.holes(header, body)
                self.assertAlmostEqual(h.x, 25.4)
                self.assertAlmostEqual(h.y, 12.7)
                self.assertAlmostEqual(h.d, 2.54)

    def test_modal_coordinates_and_slots(self):
        h = self.holes("METRIC\nT1C0.6", "X1.0Y2.0\nY3.0\nX4.0Y4.0G85X6.0Y4.0")
        self.assertEqual([(i.x, i.y, i.slot_end) for i in h], [(1, 2, None), (1, 3, None), (4, 4, (6, 4))])

    def test_routed_slot(self):
        h = self.holes("METRIC\nT1C1.0", "G00X1.0Y1.0\nM15\nG01X5.0Y1.0\nG01X5.0Y3.0\nM16\nG05\nX9.0Y9.0")
        self.assertEqual([i.slot_end for i in h], [(5, 1), (5, 3), None])
        self.assertEqual(h[0].route, h[1].route)

    def test_unsupported_raises(self):
        for name, header, body in (("no zero format", "METRIC\nT1C1.0", "X15Y20"), ("repeat", "METRIC\nT1C1.0", "R5X1.0"),
                                   ("arc route", "METRIC\nT1C1.0", "G00X1.0Y1.0\nM15\nG03X2.0Y2.0A1.0"),
                                   ("undefined tool", "METRIC\nT2C1.0", "X1.0Y1.0")):
            with self.subTest(name), self.assertRaises(GerberError):
                self.holes(header, body)
        with self.assertRaises(GerberError):
            parse_excellon("M48\nMETRIC\nT1C1.0\n%\nT1\nX1.0Y1.0\n")  # truncated


class TestPackage(TempDir):
    def test_kicad_inch_equals_easyeda_mm(self):
        spec = synth.good_board(4)
        a = load_board(synth.write(spec, self.dir / "a.zip"))
        b = load_board(synth.write(spec, self.dir / "b", naming="kicad", unit="inch"))
        self.assertEqual([la.name for la in a.copper], ["F.Cu", "In1.Cu", "In2.Cu", "B.Cu"])
        self.assertEqual([la.name for la in a.copper], [la.name for la in b.copper])
        for la, lb in zip(a.copper + [a.mask["F"], a.paste["B"]], b.copper + [b.mask["F"], b.paste["B"]]):
            self.assertLess(la.geom.symmetric_difference(lb.geom).area, 0.02, la.name)
        self.assertLess(a.outline.symmetric_difference(b.outline).area, 0.02)
        self.assertEqual([h.kind for h in a.holes], [h.kind for h in b.holes])
        self.assertEqual(len(a.holes), 8)  # vias are listed twice in the EasyEDA package
        self.assertEqual(b.ignored, ["synth-job.gbrjob"])
        self.assertTrue(a.vias_separated and b.vias_separated)
        self.assertEqual(len(a.outline.interiors), 1)

    def test_protel_names_and_readme(self):
        content = synth.files(synth.good_board())
        ext = {n.rsplit(".", 1)[1]: t for n, t in content.items() if n.startswith("Gerber")}
        for e, text in ext.items():
            (self.dir / f"board.{'GM1' if e == 'GKO' else e}").write_text(text)
        (self.dir / "board.TXT").write_text(content["Drill_PTH_Through.DRL"].replace(";TYPE=PLATED\n", ""))
        (self.dir / "readme.txt").write_text("order notes")
        b = load_board(self.dir)
        self.assertEqual([la.name for la in b.copper], ["F.Cu", "B.Cu"])
        self.assertAlmostEqual(b.outline.bounds[2], 40)
        self.assertEqual(b.ignored, ["readme.txt"])
        self.assertFalse(b.vias_separated)
        self.assertIn("plated", b.notes[0])

    def test_shuffled_outline_segments(self):
        seg = ["X0Y0D02*X100000Y0D01*", "X100000Y50000D02*X100000Y0D01*", "X0Y50000D02*X100000Y50000D01*",
               "X0Y50000D02*X0Y0D01*", "X60000Y20000D02*G03X60000Y20000I-10000J0D01*G01*"]
        content = synth.files(synth.good_board())
        head = "%FSLAX24Y24*%%MOMM*%G75*%ADD10C,0.1*%D10*G01*"
        content["Gerber_BoardOutlineLayer.GKO"] = head + "".join(seg) + "M02*"
        for n, t in content.items():
            (self.dir / n).write_text(t)
        self.assertAlmostEqual(load_board(self.dir).outline.area, 50 - math.pi, delta=0.01)
        for extra in ("X20000Y0D02*X20000Y20000D01*", "X200000Y0D02*G03X200000Y0I-10000J0D01*"):  # branch, 2nd board
            (self.dir / "Gerber_BoardOutlineLayer.GKO").write_text(head + "".join(seg) + extra + "M02*")
            with self.assertRaises(GerberError):
                load_board(self.dir).outline

    def test_incomplete_packages_raise(self):
        for drop in ("Drill", "Gerber_TopLayer Gerber_BottomLayer"):
            with self.subTest(drop), tempfile.TemporaryDirectory() as d:
                for n, t in synth.files(synth.good_board()).items():
                    if not n.startswith(tuple(drop.split())):
                        (Path(d) / n).write_text(t)
                with self.assertRaises(Unverified):
                    load_board(d)

    def test_blind_vias_raise(self):
        content = synth.files(synth.good_board(4), naming="kicad")
        content["synth-PTH.drl"] = content["synth-PTH.drl"].replace("Plated,1,4", "Plated,1,2")
        for n, t in content.items():
            (self.dir / n).write_text(t)
        with self.assertRaises(GerberError):
            load_board(self.dir)


@unittest.skipUnless(os.environ.get("PREFLIGHT_REAL_GERBER"), "set PREFLIGHT_REAL_GERBER to a Gerber zip to run")
class TestRealBoard(unittest.TestCase):
    def test_loads_and_every_rule_runs(self):
        path = Path(os.environ["PREFLIGHT_REAL_GERBER"]).expanduser().resolve()
        start = time.perf_counter()
        layers = len(load_board(path).copper)
        order = dict(layers=layers, thickness_mm=0.8, finish="ENIG", via_process="pofv", outer_cu_oz=1,
                     inner_cu_oz=0.5, assembly="standard")
        ctx = Context(path.parent, {"order": order, "inputs": {"gerber": path.name}, "profile_file": PROFILE})
        for r in F_RULES:
            RULES[r].func(ctx)
        self.assertLess(time.perf_counter() - start, 60)


if __name__ == "__main__":
    unittest.main()
