"""AI-102 regression tests using only synthetic CAD inputs."""
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fixtures.synth_placement import board, buck, crystal, epru, part
from jlc_hardware_preflight import cad, cli


class PlacementTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.pcb = Path(folder.name) / "test.kicad_pcb"

    def run_cad(self, data):
        target = self.pcb if data.startswith("(") else self.pcb.with_suffix(".epru")
        target.write_text(data)
        report = cad.audit_cad(target)
        hits = [x for x in report["findings"] if x["rule"] == "AI-102"]
        return report["status"], hits

    @staticmethod
    def strapped_charger(*, net="BUS5", vcc="BUS5", value="SLM6600", sense="TS", extra=()):
        chip = part("U8", 7, 9, [
            (0, 0, vcc, "VCC"), (0, 1, "PRG", "PROG"), (0, 2, "LED1", "CHRG"),
            (0, 3, "LED2", "STATUS"), (3, 3, net, sense),
        ]).replace('(property "Reference"', f'(property "Value" "{value}") (property "Reference"')
        return board(chip, *extra,
                     part("C1", 8, 7, [(0, 0, net, ""), (0, 1, "GND", "")]),
                     part("R1", 29, 7, [(0, 0, net, ""), (0, 1, "LED", "")]),
                     part("R2", 32, 9, [(0, 0, net, ""), (0, 1, "GND", "")]))

    def test_strapped_ts_reviews_controller_instead_of_remote_supply_loads(self):
        status, (hit,) = self.run_cad(self.strapped_charger())
        self.assertEqual((status, hit["ref"], hit["measurements"]), ("REVIEW", "U8", []))
        self.assertIn("TS", hit["message"])
        self.assertIn("VCC", hit["message"])

    def test_ts_strap_needs_exact_and_unambiguous_evidence(self):
        for args in (dict(vcc="OTHER"), dict(value="SLM6600X"), dict(value=""),
                     dict(net="SYS_ILIM", vcc="SYS_ILIM"), dict(sense="ILIM"),
                     dict(extra=(part("U9", 8, 10, [(0, 0, "BUS5", "TS")]),))):
            with self.subTest(args=args):
                status, hits = self.run_cad(self.strapped_charger(**args))
                self.assertEqual(status, "BLOCK")
                self.assertIn("R1", {h["ref"] for h in hits if h["level"] == "BLOCK"})

    def test_real_ts_divider_still_has_six_mm_limit(self):
        def divider(dx):
            return board(part("U3", 10, 12, [(0, 0, "N1", "TS"), (0, 1, "IN", "VCC")]),
                         part("R4", 10 + dx, 12, [(0, 0, "N1", ""), (0, 1, "IN", "")]),
                         part("R5", 10, 14, [(0, 0, "N1", ""), (1, 0, "GND", "")]))
        self.assertEqual(self.run_cad(divider(6)), ("PASS", []))
        status, (hit,) = self.run_cad(divider(6.01))
        self.assertEqual((status, hit["ref"]), ("BLOCK", "R4"))

    def test_epru_ts_strap_needs_a_valid_device_value_and_symbol(self):
        rows = []
        def add(kind, uid, **fields):
            rows.append(json.dumps({"type": kind, "id": uid}) + "||" + json.dumps(fields) + "|")

        add("DOCHEAD", "", docType="SYMBOL", uuid="charger-symbol")
        for pin, name in (("5", "TS"), ("1", "VCC")):
            add("PIN", pin)
            for field, val in (("Pin Name", name), ("Pin Number", pin)):
                add("ATTR", field + pin, parentId=pin, key=field, value=val)
        add("DOCHEAD", "", docType="DEVICE", uuid="charger")
        add("META", "meta", attributes={"Symbol": "charger-symbol", "Footprint": "chip"})
        for fp, nums in (("chip", ("1", "5")), ("res", ("1", "2"))):
            add("DOCHEAD", "", docType="FOOTPRINT", uuid=fp)
            for num in nums:
                add("PAD", num, num=num, centerX=0, centerY=int(num) * 40, layerId=1,
                    defaultPad={"padType": "RECT", "width": 16, "height": 16})
        add("DOCHEAD", "", docType="PCB", uuid="board")
        for ref, fp, x, pins in (("U2", "chip", 100, ("1", "5")), ("R1", "res", 600, ("1", "2"))):
            add("COMPONENT", ref, x=x, y=100, layerId=1, attrs={"Designator": ref, "Footprint": fp, "Value": "charger-mpn" if ref == "U2" else ""})
            for pin in pins:
                add("PAD_NET", json.dumps(["PAD_NET", ref, pin, pin]), padNet="BUS" if pin != "2" else "GND")
        add("ATTR", "part", parentId="U2", key="Device", value="charger")
        for value, expected in ((json.dumps({"name": "SLM6600"}), "REVIEW"), ("{", "BLOCK"),
                                ('{"name":"SLM6600X"}', "BLOCK")):
            source = "\n".join(rows).replace('"charger-mpn"', json.dumps(value))
            status, (hit,) = self.run_cad(source + "\n")
            self.assertEqual((status, hit["level"]), (expected, expected))

    def test_ts_strap_does_not_mask_a_different_function(self):
        source = self.strapped_charger().replace('(net "LED")', '(net "TIM_MCLK")')
        source = source.replace('(net "PRG")', '(net "TIM_MCLK")')
        status, hits = self.run_cad(source)
        self.assertEqual(status, "BLOCK")
        self.assertEqual({h["ref"] for h in hits if h["level"] == "BLOCK"}, {"R1"})

    def test_divider_distance_and_net_rename(self):
        for net in ("REG_FB", "FB", "$1N903", "N7"):
            with self.subTest(net=net):
                self.assertEqual(self.run_cad(buck(net=net, distance=4, offset=1)), ("PASS", []))
                status, (hit,) = self.run_cad(buck(net=net))
                self.assertEqual((status, hit["ref"]), ("BLOCK", "R5"))
                self.assertIn("分压", hit["message"])

    def test_near_component_far_pad(self):
        status, hits = self.run_cad(buck(distance=4, offset=-5))
        self.assertEqual(status, "BLOCK")
        m = next(h for h in hits if h["ref"] == "R5")["measurements"][0]
        self.assertEqual((m["center_mm"], m["pad_mm"]), (4, 8.5))

    def test_direct_feedback_is_not_a_divider_or_automatic_pass(self):
        for net in ("REG_FB", "$1N903", "VOUT"):
            with self.subTest(net=net):
                status, (h,) = self.run_cad(buck(direct=True, net=net))
                self.assertEqual((status, h["ref"]), ("REVIEW", "C5"))
                self.assertIn("直采", h["message"])
                self.assertNotIn("分压", h["message"])
                m, = h["measurements"]
                self.assertEqual((m["controller"], m["controller_pin"], m["pad_mm"]), ("U7", "1", 2.5))
                status, (h,) = self.run_cad(buck(direct=True, net=net, offset=-5))
                self.assertEqual((status, h["measurements"][0]["pad_mm"]), ("BLOCK", 12.5))

    def test_no_inference_from_incomplete_or_extra_parts(self):
        data = buck(direct=True)
        for case in (buck(direct=True, switch="GPIO"), buck(direct=True, role=""),
                     data.replace('net "GND"', 'net "AGND"'),
                     data.replace('net "N2"', 'net "AUX"', 1),
                     data.replace('"L3") (attr smd)', '"L3") (attr smd dnp)'),
                     data.replace('"L3"', '"FB9"'),
                     data.replace('"L3"', '"R8"'),
                     data[:-2]+part("R8", 33, 20, [(0, 0, "REG_FB", ""), (1, 0, "GND", "")])+")"):
            with self.subTest(data=case):
                status, hits = self.run_cad(case)
                self.assertIn(status, ("REVIEW", "BLOCK"))
                self.assertTrue(hits)
                self.assertNotIn("直采", str(hits))

    def test_feedforward_cap_and_real_divider(self):
        cap = part("C4", 28, 20, [(0, 0, "REG_FB", ""), (1, 0, "OUT", "")])
        status, hits = self.run_cad(buck()[:-2]+cap+")")
        self.assertEqual(status, "BLOCK")
        self.assertEqual({h["ref"] for h in hits}, {"C4", "R5"})
        self.assertNotIn("直采", str(hits))

    def test_crystal_deduplication_and_order(self):
        for data in (crystal(), crystal(("A", "B")), epru()):
            with self.subTest(src=data[:18]):
                _, (hit,) = self.run_cad(data)
                self.assertEqual((hit["level"], hit["ref"]), ("BLOCK", "Y3"))
                self.assertEqual([m["controller_pin"] for m in hit["measurements"]], ["1", "2"])
                self.assertEqual(len({m["net"] for m in hit["measurements"]}), 2)

    def test_dnp_never_reported_or_used_as_a_controller(self):
        data = crystal().replace('"Y3") (attr smd)', '"Y3") (attr smd dnp)')
        self.assertEqual(self.run_cad(data), ("PASS", []))
        data = crystal().replace('"U7") (attr smd)', '"U7") (attr smd dnp)')
        self.assertEqual(self.run_cad(data)[0], "REVIEW")

    def test_multiple_controllers_keep_pairs_intact(self):
        u1 = part("U8", 5, 12, [(1, 0, "SYS_XI", "XI")])
        u2 = part("U9", 10, 12, [(1, 0, "SYS_XI", "XI")])
        y = part("Y4", 17, 12, [(0, 0, "SYS_XI", "")])
        first = self.run_cad(board(u1, u2, y))
        self.assertEqual(first, self.run_cad(board(y, u2, u1)))
        status, (hit,) = first
        self.assertEqual(status, "BLOCK")
        self.assertIn("歧义", hit["message"])
        self.assertEqual({(m["controller"], m["center_mm"]) for m in hit["measurements"]},
                         {("U8", 12), ("U9", 7)})

    @patch("jlc_hardware_preflight.eda.inspect", return_value={"backend": "synthetic"})
    def test_cli_repeat_escalates_only_blockers(self, _):
        def check(previous=()):
            with contextlib.redirect_stdout(io.StringIO()) as out:
                code = cli.main([str(self.pcb), "--format", "json", *previous])
            return code, json.loads(out.getvalue())
        prev = self.pcb.with_suffix(".json")
        for data, first, second in [(buck(direct=True), 2, 2), (crystal(("A", "B")), 1, 3)]:
            self.pcb.write_text(data)
            code, report = check()
            self.assertEqual(code, first)
            prev.write_text(json.dumps(report))
            code, report = check(["--previous", str(prev)])
            self.assertEqual(code, second)
            self.assertEqual(any(f["rule"] == "E19" for f in report["findings"]), second == 3)


    def test_distance_thresholds_apply_before_rounding(self):
        self.assertEqual(self.run_cad(buck(offset=0, distance=6)), ("PASS", []))
        self.assertEqual(self.run_cad(buck(offset=0, distance=6.00003))[0], "BLOCK")
        for offset, level in [(1.5, "REVIEW"), (1.49997, "BLOCK")]:
            self.assertEqual(self.run_cad(buck(direct=True, offset=offset))[0], level)

    def test_xml_pin_functions_and_conflicting_evidence(self):
        data = buck(net="N1", direct=True, role="", switch="")
        xml = ('<export><nets><net name="N1"><node ref="U7" pin="1" pinfunction="FB"/></net>'
               '<net name="N2"><node ref="U7" pin="2" pinfunction="SW"/></net></nets></export>')
        self.pcb.with_suffix(".xml").write_text(xml)
        status, (hit,) = self.run_cad(data)
        self.assertEqual((status, hit["measurements"][0]["topology"]), ("REVIEW", "direct"))
        for conflict in (xml.replace('name="N2"', 'name="N3"'),
                         xml.replace('pinfunction="FB"', 'pinfunction="GPIO"'),
                         xml.replace('</net>', '<node ref="U8" pin="6"/></net>', 1)):
            self.pcb.with_suffix(".xml").write_text(conflict)
            status, (hit,) = self.run_cad(buck(net="N1", direct=True))
            self.assertEqual(status, "BLOCK")
            self.assertNotIn("直采", hit["message"])

    def test_same_chip_and_channel_required(self):
        for role, switch in [("FB1", "SW2"), ("CH1_FB", "CH2_SW"), ("FB", "GPIO/SW")]:
            self.assertEqual(self.run_cad(buck(direct=True, role=role, switch=switch))[0], "BLOCK")
        raw = buck(direct=True, switch="CH7_LX", role="CH7_FB", net="$1N99")
        self.assertEqual(self.run_cad(raw)[0], "REVIEW")
        switched = raw.replace('(net "N2")', '(net "OTHER")', 1)
        other_chip = part("U8", 32, 12, [(0, 1, "N2", "CH7_LX")])
        self.assertEqual(self.run_cad(switched[:-2] + other_chip + ")")[0], "BLOCK")

    def test_unresolved_shapes_cannot_silently_pass(self):
        for case in (buck(net="N1", direct=True, role=""), buck(net="N1", role=""),
                     crystal(("A", "B")).replace('(pinfunction "XI")', '').replace('(pinfunction "XO")', '')):
            with self.subTest(src=case[:45]):
                self.assertEqual(self.run_cad(case)[0], "REVIEW")

    def test_ambiguous_controller_can_force_review(self):
        a = part("U8", 4, 12, [(1, 0, "SYS_XI", "XI")])
        b = part("U9", 17, 12, [(1, 0, "SYS_XI", "XI")])
        y = part("Y4", 20, 12, [(0, 0, "SYS_XI", "")])
        status, (hit,) = self.run_cad(board(a, b, y))
        self.assertEqual((status, len(hit["measurements"])), ("REVIEW", 2))

    def test_epru_dnp_and_bad_pin_link(self):
        dnp = '{"type":"ATTR","id":"dnp"}||{"parentId":"Y3","key":"Add into BOM","value":"no"}|'
        self.assertEqual(self.run_cad(epru()+dnp)[1], [])
        data = epru().replace(r'\"1\", \"pad1\"', r'\"8\", \"pad1\"')
        _, (hit,) = self.run_cad(data)
        self.assertIn("歧义", hit["message"])

    def test_missing_or_unresolved_location(self):
        for bad in ('', '(at bad 0)'):
            data = buck(direct=True).replace('(at 5 0)', bad)
            _, (hit,) = self.run_cad(data)
            self.assertNotIn("直采", hit["message"])
            self.assertNotEqual(self.run_cad(buck(distance=4, offset=1).replace('(at 1 0)', bad))[0], "PASS")

    def test_other_existing_limits_also_check_the_pin(self):
        for role, limit in [("BTST", 4), ("REXT", 6), ("ILIM", 6), ("TS", 6), ("MCLK", 8)]:
            with self.subTest(role=role):
                a = part("U3", 16, 12, [(-limit, 0, "N3", role)])
                b = part("C2", 18, 12, [(0, 0, "N3", ""), (1, 0, "GND", "")])
                status, (hit,) = self.run_cad(board(a, b))
                self.assertEqual((status, hit["measurements"][0]["limit_mm"]), ("BLOCK", limit))

    def test_epru_direct_needs_symbol_and_populated_coil(self):
        raw = epru(direct=True)
        _, (hit,) = self.run_cad(raw)
        self.assertEqual(hit["level"], "REVIEW")
        pair, = hit["measurements"]
        self.assertEqual((pair["center_mm"], pair["pad_mm"], pair["topology"]), (10.16, 3.81, "direct"))
        dnp = '{"type":"ATTR","id":"dnp"}||{"parentId":"L3","key":"Add into BOM","value":"no"}|'
        for source in (raw + dnp, raw.replace("REG_LX", "GPIO"), raw.replace('"Symbol": "sym"', '"Symbol": "x"')):
            _, (hit,) = self.run_cad(source)
            self.assertNotIn("直采", hit["message"])

    def test_rotated_footprint_uses_board_coordinates(self):
        data = buck(direct=True).replace("(at 15 12)", "(at 15 12 180)")
        status, (hit,) = self.run_cad(data)
        self.assertEqual((status, hit["measurements"][0]["pad_mm"]), ("BLOCK", 12.5))
