import assert from "node:assert/strict";
import { chmodSync, mkdirSync, mkdtempSync, readdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { spawn, spawnSync } from "node:child_process";
import { tmpdir } from "node:os";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

const repoRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..", "..", "..");
const workerScript = path.join(
  repoRoot,
  "skills",
  "cli-offload",
  "cli-worker",
  "scripts",
  "cli_worker.py",
);
const python = process.env.PYTHON ?? (process.platform === "win32" ? "python" : "python3");

function wrapScript(dir, name, implPath) {
  if (process.platform === "win32") {
    const cmdPath = path.join(dir, `${name}.cmd`);
    writeFileSync(cmdPath, `@echo off\r\n"${python}" "${implPath}" %*\r\n`, "utf8");
    return cmdPath;
  }
  const shPath = path.join(dir, name);
  writeFileSync(shPath, `#!/usr/bin/env sh\nexec "${python}" "${implPath}" "$@"\n`, "utf8");
  chmodSync(shPath, 0o755);
  return shPath;
}

function makeFakeClaude(dir, { name = "claude" } = {}) {
  mkdirSync(dir, { recursive: true });
  const implPath = path.join(dir, "fake_claude_impl.py");
  writeFileSync(
    implPath,
    `#!/usr/bin/env python3
import json
import os
import sys
import time
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
args = sys.argv[1:]
mode = os.environ.get("FAKE_CLAUDE_MODE", "ok")
trace_file = os.environ.get("FAKE_CLAUDE_TRACE")
sleep_ms = float(os.environ.get("FAKE_SLEEP_MS", "0") or "0")

if args == ["--version"]:
    print("2.1.335 (Claude Code)")
    sys.exit(0)

if args == ["auth", "status"]:
    logged_in = os.environ.get("FAKE_CLAUDE_LOGGED_IN", "1") == "1"
    print(json.dumps({
        "loggedIn": logged_in,
        "authMethod": "claude.ai" if logged_in else None,
        "subscriptionType": "team" if logged_in else None,
        "loginExpiresAt": "2026-12-19T12:19:41.722Z" if logged_in else None,
    }))
    sys.exit(0 if logged_in else 1)

stdin_text = sys.stdin.read()
start_ts = time.time()
if sleep_ms > 0:
    time.sleep(sleep_ms / 1000.0)
end_ts = time.time()
if trace_file:
    Path(trace_file).write_text(
        json.dumps({"argv": args, "stdin": stdin_text, "cwd": os.getcwd(), "start_ts": start_ts, "end_ts": end_ts}, ensure_ascii=False),
        encoding="utf-8",
    )

if mode == "is_error":
    print(json.dumps({
        "type": "result",
        "is_error": True,
        "result": "Mock Claude error response",
        "session_id": "claude-sess-err",
        "duration_ms": 12,
        "num_turns": 1,
        "total_cost_usd": 0.0,
    }, ensure_ascii=False))
    sys.exit(0)

if mode == "exit_fail":
    print("Simulated Claude CLI failure", file=sys.stderr)
    sys.exit(3)

omit_usage = os.environ.get("FAKE_CLAUDE_OMIT_USAGE", "0") == "1"
payload = {
    "type": "result",
    "is_error": False,
    "result": f"Claude回覆: {stdin_text}",
    "session_id": "claude-sess-123",
    "duration_ms": 42,
    "num_turns": 1,
}
if not omit_usage:
    payload["total_cost_usd"] = 0.01
    payload["usage"] = {
        "input_tokens": 120,
        "cache_creation_input_tokens": 2500,
        "cache_read_input_tokens": 18000,
        "output_tokens": 450,
    }
print(json.dumps(payload, ensure_ascii=False))
`,
    "utf8",
  );
  return wrapScript(dir, name, implPath);
}

function makeFakeCodex(dir, { name = "codex" } = {}) {
  mkdirSync(dir, { recursive: true });
  const implPath = path.join(dir, "fake_codex_impl.py");
  writeFileSync(
    implPath,
    `#!/usr/bin/env python3
import json
import os
import sys
import time
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.stderr.reconfigure(encoding="utf-8", errors="replace")
args = sys.argv[1:]
mode = os.environ.get("FAKE_CODEX_MODE", "ok")
trace_file = os.environ.get("FAKE_CODEX_TRACE")
sleep_ms = float(os.environ.get("FAKE_SLEEP_MS", "0") or "0")

if args == ["--version"]:
    print("codex-cli 0.171.0-alpha.13.2")
    sys.exit(0)

if args == ["login", "status"]:
    logged_in = os.environ.get("FAKE_CODEX_LOGGED_IN", "1") == "1"
    if logged_in:
        print("Logged in using ChatGPT", file=sys.stderr)
        sys.exit(0)
    print("Not logged in", file=sys.stderr)
    sys.exit(1)

stdin_text = sys.stdin.read()
start_ts = time.time()
if sleep_ms > 0:
    time.sleep(sleep_ms / 1000.0)
end_ts = time.time()
last_msg_path = None
exec_cwd = None
i = 0
while i < len(args):
    if args[i] == "-o" and i + 1 < len(args):
        last_msg_path = Path(args[i + 1])
        i += 2
    elif args[i] == "-C" and i + 1 < len(args):
        exec_cwd = args[i + 1]
        i += 2
    else:
        i += 1

cwd_entries = sorted(os.listdir(exec_cwd)) if exec_cwd and os.path.isdir(exec_cwd) else None
if trace_file:
    Path(trace_file).write_text(
        json.dumps({
            "argv": args,
            "stdin": stdin_text,
            "cwd": os.getcwd(),
            "exec_cwd": exec_cwd,
            "exec_cwd_entries": cwd_entries,
            "start_ts": start_ts,
            "end_ts": end_ts,
        }, ensure_ascii=False),
        encoding="utf-8",
    )

print(json.dumps({"type": "thread.started", "thread_id": "codex-thread-456"}))

if mode == "json_error":
    print(json.dumps({"type": "error", "message": "Mock Codex JSON error"}))
    print(json.dumps({"type": "turn.failed", "error": {"message": "Turn failed"}}))
    sys.exit(0)

if mode == "exit_fail":
    print("Simulated Codex CLI failure", file=sys.stderr)
    sys.exit(4)

reply = f"Codex回覆: {stdin_text}"
if mode != "skip_last_msg" and last_msg_path is not None:
    last_msg_path.write_text(reply, encoding="utf-8")

print(json.dumps({
    "type": "item.completed",
    "item": {"id": "item-1", "type": "agent_message", "text": reply},
}, ensure_ascii=False))
omit_usage = os.environ.get("FAKE_CODEX_OMIT_USAGE", "0") == "1"
multi_turn = os.environ.get("FAKE_CODEX_MULTI_TURN", "0") == "1"
if omit_usage:
    print(json.dumps({"type": "turn.completed"}))
else:
    print(json.dumps({
        "type": "turn.completed",
        "usage": {"input_tokens": 900, "cached_input_tokens": 5000, "output_tokens": 334},
    }))
    if multi_turn:
        print(json.dumps({
            "type": "turn.completed",
            "usage": {"input_tokens": 100, "cached_input_tokens": 1000, "output_tokens": 66},
        }))
`,
    "utf8",
  );
  return wrapScript(dir, name, implPath);
}

function runWorker(args, { input, env = {} } = {}) {
  return spawnSync(python, ["-B", workerScript, ...args], {
    input,
    encoding: "utf8",
    env: {
      ...process.env,
      PYTHONIOENCODING: "utf-8",
      ...env,
    },
  });
}

test("binary discovery honors explicit path, env vars, and numeric version sorting for Claude and Codex", () => {
  const root = mkdtempSync(path.join(tmpdir(), "cli-offload-disc-"));
  try {
    const fakeHome = path.join(root, "home");
    const extBase = path.join(fakeHome, ".antigravity-ide", "extensions");
    const claudeName = process.platform === "win32" ? "claude.exe" : "claude";
    const codexName = process.platform === "win32" ? "codex.exe" : "codex";
    const mkDummy = (dir, fileName) => {
      mkdirSync(dir, { recursive: true });
      const file = path.join(dir, fileName);
      writeFileSync(file, "dummy", "utf8");
      return file;
    };

    mkDummy(path.join(extBase, "anthropic.claude-code-2.1.9-win32-x64", "resources", "native-binary"), claudeName);
    mkDummy(path.join(extBase, "anthropic.claude-code-2.1.40-win32-x64", "resources", "native-binary"), claudeName);
    const latestClaude = mkDummy(
      path.join(extBase, "anthropic.claude-code-2.1.335-win32-x64", "resources", "native-binary"),
      claudeName,
    );
    const overrideClaude = mkDummy(path.join(root, "override-claude"), claudeName);
    const envClaude = mkDummy(path.join(root, "env-claude"), claudeName);

    const oldMsixRoot = path.join(root, "msix-old");
    const newMsixRoot = path.join(root, "msix-new");
    mkDummy(path.join(oldMsixRoot, "app", "resources"), codexName);
    const latestCodex = mkDummy(path.join(newMsixRoot, "app", "resources"), codexName);
    const overrideCodex = mkDummy(path.join(root, "override-codex"), codexName);
    const envCodex = mkDummy(path.join(root, "env-codex"), codexName);

    const probe = `
import json, pathlib, sys
sys.path.insert(0, ${JSON.stringify(path.dirname(workerScript))})
import cli_worker
home = pathlib.Path(${JSON.stringify(fakeHome)})
msix = [
  ("OpenAI.Codex_26.900.1.0_x64__abc", pathlib.Path(${JSON.stringify(oldMsixRoot)})),
  ("OpenAI.Codex_26.1120.6357.0_x64__abc", pathlib.Path(${JSON.stringify(newMsixRoot)})),
]
print(json.dumps({
  "claude_latest": str(cli_worker.discover_claude_binary(None, home=home, env={"PATH": ""})),
  "claude_env": str(cli_worker.discover_claude_binary(None, home=home, env={"PATH": "", "CLAUDE_BIN": ${JSON.stringify(envClaude)}})),
  "claude_explicit": str(cli_worker.discover_claude_binary(${JSON.stringify(overrideClaude)}, home=home, env={"PATH": "", "CLAUDE_BIN": ${JSON.stringify(envClaude)}})),
  "codex_latest": str(cli_worker.discover_codex_binary(None, home=home, env={"PATH": ""}, msix_packages=msix)),
  "codex_env": str(cli_worker.discover_codex_binary(None, home=home, env={"PATH": "", "CODEX_BIN": ${JSON.stringify(envCodex)}}, msix_packages=msix)),
  "codex_explicit": str(cli_worker.discover_codex_binary(${JSON.stringify(overrideCodex)}, home=home, env={"PATH": "", "CODEX_BIN": ${JSON.stringify(envCodex)}}, msix_packages=msix)),
}))
`;
    const res = spawnSync(python, ["-B", "-c", probe], { encoding: "utf8" });
    assert.equal(res.status, 0, res.stderr || res.error?.message);
    const parsed = JSON.parse(res.stdout);
    assert.equal(path.resolve(parsed.claude_latest), path.resolve(latestClaude));
    assert.equal(path.resolve(parsed.claude_env), path.resolve(envClaude));
    assert.equal(path.resolve(parsed.claude_explicit), path.resolve(overrideClaude));
    assert.equal(path.resolve(parsed.codex_latest), path.resolve(latestCodex));
    assert.equal(path.resolve(parsed.codex_env), path.resolve(envCodex));
    assert.equal(path.resolve(parsed.codex_explicit), path.resolve(overrideCodex));
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

test("--check handles auto dual-backend readiness, stderr ChatGPT auth, API key fallback, and failures", () => {
  const root = mkdtempSync(path.join(tmpdir(), "cli-offload-check-"));
  try {
    const claudeBin = makeFakeClaude(path.join(root, "cbin"));
    const codexBin = makeFakeCodex(path.join(root, "xbin"));

    // Both ready -> selects claude by default
    const bothReady = runWorker(
      ["--backend", "auto", "--claude-bin", claudeBin, "--codex-bin", codexBin, "--check"],
      { env: { FAKE_CLAUDE_LOGGED_IN: "1", FAKE_CODEX_LOGGED_IN: "1", ANTHROPIC_API_KEY: "", OPENAI_API_KEY: "" } },
    );
    assert.equal(bothReady.status, 0, bothReady.stderr);
    const bothJson = JSON.parse(bothReady.stdout);
    assert.equal(bothJson.ok, true);
    assert.equal(bothJson.selectedBackend, "claude");
    assert.equal(bothJson.backends.claude.ok, true);
    assert.equal(bothJson.backends.codex.ok, true);
    assert.equal(bothJson.backends.codex.authMethod, "chatgpt");

    // Claude logged out + Codex logged in -> selects codex
    const codexFallback = runWorker(
      ["--backend", "auto", "--claude-bin", claudeBin, "--codex-bin", codexBin, "--check"],
      { env: { FAKE_CLAUDE_LOGGED_IN: "0", FAKE_CODEX_LOGGED_IN: "1", ANTHROPIC_API_KEY: "", OPENAI_API_KEY: "" } },
    );
    assert.equal(codexFallback.status, 0, codexFallback.stderr);
    const fallbackJson = JSON.parse(codexFallback.stdout);
    assert.equal(fallbackJson.ok, true);
    assert.equal(fallbackJson.selectedBackend, "codex");
    assert.equal(fallbackJson.backends.claude.ok, false);
    assert.equal(fallbackJson.backends.codex.ok, true);

    // Codex logged out with OPENAI_API_KEY set -> ok
    const openaiKey = runWorker(
      ["--backend", "codex", "--codex-bin", codexBin, "--check"],
      { env: { FAKE_CODEX_LOGGED_IN: "0", OPENAI_API_KEY: "sk-openai-test" } },
    );
    assert.equal(openaiKey.status, 0, openaiKey.stderr);
    const openaiKeyJson = JSON.parse(openaiKey.stdout);
    assert.equal(openaiKeyJson.ok, true);
    assert.equal(openaiKeyJson.backends.codex.apiKeyEnvSet, true);

    // Both unavailable -> exit 1
    const noneReady = runWorker(
      ["--backend", "auto", "--claude-bin", path.join(root, "missing1"), "--codex-bin", path.join(root, "missing2"), "--check"],
      { env: { ANTHROPIC_API_KEY: "", OPENAI_API_KEY: "" } },
    );
    assert.equal(noneReady.status, 1);
    assert.equal(JSON.parse(noneReady.stdout).ok, false);

    // Configured model & effort parsed from temporary Claude/Codex config dirs and resilient to malformed files
    const claudeCfgDir = path.join(root, "claude-cfg");
    const codexHomeDir = path.join(root, "codex-cfg");
    mkdirSync(claudeCfgDir, { recursive: true });
    mkdirSync(codexHomeDir, { recursive: true });
    writeFileSync(path.join(claudeCfgDir, "settings.json"), JSON.stringify({ model: "opus" }), "utf8");
    writeFileSync(
      path.join(codexHomeDir, "config.toml"),
      'model = "gpt-6.2-astra"\nmodel_reasoning_effort = "high"\n',
      "utf8",
    );
    writeFileSync(
      path.join(codexHomeDir, "models_cache.json"),
      JSON.stringify({
        models: [
          { slug: "gpt-6-sol", visibility: "list", priority: 7 },
          { slug: "gpt-6.2-sol", visibility: "list", priority: 1 },
          { slug: "gpt-6.10-sol", visibility: "list", priority: 2 },
          { slug: "gpt-7.0-sol", visibility: "hide", priority: 1 },
          { slug: "gpt-6.2-astra", visibility: "list", priority: 2 },
        ],
      }),
      "utf8",
    );
    const configured = runWorker(
      ["--backend", "auto", "--claude-bin", claudeBin, "--codex-bin", codexBin, "--check"],
      {
        env: {
          FAKE_CLAUDE_LOGGED_IN: "1",
          FAKE_CODEX_LOGGED_IN: "1",
          CLAUDE_CONFIG_DIR: claudeCfgDir,
          CODEX_HOME: codexHomeDir,
        },
      },
    );
    assert.equal(configured.status, 0, configured.stderr);
    const cfgJson = JSON.parse(configured.stdout);
    assert.equal(cfgJson.backends.claude.configuredModel, "opus");
    assert.equal(cfgJson.backends.claude.workerDefaultModel, "opus");
    assert.equal(cfgJson.backends.claude.workerDefaultEffort, "medium");
    assert.equal(cfgJson.backends.codex.configuredModel, "gpt-6.2-astra");
    assert.equal(cfgJson.backends.codex.configuredEffort, "high");
    assert.equal(cfgJson.backends.codex.latestSolModel, "gpt-6.10-sol");
    assert.equal(cfgJson.backends.codex.workerDefaultModel, "gpt-6.10-sol");
    assert.equal(cfgJson.backends.codex.workerDefaultEffort, "medium");

    writeFileSync(path.join(claudeCfgDir, "settings.json"), "{bad json", "utf8");
    writeFileSync(path.join(codexHomeDir, "config.toml"), "invalid === toml", "utf8");
    rmSync(path.join(codexHomeDir, "models_cache.json"), { force: true });
    const malformed = runWorker(
      ["--backend", "auto", "--claude-bin", claudeBin, "--codex-bin", codexBin, "--check"],
      {
        env: {
          FAKE_CLAUDE_LOGGED_IN: "1",
          FAKE_CODEX_LOGGED_IN: "1",
          CLAUDE_CONFIG_DIR: claudeCfgDir,
          CODEX_HOME: codexHomeDir,
        },
      },
    );
    assert.equal(malformed.status, 0, malformed.stderr);
    const malJson = JSON.parse(malformed.stdout);
    assert.equal(malJson.backends.claude.configuredModel, null);
    assert.equal(malJson.backends.codex.configuredModel, null);
    assert.equal(malJson.backends.codex.configuredEffort, null);
    assert.equal(malJson.backends.codex.latestSolModel, null);
    assert.equal(malJson.backends.codex.workerDefaultModel, "default");
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

test("isolation modes and command flags work cleanly for both Claude and Codex", () => {
  const root = mkdtempSync(path.join(tmpdir(), "cli-offload-modes-"));
  try {
    const claudeBin = makeFakeClaude(path.join(root, "cbin"));
    const codexBin = makeFakeCodex(path.join(root, "xbin"));
    const claudeTrace = path.join(root, "claude-trace.json");
    const codexTrace = path.join(root, "codex-trace.json");
    const codexHome = path.join(root, "codex-home");
    const emptyCodexHome = path.join(root, "codex-empty");
    mkdirSync(codexHome, { recursive: true });
    mkdirSync(emptyCodexHome, { recursive: true });
    writeFileSync(
      path.join(codexHome, "models_cache.json"),
      JSON.stringify({
        models: [
          { slug: "gpt-6.1-sol", visibility: "list", priority: 5 },
          { slug: "gpt-6.2-sol", visibility: "list", priority: 1 },
          { slug: "gpt-6.10-sol", visibility: "list", priority: 2 },
          { slug: "gpt-7.0-sol", visibility: "hide", priority: 1 },
        ],
      }),
      "utf8",
    );

    // Claude cold defaults to opus + effort medium & never --bare
    const cCold = runWorker(["--backend", "claude", "--claude-bin", claudeBin, "--mode", "cold", "--prompt", "cold"], {
      env: { FAKE_CLAUDE_TRACE: claudeTrace },
    });
    assert.equal(cCold.status, 0, cCold.stderr);
    let trace = JSON.parse(readFileSync(claudeTrace, "utf8"));
    assert.ok(!trace.argv.includes("--bare"));
    assert.equal(trace.argv[trace.argv.indexOf("--tools") + 1], "");
    assert.equal(trace.argv[trace.argv.indexOf("--model") + 1], "opus");
    assert.equal(trace.argv[trace.argv.indexOf("--effort") + 1], "medium");

    // Claude readonly --allow-git-read + --model default + --effort default + --persist-session
    const cGitRo = runWorker(
      ["--backend", "claude", "--claude-bin", claudeBin, "--mode", "readonly", "--allow-git-read", "--model", "default", "--effort", "default", "--persist-session", "--prompt", "diff"],
      { env: { FAKE_CLAUDE_TRACE: claudeTrace } },
    );
    assert.equal(cGitRo.status, 0, cGitRo.stderr);
    trace = JSON.parse(readFileSync(claudeTrace, "utf8"));
    assert.ok(!trace.argv.includes("--restricted"));
    assert.ok(!trace.argv.includes("--model"));
    assert.ok(!trace.argv.includes("--effort"));
    assert.ok(!trace.argv.includes("--no-session-persistence"));
    assert.ok(trace.argv.includes("--allowedTools"));

    // Claude worktree
    const cWt = runWorker(
      ["--backend", "claude", "--claude-bin", claudeBin, "--mode", "worktree", "--worktree-name", "feat-1", "--prompt", "wt"],
      { env: { FAKE_CLAUDE_TRACE: claudeTrace } },
    );
    assert.equal(cWt.status, 0, cWt.stderr);
    trace = JSON.parse(readFileSync(claudeTrace, "utf8"));
    assert.equal(trace.argv[trace.argv.indexOf("--worktree") + 1], "feat-1");
    assert.equal(trace.argv[trace.argv.indexOf("--permission-mode") + 1], "acceptEdits");

    // Codex cold uses empty temp directory, auto-resolves latest visible sol, and defaults effort to medium
    const xCold = runWorker(
      ["--backend", "codex", "--codex-bin", codexBin, "--mode", "cold", "--cwd", repoRoot, "--prompt", "cold codex"],
      { env: { FAKE_CODEX_TRACE: codexTrace, CODEX_HOME: codexHome } },
    );
    assert.equal(xCold.status, 0, xCold.stderr);
    trace = JSON.parse(readFileSync(codexTrace, "utf8"));
    assert.equal(trace.argv[0], "exec");
    assert.ok(trace.argv.includes("--ephemeral"));
    assert.ok(trace.argv.includes("--skip-git-repo-check"));
    assert.equal(trace.argv[trace.argv.indexOf("-s") + 1], "read-only");
    assert.equal(trace.argv[trace.argv.indexOf("-m") + 1], "gpt-6.10-sol");
    assert.ok(trace.argv.includes("model_reasoning_effort=medium"));
    assert.notEqual(path.resolve(trace.exec_cwd), path.resolve(repoRoot));
    assert.deepEqual(trace.exec_cwd_entries, []);

    // Codex --model sol alias resolves to latest sol; --model default --effort default omits -m and -c
    const xSolAlias = runWorker(
      ["--backend", "codex", "--codex-bin", codexBin, "--model", "sol", "--prompt", "sol alias"],
      { env: { FAKE_CODEX_TRACE: codexTrace, CODEX_HOME: codexHome } },
    );
    assert.equal(xSolAlias.status, 0, xSolAlias.stderr);
    trace = JSON.parse(readFileSync(codexTrace, "utf8"));
    assert.equal(trace.argv[trace.argv.indexOf("-m") + 1], "gpt-6.10-sol");

    const xOmit = runWorker(
      ["--backend", "codex", "--codex-bin", codexBin, "--model", "default", "--effort", "default", "--prompt", "omit"],
      { env: { FAKE_CODEX_TRACE: codexTrace, CODEX_HOME: codexHome } },
    );
    assert.equal(xOmit.status, 0, xOmit.stderr);
    trace = JSON.parse(readFileSync(codexTrace, "utf8"));
    assert.ok(!trace.argv.includes("-m"));
    assert.ok(!trace.argv.includes("-c"));

    // Codex worktree + --effort max -> xhigh + missing models_cache.json omits -m cleanly
    const xWt = runWorker(
      [
        "--backend", "codex", "--codex-bin", codexBin,
        "--mode", "worktree", "--worktree-name", "codex-wt",
        "--effort", "max", "--append-system-prompt", "Rule X", "--prompt", "wt task",
      ],
      { env: { FAKE_CODEX_TRACE: codexTrace, CODEX_HOME: emptyCodexHome } },
    );
    assert.equal(xWt.status, 0, xWt.stderr);
    trace = JSON.parse(readFileSync(codexTrace, "utf8"));
    assert.ok(trace.argv.includes("--worktree"));
    assert.equal(trace.argv[trace.argv.indexOf("-s") + 1], "workspace-write");
    assert.ok(trace.argv.includes("model_reasoning_effort=xhigh"));
    assert.ok(!trace.argv.includes("-m"));
    assert.match(trace.stdin, /^\[Additional Instructions\]\nRule X\n\n\[Task\]\nwt task$/);

    // Codex resume omits -C and -s
    const xResume = runWorker(
      ["--backend", "codex", "--codex-bin", codexBin, "--cwd", repoRoot, "--resume", "thread-99", "--prompt", "follow up"],
      { env: { FAKE_CODEX_TRACE: codexTrace } },
    );
    assert.equal(xResume.status, 0, xResume.stderr);
    trace = JSON.parse(readFileSync(codexTrace, "utf8"));
    assert.equal(trace.argv[0], "exec");
    assert.equal(trace.argv[1], "resume");
    assert.ok(!trace.argv.includes("-C"));
    assert.ok(!trace.argv.includes("-s"));
    assert.ok(trace.argv.includes("thread-99"));

    // Invalid worktree rejected with exit 2
    assert.equal(runWorker(["--backend", "codex", "--codex-bin", codexBin, "--mode", "worktree", "--prompt", "bad"]).status, 2);
    assert.equal(runWorker(["--backend", "claude", "--claude-bin", claudeBin, "--mode", "worktree", "--worktree-name", "../bad", "--prompt", "bad"]).status, 2);
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

test("UTF-8 Traditional Chinese roundtrip, output extraction, and error propagation work for both backends", () => {
  const root = mkdtempSync(path.join(tmpdir(), "cli-offload-utf8-"));
  try {
    const claudeBin = makeFakeClaude(path.join(root, "cbin"));
    const codexBin = makeFakeCodex(path.join(root, "xbin"));
    const promptText = "繁體中文測試：請審查元件與記憶體管理";
    const promptFile = path.join(root, "prompt.md");
    writeFileSync(promptFile, promptText, "utf8");

    // Claude text + json
    const cText = runWorker(["--backend", "claude", "--claude-bin", claudeBin, "--format", "text"], { input: promptText });
    assert.equal(cText.status, 0, cText.stderr);
    assert.equal(cText.stdout.trim(), `Claude回覆: ${promptText}`);
    assert.match(cText.stderr, /\[cli-worker\] backend=claude ok=True/);

    const cErr = runWorker(["--backend", "claude", "--claude-bin", claudeBin, "--prompt", "err", "--format", "json"], {
      env: { FAKE_CLAUDE_MODE: "is_error" },
    });
    assert.equal(cErr.status, 1);
    assert.equal(JSON.parse(cErr.stdout).ok, false);

    // Codex prompt-file + JSON format + -o last message
    const xJson = runWorker(
      ["--backend", "codex", "--codex-bin", codexBin, "--prompt-file", promptFile, "--format", "json"],
    );
    assert.equal(xJson.status, 0, xJson.stderr);
    const xOut = JSON.parse(xJson.stdout);
    assert.equal(xOut.ok, true);
    assert.equal(xOut.backend, "codex");
    assert.equal(xOut.result, `Codex回覆: ${promptText}`);
    assert.equal(xOut.session_id, "codex-thread-456");

    // Codex fallback to JSONL agent_message when -o file is absent
    const xFallback = runWorker(
      ["--backend", "codex", "--codex-bin", codexBin, "--format", "text"],
      { input: promptText, env: { FAKE_CODEX_MODE: "skip_last_msg" } },
    );
    assert.equal(xFallback.status, 0, xFallback.stderr);
    assert.equal(xFallback.stdout.trim(), `Codex回覆: ${promptText}`);

    // Codex JSON error event + non-zero exit propagation
    const xJsonErr = runWorker(["--backend", "codex", "--codex-bin", codexBin, "--prompt", "err", "--format", "json"], {
      env: { FAKE_CODEX_MODE: "json_error" },
    });
    assert.equal(xJsonErr.status, 1);
    assert.equal(JSON.parse(xJsonErr.stdout).is_error, true);

    const xFail = runWorker(["--backend", "codex", "--codex-bin", codexBin, "--prompt", "crash"], {
      env: { FAKE_CODEX_MODE: "exit_fail" },
    });
    assert.equal(xFail.status, 1);
    assert.match(xFail.stderr, /Simulated Codex CLI failure/);
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

function spawnWorkerAsync(args, { env = {} } = {}) {
  return new Promise((resolve, reject) => {
    const child = spawn(python, ["-B", workerScript, ...args], {
      env: {
        ...process.env,
        PYTHONIOENCODING: "utf-8",
        ...env,
      },
      stdio: ["ignore", "pipe", "pipe"],
    });
    let stdout = "";
    let stderr = "";
    child.stdout.setEncoding("utf8");
    child.stderr.setEncoding("utf8");
    child.stdout.on("data", (chunk) => { stdout += chunk; });
    child.stderr.on("data", (chunk) => { stderr += chunk; });
    child.on("error", reject);
    child.on("close", (status) => resolve({ status, stdout, stderr }));
  });
}

test("per-backend concurrency lock serializes same provider, allows cross-provider overlap, and times out cleanly", async () => {
  const root = mkdtempSync(path.join(tmpdir(), "cli-offload-lock-"));
  try {
    const claudeBin = makeFakeClaude(path.join(root, "cbin"));
    const codexBin = makeFakeCodex(path.join(root, "xbin"));
    const lockDir = path.join(root, "locks");

    // 1) Two concurrent claude workers serialize cleanly (non-overlapping intervals)
    const cTrace1 = path.join(root, "c-trace-1.json");
    const cTrace2 = path.join(root, "c-trace-2.json");
    const [cRes1, cRes2] = await Promise.all([
      spawnWorkerAsync(
        ["--backend", "claude", "--claude-bin", claudeBin, "--lock-dir", lockDir, "--prompt", "one"],
        { env: { FAKE_CLAUDE_TRACE: cTrace1, FAKE_SLEEP_MS: "350" } },
      ),
      spawnWorkerAsync(
        ["--backend", "claude", "--claude-bin", claudeBin, "--lock-dir", lockDir, "--prompt", "two"],
        { env: { FAKE_CLAUDE_TRACE: cTrace2, FAKE_SLEEP_MS: "350" } },
      ),
    ]);
    assert.equal(cRes1.status, 0, cRes1.stderr);
    assert.equal(cRes2.status, 0, cRes2.stderr);
    const intervals = [
      JSON.parse(readFileSync(cTrace1, "utf8")),
      JSON.parse(readFileSync(cTrace2, "utf8")),
    ].sort((a, b) => a.start_ts - b.start_ts);
    assert.ok(
      intervals[0].end_ts <= intervals[1].start_ts + 0.02,
      `Expected serialized claude execution, got ${JSON.stringify(intervals)}`,
    );

    // 2) One claude + one codex worker run concurrently (overlapping intervals)
    const crossC = path.join(root, "cross-c.json");
    const crossX = path.join(root, "cross-x.json");
    const [crossCRes, crossXRes] = await Promise.all([
      spawnWorkerAsync(
        ["--backend", "claude", "--claude-bin", claudeBin, "--lock-dir", lockDir, "--prompt", "c"],
        { env: { FAKE_CLAUDE_TRACE: crossC, FAKE_SLEEP_MS: "400" } },
      ),
      spawnWorkerAsync(
        ["--backend", "codex", "--codex-bin", codexBin, "--lock-dir", lockDir, "--prompt", "x"],
        { env: { FAKE_CODEX_TRACE: crossX, FAKE_SLEEP_MS: "400" } },
      ),
    ]);
    assert.equal(crossCRes.status, 0, crossCRes.stderr);
    assert.equal(crossXRes.status, 0, crossXRes.stderr);
    const tC = JSON.parse(readFileSync(crossC, "utf8"));
    const tX = JSON.parse(readFileSync(crossX, "utf8"));
    assert.ok(
      Math.max(tC.start_ts, tX.start_ts) < Math.min(tC.end_ts, tX.end_ts),
      `Expected cross-provider overlap, got claude=${JSON.stringify(tC)} codex=${JSON.stringify(tX)}`,
    );

    // 3) Lock timeout returns exit 124 and JSON error payload
    const holderTrace = path.join(root, "holder.json");
    const holderPromise = spawnWorkerAsync(
      ["--backend", "claude", "--claude-bin", claudeBin, "--prompt", "hold"],
      { env: { FAKE_CLAUDE_TRACE: holderTrace, FAKE_SLEEP_MS: "800", CLI_OFFLOAD_LOCK_DIR: lockDir } },
    );
    await new Promise((r) => setTimeout(r, 150));
    const waiterRes = await spawnWorkerAsync(
      ["--backend", "claude", "--claude-bin", claudeBin, "--lock-timeout", "0.15", "--format", "json", "--prompt", "wait"],
      { env: { CLI_OFFLOAD_LOCK_DIR: lockDir } },
    );
    const holderRes = await holderPromise;
    assert.equal(holderRes.status, 0, holderRes.stderr);
    assert.equal(waiterRes.status, 124, waiterRes.stderr);
    const waiterJson = JSON.parse(waiterRes.stdout);
    assert.equal(waiterJson.ok, false);
    assert.match(waiterJson.stderr, /concurrency lock/);
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

test("cost and token usage dashboard formats cleanly for Claude, Codex, multi-turn Codex, and missing telemetry", () => {
  const root = mkdtempSync(path.join(tmpdir(), "cli-offload-telemetry-"));
  try {
    const claudeBin = makeFakeClaude(path.join(root, "cbin"));
    const codexBin = makeFakeCodex(path.join(root, "xbin"));

    // 1) Claude text & json with usage + cost_usd
    const cText = runWorker(["--backend", "claude", "--claude-bin", claudeBin, "--format", "text", "--prompt", "ok"]);
    assert.equal(cText.status, 0, cText.stderr);
    assert.match(cText.stderr, /cost_usd=0\.0100\s+tokens\(in=120,cache_write=2500,cache_read=18000,out=450\)/);

    const cJson = runWorker(["--backend", "claude", "--claude-bin", claudeBin, "--format", "json", "--prompt", "ok"]);
    assert.equal(cJson.status, 0, cJson.stderr);
    const cOut = JSON.parse(cJson.stdout);
    assert.equal(cOut.total_cost_usd, 0.01);
    assert.deepEqual(cOut.usage, {
      input_tokens: 120,
      cache_read_tokens: 18000,
      cache_creation_tokens: 2500,
      output_tokens: 450,
    });

    // 2) Claude missing usage & cost fallback
    const cNoUsageText = runWorker(
      ["--backend", "claude", "--claude-bin", claudeBin, "--format", "text", "--prompt", "no-usage"],
      { env: { FAKE_CLAUDE_OMIT_USAGE: "1" } },
    );
    assert.equal(cNoUsageText.status, 0, cNoUsageText.stderr);
    assert.match(cNoUsageText.stderr, /cost_usd=n\/a\s+tokens=n\/a/);

    const cNoUsageJson = runWorker(
      ["--backend", "claude", "--claude-bin", claudeBin, "--format", "json", "--prompt", "no-usage"],
      { env: { FAKE_CLAUDE_OMIT_USAGE: "1" } },
    );
    assert.equal(cNoUsageJson.status, 0, cNoUsageJson.stderr);
    const cNoOut = JSON.parse(cNoUsageJson.stdout);
    assert.equal(cNoOut.total_cost_usd, null);
    assert.equal(cNoOut.usage, null);

    // 3) Codex single-turn text & json (with wall-clock duration fallback)
    const xText = runWorker(["--backend", "codex", "--codex-bin", codexBin, "--format", "text", "--prompt", "ok"]);
    assert.equal(xText.status, 0, xText.stderr);
    assert.match(xText.stderr, /duration=\d+ms\s+turns=1\s+cost_usd=n\/a\s+tokens\(in=900,cache_read=5000,out=334\)/);

    // 4) Codex multi-turn aggregation
    const xMultiText = runWorker(
      ["--backend", "codex", "--codex-bin", codexBin, "--format", "text", "--prompt", "multi"],
      { env: { FAKE_CODEX_MULTI_TURN: "1" } },
    );
    assert.equal(xMultiText.status, 0, xMultiText.stderr);
    assert.match(xMultiText.stderr, /turns=2\s+cost_usd=n\/a\s+tokens\(in=1000,cache_read=6000,out=400\)/);

    const xMultiJson = runWorker(
      ["--backend", "codex", "--codex-bin", codexBin, "--format", "json", "--prompt", "multi"],
      { env: { FAKE_CODEX_MULTI_TURN: "1" } },
    );
    assert.equal(xMultiJson.status, 0, xMultiJson.stderr);
    const xMultiOut = JSON.parse(xMultiJson.stdout);
    assert.equal(xMultiOut.num_turns, 2);
    assert.equal(typeof xMultiOut.duration_ms, "number");
    assert.deepEqual(xMultiOut.usage, {
      input_tokens: 1000,
      cache_read_tokens: 6000,
      cache_creation_tokens: null,
      output_tokens: 400,
    });

    // 5) Codex missing usage fallback
    const xNoUsageText = runWorker(
      ["--backend", "codex", "--codex-bin", codexBin, "--format", "text", "--prompt", "no-usage"],
      { env: { FAKE_CODEX_OMIT_USAGE: "1" } },
    );
    assert.equal(xNoUsageText.status, 0, xNoUsageText.stderr);
    assert.match(xNoUsageText.stderr, /cost_usd=n\/a\s+tokens=n\/a/);

    const xNoUsageJson = runWorker(
      ["--backend", "codex", "--codex-bin", codexBin, "--format", "json", "--prompt", "no-usage"],
      { env: { FAKE_CODEX_OMIT_USAGE: "1" } },
    );
    assert.equal(xNoUsageJson.status, 0, xNoUsageJson.stderr);
    assert.equal(JSON.parse(xNoUsageJson.stdout).usage, null);
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});
