# Agent PCB Edits

Read [`execution-modes.md`](../../kicad-schematic/references/execution-modes.md) first; this file covers its step 4. All routing, ground, and silkscreen rules in [`SKILL.md`](../SKILL.md) apply to copper drawn by the Agent.

`board_report.py` and custom `pcbnew` scripts need the Python bundled with KiCad, which provides `pcbnew` (Windows: `C:\Program Files\KiCad\10.0\bin\python.exe`); `scripts/apply_routes.py` runs on any Python 3.10+. In Git Bash, set `MSYS_NO_PATHCONV=1` so net names such as `/5V` stay intact.

## Choose the smallest edit

| Change | Method |
| --- | --- |
| A few tracks or vias | Write a JSON file of removals and additions and run `scripts/apply_routes.py`. |
| New, moved, or swapped parts | A short `pcbnew` script for footprints and pad nets, then tracks as above. |
| A congested area or a whole-board reroute | Route in stages, one net group at a time. Run DRC after each stage and keep a stage only if it is better than the one before. |

`apply_routes.py` refuses to overwrite an existing file, while the isolated workspace keeps exact basenames for `--schematic-parity`. So write its output to a temporary path (OS temp dir or a temp filename), verify it succeeded, then replace the workspace's `<Board>.kicad_pcb` with it and remove the temp file before running DRC and `--schematic-parity`.

For a staged reroute:

1. Place parts and swap equivalent IC channels first. Untangling crossings there saves more vias than any router. A channel swap is a schematic item and needs to be on the change list.
2. Give each side of a two-layer board a main job, so that at least one side keeps an unbroken ground pour under the signals.
3. Route in this order: power trunks, fast or sensitive signals, remaining signals, static control lines.
4. A grid search (A*) works for single nets. Block copper by the real clearance plus a small margin, and charge for vias and bends. Afterwards snap ends to pad and via centers and straighten pad exits, because raw search output leaves pads diagonally and in fragments.
5. Compare with the baseline after each stage: track length, via count, largest ground pour, and narrowest power neck.

## `pcbnew` pitfalls

- **New net:** add a `NETINFO_ITEM`, then assign it to **every** pad on that net, including the existing IC pad whose net was renamed.
- **New footprint:** set its path to the symbol UUID from the exported netlist, or parity fails.
- **Deleting:** collect items and delete them last. A Python reference to a deleted item crashes or returns garbage.
- **Vertical bottom silkscreen:** turn off Keep Upright, or KiCad shows `270°` text reading top to bottom.
- **Finish:** rebuild connectivity, refill zones, then save.
- **Assembly order:** say so when a part sits between or under through-hole headers and must be soldered first.

## Check

```bash
"C:/Program Files/KiCad/10.0/bin/python.exe" <skill-dir>/scripts/board_report.py Edited.kicad_pcb --baseline Baseline.kicad_pcb --net /5V --pair IC1=IC2
```

On macOS and Linux, use KiCad's bundled Python the same way.

`board_report.py` reads the zone fill polygons already saved in the `.kicad_pcb` and does not refill zones. Refill and save zones on the isolated copy first (`kicad-cli pcb drc --refill-zones --save-board` or `pcbnew`), then run it.

Use `--ground` with a regex when the board has other ground names. Then:

- Every changed net and footprint in the report is on the change list.
- "Angles off 0/45/90" and "Pads or vias without a centred track end" are empty or explained.
- Each SMD pad entered diagonally has no room for a straight exit.
- `.kicad_pro` and `.kicad_dru` have an empty diff unless rule edits are on the approved change list.
- For any edit touching mains or HV nets, verify measured HV clearance and creepage against the baseline. `board_report.py` does not measure clearance, creepage, or zone and board outline geometry; inspect those via DRC, `git diff`, and visual renders.
- Run DRC once more on a copy with every ignored check in `.kicad_pro` enabled, and explain what appears.

## Learn from the user's GUI edits

When the user edits the board by hand after an Agent run, run `board_report.py` with the Agent's version as the baseline. Group the differences into patterns and state the likely reason for each, marked as your inference. After the user confirms, record project-specific preferences in the hardware design notes and use them in the next run. Propose a change to this skill only when the rule holds for every board.
