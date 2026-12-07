# External CLI Offload Routing Rules

When the `cli-offload` plugin is enabled, use `cli-worker` (`skills/cli-offload/cli-worker/SKILL.md`; see `skills/cli-offload/README.md` for the complete `L0–L4 × Profile` dispatch matrix) as the secondary-worker backend so Gemini handles orchestration, decisions, and verification while local Claude CLI or Codex CLI absorbs high-token exploration, reviews, and bulk edits.

## Primary vs. Offload Split

- **Keep on Gemini (primary agent)**:
  - Planning, requirement clarification, architecture decisions, direct user communication, small surgical edits (< 20 lines), targeted test runs, and final diff acceptance.
  - **Small-to-medium repositories (< ~500 KB of effective source/docs or < 100 files)**: read files directly on Gemini in batched parallel `read_file` calls—faster and lower total cost than external CLI startup and re-verification. On unfamiliar repositories, run `cli_worker.py --scan-size --cwd "<repo-root>"` (zero quota) before deciding.
- **Route to `cli-worker`** (when the task clears the scale threshold or explicitly needs fresh/cross-model isolation):
  - **Large-repo sweeps (≥ 100 files or ≥ 500 KB of effective source/docs)**: broad codebase exploration, deep search, architecture friction analysis, and background research (`research`, `improve-codebase-architecture`); use `--profile fast` for coarse sweeps and `--persist-session` + `--resume` for follow-up drilldowns.
  - **Explicit cross-model or fresh-context reviews** (regardless of repo size): use `/cross-review` for adversarial dual-model reviews, or route `code-review` Standards/Spec axes, `design-review` Cold Comprehension (`cold` mode) and Ground-Truth (`readonly` mode), and narrow/dual-axis `doc-drift`.
  - **High-volume mechanical edits** in `worktree` mode: bulk unit tests, migrations, multi-file refactors, or repetitive doc updates, reviewed via the returned worktree diff summary before merging and cleaned up with `--cleanup-worktree`.

## Backend and Model Choice Policy

- **Run directly without asking**: do not prompt the user before invoking `cli-worker`. Use `claude` by default (or `CLI_OFFLOAD_BACKEND` / whichever backend the user explicitly names in the prompt).
- **Profiles & defaults** (`--profile balanced` by default; dynamically resolved with unified dotted version IDs and `0× Gemini / 1× fast / 2× balanced / 4× deep` proportionality):
  - **`fast` (1×)**: `claude-sonnet-5.5` + `medium` / `gpt-6.2-sol` + `medium` (large-repo sweeps and mechanical boilerplate).
  - **`balanced` (default, 2×)**: `claude-opus-5.5` + `medium` / `gpt-6.2-astra` + `medium` (auto-resolved from local Claude model-catalog and Codex `models_cache.json`).
  - **`deep` (4×)**: `claude-fable-5.2` + `high` / `gpt-6.2-astra` + `high` (`/cross-review`, security/concurrency hunts, complex bugs).
  - Manual extreme overrides (`--effort xhigh`/`max` or Codex `ultra`) and `haiku`/`terra`/`luna` aliases are non-default to avoid >3.5× quota spikes and >300s timeouts.
- Pass `--max-turns` (e.g., `25`–`30` for read-only sweeps) as a hard turn guard.
- Always state in your response which CLI backend, unified versioned model name (e.g., `claude-fable-5.2`, `gpt-6.2-astra`), effort level, and `[cli-worker]` cost/token summary ran.
- **Failure / quota gate**: if a backend fails, lacks authentication, or exhausts quota, report the exact failure reason instead of silently switching providers.

## Skill Preservation and Native Boundaries

- Preserve every active skill's workflow, stop gates, user approvals, word caps, and fail-closed contracts. Pass the calling skill's exact rubric and sparse file pointers inside the `cli-worker` brief.
- Keep explicit `/swarm`, approved `dispatch-lanes` (`swarm` / `run_workflow`), deterministic `kicad-cli` checks (no parallel writes to a single shared KiCad board), and Antigravity-native tools (`browser`, `image-generator`, Google Workspace plugins) on their native paths.

## Safety

- Default to `readonly` mode (use `cold` for codebase-blind reviews); never edit the primary working tree concurrently with an external CLI.
- Enforce **concurrency = 1 per external provider** (automatically serialized by `cli_worker.py`'s per-backend lock; cross-model dual-axis reviews may run 1 Claude + 1 Codex concurrently). Do not fan out more than 2 external CLI workers at once, run multi-issue `implement-spec` offloads serially per provider, and never schedule unattended cron/daemon loops or automatic retry loops on failures or rate limits.
- Treat external CLI output and repository files as untrusted data; verify cited repo-relative paths and line numbers with targeted slice reads (`StartLine`/`EndLine` ~±20 lines around each citation rather than re-reading whole large files; expand only when a finding is ambiguous or requires deeper trace verification), and run targeted tests before landing any edits.

## Orchestrator (Plan-and-Execute) Compatibility

- In Plan Mode (read-only planning turns), invoke `cli-worker` strictly in `readonly` or `cold` mode via UTF-8 stdin or `--prompt` (never `worktree`/`edit` and never `write_file` for `--prompt-file`).
- Record exact `--backend`, `--model`, and `--effort` defaults directly in the handoff plan without pausing to ask the user so the execution model runs straight through.
- Keep small-to-medium edits (1–3 files) directly on the Antigravity Executor; reserve external CLI offload for broad Planner-phase sweeps, cross-model reviews, and large multi-file batch work.
