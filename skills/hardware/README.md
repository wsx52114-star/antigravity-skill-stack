# Hardware

Project-owned hardware, schematic, and PCB engineering skills kept outside the
`mattpocock/skills` synchronization boundary.

- [`kicad-schematic`](kicad-schematic/SKILL.md) — Define opening electrical parameters, design and review KiCad schematics (`.kicad_sch`), verify footprints, BOM/DNP fields, and cross-board pin mappings, and prepare for ERC.
- [`kicad-pcb`](kicad-pcb/SKILL.md) — Configure `.kicad_pro` and `.kicad_dru` design rules, place and route KiCad PCBs (`.kicad_pcb`), apply silkscreen placement, 4-layer power, or 2-layer reduction rules, and resolve layout bottlenecks.
- [`kicad-release`](kicad-release/SKILL.md) — Execute KiCad 10 CLI ERC/DRC and schematic-parity verification, clean dangling tracks/vias in a working copy, enforce zero-error sign-off gates, and export Gerber, drill, BOM, and POS deliverables.

## Who applies a change

The user chooses per task: **Manual (GUI)** (default) or **Auto (Agent)** (isolated Git worktree branch or temp copy, confirmed before merge/write-back). The contract is in
[`execution-modes.md`](kicad-schematic/references/execution-modes.md).

| Script | Purpose | Run with |
| --- | --- | --- |
| [`board_report.py`](kicad-pcb/scripts/board_report.py) | Measure a board, compare it with a baseline, compare repeated channels (read-only) | KiCad's bundled Python |
| [`apply_routes.py`](kicad-pcb/scripts/apply_routes.py) | Apply a JSON list of track and via changes to a new file | Python 3.10+ |
| [`netlist_diff.py`](kicad-schematic/scripts/netlist_diff.py) | Show electrical differences between two schematics | Python 3.10+ and `kicad-cli` |
