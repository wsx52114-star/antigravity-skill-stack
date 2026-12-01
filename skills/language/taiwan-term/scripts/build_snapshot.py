#!/usr/bin/env python3
"""Build a deterministic terminology snapshot from a Taiwan.md checkout."""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path


REPOSITORY = "https://github.com/frank890417/taiwan-md"
KEY_VALUE_RE = re.compile(r"^([A-Za-z_][\w-]*):\s*(.*)$")


def _strip_quotes(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        return value[1:-1]
    return value


def _strip_inline_comment(text: str) -> str:
    in_single = False
    in_double = False
    escaped = False
    for index, ch in enumerate(text):
        if escaped:
            escaped = False
            continue
        if in_double and ch == "\\":
            escaped = True
            continue
        if ch == "'" and not in_double:
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
        elif ch == "#" and not in_single and not in_double:
            if index == 0 or text[index - 1].isspace():
                return text[:index].rstrip()
    return text.rstrip()


def _parse_scalar(value: str) -> object:
    if value == "[]":
        return []
    if value == "{}":
        return {}
    return _strip_quotes(value)


def _parse_key_value(text: str) -> tuple[str, str] | None:
    match = KEY_VALUE_RE.match(text)
    if not match:
        return None
    return match.group(1), _strip_inline_comment(match.group(2)).strip()


def _parse_nested(
    lines: list[str],
    start: int,
    parent_indent: int,
    allow_same_indent_list: bool = False,
) -> tuple[object, int]:
    result: dict[str, object] | list[object] = {}
    index = start
    while index < len(lines):
        line = lines[index]
        stripped = line.rstrip()
        if not stripped or stripped.lstrip().startswith("#"):
            index += 1
            continue
        indent = len(line) - len(line.lstrip())
        content = stripped.lstrip()
        if indent < parent_indent or (
            indent == parent_indent
            and not (allow_same_indent_list and content.startswith("- "))
        ):
            break
        if content.startswith("- "):
            if not isinstance(result, list):
                result = []
            item = _strip_inline_comment(content[2:].strip()).strip()
            item_kv = None if item.startswith(('"', "'")) else _parse_key_value(item)
            if not item_kv:
                result.append(_parse_scalar(item))
                index += 1
                continue
            key, value = item_kv
            item_dict: dict[str, object] = {
                key: _parse_scalar(value) if value else ""
            }
            index += 1
            while index < len(lines):
                child = lines[index]
                child_stripped = child.rstrip()
                if not child_stripped or child_stripped.lstrip().startswith("#"):
                    index += 1
                    continue
                child_indent = len(child) - len(child.lstrip())
                if child_indent <= indent:
                    break
                child_kv = _parse_key_value(child_stripped.lstrip())
                if child_kv:
                    child_key, child_value = child_kv
                    item_dict[child_key] = (
                        _parse_scalar(child_value) if child_value else ""
                    )
                index += 1
            result.append(item_dict)
            continue
        kv = _parse_key_value(content)
        if not kv or isinstance(result, list):
            index += 1
            continue
        key, value = kv
        if value:
            result[key] = _parse_scalar(value)
            index += 1
        else:
            nested, index = _parse_nested(lines, index + 1, indent, allow_same_indent_list=True)
            result[key] = nested
    return result, index


def parse_yaml_minimal(content: str) -> dict[str, object]:
    """Parse the scalar, mapping, and list subset used by Taiwan.md terms."""
    result: dict[str, object] = {}
    lines = content.splitlines()
    index = 0
    while index < len(lines):
        line = lines[index]
        stripped = line.rstrip()
        if not stripped or stripped.lstrip().startswith("#") or line.startswith((" ", "\t")):
            index += 1
            continue
        kv = _parse_key_value(stripped)
        if not kv:
            index += 1
            continue
        key, value = kv
        if value:
            result[key] = _parse_scalar(value)
            index += 1
        else:
            nested, index = _parse_nested(lines, index + 1, 0, allow_same_indent_list=True)
            result[key] = nested
    return result


def _split_top_level_slashes(value: str) -> list[str]:
    parts: list[str] = []
    current: list[str] = []
    depth = 0
    for ch in value:
        if ch in "（(":
            depth += 1
            current.append(ch)
        elif ch in "）)":
            depth = max(0, depth - 1)
            current.append(ch)
        elif ch in "/／" and depth == 0:
            parts.append("".join(current).strip())
            current = []
        else:
            current.append(ch)
    parts.append("".join(current).strip())
    return [part for part in parts if part]


def _is_note_parenthetical(inner: str) -> bool:
    if any(ch in inner for ch in "/／，。：；、為意"):
        return True
    return any(marker in inner for marker in ("語境", "用法", "簡稱"))


def variants(value: str) -> list[str]:
    result: list[str] = []
    for part in _split_top_level_slashes(value):
        if re.fullmatch(r"[（(].*[）)]", part):
            continue
        candidates: list[str]
        prefix_match = re.fullmatch(r"[（(]([^（）()]+)[）)](.+)", part)
        suffix_match = re.fullmatch(r"(.+?)[（(]([^（）()]+)[）)]", part)
        if prefix_match:
            prefix, rest = prefix_match.group(1).strip(), prefix_match.group(2).strip()
            if rest and not _is_note_parenthetical(prefix) and "無" not in prefix:
                candidates = [f"{prefix}{rest}", rest]
            else:
                candidates = [rest]
        elif suffix_match:
            base, inner = suffix_match.group(1).strip(), suffix_match.group(2).strip()
            candidates = [base] if _is_note_parenthetical(inner) else [base, inner]
        else:
            candidates = [part]
        for candidate in candidates:
            candidate = candidate.strip()
            if candidate and candidate not in result:
                result.append(candidate)
    return result


def build(source_root: Path, revision: str) -> dict[str, object]:
    if source_root.is_symlink():
        raise ValueError("Taiwan.md source root must not be a symlink")
    data_dir = source_root / "data"
    if data_dir.is_symlink():
        raise ValueError("Taiwan.md data directory must not be a symlink")
    terminology_dir = data_dir / "terminology"
    if terminology_dir.is_symlink() or not terminology_dir.is_dir():
        raise ValueError(f"Taiwan.md terminology directory not found: {terminology_dir}")
    if not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise ValueError("revision must be a full lowercase commit SHA")

    terms: list[dict[str, object]] = []
    for source in sorted(terminology_dir.glob("*.yaml")):
        if source.is_symlink() or not source.is_file():
            raise ValueError(f"Taiwan.md terminology source must be a regular file: {source.name}")
        if source.name.startswith("_"):
            continue
        parsed = parse_yaml_minimal(source.read_text(encoding="utf-8"))
        display = parsed.get("display")
        if not isinstance(display, dict):
            raise ValueError(f"Missing display mapping: {source.name}")
        taiwan_value = display.get("taiwan", "")
        china_value = display.get("china", "")
        taiwan_raw = taiwan_value.strip() if isinstance(taiwan_value, str) else ""
        china_raw = china_value.strip() if isinstance(china_value, str) else ""
        if not taiwan_raw:
            raise ValueError(f"Missing display.taiwan: {source.name}")
        if not china_raw or china_raw in {"{}", "[]", "null", "~"}:
            continue

        china_terms = variants(china_raw)
        taiwan_terms = variants(taiwan_raw)
        if not taiwan_terms:
            raise ValueError(f"Missing display.taiwan variants: {source.name}")
        if not china_terms:
            continue

        detection_data: dict[str, object] | None = None
        detection = parsed.get("detection")
        if isinstance(detection, dict):
            severity = str(detection.get("severity", "")).upper()
            if severity not in {"A", "B"}:
                raise ValueError(f"Invalid detection severity in {source.name}: {severity!r}")
            false_positives: list[str] = []
            raw_false_positives = detection.get("false_positives", [])
            if isinstance(raw_false_positives, list):
                for item in raw_false_positives:
                    if isinstance(item, dict) and str(item.get("pattern", "")).strip():
                        false_positives.append(str(item["pattern"]).strip())
            detection_data = {
                "severity": severity,
                "false_positives": sorted(set(false_positives)),
            }

        terms.append(
            {
                "china": china_terms,
                "taiwan": taiwan_terms,
                "fork_type": str(parsed.get("fork_type", "")).strip(),
                "detection": detection_data,
                "source_file": source.name,
            }
        )

    terms.sort(key=lambda item: (item["china"][0], item["source_file"]))
    return {
        "schema_version": 1,
        "source": {"repository": REPOSITORY, "commit": revision},
        "statistics": {
            "terms": len(terms),
            "severity_a": sum(item["detection"] is not None and item["detection"]["severity"] == "A" for item in terms),
            "severity_b": sum(item["detection"] is not None and item["detection"]["severity"] == "B" for item in terms),
        },
        "terms": terms,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-root", type=Path, required=True)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()

    if args.source_root.is_symlink():
        raise ValueError("Taiwan.md source root must not be a symlink")

    snapshot = build(args.source_root, args.revision)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(snapshot, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    stats = snapshot["statistics"]
    print(
        f"Built {stats['terms']} terms "
        f"({stats['severity_a']} severity A, {stats['severity_b']} severity B) "
        f"from {args.revision}."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
