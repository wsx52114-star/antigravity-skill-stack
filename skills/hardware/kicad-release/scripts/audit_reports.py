#!/usr/bin/env python3
"""Summarize and gate KiCad 10 ERC/DRC JSON reports. Read-only.

  python audit_reports.py --erc erc.json --drc drc.json [--format text|json]

Exit code 0: no active ERC/DRC errors, unconnected items or parity issues, and no truncation.
1: a gate failed or a category reached 499 entries. 2: invalid arguments or report.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

TRUNCATED_AT = 499
BLOCKING = ("erc_errors", "drc_errors", "unconnected", "schematic_parity")


def entries(data: dict, key: str, required: bool = True) -> list[dict]:
    value = data.get(key) if required else data.get(key, [])
    if not isinstance(value, list) or not all(isinstance(v, dict) for v in value):
        raise ValueError(f"'{key}' must be a list of objects")
    return value


def load(path: Path) -> dict:
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict):
        raise ValueError("report must be a JSON object")
    return data


def tally(result: dict, items: list[dict], error_key: str, warning_key: str | None) -> None:
    for v in items:
        severity = v.get("severity")
        if v.get("excluded") is True or severity in ("exclusion", "ignore"):
            result["excluded"].append(f"{v.get('type', '?')}: {v.get('description', '')}")
        elif warning_key is not None and severity == "warning":
            result[warning_key] += 1
        else:
            result[error_key] += 1  # unknown, missing, or non-waivable severity fails closed


def flag_types(result: dict, prefix: str, items: list[dict]) -> None:
    for kind, count in sorted(Counter(str(v.get("type", "?")) for v in items).items()):
        if count >= TRUNCATED_AT:
            result["truncated"].append(f"{prefix}:{kind}")


def audit(erc: dict | None, drc: dict | None) -> dict:
    result: dict = {key: 0 for key in (*BLOCKING, "erc_warnings", "drc_warnings")}
    result.update(excluded=[], ignored_checks=[], truncated=[])
    if erc is not None:
        found = [v for sheet in entries(erc, "sheets") for v in entries(sheet, "violations")]
        tally(result, found, "erc_errors", "erc_warnings")
        flag_types(result, "erc", found)
    if drc is not None:
        violations = entries(drc, "violations")
        tally(result, violations, "drc_errors", "drc_warnings")
        flag_types(result, "drc", violations)
        for source, key in (("unconnected_items", "unconnected"), ("schematic_parity", "schematic_parity")):
            items = entries(drc, source, required=True)
            tally(result, items, key, None)
            if len(items) >= TRUNCATED_AT:
                result["truncated"].append(f"drc:{source}")
    for report in (erc, drc):
        if report is not None and isinstance(report.get("ignored_checks"), list):
            result["ignored_checks"] += report["ignored_checks"]
    result["passed"] = not result["truncated"] and not any(result[key] for key in BLOCKING)
    return result


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--erc", type=Path, help="erc.json from kicad-cli sch erc")
    parser.add_argument("--drc", type=Path, help="drc.json from kicad-cli pcb drc")
    parser.add_argument("--format", choices=("text", "json"), default="text")
    args = parser.parse_args()
    if not (args.erc or args.drc):
        parser.error("pass --erc and/or --drc")
    try:
        result = audit(load(args.erc) if args.erc else None, load(args.drc) if args.drc else None)
    except (OSError, ValueError) as exc:
        print(f"error: invalid report: {exc}", file=sys.stderr)
        return 2

    if args.format == "json":
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        if args.erc:
            print(f"ERC: {result['erc_errors']} errors, {result['erc_warnings']} warnings")
        if args.drc:
            print(
                f"DRC: {result['drc_errors']} errors, {result['drc_warnings']} warnings, "
                f"{result['unconnected']} unconnected, {result['schematic_parity']} parity"
            )
        print(f"excluded: {len(result['excluded'])}")
        for text in result["excluded"]:
            print(f"  {text}")
        print(f"ignored checks: {len(result['ignored_checks'])}")
        for check in result["ignored_checks"]:
            print(f"  {check.get('key', check) if isinstance(check, dict) else check}")
        if result["truncated"]:
            print(f"TRUNCATED (>={TRUNCATED_AT}): {', '.join(result['truncated'])}")
        print("OK" if result["passed"] else "FAIL")
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
