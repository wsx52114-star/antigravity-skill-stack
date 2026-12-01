#!/usr/bin/env python3
"""Scan Git-tracked or directory text files with the pinned Taiwan.md snapshot."""

from __future__ import annotations

import argparse
import fnmatch
import json
import subprocess
import sys
from pathlib import Path, PurePosixPath


DEFAULT_SNAPSHOT = (
    Path(__file__).resolve().parent.parent
    / "references"
    / "taiwan-md"
    / "terminology.snapshot.json"
)


def try_repository_root(path: Path) -> Path | None:
    try:
        result = subprocess.run(
            ["git", "-C", str(path), "rev-parse", "--show-toplevel"],
            check=True,
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
    except (subprocess.CalledProcessError, FileNotFoundError):
        return None
    return Path(result.stdout.strip()).resolve()


def tracked_files(
    repo_dir: Path,
    paths: list[str],
    include_untracked: bool = False,
) -> list[str]:
    cmd = ["git", "-C", str(repo_dir), "ls-files", "--full-name", "-z"]
    if include_untracked:
        cmd.extend(["--cached", "--others", "--exclude-standard"])
    cmd.extend(["--", *paths])
    result = subprocess.run(cmd, check=True, capture_output=True)
    return sorted(
        {item.decode("utf-8") for item in result.stdout.split(b"\0") if item}
    )


def _is_link(path: Path) -> bool:
    return path.is_symlink() or (hasattr(path, "is_junction") and path.is_junction())


def walk_directory_files(base_root: Path, paths: list[str]) -> list[str]:
    found: set[str] = set()
    for raw_path in paths:
        target = (base_root / raw_path).resolve()
        if target != base_root and base_root not in target.parents:
            continue
        if _is_link(target) or not target.exists():
            continue
        if target.is_file():
            found.add(target.relative_to(base_root).as_posix())
            continue
        if target.is_dir():
            stack = [target]
            while stack:
                current = stack.pop()
                for entry in sorted(current.iterdir()):
                    if entry.name == ".git" or _is_link(entry):
                        continue
                    if entry.is_dir():
                        stack.append(entry)
                    elif entry.is_file():
                        found.add(entry.relative_to(base_root).as_posix())
    return sorted(found)


def excluded(relative: str, patterns: list[str]) -> bool:
    path = PurePosixPath(relative)
    return any(
        fnmatch.fnmatchcase(relative, pattern) or path.match(pattern)
        for pattern in patterns
    )


def protected_span(line: str, start: int, end: int, patterns: list[str]) -> bool:
    for pattern in patterns:
        offset = 0
        while True:
            found = line.find(pattern, offset)
            if found < 0:
                break
            if found <= start and end <= found + len(pattern):
                return True
            offset = found + 1
    return False


def candidates(
    snapshot: dict[str, object], mode: str, min_chars: int
) -> list[dict[str, object]]:
    result: list[dict[str, object]] = []
    for entry in snapshot["terms"]:
        detection = entry.get("detection")
        if mode == "detection" and detection is None:
            continue
        for term in entry["china"]:
            if len(term) < min_chars:
                continue
            result.append(
                {
                    "term": term,
                    "taiwan": " / ".join(entry["taiwan"]),
                    "severity": detection["severity"] if detection else "review",
                    "false_positives": detection["false_positives"] if detection else [],
                    "source_file": entry["source_file"],
                }
            )
    return sorted(
        result,
        key=lambda item: (-len(item["term"]), item["term"], item["source_file"]),
    )


def scan_file(
    root: Path, relative: str, terms: list[dict[str, object]]
) -> tuple[list[dict[str, object]], str | None]:
    path = root / relative
    if _is_link(path) or not path.is_file():
        return [], "non-regular-or-symlink"
    try:
        content = path.read_text(encoding="utf-8")
    except (UnicodeDecodeError, OSError):
        return [], "non-utf8-or-unreadable"
    if "\x00" in content:
        return [], "binary"

    findings: list[dict[str, object]] = []
    seen: set[tuple[int, int, str, str]] = set()
    for line_number, line in enumerate(content.splitlines(), start=1):
        for candidate in terms:
            term = candidate["term"]
            offset = 0
            while True:
                position = line.find(term, offset)
                if position < 0:
                    break
                end = position + len(term)
                key = (line_number, position, term, candidate["source_file"])
                if key not in seen and not protected_span(
                    line, position, end, candidate["false_positives"]
                ):
                    seen.add(key)
                    findings.append(
                        {
                            "path": relative,
                            "line": line_number,
                            "column": position + 1,
                            "term": term,
                            "taiwan": candidate["taiwan"],
                            "severity": candidate["severity"],
                            "source_file": candidate["source_file"],
                            "text": line.strip(),
                        }
                    )
                offset = position + 1
    return findings, None


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("paths", nargs="*", default=["."], help="Pathspecs to scan")
    parser.add_argument("--repo", type=Path, default=Path.cwd())
    parser.add_argument("--snapshot", type=Path, default=DEFAULT_SNAPSHOT)
    parser.add_argument("--mode", choices=("detection", "full"), default="detection")
    parser.add_argument("--exclude", action="append", default=[], metavar="GLOB")
    parser.add_argument(
        "--include-untracked",
        action="store_true",
        help="Include untracked non-ignored files in Git repositories",
    )
    parser.add_argument(
        "--include-snapshot",
        action="store_true",
        help="Scan the snapshot file itself when it lives inside the repository",
    )
    parser.add_argument("--min-chars", type=int, default=2)
    parser.add_argument("--format", choices=("text", "json"), default="text")
    parser.add_argument("--fail-on", choices=("none", "a", "any"), default="none")
    return parser.parse_args()


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")

    args = parse_args()
    if args.min_chars < 1:
        raise SystemExit("--min-chars must be positive")

    repo_dir = args.repo.resolve()
    git_root = try_repository_root(repo_dir)
    base_root = git_root if git_root is not None else repo_dir
    snapshot_path = args.snapshot.resolve()
    snapshot = json.loads(snapshot_path.read_text(encoding="utf-8"))
    terms = candidates(snapshot, args.mode, args.min_chars)

    if git_root is not None:
        raw_files = tracked_files(repo_dir, args.paths, include_untracked=args.include_untracked)
    else:
        raw_files = walk_directory_files(base_root, args.paths)

    exclusions = list(args.exclude)
    if not args.include_snapshot:
        try:
            snapshot_rel = snapshot_path.relative_to(base_root).as_posix()
        except ValueError:
            snapshot_rel = None
        explicitly_targeted = any(
            (repo_dir / item).resolve() == snapshot_path for item in args.paths
        )
        if snapshot_rel and not explicitly_targeted:
            exclusions.append(snapshot_rel)

    files = [path for path in raw_files if not excluded(path, exclusions)]

    findings: list[dict[str, object]] = []
    skipped: dict[str, str] = {}
    for relative in files:
        file_findings, reason = scan_file(base_root, relative, terms)
        findings.extend(file_findings)
        if reason:
            skipped[relative] = reason
    findings.sort(
        key=lambda item: (item["path"], item["line"], item["column"], -len(item["term"]))
    )

    payload = {
        "mode": args.mode,
        "source": snapshot["source"],
        "files_scanned": len(files) - len(skipped),
        "files_skipped": skipped,
        "findings": findings,
    }
    if args.format == "json":
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(f"Taiwan.md revision: {snapshot['source']['commit']}")
        print(
            f"Mode: {args.mode}; files: {payload['files_scanned']}; findings: {len(findings)}"
        )
        for finding in findings:
            print(
                f"{finding['path']}:{finding['line']}:{finding['column']} "
                f"[{finding['severity']}] {finding['term']} -> {finding['taiwan']}"
            )

    if args.fail_on == "any" and findings:
        return 1
    if args.fail_on == "a" and any(item["severity"] == "A" for item in findings):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
