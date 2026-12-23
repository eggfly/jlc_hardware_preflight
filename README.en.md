# JLC Hardware Preflight

[简体中文](README.md) · [Evidence contract](docs/contract.md) · [Rule engine](docs/proof.md) · [Fabrication notes](docs/fab-audit.md)

JLC Hardware Preflight checks the PCB and manufacturing files you plan to send to JLCPCB. It reports violations and missing evidence locally. It never edits the board, uploads design files or places orders.

**Under this workflow, production release requires meeting all applicable constraints. A passing preflight alone cannot authorize production.** Each report covers one set of files, order options and rule versions.

![Verify the environment, inspect the design, freeze the files and run both the rule checks and evidence audit before engineering review](docs/assets/preflight-en.svg)

## Why maintain this project as AI improves?

A model can learn how connectors are numbered. Its training data cannot tell it where pad 1 landed in today's export. In one [display connector case](docs/lessons.md), the schematic and PCB netlists agreed, yet **all 24 contacts** were misplaced against the independent mating reference. The revised footprint had **zero** mismatches. Placement lists and DRC findings still blocked submission.

Each missed defect or false alarm gives us a way to improve the checks. Keep two small, anonymized fixtures, one that should pass and one that should be caught. Run both again when a model, parser or fabrication process changes. [How to contribute a case](CONTRIBUTING.md)

### What stays fixed and what changes?

Freeze the rule version, order and project baseline before each review. If a rule looks wrong, pause the decision and submit evidence for review. Keep the current limits in place.

| Category | During a review | When to revise |
|---|---|---|
| Evidence and authority | Stop if required evidence is missing. Agents must never sign for a reviewer, loosen limits to clear a finding, reset the ledger or override locked parts. | These obligations apply to every model. |
| Manufacturing limits and project constraints | Apply the approved baseline for this site, process and order. Inspect conditions with `jlc-preflight caps`. Missing capability data remains unverified. | When a process, component or requirement changes, record the source, date, units and scope. Review and test the change, publish a new version and rerun the checks. |
| Engineering guidance | A distant feedback resistor warrants circuit review. Resolve any blocking finding. Keep design margins distinct from factory limits. | Refine the test with datasheets, measurements and regression cases. |

A bare-board order can legitimately have `n/a` assembly checks. An assembly order missing its placement file needs more evidence. In `check`, a `WAIVED` result records a named human's exception for a particular finding. It cannot change factory capabilities or replace the evidence audit.

## What does preflight cover?

| Area | What the tool checks | What still needs independent work |
|---|---|---|
| Design and circuits | Pads, cross-net clearance, vias, copper fill and selected power and placement risks | Cold start, backfeed, signal integrity, thermal performance and circuit behavior |
| Fabrication | Gerber and drill data, outline, trace widths, gaps, annular rings, edge clearance, mask, legend and paste | Order availability, special stackups and factory production artwork |
| Assembly and interfaces | BOM, placement file, part numbers, unpopulated parts, pickup centers, netlists and contact coordinates | Substitutions, mating face, viewing direction and flex orientation |
| Mechanics and revision | Locked parts, protected routes, file hashes and external CAM and STEP collision reports | Generate the reports independently. Verify moving clearances, first article function, reliability and yield. |

Run `jlc-preflight rules` to list the 31 rules in `check`. The CAD screen and full audit perform additional checks. See the [input formats and limitations](docs/contract.md).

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

## Standard operating procedure

### 1. Identify the revision and order

Complete the environment checks above. Confirm the board ID, assembly variant, layer count, thickness, copper weight and finish. Set `DIR` to the export directory and `AGENT_ID` to the operator or model ID. Run `jlc-preflight init "$DIR"` once, fill in the actual order in `preflight.toml` and verify the detected files. Check [agent permissions](docs/model-gate.md) before editing.

### 2. Inspect the current design in the EDA tool

After edits, refill copper, run DRC and ERC, and export the reports. Choose the command that matches your design and tier. These examples use a two-layer KiCad board and a four- or six-layer EasyEDA Pro board. Put KiCad's `drc.json` beside the PCB. Specify `BOARD_ID` for multi-board projects.

```sh
jlc-preflight board.kicad_pcb --tier jlc_2l_standard
jlc-preflight project.epro2 --board-id "$BOARD_ID" --tier jlc_4l_6l_standard
```

### 3. Freeze one set of exports

Export Gerbers, drills, both netlists and a populated STEP model. Include the BOM and placement data for assembly orders. Collect independent CAM connectivity and collision reports. Engineers document their [review evidence](examples/review.json). Have an independent reviewer approve the [policy](examples/board_6l_pofv.toml) and revision manifest. Keep the policy and both approved SHA-256 hashes outside the candidate directory.

For an early fabrication screen, use the [order template](examples/fab.toml) and run `jlc-preflight "$DIR" --policy "$FAB_POLICY" --fab-only`. A screen without blocking errors still returns `2` because evidence checks remain outstanding.

### 4. Run both checks on the final files

Rerun `check` after every board change. Before submission, run both commands on the same final export. Set `POLICY` to the approved policy path and obtain both hashes from the independent reviewer. Use a fresh report name for each run. The example stops on the first failure to preserve its exit code.

```sh
jlc-preflight check "$DIR" --agent "$AGENT_ID" &&
jlc-preflight "$DIR" --policy "$POLICY" --policy-sha256 "$POLICY_SHA" \
  --manifest-sha256 "$MANIFEST_SHA" --format json > run-1.json
```

Check the exit code and read the reports generated in this run, `$DIR/.preflight/report.md` and `run-1.json`. Full sign-off currently requires EasyEDA Pro exports. The KiCad screen, `--only` and `doctor` cannot substitute for it.

### 5. Decide what happens next

| Exit | Action |
|---|---|
| `0` | Review warnings, `WAIVED` and `n/a`. Submit for engineering review only after confirming all required rules were configured, both checks returned 0 and human reviews are complete. |
| `1` | Locate the failure. After an authorized edit, return to step 2, re-export, review and rerun. |
| `2` | Restore the environment or supply missing evidence. After a fabrication-only screen, proceed to the required checks. |
| `3` | Stop automatic edits, preserve the reports and ledger, and request independent review. |

For the second full audit, add `--previous run-1.json` and write to `run-2.json`. Stop automatic edits if two consecutive rounds still have blocking errors. Re-exporting files or changing the order or rules invalidates earlier results.

## Development

[Agent instructions](.agents/skills/jlc-hardware-preflight/SKILL.md) · [Contributing](CONTRIBUTING.md) · [MIT license](LICENSE)
