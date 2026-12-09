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

Launch **1 Claude + 1 Codex** in parallel as background `run_command` tasks using `--profile deep` (`claude-fable-5.2` @ `high` vs `gpt-6.2-astra` @ `high`; use `--allow-git-read` on Claude for git diff/log access; `cli_worker.py` enforces per-backend concurrency = 1):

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

Set `NotificationTimeoutSeconds` to **at least `630`** on both background calls (`claude-fable-5.2` at `high` effort regularly runs 320–350s and can hit the default 300s timeout without `--timeout 600`) and wait for completion notifications rather than polling early.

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
