# Agent PCB Edits

Read [`execution-modes.md`](../../kicad-schematic/references/execution-modes.md) first; this file covers its step 4. All routing, ground, and silkscreen rules in [`SKILL.md`](../SKILL.md) apply to copper drawn by the Agent.

`board_report.py`, `clearance_check.py`, and custom `pcbnew` scripts need the Python bundled with KiCad, which provides `pcbnew` (Windows: `C:\Program Files\KiCad\10.0\bin\python.exe`); `scripts/apply_routes.py` runs on any Python 3.10+. In Git Bash, set `MSYS_NO_PATHCONV=1` so net names such as `/5V` stay intact (and `MSYS2_ENV_CONV_EXCL` for env vars holding leading-slash net names).

## Choose the smallest edit

| Change | Method |
| --- | --- |
| A few tracks or vias | Write a JSON file of removals and additions and run `scripts/apply_routes.py`. |
| New, moved, or swapped parts | A short `pcbnew` script for footprints and pad nets, then tracks as above. |
| A congested area, whole-board reroute, or Delegated Design | Write a corridor/crossing table before routing, then build reproducibly from clean placement + route + pour scripts in stages, running DRC after each stage and keeping only improvements. |

`apply_routes.py` refuses to overwrite an existing file, while the isolated workspace keeps exact basenames for `--schematic-parity`. So write its output to a temporary path (OS temp dir or a temp filename), verify it succeeded, then replace the workspace's `<Board>.kicad_pcb` with it and remove the temp file before running DRC and `--schematic-parity`.

For a staged reroute or Delegated Design:

1. Place parts and swap equivalent IC channels first. Untangling crossings there saves more vias than any router. A channel swap is a schematic item and needs user approval.
2. **Plan a corridor and crossing table before routing:** Write a table (`net → layer → corridor → vias`) for congested zones and crossings over power/current loops before drawing copper. Note usable under-body channels (between large SMD pads, between IC pin rows, under raised components) and keep bottom SMD parts clear of front through-hole (THT) pads.
3. Give each side of a two-layer board a main job, so that at least one side keeps an unbroken ground pour under the signals.
4. Route in this order: power trunks, fast or sensitive signals, remaining signals, static control lines. During routing, apply a **strict staging `.kicad_dru`** with a tighter temporary LV-to-LV clearance (e.g., `0.20 mm` instead of a `0.10 mm` fab floor) to preserve fabrication and rework margin, then verify against both strict and production rules.
5. A grid search (A*) works for single nets; for congested multi-net blocks, prefer negotiated congestion before sequential fallback. Block copper by the real `.kicad_dru` clearance plus a small margin, and charge for vias and bends. Raw search output leaves pads diagonally and in fragments, so post-process it: snap ends to pad and via centers, straighten pad exits, strip `< 0.05 mm` slivers and duplicate `0°` overlaps, chamfer free-space 90° bends to 45° (keeping 90° only for track intersections or pad/via centers), remove or terminate any track end stopping inside a pour, and center HV/mains corridor trunks.
6. **Verify connectivity before relying on ground pours (leaf-track ablation):** Close critical power/ground returns as tracks first; add ground pours and stitching vias, then trial-remove redundant small-signal ground leaf tracks only after confirming zone refill keeps `0` unconnected and unchanged ground pour piece count.
7. Compare with the baseline after each stage: track length, via count, ground pour pieces/area, and narrowest power neck. When inspecting dense zones, render zoomed F/B plots with a coordinate grid and net labels; label view orientation explicitly (**top-view x-ray** for copper alignment vs. **mirrored back-side view** for silkscreen and 3D assembly).

## `pcbnew` pitfalls

- **KiCad 10 size getters:** Always distinguish vias (`tr.Type() == pcbnew.PCB_VIA_T`) and pass a copper layer to `via.GetWidth(pcbnew.F_Cu)` and `pad.GetSize(pcbnew.F_Cu)`—omitting the layer on a via triggers a blocking Windows `wxWidgets Debug Alert` dialog that `wxLog` suppression does not hide.
- **Parallel runs & Windows modal dialogs:** Never load the same KiCad project directory from concurrent processes (project lock files fail or pop modal `wxLogError` boxes on Windows). Copy the project into a separate temp folder per parallel job (without `*.lck` or `*.kicad_prl`), and disable `wxLog` in headless Windows `pcbnew` scripts.
- **New net:** add a `NETINFO_ITEM`, then assign it to **every** pad on that net, including the existing IC pad whose net was renamed.
- **New footprint:** set its path to the symbol UUID from the exported netlist, or parity fails.
- **Deleting:** collect items, delete them last, and keep removed objects referenced in a Python list until `Save()` finishes (early GC can corrupt board lists).
- **Vertical bottom silkscreen:** turn off Keep Upright, or KiCad shows `270°` text reading top to bottom.
- **Finish:** rebuild connectivity, refill zones, then save.
- **Assembly order:** say so when a part sits between or under through-hole headers and must be soldered first.

## Check

```bash
"C:/Program Files/KiCad/10.0/bin/python.exe" <skill-dir>/scripts/board_report.py Edited.kicad_pcb --baseline Baseline.kicad_pcb --net /5V --pair IC1=IC2
"C:/Program Files/KiCad/10.0/bin/python.exe" <skill-dir>/scripts/routing_audit.py Edited.kicad_pcb --baseline Baseline.kicad_pcb --strict
"C:/Program Files/KiCad/10.0/bin/python.exe" <skill-dir>/scripts/clearance_check.py Edited.kicad_pcb --baseline Baseline.kicad_pcb --voltages voltages.json --max-regression 0
```

On macOS and Linux, use KiCad's bundled Python the same way.

`board_report.py` reads the zone fill polygons already saved in the `.kicad_pcb` and does not refill zones. Refill and save zones on the isolated copy first (`kicad-cli pcb drc --refill-zones --save-board` or `pcbnew`), then run it.

Use `--ground` with a regex when the board has other ground names. Then:

- Every changed net and footprint in the report is on the change list (or within the Delegated Design boundary contract), and `Baseline invariants` shows outline, thickness, fixed parts, netlist/BOM/POS flags, and ground pour piece counts intact.
- "Angles off 0/45/90", "Pads or vias without a centred track end", and "Mid-run / via width changes" are empty or explained.
- `routing_audit.py --strict` exits `0`, or each remaining hard defect is explained.
- Each SMD pad entered diagonally has no room for a straight exit, and any item in "Vias with drill touching/inside SMD pad" is either relocated or explicitly logged for plugged/capped-via fab notes.
- `.kicad_pro` and `.kicad_dru` have an empty diff unless rule edits were approved (if `.kicad_dru` changed, pass `kicad-release/scripts/check_dru.py`).
- For any edit touching mains or HV nets, run `scripts/clearance_check.py` (with the project voltage map) after refilling and saving zones to verify actual all-copper and exposed pad-to-pad clearances against the baseline; do not rely on DRC = 0 alone. Also inspect board outline and zone geometry via `git diff` and visual renders.
- Run DRC once more on a copy with every ignored check in `.kicad_pro` enabled, and explain what appears.

## Learn from the user's GUI edits

When the user edits the board by hand after an Agent run, first compare DRC on the zones as saved with DRC under `--refill-zones`; a difference means the GUI save kept stale fills. Then, with the Agent's version as the baseline, run `board_report.py`, `routing_audit.py`, and on HV/mains boards `clearance_check.py`, capturing hygiene improvements as well as clearance regressions and `< 0.05 mm` drag slivers. Group the differences into patterns and state the likely reason for each, marked as your inference. After the user confirms, record project-specific preferences in the hardware design notes and use them in the next run. Propose a change to this skill only when the rule holds for every board.
