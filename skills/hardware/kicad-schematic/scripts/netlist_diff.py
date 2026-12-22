#!/usr/bin/env python3
"""Compare the netlists of two KiCad schematics: parts, values, footprints, DNP, and pin connections.

  python netlist_diff.py Baseline.kicad_sch Edited.kicad_sch

Exit code 0: no electrical difference. 1: differences printed. 2: export failed.
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

FALLBACKS = (
    r"C:\Program Files\KiCad\10.0\bin\kicad-cli.exe",
    "/Applications/KiCad/KiCad.app/Contents/MacOS/kicad-cli",
)


def find_cli(explicit: str | None) -> str:
    if explicit:
        if Path(explicit).exists():
            return explicit
        found = shutil.which(explicit)
        if found:
            return found
        print(f"error: kicad-cli not found: {explicit}", file=sys.stderr)
        raise SystemExit(2)
    for candidate in (shutil.which("kicad-cli"), *FALLBACKS):
        if candidate and Path(candidate).exists():
            return candidate
    print("error: kicad-cli not found; pass --cli", file=sys.stderr)
    raise SystemExit(2)


def read(cli: str, schematic: Path, folder: Path) -> tuple[dict, dict]:
    target = folder / "netlist.xml"
    command = [cli, "sch", "export", "netlist", "--format", "kicadxml", "-o", str(target), str(schematic)]
    result = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if result.returncode or not target.exists():
        print(f"error: netlist export failed for {schematic}\n{result.stdout}{result.stderr}", file=sys.stderr)
        raise SystemExit(2)
    try:
        root = ET.parse(target).getroot()
    except (ET.ParseError, OSError) as error:
        target.unlink(missing_ok=True)
        print(f"error: failed to parse netlist for {schematic}: {error}", file=sys.stderr)
        raise SystemExit(2)
    target.unlink()
    parts = {}
    for comp in root.iter("comp"):
        flags = {p.get("name") for p in comp.findall("property")}
        fields = {f.get("name"): (f.text or "") for f in comp.findall("./fields/field")}
        parts[comp.get("ref")] = {
            "value": comp.findtext("value") or "",
            "footprint": comp.findtext("footprint") or "",
            "mpn": fields.get("MPN", ""),
            "dnp": "dnp" in flags,
            "excluded from BOM": "exclude_from_bom" in flags,
            "excluded from POS": "exclude_from_pos_files" in flags,
            "excluded from board": "exclude_from_board" in flags,
        }
    nets = {
        net.get("name"): frozenset(f"{node.get('ref')}.{node.get('pin')}" for node in net.findall("node"))
        for net in root.iter("net")
    }
    return parts, nets


def compare(before: tuple[dict, dict], after: tuple[dict, dict]) -> list[str]:
    (parts_a, nets_a), (parts_b, nets_b) = before, after
    lines = [f"- part {r} {parts_a[r]}" for r in sorted(set(parts_a) - set(parts_b))]
    lines += [f"+ part {r} {parts_b[r]}" for r in sorted(set(parts_b) - set(parts_a))]
    for ref in sorted(set(parts_a) & set(parts_b)):
        for key, old in parts_a[ref].items():
            if old != parts_b[ref][key]:
                lines.append(f"~ part {ref} {key}: {old} -> {parts_b[ref][key]}")
    for name in sorted(set(nets_a) | set(nets_b)):
        old, new = nets_a.get(name, frozenset()), nets_b.get(name, frozenset())
        if old != new:
            change = [f"-{p}" for p in sorted(old - new)] + [f"+{p}" for p in sorted(new - old)]
            state = " (new net)" if name not in nets_a else " (net gone)" if name not in nets_b else ""
            lines.append(f"~ net {name}{state}: {' '.join(change)}")
    return lines


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("before", type=Path)
    parser.add_argument("after", type=Path)
    parser.add_argument("--cli", help="path to kicad-cli")
    args = parser.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    cli = find_cli(args.cli)
    with tempfile.TemporaryDirectory() as folder:
        before, after = read(cli, args.before, Path(folder)), read(cli, args.after, Path(folder))
    lines = compare(before, after)
    print("\n".join(lines) if lines else "no electrical difference")
    return 1 if lines else 0


if __name__ == "__main__":
    sys.exit(main())
