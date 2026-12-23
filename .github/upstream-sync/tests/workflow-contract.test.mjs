import assert from "node:assert/strict";
import { readFileSync, readdirSync } from "node:fs";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";
import { selectSources, sourceById } from "../../skill-sync/sync.mjs";

const repoRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../../..");
const workflowRoot = path.join(repoRoot, ".github/workflows");
const readWorkflow = (file) => readFileSync(path.join(workflowRoot, file), "utf8").replaceAll("\r\n", "\n");
const unified = readWorkflow("sync-skills.yml");
const validation = readWorkflow("validate-antigravity.yml");
const syncJob = unified.slice(unified.indexOf("\n  sync:\n"));

test("one scheduled entry point selects independent source jobs", () => {
  const scheduled = readdirSync(workflowRoot).filter((file) => /^sync-.*\.yml$/.test(file) && /\n  schedule:/.test(readWorkflow(file)));
  assert.deepEqual(scheduled, ["sync-skills.yml"]);
  assert.match(unified, /cron: "0 0 \* \* 1"/);
  assert.match(unified, /fail-fast: false/);
  assert.match(unified, /fromJSON\(needs\.select-sources\.outputs\.sources\)/);
  assert.match(syncJob, /^    needs: select-sources$/m);
  assert.match(syncJob, /^    runs-on: ubuntu-latest$/m);
  assert.match(syncJob, /SOURCE: \$\{\{ matrix\.source \}\}/);
  assert.doesNotMatch(unified, /uses: \.\/\.github\/workflows\/|workflow_call:/);
  for (const source of selectSources()) assert.match(unified, new RegExp(source));
});

test("the unified workflow is the only manual synchronization entry point", () => {
  const syncWorkflows = readdirSync(workflowRoot).filter((file) => /^sync-.*\.yml$/.test(file));
  assert.deepEqual(syncWorkflows.sort(), ["sync-skills.yml"]);
  const workflows = readdirSync(workflowRoot).filter((file) => /\.yml$/.test(file));
  assert.deepEqual(workflows.sort(), ["sync-skills.yml", "validate-antigravity.yml"]);
  assert.match(unified, /workflow_dispatch:/);
  assert.match(unified, /type: choice/);
  assert.match(unified, /default: all/);
  assert.match(unified, /SOURCE: \$\{\{ inputs\.source \|\| 'all' \}\}/);
  assert.match(unified, /matrix --source "\$SOURCE"/);
  for (const source of selectSources()) {
    const config = sourceById(source);
    const lock = JSON.parse(readFileSync(path.join(repoRoot, config.lock), "utf8"));
    assert.equal(lock.repository, config.repository);
    assert.equal(typeof readFileSync(path.join(repoRoot, config.adapter), "utf8"), "string");
  }
});

test("sync matrix job keeps skip, concurrency, token, and review contracts", () => {
  assert.match(unified, /sync-skills-\$\{\{ matrix\.source \}\}/);
  assert.match(unified, /cancel-in-progress: false/);
  assert.match(unified, /node --test/);
  assert.match(unified, /upstream-sync\/validate\.mjs/);
  assert.match(unified, /steps\.upstream\.outputs\.changed == 'true'/);
  assert.match(unified, /steps\.commit\.outputs\.blocked == 'true'/);
  assert.match(unified, /steps\.commit\.outputs\.blocked == 'false'/);
  assert.match(unified, /HAS_SYNC_PR_TOKEN: \$\{\{ secrets\.SYNC_PR_TOKEN != '' \}\}/);
  assert.match(unified, /gh api --method GET/);
  assert.match(unified, /gh api --method POST/);
  assert.match(unified, /Pull request already exists/);
  assert.match(unified, /repos\/\$GITHUB_REPOSITORY\/pulls/);
  assert.match(unified, /GH_TOKEN:\s*\$\{\{ secrets\.SYNC_PR_TOKEN \}\}/);
  assert.match(unified, /Required repository secret SYNC_PR_TOKEN is not configured/);
  assert.doesNotMatch(unified, /pull-requests:\s*write|gh pr create|gh pr merge|--auto(?:\s|$)/m);
  assert.equal((unified.match(/^          GH_TOKEN:/gm) ?? []).length, 1);
  assert.ok(unified.indexOf("GH_TOKEN:") > unified.indexOf("name: Create or update pull request"));
});

test("sync workflow uses least-privilege permissions", () => {
  assert.match(unified, /^permissions:\n  contents: read$/m);
  assert.match(unified, /\n  select-sources:\n    runs-on: ubuntu-latest\n    permissions:\n      contents: read\n/);
  assert.match(syncJob, /^    permissions:\n      contents: write$/m);
  assert.equal((unified.match(/contents: write/g) ?? []).length, 1);
});

function extractJob(workflowText, jobName) {
  const marker = `\n  ${jobName}:\n`;
  const start = workflowText.indexOf(marker);
  assert.ok(start > 0, `Missing job '${jobName}'`);
  const afterStart = start + marker.length;
  const nextMatch = workflowText.slice(afterStart).match(/\n  [a-z0-9-]+:\n/);
  return nextMatch ? workflowText.slice(start, afterStart + nextMatch.index) : workflowText.slice(start);
}

test("validation workflow uses read-only repository permissions and audits Taiwan terminology on Linux", () => {
  assert.match(validation, /permissions:\s*\n\s+contents: read/);
  assert.match(validation, /runs-on: windows-latest/);
  assert.match(validation, /upstream-sync\/validate\.mjs/);
  const linuxValidationJob = extractJob(validation, "validate");
  const linuxJobHeader = linuxValidationJob.slice(0, linuxValidationJob.indexOf("\n    steps:\n"));
  assert.doesNotMatch(linuxJobHeader, /^\s+(?:if|continue-on-error):/m);
  assert.match(
    linuxValidationJob,
    /\n      - name: Audit Taiwan terminology\n        run: python3 skills\/language\/taiwan-term\/scripts\/audit_terms\.py --mode detection --exclude "\.github\/upstream-sync\/tests\/taiwan-terminology\.test\.mjs" --fail-on any(?:\n\s*\n      - name:|\n*$)/,
  );
});
