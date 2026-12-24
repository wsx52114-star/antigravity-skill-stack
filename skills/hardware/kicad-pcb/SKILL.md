---
name: kicad-pcb
description: Plan a new KiCad board from a schematic, configure .kicad_pro/.kicad_dru rules, place, route, or review copper, zones, silkscreen placement, 4-layer power layouts, or layer-reduction prototypes.
---

# KiCad PCB Layout, Routing, and Layer Reduction

For a **new board from a schematic**, follow [new-board planning](references/new-board-planning.md) before setting layout rules. Use the schematic's assigned footprints and opening constraints to propose a dimensioned floorplan and a manufacturable stackup. Obtain explicit user approval for each stage and for any change to an approved decision before applying it.

With the approved plan and ERC-clean schematic, set design rules, lock mechanics, route power and critical loops, route general signals, then refill zones and run DRC. For revisions, start from the confirmed project baseline.

## 1. Design Notes, Working Copy, and Constraint Files

- Read the project's hardware design notes first (e.g., `DESIGN_NOTES.md` or `.agents/docs/hardware-design-notes.md`; keep `.agents/CONTEXT.md` glossary-only and `DESIGN.md` for UI). Record project-specific width targets and minima, power and HV nets, ground topology, fixed parts and connectors, intentional routing exceptions, and verification commands in those notes.
- Before editing an existing board, keep a restorable baseline in durable storage (e.g., a dated copy, archive, or Git commit with any required support files).
- Work in an in-project copy using a distinct working basename at the project root (or an isolated Git worktree; in Auto (Agent) mode, a whole-project temp copy keeping the exact basename) so `${KIPRJMOD}` symbol/footprint library paths stay valid. Keep matching `.kicad_sch`, `.kicad_pro`, and `.kicad_dru` files under the working basename for DRC and parity checks.
- **Land rules in project files:** Write track widths, via defaults, and Netclasses into `.kicad_pro` using `netclass_patterns` (KiCad GUI saves clear `netclass_assignments`), and write layer-specific, high-voltage, or controlled-impedance custom rules into `.kicad_dru`. Close KiCad GUI before editing `.kicad_pro` or `.kicad_dru`, and validate every `.kicad_dru` change with `kicad-release` `check_dru.py`. Treat fab minimums as manufacturing floors; size widths, vias, and clearances for thermal rise, voltage drop, and production margin. Assign explicit values to every power path.
- **Verify sync diffs and revision identity:** Before importing schematic updates, follow `kicad-schematic` to audit reference designators, footprints, pad nets, mechanical vs. electrical mounting pads, and intentional quirks (reversed headers, split grounds, DNP, jumpers). Keep prototype copies clearly labeled beside production boards so exports always target the confirmed revision.

## 2. General Routing, Pad/Via Entry, Ground, and Silkscreen Rules

Apply these rules across all projects; document any intentional retained exceptions (such as high-power pads or via arrays) in the project's hardware design notes:

### Pad and Via Terminations (Both Sides)

- **Terminate at the center:** Every routed track endpoint must land directly on the **pad center or via center** on both `F.Cu` and `B.Cu`.
- **Anchor both ends on every net, ground and power included:** Terminate every track end at a pad center, via center, or same-net branch—zero floating ends stopping inside a copper pour (extend to a pad or via center, or remove when the pour already connects the pads).
- **Leave straight, then turn 45°:** Where there is room, leave the pad along its axis and make one 45° turn outside the pad. Enter diagonally at **45°** only when neighboring copper leaves no room for that. Keep short (`0.05–0.20 mm`) alignment bends **inside** the pad or via copper. Keep the route direct: a straight exit, or a fragment counter, never justifies a longer external zigzag, off-center `90°` hook, detour, U-turn, or sideways offset.
- **Enter the aligned pin of a same-net row:** On a multi-pin row (e.g., IC drain pins), go axially into the pin already in line with the track.
- **Center HV/mains corridors:** Between opposing potentials, keep the axial pad exit just past the pad edge, then return to the corridor centerline so both sides keep the largest equal clearance.
- **Line vias up with pads, branch from centers:** Put a via on the pad's axis so one straight piece connects them, about `0.2 mm` or more from an SMD pad edge where space allows (keep it tented when closer). Start a branch from a via or pad center on the route instead of from a point beside it.
- **Reject invalid connections and stubs** (unless explicitly documented as an intentional exception):
  - Track stopping at the pad or via edge (copper contact only, no endpoint at center).
  - Track passing straight through a pad or via without an endpoint at center.
  - Via touching a pad with no track connected to the pad.
  - Dangling stubs extending from a pad/via center with an unconnected end, or duplicate/overlapping track segments.

### Routing Geometry, Widths, and Current Separation

- **90° and 45° routing, zero free-space 90° bends:** Route exclusively with 90° and 45° segments. Never leave a 90° corner on a continuous run in free space (or off-center inside a pad)—chamfer it to 45°; allow 90° only where intersecting another track segment (T-junction) or at a pad/via center. Keep every corner at 90° or wider, eliminate duplicate/overlapping 0° segments, keep every segment at least `0.05 mm` (shorter ones are grid-snap slivers), and keep runs free of staircase micro-jogs. Keep tracks short with minimal bends.
- **Uniform track width:** Keep one consistent width along each entire track. Signal tracks must use the project-specified minimum signal width (defaulting to `0.25 mm` when unspecified by the project).
- **Power width and sense isolation:** Size power tracks for required current, temperature rise, and voltage drop; never shrink power track width for routing convenience. Run power trunks straight into pads and through the filter capacitors before the connector or load. On revisions, preserve or improve existing power and high-current return widths and check their narrowest necks (pad entries, thermal reliefs, and vias) against the baseline. Route high-current paths and current-sense (Kelvin) lines separately from their designated sense pads.

### Vias, Grounding, and HV Spacing

- **Same-layer priority and via cleanup:** Route on the same layer whenever feasible and remove unnecessary signal vias. Preserve parallel load-sharing vias on power nets and return vias at critical layer transitions; when a ground stitching via blocks a track, **relocate rather than delete it** (deleting only when pulling out of an HV/mains keep-off zone).
- **Copper pours, thermal relief, and star grounding:** Refill ground zones and check DRC. Default small SMD ground pads to **thermal relief** (preventing tombstoning and cold joints) and reserve `full` solid connection for verified high-current or thermal-pad zones. Keep **ground pour piece count per net and layer from increasing** across revisions (`scripts/board_report.py --baseline` checks piece count and total area; if pieces drop, confirm a tiny sliver vanished rather than a split). Where pours connect same-net ground pads and provide the return path, omit redundant thin point-to-point ground tracks only after confirming zone refills keep `0` unconnected. Preserve wide high-current ground return tracks and keep star-grounding split boundaries intact (join ground branches only at the schematic-designated star point, net tie, or bridging part). Where both sides carry the same ground pour, stitch them with vias (about `2 mm` pitch in open areas, keeping at least the project's required HV clearance and creepage—and never less than `1 mm`—from mains or high-voltage copper). Inspect islands, zone priority, thermal reliefs, and cross-zone return continuity.
- **HV clearance and creepage:** Before configuring rules, routing, or auditing any mains or high-voltage (> 50 V peak) board, read [`references/hv-and-mains.md`](references/hv-and-mains.md). Model `.kicad_dru` rules by potential node (not ad-hoc pairs), cover tracks, vias, pads, and zones, and verify actual same-layer copper and exposed pad-to-pad clearances with `scripts/clearance_check.py` (never rely on DRC = 0 alone; with `--target` it fails closed, exit `2`, on voltage-file nets missing from the board or empty zone fills). Preserve or increase existing HV-to-LV spacing on revisions and report safety-standard gaps, screw-head clearances, or non-isolated test-interface limits.

### Fixed Mechanics, Bottlenecks, and Jumpers

- **Lock fixed mechanics and check collisions DRC misses:** Keep board outline, mounting holes, and external connector positions fixed (any change requires explicit user approval). Lock keepouts and courtyards before routing, and place decoupling/bootstrap capacitors tight to their pins. Footprints without courtyards (connectors, tall or lying capacitors, housings) bypass `courtyards_overlap`—inspect 3D renders, physical body envelopes, and metal screw-head outer diameters directly so parts never sit under a connector housing or live screw head.
- **Power loss and thermal sanity check:** For high-current paths or multi-watt devices, estimate copper voltage drop, power loss, and comparative copper thermal resistance before freezing layout (labeling simplified models as comparative layout aids, not absolute junction temperatures) to surface heatsink requirements early.
- **Resolve bottlenecks in order:** Adjust movable component placement, orientation, and fanout first, then re-route crossing branches as a group while holding widths and 90°/45° rules.
- **Repeated channels:** Lay out matching channels as one block copied at a constant offset, with the same angle, side, and pin or gate assignment. If fixed parts constrain one channel, lay out that channel first and copy it to the freer one. Parts that follow a shared MCU's pins may be mirrored, in MCU pin order. Check with `scripts/board_report.py --pair IC1=IC2 ...` and record why any pair differs.
- **Low-voltage-only `0 Ω` jumpers:** Only low-voltage nets may use `0 Ω` jumper resistors (never high-voltage or isolation nets), and only after explicit user approval. Synchronize approved jumper or footprint changes across schematic, PCB, and BOM together.

### Silkscreen Placement

- **Reference designators, polarity marks, and board text:** Read [`references/silkscreen.md`](references/silkscreen.md) before placing, editing, scripting, or reviewing `F.Silkscreen` / `B.Silkscreen` text, font limits, reading angles, clearances, or `.kicad_pro` `min_silk_clearance` checks.

## 3. Architecture-Specific Rules

- **Four-layer power boards:** Read [`references/power-4layer.md`](references/power-4layer.md) before routing to assign copper layer roles, reference planes, power/sense priority, and revision-to-revision copper comparisons.
- **Size-preserving layer reduction (e.g., 4-layer to 2-layer):** Read [`references/layer-reduction.md`](references/layer-reduction.md) first; preserve the confirmed original, branch a working copy, map inner-layer replacements, compare full-board DRC per group, and back-annotate approved low-voltage `0 Ω` jumpers via `kicad-schematic`.
- **Front-panel mechanics and cable egress:** Verify cable exit and mating space against physical connector orientation and user-facing sides first; ensure dimensions, thickness, copper weight, and routing match mechanical drawings and fab notes.

## 4. Agent Boundary, Verification, and Sign-Off Handoff

- **Execution mode (the user decides who edits):** The agent may inspect/edit `.kicad_pro` Netclasses/constraints and `.kicad_dru` custom rules, parse `.kicad_pcb` stackup/widths/zones/nets/terminations/silkscreen, and analyze DRC/clearance reports. Component placement, copper routing, and silkscreen edits follow the execution mode the user chooses: read [`execution-modes.md`](../kicad-schematic/references/execution-modes.md) and settle the mode before changing `.kicad_pcb`. **Manual (GUI)** is the default: give coordinate-level recommendations and stop for the user to apply them. In **Auto (Agent)** or **Delegated Design**, work in the isolated workspace and follow [`references/agent-pcb-edit.md`](references/agent-pcb-edit.md).
- **In-progress routing DRC vs. final release sign-off:** After each layout modification, refill zones and run `kicad-release` Sections 2–3 (in-progress CLI DRC `--all-track-errors --schematic-parity --refill-zones` and ERC), requiring **0 DRC errors, 0 unconnected items, 0 schematic-parity mismatches, and 0 ERC errors** alongside pad/via center termination and silkscreen audits. Reserve `kicad-release` Section 4 manufacturing exports for final confirmed-revision sign-off.
- **Before write-back comparison and exception logging:** Before writing a revision back, follow `kicad-release`'s baseline-vs-candidate DRC workflow, run `scripts/routing_audit.py --baseline --strict` (track ends, corners, slivers; explain each retained exception) and, on HV/mains boards, `scripts/clearance_check.py --baseline` (corridor margin), and run `scripts/board_report.py --baseline` to audit width uniformity, via counts, per-net lengths, angle compliance, pad/via centering, via-in-pad wicking, ground pour piece counts/areas, and fixed-part/outline/netlist invariants. It also reports visible RefDes silkscreen with the wrong side, reading angle, or size/stroke (`--silk-height 0.6`, `--silk-stroke 0.1` mm by default). Document routing trade-offs accepted before write-back, zero-margin critical clearances, tried-and-left alternatives (with measurements), and intentional retained exceptions in the project's hardware design notes.
