import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

const repoRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..", "..", "..");
const mountPs1 = path.join(repoRoot, "plugins", "mount.ps1");
const mountSh = path.join(repoRoot, "plugins", "mount.sh");
const expectedTarget = path.join(repoRoot, "plugins").replaceAll("\\", "/");

function hasExecutable(cmd, args = ["--version"]) {
  const probe = spawnSync(cmd, args, { encoding: "utf8" });
  return !probe.error && probe.status === 0;
}

const powershellCmd = process.platform === "win32"
  ? (hasExecutable("pwsh") ? "pwsh" : (hasExecutable("powershell", ["-NoProfile", "-Command", "exit 0"]) ? "powershell" : null))
  : null;

test("mount.ps1 creates, preserves, handles pure filenames, and rejects invalid config JSON", { skip: !powershellCmd }, () => {
  const root = mkdtempSync(path.join(tmpdir(), "antigravity-mount-ps1-"));
  try {
    const configPath = path.join(root, "nested", "plugins.json");
    const runPs = (args, cwd = root) => spawnSync(
      powershellCmd,
      ["-NoProfile", "-ExecutionPolicy", "Bypass", "-File", mountPs1, ...args],
      { cwd, encoding: "utf8" },
    );

    const first = runPs(["-ConfigPath", configPath]);
    assert.equal(first.status, 0, first.stderr);
    const created = JSON.parse(readFileSync(configPath, "utf8"));
    assert.deepEqual(created.entries, [{ path: expectedTarget }]);

    // Idempotent re-run preserves existing entries and extra fields.
    writeFileSync(configPath, JSON.stringify({
      theme: "dark",
      entries: [{ path: "C:/other/plugins" }, { path: `${expectedTarget}/` }],
    }));
    const second = runPs(["-ConfigPath", configPath]);
    assert.equal(second.status, 0, second.stderr);
    const merged = JSON.parse(readFileSync(configPath, "utf8"));
    assert.equal(merged.theme, "dark");
    assert.equal(merged.entries.length, 2);

    // Pure filename relative to $PWD works cleanly.
    const pure = runPs(["-ConfigPath", "local-plugins.json"], root);
    assert.equal(pure.status, 0, pure.stderr);
    const localDoc = JSON.parse(readFileSync(path.join(root, "local-plugins.json"), "utf8"));
    assert.deepEqual(localDoc.entries, [{ path: expectedTarget }]);

    // Non-array entries and invalid JSON fail without clobbering.
    const badEntries = path.join(root, "bad-entries.json");
    writeFileSync(badEntries, '{"entries":"oops"}\n');
    const badEntriesRes = runPs(["-ConfigPath", badEntries]);
    assert.notEqual(badEntriesRes.status, 0);
    assert.equal(readFileSync(badEntries, "utf8"), '{"entries":"oops"}\n');

    const badJson = path.join(root, "bad.json");
    writeFileSync(badJson, "{not-json\n");
    const badJsonRes = runPs(["-ConfigPath", badJson]);
    assert.notEqual(badJsonRes.status, 0);
    assert.equal(readFileSync(badJson, "utf8"), "{not-json\n");
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

// On Windows, Git Bash / WSL bash maps paths or lacks matching Python/Node POSIX paths; test mount.sh on POSIX hosts.
test("mount.sh creates, merges idempotently, and rejects invalid config JSON", { skip: process.platform === "win32" || !hasExecutable("bash") }, () => {
  const root = mkdtempSync(path.join(tmpdir(), "antigravity-mount-sh-"));
  try {
    const configPath = path.join(root, "nested", "plugins.json");
    const first = spawnSync("bash", [mountSh, configPath], { encoding: "utf8" });
    assert.equal(first.status, 0, first.stderr);
    const created = JSON.parse(readFileSync(configPath, "utf8"));
    assert.deepEqual(created.entries, [{ path: expectedTarget }]);

    const second = spawnSync("bash", [mountSh, configPath], { encoding: "utf8" });
    assert.equal(second.status, 0, second.stderr);
    assert.equal(JSON.parse(readFileSync(configPath, "utf8")).entries.length, 1);

    const badEntries = path.join(root, "bad-entries.json");
    writeFileSync(badEntries, '{"entries":123}\n');
    const badRes = spawnSync("bash", [mountSh, badEntries], { encoding: "utf8" });
    assert.notEqual(badRes.status, 0);
    assert.equal(readFileSync(badEntries, "utf8"), '{"entries":123}\n');
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});
