#!/usr/bin/env python3
"""Cross-platform non-interactive wrapper for offloading work to Claude CLI or Codex CLI."""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterable, Mapping
from pathlib import Path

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
    "Read,Grep,Glob,Bash(git diff*),Bash(git log*),"
    "Bash(git status*),Bash(git show*)"
)
GIT_READ_DISALLOWED_TOOLS = "Edit,Write,NotebookEdit,WebFetch,WebSearch"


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


def _run_capture(
    cmd: list[str],
    *,
    timeout: int,
    cwd: str | None = None,
    prompt: str | None = None,
) -> subprocess.CompletedProcess[str]:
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

    for line in reversed(text.splitlines()):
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


def resolve_latest_codex_sol_model(
    *,
    home: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> str | None:
    """Resolve the highest-version visible `-sol` model slug from Codex models_cache.json."""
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
    for entry in models:
        if not isinstance(entry, dict):
            continue
        slug = entry.get("slug")
        if not isinstance(slug, str):
            continue
        lower = slug.strip().lower()
        if not lower or (not lower.endswith("-sol") and lower != "sol"):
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


def check_claude_readiness(
    binary: Path | None,
    *,
    timeout: int = 15,
    env: Mapping[str, str] | None = None,
    home: Path | None = None,
) -> dict:
    """Verify local Claude CLI binary and login state without spending API quota."""
    active_env = os.environ if env is None else env
    api_key_set = bool(active_env.get("ANTHROPIC_API_KEY", "").strip())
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
        "workerDefaultModel": "opus",
        "workerDefaultEffort": "medium",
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
) -> dict:
    """Verify local Codex CLI binary and login state without spending API quota."""
    active_env = os.environ if env is None else env
    api_key_set = bool(active_env.get("OPENAI_API_KEY", "").strip())
    configured_model, configured_effort = _read_codex_configured_defaults(home=home, env=active_env)
    latest_sol = resolve_latest_codex_sol_model(home=home, env=active_env)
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
        "workerDefaultModel": latest_sol or "default",
        "workerDefaultEffort": "medium",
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


def build_claude_command(binary: Path, args: argparse.Namespace) -> list[str]:
    """Build non-interactive Claude CLI command without using --bare (preserves OAuth)."""
    cmd = [
        str(binary),
        "-p",
        "--output-format",
        "json",
        "--permission-prompts",
        "none",
    ]
    if not args.persist_session and not args.resume:
        cmd.append("--no-session-persistence")

    model = "opus" if args.model is None else args.model
    if model and model.lower() != "default":
        cmd.extend(["--model", model])
    if args.effort and args.effort.lower() != "default":
        cmd.extend(["--effort", args.effort])

    if args.mode == "cold":
        cmd.extend(["--tools", "", "--permission-mode", "plan"])
    elif args.mode == "readonly":
        if args.allow_git_read:
            cmd.extend(
                [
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
            cmd.extend(["--restricted", "--permission-mode", "plan"])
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

    if args.append_system_prompt:
        cmd.extend(["--append-system-prompt", args.append_system_prompt])
    for extra_dir in args.add_dir or []:
        cmd.extend(["--add-dir", extra_dir])
    if args.resume:
        cmd.extend(["--resume", args.resume])
    if args.max_budget_usd is not None:
        cmd.extend(["--max-budget-usd", str(args.max_budget_usd)])
    return cmd


def _map_codex_effort(effort: str | None) -> str | None:
    if not effort or effort.lower() == "default":
        return None
    return "xhigh" if effort == "max" else effort


def _resolve_codex_model(
    requested_model: str | None,
    *,
    home: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> str | None:
    if requested_model is None or requested_model.strip().lower() == "sol":
        return resolve_latest_codex_sol_model(home=home, env=env)
    if requested_model.strip().lower() == "default":
        return None
    return requested_model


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

    mapped_effort = _map_codex_effort(args.effort)
    model = _resolve_codex_model(args.model, home=home, env=env)

    if args.resume:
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
        if args.mode == "worktree":
            cmd.append("--worktree")
        cmd.extend([args.resume, "-"])
        return cmd

    cmd = [
        str(binary),
        "exec",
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
    """Parse Claude --output-format json output into a compact summary."""
    parsed = _extract_json_object(raw_stdout)
    if parsed is None:
        return {
            "result": raw_stdout.strip(),
            "is_error": False,
            "session_id": None,
            "duration_ms": None,
            "num_turns": None,
            "total_cost_usd": None,
            "usage": None,
            "parsed": False,
        }
    raw_usage = parsed.get("usage")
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
    return {
        "result": parsed.get("result") if isinstance(parsed.get("result"), str) else "",
        "is_error": bool(parsed.get("is_error", False)),
        "session_id": parsed.get("session_id"),
        "duration_ms": parsed.get("duration_ms"),
        "num_turns": parsed.get("num_turns"),
        "total_cost_usd": _float_or_none(parsed.get("total_cost_usd")),
        "usage": usage,
        "parsed": True,
    }


def parse_codex_output(raw_stdout: str, last_message_file: Path | None = None) -> dict:
    """Parse Codex `exec --json` JSONL events and optional `-o` last-message file."""
    session_id: str | None = None
    last_agent_text = ""
    error_messages: list[str] = []
    turns = 0
    is_error = False
    in_tok_total = 0
    cache_read_total = 0
    out_tok_total = 0
    has_in = False
    has_cache_read = False
    has_out = False

    for line in raw_stdout.splitlines():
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
            if isinstance(item, dict) and item.get("type") in ("agent_message", "message"):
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
        "error_message": "\n".join(error_messages).strip(),
    }


def _format_worker_meta(
    backend: str,
    ok: bool,
    mode: str,
    model: str,
    summary: Mapping[str, object],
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
    return (
        f"[cli-worker] backend={backend} ok={ok} mode={mode} model={model} "
        f"duration={duration_str} turns={turns_str} "
        f"cost_usd={cost_str} {tokens_str} "
        f"session={summary.get('session_id')}"
    )


def _default_backend(env: Mapping[str, str] | None = None) -> str:
    active_env = os.environ if env is None else env
    configured = active_env.get("CLI_OFFLOAD_BACKEND", "").strip().lower()
    if configured in BACKENDS:
        return configured
    return "auto"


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
        default=_default_backend(),
        help="Target CLI backend (auto, claude, or codex; default from CLI_OFFLOAD_BACKEND or auto).",
    )
    parser.add_argument("--check", action="store_true", help="Check binary and auth readiness.")
    parser.add_argument(
        "--print-login-cmd",
        action="store_true",
        help="Print local CLI login commands and exit.",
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
        "--model",
        default=None,
        help="Model alias/name (Claude defaults to opus; Codex defaults to latest sol).",
    )
    parser.add_argument(
        "--effort",
        choices=("low", "medium", "high", "xhigh", "max", "default"),
        default="medium",
        help="Reasoning effort level (default: medium; 'default' omits flag; Codex maps 'max' to 'xhigh').",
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
        "--timeout",
        type=int,
        default=300,
        help="Command timeout in seconds (default: 300).",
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
    lock_dir.mkdir(parents=True, exist_ok=True)
    lock_path = lock_dir / f"{backend}.lock"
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
                    raise TimeoutError(
                        f"Timed out after {lock_timeout:g}s waiting for {backend} concurrency lock."
                    )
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


def _handle_check(
    args: argparse.Namespace,
    claude_bin: Path | None,
    codex_bin: Path | None,
) -> int:
    timeout = min(args.timeout, 30)
    backends_report: dict[str, dict] = {}
    if args.backend in ("auto", "claude"):
        backends_report["claude"] = check_claude_readiness(claude_bin, timeout=timeout)
    if args.backend in ("auto", "codex"):
        backends_report["codex"] = check_codex_readiness(codex_bin, timeout=timeout)

    selected: str | None = None
    for candidate in ("claude", "codex"):
        if candidate in backends_report and backends_report[candidate]["ok"]:
            selected = candidate
            break

    payload = {
        "ok": selected is not None,
        "requestedBackend": args.backend,
        "defaultBackend": "claude",
        "selectedBackend": selected,
        "backends": backends_report,
    }
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0 if payload["ok"] else 1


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


def main(argv: list[str] | None = None) -> int:
    _configure_utf8_io()
    parser = _build_parser()
    args = parser.parse_args(argv)

    claude_bin = discover_claude_binary(args.claude_bin)
    codex_bin = discover_codex_binary(args.codex_bin)

    if args.check:
        return _handle_check(args, claude_bin, codex_bin)

    if args.print_login_cmd:
        return _handle_print_login_cmd(args, claude_bin, codex_bin)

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

    if backend == "claude":
        reported_model = "opus" if args.model is None else args.model
    else:
        reported_model = _resolve_codex_model(args.model) or "default"

    lock_dir = _resolve_lock_dir(args.lock_dir)
    effective_lock_timeout = (
        float(args.timeout)
        if args.lock_timeout is None
        else max(0.0, float(args.lock_timeout))
    )

    try:
        with _backend_lock(backend, lock_timeout=effective_lock_timeout, lock_dir=lock_dir):
            if backend == "claude":
                cmd = build_claude_command(binary, args)
                started_at = time.monotonic()
                proc = _run_capture(cmd, timeout=args.timeout, cwd=args.cwd, prompt=prompt)
                summary = parse_claude_json(proc.stdout)
                if summary.get("duration_ms") is None:
                    summary["duration_ms"] = int((time.monotonic() - started_at) * 1000)
            else:
                codex_prompt = prompt
                if args.append_system_prompt:
                    codex_prompt = (
                        f"[Additional Instructions]\n{args.append_system_prompt}\n\n"
                        f"[Task]\n{prompt}"
                    )
                with tempfile.TemporaryDirectory(prefix="cli-worker-codex-") as tmp_dir:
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
                    started_at = time.monotonic()
                    proc = _run_capture(
                        cmd,
                        timeout=args.timeout,
                        cwd=effective_cwd,
                        prompt=codex_prompt,
                    )
                    summary = parse_codex_output(proc.stdout, last_msg_file)
                    if summary.get("duration_ms") is None:
                        summary["duration_ms"] = int((time.monotonic() - started_at) * 1000)
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    except (subprocess.TimeoutExpired, TimeoutError) as exc:
        msg = (
            str(exc)
            if isinstance(exc, TimeoutError)
            else f"{backend} CLI timed out after {args.timeout}s."
        )
        if args.format == "json":
            print(
                json.dumps(
                    {
                        "ok": False,
                        "backend": backend,
                        "mode": args.mode,
                        "model": reported_model,
                        "binary": str(binary),
                        "result": "",
                        "is_error": True,
                        "session_id": None,
                        "duration_ms": None,
                        "num_turns": None,
                        "total_cost_usd": None,
                        "usage": None,
                        "stderr": msg,
                    },
                    ensure_ascii=False,
                )
            )
        else:
            print(f"Error: {msg}", file=sys.stderr)
        return 124
    except OSError as exc:
        print(f"Error executing {backend} CLI: {exc}", file=sys.stderr)
        return 1

    ok = proc.returncode == 0 and not summary["is_error"]
    stderr_text = proc.stderr.strip()
    if not ok and summary.get("error_message"):
        stderr_text = "\n".join(part for part in (summary["error_message"], stderr_text) if part)

    if args.format == "json":
        payload = {
            "ok": ok,
            "backend": backend,
            "mode": args.mode,
            "model": reported_model,
            "binary": str(binary),
            "result": summary["result"],
            "is_error": summary["is_error"],
            "session_id": summary["session_id"],
            "duration_ms": summary["duration_ms"],
            "num_turns": summary["num_turns"],
            "total_cost_usd": summary["total_cost_usd"],
            "usage": summary["usage"],
            "stderr": stderr_text,
        }
        print(json.dumps(payload, ensure_ascii=False))
    else:
        if summary["result"]:
            print(summary["result"])
        elif not ok and stderr_text:
            print(stderr_text, file=sys.stderr)
        meta = _format_worker_meta(backend, ok, args.mode, reported_model, summary)
        print(meta, file=sys.stderr)
        if not ok and stderr_text and summary["result"]:
            print(stderr_text, file=sys.stderr)

    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
