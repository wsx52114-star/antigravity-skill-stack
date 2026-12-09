---
name: cli-worker
description: Offload large implementations (≥4 files or ≥300 LOC, including greenfield MVPs, multi-module features, large frontends/parsers, refactors, and test suites), large-repo sweeps (≥100 files or ≥500 KB), and fresh/cross-model reviews to local Claude CLI or Codex CLI while Gemini owns planning, contracts, and final verification.
---

# CLI Worker

Delegate large multi-file implementations, fresh-context subagent reviews, and high-token codebase sweeps to local non-interactive Claude CLI (`claude -p`) or Codex CLI (`codex exec`) while keeping planning, architectural contracts, diff review, and final verification on Gemini.

Read scale (`< 100` files & `< 500 KB`) and write scale (`≥ 4` files or `≥ ~300` LOC) are **independent**: keep small-repo reads on batched Gemini `read_file` calls, yet still route large writes, explicit `/cross-review`, and bulk edits to `cli-worker`—while keeping `code-review`, `design-review`, `doc-drift`, `research`, and post-write L3 audits native-first unless explicitly requested or approved by the user.

## 1. Preflight

Before the first dispatch in a session—or after an auth or execution error—check both backends without spending quota (`python3` on POSIX where `python` is absent):

```bash
python <skill-dir>/scripts/cli_worker.py --check
```

For unfamiliar repositories, measure effective source/docs footprint and Git worktree readiness without spending quota before choosing read strategy or write isolation mode:

```bash
python <skill-dir>/scripts/cli_worker.py --scan-size --cwd "<repo-root>"
```

`--scan-size` returns both read footprint (`effectiveFiles`, `effectiveKB`, `recommended`) and Git worktree readiness (`isGitRepo`, `hasHeadCommit`, `dirtyWorkingTree`, `worktreeReady`, `recommendedWriteMode`, `writeModeNote`).

Other zero-quota or diagnostic commands:
- `--stats [--days 30] [--format json]`: inspect local cost, token, duration, and success-rate history from `~/.cache/cli-offload/history.jsonl`.
- `--smoke-test`: run a minimal 1-turn cold probe (`--profile fast --max-turns 2`) after upgrading local Claude CLI or Codex CLI to confirm JSON/usage parsing works.

Completion criterion: `ok: true` with `backends.<name>.ok: true` for the selected CLI. On Windows, prefer native `.exe` binaries over `.cmd`/`.bat` wrappers (which reject shell metacharacters `&|<>^%!"` for BatBadBut safety). If unauthenticated, run `--print-login-cmd` to surface login commands and stop or ask before falling back.

## 2. Default Backend, Profile, and Model Policy

Run direct-offload triggers without pausing to prompt the user (L4 large implementations, L2 large-repo sweeps excluding `research`, and explicit `/cross-review`), while keeping `code-review`, `design-review`, `doc-drift`, `research`, and post-write L3 audits native-first and asking before offloading. Use default backend `claude` (or `CLI_OFFLOAD_BACKEND` / explicit user override) and `--profile balanced` unless overridden. Models resolve dynamically from local catalogs (`~/.claude/cache/model-catalog` + `~/.claude.json` and `$CODEX_HOME/models_cache.json`) and display unified dotted version numbers (`claude-sonnet-5.5`, `claude-opus-5.5`, `claude-fable-5.2`, `gpt-6.2-sol`, `gpt-6.2-astra`) in `[cli-worker]`, `--check`, `history.jsonl`, and `--stats`:

- **Gemini (`0×` external quota)**: owns planning, architectural contracts, `<100`-file & `<500 KB` reads, small surgical edits (`1–3` files AND `<300` LOC), default `code-review`/`design-review`/`doc-drift`/`research`, targeted tests, and final diff verification.
- **`--profile fast` (`1×` offload tier)**: latest `sonnet` (currently `claude-sonnet-5.5`, `--effort medium`) / latest `-sol` (currently `gpt-6.2-sol`, `--effort medium`) — cheap coarse sweeps across `>=100`-file/`>=500 KB` repos and high-volume mechanical tests or boilerplate edits (`medium` avoids low-effort reasoning degradation).
- **`--profile balanced` (default, `2×` offload tier)**: latest `opus` (currently `claude-opus-5.5`, `--effort medium`) / latest `-astra` (currently `gpt-6.2-astra`, `--effort medium`) — L4 feature/core implementations, L2 deep exploration, user-requested/approved `code-review`/`design-review`/`doc-drift` and post-write L3 audits, and multi-file refactoring.
- **`--profile deep` (`4×` offload tier)**: latest `fable` (currently `claude-fable-5.2`, `--effort high`) / latest `-astra` (currently `gpt-6.2-astra`, `--effort high`) — `/cross-review` adversarial dual-model reviews, security/concurrency bug hunts, and critical architecture audits without pushing single-turn Codex runs past 300s.
- **Explicit overrides**: `--model <alias|name|default>` supports family aliases (`fable`, `opus`, `sonnet`, `haiku` on Claude; `astra`, `sol`, `terra`, `luna` on Codex) plus dotted or hyphenated IDs (e.g. `claude-fable-5.2` or `gpt-6.1-terra` for image reviews), `--effort <low|medium|high|xhigh|max|ultra|default>` overrides reasoning depth (`ultra` is Codex-only; reserve manual `xhigh`/`max`/`ultra` with higher `--timeout` for explicit hard cases due to ≥3.5× quota consumption), and `default` omits that CLI flag.
- **Turn and tool caps (`--max-turns <N>`, `--max-tool-calls <N>`)**: enforce hard limits in the stream monitor (`--max-turns` caps unique `message.id` turns on Claude and sets both turn count + a `3x` runaway tool-step safety ceiling on Codex unless `--max-tool-calls` overrides it; `--max-tool-calls` caps tool steps/calls directly on either backend; recommended `--max-turns 25`–`30` for read-only sweeps and `45`–`60` for L4 implementations; exits `125` if exceeded).
- **Failure / quota gate**: If the selected backend fails, is unauthenticated, or exhausts quota, report the exact failure reason instead of switching providers silently.

### Quick Two-Stage Dispatch Matrix (`Task Tier × Profile × Mode`)

| Task Tier | Scope | Profile / Cost Tier | Isolation Mode & Concurrency |
| :--- | :--- | :--- | :--- |
| **L0 Native** | `browser`, `image-generator`, Google Workspace, `kicad-cli`, `/swarm` | Stay on Antigravity native path (`—`) | Native |
| **L1 Direct** | Planning, architecture contracts, `1–3`-file & `<300`-LOC edits, `<100`-file & `<500 KB` reads, default `code-review`/`design-review`/`doc-drift`/`research` (native tools/sub-agents), diff/slice verification, targeted tests | Gemini primary / Executor (`0×`) | Direct workspace |
| **L2 Large Sweep** | `>=100`-file or `>=500 KB` repo exploration / friction analysis (`improve-codebase-architecture`; `research` stays native by default—ask first before offloading internal codebase sweeps) | Coarse scan: `fast` (`1×`); deep trace: `balanced` (`2×`) | 1 worker, `--mode readonly` |
| **L3 Fresh Review** | `/cross-review` (direct); `code-review`, `design-review`, `doc-drift`, and post-write L3 audits (high-risk L4 / large Gemini self-writes) only when explicitly requested or approved by the user (any repo size) | User-approved reviews/audits: `balanced` (`2×`); `/cross-review`: `deep` (`4×`) | Up to 1 Claude + 1 Codex, `cold` or `readonly` |
| **L4 Large Implementation & Bulk Writes** | `>=4` files OR `>= ~300` LOC (greenfield MVPs, multi-module features, large frontends/parsers, refactors, migrations, bulk tests; any repo size) | Mechanical/boilerplate: `fast` (`1×`); feature/core logic: `balanced` (`2×`) | 1 worker, `--mode worktree` (default) or serial `--mode edit` fallback when `worktreeReady: false` / uncommitted scaffold needed |

See [../README.md](../README.md) for the full Traditional Chinese routing guide and model-version reference.

## 3. Select Isolation Mode and Model

Choose the narrowest mode that satisfies the task:

- **`cold`** (`--mode cold`): Codebase-blind execution. Claude runs inside an empty temp directory with `--tools "" --safe-mode --permission-mode plan` (disabling user/project `CLAUDE.md`, skills, installed plugins, hooks, and MCP, plus ignoring `--add-dir`; enterprise admin-managed policies and managed plugin hooks still apply per Claude CLI); Codex runs inside an empty temp directory with `-s read-only` (keep absolute repo paths out of `cold` briefs; prefer Claude for strict zero-tool blind reviews). Use for `design-review` Cold Comprehension or pure text critique.
- **`readonly`** (`--mode readonly`, default): Confined read-only inspection (default Claude uses `--restricted --strict-mcp-config --permission-mode plan`, blocking user/project/local settings & hooks, plugin LSPs, and MCP; `--allow-git-read` retains `--restricted --strict-mcp-config --permission-mode plan` with best-effort git read rules requiring `--no-ext-diff --no-textconv`, denying `--textconv`/`--ext-diff`/`--output*`/`-c`/`--config*`, setting `GIT_OPTIONAL_LOCKS=0`, and overriding `core.fsmonitor`/`core.pager`/`core.hooksPath`—note that Claude's built-in read-only git permissions and repo `.git/config`/`.gitattributes` `filter.*.clean`/`process` are not exhaustively blocked, so avoid `--allow-git-read` on untrusted checkouts with hostile git config; Codex uses `-s read-only`, and `--resume` preserves `sandbox_mode=read-only`).
- **`worktree`** (`--mode worktree --worktree-name <slug>`): Default write isolation for L4 implementations, batch tests, or multi-file refactors when `--scan-size` confirms `worktreeReady: true` (preflight fails fast with exit code `2` if `--cwd` is not a Git repository or lacks a `HEAD` commit). Claude uses `--worktree <name> --permission-mode acceptEdits`; Codex uses `--worktree -s workspace-write` and omits `--ephemeral` as required by Codex CLI, and since Codex rejects `--worktree` on `exec resume`, resume an existing Codex worktree via `--mode edit --cwd <worktree-path> --resume <id>`. Never overlap with primary working-tree edits.
- **`edit`** (`--mode edit`): Strictly serial direct working-tree edits. Automatically authorized as the L4 fallback when `worktreeReady: false` (non-Git folder or 0-commit repo with missing `HEAD`) or when the worker requires uncommitted/untracked scaffold files—Gemini must make zero concurrent working-tree edits and must review `git status`/`git diff` and run targeted tests afterward. Outside that documented L4 fallback, `--mode edit` requires explicit user authorization.

## 4. Dispatch with Sparse Briefs

Pass prompts via a UTF-8 `--prompt-file` (written to the conversation scratch directory) or UTF-8 stdin to avoid shell quoting issues:

```bash
python <skill-dir>/scripts/cli_worker.py \
  --backend claude \
  --mode readonly \
  --profile balanced \
  --max-turns 30 \
  --cwd "<repo-root>" \
  --prompt-file "<scratch-dir>/brief.md"
```

Every brief must include:
1. **Sparse pointers**: repo-relative paths, commit ranges, or diff refs rather than pasting whole files into Gemini context.
2. **Calling-skill contract / architectural invariants**: external CLIs start fresh without Antigravity skills; paste the calling skill's exact rubric (or, for L4 implementations, compact module contracts, interfaces, invariants, and acceptance tests rather than line-by-line code prose), word cap (e.g., under 400 words for reviews), and `path:line` citation format.
3. **Return budget**: request compact structured output so Gemini ingests conclusions rather than raw logs.

- **L4 Implementation Runs**: pass `--timeout 600` (set `NotificationTimeoutSeconds` to **`>= 630`**) and `--max-turns 45`–`60`. Split very large features (`> ~1,500` LOC or distinct backend/frontend tiers) into 2–3 cohesive milestones using `--persist-session` + `--resume` so each milestone stays well within timeout and yields testable checkpoints.
- **Multi-axis reviews**: for user-requested or user-approved external-CLI `code-review` (Standards + Spec), `design-review` (Cold + Ground-Truth), or dual-axis `doc-drift` (all three default to native sub-agents; ask permission first before offloading), launch each axis as a parallel background `run_command` task (either both on the chosen backend or split across Claude and Codex) and wait for completion notifications instead of polling. `cli_worker.py` enforces **per-backend concurrency = 1** via OS file locks (`claude.lock` / `codex.lock`), queuing concurrent calls to the same provider while allowing 1 Claude + 1 Codex in parallel. Never fan out more than 2 concurrent workers, and never schedule unattended loops or automatic retry loops.
- **Background streaming & timeout**: `cli_worker.py` streams events via `Popen` and emits periodic `[cli-worker] progress ...` heartbeats to stderr (`--progress-interval`, default `15`s in text mode, `0` in JSON mode). Even with live heartbeats, set `NotificationTimeoutSeconds` to **at least `330`** for `--timeout 300` (or **`>= 630`** for `--timeout 600`) and wait for completion notifications rather than polling early.
- **Multi-turn investigation (`--persist-session` + `--resume`)**: For deep multi-step investigations on large repos, pass `--persist-session` on the initial broad sweep, then follow up on specific modules using `--resume <session_id>` so the worker reuses its prompt cache instead of re-reading the codebase.

In read-only Plan Mode turns (and before calling `exit_plan_mode`, enforce the Plan-Exit Routing Gate in `plugins/cli-offload/rules/AGENTS.md`): pass Plan Mode briefs via UTF-8 stdin or `--prompt` instead of `--prompt-file`, and restrict Plan Mode dispatches to `readonly` or `cold` mode while scheduling `worktree`/serial-`edit` dispatches directly in the execution plan.

## 5. Verify and Land

- **Read-only / cold outputs**:
  - Verify cited repo-relative paths and line numbers using **targeted slice reads** (`read_file` with `StartLine`/`EndLine` covering ~±20 lines around cited lines) instead of re-reading full multi-hundred-line files into Gemini context; expand only when a citation is ambiguous or needs a deeper control-flow trace.
  - Surface the `[cli-worker]` footer (`cost_usd`, `tokens(...)`, and `tools`) in the response summary alongside backend, resolved model, and effort.
  - Preserve the calling skill's exact headings, stop gates, and non-reranking rules.
- **Worktree & serial edit L4 outputs**:
  - In `--mode worktree`, `cli_worker.py` reports the created worktree path, branch, and `git diff --stat`; inspect the diff, run targeted tests, merge or cherry-pick accepted changes, and clean up with `--list-worktrees` / `--cleanup-worktree <target>` (add `--force` only when discarding unmerged worktree edits).
  - In serial `--mode edit` fallback, inspect `git status` and `git diff` (or targeted slice reads for untracked new files) and run targeted tests on Gemini.
  - **Optional post-write L3 audit (ask first)**: when an L4 implementation touches high-risk logic (**parsers, geometry/math transforms, security/auth/crypto, concurrency, or state machines**) or after large Gemini self-writes (`>= 4` files or `>= ~300` LOC), complete Gemini verification first and ask the user whether to run **1 `--mode readonly --profile balanced`** audit (opposite-provider for high-risk L4 writes; do not auto-dispatch without permission, and if approved while that provider is unavailable/unauthenticated, report the exact failure without silently switching). For routine non-high-risk L4 work, finish with Gemini verification and note optional `/cross-review` at handoff.
- **Fail-closed isolation**: Never simulate a failed cold review (`design-review`, `doc-drift`) inside the primary conversation.
