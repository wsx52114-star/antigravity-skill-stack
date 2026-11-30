---
name: dispatch-lanes
description: Gate, slice, and dispatch multi-lane work through Antigravity's swarm or run_workflow tools with cross-model verification and pre-launch checks.
disable-model-invocation: true
---

# Dispatch Lanes

Gate whether a task genuinely splits into independent lanes, enforce pre-launch guardrails, and dispatch work through Antigravity's `swarm` or `run_workflow` tools with cross-model verification.

## Process

### 1. Fit and primitive gate

Evaluate the task structure before spawning any worker. If the task fails the lane test, route away immediately and stop:

- **Sequential or tightly coupled edits**: stay on `Orchestrator` (Neon planner + Hydrogen executor), a single subagent, or a single agent—parallelizing dependent steps degrades success.
- **Single hard bug, race, or algorithm**: recommend `/boost` paired with `diagnosing-bugs`.
- **Multi-day project with milestone audit gates**: recommend `/teamwork`.
- **Single shared KiCad `.kicad_sch` / `.kicad_pcb` board**: forbid parallel write workers; allow read-only audit or separate independent board directories only, and keep ERC/DRC/parity checks on `kicad-cli`.
- **Fixed repeatable steps with no mid-flight interface negotiation**: select `run_workflow`.
- **Broad disjoint lanes (no shared edited files) or mid-flight interface negotiation**: select `swarm`.

### 2. Select execution mode

Choose one shape that fits the goal (default to **Read-only Audit** on an unfamiliar repository):

- **Read-only Audit**: disjoint read-only auditors plus a cross-model `@verifier` that cross-checks every cited repo-relative path and 1-based line number.
- **Plan-to-Swarm**: consume a settled plan or spec (such as `grill-with-docs` / `to-spec` output), assign one disjoint write lane per file or package, isolate overlapping edits or builds with `workspace: "share"`, enforce objective proof commands (`DONE MEANS`), and forbid deleting assertions or skipping tests.
- **Team of Reviewers**: parallel single-focus read-only reviewers (such as `@security`, `@edge-cases`, `@simplicity`, `@spec`) reporting findings with repo-relative paths and 1-based line numbers; optionally follow with one fixer worker and fresh cross-model re-review until all reviewers approve.
- **Best-of-N / Council of Models**:
  - *Best-of-N*: numbered identical workers in separate `workspace: "share"` working copies competing against an automated test and benchmark suite judged by `@verifier`.
  - *Council of Models*: independent read-only proposals from distinct models scored by fresh blind judges (model names hidden), then merged into one spec.

### 3. Pre-launch stop gate (Mandatory)

Present a compact launch card and wait for explicit user approval before calling `swarm` or starting write-mode `run_workflow`:

- **Primitive and mode**: `swarm` or `run_workflow`, plus the selected mode from Step 2.
- **Lane table**: `@worker` name, `OWNS`, `MUST NOT TOUCH`, and `workspace` (`inherit` for read-only, `share` for overlapping writes/builds).
- **Model allocation**: fast executor (for example Hydrogen) for workers; a different model (for example Carbon where available) for `@verifier` (1 verifier per 2–4 workers).
- **Proof and constraints**: exact `DONE MEANS` command or observable check, evidence format (repo-relative paths + 1-based line numbers), and explicit test protection (no deleting assertions or skipping tests).
- **Quota advisory**: expect ~4–5x single-agent quota consumption; members paused by quota exhaustion do not auto-resume on refresh.

### 4. Dispatch, verify, and clean up

#### When `swarm` is approved

Explicitly invoke the built-in `swarm` tool:

1. Set a short board title with `swarm(action="title", title="...")`, and inspect available models via `swarm(action="models")` if pinning non-default models.
2. Spawn each lane worker and cross-model `@verifier` via `swarm(action="add", name="...", model="...", workspace="...", brief="...")`.
   - Every public `brief` must state `OWNS`, `MUST NOT TOUCH`, `DONE MEANS`, evidence format (repo-relative paths + 1-based line numbers), and—for write runs—explicit prohibition against deleting assertions or skipping tests.
   - Ensure project `AGENTS.md` is current so workers share a stable cached prefix; pin models via the coordinator's `model` parameter rather than setting `gemini-4-neon` in project `.agents/agents/*.md` frontmatter.
3. Wait for `@verifier` to run the proof command and sign off on all claims before reporting one verified summary to the user.
4. Land all changes from every `workspace: "share"` worker **before** calling `swarm(action="kill", ...)`—removing a worker deletes its working copy.

#### When `run_workflow` is chosen

Read the `run-workflow` skill and run a Python `parallel()` / `pipeline()` workflow with explicit JSON schemas (`workspace="branch"` or `"share"` for isolated parallel writes). Account for fail-fast semantics: if one parallel item fails, peer branches are cancelled immediately.
