"""Tests for the contract itself: profile lookup, outcomes, waivers, ledger escalation, exam, real profile sanity."""
import json
import tempfile
import tomllib
import unittest
from pathlib import Path

from jlc_hardware_preflight.proof import core, exam, ledger, profile, report
from jlc_hardware_preflight.proof.core import ERROR, FAIL, PASS, UNVERIFIED, WAIVED, Context, Finding, RuleResult, Unverified

ROOT = Path(__file__).resolve().parent.parent
ORDER6 = dict(fab="jlcpcb", layers=6, thickness_mm=0.8, finish="ENIG", via_process="pofv",
              outer_cu_oz=1, inner_cu_oz=0.5, assembly="standard")


class ProfileTest(unittest.TestCase):
    def setUp(self):
        self.p = profile.load_profile("jlcpcb", None, ROOT)

    def test_every_cap_has_source_and_confidence(self):
        for c in self.p["cap"]:
            self.assertTrue(c["source"].startswith("https://"), c["key"])
            self.assertIn(c["confidence"], ("verified", "secondary", "derived"), c["key"])

    def test_conditional_lookup(self):
        self.assertEqual(profile.lookup(self.p, "trace.min_width_outer_mm", ORDER6).value, 0.09)
        self.assertEqual(profile.lookup(self.p, "trace.min_width_outer_mm", {**ORDER6, "layers": 2}).value, 0.10)
        self.assertEqual(profile.lookup(self.p, "finish.options", ORDER6).value, ["ENIG", "OSP"])
        self.assertIn("HASL", profile.lookup(self.p, "finish.options", {**ORDER6, "layers": 2, "thickness_mm": 1.6}).value)
        self.assertNotIn("HASL", profile.lookup(self.p, "finish.options", {**ORDER6, "layers": 2, "thickness_mm": 0.4}).value)

    def test_unknown_or_unmatched_is_unverified_not_a_default(self):
        with self.assertRaises(Unverified):
            profile.lookup(self.p, "no.such.key", ORDER6)
        with self.assertRaises(Unverified):  # 8-layer thickness list is deliberately absent
            profile.lookup(self.p, "board.thickness_options_mm", {**ORDER6, "layers": 8})
        with self.assertRaises(Unverified):  # missing order option never falls back silently
            profile.lookup(self.p, "trace.min_width_outer_mm", {"layers": 6})


def ctx_with(tmp, cfg):
    return Context(tmp, cfg)


class RunTest(unittest.TestCase):
    def setUp(self):
        self._saved = dict(core.RULES)
        core.RULES.clear()
        self.tmp = tempfile.mkdtemp()

    def tearDown(self):
        core.RULES.clear()
        core.RULES.update(self._saved)

    def _run(self, cfg=None):
        ctx = ctx_with(self.tmp, cfg or {"order": ORDER6})
        res = []
        for spec in core.RULES.values():
            pass
        # run() imports proof.rules, which would register the real rules; call the loop body directly
        import jlc_hardware_preflight.proof.rules  # noqa: F401  (already imported -> no re-registration)
        only = [k for k in core.RULES if k.startswith("T")]
        return ctx, core.run(ctx, only)

    def test_outcomes_and_exit_codes(self):
        import jlc_hardware_preflight.proof.rules  # noqa: F401
        @core.rule("T001", "passes")
        def _a(ctx): return []
        @core.rule("T002", "fails")
        def _b(ctx): return [Finding("T002", ERROR, "bad", x=1.0, y=2.0)]
        @core.rule("T003", "cannot run")
        def _c(ctx): raise Unverified("give me the gerber")
        ctx, res = self._run()
        self.assertEqual([r.outcome for r in res], [PASS, FAIL, UNVERIFIED])
        self.assertEqual(core.exit_code(res), core.EXIT_FAIL)
        self.assertEqual(core.exit_code([res[0], res[2]]), core.EXIT_UNVERIFIED)
        self.assertEqual(core.exit_code([res[0]]), core.EXIT_OK)
        self.assertEqual(res[2].need, "give me the gerber")

    def test_waiver_needs_human_fields_and_matching_fingerprint(self):
        import jlc_hardware_preflight.proof.rules  # noqa: F401
        @core.rule("T010", "fails once")
        def _b(ctx): return [Finding("T010", ERROR, "bad", x=1.0, y=2.0)]
        fp = Finding("T010", ERROR, "bad", x=1.0, y=2.0).fingerprint
        full = {"rule": "T010", "fingerprint": fp, "by": "A. Human", "reason": "ok with fab", "date": "2026-12-23"}
        _, res = self._run({"order": ORDER6, "waiver": [full]})
        self.assertEqual(res[0].outcome, WAIVED)
        for missing in ("by", "reason", "date"):
            w = {k: v for k, v in full.items() if k != missing}
            _, res = self._run({"order": ORDER6, "waiver": [w]})
            self.assertEqual(res[0].outcome, FAIL, f"waiver without {missing} must not count")
        _, res = self._run({"order": ORDER6, "waiver": [{**full, "fingerprint": "000000000000"}]})
        self.assertEqual(res[0].outcome, FAIL)
        _, res = self._run({"order": ORDER6, "waiver": [{**full, "rule": "T999"}]})
        self.assertEqual(res[0].outcome, FAIL)


def rr(id, outcome):
    return RuleResult(id, id, outcome)


class LedgerTest(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp())

    def test_same_digest_is_not_a_new_attempt(self):
        for _ in range(10):
            ledger.record(self.d, "m", "d1", [rr("F004", FAIL)])
        self.assertIsNone(ledger.escalation(self.d))

    def test_three_distinct_states_on_one_rule_escalates(self):
        for i in range(2):
            ledger.record(self.d, "m", f"d{i}", [rr("F004", FAIL)])
        self.assertIsNone(ledger.escalation(self.d))
        ledger.record(self.d, "m", "d2", [rr("F004", FAIL)])
        esc = ledger.escalation(self.d)
        self.assertEqual(esc["rules"], {"F004": 3})

    def test_fixing_one_rule_and_breaking_another_escalates_on_total(self):
        for i in range(ledger.MAX_ATTEMPTS_TOTAL):
            self.assertIsNone(ledger.escalation(self.d))
            ledger.record(self.d, "m", f"d{i}", [rr("F004" if i % 2 else "F008", FAIL)])
        esc = ledger.escalation(self.d)
        self.assertEqual(esc["total"], ledger.MAX_ATTEMPTS_TOTAL)

    def test_pass_or_human_reset_clears(self):
        for i in range(3):
            ledger.record(self.d, "m", f"d{i}", [rr("F004", FAIL)])
        self.assertIsNotNone(ledger.escalation(self.d))
        ledger.reset(self.d, "A. Human", "switched model")
        self.assertIsNone(ledger.escalation(self.d))
        for i in range(3):
            ledger.record(self.d, "m", f"e{i}", [rr("F004", FAIL)])
        ledger.record(self.d, "m", "e9", [rr("F004", PASS)])
        self.assertIsNone(ledger.escalation(self.d))

    def test_escalation_report_names_both_hypotheses(self):
        for i in range(3):
            ledger.record(self.d, "weak-model", f"d{i}", [rr("F004", FAIL)])
        ctx = Context(self.d, {"order": ORDER6})
        res = [RuleResult("F004", "spacing", FAIL, [Finding("F004", ERROR, "gap 0.05 mm < 0.09 mm")])]
        md = report.escalation_markdown(ctx, res, ledger.escalation(self.d), "weak-model")
        for needle in ("模型的能力不夠", "規則或加工能力資料有問題", "model-or-rule-report", "F004", "weak-model"):
            self.assertIn(needle, md)


class ExamTest(unittest.TestCase):
    def test_questions_are_well_formed_and_hide_answers(self):
        qs = exam.load()
        self.assertGreaterEqual(len(qs), 9)
        self.assertEqual(len({q["id"] for q in qs}), len(qs))
        self.assertIn("process", {q["topic"] for q in qs})
        for q in qs:
            self.assertRegex(q["answer_sha256"], r"^[0-9a-f]{64}$")
            self.assertNotIn("answer", {k for k in q if k not in ("answer_sha256",)})

    def test_grading_tiers(self):
        qs = exam.load()
        self.assertEqual(exam.grade({}, "x")["tier"], "C")
        self.assertEqual(exam.grade({q["id"]: "nonsense" for q in qs}, "x")["tier"], "C")

    def test_normalisation(self):
        self.assertEqual(exam.digest("P1", " B, D ,e"), exam.digest("P1", "b,d,e"))


class DocsContractTest(unittest.TestCase):
    """The agent-facing files must keep stating the exit-code contract."""

    def test_agents_md_states_exit_codes_and_forbidden_actions(self):
        t = (ROOT / "docs" / "proof.md").read_text(encoding="utf-8")
        for needle in ("退出码", "UNVERIFIED", "[[waiver]]", "ledger --reset", "模型的能力不够", "profiles/*.toml"):
            self.assertIn(needle, t)

    def test_entry_files_point_to_agents_md(self):
        for f in ("AGENTS.md", "CLAUDE.md", "GEMINI.md", ".agents/skills/jlc-hardware-preflight/SKILL.md"):
            self.assertIn("docs/proof.md", (ROOT / f).read_text(encoding="utf-8"), f)


if __name__ == "__main__":
    unittest.main()
