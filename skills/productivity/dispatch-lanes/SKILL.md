---
name: dispatch-lanes
description: Gate, slice, and dispatch multi-lane work through Antigravity's swarm or run_workflow tools with optional cross-model verification and pre-launch checks.
disable-model-invocation: true
---

# Dispatch Lanes

Gate whether a task genuinely splits into independent lanes, enforce pre-launch guardrails, and dispatch work through Antigravity's `swarm` or `run_workflow` tools with verified outputs.

## Process

### 1. Fit and primitive gate

Evaluate the task structure before spawning any worker. If the task fails the lane test, route away immediately and stop:

- **Sequential or tightly coupled edits**: stay on a single agent or single subagent—parallelizing dependent steps degrades success.
- **Issue-tracker task graph with blocking edges**: hand off to `implement-spec` instead of ad-hoc lane dispatch.
- **Single hard bug, race, or algorithm**: hand off to `diagnosing-bugs` rather than parallel writers.
- **Single shared KiCad `.kicad_sch` / `.kicad_pcb` board**: allow read-only audit or separate independent board directories only; keep ERC/DRC/parity checks on `kicad-cli`.
- **Fixed repeatable steps with no mid-flight interface negotiation**: select `run_workflow`.
- **Broad disjoint lanes (no shared edited files) or mid-flight interface negotiation**: select `swarm`.

### 2. Select execution mode

Choose one shape that fits the goal (default to **Read-only Audit** on an unfamiliar repository):

- **Read-only Audit**: disjoint read-only auditors (`workspace: "inherit"`) plus `@verifier` cross-checking every cited repo-relative path and 1-based line number.
- **Plan-to-Swarm**: consume a settled plan or spec (such as `grill-with-docs` / `to-spec` output), assign one disjoint write lane per file or package (`workspace: "share"` for separate working copies sharing the repo directory, or `"branch"` for isolated clones), enforce objective proof commands (`DONE MEANS`), and prohibit deleting assertions or skipping tests. Never assign overlapping edited files to parallel writers outside isolated `"branch"` runs.
- **Team of Reviewers**: parallel single-focus read-only reviewers (such as `@security`, `@edge-cases`, `@simplicity`, `@spec`) reporting findings with repo-relative paths and 1-based line numbers; optionally follow with one fixer worker and fresh re-review until reviewers approve.
- **Best-of-N / Council of Models**:
  - *Best-of-N*: numbered identical workers in isolated `"branch"` working copies competing against an automated test and benchmark suite judged by `@verifier`.
  - *Council of Models*: independent read-only proposals from distinct models (only when requested or approved by the user) scored by fresh blind judges, then merged into one spec.

### 3. Pre-launch stop gate (Mandatory)

Present a compact launch card and wait for explicit user approval before calling `swarm` or starting `run_workflow` (in either read-only or write mode):

- **Primitive and mode**: `swarm` or `run_workflow`, plus the selected mode from Step 2.
- **Lane table**: `@worker` name, `OWNS`, `MUST NOT TOUCH`, and `workspace` (`inherit` for read-only, `share` for disjoint parallel working copies, `branch` for isolated clones).
- **Model allocation**: omit `model` in `swarm` by default to inherit the active model; set explicit `model` values (from `swarm(action="models")`) only when the user requests or approves a specific model (such as cross-model `@verifier`, 1 verifier per 2–4 workers). For `run_workflow`, use only valid `agent()` tiers (`inherit`, `flash_lite`, `flash`, `pro`).
- **Proof and constraints**: exact `DONE MEANS` command or observable check, evidence format (repo-relative paths + 1-based line numbers), and explicit test protection (preserve all existing assertions and tests).
- **Quota advisory**: expect ~4–5x single-agent quota consumption; members paused by quota exhaustion do not auto-resume on refresh.

### 4. Dispatch, verify, and clean up

#### When `swarm` is approved

Explicitly invoke the built-in `swarm` tool:

1. Set a short board title with `swarm(action="title", title="...")`, and inspect available models via `swarm(action="models")` only if the user requested non-default model pinning.
2. Spawn each lane worker and `@verifier` via `swarm(action="add", name="...", workspace="...", brief="...")` (adding `model="..."` only if user-approved).
   - Every public `brief` must state `OWNS`, `MUST NOT TOUCH`, `DONE MEANS`, evidence format (repo-relative paths + 1-based line numbers), and—for write runs—explicit prohibition against deleting assertions or skipping tests.
   - Ensure target-project `AGENTS.md` is current so workers share a stable prefix; pin models via the coordinator's `model` parameter rather than setting model names in project `.agents/agents/*.md` frontmatter.
3. Wait for `@verifier` to run the proof command and sign off on all claims before reporting one verified summary to the user. Cap `@verifier` reject-and-fix loops at 2 cycles; if still failing, stop and escalate to the user.
4. Land all changes from every `"share"` or `"branch"` worker **before** calling `swarm(action="kill", ...)`—removing a worker deletes its working copy. If merging a lane encounters conflicts, stop and surface the conflict to the user rather than force-overwriting.

#### When `run_workflow` is approved

Read the `run-workflow` skill and write a Python `parallel()` / `pipeline()` workflow with explicit JSON schemas (`workspace="branch"` or `"share"` for isolated parallel writes). Account for fail-fast semantics: if one parallel item fails, peer branches are cancelled immediately, so report incomplete cancelled lanes and clean up any leftover worktrees or branches before finishing.
