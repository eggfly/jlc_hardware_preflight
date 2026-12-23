import json
import os
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from jlc_hardware_preflight.proof.core import ERROR, WARN, Context, Unverified, run  # noqa: E402
from jlc_hardware_preflight.proof.loaders.bomcpl import load_cpl  # noqa: E402
from jlc_hardware_preflight.proof.loaders.design import load_design  # noqa: E402
from jlc_hardware_preflight.proof.rules.design import winding  # noqa: E402
from fixtures import synth_design as sd  # noqa: E402

RULES = ["D001", "D002", "D003", "P001", "P002", "P003", "P004"]
EVIDENCE = {"source": "datasheet p.5", "verified_by": "A. Human"}


class Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.design = sd.good_design()
        c = sd.part(self.design, "U1")
        (self.dir / "locked.json").write_text(json.dumps({"U1": {k: c[k] for k in ("x", "y", "rotation", "side")}}))
        self.cfg = {
            "order": {"assembly": "standard"},
            "policy": {"via_sizes": [[0.45, 0.2]], "min_trace_mm": 0.1143, "power_nets": {"VDD": 0.2},
                       "locked_refs": "locked.json",
                       "keepouts": [{"name": "battery", "side": "top", "copper": True,
                                     "polygon": [[1, 14], [6, 14], [6, 19], [1, 19]]}]},
        }

    def results(self):
        ctx = Context(self.dir, {"inputs": sd.write_project(self.dir, self.design), **self.cfg})
        return {r.id: r for r in run(ctx, RULES)}

    def assertOnly(self, rule_id, outcome="fail"):
        results = self.results()
        self.assertEqual({k: r.outcome for k, r in results.items()},
                         {k: outcome if k == rule_id else "pass" for k in RULES},
                         [f.message for r in results.values() for f in r.findings])
        return results[rule_id]

    def errors(self, rule_id):
        return [f for f in self.results()[rule_id].findings if f.severity == ERROR]


class TestD001(Case):
    def add(self, ref, pads, **kw):
        c = sd.component(ref, "FP", 24, 15, pads, **kw)
        for p in c["pads"]:
            p["net"] = "GND"
        self.design["components"].append(c)

    def loaded_winding(self, ref):
        sd.write_project(self.dir, self.design)
        return winding(load_design(self.dir / "board.design.json").components[ref])

    def test_good_board(self):
        self.assertEqual({r.outcome for r in self.results().values()}, {"pass"})

    def test_ccw_qfn_any_rotation(self):
        for rot in (0, 37, 90, 180, 270):
            self.design = sd.good_design()
            self.add("U2", sd.qfn(24, 4), rotation=rot)
            self.assertEqual(self.loaded_winding("U2"), "ccw")
            self.assertOnly("D001", "pass")

    def test_clockwise_connector(self):
        self.add("J2", sd.dual_row(24, 0.4, 2.4, "cw"), rotation=33)
        self.assertIn("clockwise", self.assertOnly("D001").findings[0].message)
        self.cfg["pinmap"] = [{"ref": "J2", "winding": "ccw", **EVIDENCE}]
        self.assertIn("MIRRORED", self.assertOnly("D001").findings[0].message)
        self.cfg["pinmap"] = [{"ref": "J2", "winding": "cw", **EVIDENCE}]
        self.assertOnly("D001", "pass")

    def test_ccw_connector_needs_pinmap(self):
        self.add("J2", sd.dual_row(24))
        self.assertIn("must be proven", self.assertOnly("D001").findings[0].message)
        self.cfg["pinmap"] = [{"ref": "J2", "winding": "ccw", **EVIDENCE}]
        self.assertOnly("D001", "pass")
        for key in EVIDENCE:
            self.cfg["pinmap"] = [{"ref": "J2", "winding": "ccw", **EVIDENCE, key: " "}]
            self.assertIn(key, self.assertOnly("D001").findings[0].message)

    def test_fixing_tabs_do_not_hide_the_winding(self):
        tabs = [("25", -1.2, 3.2, .6, .8), ("26", 1.2, 3.2, .6, .8), ("27", 1.2, -3.2, .6, .8), ("28", -1.2, -3.2, .6, .8)]
        self.add("J2", sd.dual_row(24, order="cw") + tabs)
        self.add("J3", sd.dual_row(24, order="ccw") + tabs)
        self.assertEqual((self.loaded_winding("J2"), self.loaded_winding("J3")), ("cw", "ccw"))

    def test_bottom_side_is_seen_from_the_bottom(self):
        for rot in (0, 90, 123):
            self.design = sd.good_design()
            self.add("U2", sd.dual_row(8), side="bottom", rotation=rot)
            self.assertEqual(self.loaded_winding("U2"), "ccw")
            self.assertOnly("D001", "pass")
        self.add("U3", sd.dual_row(8, order="cw"), side="bottom")
        self.assertEqual(self.assertOnly("D001").findings[0].ref, "U3")

    def test_zigzag_header(self):
        header = sd.dual_row(10, 2.54, 2.54, "zigzag")
        self.add("J2", header)
        self.assertEqual(self.loaded_winding("J2"), "zigzag")
        self.assertIn("zigzag", self.assertOnly("D001").findings[0].message)
        pm = {"ref": "J2", "winding": "zigzag", **EVIDENCE}
        self.cfg["pinmap"] = [pm]  # a mirrored zigzag is still a zigzag
        self.assertIn("anchors", self.assertOnly("D001").findings[0].message)
        anchors = {n: [x, y] for n, x, y, *_ in header if n in ("1", "2", "9")}
        pm["anchors"] = {n: [5 - y, x] for n, (x, y) in anchors.items()}  # turned and shifted
        self.assertOnly("D001", "pass")
        pm["anchors"] = {n: [-x, y] for n, (x, y) in anchors.items()}
        self.assertIn("MIRRORED", self.assertOnly("D001").findings[0].message)

    def test_anchor_distance(self):
        self.add("J2", sd.dual_row(8))
        a = {n: [x, y] for n, x, y, *_ in sd.dual_row(8) if n in ("1", "4", "5")}
        self.cfg["pinmap"] = [{"ref": "J2", "winding": "ccw", **EVIDENCE, "anchors": a}]
        self.assertOnly("D001", "pass")
        a["1"][1] += 0.3
        self.assertIn("differ", self.assertOnly("D001").findings[0].message)
        self.cfg["pinmap"][0]["anchor_tol_mm"] = 0.5
        self.assertOnly("D001", "pass")

    def test_same_direction_rows_are_not_a_ring(self):
        self.add("U2", [(str(i + 1), i % 3, -(i // 3) * 2, .3, .3) for i in range(6)])
        self.assertEqual(self.loaded_winding("U2"), "zigzag")

    def test_alphanumeric_connector(self):
        self.add("J2", [(r + str(i), i * .5, 0 if r == "A" else 1, .3, .3) for r in "AB" for i in range(1, 13)])
        self.assertEqual(self.loaded_winding("J2"), "other")
        self.assertOnly("D001")

    def test_ignored_parts(self):
        self.add("J2", sd.row(20))
        self.add("J3", sd.dual_row(4))
        self.assertIsNone(self.loaded_winding("J2"))
        self.assertOnly("D001", "pass")

    def test_exemption(self):
        self.add("J2", sd.dual_row(24, order="cw"))
        self.cfg["design"] = {"pinmap_exempt": [{"ref": "J2", "reason": "debug only", "by": "A. Human"}]}
        self.assertOnly("D001", "pass")
        self.cfg["design"] = {"pinmap_exempt": [{"ref": "J2"}]}
        self.assertOnly("D001")

    def test_pinmap_for_unknown_part(self):
        self.cfg["pinmap"] = [{"ref": "J77", "winding": "ccw", **EVIDENCE}]
        self.assertOnly("D001")


class TestOtherRules(Case):
    def test_d002_power(self):
        sd.part(self.design, "C1")["pads"][0]["net"] = "VBAT"
        self.assertEqual(self.assertOnly("D002").findings[0].ref, "VBAT")

    def test_d002_warnings_only(self):
        sd.part(self.design, "R1")["pads"][1]["net"] = ""
        r = self.results()["D002"]
        self.assertEqual((r.outcome, {f.severity for f in r.findings}), ("pass", {WARN}))
        self.assertIn("R1.2", r.findings[0].message)

    def test_d003(self):
        for ref in ("R1", ""):
            self.design = sd.good_design()
            sd.part(self.design, "TP1")["ref"] = ref
            self.assertOnly("D003")

    def test_p001(self):
        self.design["vias"].append({"x": 3, "y": 3, "pad_d": 0.5, "drill_d": 0.3, "net": "GND"})
        self.assertIn("1 vias are 0.5/0.3", self.assertOnly("P001").findings[0].message)

    def test_p002(self):
        self.design["tracks"][0]["width"] = 0.1
        self.assertIn("3.50 mm", self.assertOnly("P002").findings[0].message)
        self.design["tracks"][0]["width"] = 0.15
        self.design["tracks"][1]["width"] = 0.15
        self.assertEqual(self.assertOnly("P002").findings[0].ref, "VDD")
        self.design["tracks"][1]["width"] = 0.2
        self.cfg["policy"]["power_nets"] = {"VBTA": 0.2}
        self.assertIn("matches no net", self.assertOnly("P002").findings[0].message)

    def test_p003(self):
        c = sd.part(self.design, "U1")
        c["x"] += 0.02
        self.assertIn("moved", self.assertOnly("P003").findings[0].message)
        c["x"] -= 0.02
        c["rotation"] += 0.5
        self.assertOnly("P003")

    def test_p004(self):
        polygon = self.cfg["policy"]["keepouts"][0]
        polygon["polygon"] = [[6, 9.5], [8, 9.5], [8, 10.5], [6, 10.5]]
        self.assertEqual(self.assertOnly("P004").findings[0].ref, "R1")
        polygon["allow"] = ["R1"]
        self.assertOnly("P004", "pass")
        polygon["polygon"] = [[9, 9], [10, 9], [10, 11], [9, 11]]
        self.assertIn("track", self.assertOnly("P004").findings[0].message)
        polygon["side"] = "bottom"
        self.assertOnly("P004", "pass")

    def test_policy_absent(self):
        del self.cfg["policy"]
        self.assertEqual([self.results()[r].outcome for r in RULES[3:]], ["n/a"] * 4)

    def test_sections_not_exported(self):
        del self.design["vias"], self.design["tracks"]
        r = self.results()
        self.assertEqual([r[k].outcome for k in ("P001", "P002", "P004")], ["unverified"] * 3)


def epru(*docs) -> str:
    """Tiny EasyEDA Pro project text from [(docType, uuid, [(type, id, ticket, data | None)])]."""
    out = []
    for kind, uuid, records in docs:
        out.append(f'{json.dumps({"type": "DOCHEAD", "ticket": 1}, separators=(",", ":"))}||'
                   f'{json.dumps({"docType": kind, "uuid": uuid})}|')
        for type_, ident, ticket, data in records:
            out.append(f'{json.dumps({"type": type_, "ticket": ticket, "id": ident})}||'
                       f'{"" if data is None else json.dumps(data)}|')
    return "\n".join(out)


class TestLoader(Case):
    PAD = {"layerId": 1, "padAngle": 0, "hole": None, "plated": True, "topPasteExpansion": 0,
           "defaultPad": {"padType": "RECT", "width": 20, "height": 10}}

    def pcb(self, name, extra=()):
        comp = {"layerId": 1, "x": 1000, "y": -500, "angle": 90, "attrs": {}}
        return ("PCB", name, [
            ("META", "META", 1, {"title": name.upper()}), ("CANVAS", "CANVAS", 1, {"originX": 0, "originY": 0}),
            ("COMPONENT", "c1", 9, comp), ("COMPONENT", "c1", 2, {**comp, "x": 0}),
            ("COMPONENT", "c2", 3, {**comp, "layerId": 2, "angle": 270}), ("COMPONENT", "c3", 3, comp),
            ("COMPONENT", "c3", 4, None),
            *(("ATTR", f"{c}{k}", 3, {"parentId": c, "key": k, "value": v}) for c, ref in (("c1", "U1"), ("c2", "U2"))
              for k, v in (("Designator", ref), ("Footprint", "fp"), ("Device", "dev"))),
            ("PAD_NET", '["PAD_NET","c1","1","e1"]', 3, {"padNet": "GND"}),
            ("PAD_NET", '["PAD_NET","c1","2","e2"]', 3, None),
            ("VIA", "v", 3, {"centerX": 100, "centerY": 0, "viaDiameter": 20, "holeDiameter": 10, "netName": "GND"}),
            ("LINE", "l", 3, {"layerId": 1, "width": 5, "netName": "A", "startX": 0, "startY": 0, "endX": 100, "endY": 0}),
            ("LINE", "silk", 3, {"layerId": 3, "width": 5, "startX": 0, "startY": 0, "endX": 1, "endY": 0}), *extra])

    def save(self, *docs):
        path = self.dir / "x.epro2"
        lib = [("FOOTPRINT", "fp", [("META", "META", 1, {"title": "FP"}),
                                    ("PAD", "e1", 1, {**self.PAD, "num": "1", "centerX": -100, "centerY": 50}),
                                    ("PAD", "e2", 1, {**self.PAD, "num": "2", "centerX": 100, "centerY": 0,
                                                      "topPasteExpansion": -3937})]),
               ("DEVICE", "dev", [("META", "META", 1, {"attributes": {"Add into BOM": "yes"}})])]
        with zipfile.ZipFile(path, "w") as z:
            z.writestr("p.epru", epru(*docs, *lib))
        return path

    def test_epro2(self):
        d = load_design(self.save(self.pcb("a")))
        self.assertEqual((d.source, list(d.components), len(d.vias), len(d.tracks)), ("easyeda-pro", ["U1", "U2"], 1, 1))
        u1, u2 = d.components["U1"], d.components["U2"]
        self.assertEqual((u1.side, u1.footprint, u1.in_bom, u2.side), ("top", "FP", True, "bottom"))
        self.assertAlmostEqual(u1.x, 25.4)
        p, q = u1.pads
        self.assertEqual((p.net, q.net, p.has_paste, q.has_paste, p.side), ("GND", "", True, False, "top"))
        self.assertAlmostEqual(p.x, (1000 - 50) * .0254)
        self.assertAlmostEqual(p.y, (-500 - 100) * .0254)
        p = u2.pads[0]  # local (-100, 50) -> mirrored in y (-100, -50) -> turned by 270 (-50, 100)
        self.assertAlmostEqual(p.x, (1000 - 50) * .0254)
        self.assertAlmostEqual(p.y, (-500 + 100) * .0254)
        self.assertEqual(p.side, "bottom")

    def test_epro2_needs_a_choice_of_pcb(self):
        path = self.save(self.pcb("a"), self.pcb("b"))
        with self.assertRaises(Unverified) as e:
            load_design(path)
        self.assertIn("design_doc", e.exception.need)
        for doc in ("b", "B"):
            self.assertEqual(len(load_design(path, doc).components), 2)
        ctx = Context(self.dir, {"inputs": {"design": "x.epro2", "design_doc": "b"}})
        self.assertEqual(run(ctx, ["D003"])[0].outcome, "pass")

    def test_epro2_shifted_origin(self):
        with self.assertRaises(Unverified):
            load_design(self.save(self.pcb("a", [("CANVAS", "CANVAS", 5, {"originX": 10, "originY": 0})])))

    def test_bad_inputs(self):
        for name, text in (("a.kicad_pcb", ""), ("a.txt", ""), ("a.json", "{"), ("b.json", "{}"), ("c.epro2", "x"),
                           ("d.json", '{"preflight_design": 1, "components": [{"ref": "R1", "side": "top"}]}')):
            (self.dir / name).write_text(text)
            with self.assertRaises(Unverified):
                load_design(self.dir / name)

    def test_real_epro2_against_cpl(self):
        path, cpl = os.environ.get("PREFLIGHT_REAL_EPRO2"), os.environ.get("PREFLIGHT_REAL_CPL")
        if not path or not cpl:
            self.skipTest("PREFLIGHT_REAL_EPRO2 and PREFLIGHT_REAL_CPL not set")
        design, parts = load_design(path, os.environ.get("PREFLIGHT_REAL_DOC")), load_cpl(cpl).parts
        self.assertEqual(set(design.components), set(parts))
        for ref, p in parts.items():
            c = design.components[ref]
            self.assertEqual((c.side, c.rotation % 360), (p.layer, p.rotation % 360), ref)
            for axis, got in (("Ref X", c.x), ("Ref Y", c.y)):
                self.assertAlmostEqual(float(p.raw[axis].removesuffix("mm")), got, delta=0.01, msg=ref)
            # "Pad X/Y" is pin 1, or the first pad where no pad is numbered 1.
            pads = [q for q in c.pads if q.number == "1"] or c.pads
            if pads:
                self.assertLess(min(max(abs(q.x - p.pad1[0]), abs(q.y - p.pad1[1])) for q in pads), 0.01, ref)


if __name__ == "__main__":
    unittest.main()
