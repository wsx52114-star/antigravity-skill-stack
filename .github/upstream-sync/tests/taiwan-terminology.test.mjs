import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import {
  copyFileSync,
  mkdirSync,
  mkdtempSync,
  readFileSync,
  rmSync,
  symlinkSync,
  writeFileSync,
} from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

const repoRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..", "..", "..");
const skillRoot = path.join(repoRoot, "skills", "language", "taiwan-term");
const builder = path.join(skillRoot, "scripts", "build_snapshot.py");
const scanner = path.join(skillRoot, "scripts", "audit_terms.py");
const composer = path.join(
  repoRoot,
  ".github",
  "taiwan-terminology-sync",
  "apply_upstream_snapshot.py",
);
const commit = "d".repeat(40);
const python = process.env.PYTHON ?? (process.platform === "win32" ? "python" : "python3");

function sourceFixture(root) {
  const source = path.join(root, "source");
  const terms = path.join(source, "data", "terminology");
  mkdirSync(terms, { recursive: true });
  writeFileSync(path.join(source, "README.md"), "# Taiwan.md\n");
  writeFileSync(
    path.join(terms, "演算法.yaml"),
    "fork_type: B\ndisplay:\n  taiwan: 演算法\n  china: 算法\ndetection:\n  severity: B\n  false_positives:\n    - pattern: 演算法\n      note: 合法子字串\n",
  );
  writeFileSync(
    path.join(terms, "串列埠.yaml"),
    "fork_type: semantic\ndisplay:\n  taiwan: 串列埠\n  china: 串口\n",
  );
  writeFileSync(
    path.join(terms, "無對應詞.yaml"),
    "fork_type: B\ndisplay:\n  taiwan: 無對應詞\n  china: {}\n",
  );
  return source;
}

function runPython(script, args, cwd, { forceUtf8 = true } = {}) {
  const env = { ...process.env, PYTHONDONTWRITEBYTECODE: "1" };
  if (forceUtf8) env.PYTHONUTF8 = "1";
  else delete env.PYTHONUTF8;
  const result = spawnSync(python, [script, ...args], {
    cwd,
    encoding: "utf8",
    env,
  });
  if (result.error) {
    throw new Error(`Cannot start Python (${python}): ${result.error.message}. Install Python 3.10+ or set PYTHON to its executable path.`);
  }
  return result;
}

test("snapshot and scanner preserve conservative and full review modes", () => {
  const root = mkdtempSync(path.join(tmpdir(), "taiwan-terminology-"));
  try {
    const source = sourceFixture(root);
    const snapshot = path.join(root, "snapshot.json");
    const project = path.join(root, "project");
    mkdirSync(project);
    spawnSync("git", ["init"], { cwd: project });
    writeFileSync(path.join(project, "doc.md"), "算法與演算法，另有串口。\n");
    spawnSync("git", ["add", "doc.md"], { cwd: project });

    const build = runPython(
      builder,
      ["--source-root", source, "--revision", commit, "--output", snapshot],
      root,
    );
    assert.equal(build.status, 0, build.stderr);

    const detection = runPython(
      scanner,
      ["--repo", project, "--snapshot", snapshot, "--mode", "detection", "--format", "json"],
      project,
    );
    assert.equal(detection.status, 0, detection.stderr);
    assert.deepEqual(JSON.parse(detection.stdout).findings.map((item) => item.term), ["算法"]);

    const full = runPython(
      scanner,
      ["--repo", project, "--snapshot", snapshot, "--mode", "full", "--format", "json"],
      project,
    );
    assert.equal(full.status, 0, full.stderr);
    assert.deepEqual(JSON.parse(full.stdout).findings.map((item) => item.term).sort(), ["串口", "算法"]);
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

test("scanner handles UTF-8 without PYTHONUTF8, excludes snapshot by default, and supports subdirs, untracked, non-git, and --fail-on", () => {
  const root = mkdtempSync(path.join(tmpdir(), "taiwan-scanner-edges-"));
  try {
    const source = sourceFixture(root);
    const termsDir = path.join(source, "data", "terminology");
    writeFileSync(
      path.join(termsDir, "伺服器.yaml"),
      "fork_type: A\ndisplay:\n  taiwan: 伺服器\n  china: 服務器\ndetection:\n  severity: A\n  false_positives: []\n",
    );
    writeFileSync(
      path.join(termsDir, "影格.yaml"),
      "fork_type: B\ndisplay:\n  taiwan: 影格\n  china: 幀\n",
    );

    const project = path.join(root, "project");
    const sub = path.join(project, "docs");
    mkdirSync(sub, { recursive: true });
    const inRepoSnapshot = path.join(project, "terminology.snapshot.json");
    const build = runPython(
      builder,
      ["--source-root", source, "--revision", commit, "--output", inRepoSnapshot],
      root,
    );
    assert.equal(build.status, 0, build.stderr);

    // Non-Git directory scan + UTF-8 output without PYTHONUTF8=1 + default snapshot exclusion.
    writeFileSync(path.join(sub, "note.md"), "這裡有服務器和幀。\n");
    const nonGit = runPython(
      scanner,
      ["--repo", project, "--snapshot", inRepoSnapshot, "--mode", "detection", "--format", "text"],
      project,
      { forceUtf8: false },
    );
    assert.equal(nonGit.status, 0, nonGit.stderr);
    assert.match(nonGit.stdout, /docs\/note\.md:1:4 \[A\] 服務器 -> 伺服器/);
    assert.doesNotMatch(nonGit.stdout, /terminology\.snapshot\.json/);

    // --fail-on a returns exit code 1 when severity A finding exists.
    const failOnA = runPython(
      scanner,
      ["--repo", project, "--snapshot", inRepoSnapshot, "--mode", "detection", "--fail-on", "a"],
      project,
      { forceUtf8: false },
    );
    assert.equal(failOnA.status, 1, failOnA.stderr);

    // --min-chars 1 detects single-char terms in full mode.
    const singleChar = runPython(
      scanner,
      ["--repo", project, "--snapshot", inRepoSnapshot, "--mode", "full", "--min-chars", "1", "--format", "json"],
      project,
      { forceUtf8: false },
    );
    assert.equal(singleChar.status, 0, singleChar.stderr);
    assert.ok(JSON.parse(singleChar.stdout).findings.some((item) => item.term === "幀"));

    // Git repo: subdirectory scan, tracked snapshot excluded by default, untracked file via --include-untracked.
    assert.equal(spawnSync("git", ["init", "--quiet"], { cwd: project }).status, 0);
    assert.equal(spawnSync("git", ["add", "terminology.snapshot.json"], { cwd: project }).status, 0);
    const untrackedExcluded = runPython(
      scanner,
      ["--repo", sub, "--snapshot", inRepoSnapshot, "--mode", "detection", "--format", "json", "."],
      sub,
      { forceUtf8: false },
    );
    assert.equal(untrackedExcluded.status, 0, untrackedExcluded.stderr);
    assert.deepEqual(JSON.parse(untrackedExcluded.stdout).findings, []);

    const withUntracked = runPython(
      scanner,
      ["--repo", sub, "--snapshot", inRepoSnapshot, "--mode", "detection", "--include-untracked", "--format", "json", "."],
      sub,
      { forceUtf8: false },
    );
    assert.equal(withUntracked.status, 0, withUntracked.stderr);
    assert.deepEqual(
      JSON.parse(withUntracked.stdout).findings.map((item) => [item.path, item.term]),
      [["docs/note.md", "服務器"]],
    );
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

test("builder handles parenthetical notes, YAML edge cases, and skips note-only entries without crashing", () => {
  const root = mkdtempSync(path.join(tmpdir(), "taiwan-builder-edges-"));
  try {
    const source = sourceFixture(root);
    const terms = path.join(source, "data", "terminology");
    writeFileSync(
      path.join(terms, "窩心.yaml"),
      'fork_type: semantic\ndisplay:\n  taiwan: "窩心（暖心義；南方固有用法）"\n  china: "窩心（部分北方語境為貶義，鬱悶/窩囊之意）"\n',
    );
    writeFileSync(
      path.join(terms, "周邊.yaml"),
      'fork_type: B\ndisplay:\n  taiwan: 周邊\n  china: "谷子（吃谷/谷店）"\n',
    );
    writeFileSync(
      path.join(terms, "串流.yaml"),
      'fork_type: B\ndisplay:\n  taiwan: 串流\n  china: "（數據）流/流媒體"\ndetection:\n  severity: B\n  false_positives: []\n',
    );
    writeFileSync(
      path.join(terms, "無直接對應.yaml"),
      'fork_type: B\ndisplay:\n  taiwan: "八家將"\n  china: "（無直接對應）"\n',
    );
    writeFileSync(
      path.join(terms, "符號斜線.yaml"),
      'fork_type: B\ndisplay:\n  taiwan: "僅斜線"\n  china: "/"\n',
    );
    writeFileSync(
      path.join(terms, "井號字串.yaml"),
      'fork_type: B\ndisplay:\n  taiwan: "C# 語言"\n  china: "C# 语言" # trailing comment\ndetection:\n  severity: A\n  false_positives:\n  - pattern: "C# 語言"\n',
    );

    const output = path.join(root, "snapshot.json");
    const build = runPython(
      builder,
      ["--source-root", source, "--revision", commit, "--output", output],
      root,
    );
    assert.equal(build.status, 0, build.stderr);
    const snapshot = JSON.parse(readFileSync(output, "utf8"));
    const bySource = new Map(snapshot.terms.map((item) => [item.source_file, item]));

    assert.deepEqual(bySource.get("窩心.yaml").china, ["窩心"]);
    assert.deepEqual(bySource.get("窩心.yaml").taiwan, ["窩心"]);
    assert.deepEqual(bySource.get("周邊.yaml").china, ["谷子"]);
    assert.deepEqual(bySource.get("串流.yaml").china, ["數據流", "流", "流媒體"]);
    assert.deepEqual(bySource.get("串流.yaml").detection.false_positives, []);
    assert.equal(bySource.has("無直接對應.yaml"), false);
    assert.equal(bySource.has("符號斜線.yaml"), false);
    assert.deepEqual(bySource.get("井號字串.yaml").china, ["C# 语言"]);
    assert.deepEqual(bySource.get("井號字串.yaml").taiwan, ["C# 語言"]);
    assert.deepEqual(bySource.get("井號字串.yaml").detection.false_positives, ["C# 語言"]);
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

test("composer records a reproducible snapshot and lock, and rejects data directory symlinks", () => {
  const root = mkdtempSync(path.join(tmpdir(), "taiwan-terminology-sync-"));
  try {
    const source = sourceFixture(root);
    const repo = path.join(root, "repo");
    const fixtureSkill = path.join(repo, "skills", "language", "taiwan-term");
    mkdirSync(path.join(fixtureSkill, "scripts"), { recursive: true });
    mkdirSync(path.join(repo, ".github", "taiwan-terminology-sync"), { recursive: true });
    copyFileSync(builder, path.join(fixtureSkill, "scripts", "build_snapshot.py"));

    const result = runPython(
      composer,
      [
        "--repo-root",
        repo,
        "--snapshot-root",
        source,
        "--sha",
        commit,
        "--synced-at",
        "2026-08-14T00:00:00+00:00",
      ],
      root,
    );
    assert.equal(result.status, 0, result.stderr);

    const lock = JSON.parse(
      readFileSync(path.join(repo, ".github", "taiwan-terminology-sync", "upstream-lock.json"), "utf8"),
    );
    const metadata = JSON.parse(
      readFileSync(
        path.join(fixtureSkill, "references", "taiwan-md", "UPSTREAM.json"),
        "utf8",
      ),
    );
    assert.equal(lock.commit, commit);
    assert.equal(lock.terms, 2);
    assert.equal(lock.severity_b, 1);
    assert.equal(lock.snapshot_sha256, metadata.snapshot_sha256);
    const snapshotBytes = readFileSync(path.join(fixtureSkill, "references", "taiwan-md", "terminology.snapshot.json"));
    assert.equal(snapshotBytes.includes(Buffer.from("\r\n")), false, "Snapshot generation must use LF on every OS");

    const linkedSource = path.join(root, "linked-source");
    mkdirSync(linkedSource, { recursive: true });
    writeFileSync(path.join(linkedSource, "README.md"), "# Linked\n");
    symlinkSync(
      path.join(source, "data"),
      path.join(linkedSource, "data"),
      process.platform === "win32" ? "junction" : "dir",
    );
    const symlinkReject = runPython(
      composer,
      ["--repo-root", repo, "--snapshot-root", linkedSource, "--sha", commit],
      root,
    );
    assert.equal(symlinkReject.status, 2);
    assert.match(symlinkReject.stderr, /must not be a symlink/);
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});
