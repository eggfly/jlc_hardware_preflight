import contextlib
import io
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from jlc_hardware_preflight.cli import main


class EnvironmentGate(unittest.TestCase):
    def invoke(self, *args):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            code = main(list(map(str, args)))
        return code, json.loads(out.getvalue())

    def test_missing_tool_stops_every_entry_before_writes(self):
        with tempfile.TemporaryDirectory() as tmp, patch("jlc_hardware_preflight.eda.candidates", return_value=[]):
            folder = Path(tmp)
            for args in (["doctor", "--json"], ["init", folder, "--json"], ["check", folder, "--json"],
                         [folder / "missing.kicad_pcb", "--format", "json"],
                         [folder, "--policy", "missing.toml", "--format", "json"],
                         [folder, "--policy", "missing.toml", "--fab-only", "--format", "json"]):
                with self.subTest(args=args):
                    code, report = self.invoke(*args)
                    self.assertEqual(code, 2)
                    self.assertEqual(report["findings"][0]["rule"], "EDA001")
                    self.assertEqual(list(folder.iterdir()), [])

    def test_wrong_backend_and_unreachable_editor(self):
        with patch("jlc_hardware_preflight.eda.candidates", return_value=[("easyeda", Path("/tool"))]), \
                patch("jlc_hardware_preflight.eda.run", return_value='{"ok":true,"value":{"connected":false}}') as run:
            self.assertEqual(self.invoke("doctor", "--eda", "kicad", "--json")[0], 2)
            run.assert_not_called()
            self.assertEqual(self.invoke("doctor", "--json")[0], 2)
            run.side_effect = subprocess.TimeoutExpired("tool", 10)
            self.assertEqual(self.invoke("doctor", "--json")[0], 2)

    def test_success_exit_without_drc_evidence_is_insufficient(self):
        with patch("jlc_hardware_preflight.eda.candidates", return_value=[("kicad", Path("/tool"))]), \
                patch("jlc_hardware_preflight.eda.run", return_value=""):
            self.assertEqual(self.invoke("doctor", "--json")[0], 2)

    def test_live_editor_must_expose_drc(self):
        replies = [dict(ok=True, value=dict(connected=True, versionMatch=True, resultChannel=True)),
                   dict(ok=True, value=[dict(sessionId="demo")])]
        for available, expected in ((False, 2), (True, 0)):
            responses = [json.dumps(d) for d in replies + [dict(ok=True, value=available)]]
            with patch("jlc_hardware_preflight.eda.candidates", return_value=[("easyeda", Path("/tool"))]), \
                    patch("jlc_hardware_preflight.eda.run", side_effect=responses):
                self.assertEqual(self.invoke("doctor", "--eda", "easyeda", "--json")[0], expected)

    def test_adapter_requires_a_negative_control(self):
        for count, expected in ((0, 2), (True, 2), (1, 0)):
            response = json.dumps(dict(eda="test", drc=True, clean_errors=0, bad_errors=count))
            with patch("jlc_hardware_preflight.eda.candidates", return_value=[("adapter", Path("/tool"))]), \
                    patch("jlc_hardware_preflight.eda.run", return_value=response):
                self.assertEqual(self.invoke("doctor", "--eda", "adapter", "--json")[0], expected)

    def test_candidate_cannot_supply_a_tool(self):
        from jlc_hardware_preflight.eda import candidates
        with tempfile.TemporaryDirectory() as tmp:
            fake = Path(tmp) / "kicad-cli"
            fake.touch(mode=0o755)
            with patch("shutil.which", return_value=str(fake)):
                self.assertFalse(any(p == fake.resolve() for _, p in candidates(Path(tmp))))

    def test_documented_commands(self):
        root = Path(__file__).resolve().parents[1]
        for name in ("README.md", "README.en.md", "AGENTS.md", "CLAUDE.md", "GEMINI.md",
                     ".agents/skills/jlc-hardware-preflight/SKILL.md"):
            content = (root / name).read_text()
            for cmd in ("jlc-preflight doctor", "jlc-preflight check"):
                self.assertIn(cmd, content, name)
