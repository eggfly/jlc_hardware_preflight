# JLC Hardware Preflight

[简体中文](README.md) · [Evidence contract](docs/contract.md) · [Rule engine](docs/proof.md) · [Fabrication notes](docs/fab-audit.md)

Check the files you intend to send to the factory. The CLI reads board data, Gerbers, drill files, BOMs and placement coordinates locally. It never edits the board, uploads design files or places orders.

Two netlists can agree on pin 1 while a mating connector lands on the opposite end of the row. To catch that error, compare each contact with an independent drawing of the mating part. Keep the drawing, viewing direction and footprint coordinates with the review.

## Install and test

Use Python 3.11 or newer in a trusted tool checkout, separate from the design under review.

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -e .
jlc-preflight selftest
jlc-preflight doctor
```

The test suite checks the tool. [EDA001](jlc_hardware_preflight/eda.py) checks the workstation. Every design and manufacturing entry point runs this gate again. Exit **2** means the required interface could not be verified. Restore it before continuing.

| Tool | Command | Evidence |
|---|---|---|
| KiCad | `jlc-preflight doctor --eda kicad` | KiCad CLI must report the missing outline on a temporary test board |
| EasyEDA Pro, including the mainland China edition | `jlc-preflight doctor --eda easyeda` | Open the desktop editor. The CLI checks the local bridge, version, result channel and a live session for the function `pcb_Drc.check` |
| Other EDA tools | `jlc-preflight doctor --eda adapter` | An administrator supplies a [trusted adapter](docs/contract.md#eda001) that runs DRC on known good and bad fixtures |

These probes leave the current board alone. After edits, refill copper, run DRC on the actual revision and export the report. A workstation check cannot establish board correctness.

## Check a design

Select a tier matching your order. For example, use the first command for a standard two-layer KiCad board and the second for a four- or six-layer EasyEDA Pro board. Set the shell variables to your project values.

```sh
jlc-preflight board.kicad_pcb --tier jlc_2l_standard
jlc-preflight project.epro2 --board-id "$BOARD_ID" --tier jlc_4l_6l_standard
jlc-preflight "$DIR" --policy "$FAB_POLICY" --fab-only
```

Place KiCad's drc.json beside the PCB. Use the [fabrication template](examples/fab.toml) for a Gerber screen. Neither screen authorizes release.

Run `jlc-preflight init "$DIR"` once and fill in the actual order and file names. Before submission, run both commands below. Keep the [policy](examples/board_6l_pofv.toml) and independently approved hashes outside the candidate directory. Full sign-off currently requires EasyEDA Pro exports.

```sh
jlc-preflight check "$DIR" --agent "$AGENT_ID"
jlc-preflight "$DIR" --policy "$POLICY" --policy-sha256 "$POLICY_SHA" \
  --manifest-sha256 "$MANIFEST_SHA" --format json > run-1.json
```

Exit 0 covers only the checks performed. Read warnings and complete the human review. Exit 1 means a failure, 2 means missing evidence or an unavailable tool, and 3 requires an independent review. Stop automatic edits on escalation. For a second run, add `--previous run-1.json` and write to a new file. Never sign a waiver on another person's behalf.

[Agent instructions](.agents/skills/jlc-hardware-preflight/SKILL.md) · [Contributing](CONTRIBUTING.md) · [MIT license](LICENSE)
