# Agent Schematic Edits

Read [`execution-modes.md`](execution-modes.md) first; this file covers its step 3. Work on the copy, editing `.kicad_sch` as text with a short script.

## Before editing

- Check each affected pin against the manufacturer's datasheet: pin number, direction, supply domain, absolute maximum ratings. Keep datasheets in the project's `datasheets/` and link them as `${KIPRJMOD}/datasheets/<file>.pdf`.
- List every reference already used, including hidden and DNP parts, before assigning a new one.

## Editing rules

- **Keep the file's form.** Preserve its line endings (KiCad on Windows writes CRLF), indentation, and item order. Normalize line endings in memory and restore them on save.
- **Match exactly once.** Assert that each search string occurs once before replacing it. Stop on zero or several matches.
- **Clone a neighbor for a new part.** Copy a placed symbol with the same library ID. Change the reference, value, position, and field positions. Give the symbol, each pin, and every new wire, label, and junction a fresh UUID. Keep the `instances` project name and sheet path, with the new reference in each instance.
- **Split a wire at the new part.** End both halves exactly on its pin coordinates, stay on the sheet's grid, and label any net that is now separate.
- **Remove whole circuits.** Delete symbols, wires, labels, junctions, and no-connects together, and assert that no wire is left half inside the area. Remove library symbols and netclass patterns that nothing uses any more.
- **Update the words too.** Assembly tables, notes, and title-block text on the sheet often repeat values and references.
- **New net names:** check that a `.kicad_pro` netclass pattern covers them.

## Check

Run the comparison with any Python 3; it needs `kicad-cli`:

```bash
python <skill-dir>/scripts/netlist_diff.py Baseline.kicad_sch Edited.kicad_sch
```

It prints added and removed parts, changed values, footprints and DNP flags, and every net whose pins changed. Compare that output with the change list line by line. A pure drawing cleanup must print no differences.
