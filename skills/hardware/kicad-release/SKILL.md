---
name: kicad-release
description: Run KiCad 10 CLI ERC/DRC and schematic-parity gates, audit JSON reports, clean dangling tracks/vias in a working copy, and export Gerber, drill, BOM, and POS manufacturing deliverables.
---

# KiCad Verification and Manufacturing Sign-Off

Applies across five project gates: schematic completion, post-PCB sync, routing completion, pre-release manufacturing sign-off, and hardware bring-up.

## Write and Export Approval Gate

- **Read-only CLI audits** (`sch erc`, `pcb drc --refill-zones` without `--save-board`, writing JSON reports to OS temp directories) may run directly.
- **Mutating operations** (`--save-board`, working-copy trial deletions of tracks/vias, and writing or overwriting `manufacturing/<rev>/` deliverables) require explicit user confirmation of the target revision and backup first. The user's choice of **Auto (Agent)** or **Delegated Design** mode (`kicad-schematic` `references/execution-modes.md`) authorizes isolated worktree/copy edits within the approved scope only; merging or writing back to the original project and `manufacturing/<rev>/` exports each require a separate explicit user yes.

## 1. Five Sign-Off Checkpoints

| Gate | Required Verification |
| --- | --- |
| Schematic complete | Verify power, grounds, connector pinouts, file revisions, symbols/footprints, DNP, and BOM; run CLI ERC, fix all errors, and review warnings. |
| Post-PCB sync | Confirm expected part and net changes; run `--schematic-parity` for logical parity, then verify physical copper and zone connectivity on the PCB. |
| Routing complete | Refill zones after every modification; trial-delete unconnected/dangling items in an isolated working copy, run full DRC, and verify `kicad-pcb` routing rules. |
| Pre-release | Require **0 ERC errors, 0 DRC errors, 0 unconnected items, and 0 parity mismatches**. Clear dangling objects, confirm `kicad-pcb` geometry and silkscreen rules (setting `.kicad_pro` `min_silk_clearance >= 0.05 mm` or running an explicit bounding-box audit plus mirrored back-side visual inspection), and review every warning, exclusion, and ignored check. Record approved exception rationales in the hardware design notes and export from the confirmed revision. |
| Hardware bring-up | Validate mechanical fit, voltage drop, temperature rise, signal integrity, isolation, and function under target loads and conditions. |

## 2. Cross-Platform KiCad 10 CLI Verification

Resolve `kicad-cli` from `PATH` first (Windows fallback: `C:\Program Files\KiCad\10.0\bin\kicad-cli.exe`; macOS fallback: `/Applications/KiCad/KiCad.app/Contents/MacOS/kicad-cli`). Verify `kicad-cli --version` reports major version `10`; if `kicad-cli` is missing or the version differs, report the environment gap and stop before claiming CLI gate compliance. Write transient reports to the OS temp directory (`$env:TEMP` on Windows; `${TMPDIR:-/tmp}` on POSIX) using `--format json`:

```powershell
# PowerShell
$cli = (Get-Command kicad-cli -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Source)
if (-not $cli) { $cli = 'C:\Program Files\KiCad\10.0\bin\kicad-cli.exe' }
& $cli --version
& $cli sch erc --severity-all --format json -o (Join-Path $env:TEMP 'erc.json') 'Board.kicad_sch'
& $cli pcb drc --all-track-errors --severity-all --schematic-parity --refill-zones --format json -o (Join-Path $env:TEMP 'drc.json') 'Board.kicad_pcb'
```

```bash
# POSIX (Linux / WSL / macOS)
kicad-cli --version
kicad-cli sch erc --severity-all --format json -o "${TMPDIR:-/tmp}/erc.json" Board.kicad_sch
kicad-cli pcb drc --all-track-errors --severity-all --schematic-parity --refill-zones --format json -o "${TMPDIR:-/tmp}/drc.json" Board.kicad_pcb
```

- **Saving refilled zones and catching stale fills:** `--refill-zones` refills zones in memory during DRC. When auditing a board saved from KiCad GUI, compare DRC **without** `--refill-zones` against **with** `--refill-zones` to catch stale saved copper fills. Only add `--save-board` (valid only alongside `--refill-zones`) after explicit user confirmation of the target revision and backup.
- **Parallel CLI isolation and strict/unmasked runs:** When running multiple `kicad-cli` checks in parallel (standard DRC, all-`ignore`-switched-to-`warning` DRC, optional stricter-LV staging `.kicad_dru`, and ERC), copy the project into a separate temp directory per job without `*.lck` or `*.kicad_prl` to avoid lock conflicts.
- **Validate `.kicad_dru` after every edit:** A single bad rule, invalid expression, or UTF-8 BOM silently disables the entire `.kicad_dru` file with exit code `0`. Run `scripts/check_dru.py Board.kicad_pcb` (adds a canary rule in an isolated temp copy, verifies KiCad triggers it, and checks that all referenced net names exist on the board).
- **Gate the reports:** Run `scripts/audit_reports.py --erc erc.json --drc drc.json` (`--format json` available). It exits `1` on active errors, unconnected items, parity issues, or a category reaching 499, and lists exclusions and `ignored_checks`; the review of warnings and rationales below still applies.
- **Audit `erc.json`:** Verify zero errors across `sheets[].violations`; review every warning and `ignored_checks` entry and document approved exceptions.
- **Audit `drc.json`:** Verify zero error-level items across `violations`, `unconnected_items`, and `schematic_parity`, and audit remaining warnings and `ignored_checks`. Treat **499 violations** in any category as likely KiCad truncation—fix or narrow before trusting counts. On mains/HV boards, KiCad zone-to-zone DRC is incomplete, so also run `<skills-dir>/kicad-pcb/scripts/clearance_check.py` on a zone-refilled board. Confirm `min_silk_clearance >= 0.05 mm` in `.kicad_pro` (when `0`, KiCad DRC skips silkscreen-to-silkscreen collisions—perform an explicit bounding-box clearance check plus visual inspection).

## 3. Unconnected Items and Dangling Object Cleanup

1. **Establish the baseline before removal.** Before deleting tracks or vias, run KiCad DRC on the unchanged revision with zone refill and schematic parity. Retain the baseline report separately from the candidate report. Use net names, pad numbers, and coordinates to locate candidate objects.
2. **Identify residual objects:** Look for vias reaching only one copper layer (dangling vias) or track segments terminated on only one end (dangling tracks) left behind by re-routing or zone edits.
3. **Trial-delete only in an isolated working copy (with user confirmation):**
   - Use the backed-up, in-project working copy described in `kicad-pcb`. Identify current-sharing and return-path functions before removing copper.
   - Trial-remove one related group at a time, refill zones, and re-run KiCad DRC (`--schematic-parity --refill-zones`). Compare unconnected items, violations, and parity with the baseline, then inspect return paths and zone coverage before accepting the change.
   - If removal breaks a path or leaves copper islands, abort the deletion and re-route with adjacent tracks (or hand coordinates to `kicad-pcb` / KiCad GUI).

## 4. Manufacturing Export and Release Sign-Off

Once all four hard gates equal `0`, geometry/cross-document reviews pass, and the user confirms the target revision and output path, export Gerber, drill, BOM, and POS deliverables from the **same confirmed revision** into a versioned folder (e.g., `manufacturing/<rev>/`). Confirm fab origin, units, and DNP rules before exporting:

```powershell
# PowerShell (POSIX: replace New-Item with `mkdir -p "$out/gerber"` and invoke `kicad-cli`)
$out = 'manufacturing/rev-a'
New-Item -ItemType Directory -Force -Path "$out/gerber" | Out-Null

& $cli pcb export gerbers --board-plot-params --check-zones -o "$out/gerber/" 'Board.kicad_pcb'
& $cli pcb export drill --format excellon -u mm --drill-origin plot --generate-map --generate-report -o "$out/gerber/" 'Board.kicad_pcb'
& $cli pcb export pos --format csv --units mm --use-drill-file-origin --exclude-dnp -o "$out/Board-pos.csv" 'Board.kicad_pcb'
& $cli sch export bom --exclude-dnp -o "$out/Board-bom.csv" 'Board.kicad_sch'
```

Compare the exported reference sets with `scripts/check_bom_pos.py --bom "$out/Board-bom.csv" --pos "$out/Board-pos.csv"`; declare intentional differences with `--bom-only-re` / `--pos-only-re` (whole-reference match, e.g. `H\d+` for mounting holes). Ranges such as `R1-R4` are not expanded.

### Pre-Release Audit and Sign-Off Summary

For a new board, reconcile the approved hardware design notes with the KiCad stackup, fabrication drawing, outline, copper and drill outputs, and fabricator order settings. Inspect each drill span against the approved subset in `kicad-pcb` `references/new-board-planning.md`. Confirm stackup ID, finished thickness, copper weights, critical tolerances, panel requirements, quantity, and quote revision; verify fab minimum solder-mask bridge (whenever `solder_mask_bridge` is ignored), milling vs. V-cut capability (whenever copper approaches the board edge), and physical component ratings (voltage, pin-pitch fit, fuse breaking voltage, inductor saturation current); obtain user approval for any substitution before fabrication.

Record the sign-off summary in the project's hardware design notes (`DESIGN_NOTES.md` or `.agents/docs/hardware-design-notes.md`), including routing trade-offs identified before write-back:
- **Target revision and checked files:** Production vs. prototype identity and `.kicad_sch`, `.kicad_pcb`, `.kicad_pro`, `.kicad_dru` paths.
- **Gate counts:** `ERC Errors`, `DRC Errors`, `Unconnected Items`, `Schematic Parity Issues` (all `0`), plus documented rationales for retained warnings or `ignored_checks`.
- **Geometry and cross-document parity:** Confirmation against `kicad-pcb` Section 2, `references/hv-and-mains.md` (when applicable), and `references/silkscreen.md` (routing angles, pad/via centering, power/Kelvin/ground continuity, measured HV spacing, silkscreen pin-label accuracy, drill-hole clearance & front/mirrored-back inspection), schematic-PCB-BOM-POS alignment (BOM count equals POS count, pure contacts/test points excluded from BOM+POS, mounting holes excluded from POS, flipped parts updated, and via-in-pad plugging/risk noted), and documented rationales for intentional exceptions.
- **Exported deliverables:** Generated Gerber, drill, BOM, and POS paths with origin, unit, and DNP settings.
