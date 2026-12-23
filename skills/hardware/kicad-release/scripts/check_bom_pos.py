#!/usr/bin/env python3
"""Compare the reference designators of a KiCad BOM CSV and position CSV. Read-only.

  python check_bom_pos.py --bom Board-bom.csv --pos Board-pos.csv --bom-only-re "H\\d+"

Reference ranges such as R1-R4 are not expanded.
Exit code 0: sets match with no duplicates. 1: mismatch or duplicate. 2: input error.
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import sys
from collections import Counter
from pathlib import Path

BOM_COLUMNS = ("reference", "references", "refs", "designator", "designators", "ref")
POS_COLUMNS = ("ref", "reference", "designator")


def read_refs(path: Path, columns: tuple[str, ...], split: bool) -> Counter:
    with path.open(encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.reader(handle))
    if not rows:
        raise ValueError(f"{path}: empty file")
    header = [cell.strip().lower() for cell in rows[0]]
    column = next((header.index(name) for name in columns if name in header), None)
    if column is None:
        raise ValueError(f"{path}: no reference column (expected one of {', '.join(columns)})")
    refs: Counter = Counter()
    for row in rows[1:]:
        cell = row[column].strip() if column < len(row) else ""
        refs.update(token for token in (re.split(r"[\s,;]+", cell) if split else [cell]) if token)
    return refs


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--bom", type=Path, required=True)
    parser.add_argument("--pos", type=Path, required=True)
    parser.add_argument("--bom-only-re", help="refs expected only in the BOM (must match the whole ref)")
    parser.add_argument("--pos-only-re", help="refs expected only in the POS (must match the whole ref)")
    parser.add_argument("--format", choices=("text", "json"), default="text")
    args = parser.parse_args()
    try:
        bom_only = re.compile(args.bom_only_re) if args.bom_only_re else None
        pos_only = re.compile(args.pos_only_re) if args.pos_only_re else None
        bom = read_refs(args.bom, BOM_COLUMNS, split=True)
        pos = read_refs(args.pos, POS_COLUMNS, split=False)
        if not bom and not pos:
            raise ValueError("both BOM and POS contain zero references")
    except (OSError, ValueError, csv.Error, re.error) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    result: dict[str, list[str]] = {}
    for diff, pattern, expected, missing in (
        (set(bom) - set(pos), bom_only, "expected_bom_only", "missing_from_pos"),
        (set(pos) - set(bom), pos_only, "expected_pos_only", "missing_from_bom"),
    ):
        result[expected] = sorted(r for r in diff if pattern and pattern.fullmatch(r))
        result[missing] = sorted(diff - set(result[expected]))
    result["bom_duplicates"] = sorted(r for r, n in bom.items() if n > 1)
    result["pos_duplicates"] = sorted(r for r, n in pos.items() if n > 1)
    failed = any(result[k] for k in ("missing_from_pos", "missing_from_bom", "bom_duplicates", "pos_duplicates"))

    if args.format == "json":
        print(json.dumps({**result, "passed": not failed}, ensure_ascii=False, indent=2))
    else:
        print(f"BOM refs: {len(bom)}, POS refs: {len(pos)}")
        for key, refs in result.items():
            if refs:
                print(f"{key} ({len(refs)}): {', '.join(refs)}")
        print("FAIL" if failed else "OK")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
