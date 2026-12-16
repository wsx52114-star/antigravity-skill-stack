#!/usr/bin/env python3
"""Cross-platform non-interactive wrapper for offloading work to Claude CLI or Codex CLI."""

from __future__ import annotations

import argparse
import contextlib
import copy
import json
import os
import queue
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Iterable, Mapping
from datetime import datetime, timedelta, timezone
from pathlib import Path, PureWindowsPath

if os.name == "nt":
    import msvcrt
else:
    import fcntl

try:
    import tomllib
except ImportError:  # Python 3.10 fallback
    tomllib = None  # type: ignore[assignment]

BACKENDS = ("auto", "claude", "codex")
WORKTREE_NAME_RE = re.compile(r"^[A-Za-z0-9._][A-Za-z0-9._/-]*$")
CLAUDE_EXT_PREFIX = "anthropic.claude-code-"
CLAUDE_EXT_VERSION_RE = re.compile(r"^anthropic\.claude-code-(\d+(?:\.\d+)*)")
CODEX_EXT_PREFIX = "openai.chatgpt-"
CODEX_EXT_VERSION_RE = re.compile(r"^openai\.chatgpt-(\d+(?:\.\d+)*)")
CODEX_MSIX_PREFIX = "OpenAI.Codex_"
CODEX_MSIX_VERSION_RE = re.compile(r"^OpenAI\.Codex_(\d+(?:\.\d+)*)")
CODEX_SOL_VERSION_RE = re.compile(r"(\d+(?:\.\d+)*)")
GIT_READ_ALLOWED_TOOLS = (
    "Read,Grep,Glob,"
    "Bash(git diff --no-ext-diff --no-textconv*),"
    "Bash(git log --no-ext-diff --no-textconv*),"
    "Bash(git show --no-ext-diff --no-textconv*),"
    "Bash(git status*)"
)
GIT_READ_DISALLOWED_TOOLS = (
    "Agent,Task,Edit,Write,NotebookEdit,WebFetch,WebSearch,"
    "Bash(git *--output*),Bash(git *-o *),Bash(git *--ext-diff*),"
    "Bash(git *--textconv*),Bash(git *-c *),Bash(git *--config*),Bash(git *--exec*)"
)
READONLY_DISALLOWED_TOOLS = "Agent,Task,Edit,Write,NotebookEdit,WebFetch,WebSearch"
GIT_READ_SYSTEM_HINT = (
    "For git commands, always include --no-ext-diff --no-textconv on "
    "git diff/log/show and never pass --output."
)
WIN_CMD_UNSAFE_RE = re.compile(r'[&|<>^%!"\r\n]')
PROFILES = ("fast", "balanced", "deep")
REQUESTABLE_PROFILES = PROFILES + ("cli-default",)
PROFILE_RANK = {"fast": 0, "balanced": 1, "deep": 2}
PRESETS = ("eco", "cli-default", "burn")
CONFIG_BACKENDS = ("claude", "codex")
CONFIG_VERSION = 1
EFFORT_CHOICES = ("low", "medium", "high", "xhigh", "max", "ultra", "default")
CONFIG_ENV_VARS = (
    "CLI_OFFLOAD_CONFIG_FILE",
    "CLI_OFFLOAD_BACKEND",
    "CLI_OFFLOAD_PROFILE",
    "CLI_OFFLOAD_MAX_PROFILE",
)
# Built-in model tiers per preset. (None, None) omits --model/-m and --effort/-c so
# the CLI's own ~/.claude/settings.json or ~/.codex/config.toml default applies.
PRESET_DEFAULTS: dict[str, dict[str, dict[str, tuple[str | None, str | None]]]] = {
    "eco": {
        "fast": {"claude": ("sonnet", "medium"), "codex": ("sol", "medium")},
        "balanced": {"claude": ("sonnet", "medium"), "codex": ("sol", "medium")},
        "deep": {"claude": ("opus", "high"), "codex": ("astra", "high")},
    },
    "cli-default": {
        "fast": {"claude": (None, None), "codex": (None, None)},
        "balanced": {"claude": (None, None), "codex": (None, None)},
        "deep": {"claude": (None, None), "codex": (None, None)},
    },
    "burn": {
        "fast": {"claude": ("sonnet", "medium"), "codex": ("sol", "medium")},
        "balanced": {"claude": ("opus", "medium"), "codex": ("astra", "medium")},
        "deep": {"claude": ("fable", "high"), "codex": ("astra", "high")},
    },
}
PRESET_META: dict[str, dict[str, object]] = {
    "eco": {"confirmBeforeDeep": True, "respectCliDefault": False, "maxProfile": "deep"},
    "cli-default": {"confirmBeforeDeep": True, "respectCliDefault": True, "maxProfile": "deep"},
    "burn": {"confirmBeforeDeep": False, "respectCliDefault": False, "maxProfile": "deep"},
}
PROFILE_DEFAULTS = PRESET_DEFAULTS["eco"]
CLAUDE_MODEL_FAMILIES = ("fable", "opus", "sonnet", "haiku")
CODEX_MODEL_FAMILIES = ("astra", "sol", "terra", "luna")
CLAUDE_HYPHEN_VER_RE = re.compile(
    r"^(claude-(?:fable|opus|sonnet|haiku))-(\d+)-(\d+)(?![0-9])(.*)$",
    re.I,
)
CLAUDE_DOT_VER_RE = re.compile(
    r"^(claude-(?:fable|opus|sonnet|haiku))-(\d+)\.(\d+)(.*)$",
    re.I,
)
CLAUDE_VERSION_RE = re.compile(
    r"^claude-[a-z]+-(\d+)(?:-(\d+))?(?:-\d{8})?$",
    re.I,
)
CODEX_TOOL_ITEM_TYPES = frozenset(
    {"command_execution", "mcp_tool_call", "file_change", "web_search"}
)
SCAN_EXCLUDED_DIRS = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        "node_modules",
        ".venv",
        "venv",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        "build",
        "dist",
        "out",
        "target",
        ".next",
        ".nuxt",
        ".turbo",
        ".cache",
        "coverage",
        "vendor",
        "third_party",
        "bin",
        "obj",
    }
)
SCAN_BINARY_EXTS = frozenset(
    {
        ".exe",
        ".dll",
        ".so",
        ".dylib",
        ".a",
        ".o",
        ".obj",
        ".elf",
        ".hex",
        ".bin",
        ".png",
        ".jpg",
        ".jpeg",
        ".gif",
        ".webp",
        ".ico",
        ".bmp",
        ".pdf",
        ".zip",
        ".7z",
        ".tar",
        ".gz",
        ".bz2",
        ".xz",
        ".woff",
        ".woff2",
        ".ttf",
        ".otf",
        ".pyc",
        ".pyo",
        ".class",
        ".jar",
        ".map",
        ".kvdat",
        ".sqlite",
        ".db",
        ".mp3",
        ".mp4",
        ".wav",
    }
)
SCAN_SKIPPED_FILENAMES = frozenset(
    {
        "package-lock.json",
        "pnpm-lock.yaml",
        "yarn.lock",
        "uv.lock",
        "Cargo.lock",
        "poetry.lock",
        "compile_commands.json",
    }
)
SCAN_MAX_SINGLE_FILE_BYTES = 256 * 1024


def _configure_utf8_io() -> None:
    for stream in (sys.stdout, sys.stderr, sys.stdin):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except (OSError, ValueError):
                pass


def _version_tuple(raw: str, pattern: re.Pattern[str]) -> tuple[int, ...]:
    match = pattern.match(raw)
    if match:
        return tuple(int(piece) for piece in match.group(1).split("."))
    return (0,)


def _claude_version_key(candidate: Path) -> tuple[int, ...]:
    for part in candidate.parts:
        if part.startswith(CLAUDE_EXT_PREFIX):
            return _version_tuple(part, CLAUDE_EXT_VERSION_RE)
    return (0,)


def _codex_ext_version_key(candidate: Path) -> tuple[int, ...]:
    for part in candidate.parts:
        if part.startswith(CODEX_EXT_PREFIX):
            return _version_tuple(part, CODEX_EXT_VERSION_RE)
    return (0,)


def _codex_msix_version_key(package_name: str) -> tuple[int, ...]:
    return _version_tuple(package_name, CODEX_MSIX_VERSION_RE)


def _resolve_existing_file(raw: str) -> Path | None:
    path = Path(raw).expanduser()
    if path.is_file():
        return path.resolve()
    return None


def discover_claude_binary(
    explicit: str | None = None,
    *,
    home: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> Path | None:
    """Locate local Claude CLI binary in strict priority order."""
    active_env = os.environ if env is None else env
    if explicit:
        return _resolve_existing_file(explicit)

    env_bin = active_env.get("CLAUDE_BIN", "").strip()
    if env_bin:
        return _resolve_existing_file(env_bin)

    which_hit = shutil.which("claude", path=active_env.get("PATH"))
    if which_hit:
        resolved = _resolve_existing_file(which_hit)
        if resolved:
            return resolved

    user_home = Path.home() if home is None else home
    local_candidates = [
        user_home / ".local" / "bin" / "claude.exe",
        user_home / ".local" / "bin" / "claude",
    ]
    appdata = active_env.get("APPDATA", "").strip()
    if appdata:
        local_candidates.extend(
            [
                Path(appdata) / "npm" / "claude.cmd",
                Path(appdata) / "npm" / "claude.exe",
                Path(appdata) / "npm" / "claude",
            ]
        )
    for candidate in local_candidates:
        if candidate.is_file():
            return candidate.resolve()

    ext_roots = [
        user_home / ".antigravity-ide" / "extensions",
        user_home / ".vscode" / "extensions",
        user_home / ".cursor" / "extensions",
    ]
    binary_names = (
        ("claude.exe", "claude.cmd", "claude")
        if os.name == "nt"
        else ("claude", "claude.exe")
    )
    discovered: list[Path] = []
    for root in ext_roots:
        if not root.is_dir():
            continue
        for entry in root.iterdir():
            if not entry.is_dir() or not entry.name.startswith(CLAUDE_EXT_PREFIX):
                continue
            native_dir = entry / "resources" / "native-binary"
            for name in binary_names:
                candidate = native_dir / name
                if candidate.is_file():
                    discovered.append(candidate.resolve())
                    break

    if discovered:
        discovered.sort(key=lambda item: (_claude_version_key(item), str(item)), reverse=True)
        return discovered[0]
    return None


def _windows_codex_msix_packages() -> list[tuple[str, Path]]:
    if os.name != "nt":
        return []
    try:
        import winreg
    except ImportError:
        return []

    key_path = (
        r"Software\Classes\Local Settings\Software\Microsoft\Windows"
        r"\CurrentVersion\AppModel\Repository\Packages"
    )
    packages: list[tuple[str, Path]] = []
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path) as root_key:
            index = 0
            while True:
                try:
                    subkey_name = winreg.EnumKey(root_key, index)
                except OSError:
                    break
                index += 1
                if not subkey_name.startswith(CODEX_MSIX_PREFIX):
                    continue
                try:
                    with winreg.OpenKey(root_key, subkey_name) as pkg_key:
                        folder, _ = winreg.QueryValueEx(pkg_key, "PackageRootFolder")
                    if isinstance(folder, str) and folder.strip():
                        packages.append((subkey_name, Path(folder)))
                except OSError:
                    continue
    except OSError:
        return []
    return packages


def discover_codex_binary(
    explicit: str | None = None,
    *,
    home: Path | None = None,
    env: Mapping[str, str] | None = None,
    msix_packages: Iterable[tuple[str, Path]] | None = None,
) -> Path | None:
    """Locate local Codex CLI binary across PATH, local dirs, IDE extensions, and Windows MSIX."""
    active_env = os.environ if env is None else env
    if explicit:
        return _resolve_existing_file(explicit)

    env_bin = active_env.get("CODEX_BIN", "").strip()
    if env_bin:
        return _resolve_existing_file(env_bin)

    which_hit = shutil.which("codex", path=active_env.get("PATH"))
    if which_hit:
        resolved = _resolve_existing_file(which_hit)
        if resolved:
            return resolved

    user_home = Path.home() if home is None else home
    local_candidates = [
        user_home / ".local" / "bin" / "codex.exe",
        user_home / ".local" / "bin" / "codex",
        Path("/Applications/Codex.app/Contents/Resources/codex"),
    ]
    appdata = active_env.get("APPDATA", "").strip()
    if appdata:
        local_candidates.extend(
            [
                Path(appdata) / "npm" / "codex.cmd",
                Path(appdata) / "npm" / "codex.exe",
                Path(appdata) / "npm" / "codex",
            ]
        )
    for candidate in local_candidates:
        if candidate.is_file():
            return candidate.resolve()

    ext_roots = [
        user_home / ".antigravity-ide" / "extensions",
        user_home / ".vscode" / "extensions",
        user_home / ".cursor" / "extensions",
    ]
    binary_names = (
        ("codex.exe", "codex.cmd", "codex")
        if os.name == "nt"
        else ("codex", "codex.exe")
    )
    ext_hits: list[Path] = []
    for root in ext_roots:
        if not root.is_dir():
            continue
        for entry in root.iterdir():
            if not entry.is_dir() or not entry.name.startswith(CODEX_EXT_PREFIX):
                continue
            bin_dir = entry / "bin"
            if not bin_dir.is_dir():
                continue
            for name in binary_names:
                for candidate in bin_dir.rglob(name):
                    if candidate.is_file():
                        ext_hits.append(candidate.resolve())

    if ext_hits:
        ext_hits.sort(key=lambda item: (_codex_ext_version_key(item), str(item)), reverse=True)
        return ext_hits[0]

    packages = list(_windows_codex_msix_packages() if msix_packages is None else msix_packages)
    msix_hits: list[tuple[tuple[int, ...], Path]] = []
    for pkg_name, pkg_path in packages:
        if pkg_path.is_file():
            msix_hits.append((_codex_msix_version_key(pkg_name), pkg_path.resolve()))
            continue
        for name in ("codex.exe", "codex"):
            candidate = pkg_path / "app" / "resources" / name
            if candidate.is_file():
                msix_hits.append((_codex_msix_version_key(pkg_name), candidate.resolve()))
                break

    if msix_hits:
        msix_hits.sort(key=lambda item: (item[0], str(item[1])), reverse=True)
        return msix_hits[0][1]
    return None


def _validate_windows_cmd_args(cmd: list[str]) -> None:
    """Reject shell metacharacters when invoking Windows .cmd/.bat wrappers (BatBadBut)."""
    if os.name != "nt" or not cmd:
        return
    if Path(cmd[0]).suffix.lower() not in (".cmd", ".bat"):
        return
    for arg in cmd:
        if WIN_CMD_UNSAFE_RE.search(arg):
            raise ValueError(
                'Refusing to pass shell metacharacters (&, |, <, >, ^, %, !, ", newlines) '
                "to a Windows .cmd/.bat CLI wrapper; use a native .exe binary instead."
            )


def _safe_git_read_env(env: Mapping[str, str] | None = None) -> dict[str, str]:
    """Return environment overriding unsafe repo-local git config hooks/monitors/pagers."""
    merged = dict(os.environ if env is None else env)
    merged["GIT_CONFIG_COUNT"] = "3"
    merged["GIT_CONFIG_KEY_0"] = "core.fsmonitor"
    merged["GIT_CONFIG_VALUE_0"] = "false"
    merged["GIT_CONFIG_KEY_1"] = "core.pager"
    merged["GIT_CONFIG_VALUE_1"] = "cat"
    merged["GIT_CONFIG_KEY_2"] = "core.hooksPath"
    merged["GIT_CONFIG_VALUE_2"] = os.devnull
    merged["GIT_OPTIONAL_LOCKS"] = "0"
    return merged


def _split_ndjson_lines(raw: str) -> list[str]:
    """Split lines on LF/CRLF only so U+2028/U+2029 inside JSON strings stay intact."""
    return [line.rstrip("\r") for line in raw.split("\n")]


def _run_capture(
    cmd: list[str],
    *,
    timeout: int,
    cwd: str | None = None,
    prompt: str | None = None,
) -> subprocess.CompletedProcess[str]:
    _validate_windows_cmd_args(cmd)
    return subprocess.run(
        cmd,
        input=prompt,
        text=True,
        encoding="utf-8",
        errors="replace",
        capture_output=True,
        cwd=cwd,
        timeout=timeout,
        check=False,
    )


class MaxTurnsExceededError(RuntimeError):
    """Raised when stream monitoring aborts a worker that exceeded --max-turns or --max-tool-calls."""

    def __init__(
        self,
        backend: str,
        max_turns: int,
        stdout: str,
        stderr: str,
        *,
        message: str | None = None,
    ) -> None:
        super().__init__(
            message or f"{backend} CLI stopped after exceeding --max-turns={max_turns}."
        )
        self.backend = backend
        self.max_turns = max_turns
        self.stdout = stdout
        self.stderr = stderr


class WorkerTimeoutError(subprocess.TimeoutExpired):
    """TimeoutExpired enriched with live stream state for diagnostics and partial telemetry."""

    def __init__(
        self,
        cmd: list[str],
        timeout: float,
        *,
        output: str = "",
        stderr: str = "",
        stream_turns: int = 0,
        tool_calls: int = 0,
        last_tool: str | None = None,
        phase: str = "starting",
        stream_chars: int = 0,
        idle_s: int = 0,
        session_id: str | None = None,
    ) -> None:
        super().__init__(cmd, timeout, output=output, stderr=stderr)
        self.stream_turns = stream_turns
        self.tool_calls = tool_calls
        self.last_tool = last_tool
        self.phase = phase
        self.stream_chars = stream_chars
        self.idle_s = idle_s
        self.session_id = session_id


def _windows_taskkill_path() -> str:
    system_root = os.environ.get("SystemRoot") or os.environ.get("WINDIR") or r"C:\Windows"
    return str(PureWindowsPath(system_root) / "System32" / "taskkill.exe")


def _terminate_process(proc: subprocess.Popen[str], *, force_tree: bool = False) -> None:
    alive = proc.poll() is None
    if not alive and not force_tree:
        return
    if os.name == "nt":
        try:
            subprocess.run(
                [_windows_taskkill_path(), "/PID", str(proc.pid), "/T", "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=5,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            pass
    else:
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except OSError:
            if alive:
                try:
                    proc.terminate()
                except OSError:
                    pass
        if alive:
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                pass
        else:
            time.sleep(0.1)
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            if proc.poll() is None:
                try:
                    proc.kill()
                except OSError:
                    pass
    if proc.poll() is None:
        try:
            proc.terminate()
            proc.wait(timeout=2)
        except (OSError, subprocess.TimeoutExpired):
            try:
                proc.kill()
                proc.wait(timeout=2)
            except (OSError, subprocess.TimeoutExpired):
                pass


def _run_stream(
    cmd: list[str],
    *,
    backend: str,
    timeout: int,
    cwd: str | None = None,
    prompt: str | None = None,
    max_turns: int | None = None,
    max_tool_calls: int | None = None,
    progress_interval: float = 0.0,
    env: Mapping[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run external CLI via Popen, emit stderr progress heartbeats, and enforce turn/tool caps."""
    _validate_windows_cmd_args(cmd)
    popen_kwargs: dict[str, object] = {}
    if os.name == "nt":
        popen_kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        popen_kwargs["start_new_session"] = True

    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
        cwd=cwd,
        env=dict(env) if env is not None else None,
        **popen_kwargs,  # type: ignore[arg-type]
    )

    def _feed_stdin() -> None:
        if proc.stdin is None:
            return
        try:
            if prompt:
                proc.stdin.write(prompt)
            proc.stdin.flush()
        except OSError:
            pass
        finally:
            try:
                proc.stdin.close()
            except OSError:
                pass

    event_q: queue.Queue[tuple[str, str]] = queue.Queue()

    def _pump(stream_name: str, stream: object) -> None:
        try:
            if stream is None:
                return
            for line in iter(stream.readline, ""):  # type: ignore[attr-defined]
                event_q.put((stream_name, line))
        except (OSError, ValueError):
            pass
        finally:
            event_q.put(("eof", stream_name))

    stdin_thread = threading.Thread(target=_feed_stdin, daemon=True)
    out_thread = threading.Thread(target=_pump, args=("stdout", proc.stdout), daemon=True)
    err_thread = threading.Thread(target=_pump, args=("stderr", proc.stderr), daemon=True)
    stdin_thread.start()
    out_thread.start()
    err_thread.start()

    stdout_lines: list[str] = []
    stderr_lines: list[str] = []
    open_streams = 2
    started = time.monotonic()
    last_heartbeat = started
    last_event_at = started
    deadline = started + timeout if timeout > 0 else None
    exited_at: float | None = None
    stream_turns = 0
    tool_calls = 0
    codex_tool_steps = 0
    unidentified_codex_tools = 0
    seen_claude_msg_ids: set[str] = set()
    seen_codex_tool_ids: set[str] = set()
    last_tool: str | None = None
    streaming_tool_name: str | None = None
    phase = "starting"
    stream_chars = 0
    stream_session_id: str | None = None
    limit_triggered = False
    limit_message: str | None = None
    limit_value: int | None = None
    descendants_killed = False

    def _timeout_error() -> WorkerTimeoutError:
        idle_s = int(max(0.0, time.monotonic() - last_event_at))
        return WorkerTimeoutError(
            cmd,
            timeout,
            output="".join(stdout_lines),
            stderr="".join(stderr_lines),
            stream_turns=stream_turns,
            tool_calls=tool_calls,
            last_tool=last_tool,
            phase=phase,
            stream_chars=stream_chars,
            idle_s=idle_s,
            session_id=stream_session_id,
        )

    def _drain_pending() -> None:
        while True:
            try:
                kind, payload = event_q.get_nowait()
            except queue.Empty:
                break
            if kind == "stdout":
                stdout_lines.append(payload)
            elif kind == "stderr":
                stderr_lines.append(payload)

    prev_handlers: dict[int, object] = {}
    if os.name != "nt" and threading.current_thread() is threading.main_thread():
        def _on_term_signal(signum: int, _frame: object) -> None:
            _terminate_process(proc, force_tree=True)
            raise SystemExit(128 + signum)

        for sig in (signal.SIGTERM, getattr(signal, "SIGHUP", None)):
            if sig is None:
                continue
            try:
                prev_handlers[int(sig)] = signal.getsignal(sig)
                signal.signal(sig, _on_term_signal)
            except (OSError, ValueError):
                pass

    try:
        while open_streams > 0:
            now = time.monotonic()
            if exited_at is None and proc.poll() is not None:
                exited_at = now
            if exited_at is not None:
                if ((now - exited_at) >= 1.0 and event_q.empty()) or (now - exited_at) >= 2.0:
                    break
            elif deadline is not None and now >= deadline:
                _terminate_process(proc, force_tree=True)
                descendants_killed = True
                stdin_thread.join(timeout=0.5)
                out_thread.join(timeout=0.2)
                err_thread.join(timeout=0.2)
                _drain_pending()
                raise _timeout_error()

            if progress_interval > 0 and (now - last_heartbeat) >= progress_interval:
                elapsed = int(now - started)
                idle_s = int(max(0.0, now - last_event_at))
                print(
                    f"[cli-worker] progress backend={backend} elapsed={elapsed}s "
                    f"turns={stream_turns} tools={tool_calls} last_tool={last_tool or '-'} "
                    f"phase={phase} stream_chars={stream_chars} idle={idle_s}s",
                    file=sys.stderr,
                    flush=True,
                )
                last_heartbeat = now

            poll_timeout = (
                min(0.2, max(0.01, progress_interval / 2.0))
                if progress_interval > 0
                else 0.2
            )
            try:
                kind, payload = event_q.get(timeout=poll_timeout)
            except queue.Empty:
                continue

            if kind == "eof":
                open_streams -= 1
                continue
            if kind == "stderr":
                stderr_lines.append(payload)
                continue

            stripped = payload.strip()
            if stripped:
                last_event_at = time.monotonic()
            if not stripped.startswith("{"):
                stdout_lines.append(payload)
                continue
            try:
                event = json.loads(stripped)
            except json.JSONDecodeError:
                stdout_lines.append(payload)
                continue
            if not isinstance(event, dict):
                stdout_lines.append(payload)
                continue

            event_type = event.get("type")
            is_claude_subagent = backend == "claude" and bool(event.get("parent_tool_use_id"))
            if event_type != "stream_event":
                stdout_lines.append(payload)
            if stream_session_id is None and not is_claude_subagent:
                sid = event.get("session_id") or event.get("thread_id")
                if isinstance(sid, str) and sid.strip():
                    stream_session_id = sid.strip()

            if backend == "claude":
                if is_claude_subagent:
                    continue
                if event_type == "system":
                    subtype = event.get("subtype")
                    if subtype == "init":
                        phase = "init"
                    elif subtype == "status":
                        status_val = event.get("status")
                        phase = (
                            status_val.strip()
                            if isinstance(status_val, str) and status_val.strip()
                            else "status"
                        )
                elif event_type == "stream_event":
                    ev = event.get("event")
                    if isinstance(ev, dict):
                        ev_type = ev.get("type")
                        if ev_type == "message_start":
                            msg = ev.get("message")
                            msg_id = msg.get("id") if isinstance(msg, dict) else None
                            if (
                                isinstance(msg_id, str)
                                and msg_id
                                and msg_id not in seen_claude_msg_ids
                            ):
                                stream_turns += 1
                                seen_claude_msg_ids.add(msg_id)
                                if (
                                    max_turns is not None
                                    and max_turns > 0
                                    and stream_turns > max_turns
                                ):
                                    limit_triggered = True
                                    limit_value = max_turns
                                    limit_message = (
                                        f"{backend} CLI stopped after exceeding --max-turns={max_turns}."
                                    )
                            phase = "model_turn"
                            stream_chars = 0
                            streaming_tool_name = None
                        elif ev_type == "content_block_start":
                            cb = ev.get("content_block")
                            stream_chars = 0
                            if isinstance(cb, dict):
                                cb_type = cb.get("type")
                                if cb_type in ("thinking", "redacted_thinking"):
                                    phase = "thinking"
                                elif cb_type == "text":
                                    phase = "text"
                                elif cb_type == "tool_use":
                                    cb_name = cb.get("name")
                                    streaming_tool_name = (
                                        cb_name if isinstance(cb_name, str) and cb_name else "tool"
                                    )
                                    phase = f"tool_input:{streaming_tool_name}"
                                elif isinstance(cb_type, str) and cb_type:
                                    phase = cb_type
                        elif ev_type == "content_block_delta":
                            delta = ev.get("delta")
                            if isinstance(delta, dict):
                                d_type = delta.get("type")
                                if d_type == "thinking_delta":
                                    chunk = delta.get("thinking")
                                    if isinstance(chunk, str):
                                        stream_chars += len(chunk)
                                    phase = "thinking"
                                elif d_type == "text_delta":
                                    chunk = delta.get("text")
                                    if isinstance(chunk, str):
                                        stream_chars += len(chunk)
                                    phase = "text"
                                elif d_type == "input_json_delta":
                                    chunk = delta.get("partial_json")
                                    if isinstance(chunk, str):
                                        stream_chars += len(chunk)
                                elif d_type == "signature_delta":
                                    chunk = delta.get("signature")
                                    if isinstance(chunk, str):
                                        stream_chars += len(chunk)
                        elif ev_type == "message_delta":
                            delta = ev.get("delta")
                            stop_reason = (
                                delta.get("stop_reason") if isinstance(delta, dict) else None
                            )
                            if stop_reason == "tool_use":
                                phase = f"running:{streaming_tool_name or last_tool or 'tool'}"
                            elif stop_reason == "end_turn":
                                phase = "finishing"
                elif event_type == "assistant":
                    msg = event.get("message")
                    msg_id = msg.get("id") if isinstance(msg, dict) else None
                    if not isinstance(msg_id, str) or not msg_id or msg_id not in seen_claude_msg_ids:
                        stream_turns += 1
                        if isinstance(msg_id, str) and msg_id:
                            seen_claude_msg_ids.add(msg_id)
                    content = msg.get("content") if isinstance(msg, dict) else None
                    turn_tools: list[str] = []
                    last_block_type: str | None = None
                    if isinstance(content, list):
                        for block in content:
                            if isinstance(block, dict):
                                btype = block.get("type")
                                if isinstance(btype, str) and btype:
                                    last_block_type = btype
                                if btype == "tool_use":
                                    name = block.get("name")
                                    turn_tools.append(name if isinstance(name, str) and name else "tool")
                    if turn_tools:
                        tool_calls += len(turn_tools)
                        last_tool = turn_tools[-1]
                        phase = f"running:{last_tool}"
                        stream_chars = 0
                    elif last_block_type in ("thinking", "redacted_thinking"):
                        phase = "thinking"
                    elif last_block_type == "text":
                        phase = "text"
                    if max_tool_calls is not None and max_tool_calls > 0 and tool_calls > max_tool_calls:
                        limit_triggered = True
                        limit_value = max_tool_calls
                        limit_message = f"{backend} CLI stopped after exceeding --max-tool-calls={max_tool_calls}."
                    elif max_turns is not None and max_turns > 0:
                        if stream_turns > max_turns or (stream_turns == max_turns and bool(turn_tools)):
                            limit_triggered = True
                            limit_value = max_turns
                            limit_message = f"{backend} CLI stopped after exceeding --max-turns={max_turns}."
                elif event_type == "user":
                    phase = "waiting_model"
                    stream_chars = 0
                    streaming_tool_name = None
                elif event_type == "result":
                    phase = "done"
            else:
                if event_type == "thread.started":
                    phase = "init"
                elif event_type == "turn.started":
                    phase = "thinking"
                    stream_chars = 0
                elif event_type == "turn.completed":
                    stream_turns += 1
                    phase = "done"
                    if max_turns is not None and max_turns > 0 and stream_turns > max_turns:
                        limit_triggered = True
                        limit_value = max_turns
                        limit_message = f"{backend} CLI stopped after exceeding --max-turns={max_turns}."
                elif event_type in ("item.started", "item.completed"):
                    item = event.get("item")
                    if isinstance(item, dict) and item.get("type") in CODEX_TOOL_ITEM_TYPES:
                        last_tool = str(item.get("type"))
                        if event_type == "item.started":
                            phase = f"running:{last_tool}"
                            stream_chars = 0
                        else:
                            phase = "waiting_model"
                        item_id = item.get("id")
                        if isinstance(item_id, str) and item_id:
                            if item_id not in seen_codex_tool_ids:
                                codex_tool_steps += 1
                                seen_codex_tool_ids.add(item_id)
                        elif event_type == "item.started":
                            codex_tool_steps += 1
                            unidentified_codex_tools += 1
                        elif event_type == "item.completed":
                            if unidentified_codex_tools > 0:
                                unidentified_codex_tools -= 1
                            else:
                                codex_tool_steps += 1
                        if event_type == "item.completed":
                            tool_calls += 1
                        if max_tool_calls is not None and max_tool_calls > 0 and codex_tool_steps > max_tool_calls:
                            limit_triggered = True
                            limit_value = max_tool_calls
                            limit_message = f"{backend} CLI stopped after exceeding --max-tool-calls={max_tool_calls}."
                        elif max_turns is not None and max_turns > 0:
                            codex_tool_cap = max_turns * 3
                            if event_type == "item.started" and stream_turns >= max_turns:
                                limit_triggered = True
                                limit_value = max_turns
                                limit_message = f"{backend} CLI stopped after exceeding --max-turns={max_turns}."
                            elif max_tool_calls is None and codex_tool_steps > codex_tool_cap:
                                limit_triggered = True
                                limit_value = max_turns
                                limit_message = (
                                    f"{backend} CLI stopped after exceeding --max-turns={max_turns} "
                                    f"(codex tool-step safety cap={codex_tool_cap})."
                                )
                    elif isinstance(item, dict):
                        itype = item.get("type")
                        if itype == "reasoning":
                            phase = "thinking"
                        elif itype in ("agent_message", "message"):
                            phase = "text"
                        text_val = item.get("text")
                        if isinstance(text_val, str):
                            stream_chars = len(text_val)

            if limit_triggered:
                _terminate_process(proc, force_tree=True)
                descendants_killed = True
                stdin_thread.join(timeout=0.5)
                out_thread.join(timeout=0.2)
                err_thread.join(timeout=0.2)
                _drain_pending()
                raise MaxTurnsExceededError(
                    backend,
                    limit_value or 0,
                    "".join(stdout_lines),
                    "".join(stderr_lines),
                    message=limit_message,
                )

        if open_streams > 0:
            _terminate_process(proc, force_tree=True)
            descendants_killed = True
        stdin_thread.join(timeout=0.5)
        if open_streams == 0:
            out_thread.join(timeout=0.5)
            err_thread.join(timeout=0.5)
        else:
            out_thread.join(timeout=0.2)
            err_thread.join(timeout=0.2)
        _drain_pending()
        wait_timeout = (
            (max(0.1, deadline - time.monotonic()) if deadline is not None else None)
            if exited_at is None
            else 1.0
        )
        try:
            returncode = proc.wait(timeout=wait_timeout)
        except subprocess.TimeoutExpired:
            _terminate_process(proc, force_tree=True)
            descendants_killed = True
            _drain_pending()
            raise _timeout_error()
    finally:
        for signum, prev in prev_handlers.items():
            try:
                signal.signal(signum, prev)  # type: ignore[arg-type]
            except (OSError, ValueError):
                pass
        if proc.poll() is None or (open_streams > 0 and not descendants_killed):
            _terminate_process(proc, force_tree=True)

    return subprocess.CompletedProcess(
        cmd,
        returncode,
        "".join(stdout_lines),
        "".join(stderr_lines),
    )


def _is_dir_link_or_junction(path: Path) -> bool:
    """Detect symlinks and Windows junctions/reparse points cleanly on Python 3.10+."""
    try:
        if path.is_symlink():
            return True
    except OSError:
        return True
    is_junction_fn = getattr(path, "is_junction", None)
    if callable(is_junction_fn):
        try:
            if is_junction_fn():
                return True
        except OSError:
            return True
    if os.name == "nt":
        try:
            attrs = getattr(path.lstat(), "st_file_attributes", 0)
            reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x0400)
            if attrs & reparse_flag:
                return True
        except OSError:
            return True
    return False


def _inspect_git_worktree_readiness(root: Path) -> dict[str, object]:
    """Probe whether a directory is a git repo with HEAD and clean status for worktree mode."""
    target = str(root.resolve())
    try:
        top_proc = _run_capture(
            ["git", "rev-parse", "--show-toplevel"],
            timeout=10,
            cwd=target,
        )
    except (OSError, subprocess.TimeoutExpired):
        top_proc = None

    if top_proc is None or top_proc.returncode != 0:
        return {
            "isGitRepo": False,
            "hasHeadCommit": False,
            "dirtyWorkingTree": False,
            "worktreeReady": False,
            "recommendedWriteMode": "edit",
            "writeModeNote": "Not a git repository; use serial --mode edit for L4 writes.",
        }

    try:
        head_proc = _run_capture(
            ["git", "rev-parse", "--verify", "HEAD"],
            timeout=10,
            cwd=target,
        )
        has_head = head_proc.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        has_head = False

    try:
        status_proc = _run_capture(
            ["git", "status", "--porcelain"],
            timeout=10,
            cwd=target,
        )
        dirty = status_proc.returncode == 0 and bool((status_proc.stdout or "").strip())
    except (OSError, subprocess.TimeoutExpired):
        dirty = False

    worktree_ready = has_head
    if not has_head:
        recommended_write_mode = "edit"
        write_mode_note = (
            "Git repository has no commits yet (HEAD missing); use serial --mode edit "
            "or create an initial commit before --mode worktree."
        )
    elif dirty:
        recommended_write_mode = "edit"
        write_mode_note = (
            "Git repository has uncommitted/untracked changes; use --mode worktree if "
            "starting from HEAD, or serial --mode edit if the worker needs uncommitted scaffold files."
        )
    else:
        recommended_write_mode = "worktree"
        write_mode_note = "Clean git repository with HEAD commit; use --mode worktree for isolated L4 edits."

    return {
        "isGitRepo": True,
        "hasHeadCommit": has_head,
        "dirtyWorkingTree": dirty,
        "worktreeReady": worktree_ready,
        "recommendedWriteMode": recommended_write_mode,
        "writeModeNote": write_mode_note,
    }


def scan_repo_size(
    root: Path,
    *,
    threshold_kb: int = 500,
    threshold_files: int = 100,
) -> dict[str, object]:
    """Measure effective source/docs footprint while excluding build, vendor, lock, and binary files."""
    effective_files = 0
    effective_bytes = 0
    skipped_binary = 0
    skipped_large = 0
    skipped_large_bytes = 0

    for dirpath, dirnames, filenames in os.walk(root, topdown=True, followlinks=False):
        kept_dirs: list[str] = []
        for d in sorted(dirnames):
            if d in SCAN_EXCLUDED_DIRS or d.startswith(".pytest"):
                continue
            sub = Path(dirpath) / d
            if _is_dir_link_or_junction(sub):
                continue
            kept_dirs.append(d)
        dirnames[:] = kept_dirs

        for filename in sorted(filenames):
            file_path = Path(dirpath) / filename
            try:
                st = file_path.lstat()
            except OSError:
                continue
            if not stat.S_ISREG(st.st_mode):
                continue
            lower_name = filename.lower()
            if filename in SCAN_SKIPPED_FILENAMES or lower_name.endswith((".min.js", ".min.css")):
                continue
            if file_path.suffix.lower() in SCAN_BINARY_EXTS:
                skipped_binary += 1
                continue
            try:
                size = st.st_size
                with open(file_path, "rb") as fp:
                    head = fp.read(512)
            except OSError:
                continue
            if b"\x00" in head:
                skipped_binary += 1
                continue
            if size > SCAN_MAX_SINGLE_FILE_BYTES:
                skipped_large += 1
                skipped_large_bytes += size
                continue
            effective_files += 1
            effective_bytes += size

    effective_kb = round(effective_bytes / 1024.0, 1)
    hits_bytes = effective_bytes >= threshold_kb * 1024
    hits_files = effective_files >= threshold_files
    recommended = "cli_offload" if (hits_bytes or hits_files) else "gemini_direct"
    large_note = (
        f" (excluded {skipped_large} oversized text files totaling {round(skipped_large_bytes / 1024.0, 1)} KB)"
        if skipped_large > 0
        else ""
    )
    if recommended == "cli_offload":
        reason = (
            f"Effective footprint ({effective_files} files, {effective_kb} KB) meets or exceeds "
            f"offload threshold ({threshold_files} files / {threshold_kb} KB){large_note}."
        )
    else:
        reason = (
            f"Effective footprint ({effective_files} files, {effective_kb} KB) is below "
            f"offload threshold ({threshold_files} files / {threshold_kb} KB); direct Gemini reads are faster and cheaper{large_note}."
        )
    return {
        "ok": True,
        "cwd": str(root.resolve()),
        "effectiveFiles": effective_files,
        "effectiveBytes": effective_bytes,
        "effectiveKB": effective_kb,
        "skippedBinaryFiles": skipped_binary,
        "skippedLargeFiles": skipped_large,
        "skippedLargeBytes": skipped_large_bytes,
        "thresholdKB": threshold_kb,
        "thresholdFiles": threshold_files,
        "recommended": recommended,
        "reason": reason,
        **_inspect_git_worktree_readiness(root),
    }


def _extract_json_object(raw: str) -> dict | None:
    text = raw.strip()
    if not text:
        return None
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass

    for line in reversed(_split_ndjson_lines(text)):
        stripped = line.strip()
        if not stripped.startswith("{"):
            continue
        try:
            parsed = json.loads(stripped)
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            continue

    start = text.find("{")
    end = text.rfind("}")
    if 0 <= start < end:
        try:
            parsed = json.loads(text[start : end + 1])
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            return None
    return None


def _read_claude_configured_model(
    *,
    home: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> str | None:
    """Read top-level model preference from Claude settings.json without touching auth files."""
    active_env = os.environ if env is None else env
    config_dir = active_env.get("CLAUDE_CONFIG_DIR", "").strip()
    base = Path(config_dir).expanduser() if config_dir else (Path.home() if home is None else home) / ".claude"
    settings_path = base / "settings.json"
    try:
        if not settings_path.is_file():
            return None
        parsed = json.loads(settings_path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, json.JSONDecodeError):
        return None
    if isinstance(parsed, dict):
        model = parsed.get("model")
        if isinstance(model, str) and model.strip():
            return model.strip()
    return None


def _read_codex_configured_defaults(
    *,
    home: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> tuple[str | None, str | None]:
    """Read top-level model and reasoning effort from Codex config.toml."""
    active_env = os.environ if env is None else env
    codex_home = active_env.get("CODEX_HOME", "").strip()
    base = Path(codex_home).expanduser() if codex_home else (Path.home() if home is None else home) / ".codex"
    config_path = base / "config.toml"
    try:
        if not config_path.is_file():
            return (None, None)
        raw_bytes = config_path.read_bytes()
    except OSError:
        return (None, None)

    if tomllib is not None:
        try:
            parsed = tomllib.loads(raw_bytes.decode("utf-8", errors="replace"))
            if isinstance(parsed, dict):
                model = parsed.get("model")
                effort = parsed.get("model_reasoning_effort")
                return (
                    model.strip() if isinstance(model, str) and model.strip() else None,
                    effort.strip() if isinstance(effort, str) and effort.strip() else None,
                )
        except Exception:
            return (None, None)

    model_val: str | None = None
    effort_val: str | None = None
    for line in raw_bytes.decode("utf-8", errors="replace").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.startswith("["):
            break
        match = re.match(r'^(model|model_reasoning_effort)\s*=\s*["\']([^"\']+)["\']', stripped)
        if match:
            key, val = match.group(1), match.group(2).strip()
            if key == "model" and val:
                model_val = val
            elif key == "model_reasoning_effort" and val:
                effort_val = val
    return (model_val, effort_val)


def _format_display_model(model: str | None) -> str:
    """Format resolved Claude/Codex model ID into unified dotted version display."""
    if not model or not model.strip():
        return "default"
    cleaned = model.strip()
    match = CLAUDE_HYPHEN_VER_RE.match(cleaned)
    if match:
        return f"{match.group(1).lower()}-{match.group(2)}.{match.group(3)}{match.group(4)}"
    if cleaned.lower().startswith(("claude-", "gpt-")):
        return cleaned.lower()
    return cleaned


def _normalize_claude_cli_model(model: str) -> str:
    """Convert dotted user input (e.g. claude-fable-5.2) to Claude CLI's hyphenated ID."""
    cleaned = model.strip()
    match = CLAUDE_DOT_VER_RE.match(cleaned)
    if match:
        return f"{match.group(1).lower()}-{match.group(2)}-{match.group(3)}{match.group(4)}"
    return cleaned


def _claude_id_rank_key(
    raw_id: str,
    *,
    is_main: bool = True,
) -> tuple[bool, bool, tuple[int, ...], str] | None:
    match = CLAUDE_VERSION_RE.match(raw_id)
    if not match:
        return None
    major = int(match.group(1))
    minor = int(match.group(2)) if match.group(2) is not None else 0
    is_undated = not bool(re.search(r"-\d{8}$", raw_id))
    return (is_main, is_undated, (major, minor), raw_id.lower())


def resolve_latest_claude_model(
    family: str,
    *,
    home: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> str | None:
    """Resolve the latest versioned Claude model ID for a family from local caches."""
    fam = family.strip().lower()
    if fam not in CLAUDE_MODEL_FAMILIES:
        return None

    active_env = os.environ if env is None else env
    cfg_dir = active_env.get("CLAUDE_CONFIG_DIR", "").strip()
    custom_cfg_dir = bool(cfg_dir)
    user_home = Path.home() if home is None else home
    claude_dir = Path(cfg_dir).expanduser() if custom_cfg_dir else user_home / ".claude"
    prefix = f"claude-{fam}-"

    candidates: list[tuple[tuple[bool, bool, tuple[int, ...], str], str]] = []
    cat_dir = claude_dir / "cache" / "model-catalog"
    if cat_dir.is_dir():
        try:
            catalog_files = sorted(
                cat_dir.glob("*-cc.json"),
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )
        except OSError:
            catalog_files = []
        for cat_file in catalog_files:
            try:
                parsed = json.loads(cat_file.read_text(encoding="utf-8", errors="replace"))
            except (OSError, json.JSONDecodeError):
                continue
            catalog = parsed.get("catalog") if isinstance(parsed, dict) else None
            config = catalog.get("config") if isinstance(catalog, dict) else None
            models = config.get("models") if isinstance(config, dict) else None
            if not isinstance(models, list):
                continue
            for entry in models:
                if not isinstance(entry, dict):
                    continue
                raw_id = entry.get("id")
                if not isinstance(raw_id, str):
                    continue
                cleaned_id = raw_id.strip()
                if not cleaned_id.lower().startswith(prefix):
                    continue
                section = str(entry.get("section") or "").strip().lower()
                rank = _claude_id_rank_key(cleaned_id, is_main=(section == "main"))
                if rank is not None:
                    candidates.append((rank, cleaned_id))
            if candidates:
                candidates.sort(key=lambda item: item[0], reverse=True)
                return candidates[0][1]

    state_file = (claude_dir / ".claude.json") if custom_cfg_dir else (user_home / ".claude.json")
    try:
        if state_file.is_file():
            state_data = json.loads(state_file.read_text(encoding="utf-8", errors="replace"))
        else:
            state_data = None
    except (OSError, json.JSONDecodeError):
        state_data = None

    if isinstance(state_data, dict):
        opts = state_data.get("additionalModelOptionsCache")
        if isinstance(opts, list):
            for entry in opts:
                if not isinstance(entry, dict):
                    continue
                raw_val = entry.get("value")
                if not isinstance(raw_val, str):
                    continue
                cleaned_id = re.sub(r"\[[^\]]*\]$", "", raw_val).strip()
                if cleaned_id.lower().startswith(prefix):
                    rank = _claude_id_rank_key(cleaned_id, is_main=True)
                    if rank is not None:
                        candidates.append((rank, cleaned_id))
        costs = state_data.get("additionalModelCostsCache")
        if isinstance(costs, dict):
            for raw_key in costs:
                if not isinstance(raw_key, str):
                    continue
                cleaned_id = raw_key.strip()
                if cleaned_id.lower().startswith(prefix):
                    rank = _claude_id_rank_key(cleaned_id, is_main=False)
                    if rank is not None:
                        candidates.append((rank, cleaned_id))

    if not candidates:
        return None
    candidates.sort(key=lambda item: item[0], reverse=True)
    return candidates[0][1]


def resolve_latest_codex_model(
    family: str = "astra",
    *,
    home: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> str | None:
    """Resolve the highest-version visible model slug for a Codex family from models_cache.json."""
    fam = family.strip().lower()
    if not fam:
        return None
    active_env = os.environ if env is None else env
    codex_home = active_env.get("CODEX_HOME", "").strip()
    base = Path(codex_home).expanduser() if codex_home else (Path.home() if home is None else home) / ".codex"
    cache_path = base / "models_cache.json"
    try:
        if not cache_path.is_file():
            return None
        parsed = json.loads(cache_path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, json.JSONDecodeError):
        return None

    models = parsed.get("models") if isinstance(parsed, dict) else parsed
    if not isinstance(models, list):
        return None

    candidates: list[tuple[tuple[bool, tuple[int, ...], int, str], str]] = []
    suffix = f"-{fam}"
    for entry in models:
        if not isinstance(entry, dict):
            continue
        slug = entry.get("slug")
        if not isinstance(slug, str):
            continue
        lower = slug.strip().lower()
        if not lower or (not lower.endswith(suffix) and lower != fam):
            continue
        ver_match = CODEX_SOL_VERSION_RE.search(lower)
        ver_tuple = (
            tuple(int(piece) for piece in ver_match.group(1).split("."))
            if ver_match
            else (0,)
        )
        visibility = str(entry.get("visibility") or "").strip().lower()
        is_visible = visibility != "hide"
        priority = entry.get("priority")
        neg_priority = -priority if isinstance(priority, int) else -999999
        candidates.append(((is_visible, ver_tuple, neg_priority, lower), slug.strip()))

    if not candidates:
        return None
    candidates.sort(key=lambda item: item[0], reverse=True)
    return candidates[0][1]


def resolve_latest_codex_sol_model(
    *,
    home: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> str | None:
    """Resolve the highest-version visible `-sol` model slug from Codex models_cache.json."""
    return resolve_latest_codex_model("sol", home=home, env=env)


def _cap_profile(requested: str, max_profile: str) -> tuple[str, str | None]:
    """Clamp a requested tier to maxProfile; return (effective, capped_from or None)."""
    if (
        requested in PROFILE_RANK
        and max_profile in PROFILE_RANK
        and PROFILE_RANK[requested] > PROFILE_RANK[max_profile]
    ):
        return (max_profile, requested)
    return (requested, None)


def _resolve_backend_profiles(
    backend: str,
    *,
    home: Path | None = None,
    env: Mapping[str, str] | None = None,
    config: Mapping[str, object] | None = None,
    max_profile: str = "deep",
) -> dict[str, dict[str, str]]:
    resolved: dict[str, dict[str, str]] = {}
    for prof_name in PROFILES:
        effective, capped_from = _cap_profile(prof_name, max_profile)
        model, effort = _resolve_profile_model_effort(
            backend, effective, None, None, home=home, env=env, config=config
        )
        entry = {
            "model": _format_display_model(model),
            "effort": effort or "default",
        }
        if capped_from:
            entry["cappedTo"] = effective
        resolved[prof_name] = entry
    return resolved


def _resolve_worker_default(
    backend: str,
    *,
    home: Path | None = None,
    env: Mapping[str, str] | None = None,
    config: Mapping[str, object] | None = None,
    default_profile: str = "balanced",
    max_profile: str = "deep",
) -> tuple[str, str, str]:
    """Return (profile, display model, display effort) for a run without --profile/--model."""
    effective, _ = _cap_profile(default_profile, max_profile)
    model, effort = _resolve_profile_model_effort(
        backend, effective, None, None, home=home, env=env, config=config
    )
    return (effective, _format_display_model(model), effort or "default")


def check_claude_readiness(
    binary: Path | None,
    *,
    timeout: int = 15,
    env: Mapping[str, str] | None = None,
    home: Path | None = None,
    config: Mapping[str, object] | None = None,
    default_profile: str = "balanced",
    max_profile: str = "deep",
) -> dict:
    """Verify local Claude CLI binary and login state without spending API quota."""
    active_env = os.environ if env is None else env
    api_key_set = bool(active_env.get("ANTHROPIC_API_KEY", "").strip())
    resolved_models = {
        fam: _format_display_model(
            resolve_latest_claude_model(fam, home=home, env=active_env) or fam
        )
        for fam in CLAUDE_MODEL_FAMILIES
    }
    profiles = _resolve_backend_profiles(
        "claude", home=home, env=active_env, config=config, max_profile=max_profile
    )
    default_tier, default_model, default_effort = _resolve_worker_default(
        "claude",
        home=home,
        env=active_env,
        config=config,
        default_profile=default_profile,
        max_profile=max_profile,
    )
    result: dict[str, object] = {
        "ok": False,
        "backend": "claude",
        "binary": str(binary) if binary else None,
        "version": None,
        "loggedIn": False,
        "authMethod": None,
        "subscriptionType": None,
        "loginExpiresAt": None,
        "apiKeyEnvSet": api_key_set,
        "configuredModel": _read_claude_configured_model(home=home, env=active_env),
        "resolvedModels": resolved_models,
        "profiles": profiles,
        "workerDefaultProfile": default_tier,
        "workerDefaultModel": default_model,
        "workerDefaultEffort": default_effort,
        "error": None,
    }
    if binary is None:
        result["error"] = "Claude CLI binary not found (check PATH, CLAUDE_BIN, or IDE extensions)."
        return result

    try:
        ver_proc = _run_capture([str(binary), "--version"], timeout=timeout)
        if ver_proc.returncode == 0:
            version_text = ver_proc.stdout.strip() or ver_proc.stderr.strip()
            result["version"] = version_text.splitlines()[0] if version_text else None
        else:
            result["error"] = (ver_proc.stderr or ver_proc.stdout).strip() or (
                f"claude --version exited with {ver_proc.returncode}"
            )
            return result

        auth_proc = _run_capture([str(binary), "auth", "status"], timeout=timeout)
        auth_data = _extract_json_object(auth_proc.stdout) or _extract_json_object(auth_proc.stderr)
        if auth_data is not None:
            logged_in = bool(auth_data.get("loggedIn"))
            result["loggedIn"] = logged_in
            result["authMethod"] = auth_data.get("authMethod")
            result["subscriptionType"] = auth_data.get("subscriptionType")
            result["loginExpiresAt"] = auth_data.get("loginExpiresAt")
        elif auth_proc.returncode != 0 and not api_key_set:
            result["error"] = (auth_proc.stderr or auth_proc.stdout).strip() or (
                f"claude auth status exited with {auth_proc.returncode}"
            )
            return result

        if result["loggedIn"] or api_key_set:
            result["ok"] = True
        else:
            result["error"] = (
                "Claude CLI is not logged in and ANTHROPIC_API_KEY is unset. "
                "Run `claude auth login` (or use --print-login-cmd)."
            )
        return result
    except subprocess.TimeoutExpired:
        result["error"] = f"Claude readiness check timed out after {timeout}s."
        return result
    except OSError as exc:
        result["error"] = f"Failed to execute Claude CLI: {exc}"
        return result


def check_codex_readiness(
    binary: Path | None,
    *,
    timeout: int = 15,
    env: Mapping[str, str] | None = None,
    home: Path | None = None,
    config: Mapping[str, object] | None = None,
    default_profile: str = "balanced",
    max_profile: str = "deep",
) -> dict:
    """Verify local Codex CLI binary and login state without spending API quota."""
    active_env = os.environ if env is None else env
    api_key_set = bool(active_env.get("OPENAI_API_KEY", "").strip())
    configured_model, configured_effort = _read_codex_configured_defaults(home=home, env=active_env)
    latest_sol = resolve_latest_codex_model("sol", home=home, env=active_env)
    latest_astra = resolve_latest_codex_model("astra", home=home, env=active_env)
    resolved_models: dict[str, str | None] = {}
    for fam in CODEX_MODEL_FAMILIES:
        fam_slug = resolve_latest_codex_model(fam, home=home, env=active_env)
        resolved_models[fam] = _format_display_model(fam_slug) if fam_slug else None
    profiles = _resolve_backend_profiles(
        "codex", home=home, env=active_env, config=config, max_profile=max_profile
    )
    default_tier, default_model, default_effort = _resolve_worker_default(
        "codex",
        home=home,
        env=active_env,
        config=config,
        default_profile=default_profile,
        max_profile=max_profile,
    )
    result: dict[str, object] = {
        "ok": False,
        "backend": "codex",
        "binary": str(binary) if binary else None,
        "version": None,
        "loggedIn": False,
        "authMethod": None,
        "apiKeyEnvSet": api_key_set,
        "configuredModel": configured_model,
        "configuredEffort": configured_effort,
        "latestSolModel": latest_sol,
        "latestAstraModel": latest_astra,
        "resolvedModels": resolved_models,
        "profiles": profiles,
        "workerDefaultProfile": default_tier,
        "workerDefaultModel": default_model,
        "workerDefaultEffort": default_effort,
        "error": None,
    }
    if binary is None:
        result["error"] = (
            "Codex CLI binary not found (check PATH, CODEX_BIN, IDE extensions, or Codex app)."
        )
        return result

    try:
        ver_proc = _run_capture([str(binary), "--version"], timeout=timeout)
        if ver_proc.returncode == 0:
            version_text = ver_proc.stdout.strip() or ver_proc.stderr.strip()
            result["version"] = version_text.splitlines()[0] if version_text else None
        else:
            result["error"] = (ver_proc.stderr or ver_proc.stdout).strip() or (
                f"codex --version exited with {ver_proc.returncode}"
            )
            return result

        # Codex writes `Logged in using ChatGPT` to stderr with exit code 0.
        auth_proc = _run_capture([str(binary), "login", "status"], timeout=timeout)
        combined = "\n".join(
            part.strip() for part in (auth_proc.stdout, auth_proc.stderr) if part and part.strip()
        )
        lower = combined.lower()
        logged_in = auth_proc.returncode == 0 and "logged in" in lower and "not logged in" not in lower
        result["loggedIn"] = logged_in
        if logged_in:
            if "chatgpt" in lower:
                result["authMethod"] = "chatgpt"
            elif "api" in lower:
                result["authMethod"] = "api_key"
            else:
                result["authMethod"] = "codex"

        if logged_in or api_key_set:
            result["ok"] = True
        else:
            result["error"] = (
                combined
                or "Codex CLI is not logged in and OPENAI_API_KEY is unset. Run `codex login`."
            )
        return result
    except subprocess.TimeoutExpired:
        result["error"] = f"Codex readiness check timed out after {timeout}s."
        return result
    except OSError as exc:
        result["error"] = f"Failed to execute Codex CLI: {exc}"
        return result


def validate_worktree_name(name: str | None) -> str:
    if not name or not WORKTREE_NAME_RE.match(name) or ".." in name:
        raise ValueError(
            "--worktree-name is required for worktree mode and must match "
            "[A-Za-z0-9._][A-Za-z0-9._/-]* without '..'."
        )
    return name


def validate_resume_id(value: str) -> str:
    if not value or not value.strip():
        raise ValueError("--resume requires a non-empty session or thread ID.")
    if value.startswith("-") or any(ord(ch) < 32 for ch in value):
        raise ValueError(
            "--resume value cannot start with '-' or contain control characters."
        )
    return value


def _resolve_claude_model(
    requested_model: str | None,
    *,
    home: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> str | None:
    if not requested_model:
        return None
    cleaned = requested_model.strip()
    lower = cleaned.lower()
    if lower == "default":
        return None
    if lower in CLAUDE_MODEL_FAMILIES:
        return resolve_latest_claude_model(lower, home=home, env=env) or lower
    return _normalize_claude_cli_model(cleaned)


def _default_user_config(preset: str = "eco") -> dict[str, object]:
    active_preset = preset if preset in PRESETS else "eco"
    meta = PRESET_META[active_preset]
    return {
        "version": CONFIG_VERSION,
        "preset": active_preset,
        "defaultBackend": "auto",
        "respectCliDefault": bool(meta["respectCliDefault"]),
        "maxProfile": str(meta["maxProfile"]),
        "confirmBeforeDeep": bool(meta["confirmBeforeDeep"]),
        "profiles": {},
    }


def _resolve_config_path(
    explicit: str | None = None,
    *,
    home: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> Path:
    """Resolve the personal config path: --config-file > CLI_OFFLOAD_CONFIG_FILE > ~/.config."""
    if explicit and explicit.strip():
        return Path(explicit).expanduser()
    active_env = os.environ if env is None else env
    env_path = active_env.get("CLI_OFFLOAD_CONFIG_FILE", "").strip()
    if env_path:
        return Path(env_path).expanduser()
    user_home = Path.home() if home is None else home
    return user_home / ".config" / "cli-offload" / "config.json"


def _normalize_profile_overrides(
    raw: object,
    warnings: list[str],
) -> dict[str, dict[str, dict[str, str | None]]]:
    result: dict[str, dict[str, dict[str, str | None]]] = {}
    if raw is None:
        return result
    if not isinstance(raw, Mapping):
        warnings.append("ignored non-object 'profiles'")
        return result
    for tier, tier_val in raw.items():
        if tier not in PROFILES:
            warnings.append(f"ignored unknown profile tier {tier!r}")
            continue
        if not isinstance(tier_val, Mapping):
            warnings.append(f"ignored non-object profiles.{tier}")
            continue
        for backend, entry in tier_val.items():
            if backend not in CONFIG_BACKENDS:
                warnings.append(f"ignored unknown backend profiles.{tier}.{backend}")
                continue
            if not isinstance(entry, Mapping):
                warnings.append(f"ignored non-object profiles.{tier}.{backend}")
                continue
            model = entry.get("model")
            if not isinstance(model, str) or not model.strip():
                warnings.append(f"ignored profiles.{tier}.{backend} without a non-empty 'model'")
                continue
            effort = entry.get("effort")
            if effort is not None:
                if isinstance(effort, str) and effort.strip().lower() in EFFORT_CHOICES:
                    effort = effort.strip().lower()
                else:
                    warnings.append(f"ignored invalid effort {effort!r} in profiles.{tier}.{backend}")
                    effort = None
            result.setdefault(tier, {})[backend] = {"model": model.strip(), "effort": effort}
    return result


def _normalize_user_config(raw: Mapping[str, object]) -> tuple[dict[str, object], list[str]]:
    """Validate a parsed config object field by field; invalid fields fall back with a warning."""
    warnings: list[str] = []
    version = raw.get("version", CONFIG_VERSION)
    if isinstance(version, bool) or version != CONFIG_VERSION:
        warnings.append(f"unsupported config version {version!r}; reading as version {CONFIG_VERSION}")
    preset = raw.get("preset", "eco")
    if not isinstance(preset, str) or preset.strip().lower() not in PRESETS:
        warnings.append(f"unknown preset {preset!r}; using 'eco'")
        preset = "eco"
    config = _default_user_config(preset.strip().lower())

    backend = raw.get("defaultBackend")
    if backend is not None:
        if isinstance(backend, str) and backend.strip().lower() in BACKENDS:
            config["defaultBackend"] = backend.strip().lower()
        else:
            warnings.append(f"ignored invalid defaultBackend {backend!r}")
    for key in ("respectCliDefault", "confirmBeforeDeep"):
        value = raw.get(key)
        if value is None:
            continue
        if isinstance(value, bool):
            config[key] = value
        else:
            warnings.append(f"ignored non-boolean {key} {value!r}")
    max_profile = raw.get("maxProfile")
    if max_profile is not None:
        if isinstance(max_profile, str) and max_profile.strip().lower() in PROFILES:
            config["maxProfile"] = max_profile.strip().lower()
        else:
            warnings.append(f"ignored invalid maxProfile {max_profile!r}")
    config["profiles"] = _normalize_profile_overrides(raw.get("profiles"), warnings)
    return (config, warnings)


def _load_user_config(config_path: Path) -> tuple[dict[str, object], bool, str | None]:
    """Load personal config; never raises. Returns (config, configured, warning)."""
    fallback = "using built-in 'eco' defaults"
    try:
        if not config_path.is_file():
            if config_path.exists():
                return (
                    _default_user_config(),
                    False,
                    f"Config path is not a regular file: {config_path}; {fallback}.",
                )
            return (_default_user_config(), False, None)
        text = config_path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as exc:
        return (_default_user_config(), False, f"Could not read {config_path}: {exc}; {fallback}.")
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError as exc:
        return (
            _default_user_config(),
            False,
            f"Malformed JSON in {config_path} ({exc.msg} at line {exc.lineno}); {fallback}.",
        )
    if not isinstance(parsed, dict):
        return (
            _default_user_config(),
            False,
            f"Top-level value in {config_path} must be a JSON object; {fallback}.",
        )
    config, warnings = _normalize_user_config(parsed)
    return (config, True, "; ".join(warnings) if warnings else None)


def _serialize_user_config(config: Mapping[str, object]) -> dict[str, object]:
    profiles_out: dict[str, dict[str, dict[str, str]]] = {}
    raw_profiles = config.get("profiles")
    if isinstance(raw_profiles, Mapping):
        for tier in PROFILES:
            tier_val = raw_profiles.get(tier)
            if not isinstance(tier_val, Mapping):
                continue
            for backend in CONFIG_BACKENDS:
                entry = tier_val.get(backend)
                if not isinstance(entry, Mapping) or not entry.get("model"):
                    continue
                item = {"model": str(entry["model"])}
                if entry.get("effort"):
                    item["effort"] = str(entry["effort"])
                profiles_out.setdefault(tier, {})[backend] = item
    return {
        "version": CONFIG_VERSION,
        "preset": config.get("preset", "eco"),
        "defaultBackend": config.get("defaultBackend", "auto"),
        "respectCliDefault": bool(config.get("respectCliDefault", False)),
        "maxProfile": config.get("maxProfile", "deep"),
        "confirmBeforeDeep": bool(config.get("confirmBeforeDeep", True)),
        "profiles": profiles_out,
    }


def _save_user_config(config_path: Path, config: Mapping[str, object]) -> None:
    """Atomically write config JSON (temp file in same dir + os.replace, 0o600 on POSIX)."""
    parent = config_path.parent
    parent.mkdir(parents=True, exist_ok=True)
    data = json.dumps(_serialize_user_config(config), ensure_ascii=False, indent=2) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=f".{config_path.name}.", suffix=".tmp", dir=str(parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fp:
            fp.write(data)
            fp.flush()
            os.fsync(fp.fileno())
        if os.name != "nt":
            os.chmod(tmp_name, 0o600)
        os.replace(tmp_name, config_path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp_name)
        raise


def _parse_set_profile(raw: str) -> tuple[str, str, str, str | None]:
    """Parse `<tier>:<backend>:<model>[:<effort>]` for --set-profile."""
    parts = raw.split(":")
    if len(parts) < 3:
        raise ValueError(
            f"--set-profile {raw!r} must look like <tier>:<backend>:<model>[:<effort>]."
        )
    tier = parts[0].strip().lower()
    backend = parts[1].strip().lower()
    rest = parts[2:]
    effort: str | None = None
    if len(rest) >= 2:
        effort = rest[-1].strip().lower()
        rest = rest[:-1]
        if effort not in EFFORT_CHOICES:
            raise ValueError(
                f"--set-profile {raw!r} has invalid effort {effort!r} "
                f"(choose from {', '.join(EFFORT_CHOICES)})."
            )
    model = ":".join(rest).strip()
    if tier not in PROFILES:
        raise ValueError(f"--set-profile {raw!r} has invalid tier {tier!r} (choose from {', '.join(PROFILES)}).")
    if backend not in CONFIG_BACKENDS:
        raise ValueError(f"--set-profile {raw!r} has invalid backend {backend!r} (choose from claude, codex).")
    if not model:
        raise ValueError(f"--set-profile {raw!r} requires a non-empty model.")
    return (tier, backend, model, effort)


def _config_update_requested(args: argparse.Namespace) -> bool:
    return any(
        bool(getattr(args, name, None))
        for name in (
            "preset",
            "default_backend",
            "max_profile",
            "confirm_before_deep",
            "no_confirm_before_deep",
            "respect_cli_default",
            "no_respect_cli_default",
            "set_profile",
            "clear_profile_overrides",
            "keep_profile_overrides",
        )
    )


def _apply_config_updates(
    config: Mapping[str, object],
    args: argparse.Namespace,
) -> dict[str, object]:
    """Return a copy of config with --preset/--max-profile/--set-profile/... flags applied."""
    updated = copy.deepcopy(dict(config))
    if not isinstance(updated.get("profiles"), dict):
        updated["profiles"] = {}
    preset = getattr(args, "preset", None)
    set_profiles = getattr(args, "set_profile", None) or []
    if preset:
        meta = PRESET_META[preset]
        updated["preset"] = preset
        updated["respectCliDefault"] = bool(meta["respectCliDefault"])
        updated["confirmBeforeDeep"] = bool(meta["confirmBeforeDeep"])
        if not set_profiles and not getattr(args, "keep_profile_overrides", False):
            updated["profiles"] = {}
    if getattr(args, "default_backend", None):
        updated["defaultBackend"] = args.default_backend
    if getattr(args, "max_profile", None):
        updated["maxProfile"] = args.max_profile
    if getattr(args, "confirm_before_deep", False):
        updated["confirmBeforeDeep"] = True
    elif getattr(args, "no_confirm_before_deep", False):
        updated["confirmBeforeDeep"] = False
    if getattr(args, "respect_cli_default", False):
        updated["respectCliDefault"] = True
    elif getattr(args, "no_respect_cli_default", False):
        updated["respectCliDefault"] = False
    if getattr(args, "clear_profile_overrides", False):
        updated["profiles"] = {}
    for raw in set_profiles:
        tier, backend, model, effort = _parse_set_profile(raw)
        updated["profiles"].setdefault(tier, {})[backend] = {"model": model, "effort": effort}  # type: ignore[union-attr]
    updated["version"] = CONFIG_VERSION
    return updated


def _profile_override(
    config: Mapping[str, object],
    tier: str,
    backend: str,
) -> Mapping[str, object] | None:
    profiles = config.get("profiles")
    if not isinstance(profiles, Mapping):
        return None
    tier_val = profiles.get(tier)
    if not isinstance(tier_val, Mapping):
        return None
    entry = tier_val.get(backend)
    if isinstance(entry, Mapping) and isinstance(entry.get("model"), str) and entry["model"]:
        return entry
    return None


def _profile_base_model_effort(
    backend: str,
    profile: str | None,
    config: Mapping[str, object],
) -> tuple[str | None, str | None]:
    """Resolve (model, effort) from preset + per-profile overrides, before explicit CLI flags."""
    if profile == "cli-default":
        return (None, None)
    tier = profile if profile in PROFILES else "balanced"
    override = _profile_override(config, tier, backend)
    if override is None and bool(config.get("respectCliDefault", False)):
        return (None, None)
    preset = config.get("preset")
    preset_key = preset if isinstance(preset, str) and preset in PRESET_DEFAULTS else "eco"
    model, effort = PRESET_DEFAULTS[preset_key][tier][backend]
    if override is not None:
        model = str(override["model"])
        if override.get("effort"):
            effort = str(override["effort"])
    return (model, effort)


def _downgrade_unavailable_fable(
    model: str,
    *,
    home: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> str:
    """Swap a profile's `fable` alias for the latest Opus when the local catalog lacks Fable."""
    if model.strip().lower() != "fable":
        return model
    if resolve_latest_claude_model("fable", home=home, env=env) is not None:
        return model
    latest_opus = resolve_latest_claude_model("opus", home=home, env=env)
    return latest_opus if latest_opus else model


def _resolve_profile_model_effort(
    backend: str,
    profile: str | None,
    requested_model: str | None,
    requested_effort: str | None,
    *,
    home: Path | None = None,
    env: Mapping[str, str] | None = None,
    config: Mapping[str, object] | None = None,
) -> tuple[str | None, str | None]:
    """Resolve effective model and effort from preset/profile config with explicit flag overrides."""
    active_config = config if config is not None else _default_user_config()
    prof_model, prof_effort = _profile_base_model_effort(backend, profile, active_config)

    from_profile = requested_model is None
    raw_model = requested_model if requested_model is not None else prof_model
    raw_effort = requested_effort if requested_effort is not None else prof_effort

    effective_effort: str | None
    if not raw_effort or raw_effort.strip().lower() == "default":
        effective_effort = None
    else:
        effective_effort = raw_effort.strip()

    if raw_model is None:
        return (None, effective_effort)

    if backend == "claude":
        if from_profile:
            raw_model = _downgrade_unavailable_fable(raw_model, home=home, env=env)
        effective_model = _resolve_claude_model(raw_model, home=home, env=env)
        return (effective_model, effective_effort)

    effective_model = _resolve_codex_model(raw_model, home=home, env=env)
    return (effective_model, effective_effort)


def build_claude_command(binary: Path, args: argparse.Namespace) -> list[str]:
    """Build non-interactive Claude CLI command without using --bare (preserves OAuth)."""
    cmd = [
        str(binary),
        "-p",
        "--output-format",
        "stream-json",
        "--verbose",
        "--include-partial-messages",
        "--permission-prompts",
        "none",
    ]
    if not args.persist_session and not args.resume:
        cmd.append("--no-session-persistence")

    profile = getattr(args, "profile", None) or "balanced"
    model, effort = _resolve_profile_model_effort(
        "claude", profile, args.model, args.effort, config=getattr(args, "user_config", None)
    )
    if model:
        cmd.extend(["--model", model])
    if effort:
        if effort.lower() == "ultra":
            raise ValueError(
                "Claude CLI does not support --effort ultra "
                "(supported: low, medium, high, xhigh, max)."
            )
        cmd.extend(["--effort", effort])

    if args.mode == "cold":
        if args.resume:
            raise ValueError("--resume cannot be combined with --mode cold.")
        cmd.extend(["--tools", "", "--safe-mode", "--permission-mode", "plan"])
    elif args.mode == "readonly":
        if args.allow_git_read:
            cmd.extend(
                [
                    "--restricted",
                    "--strict-mcp-config",
                    "--permission-mode",
                    "plan",
                    "--tools",
                    "Read,Grep,Glob,Bash",
                    "--allowedTools",
                    GIT_READ_ALLOWED_TOOLS,
                    "--disallowedTools",
                    GIT_READ_DISALLOWED_TOOLS,
                ]
            )
        else:
            cmd.extend(
                [
                    "--restricted",
                    "--strict-mcp-config",
                    "--permission-mode",
                    "plan",
                    "--disallowedTools",
                    READONLY_DISALLOWED_TOOLS,
                ]
            )
    elif args.mode == "worktree":
        worktree_name = validate_worktree_name(args.worktree_name)
        cmd.extend(["--worktree", worktree_name, "--permission-mode", "acceptEdits"])
        if args.allowed_tools:
            cmd.extend(["--allowedTools", args.allowed_tools])
    elif args.mode == "edit":
        cmd.extend(["--permission-mode", "acceptEdits"])
        if args.allowed_tools:
            cmd.extend(["--allowedTools", args.allowed_tools])
    else:
        raise ValueError(f"Unsupported mode: {args.mode}")

    append_prompt = args.append_system_prompt or ""
    if args.mode == "readonly" and args.allow_git_read:
        append_prompt = f"{append_prompt} {GIT_READ_SYSTEM_HINT}".strip() if append_prompt else GIT_READ_SYSTEM_HINT
    if append_prompt:
        cmd.extend(["--append-system-prompt", append_prompt])
    if args.mode != "cold":
        for extra_dir in args.add_dir or []:
            cmd.extend(["--add-dir", extra_dir])
    if args.resume:
        resume_id = validate_resume_id(args.resume)
        cmd.extend(["--resume", resume_id])
    if args.max_budget_usd is not None:
        cmd.extend(["--max-budget-usd", str(args.max_budget_usd)])
    return cmd


def _map_codex_effort(effort: str | None) -> str | None:
    if not effort or effort.lower() == "default":
        return None
    return effort.strip()


def _resolve_codex_model(
    requested_model: str | None,
    *,
    home: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> str | None:
    if requested_model is None:
        return resolve_latest_codex_model("astra", home=home, env=env)
    cleaned = requested_model.strip()
    lower = cleaned.lower()
    if lower == "default":
        return None
    if lower in CODEX_MODEL_FAMILIES:
        return resolve_latest_codex_model(lower, home=home, env=env)
    return cleaned


def build_codex_command(
    binary: Path,
    args: argparse.Namespace,
    *,
    last_message_file: Path,
    effective_cwd: str | None,
    home: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> list[str]:
    """Build non-interactive Codex CLI command (`codex exec` or `codex exec resume`)."""
    if args.mode == "worktree":
        validate_worktree_name(args.worktree_name)

    profile = getattr(args, "profile", None) or "balanced"
    model, effort = _resolve_profile_model_effort(
        "codex",
        profile,
        args.model,
        args.effort,
        home=home,
        env=env,
        config=getattr(args, "user_config", None),
    )
    mapped_effort = _map_codex_effort(effort)

    if args.resume:
        resume_id = validate_resume_id(args.resume)
        if args.mode == "cold":
            raise ValueError("--resume cannot be combined with --mode cold.")
        if args.mode == "worktree":
            raise ValueError(
                "--resume cannot be combined with --mode worktree on Codex "
                "(Codex CLI rejects '--worktree' on 'exec resume'; "
                "resume with --mode edit --cwd <worktree-path> instead)."
            )
        resume_sandbox = "read-only" if args.mode == "readonly" else "workspace-write"
        cmd = [
            str(binary),
            "exec",
            "resume",
            "--json",
            "-o",
            str(last_message_file),
            "--skip-git-repo-check",
        ]
        if not args.persist_session:
            cmd.append("--ephemeral")
        if model and model.lower() != "default":
            cmd.extend(["-m", model])
        if mapped_effort:
            cmd.extend(["-c", f"model_reasoning_effort={mapped_effort}"])
        cmd.extend(["-c", f"sandbox_mode={resume_sandbox}"])
        cmd.extend(["--", resume_id, "-"])
        return cmd

    cmd = [
        str(binary),
        "exec",
        "--json",
        "-o",
        str(last_message_file),
        "--skip-git-repo-check",
    ]
    if not args.persist_session and args.mode != "worktree":
        cmd.append("--ephemeral")
    if model and model.lower() != "default":
        cmd.extend(["-m", model])
    if mapped_effort:
        cmd.extend(["-c", f"model_reasoning_effort={mapped_effort}"])

    if args.mode in ("cold", "readonly"):
        cmd.extend(["-s", "read-only"])
    elif args.mode == "worktree":
        cmd.extend(["--worktree", "-s", "workspace-write"])
    elif args.mode == "edit":
        cmd.extend(["-s", "workspace-write"])
    else:
        raise ValueError(f"Unsupported mode: {args.mode}")

    if effective_cwd:
        cmd.extend(["-C", effective_cwd])
    if args.mode != "cold":
        for extra_dir in args.add_dir or []:
            cmd.extend(["--add-dir", extra_dir])

    cmd.append("-")
    return cmd


def _int_or_none(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def _float_or_none(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def parse_claude_json(raw_stdout: str) -> dict:
    """Parse Claude --output-format stream-json NDJSON or single JSON output."""
    parsed: dict | None = None
    has_result_event = False
    tool_calls = 0
    resolved_model: str | None = None
    fallback_session_id: str | None = None
    seen_msg_ids: set[str] = set()
    fallback_turns = 0
    last_usage: dict | None = None

    for line in _split_ndjson_lines(raw_stdout):
        stripped = line.strip()
        if not stripped.startswith("{"):
            continue
        try:
            event = json.loads(stripped)
        except json.JSONDecodeError:
            continue
        if not isinstance(event, dict):
            continue
        event_type = event.get("type")
        if event_type == "stream_event":
            continue
        if fallback_session_id is None:
            sid = event.get("session_id")
            if isinstance(sid, str) and sid.strip():
                fallback_session_id = sid.strip()
        if event_type == "system" and event.get("subtype") == "init":
            init_model = event.get("model")
            if isinstance(init_model, str) and init_model.strip():
                resolved_model = init_model.strip()
        elif event_type == "assistant":
            is_subagent = bool(event.get("parent_tool_use_id"))
            msg = event.get("message")
            if isinstance(msg, dict):
                if not is_subagent:
                    msg_id = msg.get("id")
                    if not isinstance(msg_id, str) or not msg_id or msg_id not in seen_msg_ids:
                        fallback_turns += 1
                        if isinstance(msg_id, str) and msg_id:
                            seen_msg_ids.add(msg_id)
                if resolved_model is None:
                    msg_model = msg.get("model")
                    if isinstance(msg_model, str) and msg_model.strip():
                        resolved_model = msg_model.strip()
                if not is_subagent and isinstance(msg.get("usage"), dict):
                    last_usage = msg["usage"]
            content = msg.get("content") if isinstance(msg, dict) else None
            if not is_subagent and isinstance(content, list):
                for block in content:
                    if isinstance(block, dict) and block.get("type") == "tool_use":
                        tool_calls += 1
        elif event_type == "result":
            parsed = event
            has_result_event = True

    if parsed is None:
        parsed = _extract_json_object(raw_stdout)

    if parsed is None:
        return {
            "result": raw_stdout.strip(),
            "is_error": False,
            "session_id": fallback_session_id,
            "duration_ms": None,
            "num_turns": fallback_turns or None,
            "total_cost_usd": None,
            "usage": None,
            "tool_calls": tool_calls,
            "resolved_model": resolved_model,
            "parsed": False,
        }
    if resolved_model is None and isinstance(parsed.get("modelUsage"), dict):
        for model_key in parsed["modelUsage"]:
            if isinstance(model_key, str) and model_key.strip():
                resolved_model = model_key.strip()
                break
    raw_usage = parsed.get("usage")
    if not isinstance(raw_usage, dict) and not has_result_event:
        raw_usage = last_usage
    usage: dict[str, int | None] | None = None
    if isinstance(raw_usage, dict):
        in_tok = _int_or_none(raw_usage.get("input_tokens"))
        cache_read = _int_or_none(raw_usage.get("cache_read_input_tokens"))
        cache_write = _int_or_none(raw_usage.get("cache_creation_input_tokens"))
        out_tok = _int_or_none(raw_usage.get("output_tokens"))
        if any(v is not None for v in (in_tok, cache_read, cache_write, out_tok)):
            usage = {
                "input_tokens": in_tok,
                "cache_read_tokens": cache_read,
                "cache_creation_tokens": cache_write,
                "output_tokens": out_tok,
            }
    num_turns = parsed.get("num_turns")
    if num_turns is None and fallback_turns > 0:
        num_turns = fallback_turns
    return {
        "result": parsed.get("result") if isinstance(parsed.get("result"), str) else "",
        "is_error": bool(parsed.get("is_error", False)),
        "session_id": parsed.get("session_id") or fallback_session_id,
        "duration_ms": parsed.get("duration_ms"),
        "num_turns": num_turns,
        "total_cost_usd": _float_or_none(parsed.get("total_cost_usd")),
        "usage": usage,
        "tool_calls": tool_calls,
        "resolved_model": resolved_model,
        "parsed": True,
    }


def parse_codex_output(raw_stdout: str, last_message_file: Path | None = None) -> dict:
    """Parse Codex `exec --json` JSONL events and optional `-o` last-message file."""
    session_id: str | None = None
    last_agent_text = ""
    error_messages: list[str] = []
    turns = 0
    tool_calls = 0
    is_error = False
    in_tok_total = 0
    cache_read_total = 0
    out_tok_total = 0
    has_in = False
    has_cache_read = False
    has_out = False

    for line in _split_ndjson_lines(raw_stdout):
        stripped = line.strip()
        if not stripped.startswith("{"):
            continue
        try:
            event = json.loads(stripped)
        except json.JSONDecodeError:
            continue
        if not isinstance(event, dict):
            continue

        if session_id is None:
            tid = event.get("thread_id") or event.get("session_id")
            if isinstance(tid, str) and tid:
                session_id = tid

        event_type = event.get("type")
        if event_type == "turn.completed":
            turns += 1
            raw_usage = event.get("usage")
            if isinstance(raw_usage, dict):
                in_tok = _int_or_none(raw_usage.get("input_tokens"))
                if in_tok is not None:
                    in_tok_total += in_tok
                    has_in = True
                cached_raw = raw_usage.get("cached_input_tokens")
                if cached_raw is None:
                    cached_raw = raw_usage.get("cache_read_input_tokens")
                cache_read = _int_or_none(cached_raw)
                if cache_read is not None:
                    cache_read_total += cache_read
                    has_cache_read = True
                out_tok = _int_or_none(raw_usage.get("output_tokens"))
                if out_tok is not None:
                    out_tok_total += out_tok
                    has_out = True
        elif event_type in ("error", "turn.failed"):
            is_error = True
            err = event.get("error")
            if isinstance(err, dict) and isinstance(err.get("message"), str):
                error_messages.append(err["message"])
            elif isinstance(event.get("message"), str):
                error_messages.append(event["message"])
        elif event_type == "item.completed":
            item = event.get("item")
            if isinstance(item, dict):
                item_type = item.get("type")
                if item_type in CODEX_TOOL_ITEM_TYPES:
                    tool_calls += 1
                elif item_type in ("agent_message", "message"):
                    text = item.get("text")
                    if isinstance(text, str) and text.strip():
                        last_agent_text = text.strip()
                    elif isinstance(item.get("content"), list):
                        parts = [
                            chunk.get("text", "")
                            for chunk in item["content"]
                            if isinstance(chunk, dict) and isinstance(chunk.get("text"), str)
                        ]
                        joined = "\n".join(p for p in parts if p).strip()
                        if joined:
                            last_agent_text = joined

    file_text = ""
    if last_message_file is not None and last_message_file.is_file():
        file_text = last_message_file.read_text(encoding="utf-8", errors="replace").strip()

    result_text = file_text or last_agent_text or "\n".join(error_messages).strip()
    if not result_text and not session_id:
        result_text = raw_stdout.strip()

    usage: dict[str, int | None] | None = None
    if has_in or has_cache_read or has_out:
        usage = {
            "input_tokens": in_tok_total if has_in else None,
            "cache_read_tokens": cache_read_total if has_cache_read else None,
            "cache_creation_tokens": None,
            "output_tokens": out_tok_total if has_out else None,
        }

    return {
        "result": result_text,
        "is_error": is_error,
        "session_id": session_id,
        "duration_ms": None,
        "num_turns": turns or None,
        "total_cost_usd": None,
        "usage": usage,
        "tool_calls": tool_calls,
        "error_message": "\n".join(error_messages).strip(),
    }


def _format_worker_meta(
    backend: str,
    ok: bool,
    mode: str,
    model: str,
    summary: Mapping[str, object],
    *,
    effort: str | None = None,
    capped_from: str | None = None,
) -> str:
    cost = _float_or_none(summary.get("total_cost_usd"))
    cost_str = f"{cost:.4f}" if cost is not None else "n/a"

    usage = summary.get("usage")
    if isinstance(usage, Mapping):
        in_tok = usage.get("input_tokens")
        cache_write = usage.get("cache_creation_tokens")
        cache_read = usage.get("cache_read_tokens")
        out_tok = usage.get("output_tokens")
        parts = [f"in={in_tok if in_tok is not None else 'n/a'}"]
        if cache_write is not None:
            parts.append(f"cache_write={cache_write}")
        parts.append(f"cache_read={cache_read if cache_read is not None else 'n/a'}")
        parts.append(f"out={out_tok if out_tok is not None else 'n/a'}")
        tokens_str = f"tokens({','.join(parts)})"
    else:
        tokens_str = "tokens=n/a"

    duration = summary.get("duration_ms")
    duration_str = f"{duration}ms" if duration is not None else "n/a"
    turns = summary.get("num_turns")
    turns_str = str(turns) if turns is not None else "n/a"
    tool_calls = _int_or_none(summary.get("tool_calls"))
    tools_part = f" tools={tool_calls}" if tool_calls is not None else ""
    capped_part = f" capped_from={capped_from}" if capped_from else ""
    return (
        f"[cli-worker] backend={backend} ok={ok} mode={mode} model={model} "
        f"effort={effort or 'default'} duration={duration_str} turns={turns_str} "
        f"cost_usd={cost_str} {tokens_str}{tools_part} "
        f"session={summary.get('session_id')}{capped_part}"
    )


def _resolve_history_path(
    explicit: str | None = None,
    *,
    home: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> Path:
    if explicit and explicit.strip():
        return Path(explicit).expanduser()
    active_env = os.environ if env is None else env
    env_path = active_env.get("CLI_OFFLOAD_HISTORY_FILE", "").strip()
    if env_path:
        return Path(env_path).expanduser()
    user_home = Path.home() if home is None else home
    return user_home / ".cache" / "cli-offload" / "history.jsonl"


def _history_disabled(args: argparse.Namespace, env: Mapping[str, str] | None = None) -> bool:
    if getattr(args, "no_history", False):
        return True
    active_env = os.environ if env is None else env
    return active_env.get("CLI_OFFLOAD_NO_HISTORY", "").strip() == "1"


@contextlib.contextmanager
def _file_lock(
    lock_path: Path,
    *,
    lock_timeout: float,
    timeout_message: str,
):
    """Cross-platform advisory/byte-range file lock context manager."""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fp = open(lock_path, "a+b")
    fd = fp.fileno()
    if os.name == "nt" and os.fstat(fd).st_size == 0:
        os.write(fd, b"0")
        fp.flush()

    deadline = time.monotonic() + max(0.0, lock_timeout)
    acquired = False
    try:
        while True:
            try:
                if os.name == "nt":
                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                else:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                acquired = True
                break
            except (BlockingIOError, OSError):
                if time.monotonic() >= deadline:
                    raise TimeoutError(timeout_message)
                time.sleep(0.05)
        yield
    finally:
        if acquired:
            try:
                if os.name == "nt":
                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
                else:
                    fcntl.flock(fd, fcntl.LOCK_UN)
            except OSError:
                pass
        fp.close()


def _append_history(path: Path, record: Mapping[str, object]) -> None:
    lock_path = path.parent / f"{path.name}.lock"
    line = json.dumps(dict(record), ensure_ascii=False) + "\n"
    try:
        with _file_lock(
            lock_path,
            lock_timeout=5.0,
            timeout_message=f"Timed out waiting for history lock: {lock_path}",
        ):
            if os.name == "nt":
                with open(path, "a", encoding="utf-8") as fp:
                    fp.write(line)
            else:
                fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
                with os.fdopen(fd, "a", encoding="utf-8") as fp:
                    fp.write(line)
                try:
                    os.chmod(path, 0o600)
                except OSError:
                    pass
    except (OSError, TimeoutError):
        pass


def _parse_iso_utc(raw: object) -> datetime | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    text = raw.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _compute_stats(
    history_path: Path,
    *,
    days: int = 30,
    now: datetime | None = None,
) -> dict[str, object]:
    cutoff = None
    if days > 0:
        ref = now if now is not None else datetime.now(timezone.utc)
        cutoff = ref - timedelta(days=days)

    entries: list[dict[str, object]] = []
    if history_path.is_file():
        try:
            raw_lines = _split_ndjson_lines(
                history_path.read_text(encoding="utf-8", errors="replace")
            )
        except OSError:
            raw_lines = []
        for line in raw_lines:
            stripped = line.strip()
            if not stripped.startswith("{"):
                continue
            try:
                obj = json.loads(stripped)
            except json.JSONDecodeError:
                continue
            if not isinstance(obj, dict):
                continue
            if cutoff is not None:
                dt = _parse_iso_utc(obj.get("ts"))
                if dt is None or dt < cutoff:
                    continue
            entries.append(obj)

    def _empty_bucket() -> dict[str, object]:
        return {
            "runs": 0,
            "okRuns": 0,
            "failedRuns": 0,
            "successRate": 0.0,
            "totalDurationMs": 0,
            "avgDurationMs": 0,
            "totalTurns": 0,
            "totalToolCalls": 0,
            "totalCostUsd": 0.0,
            "inputTokens": 0,
            "cacheCreationTokens": 0,
            "cacheReadTokens": 0,
            "outputTokens": 0,
        }

    def _accumulate(
        bucket: dict[str, object],
        rec: Mapping[str, object],
        dur_counter: list[int],
    ) -> None:
        bucket["runs"] = int(bucket["runs"]) + 1  # type: ignore[arg-type]
        if rec.get("ok") is True:
            bucket["okRuns"] = int(bucket["okRuns"]) + 1  # type: ignore[arg-type]
        else:
            bucket["failedRuns"] = int(bucket["failedRuns"]) + 1  # type: ignore[arg-type]
        dur = _int_or_none(rec.get("duration_ms"))
        if dur is not None:
            bucket["totalDurationMs"] = int(bucket["totalDurationMs"]) + dur  # type: ignore[arg-type]
            dur_counter[0] += 1
        turns = _int_or_none(rec.get("turns"))
        if turns is not None:
            bucket["totalTurns"] = int(bucket["totalTurns"]) + turns  # type: ignore[arg-type]
        tools = _int_or_none(rec.get("tool_calls"))
        if tools is not None:
            bucket["totalToolCalls"] = int(bucket["totalToolCalls"]) + tools  # type: ignore[arg-type]
        cost = _float_or_none(rec.get("total_cost_usd"))
        if cost is not None:
            bucket["totalCostUsd"] = round(float(bucket["totalCostUsd"]) + cost, 6)  # type: ignore[arg-type]
        usage = rec.get("usage")
        if isinstance(usage, Mapping):
            in_t = _int_or_none(usage.get("input_tokens"))
            cw_t = _int_or_none(usage.get("cache_creation_tokens"))
            cr_t = _int_or_none(usage.get("cache_read_tokens"))
            out_t = _int_or_none(usage.get("output_tokens"))
            if in_t is not None:
                bucket["inputTokens"] = int(bucket["inputTokens"]) + in_t  # type: ignore[arg-type]
            if cw_t is not None:
                bucket["cacheCreationTokens"] = int(bucket["cacheCreationTokens"]) + cw_t  # type: ignore[arg-type]
            if cr_t is not None:
                bucket["cacheReadTokens"] = int(bucket["cacheReadTokens"]) + cr_t  # type: ignore[arg-type]
            if out_t is not None:
                bucket["outputTokens"] = int(bucket["outputTokens"]) + out_t  # type: ignore[arg-type]

    def _finalize(bucket: dict[str, object], dur_count: int) -> None:
        runs = int(bucket["runs"])  # type: ignore[arg-type]
        if runs > 0:
            bucket["successRate"] = round(int(bucket["okRuns"]) / runs, 4)  # type: ignore[arg-type]
        if dur_count > 0:
            bucket["avgDurationMs"] = int(int(bucket["totalDurationMs"]) / dur_count)  # type: ignore[arg-type]

    totals = _empty_bucket()
    totals_dur = [0]
    by_backend: dict[str, dict[str, object]] = {}
    by_backend_dur: dict[str, list[int]] = {}
    for rec in entries:
        _accumulate(totals, rec, totals_dur)
        b_name = str(rec.get("backend") or "unknown")
        if b_name not in by_backend:
            by_backend[b_name] = _empty_bucket()
            by_backend_dur[b_name] = [0]
        _accumulate(by_backend[b_name], rec, by_backend_dur[b_name])

    _finalize(totals, totals_dur[0])
    for name, bucket in by_backend.items():
        _finalize(bucket, by_backend_dur[name][0])

    return {
        "ok": True,
        "historyFile": str(history_path),
        "days": days,
        "totals": totals,
        "byBackend": by_backend,
    }


def _list_git_worktrees(cwd: str | None) -> list[dict[str, object]]:
    try:
        proc = _run_capture(
            ["git", "worktree", "list", "--porcelain"],
            timeout=15,
            cwd=cwd,
        )
    except (OSError, subprocess.TimeoutExpired):
        return []
    if proc.returncode != 0:
        return []

    worktrees: list[dict[str, object]] = []
    current: dict[str, object] = {}

    def _flush() -> None:
        if not current or "path" not in current:
            return
        current.setdefault("head", None)
        current.setdefault("branch", None)
        current.setdefault("bare", False)
        current["is_main"] = len(worktrees) == 0
        worktrees.append(current.copy())

    for line in proc.stdout.splitlines():
        if not line.strip():
            _flush()
            current = {}
            continue
        if line.startswith("worktree "):
            if current:
                _flush()
                current = {}
            raw_path = line[len("worktree ") :].strip()
            try:
                resolved = str(Path(raw_path).resolve())
            except OSError:
                resolved = raw_path
            current["path"] = resolved
        elif line.startswith("HEAD "):
            current["head"] = line[len("HEAD ") :].strip()
        elif line.startswith("branch "):
            branch_ref = line[len("branch ") :].strip()
            if branch_ref.startswith("refs/heads/"):
                branch_ref = branch_ref[len("refs/heads/") :]
            current["branch"] = branch_ref
        elif line.strip() == "bare":
            current["bare"] = True
    _flush()
    return worktrees


def _inspect_worktree_summary(wt_path: Path, branch: str | None) -> dict[str, object]:
    status_text = ""
    diff_stat = ""
    try:
        st = _run_capture(["git", "-C", str(wt_path), "status", "-sb"], timeout=15)
        if st.returncode == 0:
            status_text = st.stdout.strip()
        unstaged = _run_capture(["git", "-C", str(wt_path), "diff", "--stat"], timeout=15)
        staged = _run_capture(
            ["git", "-C", str(wt_path), "diff", "--cached", "--stat"], timeout=15
        )
        parts = [
            p.strip()
            for p in (
                unstaged.stdout if unstaged.returncode == 0 else "",
                staged.stdout if staged.returncode == 0 else "",
            )
            if p.strip()
        ]
        diff_stat = "\n".join(parts)
    except (OSError, subprocess.TimeoutExpired):
        pass
    return {
        "path": str(wt_path),
        "branch": branch,
        "status": status_text,
        "diff_stat": diff_stat,
    }


def _worktree_matches_name(item: Mapping[str, object], name: str) -> bool:
    p = Path(str(item["path"]))
    branch = item.get("branch") if isinstance(item.get("branch"), str) else None
    return p.name == name or branch == name or branch == f"worktree-{name}"


def _find_created_worktree(
    cwd: str | None,
    before_paths: set[str],
    worktree_name: str | None,
    *,
    allow_unmatched_single: bool = True,
) -> dict[str, object] | None:
    after = _list_git_worktrees(cwd)
    if not after:
        return None
    new_secondary = [
        item for item in after if not item.get("is_main") and str(item["path"]) not in before_paths
    ]
    if worktree_name:
        for item in new_secondary:
            if _worktree_matches_name(item, worktree_name):
                return _inspect_worktree_summary(
                    Path(str(item["path"])),
                    item.get("branch") if isinstance(item.get("branch"), str) else None,
                )
        for item in after:
            if item.get("is_main"):
                continue
            if _worktree_matches_name(item, worktree_name):
                return _inspect_worktree_summary(
                    Path(str(item["path"])),
                    item.get("branch") if isinstance(item.get("branch"), str) else None,
                )
    if allow_unmatched_single and len(new_secondary) == 1:
        item = new_secondary[0]
        return _inspect_worktree_summary(
            Path(str(item["path"])),
            item.get("branch") if isinstance(item.get("branch"), str) else None,
        )
    return None


def _default_backend(env: Mapping[str, str] | None = None) -> str:
    active_env = os.environ if env is None else env
    configured = active_env.get("CLI_OFFLOAD_BACKEND", "").strip().lower()
    if configured in BACKENDS:
        return configured
    return "auto"


def _resolve_run_settings(
    args: argparse.Namespace,
    config: Mapping[str, object],
    env: Mapping[str, str] | None = None,
) -> dict[str, object]:
    """Apply flag > env > config > built-in precedence for backend, profile, and maxProfile."""
    active_env = os.environ if env is None else env

    env_backend = active_env.get("CLI_OFFLOAD_BACKEND", "").strip().lower()
    config_backend = config.get("defaultBackend")
    if getattr(args, "backend", None):
        backend = str(args.backend)
    elif env_backend in BACKENDS:
        backend = env_backend
    elif isinstance(config_backend, str) and config_backend in BACKENDS:
        backend = config_backend
    else:
        backend = "auto"

    env_profile = active_env.get("CLI_OFFLOAD_PROFILE", "").strip().lower()
    if getattr(args, "profile", None):
        requested_profile = str(args.profile)
    elif env_profile in REQUESTABLE_PROFILES:
        requested_profile = env_profile
    else:
        requested_profile = "balanced"

    env_max = active_env.get("CLI_OFFLOAD_MAX_PROFILE", "").strip().lower()
    config_max = config.get("maxProfile")
    if env_max in PROFILES:
        max_profile = env_max
    elif isinstance(config_max, str) and config_max in PROFILES:
        max_profile = config_max
    else:
        max_profile = "deep"

    effective_profile, capped_from = _cap_profile(requested_profile, max_profile)
    return {
        "backend": backend,
        "requestedProfile": requested_profile,
        "profile": effective_profile,
        "maxProfile": max_profile,
        "cappedFrom": capped_from,
    }


def _env_overrides(env: Mapping[str, str] | None = None) -> dict[str, str]:
    active_env = os.environ if env is None else env
    overrides: dict[str, str] = {}
    for name in CONFIG_ENV_VARS:
        value = active_env.get(name, "").strip()
        if value:
            overrides[name] = value
    return overrides


def _config_summary(
    config: Mapping[str, object],
    warning: str | None,
    env: Mapping[str, str] | None = None,
) -> dict[str, object]:
    serialized = _serialize_user_config(config)
    return {
        "version": serialized["version"],
        "preset": serialized["preset"],
        "defaultBackend": serialized["defaultBackend"],
        "maxProfile": serialized["maxProfile"],
        "confirmBeforeDeep": serialized["confirmBeforeDeep"],
        "respectCliDefault": serialized["respectCliDefault"],
        "hasProfileOverrides": bool(serialized["profiles"]),
        "profileOverrides": serialized["profiles"],
        "warning": warning,
        "envOverrides": _env_overrides(env),
    }


def _load_prompt(args: argparse.Namespace) -> str:
    if args.prompt is not None:
        return args.prompt
    if args.prompt_file is not None:
        return Path(args.prompt_file).read_text(encoding="utf-8")
    if not sys.stdin.isatty():
        return sys.stdin.read()
    return ""


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run non-interactive Claude CLI or Codex CLI worker tasks with safe defaults."
    )
    parser.add_argument(
        "--backend",
        choices=BACKENDS,
        default=None,
        help=(
            "Target CLI backend (auto, claude, or codex). Precedence: this flag > "
            "CLI_OFFLOAD_BACKEND > config defaultBackend > auto."
        ),
    )
    parser.add_argument(
        "--check", action="store_true", help="Check binary, auth readiness, and model config status."
    )
    config_cmd = parser.add_mutually_exclusive_group()
    config_cmd.add_argument(
        "--show-config",
        action="store_true",
        help="Print the active model config, env overrides, and resolved tiers (zero quota).",
    )
    config_cmd.add_argument(
        "--set-config",
        action="store_true",
        help="Create/update the personal config file atomically with the given config flags.",
    )
    config_cmd.add_argument(
        "--reset-config",
        action="store_true",
        help="Delete the personal config file (restores the unconfigured built-in eco default).",
    )
    parser.add_argument(
        "--config-file",
        help="Override personal config path (default: CLI_OFFLOAD_CONFIG_FILE or ~/.config/cli-offload/config.json).",
    )
    parser.add_argument(
        "--preset",
        choices=PRESETS,
        default=None,
        help=(
            "Model preset: eco (built-in default), cli-default (defer to CLI settings), or burn. "
            "Persisted with --set-config; otherwise applies to this run only."
        ),
    )
    parser.add_argument(
        "--default-backend",
        choices=BACKENDS,
        default=None,
        help="Config defaultBackend (used when --backend and CLI_OFFLOAD_BACKEND are unset).",
    )
    parser.add_argument(
        "--max-profile",
        choices=PROFILES,
        default=None,
        help="Config maxProfile cap; higher --profile requests are clamped down to it.",
    )
    confirm_group = parser.add_mutually_exclusive_group()
    confirm_group.add_argument(
        "--confirm-before-deep",
        action="store_true",
        help="Config flag: orchestrator asks once before deep/cross-review dispatch.",
    )
    confirm_group.add_argument(
        "--no-confirm-before-deep",
        action="store_true",
        help="Config flag: dispatch deep/cross-review without asking.",
    )
    respect_group = parser.add_mutually_exclusive_group()
    respect_group.add_argument(
        "--respect-cli-default",
        action="store_true",
        help="Config flag: omit model/effort flags unless a per-profile override exists.",
    )
    respect_group.add_argument(
        "--no-respect-cli-default",
        action="store_true",
        help="Config flag: use preset model tiers instead of the CLI's own defaults.",
    )
    parser.add_argument(
        "--set-profile",
        action="append",
        default=None,
        metavar="TIER:BACKEND:MODEL[:EFFORT]",
        help="Per-profile model override, e.g. deep:claude:opus:high (repeatable).",
    )
    parser.add_argument(
        "--clear-profile-overrides",
        action="store_true",
        help="Drop all per-profile overrides before applying --set-profile.",
    )
    parser.add_argument(
        "--keep-profile-overrides",
        action="store_true",
        help="Keep existing per-profile overrides when switching --preset.",
    )
    parser.add_argument(
        "--print-login-cmd",
        action="store_true",
        help="Print local CLI login commands and exit.",
    )
    parser.add_argument(
        "--scan-size",
        action="store_true",
        help="Zero-quota repository footprint scan to decide direct Gemini vs CLI offload.",
    )
    parser.add_argument(
        "--threshold-kb",
        type=int,
        default=500,
        help="Effective kilobyte threshold for --scan-size recommendation (default: 500).",
    )
    parser.add_argument(
        "--threshold-files",
        type=int,
        default=100,
        help="Effective file count threshold for --scan-size recommendation (default: 100).",
    )
    parser.add_argument(
        "--stats",
        action="store_true",
        help="Summarize local cli-offload cost and token history without spending quota.",
    )
    parser.add_argument(
        "--days",
        type=int,
        default=30,
        help="Lookback window in days for --stats (default: 30; 0 for all time).",
    )
    parser.add_argument(
        "--history-file",
        help="Override path to JSONL execution history ledger.",
    )
    parser.add_argument(
        "--no-history",
        action="store_true",
        help="Do not append execution metadata to history.jsonl.",
    )
    parser.add_argument(
        "--list-worktrees",
        action="store_true",
        help="List secondary git worktrees for --cwd with dirty status.",
    )
    parser.add_argument(
        "--cleanup-worktree",
        help="Safely remove a secondary git worktree by path, basename, or branch.",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Pass --force to git worktree remove when used with --cleanup-worktree.",
    )
    parser.add_argument(
        "--smoke-test",
        action="store_true",
        help="Run a minimal 1-turn live CLI probe to verify CLI JSON/usage parsing after upgrades.",
    )
    parser.add_argument("--claude-bin", help="Explicit path to claude CLI binary.")
    parser.add_argument("--codex-bin", help="Explicit path to codex CLI binary.")
    parser.add_argument(
        "--mode",
        choices=("cold", "readonly", "worktree", "edit"),
        default="readonly",
        help="Execution isolation mode (default: readonly).",
    )
    parser.add_argument(
        "--allow-git-read",
        action="store_true",
        help="In Claude readonly mode, allow read-only git inspection commands.",
    )
    parser.add_argument(
        "--worktree-name",
        help="Isolated git worktree name (required when --mode worktree).",
    )
    parser.add_argument(
        "--profile",
        choices=REQUESTABLE_PROFILES,
        default=None,
        help=(
            "Model/effort tier: fast, balanced, deep, or cli-default (omit model/effort flags). "
            "Precedence: this flag > CLI_OFFLOAD_PROFILE > balanced; capped by maxProfile."
        ),
    )
    parser.add_argument(
        "--model",
        default=None,
        help="Model alias/name (overrides --profile; 'default' omits flag).",
    )
    parser.add_argument(
        "--effort",
        choices=("low", "medium", "high", "xhigh", "max", "ultra", "default"),
        default=None,
        help="Reasoning effort level (overrides --profile; 'default' omits flag; 'ultra' is Codex-only).",
    )
    parser.add_argument("--prompt", help="Inline prompt text.")
    parser.add_argument("--prompt-file", help="Path to UTF-8 prompt file.")
    parser.add_argument("--append-system-prompt", help="Extra system instructions.")
    parser.add_argument("--cwd", help="Working directory for worker execution.")
    parser.add_argument("--add-dir", action="append", help="Additional accessible directory.")
    parser.add_argument(
        "--allowed-tools",
        help="Comma-separated allowed tools list for Claude worktree or edit modes.",
    )
    parser.add_argument("--resume", help="Resume an existing session/thread ID.")
    parser.add_argument(
        "--persist-session",
        action="store_true",
        help="Allow CLI to persist the session to disk.",
    )
    parser.add_argument(
        "--max-budget-usd",
        type=float,
        help="Optional Claude API budget ceiling.",
    )
    parser.add_argument(
        "--max-turns",
        type=int,
        default=None,
        help="Hard turn limit enforced by stream monitor (also sets Codex 3x tool-step safety cap unless --max-tool-calls is set; exits 125 when exceeded).",
    )
    parser.add_argument(
        "--max-tool-calls",
        type=int,
        default=None,
        help="Hard tool-call limit enforced by stream monitor on Claude/Codex (exits 125 when exceeded).",
    )
    parser.add_argument(
        "--progress-interval",
        type=float,
        default=None,
        help="Stderr heartbeat interval in seconds (default: 15 in text mode, 0 in json mode; 0 disables).",
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=600,
        help="Command timeout in seconds (default: 600).",
    )
    parser.add_argument(
        "--lock-dir",
        help="Directory for per-backend concurrency=1 lock files.",
    )
    parser.add_argument(
        "--lock-timeout",
        type=float,
        default=None,
        help="Seconds to wait for same-backend lock (default: --timeout; 0 fails immediately if busy).",
    )
    parser.add_argument(
        "--format",
        choices=("text", "json"),
        default="text",
        help="Output format returned to orchestrator (default: text).",
    )
    return parser


def _resolve_lock_dir(
    explicit: str | None = None,
    env: Mapping[str, str] | None = None,
) -> Path:
    if explicit and explicit.strip():
        return Path(explicit).expanduser()
    active_env = os.environ if env is None else env
    env_dir = active_env.get("CLI_OFFLOAD_LOCK_DIR", "").strip()
    if env_dir:
        return Path(env_dir).expanduser()
    return Path(tempfile.gettempdir()) / "cli-offload-locks"


@contextlib.contextmanager
def _backend_lock(
    backend: str,
    *,
    lock_timeout: float,
    lock_dir: Path,
):
    """Enforce concurrency = 1 per CLI backend using OS advisory/byte-range file locks."""
    lock_path = lock_dir / f"{backend}.lock"
    with _file_lock(
        lock_path,
        lock_timeout=lock_timeout,
        timeout_message=f"Timed out after {lock_timeout:g}s waiting for {backend} concurrency lock.",
    ):
        yield


def _handle_check(
    args: argparse.Namespace,
    claude_bin: Path | None,
    codex_bin: Path | None,
    *,
    config_path: Path | None = None,
    configured: bool = False,
    config: Mapping[str, object] | None = None,
    config_warning: str | None = None,
    settings: Mapping[str, object] | None = None,
) -> int:
    timeout = min(args.timeout, 30)
    active_config = config if config is not None else _default_user_config()
    active_settings = settings if settings is not None else _resolve_run_settings(args, active_config)
    requested_backend = str(active_settings["backend"])
    profile_kwargs = {
        "config": active_config,
        "default_profile": str(active_settings["requestedProfile"]),
        "max_profile": str(active_settings["maxProfile"]),
    }
    backends_report: dict[str, dict] = {}
    if requested_backend in ("auto", "claude"):
        backends_report["claude"] = check_claude_readiness(
            claude_bin, timeout=timeout, **profile_kwargs  # type: ignore[arg-type]
        )
    if requested_backend in ("auto", "codex"):
        backends_report["codex"] = check_codex_readiness(
            codex_bin, timeout=timeout, **profile_kwargs  # type: ignore[arg-type]
        )

    selected: str | None = None
    for candidate in ("claude", "codex"):
        if candidate in backends_report and backends_report[candidate]["ok"]:
            selected = candidate
            break

    payload = {
        "ok": selected is not None,
        "requestedBackend": requested_backend,
        "defaultBackend": "claude",
        "selectedBackend": selected,
        "configFile": str(config_path) if config_path is not None else None,
        "configConfigured": configured,
        "config": _config_summary(active_config, config_warning),
        "profileSelection": {
            "requestedProfile": active_settings["requestedProfile"],
            "profile": active_settings["profile"],
            "maxProfile": active_settings["maxProfile"],
            "cappedFrom": active_settings["cappedFrom"],
        },
        "backends": backends_report,
    }
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0 if payload["ok"] else 1


def _build_config_report(
    config_path: Path,
    configured: bool,
    config: Mapping[str, object],
    warning: str | None,
    settings: Mapping[str, object],
) -> dict[str, object]:
    max_profile = str(settings["maxProfile"])
    return {
        "ok": True,
        "configFile": str(config_path),
        "configConfigured": configured,
        "config": _config_summary(config, warning),
        "effective": {
            "backend": settings["backend"],
            "requestedProfile": settings["requestedProfile"],
            "profile": settings["profile"],
            "maxProfile": max_profile,
            "cappedFrom": settings["cappedFrom"],
        },
        "profiles": {
            backend: _resolve_backend_profiles(backend, config=config, max_profile=max_profile)
            for backend in CONFIG_BACKENDS
        },
    }


def _print_config_report(report: Mapping[str, object], fmt: str, *, header: str) -> None:
    if fmt == "json":
        print(json.dumps(dict(report), ensure_ascii=False, indent=2))
        return
    cfg = report["config"]
    eff = report["effective"]
    profiles = report["profiles"]
    assert isinstance(cfg, Mapping) and isinstance(eff, Mapping) and isinstance(profiles, Mapping)
    print(f"{header} | file={report['configFile']} configured={report['configConfigured']}")
    overrides = cfg.get("profileOverrides")
    override_count = sum(len(v) for v in overrides.values()) if isinstance(overrides, Mapping) else 0
    print(
        f"preset={cfg['preset']} defaultBackend={cfg['defaultBackend']} maxProfile={cfg['maxProfile']} "
        f"confirmBeforeDeep={cfg['confirmBeforeDeep']} respectCliDefault={cfg['respectCliDefault']} "
        f"profileOverrides={override_count}"
    )
    capped = f" capped_from={eff['cappedFrom']}" if eff.get("cappedFrom") else ""
    print(
        f"effective backend={eff['backend']} profile={eff['profile']} "
        f"(requested={eff['requestedProfile']}) maxProfile={eff['maxProfile']}{capped}"
    )
    env_overrides = cfg.get("envOverrides")
    if isinstance(env_overrides, Mapping) and env_overrides:
        print("env overrides: " + " ".join(f"{k}={v}" for k, v in env_overrides.items()))
    else:
        print("env overrides: none")
    if cfg.get("warning"):
        print(f"warning: {cfg['warning']}")
    for backend in CONFIG_BACKENDS:
        tiers = profiles.get(backend)
        if not isinstance(tiers, Mapping):
            continue
        parts = []
        for tier in PROFILES:
            entry = tiers.get(tier)
            if not isinstance(entry, Mapping):
                continue
            capped_to = f"->{entry['cappedTo']}" if entry.get("cappedTo") else ""
            parts.append(f"{tier}{capped_to}={entry['model']}@{entry['effort']}")
        print(f"  {backend}: " + " ".join(parts))


def _handle_show_config(
    args: argparse.Namespace,
    config_path: Path,
    configured: bool,
    config: Mapping[str, object],
    warning: str | None,
    settings: Mapping[str, object],
) -> int:
    report = _build_config_report(config_path, configured, config, warning, settings)
    _print_config_report(report, args.format, header="CLI Offload config")
    return 0


def _handle_set_config(
    args: argparse.Namespace,
    config_path: Path,
    config: Mapping[str, object],
) -> int:
    try:
        _save_user_config(config_path, config)
    except OSError as exc:
        msg = f"Could not write config file {config_path}: {exc}"
        if args.format == "json":
            print(json.dumps({"ok": False, "configFile": str(config_path), "error": msg}, ensure_ascii=False))
        else:
            print(f"Error: {msg}", file=sys.stderr)
        return 1
    saved, configured, warning = _load_user_config(config_path)
    settings = _resolve_run_settings(args, saved)
    report = _build_config_report(config_path, configured, saved, warning, settings)
    report["updated"] = True
    _print_config_report(report, args.format, header="CLI Offload config saved")
    return 0


def _handle_reset_config(args: argparse.Namespace, config_path: Path) -> int:
    removed = False
    try:
        if config_path.is_file() or config_path.is_symlink():
            config_path.unlink()
            removed = True
    except OSError as exc:
        msg = f"Could not remove config file {config_path}: {exc}"
        if args.format == "json":
            print(json.dumps({"ok": False, "configFile": str(config_path), "error": msg}, ensure_ascii=False))
        else:
            print(f"Error: {msg}", file=sys.stderr)
        return 1
    if args.format == "json":
        print(
            json.dumps(
                {
                    "ok": True,
                    "configFile": str(config_path),
                    "removed": removed,
                    "configConfigured": False,
                },
                ensure_ascii=False,
            )
        )
    elif removed:
        print(f"Removed CLI Offload config: {config_path} (built-in eco defaults now apply).")
    else:
        print(f"No CLI Offload config at {config_path}; built-in eco defaults already apply.")
    return 0


def _handle_print_login_cmd(
    args: argparse.Namespace,
    claude_bin: Path | None,
    codex_bin: Path | None,
) -> int:
    printed = False
    if args.backend in ("auto", "claude"):
        if claude_bin is not None:
            q = f'"{claude_bin}"'
            print(f"[claude] Interactive login: {q} auth login")
            print(f"[claude] Headless token:    {q} setup-token")
            printed = True
        elif args.backend == "claude":
            print("Claude CLI binary not found.", file=sys.stderr)
            return 1

    if args.backend in ("auto", "codex"):
        if codex_bin is not None:
            q = f'"{codex_bin}"'
            print(f"[codex] Interactive login:  {q} login")
            print(f"[codex] Device auth login:  {q} login --device-auth")
            print(f"[codex] API key via stdin:  {q} login --with-api-key")
            printed = True
        elif args.backend == "codex":
            print("Codex CLI binary not found.", file=sys.stderr)
            return 1

    if not printed:
        print("No Claude CLI or Codex CLI binary found.", file=sys.stderr)
        return 1
    return 0


def _resolve_execution_backend(
    requested: str,
    claude_bin: Path | None,
    codex_bin: Path | None,
) -> tuple[str | None, Path | None]:
    if requested == "claude":
        return ("claude", claude_bin) if claude_bin is not None else (None, None)
    if requested == "codex":
        return ("codex", codex_bin) if codex_bin is not None else (None, None)
    if claude_bin is not None:
        return ("claude", claude_bin)
    if codex_bin is not None:
        return ("codex", codex_bin)
    return (None, None)


def _handle_scan_size(args: argparse.Namespace) -> int:
    target = Path(args.cwd or ".").expanduser().resolve()
    if not target.is_dir():
        msg = f"Error: --cwd directory does not exist: {target}"
        if args.format == "json":
            print(json.dumps({"ok": False, "cwd": str(target), "error": msg}, ensure_ascii=False))
        else:
            print(msg, file=sys.stderr)
        return 2
    report = scan_repo_size(
        target,
        threshold_kb=max(1, int(args.threshold_kb)),
        threshold_files=max(1, int(args.threshold_files)),
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


def _handle_stats(args: argparse.Namespace) -> int:
    history_path = _resolve_history_path(args.history_file)
    report = _compute_stats(history_path, days=max(0, int(args.days)))
    if args.format == "json":
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    totals = report["totals"]
    assert isinstance(totals, dict)
    window_label = f"last {report['days']}d" if int(report["days"]) > 0 else "all time"  # type: ignore[arg-type]
    print(f"CLI Offload Stats ({window_label}) | history={report['historyFile']}")
    print(
        f"Total: runs={totals['runs']} ok={totals['okRuns']} fail={totals['failedRuns']} "
        f"rate={float(totals['successRate']) * 100:.1f}% avg_ms={totals['avgDurationMs']} "
        f"turns={totals['totalTurns']} tools={totals['totalToolCalls']} "
        f"cost_usd={float(totals['totalCostUsd']):.4f} "
        f"tokens(in={totals['inputTokens']},cache_write={totals['cacheCreationTokens']},"
        f"cache_read={totals['cacheReadTokens']},out={totals['outputTokens']})"
    )
    by_backend = report["byBackend"]
    assert isinstance(by_backend, dict)
    for name in sorted(by_backend):
        b = by_backend[name]
        print(
            f"  - {name}: runs={b['runs']} ok={b['okRuns']} rate={float(b['successRate']) * 100:.1f}% "
            f"avg_ms={b['avgDurationMs']} cost_usd={float(b['totalCostUsd']):.4f} "
            f"tokens(in={b['inputTokens']},cache_write={b['cacheCreationTokens']},"
            f"cache_read={b['cacheReadTokens']},out={b['outputTokens']})"
        )
    return 0


def _require_git_repo(cwd: str | None) -> str | None:
    target = str(Path(cwd or ".").expanduser().resolve())
    try:
        proc = _run_capture(
            ["git", "rev-parse", "--show-toplevel"],
            timeout=10,
            cwd=target,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0:
        return None
    return target


def _handle_list_worktrees(args: argparse.Namespace) -> int:
    repo_cwd = _require_git_repo(args.cwd)
    if repo_cwd is None:
        print("Error: --cwd is not inside a git repository.", file=sys.stderr)
        return 2
    all_wts = _list_git_worktrees(repo_cwd)
    secondary: list[dict[str, object]] = []
    for item in all_wts:
        if item.get("is_main"):
            continue
        wt_path = Path(str(item["path"]))
        dirty = False
        if wt_path.is_dir():
            try:
                st = _run_capture(["git", "-C", str(wt_path), "status", "--porcelain"], timeout=10)
                dirty = st.returncode == 0 and bool(st.stdout.strip())
            except (OSError, subprocess.TimeoutExpired):
                pass
        secondary.append(
            {
                "path": str(wt_path),
                "branch": item.get("branch"),
                "head": item.get("head"),
                "dirty": dirty,
            }
        )
    if args.format == "json":
        print(json.dumps({"ok": True, "cwd": repo_cwd, "worktrees": secondary}, ensure_ascii=False, indent=2))
        return 0
    if not secondary:
        print("No secondary git worktrees found.")
        return 0
    for item in secondary:
        print(f"- {item['path']} branch={item['branch'] or '-'} dirty={item['dirty']}")
    return 0


def _handle_cleanup_worktree(args: argparse.Namespace) -> int:
    repo_cwd = _require_git_repo(args.cwd)
    if repo_cwd is None:
        print("Error: --cwd is not inside a git repository.", file=sys.stderr)
        return 2
    target = str(args.cleanup_worktree or "").strip()
    if not target:
        print("Error: --cleanup-worktree requires a non-empty target.", file=sys.stderr)
        return 2
    all_wts = _list_git_worktrees(repo_cwd)
    target_resolved: str | None = None
    try:
        target_resolved = str(Path(target).expanduser().resolve())
    except OSError:
        target_resolved = None

    matches: list[dict[str, object]] = []
    for item in all_wts:
        wt_path = str(item["path"])
        branch = item.get("branch") if isinstance(item.get("branch"), str) else ""
        if (
            (target_resolved and wt_path == target_resolved)
            or Path(wt_path).name == target
            or (branch and branch == target)
        ):
            matches.append(item)

    if not matches:
        print(f"Error: worktree not found: {target}", file=sys.stderr)
        return 2
    if any(bool(m.get("is_main")) for m in matches):
        print("Error: refusing to remove the main git worktree.", file=sys.stderr)
        return 2
    if len(matches) > 1:
        print(f"Error: ambiguous worktree target '{target}'; pass full path.", file=sys.stderr)
        return 2

    chosen = matches[0]
    wt_path_str = str(chosen["path"])
    cmd = ["git", "worktree", "remove"]
    if args.force:
        cmd.append("--force")
    cmd.append(wt_path_str)
    try:
        proc = _run_capture(cmd, timeout=30, cwd=repo_cwd)
    except (OSError, subprocess.TimeoutExpired) as exc:
        print(f"Error removing worktree: {exc}", file=sys.stderr)
        return 1
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout).strip() or f"git worktree remove exited with {proc.returncode}"
        if args.format == "json":
            print(json.dumps({"ok": False, "path": wt_path_str, "error": err}, ensure_ascii=False))
        else:
            print(f"Error: {err}", file=sys.stderr)
        return 1
    if args.format == "json":
        print(json.dumps({"ok": True, "removed": wt_path_str, "branch": chosen.get("branch")}, ensure_ascii=False))
    else:
        print(f"Removed git worktree: {wt_path_str} (branch={chosen.get('branch') or '-'})")
    return 0


def _execute_worker_once(
    *,
    backend: str,
    binary: Path,
    args: argparse.Namespace,
    prompt: str,
    progress_interval: float,
) -> tuple[subprocess.CompletedProcess[str], dict]:
    started_at = time.monotonic()
    if backend == "claude":
        cmd = build_claude_command(binary, args)
        child_env = (
            _safe_git_read_env()
            if (args.mode == "readonly" and args.allow_git_read)
            else None
        )
        with contextlib.ExitStack() as stack:
            effective_cwd = args.cwd
            if args.mode == "cold":
                cold_dir = stack.enter_context(
                    tempfile.TemporaryDirectory(
                        prefix="cli-worker-claude-cold-",
                        ignore_cleanup_errors=True,
                    )
                )
                effective_cwd = cold_dir
            proc = _run_stream(
                cmd,
                backend="claude",
                timeout=args.timeout,
                cwd=effective_cwd,
                prompt=prompt,
                max_turns=args.max_turns,
                max_tool_calls=getattr(args, "max_tool_calls", None),
                progress_interval=progress_interval,
                env=child_env,
            )
        summary = parse_claude_json(proc.stdout)
    else:
        codex_prompt = prompt
        if args.append_system_prompt:
            codex_prompt = (
                f"[Additional Instructions]\n{args.append_system_prompt}\n\n"
                f"[Task]\n{prompt}"
            )
        with tempfile.TemporaryDirectory(
            prefix="cli-worker-codex-",
            ignore_cleanup_errors=True,
        ) as tmp_dir:
            tmp_path = Path(tmp_dir)
            last_msg_file = tmp_path / "last_message.txt"
            cold_cwd: str | None = None
            if args.mode == "cold":
                cold_dir = tmp_path / "cold-empty-workspace"
                cold_dir.mkdir(parents=True, exist_ok=True)
                cold_cwd = str(cold_dir)
            effective_cwd = cold_cwd if args.mode == "cold" else args.cwd
            cmd = build_codex_command(
                binary,
                args,
                last_message_file=last_msg_file,
                effective_cwd=effective_cwd,
            )
            proc = _run_stream(
                cmd,
                backend="codex",
                timeout=args.timeout,
                cwd=effective_cwd,
                prompt=codex_prompt,
                max_turns=args.max_turns,
                max_tool_calls=getattr(args, "max_tool_calls", None),
                progress_interval=progress_interval,
            )
            summary = parse_codex_output(proc.stdout, last_msg_file)

    if summary.get("duration_ms") is None:
        summary["duration_ms"] = int((time.monotonic() - started_at) * 1000)
    return (proc, summary)


def _handle_smoke_test(
    args: argparse.Namespace,
    claude_bin: Path | None,
    codex_bin: Path | None,
) -> int:
    readiness_timeout = min(args.timeout, 30)
    targets: list[tuple[str, Path]] = []
    if args.backend in ("auto", "claude") and claude_bin is not None:
        if check_claude_readiness(claude_bin, timeout=readiness_timeout)["ok"]:
            targets.append(("claude", claude_bin))
    if args.backend in ("auto", "codex") and codex_bin is not None:
        if check_codex_readiness(codex_bin, timeout=readiness_timeout)["ok"]:
            targets.append(("codex", codex_bin))

    if not targets:
        msg = "No ready CLI backend available for --smoke-test (run --check first)."
        if args.format == "json":
            print(json.dumps({"ok": False, "results": {}, "error": msg}, ensure_ascii=False))
        else:
            print(f"Error: {msg}", file=sys.stderr)
        return 1

    lock_dir = _resolve_lock_dir(args.lock_dir)
    probe_timeout = min(max(args.timeout, 1), 90)
    results: dict[str, dict[str, object]] = {}
    all_ok = True

    for backend, binary in targets:
        probe_args = argparse.Namespace(
            mode="cold",
            allow_git_read=False,
            worktree_name=None,
            profile="fast",
            model=args.model,
            effort=args.effort,
            append_system_prompt=None,
            cwd=args.cwd,
            add_dir=None,
            allowed_tools=None,
            resume=None,
            persist_session=False,
            max_budget_usd=args.max_budget_usd,
            max_turns=2,
            max_tool_calls=None,
            timeout=probe_timeout,
            user_config=getattr(args, "user_config", None),
        )
        eff_model, eff_effort = _resolve_profile_model_effort(
            backend, "fast", args.model, args.effort, config=getattr(args, "user_config", None)
        )
        try:
            with _backend_lock(backend, lock_timeout=float(probe_timeout), lock_dir=lock_dir):
                proc, summary = _execute_worker_once(
                    backend=backend,
                    binary=binary,
                    args=probe_args,
                    prompt="Reply with exactly: OK",
                    progress_interval=0.0,
                )
            passed = (
                proc.returncode == 0
                and not summary["is_error"]
                and bool(str(summary["result"]).strip())
            )
            display_model = _format_display_model(
                str(summary.get("resolved_model")) if summary.get("resolved_model") else eff_model
            )
            results[backend] = {
                "ok": passed,
                "model": display_model,
                "effort": eff_effort or "default",
                "exitCode": proc.returncode,
                "durationMs": summary["duration_ms"],
                "numTurns": summary["num_turns"],
                "toolCalls": summary.get("tool_calls"),
                "totalCostUsd": summary["total_cost_usd"],
                "usageParsed": summary["usage"] is not None,
                "usage": summary["usage"],
                "resultPreview": str(summary["result"]).strip()[:80],
                "error": None if passed else (proc.stderr.strip() or summary.get("error_message") or "empty result"),
            }
            if not passed:
                all_ok = False
        except Exception as exc:
            all_ok = False
            results[backend] = {
                "ok": False,
                "model": _format_display_model(eff_model),
                "effort": eff_effort or "default",
                "error": str(exc),
            }

    if args.format == "json":
        print(json.dumps({"ok": all_ok, "results": results}, ensure_ascii=False, indent=2))
    else:
        for backend, info in results.items():
            if info.get("ok"):
                print(
                    f"[smoke-test] {backend}: PASS model={info['model']} "
                    f"duration={info.get('durationMs')}ms usage_parsed={info.get('usageParsed')} "
                    f"cost_usd={info.get('totalCostUsd')} preview={info.get('resultPreview')!r}"
                )
            else:
                print(f"[smoke-test] {backend}: FAIL error={info.get('error')}")
    return 0 if all_ok else 1


def _build_history_record(
    *,
    backend: str,
    args: argparse.Namespace,
    reported_model: str,
    effective_effort: str | None,
    ok: bool,
    exit_code: int,
    summary: Mapping[str, object],
    capped_from: str | None = None,
) -> dict[str, object]:
    cwd_name = Path(args.cwd).name if args.cwd else Path.cwd().name
    record: dict[str, object] = {
        "ts": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "backend": backend,
        "mode": args.mode,
        "profile": args.profile,
        "model": reported_model,
        "effort": effective_effort or "default",
        "ok": ok,
        "exit_code": exit_code,
        "duration_ms": summary.get("duration_ms"),
        "turns": summary.get("num_turns"),
        "tool_calls": summary.get("tool_calls"),
        "total_cost_usd": summary.get("total_cost_usd"),
        "usage": summary.get("usage"),
        "cwd_name": cwd_name,
        "session_id": summary.get("session_id"),
    }
    if capped_from:
        record["capped_from"] = capped_from
    return record


def main(argv: list[str] | None = None) -> int:
    _configure_utf8_io()
    parser = _build_parser()
    args = parser.parse_args(argv)

    if args.scan_size:
        return _handle_scan_size(args)

    if args.stats:
        return _handle_stats(args)

    if args.list_worktrees:
        return _handle_list_worktrees(args)

    if args.cleanup_worktree is not None:
        return _handle_cleanup_worktree(args)

    config_path = _resolve_config_path(args.config_file)
    if args.reset_config:
        return _handle_reset_config(args, config_path)

    user_config, config_configured, config_warning = _load_user_config(config_path)
    if args.set_config or _config_update_requested(args):
        try:
            user_config = _apply_config_updates(user_config, args)
        except ValueError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 2
    if args.set_config:
        return _handle_set_config(args, config_path, user_config)

    settings = _resolve_run_settings(args, user_config)
    if args.show_config:
        return _handle_show_config(
            args, config_path, config_configured, user_config, config_warning, settings
        )

    args.backend = settings["backend"]
    args.profile = settings["profile"]
    args.user_config = user_config
    capped_from = settings["cappedFrom"] if isinstance(settings["cappedFrom"], str) else None

    claude_bin = discover_claude_binary(args.claude_bin)
    codex_bin = discover_codex_binary(args.codex_bin)

    if args.check:
        return _handle_check(
            args,
            claude_bin,
            codex_bin,
            config_path=config_path,
            configured=config_configured,
            config=user_config,
            config_warning=config_warning,
            settings=settings,
        )

    if args.print_login_cmd:
        return _handle_print_login_cmd(args, claude_bin, codex_bin)

    if args.smoke_test:
        return _handle_smoke_test(args, claude_bin, codex_bin)

    backend, binary = _resolve_execution_backend(args.backend, claude_bin, codex_bin)
    if backend is None or binary is None:
        target_msg = (
            "Claude CLI or Codex CLI"
            if args.backend == "auto"
            else f"{args.backend.capitalize()} CLI"
        )
        print(
            f"Error: {target_msg} binary not found. Check PATH, CLAUDE_BIN/CODEX_BIN, "
            "or run `--check`.",
            file=sys.stderr,
        )
        return 1

    try:
        prompt = _load_prompt(args)
    except OSError as exc:
        print(f"Error reading prompt: {exc}", file=sys.stderr)
        return 2

    if not prompt.strip():
        print("Error: prompt is empty. Provide --prompt, --prompt-file, or stdin.", file=sys.stderr)
        return 2

    resolved_model, effective_effort = _resolve_profile_model_effort(
        backend, args.profile, args.model, args.effort, config=user_config
    )
    reported_model = _format_display_model(resolved_model)

    lock_dir = _resolve_lock_dir(args.lock_dir)
    effective_lock_timeout = (
        float(args.timeout)
        if args.lock_timeout is None
        else max(0.0, float(args.lock_timeout))
    )
    effective_progress = (
        (0.0 if args.format == "json" else 15.0)
        if args.progress_interval is None
        else max(0.0, float(args.progress_interval))
    )
    history_enabled = not _history_disabled(args)
    history_path = _resolve_history_path(args.history_file)
    if args.mode == "worktree":
        try:
            validate_worktree_name(args.worktree_name)
        except ValueError as exc:
            msg = f"Error: {exc}"
            if args.format == "json":
                print(json.dumps({"ok": False, "backend": backend, "mode": args.mode, "error": str(exc)}, ensure_ascii=False))
            else:
                print(msg, file=sys.stderr)
            return 2
        if backend == "codex" and args.resume:
            msg = (
                "--resume cannot be combined with --mode worktree on Codex "
                "(Codex CLI rejects '--worktree' on 'exec resume'; "
                "resume with --mode edit --cwd <worktree-path> instead)."
            )
            if args.format == "json":
                print(json.dumps({"ok": False, "backend": backend, "mode": args.mode, "error": msg}, ensure_ascii=False))
            else:
                print(f"Error: {msg}", file=sys.stderr)
            return 2
        wt_target = Path(args.cwd or ".").expanduser().resolve()
        git_info = _inspect_git_worktree_readiness(wt_target)
        if not git_info["worktreeReady"]:
            if not git_info["isGitRepo"]:
                msg = (
                    "--mode worktree requires a git repository with an initial commit, "
                    "but --cwd is not inside a git repository. Use serial --mode edit instead."
                )
            else:
                msg = (
                    "--mode worktree requires at least one git commit (HEAD is missing / unborn branch). "
                    "Create an initial commit first, or use serial --mode edit instead."
                )
            if args.format == "json":
                print(json.dumps({"ok": False, "backend": backend, "mode": args.mode, "error": msg}, ensure_ascii=False))
            else:
                print(f"Error: {msg}", file=sys.stderr)
            return 2
    before_wt_paths = (
        {str(item["path"]) for item in _list_git_worktrees(args.cwd)}
        if args.mode == "worktree"
        else set()
    )

    run_started_at: float | None = None
    try:
        with _backend_lock(backend, lock_timeout=effective_lock_timeout, lock_dir=lock_dir):
            run_started_at = time.monotonic()
            proc, summary = _execute_worker_once(
                backend=backend,
                binary=binary,
                args=args,
                prompt=prompt,
                progress_interval=effective_progress,
            )
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    except MaxTurnsExceededError as exc:
        partial_summary = (
            parse_claude_json(exc.stdout)
            if backend == "claude"
            else parse_codex_output(exc.stdout)
        )
        msg = str(exc)
        if history_enabled:
            _append_history(
                history_path,
                _build_history_record(
                    backend=backend,
                    args=args,
                    reported_model=reported_model,
                    effective_effort=effective_effort,
                    ok=False,
                    exit_code=125,
                    summary=partial_summary,
                    capped_from=capped_from,
                ),
            )
        if args.format == "json":
            print(
                json.dumps(
                    {
                        "ok": False,
                        "backend": backend,
                        "mode": args.mode,
                        "profile": args.profile,
                        "model": reported_model,
                        "effort": effective_effort or "default",
                        "binary": str(binary),
                        "result": "",
                        "is_error": True,
                        "session_id": partial_summary.get("session_id"),
                        "duration_ms": partial_summary.get("duration_ms"),
                        "num_turns": partial_summary.get("num_turns"),
                        "tool_calls": partial_summary.get("tool_calls"),
                        "total_cost_usd": partial_summary.get("total_cost_usd"),
                        "usage": partial_summary.get("usage"),
                        "stderr": msg,
                    },
                    ensure_ascii=False,
                )
            )
        else:
            print(f"Error: {msg}", file=sys.stderr)
        return 125
    except (subprocess.TimeoutExpired, TimeoutError) as exc:
        elapsed_ms = (
            int((time.monotonic() - run_started_at) * 1000)
            if run_started_at is not None
            else None
        )
        partial_summary: dict[str, object] = {
            "duration_ms": elapsed_ms,
            "session_id": None,
            "num_turns": None,
            "tool_calls": None,
            "total_cost_usd": None,
            "usage": None,
        }
        last_state: dict[str, object] | None = None
        if isinstance(exc, TimeoutError):
            msg = str(exc)
        else:
            raw_out = exc.output if isinstance(exc.output, str) else ""
            if raw_out:
                try:
                    parsed_partial = (
                        parse_claude_json(raw_out)
                        if backend == "claude"
                        else parse_codex_output(raw_out)
                    )
                    if isinstance(parsed_partial, dict):
                        partial_summary.update(parsed_partial)
                except Exception:
                    pass
                partial_summary["duration_ms"] = elapsed_ms
            if isinstance(exc, WorkerTimeoutError):
                existing_turns = _int_or_none(partial_summary.get("num_turns"))
                if (existing_turns is None or existing_turns < exc.stream_turns) and exc.stream_turns > 0:
                    partial_summary["num_turns"] = exc.stream_turns
                existing_tools = _int_or_none(partial_summary.get("tool_calls"))
                if existing_tools is None or existing_tools < exc.tool_calls:
                    partial_summary["tool_calls"] = exc.tool_calls
                if not partial_summary.get("session_id") and exc.session_id:
                    partial_summary["session_id"] = exc.session_id
                last_state = {
                    "phase": exc.phase,
                    "last_tool": exc.last_tool,
                    "stream_chars": exc.stream_chars,
                    "idle_s": exc.idle_s,
                }
            if partial_summary.get("resolved_model"):
                reported_model = _format_display_model(str(partial_summary["resolved_model"]))
            if last_state is not None:
                turns_val = partial_summary.get("num_turns")
                tools_val = partial_summary.get("tool_calls")
                sess_val = partial_summary.get("session_id")
                diag = (
                    f"turns={turns_val if turns_val is not None else 0}, "
                    f"tools={tools_val if tools_val is not None else 0}, "
                    f"phase={last_state['phase']}, "
                    f"last_tool={last_state['last_tool'] or '-'}, "
                    f"stream_chars={last_state['stream_chars']}, "
                    f"idle={last_state['idle_s']}s, "
                    f"session={sess_val or 'none'}"
                )
                msg = f"{backend} CLI timed out after {args.timeout}s ({diag})."
                if sess_val and args.persist_session:
                    if backend == "codex" and args.mode == "worktree":
                        msg += f" Resume with --mode edit --cwd <worktree-path> --resume {sess_val}"
                    else:
                        msg += f" Resume with --resume {sess_val}"
            else:
                msg = f"{backend} CLI timed out after {args.timeout}s."
        if history_enabled:
            _append_history(
                history_path,
                _build_history_record(
                    backend=backend,
                    args=args,
                    reported_model=reported_model,
                    effective_effort=effective_effort,
                    ok=False,
                    exit_code=124,
                    summary=partial_summary,
                    capped_from=capped_from,
                ),
            )
        if args.format == "json":
            timeout_payload: dict[str, object] = {
                "ok": False,
                "backend": backend,
                "mode": args.mode,
                "profile": args.profile,
                "model": reported_model,
                "effort": effective_effort or "default",
                "binary": str(binary),
                "result": "",
                "is_error": True,
                "session_id": partial_summary.get("session_id"),
                "duration_ms": elapsed_ms,
                "num_turns": partial_summary.get("num_turns"),
                "tool_calls": partial_summary.get("tool_calls"),
                "total_cost_usd": partial_summary.get("total_cost_usd"),
                "usage": partial_summary.get("usage"),
                "stderr": msg,
            }
            if last_state is not None:
                timeout_payload["last_state"] = last_state
            print(json.dumps(timeout_payload, ensure_ascii=False))
        else:
            print(f"Error: {msg}", file=sys.stderr)
        return 124
    except OSError as exc:
        print(f"Error executing {backend} CLI: {exc}", file=sys.stderr)
        return 1

    ok = proc.returncode == 0 and not summary["is_error"]
    exit_code = 0 if ok else 1
    if summary.get("resolved_model"):
        reported_model = _format_display_model(str(summary["resolved_model"]))
    stderr_text = proc.stderr.strip()
    if not ok and summary.get("error_message"):
        stderr_text = "\n".join(part for part in (summary["error_message"], stderr_text) if part)

    worktree_info = (
        _find_created_worktree(
            args.cwd,
            before_wt_paths,
            args.worktree_name,
            allow_unmatched_single=(ok and backend != "claude"),
        )
        if args.mode == "worktree"
        else None
    )

    if history_enabled:
        _append_history(
            history_path,
            _build_history_record(
                backend=backend,
                args=args,
                reported_model=reported_model,
                effective_effort=effective_effort,
                ok=ok,
                exit_code=exit_code,
                summary=summary,
                capped_from=capped_from,
            ),
        )

    if args.format == "json":
        payload = {
            "ok": ok,
            "backend": backend,
            "mode": args.mode,
            "profile": args.profile,
            "model": reported_model,
            "effort": effective_effort or "default",
            "binary": str(binary),
            "result": summary["result"],
            "is_error": summary["is_error"],
            "session_id": summary["session_id"],
            "duration_ms": summary["duration_ms"],
            "num_turns": summary["num_turns"],
            "tool_calls": summary.get("tool_calls"),
            "total_cost_usd": summary["total_cost_usd"],
            "usage": summary["usage"],
            "stderr": stderr_text,
        }
        if capped_from:
            payload["capped_from"] = capped_from
        if worktree_info is not None:
            payload["worktree"] = worktree_info
        print(json.dumps(payload, ensure_ascii=False))
    else:
        if summary["result"]:
            print(summary["result"])
        elif not ok and stderr_text:
            print(stderr_text, file=sys.stderr)
        if worktree_info is not None:
            print(
                f"[cli-worker] worktree path={worktree_info['path']} "
                f"branch={worktree_info['branch'] or '-'}",
                file=sys.stderr,
            )
            if worktree_info.get("diff_stat"):
                print(f"[cli-worker] worktree diff:\n{worktree_info['diff_stat']}", file=sys.stderr)
        meta = _format_worker_meta(
            backend,
            ok,
            args.mode,
            reported_model,
            summary,
            effort=effective_effort,
            capped_from=capped_from,
        )
        print(meta, file=sys.stderr)
        if not ok and stderr_text and summary["result"]:
            print(stderr_text, file=sys.stderr)

    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
