# Execution Modes: Who Applies a KiCad Change

The user chooses who edits `.kicad_sch` and `.kicad_pcb`. Every change starts from the same **change list**; the mode decides who applies it.

| Mode | The user says, for example | Agent writes to |
| --- | --- | --- |
| **Manual (GUI)** (default) | 「我自己改」, "give me the list" | Nothing. Hand over the change list, stop, then check the files the user saves. |
| **Auto (Agent)** | 「你幫我改」, 「Agent 執行」, "apply it" | An isolated workspace only (Git worktree branch, or whole-project temp copy). The original project changes only after the user reviews the result and says yes to merge-back. |

## Choose the mode

1. Write the change list: item number, reference or net, current state → new state (coordinates, layer, width, angle, value), and the reason. Mark schematic and PCB items separately.
2. Use the mode named in the current request, or a standing `KiCad execution mode:` line in the project's hardware design notes (added only when the user asks for one). If neither exists, show the list and ask one question: Manual (GUI) or Auto (Agent). If the mode is still unspecified or the question goes unanswered, default to **Manual (GUI)**.
3. The choice covers that change list and that task. A new item, a wider scope, or a different fix goes back to the user as an addition to the list. The next task starts again at step 2.

Auto (Agent) never edits the original `.kicad_sch` / `.kicad_pcb` directly and never merges or writes back without the user's explicit approval after review. Each of these needs its own explicit yes, never bundled into Auto: merging or writing back to the original project, `manufacturing/<rev>/` exports, board outline, mounting holes, external connectors, layer count or via spans, `0 Ω` jumpers, edits touching mains or high-voltage (HV) nets (include a measured clearance and creepage comparison against the baseline), changes to `.kicad_pro` or `.kicad_dru` rules, and deleting archives, user files, or Git branches.

`.kicad_pro` and `.kicad_dru` must show an empty diff unless rule changes are explicitly listed on the approved change list. Never silently loosen Netclasses, clearances, creepage, or `ignored_checks` to make DRC pass.

## Auto (Agent) run

Do the steps in order. Each one is done only when its check holds.

### 1. Baseline and isolation path

Treat the files as last saved by the user as the only source, including any GUI edits made since your previous run.

- **Preferred: Git worktree + short-lived branch.** Use it only when ALL of these hold:
  - (a) the repo is on a **named branch** (not detached `HEAD`) with a `HEAD` commit;
  - (b) `git status --porcelain` is clean for the KiCad project directory (no modified or untracked design, library, or config files);
  - (c) no gitignored local libraries or support files (`sym-lib-table`, `fp-lib-table`, local `.kicad_sym` / `.pretty` / 3D models, `.kicad_dru`) are missing from a fresh checkout.
  - If the KiCad project lives in a repo subfolder, work in that matching subfolder inside the worktree.
  - Record the base branch, the base `HEAD` SHA, a hash of `.kicad_sch`, `.kicad_pcb`, `.kicad_pro`, and `.kicad_dru`, and save baseline ERC, DRC, and parity reports.
  - If tracked files have uncommitted GUI edits, do not ignore them silently: `git worktree add` checks out `HEAD`, so those edits would be missing. Ask the user whether to commit a baseline checkpoint first (recommended) or fall back to the temp-copy path.
- **Fallback: whole-project temp copy.** Use it for a folder that is not a Git repo, a repo with no commits, a detached `HEAD`, when untracked or gitignored support files are required, when the step 2 baseline ERC/DRC check diverges, or when the user wants to keep uncommitted GUI edits. Record the same hashes and baseline reports.

### 2. Working copy

- **Worktree:** `git worktree add -b kicad-agent/<change>-<YYYYMMDD> <worktree-path> HEAD`. The checkout keeps the exact basenames, so `${KIPRJMOD}`, sheet paths, `.kicad_pro`, `.kicad_dru`, and `--schematic-parity` still resolve.
- **Temp copy:** copy the whole project (without `archive/` and `manufacturing/`) to an OS temp directory and keep the basenames.

Check: ERC and DRC on the workspace equal the baseline. If they diverge on the worktree path, fall back to the whole-project temp copy.

### 3. Schematic items

Follow [`agent-schematic-edit.md`](agent-schematic-edit.md). Check: ERC is 0 and the netlist difference (`netlist_diff.py`) contains exactly the listed items.

### 4. PCB items

Follow [`agent-pcb-edit.md`](../../kicad-pcb/references/agent-pcb-edit.md). Refill zones and save on the workspace. Check: 0 DRC errors, 0 unconnected, 0 parity, `board_report.py --baseline` shows only listed changes, and `.kicad_pro` and `.kicad_dru` have an empty diff unless rule changes are on the approved change list. For edits touching mains or HV nets, compare measured clearance and creepage against the baseline.

### 5. Look at it

Render or plot the edited area on both sides and open the images. Check: no collisions, stray copper, or covered text that the numbers missed.

### 6. Commit on the branch (worktree path)

Commit only the intended design files: `.kicad_sch`, `.kicad_pcb`, `.kicad_pro`, `.kicad_dru`, and hardware design notes. Never commit `~*.lck`, `*.kicad_prl`, `*-backups/`, `fp-info-cache`, or temp scripts and reports.

### 7. Stop for user review (always)

Give the user the worktree path (or temp-copy path), the branch name, the ERC/DRC/parity counts, the semantic diff (`board_report.py` / `netlist_diff.py`), and the rendered images. A raw `git diff` is noisy on refilled zone polygons, so lead with the semantic diff. Keep the workspace until the user decides. Nothing below happens without an explicit yes.

### 8. Merge-back (only after explicit approval)

Before touching the original project:

- Compare the project files with the step 1 hashes and, in a Git project, confirm the base branch `HEAD` still equals the baseline SHA and the working tree is clean. If anything moved, the user has newer work: stop and redo the change on that version.
- If `~<name>.kicad_sch.lck` or `~<name>.kicad_pcb.lck` exists, the file is open in KiCad. Ask the user to close that editor; never kill KiCad.
- **Never 3-way merge `.kicad_sch` or `.kicad_pcb`.** UUIDs, S-expressions, and zone fills corrupt or silently lose edits.

Then, by path:

- **Worktree:** `git merge --ff-only <agent-branch>`. If the base branch is protected (for example `main`), get approval for that branch first. Rerun ERC, DRC, and parity on the real project. If a gate fails, roll back safely with `git reset --keep <baseline-SHA>` (never `git reset --hard`) and report it. Before `git worktree remove <worktree-path>`, remove any leftover temporary reports, scripts, or stale `~*.lck` files inside the worktree so removal succeeds without `--force`. Delete `<agent-branch>` only with the user's explicit approval.
- **Temp copy:** back up the current files to `archive/<rev>_before_<change>_<YYYYMMDD_HHMM>/` (add a numeric suffix if that folder already exists, so an earlier backup is never overwritten), then copy over only the files that changed. Rerun ERC, DRC, and parity on the real project. If a gate fails, restore the backup and report it.

### 9. Close out

Remove temp files, scripts, and reports from the project tree. Update the hardware design notes. Report each list item as done, changed, or skipped, with the gate counts, the branch or backup path, and a reminder to reopen the files in KiCad.
