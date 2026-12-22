---
name: kicad-schematic
description: Design, review, and synchronize KiCad schematics (.kicad_sch), opening design parameters, power/ground trees, footprints, BOM/DNP fields, interconnects, and ERC verification.
---

# KiCad Schematic Design and Synchronization

Applies to new designs, board revisions, multi-board interconnects, and jumper back-annotation from PCB layer reduction. Lock the five opening parameters before editing, and pass CLI ERC before handing off to `kicad-pcb` (running `--schematic-parity` once a `.kicad_pcb` exists).

## 1. Opening Design Parameters and Constraint Placement

Confirm and record these five parameter groups in the project's hardware design notes (`DESIGN_NOTES.md` or `.agents/docs/hardware-design-notes.md`) with the design owner before starting or revising a board:

| Group | Items to Define and Confirm | Project Value |
| --- | --- | --- |
| Mechanical | Board outline, thickness, mounting holes, fixed connector/switch locations, allowed placement sides, component height limits, enclosure clearances, and assembly orientation. | |
| Electrical | Input voltage range, load power, rail loads, continuous/peak currents, heat-dissipating parts and thermal/heatsink budget, allowable voltage drop and temperature rise; mains/HV isolation standards, fuse breaking voltage, surge/inrush protection, capacitor voltage/pin-pitch fit, and package pin-pitch clearance limits. | |
| Fab capabilities | Stackup, copper weight per layer, minimum trace width/spacing, available drill sizes and annular rings, copper-to-edge clearance, and controlled-impedance requirements. | |
| Netclasses | Group nets into power, supply, general signal, clock/high-speed, analog sense, and high-voltage classes with width, clearance, via, and reference-plane targets. | |
| Revision & sign-off | Confirmed production file paths, prototype variants, approved mechanical/electrical interfaces, fab spec revision, and ERC/DRC acceptance gates. | |

Write checkable constraints into KiCad project configuration: put **Netclasses and fab minimums in `.kicad_pro`**, and put layer-specific or targeted clearance/impedance **custom DRC rules in `.kicad_dru`**. Every power path must have an assigned design target.

## 2. Schematic Design and PCB Sync Workflow

1. **Start from the latest confirmed baseline.** Continue from the last schematic and PCB confirmed by the design owner. Keep prototypes and working copies at the project root with distinct working basenames (or in an isolated Git worktree; in Auto (Agent) mode, a whole-project temp copy keeping the exact basename) so `.kicad_pro`, `.kicad_dru`, and `${KIPRJMOD}` local symbol/footprint library paths stay valid; clearly distinguish production vs. prototype files when finished.
2. **Verify power, ground, and signals stage by stage.** Label supply sources, voltages, grounding scheme, and cross-board interfaces. Assign explicit net labels to all HV, mains, and `.kicad_dru`-governed nodes so schematic re-annotation never silently breaks net-name rules. Check component power pins, pin electrical types/directions, and intentional no-connects. After tracing actual power feed paths (external inputs or passive links such as fuses), place `PWR_FLAG` where KiCad lacks an active power-output driver.
3. **Assign purchasable, assemblable footprints.** Verify datasheet dimensions, voltage/current/saturation ratings, symbol pin numbers, pad numbers, pin-1 orientation, and polarity. Use unambiguous SMD passive footprints (such as `0402` or `0603`) rated for the required power, voltage, and assembly process. Align `DNP`, BOM fields (MPN, Value, Footprint), and exclusion flags—setting bare contacts and test points to `in_bom=no` and `in_pos_files=no`, and mounting holes to `in_pos_files=no`—so schematic, PCB, BOM, and POS target the same revision.
4. **Audit PCB update differences.** Before updating the PCB, review expected reference designators, footprints, pad-to-net assignments, and added/removed parts. Trace any pad-net mismatch across symbol pin numbers, footprint pad definitions, and existing copper. Confirm whether mounting/shield pads are mechanical-only or electrically connected before assigning pin numbers and symbol pins. Review info, warning, and error messages separately in the update preview.
5. **Document intentional design choices.** Mark reversed connectors, shared GPIOs, split grounds, DNP parts, and jumper resistors explicitly in the schematic or interconnect table. Sync any change to those choices across schematic, PCB, firmware pin maps, and BOM.

## 3. Architecture-Specific Rules

- **Front-panel and cross-board interconnects:** When designing FFC/header cables, shared GPIOs, tri-state LED matrices, or ADC resistor ladders, read [`references/panel-and-interconnect.md`](references/panel-and-interconnect.md) first and build the pin-mapping and state tables.
- **Split grounds and Kelvin sensing:** For split grounds (e.g., `GNDPWR`, `GND`, `GNDA`), explicitly specify the star point, net tie, or bridging component (`0 Ω` resistor) in the schematic. For shunt Kelvin sensing, distinguish the high-current branch from dedicated sense taps in the schematic.
- **Back-annotating `0 Ω` jumpers from layer reduction:** Permit `0 Ω` jumper resistors only on low-voltage nets (never high-voltage/isolation nets). Confirm voltage drop, current rating, BOM impact, and explicit user approval first; once approved, split the net in the schematic and sync the footprint, PCB, BOM, and assembly outputs.

## 4. Agent Boundary and Verification Gate

- **Execution mode (the user decides who edits):** The agent may always inspect files, verify connectivity/footprint/DNP consistency, and run KiCad CLI checks. Before any change to `.kicad_sch` or `.kicad_pcb`, read [`references/execution-modes.md`](references/execution-modes.md) and settle the mode: **Manual (GUI)** (default: hand over the change list and stop), **Auto (Agent)** (change list applied in an isolated Git worktree or temp copy), or **Delegated Design** (user locks boundaries, agent designs freely in an isolated workspace and reports back once complete; merge-back still requires explicit user approval). When the user has not named a mode, ask.
- **Schematic ERC and parity gate:** Run KiCad 10 CLI ERC (`kicad-cli sch erc --severity-all --format json`) via `kicad-release` and require **0 ERC errors** before handing a new schematic off to `kicad-pcb`. Once a `.kicad_pcb` exists (revisions, post-PCB sync, or jumper back-annotation), also run `--schematic-parity`. Audit every warning and `ignored_checks` entry and record approved exception rationales in the sign-off summary.
