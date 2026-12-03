---
name: cli-worker
description: Offload secondary, fresh-context subagent, or high-token-volume work to local Claude CLI or Codex CLI in codebase-blind, read-only, or isolated git worktree modes while keeping orchestration and verification on Gemini.
---

# CLI Worker

Delegate bounded secondary work, fresh-context subagent roles, and high-token codebase sweeps to local non-interactive Claude CLI (`claude -p`) or Codex CLI (`codex exec`) while keeping primary decisions, diff review, and final verification on Gemini.

Keep small-to-medium repositories (< ~500 KB of effective source/docs or tens of files) on direct batched Gemini `read_file` calls unless the task explicitly requires cross-model/fresh-context review (`code-review`, `design-review`, `doc-drift`) or `worktree` bulk edits.

## 1. Preflight

Before the first dispatch in a session—or after an auth or execution error—check both backends without spending quota (`python3` on POSIX where `python` is absent):

```bash
python <skill-dir>/scripts/cli_worker.py --check
```

Completion criterion: `ok: true` with `backends.<name>.ok: true` for the selected CLI. If unauthenticated, run `--print-login-cmd` to surface login commands and stop or ask before falling back.

## 2. Default Backend and Model Policy

Run external CLI offloads directly without pausing to prompt the user, using default backend `claude` (or `CLI_OFFLOAD_BACKEND` / explicit user override):

- **Claude**: defaults to latest `opus` (`--model opus`) with `--effort medium`.
- **Codex**: defaults to the latest `-sol` model auto-resolved from `models_cache.json` (falling back to local Codex CLI default when unavailable) with `--effort medium`.
- **Failure / quota gate**: If the selected backend fails, is unauthenticated, or exhausts quota, report the exact failure reason instead of switching providers silently.

## 3. Select Isolation Mode and Model

Choose the narrowest mode that satisfies the task:

- **`cold`** (`--mode cold`): Physical codebase-blind execution (Claude uses `--tools ""`; Codex runs inside an empty temp workspace with `-s read-only`). Use for `design-review` Cold Comprehension or pure text critique.
- **`readonly`** (`--mode readonly`, default): Confined read-only inspection (Claude uses `--restricted --permission-mode plan`, add `--allow-git-read` for git diffs; Codex uses `-s read-only`).
- **`worktree`** (`--mode worktree --worktree-name <slug>`): High-volume mechanical edits, batch tests, or multi-file refactors isolated in a git worktree (Claude uses `--worktree <name> --permission-mode acceptEdits`; Codex uses `--worktree -s workspace-write`). Never overlap with primary working-tree edits.
- **`edit`** (`--mode edit`): Direct working-tree edits, strictly serial and only with explicit user authorization.

Model and effort overrides (`--model`, `--effort`):
- **Claude**: defaults to `--model opus` and `--effort medium`; pass `--model <alias|name>` or `--model default` (and `--effort <level>` or `--effort default`) when explicitly requested.
- **Codex**: defaults to the latest `-sol` model in `models_cache.json` (`--model sol`) and `--effort medium`; pass `--model <name>` or `--model default` (and `--effort <level>` or `--effort default`) when explicitly requested.

## 4. Dispatch with Sparse Briefs

Pass prompts via a UTF-8 `--prompt-file` (written to the conversation scratch directory) or UTF-8 stdin to avoid shell quoting issues:

```bash
python <skill-dir>/scripts/cli_worker.py \
  --backend claude \
  --mode readonly \
  --cwd "<repo-root>" \
  --prompt-file "<scratch-dir>/brief.md"
```

Every brief must include:
1. **Sparse pointers**: repo-relative paths, commit ranges, or diff refs rather than pasting whole files into Gemini context.
2. **Calling-skill contract**: external CLIs start fresh without Antigravity skills; paste the calling skill's exact rubric, word cap (e.g., under 400 words), and `path:line` citation format.
3. **Return budget**: request compact structured output so Gemini ingests conclusions rather than raw logs.

For multi-axis skills (`code-review` Standards + Spec, `design-review` Cold + Ground-Truth, dual-axis `doc-drift`), launch each axis as a parallel background `run_command` task (either both on the chosen backend or split across Claude and Codex) and wait for completion notifications instead of polling. `cli_worker.py` enforces **per-backend concurrency = 1** via OS file locks (`claude.lock` / `codex.lock`), queuing concurrent calls to the same provider while allowing 1 Claude + 1 Codex in parallel. Never fan out more than 2 concurrent workers, and never schedule unattended loops or automatic retry loops.

- **Background timeout & buffering**: `cli_worker.py` buffers stdout until the external CLI exits, so the background task log stays empty mid-run. Set `NotificationTimeoutSeconds` to **at least `300`** (matching `--timeout` + margin, e.g., `330` for default `--timeout 300`; raise both together for very long sweeps) and wait for completion notifications rather than waking early to poll or inspect an empty task log.

In read-only Plan Mode turns where `write_file` is disabled, pass the brief via UTF-8 stdin or `--prompt` instead of `--prompt-file`, and restrict Plan Mode dispatches to `readonly` or `cold` mode while scheduling `worktree`/`edit` dispatches in the execution plan.

## 5. Verify and Land

- **Read-only / cold outputs**:
  - Verify cited repo-relative paths and line numbers using **targeted slice reads** (`read_file` with `StartLine`/`EndLine` covering ~±20 lines around cited lines) instead of re-reading full multi-hundred-line files into Gemini context; expand only when a citation is ambiguous or needs a deeper control-flow trace.
  - Surface the `[cli-worker]` footer (`cost_usd` and `tokens(...)`) in the response summary alongside backend, resolved model, and effort.
  - Preserve the calling skill's exact headings, stop gates, and non-reranking rules.
- **Worktree outputs**: Inspect `git status` and `git diff` in the worktree, run targeted tests, then merge or cherry-pick accepted changes and clean up the worktree.
- **Fail-closed isolation**: Never simulate a failed cold review (`design-review`, `doc-drift`) inside the primary conversation.
