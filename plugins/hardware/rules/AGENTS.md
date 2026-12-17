# KiCad Hardware & PCB Rules

- Follow `kicad-schematic` (confirm five opening parameters in `DESIGN_NOTES.md`, `.kicad_pro`, `.kicad_dru`; pass CLI ERC) -> `kicad-pcb` (stage-approved layout, pours, silkscreen, layer reduction) -> `kicad-release` (KiCad 10 CLI ERC/DRC/parity and exports).
- Let the user decide who edits `.kicad_sch`/`.kicad_pcb`: Manual (GUI) (default if unnamed/unanswered; change list, then stop) or Auto (Agent) (isolated Git worktree branch or whole-project temp copy, confirmed before merge/write-back). Settle the mode per task with `kicad-schematic` `references/execution-modes.md`; ask when the user has not named one.
- Keep hardware sources of truth in `.kicad_pro` (Netclasses/fab minimums), `.kicad_dru` (custom rules), and hardware design notes (`DESIGN_NOTES.md` or `.agents/docs/hardware-design-notes.md`); keep `.agents/CONTEXT.md` glossary-only and `DESIGN.md` for UI.
- Obtain explicit user approval at each new-board stage (specifically layer count and blind/buried drill spans) and before placing low-voltage-only `0 Ω` jumpers; sync jumpers across schematic, PCB, and BOM.
- Work in root-level copies with distinct basenames, an isolated Git worktree, or (Auto (Agent) mode) a whole-project temp copy so `${KIPRJMOD}` libraries remain valid, keeping matching `.kicad_sch`, `.kicad_pro`, and `.kicad_dru` beside `.kicad_pcb`.
- Require zero CLI ERC errors, DRC errors, unconnected items, and schematic-parity mismatches before export; recommend explicit `design-review` after locking opening parameters and `doc-drift` for hardware-software interface project documentation.
- Prohibit parallel write workers (`/swarm` or write-mode `dispatch-lanes`) on a single shared board; allow read-only reviews or separate board directories only.
