---
name: cross-review
description: Run parallel adversarial cross-model review with Claude CLI and Codex CLI on a diff, branch, or critical module, then verify and deduplicate findings on Gemini.
disable-model-invocation: true
---

# Cross-Model Adversarial Review

Run an independent, adversarial peer review across **Claude CLI** and **Codex CLI** in parallel, then verify every cited issue on Gemini with targeted slice reads. Treat both workers as skeptical auditors hunting bugs rather than general summarizers.

## 1. Scope & Preflight

1. Identify the review target from the user request: working-tree diff (`git status` / `git diff`), commit range (`<base>..HEAD`), or specific critical modules/files.
2. Check both CLI backends without spending quota (`python3` on POSIX where `python` is absent):

```bash
python <cli-offload-dir>/cli-worker/scripts/cli_worker.py --check
```

If either backend is unauthenticated or missing, report the exact status and stop or ask the user before proceeding single-backend.

3. **First-run onboarding**: if `--check` reports `configConfigured: false`, run the one-time model-choice question from the First-Run Onboarding Gate in `plugins/cli-offload/rules/AGENTS.md` (`eco` recommended, `cli-default`, `burn`, or custom)—displaying **only** this review's `deep` tier and resolved models (omit CLI versions, login/auth metadata, and unused tiers)—and persist it with `cli_worker.py --set-config ...` (in read-only Plan Mode, pass the chosen `--preset`/`--model` inline for this review and persist later).
4. **Deep confirmation**: if `config.confirmBeforeDeep` is `true` (default for `eco` and `cli-default`), show **only** the `deep` tier and resolved model + effort for both backends (omit CLI versions, login/auth metadata, and other tiers) and ask once before launching the dual `deep` workers: proceed, downgrade both to `--profile balanced`, or run a single backend. Skip this question when `confirmBeforeDeep` is `false` (`burn` default) or the user already asked for deep models in this turn.

## 2. Build Adversarial Sparse Brief

Construct one shared brief (saved to `<scratch-dir>/cross-review-brief.md` or passed via stdin in Plan Mode) containing:

1. **Sparse pointers only**: target diff command (`git diff ...`), branch range, or repo-relative paths—never paste whole files into Gemini context.
2. **Adversarial rubric**: instruct the reviewer to hunt **counterexamples, race conditions, integer/unit/scaling mismatches, missing fault guards, state-machine deadlocks, security bypasses, and spec drift**. Explicitly ask for bugs and edge cases rather than architecture summaries.
3. **Output contract**:
   - Under **400 words** per reviewer.
   - Rank findings strictly as `High`, `Medium`, or `Low`.
   - Every finding MUST include exact `repo-relative-path:line` citations, trigger condition, and failure impact.
   - End with a 1-line `Verdict: PASS | PASS WITH RISKS | BLOCK` and list any unchecked areas explicitly.

## 3. Parallel Dual-Backend Dispatch

Launch **1 Claude + 1 Codex** in parallel as background `run_command` tasks using `--profile deep` (use `--allow-git-read` on Claude for git diff/log access; `cli_worker.py` enforces per-backend concurrency = 1). `deep` resolves dynamically from the user's preset and config: `eco` runs `claude-opus-5.5` @ `high` vs `gpt-6.2-astra` @ `high`; `burn` runs `claude-fable-5.2` @ `high` vs `gpt-6.2-astra` @ `high` (auto-downgrading to the latest Opus when the local Claude catalog lacks Fable); `cli-default` or per-profile overrides use the models shown in `--check` `profiles.deep`; and a `maxProfile` / `CLI_OFFLOAD_MAX_PROFILE` cap clamps the run (the footer then shows `capped_from=deep`). Report the resolved model, not the tier name:

```bash
python <cli-offload-dir>/cli-worker/scripts/cli_worker.py \
  --backend claude \
  --mode readonly \
  --allow-git-read \
  --profile deep \
  --max-turns 25 \
  --timeout 600 \
  --cwd "<repo-root>" \
  --prompt-file "<scratch-dir>/cross-review-brief.md"
```

```bash
python <cli-offload-dir>/cli-worker/scripts/cli_worker.py \
  --backend codex \
  --mode readonly \
  --profile deep \
  --max-turns 25 \
  --timeout 600 \
  --cwd "<repo-root>" \
  --prompt-file "<scratch-dir>/cross-review-brief.md"
```

Set `NotificationTimeoutSeconds` to **at least `630`** on both background calls (Claude `deep` at `high` effort, especially `claude-fable-5.2`, regularly runs 320–350s and matches the default `--timeout 600`; raise to `--timeout 900` with `NotificationTimeoutSeconds >= 930` for large diffs) and wait for completion notifications rather than polling early.

## 4. Slice Verification & Deduplication (Gemini)

1. For each reported finding, verify the cited file and line range on Gemini using **targeted slice reads** (`read_file` with `StartLine`/`EndLine` ~±20 lines around the citation; expand only when a control-flow trace requires more context).
2. Discard unverified or false-positive claims (note discarded claims briefly if significant).
3. Deduplicate overlapping findings across Claude and Codex and tag each confirmed item:
   - `Verified (Both)` — flagged independently by both models and confirmed in source
   - `Verified (Claude-only)` — caught only by Claude, confirmed in source
   - `Verified (Codex-only)` — caught only by Codex, confirmed in source

## 5. Merged Report & Telemetry

Present the consolidated review in the user's requested language (or Traditional Chinese per global rules):

1. **Overall Verdict** (`PASS` / `PASS WITH RISKS` / `BLOCK`) and top blockers first.
2. **Verified Findings** grouped by severity (`High` / `Medium` / `Low`) with clickable `file://` line citations and source-model tag.
3. **Cost & Telemetry Table** from both `[cli-worker]` footers (`backend`, unified versioned `model` + `effort`, `duration`, `turns`, `tools`, `cost_usd`, `tokens(...)`).
