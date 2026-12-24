# High-Voltage, Mains Spacing, and `.kicad_dru` Rules

Read this reference before configuring rules, routing, or auditing any board carrying mains AC, high-voltage DC (> 50 V peak), switching phase nodes, or non-isolated circuits.

## 1. Model Spacing by Potential Node, Not Ad-Hoc Pairs

- **Enumerate operating voltage states first:** Compute the worst-case peak voltage difference (`ΔV`) between every pair of nets across all operating states—including half-bridge phases switching low/high, bootstrap rails (`VB = phase + 15 V`, which swing a full bus voltage away from the DC bus when the low-side switch conducts), open switches/TRIACs blocking full peak mains, buck switch nodes, and HV resistor-divider midpoints.
- **Write `.kicad_dru` rules by potential node:** Group nets that always sit at the same potential into one node and enforce clearance against every other net (`B.NetName != ''` and outside that node). Listing individual pairs misses non-obvious combinations.
- **Place floating near-potential exceptions last:** Pairs with small local `ΔV` inside a high-voltage domain (for example, bootstrap `VB` to its own phase, TRIAC gate to MT1, or buck `FB` to its local `SW` reference) belong in a dedicated near-potential rule at the **end** of `.kicad_dru`, because KiCad evaluates conditions as A/B and B/A and lets the **last matching rule win**.
- **Cover every copper object:** Apply HV/mains clearances to `Track`, `Via`, `Pad`, and `Zone` (both HV/mains pours and ground pours). A `Zone`-only ground-to-mains rule does **not** constrain same-net ground stitching vias—constrain vias and pads explicitly too. Include `Pad` in `edge_clearance` rules so edge-adjacent pads surface rather than hide.

## 2. KiCad 10 `.kicad_dru` and `.kicad_pro` Silent-Failure Traps

- **One bad rule disables the entire `.kicad_dru` silently:** Any S-expression syntax error, unknown field name, invalid operator, or **UTF-8 BOM** causes `kicad-cli pcb drc` to drop **every** custom rule with exit code `0` and empty `stderr`. Save `.kicad_dru` as UTF-8 without BOM, and run [`check_dru.py`](../../kicad-release/scripts/check_dru.py) after every edit to verify KiCad parsed the file and every referenced net name still exists.
- **Use explicit net labels for rule-governed nodes:** KiCad GUI saves clear `.kicad_pro` `netclass_assignments` (use `netclass_patterns` instead). When `.kicad_dru` matches `A.NetName`, schematic re-annotation renames auto-generated nets such as `Net-(R12-Pad2)`, silently disabling those rules. Assign explicit net labels in the schematic to all HV, mains, and rule-critical nodes.
- **Close KiCad GUI before editing `.kicad_pro` or `.kicad_dru`:** Saving in an open GUI session can overwrite externally edited `.kicad_pro` settings (such as minimum copper-to-edge clearance or netclass patterns).

## 3. Measure Actual Copper Beyond DRC

- **DRC = 0 is necessary, not sufficient:** KiCad 10 zone-to-zone DRC is incomplete (empirical tests catch only a subset of zone-to-zone pairs) and single-category violations can truncate at **499**. Refill zones (`--refill-zones --save-board` on an isolated copy) and run [`clearance_check.py`](../scripts/clearance_check.py) with the board's voltage map to measure exact same-layer distances across all tracks, arcs, vias, pads, and filled zones—reporting both **all-copper** and **exposed copper (pad / untented via)** minimums.
- **Compare revisions:** Add `--baseline Old.kicad_pcb [--max-regression 0]` to catch lost HV/mains corridor margin that DRC = 0 still accepts.

## 4. Safety Boundaries and Physical Clearance Checks

- **Distinguish project targets from safety compliance:** Never label a custom prototype clearance target (e.g., `0.50 mm` or `0.80 mm`) as mains-safety compliant. Record package pin-pitch ceilings (where a component's own pads prevent meeting IEC/GB clearance/creepage), non-isolated bring-up restrictions (isolation transformer, differential probe, no direct USB/PC connection), and required protective parts (rated fuse breaking voltage, surge/inrush limiting).
- **Check hardware beyond copper:** Measure clearance from mounting-hole **metal screw head / washer outer diameters** (not only drill edges) to nearby live copper, check HV copper passing beneath cables or FFCs (add keepouts or insulating tape notes), and print an explicit warning on same-outline prototype silkscreen (e.g., `LV/ISOLATED ONLY`) to prevent accidental mains hookup.
