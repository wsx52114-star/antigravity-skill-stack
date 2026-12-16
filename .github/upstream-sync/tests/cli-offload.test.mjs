import assert from "node:assert/strict";
import { chmodSync, existsSync, mkdirSync, mkdtempSync, readdirSync, readFileSync, realpathSync, rmSync, writeFileSync } from "node:fs";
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
        json.dumps({
            "argv": args,
            "stdin": stdin_text,
            "cwd": os.getcwd(),
            "cwd_entries": sorted(os.listdir(os.getcwd())),
            "git_config_count": os.environ.get("GIT_CONFIG_COUNT"),
            "git_config_key_2": os.environ.get("GIT_CONFIG_KEY_2"),
            "git_optional_locks": os.environ.get("GIT_OPTIONAL_LOCKS"),
            "start_ts": start_ts,
            "end_ts": end_ts,
        }, ensure_ascii=False),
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
turns = int(os.environ.get("FAKE_CLAUDE_TURNS", "1") or "1")
tool_calls = int(os.environ.get("FAKE_CLAUDE_TOOL_CALLS", "0") or "0")
turn_sleep_ms = float(os.environ.get("FAKE_CLAUDE_TURN_SLEEP_MS", "0") or "0")
split_blocks = os.environ.get("FAKE_CLAUDE_SPLIT_BLOCKS", "0") == "1"
partial_stream = os.environ.get("FAKE_CLAUDE_PARTIAL_STREAM", "0") == "1"
hang_after_partial_s = float(os.environ.get("FAKE_CLAUDE_HANG_AFTER_PARTIAL_S", "0") or "0")
spawn_bg_pipe = os.environ.get("FAKE_CLAUDE_SPAWN_BG_PIPE", "0") == "1"
bg_pipe_sleep_s = float(os.environ.get("FAKE_BG_PIPE_SLEEP_S", "5.0") or "5.0")
use_u2028 = os.environ.get("FAKE_CLAUDE_RESULT_U2028", "0") == "1"
stream_model = os.environ.get("FAKE_CLAUDE_STREAM_MODEL", "").strip()

if spawn_bg_pipe:
    import subprocess as _sp
    _sp.Popen([sys.executable, "-c", f"import time; time.sleep({bg_pipe_sleep_s})"], close_fds=False)

init_event = {"type": "system", "subtype": "init", "session_id": "claude-sess-123"}
if stream_model:
    init_event["model"] = stream_model
print(json.dumps(init_event), flush=True)
if partial_stream:
    print(json.dumps({"type": "system", "subtype": "status", "status": "requesting", "session_id": "claude-sess-123"}), flush=True)
    print(json.dumps({"type": "stream_event", "session_id": "claude-sess-123", "event": {"type": "message_start", "message": {"id": "msg_p1", "role": "assistant", "model": stream_model or "claude-sonnet-5-5"}}}), flush=True)
    print(json.dumps({"type": "stream_event", "session_id": "claude-sess-123", "event": {"type": "content_block_start", "index": 0, "content_block": {"type": "thinking", "thinking": ""}}}), flush=True)
    print(json.dumps({"type": "stream_event", "session_id": "claude-sess-123", "event": {"type": "content_block_delta", "index": 0, "delta": {"type": "thinking_delta", "thinking": "x" * 120}}}), flush=True)
    if turn_sleep_ms > 0:
        time.sleep(turn_sleep_ms / 1000.0)
    print(json.dumps({"type": "stream_event", "session_id": "claude-sess-123", "event": {"type": "content_block_stop", "index": 0}}), flush=True)
    print(json.dumps({"type": "assistant", "session_id": "claude-sess-123", "message": {"id": "msg_p1", "role": "assistant", "usage": {"input_tokens": 50, "cache_creation_input_tokens": 100, "cache_read_input_tokens": 400, "output_tokens": 80}, "content": [{"type": "tool_use", "id": "toolu_p1", "name": "Read", "input": {"file_path": "a.py"}}]}}), flush=True)
    # Subagent events with parent_tool_use_id must not increment main turns or overwrite phase
    print(json.dumps({"type": "stream_event", "session_id": "subagent-sess", "parent_tool_use_id": "toolu_p1", "event": {"type": "message_start", "message": {"id": "msg_sub_1", "role": "assistant"}}}), flush=True)
    print(json.dumps({"type": "assistant", "session_id": "subagent-sess", "parent_tool_use_id": "toolu_p1", "message": {"id": "msg_sub_1", "role": "assistant", "content": [{"type": "tool_use", "id": "toolu_sub_1", "name": "Grep", "input": {}}]}}), flush=True)
    print(json.dumps({"type": "user", "session_id": "claude-sess-123", "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "toolu_p1", "content": "ok"}]}}), flush=True)
    print(json.dumps({"type": "stream_event", "session_id": "claude-sess-123", "event": {"type": "message_start", "message": {"id": "msg_p2", "role": "assistant", "model": stream_model or "claude-sonnet-5-5"}}}), flush=True)
    print(json.dumps({"type": "stream_event", "session_id": "claude-sess-123", "event": {"type": "content_block_start", "index": 0, "content_block": {"type": "tool_use", "id": "toolu_p2", "name": "Write", "input": {}}}}), flush=True)
    print(json.dumps({"type": "stream_event", "session_id": "claude-sess-123", "event": {"type": "content_block_delta", "index": 0, "delta": {"type": "input_json_delta", "partial_json": "y" * 250}}}), flush=True)
    if turn_sleep_ms > 0:
        time.sleep(turn_sleep_ms / 1000.0)
    if hang_after_partial_s > 0:
        time.sleep(hang_after_partial_s)
    print(json.dumps({"type": "assistant", "session_id": "claude-sess-123", "message": {"id": "msg_p2", "role": "assistant", "content": [{"type": "tool_use", "id": "toolu_p2", "name": "Write", "input": {"file_path": "out.py", "content": "y"}}]}}), flush=True)
    print(json.dumps({"type": "result", "is_error": False, "result": f"Claude回覆: {stdin_text}", "session_id": "claude-sess-123", "duration_ms": 55, "num_turns": 2}), flush=True)
    sys.exit(0)
for t in range(1, turns + 1):
    if turn_sleep_ms > 0:
        time.sleep(turn_sleep_ms / 1000.0)
    if split_blocks:
        print(json.dumps({
            "type": "assistant",
            "session_id": "claude-sess-123",
            "message": {"id": f"msg_{t}", "role": "assistant", "content": [{"type": "text", "text": f"turn {t}"}]},
        }, ensure_ascii=False), flush=True)
        if t < turns:
            print(json.dumps({
                "type": "assistant",
                "session_id": "claude-sess-123",
                "message": {"id": f"msg_{t}", "role": "assistant", "content": [{"type": "tool_use", "id": f"toolu_{t}", "name": "Read", "input": {"file_path": "README.md"}}]},
            }, ensure_ascii=False), flush=True)
        continue
    content = [{"type": "text", "text": f"turn {t}"}]
    if t < turns or tool_calls > 0:
        count = tool_calls if (t == turns and tool_calls > 0) else 1
        for k in range(count):
            content.append({
                "type": "tool_use",
                "id": f"toolu_{t}_{k}",
                "name": "Read",
                "input": {"file_path": "README.md"},
            })
    print(json.dumps({
        "type": "assistant",
        "session_id": "claude-sess-123",
        "message": {"id": f"msg_{t}", "role": "assistant", "content": content},
    }, ensure_ascii=False), flush=True)

result_str = f"Claude回覆: {stdin_text}"
if use_u2028:
    result_str = f"line1\u2028line2\u2029{stdin_text}"
payload = {
    "type": "result",
    "is_error": False,
    "result": result_str,
    "session_id": "claude-sess-123",
    "duration_ms": 42,
    "num_turns": turns,
}
if not omit_usage:
    payload["total_cost_usd"] = 0.01
    payload["usage"] = {
        "input_tokens": 120,
        "cache_creation_input_tokens": 2500,
        "cache_read_input_tokens": 18000,
        "output_tokens": 450,
    }
print(json.dumps(payload, ensure_ascii=False), flush=True)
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

omit_usage = os.environ.get("FAKE_CODEX_OMIT_USAGE", "0") == "1"
multi_turn = os.environ.get("FAKE_CODEX_MULTI_TURN", "0") == "1"
extra_turns = int(os.environ.get("FAKE_CODEX_TURNS", "1") or "1")
tool_calls = int(os.environ.get("FAKE_CODEX_TOOL_CALLS", "0") or "0")
turn_sleep_ms = float(os.environ.get("FAKE_CODEX_TURN_SLEEP_MS", "0") or "0")
single_turn_tools = int(os.environ.get("FAKE_CODEX_SINGLE_TURN_TOOLS", "0") or "0")
hang_after_tool_s = float(os.environ.get("FAKE_CODEX_HANG_AFTER_TOOL_S", "0") or "0")
omit_item_id = os.environ.get("FAKE_CODEX_OMIT_ITEM_ID", "0") == "1"
use_u2028 = os.environ.get("FAKE_CODEX_RESULT_U2028", "0") == "1"
if use_u2028:
    reply = f"Codex\u2028line2\u2029{stdin_text}"
    if mode != "skip_last_msg" and last_msg_path is not None:
        last_msg_path.write_text(reply, encoding="utf-8")

if single_turn_tools > 0:
    for k in range(single_turn_tools):
        if turn_sleep_ms > 0:
            time.sleep(turn_sleep_ms / 1000.0)
        started_item = {"type": "command_execution"}
        completed_item = {"type": "command_execution", "exit_code": 0}
        if not omit_item_id:
            started_item["id"] = f"st-{k}"
            completed_item["id"] = f"st-{k}"
        print(json.dumps({"type": "item.started", "item": started_item}, ensure_ascii=False), flush=True)
        print(json.dumps({"type": "item.completed", "item": completed_item}, ensure_ascii=False), flush=True)
    print(json.dumps({
        "type": "item.completed",
        "item": {"id": "item-1", "type": "agent_message", "text": reply},
    }, ensure_ascii=False), flush=True)
    print(json.dumps({"type": "turn.completed"}), flush=True)
elif extra_turns > 1:
    for t in range(1, extra_turns + 1):
        if turn_sleep_ms > 0:
            time.sleep(turn_sleep_ms / 1000.0)
        print(json.dumps({"type": "item.started", "item": {"id": f"cmd-{t}", "type": "command_execution"}}, ensure_ascii=False), flush=True)
        print(json.dumps({"type": "item.completed", "item": {"id": f"cmd-{t}", "type": "command_execution", "exit_code": 0}}, ensure_ascii=False), flush=True)
        if omit_usage:
            print(json.dumps({"type": "turn.completed"}), flush=True)
        else:
            print(json.dumps({"type": "turn.completed", "usage": {"input_tokens": 100, "cached_input_tokens": 200, "output_tokens": 50}}), flush=True)
    print(json.dumps({
        "type": "item.completed",
        "item": {"id": "item-1", "type": "agent_message", "text": reply},
    }, ensure_ascii=False), flush=True)
else:
    for k in range(tool_calls):
        print(json.dumps({"type": "item.started", "item": {"id": f"cmd-{k}", "type": "command_execution"}}, ensure_ascii=False), flush=True)
        if hang_after_tool_s > 0:
            time.sleep(hang_after_tool_s)
        print(json.dumps({"type": "item.completed", "item": {"id": f"cmd-{k}", "type": "command_execution", "exit_code": 0}}, ensure_ascii=False), flush=True)
    print(json.dumps({
        "type": "item.completed",
        "item": {"id": "item-1", "type": "agent_message", "text": reply},
    }, ensure_ascii=False), flush=True)
    if omit_usage:
        print(json.dumps({"type": "turn.completed"}), flush=True)
    else:
        print(json.dumps({
            "type": "turn.completed",
            "usage": {"input_tokens": 900, "cached_input_tokens": 5000, "output_tokens": 334},
        }), flush=True)
        if multi_turn:
            print(json.dumps({
                "type": "turn.completed",
                "usage": {"input_tokens": 100, "cached_input_tokens": 1000, "output_tokens": 66},
            }), flush=True)
`,
    "utf8",
  );
  return wrapScript(dir, name, implPath);
}

function makeFakeClaudeConfig(dir) {
  mkdirSync(path.join(dir, "cache", "model-catalog"), { recursive: true });
  writeFileSync(path.join(dir, "settings.json"), JSON.stringify({ model: "opus" }), "utf8");
  writeFileSync(
    path.join(dir, "cache", "model-catalog", "test-cc.json"),
    JSON.stringify({
      version: 2,
      catalog: {
        surface: "cc",
        config: {
          id: "cc",
          models: [
            { id: "claude-opus-5-5", name: "Opus 5.5", section: "main" },
            { id: "claude-fable-5-2", name: "Fable 5.2", section: "main" },
            { id: "claude-sonnet-5-5", name: "Sonnet 5.5", section: "main" },
            { id: "claude-haiku-5-5", name: "Haiku 5.5", section: "main" },
            { id: "claude-fable-5-1", name: "Fable 5.1", section: "overflow" },
            { id: "claude-opus-4-8", name: "Opus 4.8", section: "overflow" },
            { id: "claude-sonnet-4-6", name: "Sonnet 4.6", section: "overflow" },
          ],
        },
      },
    }),
    "utf8",
  );
  return dir;
}

// Nonexistent config path so a host ~/.config/cli-offload/config.json never leaks into tests.
const isolatedConfigFile = path.join(tmpdir(), "cli-offload-test-no-config", "config.json");

function isolatedEnv(env) {
  return {
    ...process.env,
    PYTHONIOENCODING: "utf-8",
    CLI_OFFLOAD_NO_HISTORY: "1",
    CLI_OFFLOAD_CONFIG_FILE: isolatedConfigFile,
    CLI_OFFLOAD_BACKEND: "",
    CLI_OFFLOAD_PROFILE: "",
    CLI_OFFLOAD_MAX_PROFILE: "",
    ...env,
  };
}

function runWorker(args, { input, env = {} } = {}) {
  return spawnSync(python, ["-B", workerScript, ...args], {
    input,
    encoding: "utf8",
    env: isolatedEnv(env),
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
    assert.equal(realpathSync.native(parsed.claude_latest), realpathSync.native(latestClaude));
    assert.equal(realpathSync.native(parsed.claude_env), realpathSync.native(envClaude));
    assert.equal(realpathSync.native(parsed.claude_explicit), realpathSync.native(overrideClaude));
    assert.equal(realpathSync.native(parsed.codex_latest), realpathSync.native(latestCodex));
    assert.equal(realpathSync.native(parsed.codex_env), realpathSync.native(envCodex));
    assert.equal(realpathSync.native(parsed.codex_explicit), realpathSync.native(overrideCodex));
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
    const claudeCfgDir = makeFakeClaudeConfig(path.join(root, "claude-cfg"));
    const codexHomeDir = path.join(root, "codex-cfg");
    mkdirSync(codexHomeDir, { recursive: true });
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
          { slug: "gpt-6.1-terra", visibility: "list", priority: 3 },
          { slug: "gpt-6-luna", visibility: "list", priority: 8 },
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
    assert.deepEqual(cfgJson.backends.claude.resolvedModels, {
      fable: "claude-fable-5.2",
      opus: "claude-opus-5.5",
      sonnet: "claude-sonnet-5.5",
      haiku: "claude-haiku-5.5",
    });
    // Built-in eco default: fast/balanced -> sonnet/sol @ medium, deep -> opus/astra @ high
    assert.equal(cfgJson.configConfigured, false);
    assert.equal(cfgJson.config.preset, "eco");
    assert.equal(cfgJson.config.confirmBeforeDeep, true);
    assert.equal(cfgJson.config.warning, null);
    assert.deepEqual(cfgJson.backends.claude.profiles, {
      fast: { model: "claude-sonnet-5.5", effort: "medium" },
      balanced: { model: "claude-sonnet-5.5", effort: "medium" },
      deep: { model: "claude-opus-5.5", effort: "high" },
    });
    assert.equal(cfgJson.backends.claude.workerDefaultModel, "claude-sonnet-5.5");
    assert.equal(cfgJson.backends.claude.workerDefaultEffort, "medium");
    assert.equal(cfgJson.backends.codex.configuredModel, "gpt-6.2-astra");
    assert.equal(cfgJson.backends.codex.configuredEffort, "high");
    assert.equal(cfgJson.backends.codex.latestSolModel, "gpt-6.10-sol");
    assert.equal(cfgJson.backends.codex.latestAstraModel, "gpt-6.2-astra");
    assert.deepEqual(cfgJson.backends.codex.resolvedModels, {
      astra: "gpt-6.2-astra",
      sol: "gpt-6.10-sol",
      terra: "gpt-6.1-terra",
      luna: "gpt-6-luna",
    });
    assert.deepEqual(cfgJson.backends.codex.profiles, {
      fast: { model: "gpt-6.10-sol", effort: "medium" },
      balanced: { model: "gpt-6.10-sol", effort: "medium" },
      deep: { model: "gpt-6.2-astra", effort: "high" },
    });
    assert.equal(cfgJson.backends.codex.workerDefaultModel, "gpt-6.10-sol");
    assert.equal(cfgJson.backends.codex.workerDefaultEffort, "medium");

    writeFileSync(path.join(claudeCfgDir, "settings.json"), "{bad json", "utf8");
    rmSync(path.join(claudeCfgDir, "cache"), { recursive: true, force: true });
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
    assert.equal(malJson.backends.claude.workerDefaultModel, "sonnet");
    assert.equal(malJson.backends.codex.configuredModel, null);
    assert.equal(malJson.backends.codex.configuredEffort, null);
    assert.equal(malJson.backends.codex.latestSolModel, null);
    assert.equal(malJson.backends.codex.latestAstraModel, null);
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
    const claudeCfg = makeFakeClaudeConfig(path.join(root, "claude-cfg"));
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
          { slug: "gpt-6.2-astra", visibility: "list", priority: 2 },
          { slug: "gpt-6.1-terra", visibility: "list", priority: 3 },
          { slug: "gpt-6-luna", visibility: "list", priority: 8 },
        ],
      }),
      "utf8",
    );

    // Claude cold defaults to eco balanced sonnet (claude-sonnet-5-5) + effort medium, isolated empty dir, --safe-mode, never --bare, skips --add-dir
    const cCold = runWorker(["--backend", "claude", "--claude-bin", claudeBin, "--mode", "cold", "--cwd", repoRoot, "--add-dir", repoRoot, "--prompt", "cold"], {
      env: { FAKE_CLAUDE_TRACE: claudeTrace, CLAUDE_CONFIG_DIR: claudeCfg },
    });
    assert.equal(cCold.status, 0, cCold.stderr);
    let trace = JSON.parse(readFileSync(claudeTrace, "utf8"));
    assert.ok(!trace.argv.includes("--bare"));
    assert.ok(trace.argv.includes("--safe-mode"));
    assert.ok(!trace.argv.includes("--add-dir"));
    assert.equal(trace.argv[trace.argv.indexOf("--tools") + 1], "");
    assert.equal(trace.argv[trace.argv.indexOf("--model") + 1], "claude-sonnet-5-5");
    assert.equal(trace.argv[trace.argv.indexOf("--effort") + 1], "medium");
    assert.notEqual(path.resolve(trace.cwd), path.resolve(repoRoot));
    assert.deepEqual(trace.cwd_entries, []);
    assert.equal(runWorker(["--backend", "claude", "--claude-bin", claudeBin, "--mode", "cold", "--resume", "sess-1", "--prompt", "bad"]).status, 2);

    // Claude default readonly uses --restricted + --strict-mcp-config + --permission-mode plan
    const cRo = runWorker(
      ["--backend", "claude", "--claude-bin", claudeBin, "--mode", "readonly", "--prompt", "ro"],
      { env: { FAKE_CLAUDE_TRACE: claudeTrace } },
    );
    assert.equal(cRo.status, 0, cRo.stderr);
    trace = JSON.parse(readFileSync(claudeTrace, "utf8"));
    assert.ok(trace.argv.includes("--restricted"));
    assert.ok(trace.argv.includes("--strict-mcp-config"));
    assert.equal(trace.argv[trace.argv.indexOf("--permission-mode") + 1], "plan");
    // Default readonly blocks recursive sub-agents (Agent/Task) plus write/web tools
    const roDisallowed = trace.argv[trace.argv.indexOf("--disallowedTools") + 1].split(",");
    for (const tool of ["Agent", "Task", "Edit", "Write", "NotebookEdit", "WebFetch", "WebSearch"]) {
      assert.ok(roDisallowed.includes(tool), `readonly --disallowedTools missing ${tool}`);
    }
    assert.equal(runWorker(["--backend", "claude", "--claude-bin", claudeBin, "--resume", "--dangerously-skip-permissions", "--prompt", "bad"]).status, 2);

    // Claude readonly --allow-git-read retains --restricted + --strict-mcp-config, blocks --textconv, sets GIT_OPTIONAL_LOCKS=0
    const cGitRo = runWorker(
      ["--backend", "claude", "--claude-bin", claudeBin, "--mode", "readonly", "--allow-git-read", "--model", "default", "--effort", "default", "--persist-session", "--prompt", "diff"],
      { env: { FAKE_CLAUDE_TRACE: claudeTrace } },
    );
    assert.equal(cGitRo.status, 0, cGitRo.stderr);
    trace = JSON.parse(readFileSync(claudeTrace, "utf8"));
    assert.ok(trace.argv.includes("--restricted"));
    assert.ok(trace.argv.includes("--strict-mcp-config"));
    assert.ok(!trace.argv.includes("--model"));
    assert.ok(!trace.argv.includes("--effort"));
    assert.ok(!trace.argv.includes("--no-session-persistence"));
    assert.ok(trace.argv.includes("--allowedTools"));
    assert.match(trace.argv[trace.argv.indexOf("--allowedTools") + 1], /--no-ext-diff --no-textconv/);
    assert.match(trace.argv[trace.argv.indexOf("--disallowedTools") + 1], /--output/);
    assert.match(trace.argv[trace.argv.indexOf("--disallowedTools") + 1], /--textconv/);
    const gitDisallowed = trace.argv[trace.argv.indexOf("--disallowedTools") + 1].split(",");
    assert.ok(gitDisallowed.includes("Agent"));
    assert.ok(gitDisallowed.includes("Task"));
    assert.match(trace.argv[trace.argv.indexOf("--append-system-prompt") + 1], /--no-ext-diff --no-textconv/);
    assert.equal(trace.git_config_count, "3");
    assert.equal(trace.git_config_key_2, "core.hooksPath");
    assert.equal(trace.git_optional_locks, "0");

    // Claude worktree
    const cWt = runWorker(
      ["--backend", "claude", "--claude-bin", claudeBin, "--mode", "worktree", "--worktree-name", "feat-1", "--prompt", "wt"],
      { env: { FAKE_CLAUDE_TRACE: claudeTrace } },
    );
    assert.equal(cWt.status, 0, cWt.stderr);
    trace = JSON.parse(readFileSync(claudeTrace, "utf8"));
    assert.equal(trace.argv[trace.argv.indexOf("--worktree") + 1], "feat-1");
    assert.equal(trace.argv[trace.argv.indexOf("--permission-mode") + 1], "acceptEdits");

    // Codex cold uses empty temp directory, auto-resolves latest visible sol for eco balanced default, and sets effort medium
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

    // Codex family aliases (sol, terra, luna); --model default --effort default omits -m and -c
    for (const [alias, expectedSlug] of [
      ["sol", "gpt-6.10-sol"],
      ["terra", "gpt-6.1-terra"],
      ["luna", "gpt-6-luna"],
    ]) {
      const xAlias = runWorker(
        ["--backend", "codex", "--codex-bin", codexBin, "--model", alias, "--prompt", `${alias} alias`],
        { env: { FAKE_CODEX_TRACE: codexTrace, CODEX_HOME: codexHome } },
      );
      assert.equal(xAlias.status, 0, xAlias.stderr);
      trace = JSON.parse(readFileSync(codexTrace, "utf8"));
      assert.equal(trace.argv[trace.argv.indexOf("-m") + 1], expectedSlug);
    }

    const xOmit = runWorker(
      ["--backend", "codex", "--codex-bin", codexBin, "--model", "default", "--effort", "default", "--prompt", "omit"],
      { env: { FAKE_CODEX_TRACE: codexTrace, CODEX_HOME: codexHome } },
    );
    assert.equal(xOmit.status, 0, xOmit.stderr);
    trace = JSON.parse(readFileSync(codexTrace, "utf8"));
    assert.ok(!trace.argv.includes("-m"));
    assert.ok(!trace.argv.includes("-c"));

    // Codex worktree omits --ephemeral + passes --effort max verbatim + missing models_cache.json omits -m cleanly; ultra is Codex-only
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
    assert.ok(!trace.argv.includes("--ephemeral"));
    assert.equal(trace.argv[trace.argv.indexOf("-s") + 1], "workspace-write");
    assert.ok(trace.argv.includes("model_reasoning_effort=max"));
    assert.ok(!trace.argv.includes("-m"));
    assert.match(trace.stdin, /^\[Additional Instructions\]\nRule X\n\n\[Task\]\nwt task$/);

    const xUltra = runWorker(
      ["--backend", "codex", "--codex-bin", codexBin, "--effort", "ultra", "--prompt", "ultra"],
      { env: { FAKE_CODEX_TRACE: codexTrace, CODEX_HOME: codexHome } },
    );
    assert.equal(xUltra.status, 0, xUltra.stderr);
    assert.ok(JSON.parse(readFileSync(codexTrace, "utf8")).argv.includes("model_reasoning_effort=ultra"));
    assert.equal(runWorker(["--backend", "claude", "--claude-bin", claudeBin, "--effort", "ultra", "--prompt", "bad"]).status, 2);

    // Codex resume enforces unquoted sandbox_mode matching --mode, separates resume ID with '--', and rejects cold/worktree/flag-IDs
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
    assert.ok(trace.argv.includes("sandbox_mode=read-only"));
    const dashIdx = trace.argv.indexOf("--");
    assert.ok(dashIdx !== -1 && trace.argv[dashIdx + 1] === "thread-99");

    const xResumeEdit = runWorker(
      ["--backend", "codex", "--codex-bin", codexBin, "--mode", "edit", "--resume", "thread-99", "--prompt", "edit"],
      { env: { FAKE_CODEX_TRACE: codexTrace } },
    );
    assert.equal(xResumeEdit.status, 0, xResumeEdit.stderr);
    trace = JSON.parse(readFileSync(codexTrace, "utf8"));
    assert.ok(trace.argv.includes("sandbox_mode=workspace-write"));
    assert.equal(runWorker(["--backend", "codex", "--codex-bin", codexBin, "--mode", "cold", "--resume", "thread-99", "--prompt", "bad"]).status, 2);
    assert.equal(runWorker(["--backend", "codex", "--codex-bin", codexBin, "--mode", "worktree", "--worktree-name", "wt-1", "--resume", "thread-99", "--prompt", "bad"]).status, 2);
    assert.equal(runWorker(["--backend", "codex", "--codex-bin", codexBin, "--resume", "--dangerously-bypass-approvals-and-sandbox", "--prompt", "bad"]).status, 2);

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
      env: isolatedEnv(env),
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
    assert.equal(waiterJson.duration_ms, null);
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

test("streaming heartbeat, tool_calls counting, and --max-turns guard work for Claude and Codex", () => {
  const root = mkdtempSync(path.join(tmpdir(), "cli-offload-stream-"));
  try {
    const claudeBin = makeFakeClaude(path.join(root, "cbin"));
    const codexBin = makeFakeCodex(path.join(root, "xbin"));

    // 1) Claude streaming heartbeat + tool_calls count
    const cHeartbeat = runWorker(
      ["--backend", "claude", "--claude-bin", claudeBin, "--progress-interval", "0.1", "--prompt", "hb"],
      { env: { FAKE_CLAUDE_TURNS: "3", FAKE_CLAUDE_TURN_SLEEP_MS: "120" } },
    );
    assert.equal(cHeartbeat.status, 0, cHeartbeat.stderr);
    assert.match(cHeartbeat.stderr, /\[cli-worker\] progress backend=claude elapsed=\d+s turns=\d+ tools=\d+ last_tool=/);
    assert.match(cHeartbeat.stderr, /tools=2/);

    // 2) Claude --max-turns exits 125 cleanly
    const cCap = runWorker(
      ["--backend", "claude", "--claude-bin", claudeBin, "--max-turns", "2", "--format", "json", "--prompt", "loop"],
      { env: { FAKE_CLAUDE_TURNS: "5", FAKE_CLAUDE_TURN_SLEEP_MS: "50" } },
    );
    assert.equal(cCap.status, 125, cCap.stderr);
    const cCapJson = JSON.parse(cCap.stdout);
    assert.equal(cCapJson.ok, false);
    assert.match(cCapJson.stderr, /--max-turns=2/);

    // 3) Codex tool_calls count + --max-turns exits 125 cleanly
    const xTools = runWorker(
      ["--backend", "codex", "--codex-bin", codexBin, "--format", "json", "--prompt", "tools"],
      { env: { FAKE_CODEX_TOOL_CALLS: "3" } },
    );
    assert.equal(xTools.status, 0, xTools.stderr);
    assert.equal(JSON.parse(xTools.stdout).tool_calls, 3);

    const xCap = runWorker(
      ["--backend", "codex", "--codex-bin", codexBin, "--max-turns", "2", "--format", "json", "--prompt", "loop"],
      { env: { FAKE_CODEX_TURNS: "5", FAKE_CODEX_TURN_SLEEP_MS: "50" } },
    );
    assert.equal(xCap.status, 125, xCap.stderr);
    const xCapJson = JSON.parse(xCap.stdout);
    assert.equal(xCapJson.ok, false);
    assert.match(xCapJson.stderr, /--max-turns=2/);
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

test("--scan-size filters excluded dirs, binaries, lockfiles, and large files to recommend direct vs offload", () => {
  const root = mkdtempSync(path.join(tmpdir(), "cli-offload-scan-"));
  try {
    const smallRepo = path.join(root, "small");
    mkdirSync(path.join(smallRepo, "src"), { recursive: true });
    mkdirSync(path.join(smallRepo, "node_modules", "pkg"), { recursive: true });
    writeFileSync(path.join(smallRepo, "src", "main.py"), "print('hi')\n", "utf8");
    writeFileSync(path.join(smallRepo, "package-lock.json"), "x".repeat(600 * 1024), "utf8");
    writeFileSync(path.join(smallRepo, "node_modules", "pkg", "index.js"), "y".repeat(600 * 1024), "utf8");
    writeFileSync(path.join(smallRepo, "src", "image.bin"), Buffer.from([0, 1, 2, 3, 4]));
    writeFileSync(path.join(smallRepo, "src", "giant.txt"), "z".repeat(300 * 1024), "utf8");

    const smallRes = runWorker(["--scan-size", "--cwd", smallRepo]);
    assert.equal(smallRes.status, 0, smallRes.stderr);
    const smallJson = JSON.parse(smallRes.stdout);
    assert.equal(smallJson.effectiveFiles, 1);
    assert.equal(smallJson.skippedBinaryFiles, 1);
    assert.equal(smallJson.skippedLargeFiles, 1);
    assert.equal(smallJson.recommended, "gemini_direct");

    const largeRepo = path.join(root, "large");
    mkdirSync(path.join(largeRepo, "src"), { recursive: true });
    for (let i = 0; i < 6; i++) {
      writeFileSync(path.join(largeRepo, "src", `mod_${i}.py`), "a".repeat(100 * 1024), "utf8");
    }
    const largeRes = runWorker(["--scan-size", "--cwd", largeRepo]);
    assert.equal(largeRes.status, 0, largeRes.stderr);
    const largeJson = JSON.parse(largeRes.stdout);
    assert.equal(largeJson.effectiveFiles, 6);
    assert.equal(largeJson.recommended, "cli_offload");
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

test("--profile resolves fast, balanced, and deep tiers while explicit --model and --effort override", () => {
  const root = mkdtempSync(path.join(tmpdir(), "cli-offload-profile-"));
  try {
    const claudeBin = makeFakeClaude(path.join(root, "cbin"));
    const codexBin = makeFakeCodex(path.join(root, "xbin"));
    const claudeTrace = path.join(root, "claude-trace.json");
    const codexTrace = path.join(root, "codex-trace.json");
    const claudeCfg = makeFakeClaudeConfig(path.join(root, "claude-cfg"));
    const emptyClaudeCfg = path.join(root, "claude-empty");
    const codexHome = path.join(root, "codex-home");
    mkdirSync(emptyClaudeCfg, { recursive: true });
    mkdirSync(codexHome, { recursive: true });
    writeFileSync(
      path.join(codexHome, "models_cache.json"),
      JSON.stringify({
        models: [
          { slug: "gpt-6.2-sol", visibility: "list", priority: 1 },
          { slug: "gpt-6.2-astra", visibility: "list", priority: 2 },
        ],
      }),
      "utf8",
    );

    const cFast = runWorker(
      ["--backend", "claude", "--claude-bin", claudeBin, "--profile", "fast", "--format", "json", "--prompt", "fast"],
      { env: { FAKE_CLAUDE_TRACE: claudeTrace, CLAUDE_CONFIG_DIR: claudeCfg } },
    );
    assert.equal(cFast.status, 0, cFast.stderr);
    let trace = JSON.parse(readFileSync(claudeTrace, "utf8"));
    assert.equal(trace.argv[trace.argv.indexOf("--model") + 1], "claude-sonnet-5-5");
    assert.equal(trace.argv[trace.argv.indexOf("--effort") + 1], "medium");
    assert.equal(JSON.parse(cFast.stdout).model, "claude-sonnet-5.5");
    assert.equal(JSON.parse(cFast.stdout).effort, "medium");

    const cBal = runWorker(
      ["--backend", "claude", "--claude-bin", claudeBin, "--profile", "balanced", "--format", "json", "--prompt", "bal"],
      { env: { FAKE_CLAUDE_TRACE: claudeTrace, CLAUDE_CONFIG_DIR: claudeCfg } },
    );
    assert.equal(cBal.status, 0, cBal.stderr);
    trace = JSON.parse(readFileSync(claudeTrace, "utf8"));
    assert.equal(trace.argv[trace.argv.indexOf("--model") + 1], "claude-sonnet-5-5");
    assert.equal(trace.argv[trace.argv.indexOf("--effort") + 1], "medium");
    assert.equal(JSON.parse(cBal.stdout).model, "claude-sonnet-5.5");

    const cDeep = runWorker(
      ["--backend", "claude", "--claude-bin", claudeBin, "--profile", "deep", "--format", "json", "--prompt", "deep"],
      { env: { FAKE_CLAUDE_TRACE: claudeTrace, CLAUDE_CONFIG_DIR: claudeCfg } },
    );
    assert.equal(cDeep.status, 0, cDeep.stderr);
    trace = JSON.parse(readFileSync(claudeTrace, "utf8"));
    assert.equal(trace.argv[trace.argv.indexOf("--model") + 1], "claude-opus-5-5");
    assert.equal(trace.argv[trace.argv.indexOf("--effort") + 1], "high");
    assert.equal(JSON.parse(cDeep.stdout).model, "claude-opus-5.5");
    assert.equal(JSON.parse(cDeep.stdout).effort, "high");
    assert.equal(JSON.parse(cDeep.stdout).capped_from, undefined);

    // Dotted explicit input (claude-fable-5.2) normalizes to CLI hyphenated ID while displaying dotted version
    const cDot = runWorker(
      ["--backend", "claude", "--claude-bin", claudeBin, "--model", "claude-fable-5.2", "--format", "json", "--prompt", "dot"],
      { env: { FAKE_CLAUDE_TRACE: claudeTrace, CLAUDE_CONFIG_DIR: emptyClaudeCfg } },
    );
    assert.equal(cDot.status, 0, cDot.stderr);
    trace = JSON.parse(readFileSync(claudeTrace, "utf8"));
    assert.equal(trace.argv[trace.argv.indexOf("--model") + 1], "claude-fable-5-2");
    assert.equal(JSON.parse(cDot.stdout).model, "claude-fable-5.2");

    // Empty catalog falls back to family alias and displays live stream resolved model in unified format
    const cRuntime = runWorker(
      ["--backend", "claude", "--claude-bin", claudeBin, "--profile", "deep", "--format", "text", "--prompt", "runtime"],
      {
        env: {
          FAKE_CLAUDE_TRACE: claudeTrace,
          CLAUDE_CONFIG_DIR: emptyClaudeCfg,
          FAKE_CLAUDE_STREAM_MODEL: "claude-opus-5-5",
        },
      },
    );
    assert.equal(cRuntime.status, 0, cRuntime.stderr);
    trace = JSON.parse(readFileSync(claudeTrace, "utf8"));
    assert.equal(trace.argv[trace.argv.indexOf("--model") + 1], "opus");
    assert.match(cRuntime.stderr, /model=claude-opus-5\.5 effort=high/);
    assert.doesNotMatch(cRuntime.stderr, /capped_from=/);

    const cDeepOverride = runWorker(
      ["--backend", "claude", "--claude-bin", claudeBin, "--profile", "deep", "--model", "haiku", "--prompt", "deep-haiku"],
      { env: { FAKE_CLAUDE_TRACE: claudeTrace, CLAUDE_CONFIG_DIR: claudeCfg } },
    );
    assert.equal(cDeepOverride.status, 0, cDeepOverride.stderr);
    trace = JSON.parse(readFileSync(claudeTrace, "utf8"));
    assert.equal(trace.argv[trace.argv.indexOf("--model") + 1], "claude-haiku-5-5");
    assert.equal(trace.argv[trace.argv.indexOf("--effort") + 1], "high");

    const xFast = runWorker(
      ["--backend", "codex", "--codex-bin", codexBin, "--profile", "fast", "--format", "json", "--prompt", "fast"],
      { env: { FAKE_CODEX_TRACE: codexTrace, CODEX_HOME: codexHome } },
    );
    assert.equal(xFast.status, 0, xFast.stderr);
    trace = JSON.parse(readFileSync(codexTrace, "utf8"));
    assert.equal(trace.argv[trace.argv.indexOf("-m") + 1], "gpt-6.2-sol");
    assert.ok(trace.argv.includes("model_reasoning_effort=medium"));
    assert.equal(JSON.parse(xFast.stdout).model, "gpt-6.2-sol");

    const xBalanced = runWorker(
      ["--backend", "codex", "--codex-bin", codexBin, "--profile", "balanced", "--format", "json", "--prompt", "balanced"],
      { env: { FAKE_CODEX_TRACE: codexTrace, CODEX_HOME: codexHome } },
    );
    assert.equal(xBalanced.status, 0, xBalanced.stderr);
    trace = JSON.parse(readFileSync(codexTrace, "utf8"));
    assert.equal(trace.argv[trace.argv.indexOf("-m") + 1], "gpt-6.2-sol");
    assert.ok(trace.argv.includes("model_reasoning_effort=medium"));

    const xDeep = runWorker(
      ["--backend", "codex", "--codex-bin", codexBin, "--profile", "deep", "--format", "json", "--prompt", "deep"],
      { env: { FAKE_CODEX_TRACE: codexTrace, CODEX_HOME: codexHome } },
    );
    assert.equal(xDeep.status, 0, xDeep.stderr);
    trace = JSON.parse(readFileSync(codexTrace, "utf8"));
    assert.equal(trace.argv[trace.argv.indexOf("-m") + 1], "gpt-6.2-astra");
    assert.ok(trace.argv.includes("model_reasoning_effort=high"));
    assert.equal(JSON.parse(xDeep.stdout).model, "gpt-6.2-astra");
    assert.equal(JSON.parse(xDeep.stdout).effort, "high");
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

test("history ledger records metadata without prompt/result text and --stats summarizes accurately", () => {
  const root = mkdtempSync(path.join(tmpdir(), "cli-offload-history-"));
  try {
    const claudeBin = makeFakeClaude(path.join(root, "cbin"));
    const codexBin = makeFakeCodex(path.join(root, "xbin"));
    const historyFile = path.join(root, "history.jsonl");
    const secretPrompt = "SECRET_PROMPT_SHOULD_NOT_BE_SAVED";

    const r1 = runWorker(
      ["--backend", "claude", "--claude-bin", claudeBin, "--history-file", historyFile, "--prompt", secretPrompt],
      { env: { CLI_OFFLOAD_NO_HISTORY: "0" } },
    );
    assert.equal(r1.status, 0, r1.stderr);

    const r2 = runWorker(
      ["--backend", "codex", "--codex-bin", codexBin, "--history-file", historyFile, "--prompt", secretPrompt],
      { env: { CLI_OFFLOAD_NO_HISTORY: "0" } },
    );
    assert.equal(r2.status, 0, r2.stderr);

    // --no-history prevents appending
    const r3 = runWorker(
      ["--backend", "claude", "--claude-bin", claudeBin, "--history-file", historyFile, "--no-history", "--prompt", "skip"],
      { env: { CLI_OFFLOAD_NO_HISTORY: "0" } },
    );
    assert.equal(r3.status, 0, r3.stderr);

    const rawHistory = readFileSync(historyFile, "utf8");
    assert.ok(!rawHistory.includes(secretPrompt), "History ledger must not contain prompt or result text");
    // Append a malformed line to verify resilience
    writeFileSync(historyFile, `${rawHistory}{broken json\n`, "utf8");

    const statsJsonRes = runWorker(["--stats", "--history-file", historyFile, "--format", "json"]);
    assert.equal(statsJsonRes.status, 0, statsJsonRes.stderr);
    const stats = JSON.parse(statsJsonRes.stdout);
    assert.equal(stats.totals.runs, 2);
    assert.equal(stats.totals.okRuns, 2);
    assert.equal(stats.totals.totalCostUsd, 0.01);
    assert.equal(stats.totals.inputTokens, 1020);
    assert.equal(stats.totals.cacheReadTokens, 23000);
    assert.equal(stats.byBackend.claude.runs, 1);
    assert.equal(stats.byBackend.codex.runs, 1);

    const statsTextRes = runWorker(["--stats", "--history-file", historyFile]);
    assert.equal(statsTextRes.status, 0, statsTextRes.stderr);
    assert.match(statsTextRes.stdout, /Total: runs=2 ok=2 fail=0/);
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

test("worktree inspection and --cleanup-worktree safely manage secondary worktrees and protect main", () => {
  const root = mkdtempSync(path.join(tmpdir(), "cli-offload-wt-"));
  const repo = path.join(root, "repo");
  try {
    mkdirSync(repo, { recursive: true });
    const git = (...args) => spawnSync("git", ["-C", repo, ...args], { encoding: "utf8" });
    assert.equal(git("init", "--quiet").status, 0);
    assert.equal(git("config", "user.email", "test@example.com").status, 0);
    assert.equal(git("config", "user.name", "Test").status, 0);
    writeFileSync(path.join(repo, "app.txt"), "v1\n", "utf8");
    assert.equal(git("add", ".").status, 0);
    assert.equal(git("commit", "-m", "init", "--quiet").status, 0);

    const wtDir = path.join(root, "wt-feat");
    assert.equal(git("worktree", "add", "-b", "feat/wt-test", wtDir).status, 0);
    writeFileSync(path.join(wtDir, "app.txt"), "v2\n", "utf8");

    const listRes = runWorker(["--list-worktrees", "--cwd", repo, "--format", "json"]);
    assert.equal(listRes.status, 0, listRes.stderr);
    const listJson = JSON.parse(listRes.stdout);
    assert.equal(listJson.worktrees.length, 1);
    assert.equal(listJson.worktrees[0].branch, "feat/wt-test");
    assert.equal(listJson.worktrees[0].dirty, true);

    // Refuse removing main worktree
    const refuseMain = runWorker(["--cleanup-worktree", repo, "--cwd", repo]);
    assert.equal(refuseMain.status, 2);
    assert.match(refuseMain.stderr, /main git worktree/);

    // Clean up dirty secondary worktree with --force
    const cleanRes = runWorker(["--cleanup-worktree", "feat/wt-test", "--force", "--cwd", repo, "--format", "json"]);
    assert.equal(cleanRes.status, 0, cleanRes.stderr);
    assert.equal(JSON.parse(cleanRes.stdout).ok, true);

    const afterList = runWorker(["--list-worktrees", "--cwd", repo, "--format", "json"]);
    assert.equal(JSON.parse(afterList.stdout).worktrees.length, 0);
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

test("--smoke-test probes ready backends and writes no history", () => {
  const root = mkdtempSync(path.join(tmpdir(), "cli-offload-smoke-"));
  try {
    const claudeBin = makeFakeClaude(path.join(root, "cbin"));
    const codexBin = makeFakeCodex(path.join(root, "xbin"));
    const historyFile = path.join(root, "smoke-history.jsonl");

    const smokeJson = runWorker(
      [
        "--smoke-test",
        "--backend", "auto",
        "--claude-bin", claudeBin,
        "--codex-bin", codexBin,
        "--history-file", historyFile,
        "--format", "json",
      ],
      { env: { CLI_OFFLOAD_NO_HISTORY: "0" } },
    );
    assert.equal(smokeJson.status, 0, smokeJson.stderr);
    const parsed = JSON.parse(smokeJson.stdout);
    assert.equal(parsed.ok, true);
    assert.equal(parsed.results.claude.ok, true);
    assert.equal(parsed.results.claude.usageParsed, true);
    assert.equal(parsed.results.codex.ok, true);
    assert.equal(parsed.results.codex.usageParsed, true);
    assert.throws(() => readFileSync(historyFile, "utf8"));
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

test("cross-review fixes: message.id dedup, codex tool-step cap, U+2028 NDJSON, BatBadBut, pipe-holder, worktree exact match, and stats", async () => {
  const root = mkdtempSync(path.join(tmpdir(), "cli-offload-fixes-"));
  try {
    const claudeBin = makeFakeClaude(path.join(root, "cbin"));
    const codexBin = makeFakeCodex(path.join(root, "xbin"));

    // 1) Claude split assistant events sharing message.id count as 1 turn (does not false-trip --max-turns 2)
    const cDedup = runWorker(
      ["--backend", "claude", "--claude-bin", claudeBin, "--max-turns", "2", "--format", "json", "--prompt", "dedup"],
      { env: { FAKE_CLAUDE_TURNS: "2", FAKE_CLAUDE_SPLIT_BLOCKS: "1" } },
    );
    assert.equal(cDedup.status, 0, cDedup.stderr);
    assert.equal(JSON.parse(cDedup.stdout).ok, true);

    // 2) Codex tool-step caps: --max-tool-calls exact enforcement, --max-turns 3x safety cap, and missing item.id non-double-count
    const xToolCap = runWorker(
      ["--backend", "codex", "--codex-bin", codexBin, "--max-tool-calls", "2", "--format", "json", "--prompt", "runaway"],
      { env: { FAKE_CODEX_SINGLE_TURN_TOOLS: "5", FAKE_CODEX_TURN_SLEEP_MS: "50" } },
    );
    assert.equal(xToolCap.status, 125, xToolCap.stderr);
    assert.match(JSON.parse(xToolCap.stdout).stderr, /--max-tool-calls=2/);

    const xNormalSweep = runWorker(
      ["--backend", "codex", "--codex-bin", codexBin, "--max-turns", "2", "--format", "json", "--prompt", "normal"],
      { env: { FAKE_CODEX_SINGLE_TURN_TOOLS: "4", FAKE_CODEX_TURN_SLEEP_MS: "10" } },
    );
    assert.equal(xNormalSweep.status, 0, xNormalSweep.stderr);
    assert.equal(JSON.parse(xNormalSweep.stdout).ok, true);

    const xSafetyCap = runWorker(
      ["--backend", "codex", "--codex-bin", codexBin, "--max-turns", "2", "--format", "json", "--prompt", "safety-cap"],
      { env: { FAKE_CODEX_SINGLE_TURN_TOOLS: "7", FAKE_CODEX_TURN_SLEEP_MS: "50" } },
    );
    assert.equal(xSafetyCap.status, 125, xSafetyCap.stderr);
    assert.match(JSON.parse(xSafetyCap.stdout).stderr, /tool-step safety cap=6/);

    const xNoId = runWorker(
      ["--backend", "codex", "--codex-bin", codexBin, "--max-tool-calls", "2", "--format", "json", "--prompt", "no-id"],
      { env: { FAKE_CODEX_SINGLE_TURN_TOOLS: "2", FAKE_CODEX_OMIT_ITEM_ID: "1" } },
    );
    assert.equal(xNoId.status, 0, xNoId.stderr);
    assert.equal(JSON.parse(xNoId.stdout).ok, true);

    // 3) Literal U+2028 / U+2029 inside JSON does not corrupt Claude or Codex NDJSON parsing
    const cU2028 = runWorker(
      ["--backend", "claude", "--claude-bin", claudeBin, "--format", "json", "--prompt", "u2028"],
      { env: { FAKE_CLAUDE_RESULT_U2028: "1" } },
    );
    assert.equal(cU2028.status, 0, cU2028.stderr);
    assert.match(JSON.parse(cU2028.stdout).result, /\u2028.*\u2029/);

    const xU2028 = runWorker(
      ["--backend", "codex", "--codex-bin", codexBin, "--format", "json", "--prompt", "u2028"],
      { env: { FAKE_CODEX_MODE: "skip_last_msg", FAKE_CODEX_RESULT_U2028: "1" } },
    );
    assert.equal(xU2028.status, 0, xU2028.stderr);
    assert.match(JSON.parse(xU2028.stdout).result, /\u2028.*\u2029/);

    // 4) Windows .cmd BatBadBut metacharacter guard rejects &, quotes, and unsafe cmd[0] binary path
    if (process.platform === "win32") {
      const batRes = runWorker([
        "--backend", "claude", "--claude-bin", claudeBin,
        "--append-system-prompt", "ok & whoami", "--prompt", "hi",
      ]);
      assert.equal(batRes.status, 2);
      assert.match(batRes.stderr, /shell metacharacters/);

      const quoteRes = runWorker([
        "--backend", "claude", "--claude-bin", claudeBin,
        "--append-system-prompt", 'hello "quoted"', "--prompt", "hi",
      ]);
      assert.equal(quoteRes.status, 2);
      assert.match(quoteRes.stderr, /shell metacharacters/);

      const badDir = path.join(root, "dir&bad");
      const badCmd = makeFakeClaude(badDir);
      const binRes = runWorker([
        "--backend", "claude", "--claude-bin", badCmd, "--prompt", "hi",
      ]);
      assert.equal(binRes.status, 2);
      assert.match(binRes.stderr, /shell metacharacters/);
    }

    // 5) Exited main process with 5s pipe-holder finishes fast (<4s) even if main exits just before 2s deadline
    const bgStart = Date.now();
    const bgPipe = runWorker(
      ["--backend", "claude", "--claude-bin", claudeBin, "--timeout", "2", "--format", "json", "--prompt", "bg"],
      { env: { FAKE_CLAUDE_SPAWN_BG_PIPE: "1", FAKE_BG_PIPE_SLEEP_S: "5.0" } },
    );
    const bgElapsedMs = Date.now() - bgStart;
    assert.equal(bgPipe.status, 0, bgPipe.stderr);
    assert.equal(JSON.parse(bgPipe.stdout).ok, true);
    assert.ok(bgElapsedMs < 4000, `Expected pipe-holder exit <4s, took ${bgElapsedMs}ms`);

    const bgNearDeadlineStart = Date.now();
    const bgNearDeadline = runWorker(
      ["--backend", "claude", "--claude-bin", claudeBin, "--timeout", "2", "--format", "json", "--prompt", "bg2"],
      { env: { FAKE_CLAUDE_SPAWN_BG_PIPE: "1", FAKE_BG_PIPE_SLEEP_S: "5.0", FAKE_SLEEP_MS: "1300" } },
    );
    const bgNearMs = Date.now() - bgNearDeadlineStart;
    assert.equal(bgNearDeadline.status, 0, bgNearDeadline.stderr);
    assert.equal(JSON.parse(bgNearDeadline.stdout).ok, true);
    assert.ok(bgNearMs < 4000, `Expected near-deadline pipe-holder exit <4s without 124, took ${bgNearMs}ms`);

    // 6) Timeout (including cold mode temp-dir cleanup) records duration_ms, excludes nulls from avgDurationMs, locks history safely
    const histFile = path.join(root, "hist.jsonl");
    writeFileSync(histFile, JSON.stringify({ ts: "2026-12-04T00:00:00Z", backend: "claude", ok: true, duration_ms: null }) + "\n", "utf8");
    const [p1, p2] = await Promise.all([
      spawnWorkerAsync(
        ["--backend", "claude", "--claude-bin", claudeBin, "--history-file", histFile, "--prompt", "p1"],
        { env: { CLI_OFFLOAD_NO_HISTORY: "0" } },
      ),
      spawnWorkerAsync(
        ["--backend", "codex", "--codex-bin", codexBin, "--history-file", histFile, "--prompt", "p2"],
        { env: { CLI_OFFLOAD_NO_HISTORY: "0" } },
      ),
    ]);
    assert.equal(p1.status, 0, p1.stderr);
    assert.equal(p2.status, 0, p2.stderr);

    const coldToRes = runWorker(
      ["--backend", "claude", "--claude-bin", claudeBin, "--mode", "cold", "--timeout", "1", "--history-file", histFile, "--format", "json", "--prompt", "cold-slow"],
      { env: { CLI_OFFLOAD_NO_HISTORY: "0", FAKE_SLEEP_MS: "3000" } },
    );
    assert.equal(coldToRes.status, 124, coldToRes.stderr);
    assert.equal(typeof JSON.parse(coldToRes.stdout).duration_ms, "number");

    const histLines = readFileSync(histFile, "utf8").trim().split("\n");
    assert.equal(histLines.length, 4);
    const timeoutRec = JSON.parse(histLines[3]);
    assert.equal(timeoutRec.exit_code, 124);
    assert.ok(typeof timeoutRec.duration_ms === "number" && timeoutRec.duration_ms >= 900);

    const validDurs = histLines.map((l) => JSON.parse(l).duration_ms).filter((d) => typeof d === "number");
    assert.equal(validDurs.length, 3);
    const sumDurs = validDurs.reduce((a, b) => a + b, 0);
    const expectedAvg = Math.floor(sumDurs / validDurs.length);
    const buggyAllAvg = Math.floor(sumDurs / histLines.length);
    const statsJson = JSON.parse(runWorker(["--stats", "--days", "0", "--history-file", histFile, "--format", "json"]).stdout);
    assert.equal(statsJson.totals.runs, 4);
    assert.equal(statsJson.totals.avgDurationMs, expectedAvg);
    assert.notEqual(statsJson.totals.avgDurationMs, buggyAllAvg);

    // 7) Python direct probes for taskkill path, _find_created_worktree priority, and pre-3.12 Windows junction fallback
    const probe = `
import json, pathlib, sys
from types import SimpleNamespace
sys.path.insert(0, ${JSON.stringify(path.dirname(workerScript))})
import cli_worker

taskkill_path = cli_worker._windows_taskkill_path()

# Stub _list_git_worktrees to test exact-match and ambiguity handling
orig = cli_worker._list_git_worktrees
orig_inspect = cli_worker._inspect_worktree_summary
orig_os_name = cli_worker.os.name
try:
    # Substring false match 'fix' vs 'fix-auth' must return None
    cli_worker._list_git_worktrees = lambda cwd: [
        {"path": "/repo", "branch": "main", "is_main": True},
        {"path": "/wt-fix-auth", "branch": "fix-auth", "is_main": False},
    ]
    sub_miss = cli_worker._find_created_worktree("/repo", {"/repo", "/wt-fix-auth"}, "fix")

    # Concurrent two new worktrees with unmatched name returns None instead of guessing
    cli_worker._list_git_worktrees = lambda cwd: [
        {"path": "/repo", "branch": "main", "is_main": True},
        {"path": "/wt-other", "branch": "other", "is_main": False},
        {"path": "/wt-another", "branch": "another", "is_main": False},
    ]
    ambig = cli_worker._find_created_worktree("/repo", {"/repo"}, "wanted")

    # Pre-existing exact-named worktree beats 1 concurrent unrelated new worktree
    cli_worker._list_git_worktrees = lambda cwd: [
        {"path": "/repo", "branch": "main", "is_main": True},
        {"path": "/wt-unrelated", "branch": "unrelated", "is_main": False},
        {"path": "/repo/.claude/worktrees/wanted", "branch": "worktree-wanted", "is_main": False},
    ]
    cli_worker._inspect_worktree_summary = lambda p, b: {"path": str(p), "branch": b}
    preexisting_wins = cli_worker._find_created_worktree(
        "/repo", {"/repo", "/repo/.claude/worktrees/wanted"}, "wanted"
    )

    # allow_unmatched_single=False returns None when 1 unrelated new worktree exists
    cli_worker._list_git_worktrees = lambda cwd: [
        {"path": "/repo", "branch": "main", "is_main": True},
        {"path": "/wt-unrelated", "branch": "unrelated", "is_main": False},
    ]
    disallowed_single = cli_worker._find_created_worktree(
        "/repo", {"/repo"}, "wanted", allow_unmatched_single=False
    )
    allowed_single = cli_worker._find_created_worktree(
        "/repo", {"/repo"}, "wanted", allow_unmatched_single=True
    )

    # Exact match among concurrent new worktrees picks 'wanted'
    cli_worker._list_git_worktrees = lambda cwd: [
        {"path": "/repo", "branch": "main", "is_main": True},
        {"path": "/wt-other", "branch": "other", "is_main": False},
        {"path": "/repo/.claude/worktrees/wanted", "branch": "worktree-wanted", "is_main": False},
    ]
    exact = cli_worker._find_created_worktree("/repo", {"/repo"}, "wanted")

    # Python 3.10-3.11 Windows junction detection fallback when Path.is_junction is absent
    cli_worker.os.name = "nt"
    fake_junction = SimpleNamespace(
        is_symlink=lambda: False,
        is_junction=None,
        lstat=lambda: SimpleNamespace(st_file_attributes=0x0400),
    )
    fake_dir = SimpleNamespace(
        is_symlink=lambda: False,
        is_junction=None,
        lstat=lambda: SimpleNamespace(st_file_attributes=0x0010),
    )
    reparse_is_junction = cli_worker._is_dir_link_or_junction(fake_junction)
    normal_is_junction = cli_worker._is_dir_link_or_junction(fake_dir)
finally:
    cli_worker._list_git_worktrees = orig
    cli_worker._inspect_worktree_summary = orig_inspect
    cli_worker.os.name = orig_os_name

print(json.dumps({
    "taskkill_path": taskkill_path,
    "taskkill_abs": pathlib.PureWindowsPath(taskkill_path).is_absolute(),
    "sub_miss": sub_miss,
    "ambig": ambig,
    "preexisting_wins": preexisting_wins,
    "disallowed_single": disallowed_single,
    "allowed_single": allowed_single,
    "exact": exact,
    "reparse_is_junction": reparse_is_junction,
    "normal_is_junction": normal_is_junction,
}))
`;
    const probeRes = spawnSync(python, ["-B", "-c", probe], { encoding: "utf8" });
    assert.equal(probeRes.status, 0, probeRes.stderr);
    const probeOut = JSON.parse(probeRes.stdout);
    assert.equal(probeOut.taskkill_abs, true);
    assert.ok(probeOut.taskkill_path.toLowerCase().endsWith("\\system32\\taskkill.exe"));
    assert.equal(probeOut.sub_miss, null);
    assert.equal(probeOut.ambig, null);
    assert.equal(probeOut.preexisting_wins.branch, "worktree-wanted");
    assert.equal(probeOut.disallowed_single, null);
    assert.equal(probeOut.allowed_single.branch, "unrelated");
    assert.equal(probeOut.exact.branch, "worktree-wanted");
    assert.equal(probeOut.reparse_is_junction, true);
    assert.equal(probeOut.normal_is_junction, false);
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

test("--scan-size reports git worktree readiness and --mode worktree fails fast without HEAD", () => {
  const root = mkdtempSync(path.join(tmpdir(), "cli-offload-wt-preflight-"));
  try {
    const claudeBin = makeFakeClaude(path.join(root, "cbin"));
    const codexBin = makeFakeCodex(path.join(root, "xbin"));
    const claudeTrace = path.join(root, "claude-trace.json");
    const codexTrace = path.join(root, "codex-trace.json");

    // 1) Non-git directory
    const nonGit = path.join(root, "non-git");
    mkdirSync(nonGit, { recursive: true });
    writeFileSync(path.join(nonGit, "app.py"), "print('hi')\n", "utf8");
    const nonGitScan = runWorker(["--scan-size", "--cwd", nonGit]);
    assert.equal(nonGitScan.status, 0, nonGitScan.stderr);
    const nonGitJson = JSON.parse(nonGitScan.stdout);
    assert.equal(nonGitJson.isGitRepo, false);
    assert.equal(nonGitJson.hasHeadCommit, false);
    assert.equal(nonGitJson.dirtyWorkingTree, false);
    assert.equal(nonGitJson.worktreeReady, false);
    assert.equal(nonGitJson.recommendedWriteMode, "edit");

    const nonGitWtText = runWorker(
      ["--backend", "claude", "--claude-bin", claudeBin, "--mode", "worktree", "--worktree-name", "wt-1", "--cwd", nonGit, "--prompt", "build"],
      { env: { FAKE_CLAUDE_TRACE: claudeTrace } },
    );
    assert.equal(nonGitWtText.status, 2);
    assert.match(nonGitWtText.stderr, /not inside a git repository/i);
    assert.match(nonGitWtText.stderr, /--mode edit/);
    assert.equal(readdirSync(root).includes("claude-trace.json"), false);

    const nonGitWtJson = runWorker(
      ["--backend", "codex", "--codex-bin", codexBin, "--mode", "worktree", "--worktree-name", "wt-1", "--cwd", nonGit, "--format", "json", "--prompt", "build"],
      { env: { FAKE_CODEX_TRACE: codexTrace } },
    );
    assert.equal(nonGitWtJson.status, 2);
    const nonGitWtErr = JSON.parse(nonGitWtJson.stdout);
    assert.equal(nonGitWtErr.ok, false);
    assert.match(nonGitWtErr.error, /--mode edit/);
    assert.equal(readdirSync(root).includes("codex-trace.json"), false);

    // 2) 0-commit git init repository with untracked scaffold
    const zeroCommit = path.join(root, "zero-commit");
    mkdirSync(zeroCommit, { recursive: true });
    const gitZero = (...args) => spawnSync("git", ["-C", zeroCommit, ...args], { encoding: "utf8" });
    assert.equal(gitZero("init", "--quiet").status, 0);
    writeFileSync(path.join(zeroCommit, "README.md"), "# scaffold\n", "utf8");

    const zeroScan = runWorker(["--scan-size", "--cwd", zeroCommit]);
    assert.equal(zeroScan.status, 0, zeroScan.stderr);
    const zeroJson = JSON.parse(zeroScan.stdout);
    assert.equal(zeroJson.isGitRepo, true);
    assert.equal(zeroJson.hasHeadCommit, false);
    assert.equal(zeroJson.dirtyWorkingTree, true);
    assert.equal(zeroJson.worktreeReady, false);
    assert.equal(zeroJson.recommendedWriteMode, "edit");

    const zeroClaudeWt = runWorker(
      ["--backend", "claude", "--claude-bin", claudeBin, "--mode", "worktree", "--worktree-name", "wt-zero", "--cwd", zeroCommit, "--prompt", "build"],
      { env: { FAKE_CLAUDE_TRACE: claudeTrace } },
    );
    assert.equal(zeroClaudeWt.status, 2);
    assert.match(zeroClaudeWt.stderr, /HEAD is missing/);
    assert.match(zeroClaudeWt.stderr, /--mode edit/);
    assert.equal(readdirSync(root).includes("claude-trace.json"), false);

    const zeroCodexWt = runWorker(
      ["--backend", "codex", "--codex-bin", codexBin, "--mode", "worktree", "--worktree-name", "wt-zero", "--cwd", zeroCommit, "--prompt", "build"],
      { env: { FAKE_CODEX_TRACE: codexTrace } },
    );
    assert.equal(zeroCodexWt.status, 2);
    assert.match(zeroCodexWt.stderr, /HEAD is missing/);
    assert.equal(readdirSync(root).includes("codex-trace.json"), false);

    // 3) Clean committed git repo vs dirty committed git repo
    assert.equal(gitZero("config", "user.email", "test@example.com").status, 0);
    assert.equal(gitZero("config", "user.name", "Test").status, 0);
    assert.equal(gitZero("add", ".").status, 0);
    assert.equal(gitZero("commit", "-m", "init", "--quiet").status, 0);

    const cleanScan = runWorker(["--scan-size", "--cwd", zeroCommit]);
    assert.equal(cleanScan.status, 0, cleanScan.stderr);
    const cleanJson = JSON.parse(cleanScan.stdout);
    assert.equal(cleanJson.isGitRepo, true);
    assert.equal(cleanJson.hasHeadCommit, true);
    assert.equal(cleanJson.dirtyWorkingTree, false);
    assert.equal(cleanJson.worktreeReady, true);
    assert.equal(cleanJson.recommendedWriteMode, "worktree");

    writeFileSync(path.join(zeroCommit, "draft.py"), "x = 1\n", "utf8");
    const dirtyScan = runWorker(["--scan-size", "--cwd", zeroCommit]);
    assert.equal(dirtyScan.status, 0, dirtyScan.stderr);
    const dirtyJson = JSON.parse(dirtyScan.stdout);
    assert.equal(dirtyJson.isGitRepo, true);
    assert.equal(dirtyJson.hasHeadCommit, true);
    assert.equal(dirtyJson.dirtyWorkingTree, true);
    assert.equal(dirtyJson.worktreeReady, true);
    assert.equal(dirtyJson.recommendedWriteMode, "edit");
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

function makeCodexHome(dir) {
  mkdirSync(dir, { recursive: true });
  writeFileSync(
    path.join(dir, "models_cache.json"),
    JSON.stringify({
      models: [
        { slug: "gpt-6.2-sol", visibility: "list", priority: 1 },
        { slug: "gpt-6.2-astra", visibility: "list", priority: 2 },
        { slug: "gpt-6.1-terra", visibility: "list", priority: 3 },
      ],
    }),
    "utf8",
  );
  return dir;
}

function makeClaudeCatalog(dir, ids) {
  mkdirSync(path.join(dir, "cache", "model-catalog"), { recursive: true });
  writeFileSync(
    path.join(dir, "cache", "model-catalog", "test-cc.json"),
    JSON.stringify({
      version: 2,
      catalog: { surface: "cc", config: { id: "cc", models: ids.map((id) => ({ id, name: id, section: "main" })) } },
    }),
    "utf8",
  );
  return dir;
}

function traceArgv(file) {
  return JSON.parse(readFileSync(file, "utf8")).argv;
}

function argAfter(argv, flag) {
  const idx = argv.indexOf(flag);
  return idx === -1 ? undefined : argv[idx + 1];
}

function hasCodexEffort(argv) {
  return argv.some((arg) => arg.startsWith("model_reasoning_effort="));
}

test("personal config: --check status, --set-config/--show-config/--reset-config lifecycle, and malformed fallback", () => {
  const root = mkdtempSync(path.join(tmpdir(), "cli-offload-config-"));
  try {
    const claudeBin = makeFakeClaude(path.join(root, "cbin"));
    const codexBin = makeFakeCodex(path.join(root, "xbin"));
    const cfgFile = path.join(root, "cfg", "nested", "config.json");
    const env = {
      CLI_OFFLOAD_CONFIG_FILE: cfgFile,
      CLAUDE_CONFIG_DIR: makeFakeClaudeConfig(path.join(root, "claude-cfg")),
      CODEX_HOME: makeCodexHome(path.join(root, "codex-home")),
      FAKE_CLAUDE_LOGGED_IN: "1",
      FAKE_CODEX_LOGGED_IN: "1",
    };
    const check = (extra = [], extraEnv = {}) => {
      const res = runWorker(["--claude-bin", claudeBin, "--codex-bin", codexBin, "--check", ...extra], { env: { ...env, ...extraEnv } });
      assert.equal(res.status, 0, res.stderr);
      return JSON.parse(res.stdout);
    };

    // 1) Unconfigured: built-in eco, configConfigured=false, no warning
    let checkJson = check();
    assert.equal(checkJson.configConfigured, false);
    assert.equal(checkJson.configFile, cfgFile);
    assert.equal(checkJson.requestedBackend, "auto");
    assert.equal(checkJson.config.preset, "eco");
    assert.equal(checkJson.config.maxProfile, "deep");
    assert.equal(checkJson.config.confirmBeforeDeep, true);
    assert.equal(checkJson.config.respectCliDefault, false);
    assert.equal(checkJson.config.hasProfileOverrides, false);
    assert.equal(checkJson.config.warning, null);
    assert.equal(checkJson.config.envOverrides.CLI_OFFLOAD_CONFIG_FILE, cfgFile);

    const showText = runWorker(["--show-config"], { env });
    assert.equal(showText.status, 0, showText.stderr);
    assert.match(showText.stdout, /configured=False/);
    assert.match(showText.stdout, /preset=eco/);
    assert.match(showText.stdout, /claude: fast=claude-sonnet-5\.5@medium balanced=claude-sonnet-5\.5@medium deep=claude-opus-5\.5@high/);
    assert.equal(existsSync(cfgFile), false, "--show-config must not create the config file");

    // 2) --set-config burn + default backend persists atomically as LF JSON and flips configConfigured
    const setRes = runWorker(["--set-config", "--preset", "burn", "--default-backend", "codex", "--format", "json"], { env });
    assert.equal(setRes.status, 0, setRes.stderr);
    const setJson = JSON.parse(setRes.stdout);
    assert.equal(setJson.updated, true);
    assert.equal(setJson.configConfigured, true);
    assert.equal(setJson.config.preset, "burn");
    assert.equal(setJson.config.confirmBeforeDeep, false);
    assert.equal(setJson.profiles.claude.balanced.model, "claude-opus-5.5");
    assert.equal(setJson.profiles.claude.deep.model, "claude-fable-5.2");
    assert.equal(setJson.profiles.codex.balanced.model, "gpt-6.2-astra");
    const rawSaved = readFileSync(cfgFile, "utf8");
    assert.ok(rawSaved.endsWith("}\n"));
    assert.ok(!rawSaved.includes("\r"));
    const saved = JSON.parse(rawSaved);
    assert.equal(saved.version, 1);
    assert.equal(saved.preset, "burn");
    assert.equal(saved.defaultBackend, "codex");
    assert.equal(saved.respectCliDefault, false);
    assert.deepEqual(readdirSync(path.dirname(cfgFile)), ["config.json"], "atomic write must not leave temp files");

    checkJson = check();
    assert.equal(checkJson.configConfigured, true);
    assert.equal(checkJson.requestedBackend, "codex");
    assert.equal(checkJson.backends.claude, undefined);
    assert.equal(checkJson.backends.codex.workerDefaultModel, "gpt-6.2-astra");
    assert.equal(check(["--backend", "claude"]).requestedBackend, "claude");
    assert.equal(check([], { CLI_OFFLOAD_BACKEND: "auto" }).requestedBackend, "auto");

    const showJson = JSON.parse(runWorker(["--show-config", "--format", "json"], { env: { ...env, CLI_OFFLOAD_PROFILE: "deep" } }).stdout);
    assert.equal(showJson.configConfigured, true);
    assert.equal(showJson.effective.backend, "codex");
    assert.equal(showJson.effective.profile, "deep");
    assert.equal(showJson.config.envOverrides.CLI_OFFLOAD_PROFILE, "deep");

    // 3) Malformed JSON / non-object / invalid fields degrade gracefully with a warning
    writeFileSync(cfgFile, "{not json", "utf8");
    checkJson = check();
    assert.equal(checkJson.configConfigured, false);
    assert.equal(checkJson.config.preset, "eco");
    assert.equal(typeof checkJson.config.warning, "string");
    assert.ok(checkJson.config.warning.length > 0);
    assert.equal(checkJson.backends.claude.workerDefaultModel, "claude-sonnet-5.5");
    const malformedRun = runWorker(["--backend", "claude", "--claude-bin", claudeBin, "--format", "json", "--prompt", "still runs"], { env });
    assert.equal(malformedRun.status, 0, malformedRun.stderr);
    assert.equal(JSON.parse(malformedRun.stdout).model, "claude-sonnet-5.5");

    writeFileSync(cfgFile, "[1, 2]", "utf8");
    checkJson = check();
    assert.equal(checkJson.configConfigured, false);
    assert.match(checkJson.config.warning, /JSON object/);

    writeFileSync(cfgFile, JSON.stringify({ version: 1, preset: "turbo", maxProfile: "huge", confirmBeforeDeep: "yes" }), "utf8");
    checkJson = check();
    assert.equal(checkJson.configConfigured, true);
    assert.equal(checkJson.config.preset, "eco");
    assert.equal(checkJson.config.maxProfile, "deep");
    assert.equal(checkJson.config.confirmBeforeDeep, true);
    assert.match(checkJson.config.warning, /unknown preset/);

    // 4) --reset-config removes the file and restores unconfigured state; second reset is a no-op
    const resetRes = runWorker(["--reset-config", "--format", "json"], { env });
    assert.equal(resetRes.status, 0, resetRes.stderr);
    assert.equal(JSON.parse(resetRes.stdout).removed, true);
    assert.equal(existsSync(cfgFile), false);
    assert.equal(check().configConfigured, false);
    const resetAgain = runWorker(["--reset-config"], { env });
    assert.equal(resetAgain.status, 0, resetAgain.stderr);
    assert.match(resetAgain.stdout, /No CLI Offload config/);

    // 5) --config-file flag beats CLI_OFFLOAD_CONFIG_FILE
    const altFile = path.join(root, "alt", "config.json");
    const altSet = runWorker(["--set-config", "--config-file", altFile, "--preset", "cli-default", "--format", "json"], { env });
    assert.equal(altSet.status, 0, altSet.stderr);
    assert.equal(JSON.parse(altSet.stdout).configFile, altFile);
    assert.equal(existsSync(altFile), true);
    assert.equal(existsSync(cfgFile), false);
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

test("presets: eco default, cli-default omits model/effort flags, burn uses opus/astra and fable/astra", () => {
  const root = mkdtempSync(path.join(tmpdir(), "cli-offload-presets-"));
  try {
    const claudeBin = makeFakeClaude(path.join(root, "cbin"));
    const codexBin = makeFakeCodex(path.join(root, "xbin"));
    const claudeTrace = path.join(root, "claude-trace.json");
    const codexTrace = path.join(root, "codex-trace.json");
    const cfgFile = path.join(root, "config.json");
    const env = {
      CLI_OFFLOAD_CONFIG_FILE: cfgFile,
      CLAUDE_CONFIG_DIR: makeFakeClaudeConfig(path.join(root, "claude-cfg")),
      CODEX_HOME: makeCodexHome(path.join(root, "codex-home")),
      FAKE_CLAUDE_TRACE: claudeTrace,
      FAKE_CODEX_TRACE: codexTrace,
    };
    const runClaude = (...extra) => {
      const res = runWorker(["--backend", "claude", "--claude-bin", claudeBin, "--format", "json", "--prompt", "p", ...extra], { env });
      assert.equal(res.status, 0, res.stderr);
      return { json: JSON.parse(res.stdout), argv: traceArgv(claudeTrace) };
    };
    const runCodex = (...extra) => {
      const res = runWorker(["--backend", "codex", "--codex-bin", codexBin, "--format", "json", "--prompt", "p", ...extra], { env });
      assert.equal(res.status, 0, res.stderr);
      return { json: JSON.parse(res.stdout), argv: traceArgv(codexTrace) };
    };
    const setConfig = (...flags) => {
      const res = runWorker(["--set-config", "--format", "json", ...flags], { env });
      assert.equal(res.status, 0, res.stderr);
      return JSON.parse(res.stdout);
    };

    // eco (unconfigured built-in default)
    let run = runClaude();
    assert.equal(run.json.profile, "balanced");
    assert.equal(argAfter(run.argv, "--model"), "claude-sonnet-5-5");
    assert.equal(argAfter(run.argv, "--effort"), "medium");
    run = runClaude("--profile", "deep");
    assert.equal(argAfter(run.argv, "--model"), "claude-opus-5-5");
    assert.equal(argAfter(run.argv, "--effort"), "high");
    run = runCodex("--profile", "deep");
    assert.equal(argAfter(run.argv, "-m"), "gpt-6.2-astra");
    assert.ok(run.argv.includes("model_reasoning_effort=high"));

    // cli-default: omit --model/-m and --effort/-c on every tier
    let cfg = setConfig("--preset", "cli-default");
    assert.equal(cfg.config.preset, "cli-default");
    assert.equal(cfg.config.respectCliDefault, true);
    assert.equal(cfg.config.confirmBeforeDeep, true);
    assert.deepEqual(cfg.profiles.claude.deep, { model: "default", effort: "default" });
    for (const profile of ["fast", "balanced", "deep"]) {
      run = runClaude("--profile", profile);
      assert.ok(!run.argv.includes("--model"), `cli-default ${profile} must omit --model`);
      assert.ok(!run.argv.includes("--effort"), `cli-default ${profile} must omit --effort`);
      assert.equal(run.json.model, "default");
      assert.equal(run.json.effort, "default");
      run = runCodex("--profile", profile);
      assert.ok(!run.argv.includes("-m"), `cli-default ${profile} must omit -m`);
      assert.ok(!run.argv.includes("-c"), `cli-default ${profile} must omit -c`);
    }
    // Explicit --model still overrides under cli-default
    run = runClaude("--model", "haiku");
    assert.equal(argAfter(run.argv, "--model"), "claude-haiku-5-5");
    assert.ok(!run.argv.includes("--effort"));

    // burn: balanced ->opus/astra @ medium, deep -> fable/astra @ high
    cfg = setConfig("--preset", "burn");
    assert.equal(cfg.config.respectCliDefault, false);
    assert.equal(cfg.config.confirmBeforeDeep, false);
    run = runClaude("--profile", "balanced");
    assert.equal(argAfter(run.argv, "--model"), "claude-opus-5-5");
    assert.equal(argAfter(run.argv, "--effort"), "medium");
    run = runClaude("--profile", "deep");
    assert.equal(argAfter(run.argv, "--model"), "claude-fable-5-2");
    assert.equal(argAfter(run.argv, "--effort"), "high");
    run = runCodex("--profile", "balanced");
    assert.equal(argAfter(run.argv, "-m"), "gpt-6.2-astra");
    assert.ok(run.argv.includes("model_reasoning_effort=medium"));
    run = runCodex("--profile", "deep");
    assert.equal(argAfter(run.argv, "-m"), "gpt-6.2-astra");
    assert.ok(run.argv.includes("model_reasoning_effort=high"));
    run = runCodex("--profile", "fast");
    assert.equal(argAfter(run.argv, "-m"), "gpt-6.2-sol");

    // --profile cli-default omits flags even under burn
    run = runClaude("--profile", "cli-default");
    assert.equal(run.json.profile, "cli-default");
    assert.ok(!run.argv.includes("--model"));
    assert.ok(!run.argv.includes("--effort"));

    // Inline --preset without --set-config applies to this run only
    run = runClaude("--preset", "eco", "--profile", "deep");
    assert.equal(argAfter(run.argv, "--model"), "claude-opus-5-5");
    assert.equal(JSON.parse(readFileSync(cfgFile, "utf8")).preset, "burn");

    // --confirm-before-deep override in the same --set-config command wins over preset default
    cfg = setConfig("--preset", "burn", "--confirm-before-deep");
    assert.equal(cfg.config.confirmBeforeDeep, true);
    assert.equal(cfg.config.preset, "burn");
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

test("maxProfile cap from config and CLI_OFFLOAD_MAX_PROFILE clamps deep and reports capped_from", () => {
  const root = mkdtempSync(path.join(tmpdir(), "cli-offload-cap-"));
  try {
    const claudeBin = makeFakeClaude(path.join(root, "cbin"));
    const codexBin = makeFakeCodex(path.join(root, "xbin"));
    const claudeTrace = path.join(root, "claude-trace.json");
    const codexTrace = path.join(root, "codex-trace.json");
    const cfgFile = path.join(root, "config.json");
    const historyFile = path.join(root, "history.jsonl");
    const env = {
      CLI_OFFLOAD_CONFIG_FILE: cfgFile,
      CLAUDE_CONFIG_DIR: makeFakeClaudeConfig(path.join(root, "claude-cfg")),
      CODEX_HOME: makeCodexHome(path.join(root, "codex-home")),
      FAKE_CLAUDE_TRACE: claudeTrace,
      FAKE_CODEX_TRACE: codexTrace,
      FAKE_CLAUDE_LOGGED_IN: "1",
      FAKE_CODEX_LOGGED_IN: "1",
    };

    const setRes = runWorker(["--set-config", "--max-profile", "balanced", "--format", "json"], { env });
    assert.equal(setRes.status, 0, setRes.stderr);
    assert.equal(JSON.parse(setRes.stdout).config.maxProfile, "balanced");

    // JSON payload + history record carry capped_from
    const cDeep = runWorker(
      ["--backend", "claude", "--claude-bin", claudeBin, "--profile", "deep", "--history-file", historyFile, "--format", "json", "--prompt", "deep"],
      { env: { ...env, CLI_OFFLOAD_NO_HISTORY: "0" } },
    );
    assert.equal(cDeep.status, 0, cDeep.stderr);
    let argv = traceArgv(claudeTrace);
    assert.equal(argAfter(argv, "--model"), "claude-sonnet-5-5");
    assert.equal(argAfter(argv, "--effort"), "medium");
    const deepJson = JSON.parse(cDeep.stdout);
    assert.equal(deepJson.profile, "balanced");
    assert.equal(deepJson.capped_from, "deep");
    const histRec = JSON.parse(readFileSync(historyFile, "utf8").trim().split("\n").at(-1));
    assert.equal(histRec.profile, "balanced");
    assert.equal(histRec.capped_from, "deep");

    // Text footer carries capped_from only when capped
    const cDeepText = runWorker(["--backend", "claude", "--claude-bin", claudeBin, "--profile", "deep", "--prompt", "deep"], { env });
    assert.equal(cDeepText.status, 0, cDeepText.stderr);
    assert.match(cDeepText.stderr, /\[cli-worker\] backend=claude .* capped_from=deep/);
    const cFastText = runWorker(["--backend", "claude", "--claude-bin", claudeBin, "--profile", "fast", "--prompt", "fast"], { env });
    assert.equal(cFastText.status, 0, cFastText.stderr);
    assert.doesNotMatch(cFastText.stderr, /capped_from=/);

    // Explicit --model still overrides the capped tier's model (effort follows the capped tier)
    const cExplicit = runWorker(
      ["--backend", "claude", "--claude-bin", claudeBin, "--profile", "deep", "--model", "opus", "--format", "json", "--prompt", "x"],
      { env },
    );
    assert.equal(cExplicit.status, 0, cExplicit.stderr);
    argv = traceArgv(claudeTrace);
    assert.equal(argAfter(argv, "--model"), "claude-opus-5-5");
    assert.equal(argAfter(argv, "--effort"), "medium");
    assert.equal(JSON.parse(cExplicit.stdout).capped_from, "deep");

    // CLI_OFFLOAD_MAX_PROFILE env beats config maxProfile
    const xDeep = runWorker(
      ["--backend", "codex", "--codex-bin", codexBin, "--profile", "deep", "--format", "json", "--prompt", "x"],
      { env: { ...env, CLI_OFFLOAD_MAX_PROFILE: "fast" } },
    );
    assert.equal(xDeep.status, 0, xDeep.stderr);
    argv = traceArgv(codexTrace);
    assert.equal(argAfter(argv, "-m"), "gpt-6.2-sol");
    assert.ok(argv.includes("model_reasoning_effort=medium"));
    assert.equal(JSON.parse(xDeep.stdout).profile, "fast");
    assert.equal(JSON.parse(xDeep.stdout).capped_from, "deep");

    // --check reflects the cap in per-backend profiles
    const checkRes = runWorker(["--claude-bin", claudeBin, "--codex-bin", codexBin, "--check"], { env });
    assert.equal(checkRes.status, 0, checkRes.stderr);
    const checkJson = JSON.parse(checkRes.stdout);
    assert.deepEqual(checkJson.backends.claude.profiles.deep, { model: "claude-sonnet-5.5", effort: "medium", cappedTo: "balanced" });
    assert.deepEqual(checkJson.backends.codex.profiles.deep, { model: "gpt-6.2-sol", effort: "medium", cappedTo: "balanced" });
    const envCheck = JSON.parse(
      runWorker(["--claude-bin", claudeBin, "--codex-bin", codexBin, "--check"], { env: { ...env, CLI_OFFLOAD_MAX_PROFILE: "fast", CLI_OFFLOAD_PROFILE: "deep" } }).stdout,
    );
    assert.equal(envCheck.profileSelection.profile, "fast");
    assert.equal(envCheck.profileSelection.cappedFrom, "deep");
    assert.equal(envCheck.backends.claude.profiles.balanced.cappedTo, "fast");
    assert.equal(envCheck.backends.claude.workerDefaultProfile, "fast");
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

test("CLI_OFFLOAD_PROFILE env and --set-profile per-profile overrides resolve with correct precedence", () => {
  const root = mkdtempSync(path.join(tmpdir(), "cli-offload-overrides-"));
  try {
    const claudeBin = makeFakeClaude(path.join(root, "cbin"));
    const codexBin = makeFakeCodex(path.join(root, "xbin"));
    const claudeTrace = path.join(root, "claude-trace.json");
    const codexTrace = path.join(root, "codex-trace.json");
    const cfgFile = path.join(root, "config.json");
    const env = {
      CLI_OFFLOAD_CONFIG_FILE: cfgFile,
      CLAUDE_CONFIG_DIR: makeFakeClaudeConfig(path.join(root, "claude-cfg")),
      CODEX_HOME: makeCodexHome(path.join(root, "codex-home")),
      FAKE_CLAUDE_TRACE: claudeTrace,
      FAKE_CODEX_TRACE: codexTrace,
    };
    const runClaude = (extra, extraEnv = {}) => {
      const res = runWorker(["--backend", "claude", "--claude-bin", claudeBin, "--format", "json", "--prompt", "p", ...extra], { env: { ...env, ...extraEnv } });
      assert.equal(res.status, 0, res.stderr);
      return { json: JSON.parse(res.stdout), argv: traceArgv(claudeTrace) };
    };
    const runCodex = (extra, extraEnv = {}) => {
      const res = runWorker(["--backend", "codex", "--codex-bin", codexBin, "--format", "json", "--prompt", "p", ...extra], { env: { ...env, ...extraEnv } });
      assert.equal(res.status, 0, res.stderr);
      return { json: JSON.parse(res.stdout), argv: traceArgv(codexTrace) };
    };

    // CLI_OFFLOAD_PROFILE env selects the tier when --profile is absent
    let run = runClaude([], { CLI_OFFLOAD_PROFILE: "deep" });
    assert.equal(run.json.profile, "deep");
    assert.equal(argAfter(run.argv, "--model"), "claude-opus-5-5");
    assert.equal(argAfter(run.argv, "--effort"), "high");
    run = runClaude([], { CLI_OFFLOAD_PROFILE: "cli-default" });
    assert.equal(run.json.profile, "cli-default");
    assert.ok(!run.argv.includes("--model"));
    assert.ok(!run.argv.includes("--effort"));
    run = runClaude(["--profile", "fast"], { CLI_OFFLOAD_PROFILE: "deep" });
    assert.equal(run.json.profile, "fast");
    assert.equal(argAfter(run.argv, "--model"), "claude-sonnet-5-5");
    run = runClaude([], { CLI_OFFLOAD_PROFILE: "bogus" });
    assert.equal(run.json.profile, "balanced");

    // --set-profile custom per-profile overrides
    let setRes = runWorker(
      ["--set-config", "--set-profile", "deep:claude:haiku:low", "--set-profile", "balanced:codex:terra", "--format", "json"],
      { env },
    );
    assert.equal(setRes.status, 0, setRes.stderr);
    let setJson = JSON.parse(setRes.stdout);
    assert.equal(setJson.config.hasProfileOverrides, true);
    assert.deepEqual(setJson.config.profileOverrides.deep.claude, { model: "haiku", effort: "low" });
    assert.deepEqual(setJson.config.profileOverrides.balanced.codex, { model: "terra" });
    assert.deepEqual(JSON.parse(readFileSync(cfgFile, "utf8")).profiles.deep.claude, { model: "haiku", effort: "low" });
    run = runClaude(["--profile", "deep"]);
    assert.equal(argAfter(run.argv, "--model"), "claude-haiku-5-5");
    assert.equal(argAfter(run.argv, "--effort"), "low");
    run = runCodex(["--profile", "balanced"]);
    assert.equal(argAfter(run.argv, "-m"), "gpt-6.1-terra");
    assert.ok(run.argv.includes("model_reasoning_effort=medium"));
    // Explicit --effort beats override effort
    run = runClaude(["--profile", "deep", "--effort", "max"]);
    assert.equal(argAfter(run.argv, "--model"), "claude-haiku-5-5");
    assert.equal(argAfter(run.argv, "--effort"), "max");

    // Under respectCliDefault, only tiers with an override pass model flags
    setRes = runWorker(["--set-config", "--preset", "cli-default", "--set-profile", "deep:claude:opus", "--format", "json"], { env });
    assert.equal(setRes.status, 0, setRes.stderr);
    setJson = JSON.parse(setRes.stdout);
    assert.equal(setJson.config.respectCliDefault, true);
    assert.deepEqual(setJson.config.profileOverrides.deep.claude, { model: "opus" });
    run = runClaude(["--profile", "deep"]);
    assert.equal(argAfter(run.argv, "--model"), "claude-opus-5-5");
    assert.ok(!run.argv.includes("--effort"));
    run = runClaude(["--profile", "balanced"]);
    assert.ok(!run.argv.includes("--model"));
    run = runCodex(["--profile", "balanced"]);
    assert.equal(argAfter(run.argv, "-m"), "gpt-6.1-terra");
    assert.ok(!hasCodexEffort(run.argv));

    // --clear-profile-overrides drops every override
    setRes = runWorker(["--set-config", "--clear-profile-overrides", "--format", "json"], { env });
    assert.equal(setRes.status, 0, setRes.stderr);
    setJson = JSON.parse(setRes.stdout);
    assert.equal(setJson.config.hasProfileOverrides, false);
    assert.equal(setJson.config.preset, "cli-default");
    run = runClaude(["--profile", "deep"]);
    assert.ok(!run.argv.includes("--model"));

    // Switching --preset clears stale overrides unless --keep-profile-overrides is passed
    runWorker(["--set-config", "--preset", "eco", "--set-profile", "fast:claude:haiku"], { env });
    setJson = JSON.parse(runWorker(["--set-config", "--preset", "burn", "--keep-profile-overrides", "--format", "json"], { env }).stdout);
    assert.deepEqual(setJson.config.profileOverrides.fast.claude, { model: "haiku" });
    setJson = JSON.parse(runWorker(["--set-config", "--preset", "eco", "--format", "json"], { env }).stdout);
    assert.equal(setJson.config.hasProfileOverrides, false);

    // Invalid --set-profile formats exit 2 and leave the file untouched
    const before = readFileSync(cfgFile, "utf8");
    for (const bad of ["ultra:claude:opus", "deep:gemini:x", "deep:claude:", "deep:claude:opus:turbo", "deep:claude"]) {
      const badRes = runWorker(["--set-config", "--set-profile", bad], { env });
      assert.equal(badRes.status, 2, `expected exit 2 for ${bad}: ${badRes.stderr}`);
      assert.match(badRes.stderr, /--set-profile/);
    }
    assert.equal(readFileSync(cfgFile, "utf8"), before);
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

test("Claude fable alias auto-downgrades to latest opus when the catalog lacks fable, but not without a catalog", () => {
  const root = mkdtempSync(path.join(tmpdir(), "cli-offload-fable-"));
  try {
    const claudeBin = makeFakeClaude(path.join(root, "cbin"));
    const claudeTrace = path.join(root, "claude-trace.json");
    const cfgFile = path.join(root, "config.json");
    const noFableCfg = makeClaudeCatalog(path.join(root, "claude-no-fable"), ["claude-opus-5-5", "claude-sonnet-5-5"]);
    const emptyCfg = path.join(root, "claude-empty");
    mkdirSync(emptyCfg, { recursive: true });
    const env = { CLI_OFFLOAD_CONFIG_FILE: cfgFile, FAKE_CLAUDE_TRACE: claudeTrace, FAKE_CLAUDE_LOGGED_IN: "1" };
    assert.equal(runWorker(["--set-config", "--preset", "burn"], { env }).status, 0);

    const runDeep = (cfgDir, extra = []) => {
      const res = runWorker(
        ["--backend", "claude", "--claude-bin", claudeBin, "--profile", "deep", "--format", "json", "--prompt", "p", ...extra],
        { env: { ...env, CLAUDE_CONFIG_DIR: cfgDir } },
      );
      assert.equal(res.status, 0, res.stderr);
      return { json: JSON.parse(res.stdout), argv: traceArgv(claudeTrace) };
    };

    // Catalog has opus+sonnet but no fable -> profile deep downgrades to latest opus
    let run = runDeep(noFableCfg);
    assert.equal(argAfter(run.argv, "--model"), "claude-opus-5-5");
    assert.equal(argAfter(run.argv, "--effort"), "high");
    assert.equal(run.json.model, "claude-opus-5.5");

    const checkRes = runWorker(["--backend", "claude", "--claude-bin", claudeBin, "--check"], { env: { ...env, CLAUDE_CONFIG_DIR: noFableCfg } });
    assert.equal(checkRes.status, 0, checkRes.stderr);
    assert.equal(JSON.parse(checkRes.stdout).backends.claude.profiles.deep.model, "claude-opus-5.5");

    // Explicit --model is never downgraded
    run = runDeep(noFableCfg, ["--model", "claude-fable-5.2"]);
    assert.equal(argAfter(run.argv, "--model"), "claude-fable-5-2");
    run = runDeep(noFableCfg, ["--model", "fable"]);
    assert.equal(argAfter(run.argv, "--model"), "fable");

    // No catalog at all -> keep the fable alias for the CLI to resolve
    run = runDeep(emptyCfg);
    assert.equal(argAfter(run.argv, "--model"), "fable");
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

test("Claude --include-partial-messages live phase/stream_chars/idle heartbeats and timeout partial telemetry", () => {
  const root = mkdtempSync(path.join(tmpdir(), "cli-offload-partial-"));
  try {
    const claudeBin = makeFakeClaude(path.join(root, "cbin"));
    const traceFile = path.join(root, "trace.json");
    const histFile = path.join(root, "history.jsonl");

    // 1) Claude command includes --include-partial-messages and emits phase, stream_chars, idle heartbeats
    const liveRes = runWorker(
      ["--backend", "claude", "--claude-bin", claudeBin, "--progress-interval", "0.08", "--prompt", "stream"],
      {
        env: {
          FAKE_CLAUDE_TRACE: traceFile,
          FAKE_CLAUDE_PARTIAL_STREAM: "1",
          FAKE_CLAUDE_TURN_SLEEP_MS: "220",
        },
      },
    );
    assert.equal(liveRes.status, 0, liveRes.stderr);
    const argv = traceArgv(traceFile);
    assert.ok(argv.includes("--include-partial-messages"), "Claude command must pass --include-partial-messages");
    assert.match(liveRes.stderr, /phase=thinking stream_chars=120 idle=\d+s/);
    assert.match(liveRes.stderr, /phase=tool_input:Write stream_chars=250 idle=\d+s/);

    // 2) Timeout with partial stream recovers turns, tool_calls, session_id, usage, last_state, and --resume hint
    const timeoutJsonRes = runWorker(
      [
        "--backend", "claude", "--claude-bin", claudeBin,
        "--persist-session", "--timeout", "2",
        "--history-file", histFile, "--format", "json", "--prompt", "slow-write",
      ],
      {
        env: {
          CLI_OFFLOAD_NO_HISTORY: "0",
          FAKE_CLAUDE_PARTIAL_STREAM: "1",
          FAKE_CLAUDE_TURN_SLEEP_MS: "0",
          FAKE_CLAUDE_HANG_AFTER_PARTIAL_S: "5.0",
        },
      },
    );
    assert.equal(timeoutJsonRes.status, 124, timeoutJsonRes.stderr);
    const timeoutJson = JSON.parse(timeoutJsonRes.stdout);
    assert.equal(timeoutJson.ok, false);
    assert.equal(timeoutJson.session_id, "claude-sess-123");
    assert.equal(timeoutJson.num_turns, 2);
    assert.equal(timeoutJson.tool_calls, 1);
    assert.deepEqual(timeoutJson.usage, {
      input_tokens: 50,
      cache_read_tokens: 400,
      cache_creation_tokens: 100,
      output_tokens: 80,
    });
    assert.equal(timeoutJson.last_state.phase, "tool_input:Write");
    assert.equal(timeoutJson.last_state.last_tool, "Read");
    assert.equal(timeoutJson.last_state.stream_chars, 250);
    assert.equal(typeof timeoutJson.last_state.idle_s, "number");
    assert.match(timeoutJson.stderr, /phase=tool_input:Write/);
    assert.match(timeoutJson.stderr, /Resume with --resume claude-sess-123/);

    // History ledger also records partial turns, tool_calls, session_id, and usage on exit 124
    const histRec = JSON.parse(readFileSync(histFile, "utf8").trim().split("\n").at(-1));
    assert.equal(histRec.exit_code, 124);
    assert.equal(histRec.turns, 2);
    assert.equal(histRec.tool_calls, 1);
    assert.equal(histRec.session_id, "claude-sess-123");
    assert.equal(histRec.usage.output_tokens, 80);

    // Text mode timeout stderr also prints diagnostic state without --resume when --persist-session is absent
    const timeoutTextRes = runWorker(
      ["--backend", "claude", "--claude-bin", claudeBin, "--timeout", "2", "--prompt", "slow-text"],
      {
        env: {
          FAKE_CLAUDE_PARTIAL_STREAM: "1",
          FAKE_CLAUDE_TURN_SLEEP_MS: "0",
          FAKE_CLAUDE_HANG_AFTER_PARTIAL_S: "5.0",
        },
      },
    );
    assert.equal(timeoutTextRes.status, 124);
    assert.match(timeoutTextRes.stderr, /turns=2, tools=1, phase=tool_input:Write, last_tool=Read, stream_chars=250, idle=\d+s, session=claude-sess-123/);
    assert.doesNotMatch(timeoutTextRes.stderr, /Resume with --resume/);

    // 3) Partial stream + --max-turns still enforces turn cap cleanly (subagent events ignored)
    const partialCapRes = runWorker(
      ["--backend", "claude", "--claude-bin", claudeBin, "--max-turns", "1", "--format", "json", "--prompt", "cap"],
      { env: { FAKE_CLAUDE_PARTIAL_STREAM: "1", FAKE_CLAUDE_TURN_SLEEP_MS: "0" } },
    );
    assert.equal(partialCapRes.status, 125, partialCapRes.stderr);
    assert.match(JSON.parse(partialCapRes.stdout).stderr, /--max-turns=1/);

    // 4) Codex timeout recovers thread_id and running tool phase
    const codexBin = makeFakeCodex(path.join(root, "xbin"));
    const codexTimeoutRes = runWorker(
      ["--backend", "codex", "--codex-bin", codexBin, "--persist-session", "--timeout", "2", "--format", "json", "--prompt", "slow-codex"],
      { env: { FAKE_CODEX_TOOL_CALLS: "1", FAKE_CODEX_HANG_AFTER_TOOL_S: "5.0" } },
    );
    assert.equal(codexTimeoutRes.status, 124, codexTimeoutRes.stderr);
    const codexTimeoutJson = JSON.parse(codexTimeoutRes.stdout);
    assert.equal(codexTimeoutJson.session_id, "codex-thread-456");
    assert.equal(codexTimeoutJson.last_state.phase, "running:command_execution");
    assert.equal(codexTimeoutJson.last_state.last_tool, "command_execution");
    assert.match(codexTimeoutJson.stderr, /Resume with --resume codex-thread-456/);
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});
