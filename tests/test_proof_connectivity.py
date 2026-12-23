"""D004: connectivity rebuilt from the Gerber package vs the design's nets."""
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "fixtures"))
import synth  # noqa: E402

from jlc_hardware_preflight.proof.core import ERROR, RULES, Context  # noqa: E402
import jlc_hardware_preflight.proof.rules  # noqa: E402,F401


def pad(x, y, net, side="top", hole=None, number="1"):
    return NS(x=x, y=y, net=net, side=side, plated_hole=hole, number=number)


def design():
    """Nets of fixtures/synth.good_board()."""
    comps = {
        "R1": NS(ref="R1", pads=[pad(8, 10, "N3"), pad(9.6, 10, "N1", number="2")]),
        "R2": NS(ref="R2", pads=[pad(14, 10, "N1"), pad(15.6, 10, "N2", number="2")]),
        "TP1": NS(ref="TP1", pads=[pad(20, 22, "N2", side="bottom")]),
    }
    return NS(components=comps, vias=[NS(x=20, y=12, net="N2"), NS(x=8, y=15, net="N3")])


class D004(unittest.TestCase):
    def run_rule(self, board, des):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        synth.write(board, Path(tmp.name) / "gerber")
        ctx = Context(tmp.name, {"order": board.order, "inputs": {"gerber": "gerber"}})
        ctx.__dict__["design"] = des
        return [f for f in RULES["D004"].func(ctx) if f.severity == ERROR]

    def test_good_board_2_and_4_layers(self):
        for n in (2, 4):
            self.assertEqual(self.run_rule(synth.good_board(n), design()), [], n)

    def test_bridging_copper_is_a_short_even_though_every_pad_keeps_its_net_name(self):
        b = synth.good_board()
        b.add_track("F.Cu", 0.2, (8, 10), (9.6, 10))  # stale copper under R1
        (f,) = self.run_rule(b, design())
        self.assertIn("SHORT", f.message)
        self.assertIn("N1", f.message)
        self.assertIn("N3", f.message)

    def test_missing_copper_is_an_open(self):
        b = synth.good_board()
        b.tracks = [t for t in b.tracks if t[0] != "B.Cu"]  # the bottom segment was lost in the export
        (f,) = self.run_rule(b, design())
        self.assertIn("OPEN", f.message)
        self.assertEqual(f.ref, "open:N2")

    def test_plane_connection_through_vias_counts(self):
        b = synth.good_board(4)
        d = design()
        d.components["R9"] = NS(ref="R9", pads=[pad(30, 10, "N3")])  # same net, but no copper path on this board
        b.add_pad(30, 10, 0.8, 0.9)
        (f,) = self.run_rule(b, d)
        self.assertEqual(f.ref, "open:N3")


if __name__ == "__main__":
    unittest.main()
