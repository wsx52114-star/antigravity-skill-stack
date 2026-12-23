#!/usr/bin/env python3
"""Validate a KiCad 10 .kicad_dru custom rules file against a board. Read-only.

KiCad 10 silently drops the entire .kicad_dru file (exit code 0, empty stderr) on any
UTF-8 BOM, S-expression syntax error, unknown field, or invalid condition operator.
This tool checks:
  1. No UTF-8 BOM and balanced S-expression syntax with a (version ...) header.
  2. Every NetName literal referenced in .kicad_dru exists on the board.
  3. Coverage advisories (edge_clearance missing Pad; Zone-only clearance rules).
  4. Active KiCad 10 CLI canary test in an isolated temp copy (appends a canary rule
     and confirms kicad-cli triggers it).
  5. Optional --probe NET_A NET_B: injects two test tracks 0.05 mm apart in a temp
     copy and prints which custom .kicad_dru rule(s) triggered.

Usage:
  python check_dru.py Board.kicad_pcb [--dru Custom.kicad_dru] [--probe /HV /5V]

Exit code 0: valid and canary (plus all probes) triggered. 1: failure. 2: tool/input error.
"""

from __future__ import annotations

import argparse
import fnmatch
import json
import math
import re
import shutil
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path

FALLBACKS = (
    r"C:\Program Files\KiCad\10.0\bin\kicad-cli.exe",
    "/Applications/KiCad/KiCad.app/Contents/MacOS/kicad-cli",
)

CANARY_NAME = "__dru_canary__"
CANARY_RULE = (
    f'\n(rule "{CANARY_NAME}"\n'
    "    (severity warning)\n"
    "    (constraint edge_clearance (min 999mm))\n"
    '    (condition "A.Type == \'Track\' || A.Type == \'Pad\' || A.Type == \'Via\'")\n'
    ")\n"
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


def strip_comments(text: str) -> str:
    out: list[str] = []
    in_quote = False
    escape = False
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if in_quote:
            out.append(ch)
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_quote = False
            i += 1
        elif ch == '"':
            in_quote = True
            out.append(ch)
            i += 1
        elif ch == "#":
            while i < n and text[i] != "\n":
                i += 1
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def parse_sexp(text: str) -> list:
    clean = strip_comments(text)
    tokens = re.findall(r'\(|\)|"(?:[^"\\]|\\.)*"|[^\s()"]+', clean)
    stack: list[list] = [[]]
    for tok in tokens:
        if tok == "(":
            stack.append([])
        elif tok == ")":
            if len(stack) == 1:
                raise ValueError("unmatched closing parenthesis ')'")
            finished = stack.pop()
            stack[-1].append(finished)
        elif tok.startswith('"'):
            stack[-1].append(tok[1:-1].replace('\\"', '"').replace("\\\\", "\\"))
        else:
            stack[-1].append(tok)
    if len(stack) != 1:
        raise ValueError(f"unclosed parenthesis ({len(stack) - 1} open)")
    return stack[0]


def board_nets(pcb_text: str) -> set[str]:
    nets: set[str] = set()
    for match in re.finditer(r'\(net\s+(?:\d+\s+)?"((?:[^"\\]|\\.)*)"\)', pcb_text):
        name = match.group(1).replace('\\"', '"').replace("\\\\", "\\")
        if name:
            nets.add(name)
    return nets


def board_has_copper(pcb_text: str) -> bool:
    return bool(re.search(r"\((?:segment|arc|via|pad)\b", pcb_text))


def _balanced_block(text: str, start: int) -> str:
    """Return the balanced S-expression slice starting at '(' index `start`."""
    depth = 0
    in_quote = False
    escape = False
    for i in range(start, len(text)):
        ch = text[i]
        if in_quote:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_quote = False
        elif ch == '"':
            in_quote = True
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return text[start : i + 1]
    return text[start:]


def probe_origin(pcb_text: str) -> tuple[float, float]:
    """Return a copper-free point 10 mm outside the board outline so existing copper never masks probes."""
    xs: list[float] = []
    ys: list[float] = []
    for match in re.finditer(r"\(gr_(?:line|arc|rect|poly|circle|curve)\b", pcb_text):
        chunk = _balanced_block(pcb_text, match.start())
        if not re.search(r'\(layer\s+"Edge\.Cuts"\)', chunk):
            continue
        if chunk.startswith("(gr_circle"):
            c = re.search(r"\(center\s+(-?[\d.]+)\s+(-?[\d.]+)\)", chunk)
            e = re.search(r"\(end\s+(-?[\d.]+)\s+(-?[\d.]+)\)", chunk)
            if c and e:
                cx, cy = float(c.group(1)), float(c.group(2))
                r = math.hypot(float(e.group(1)) - cx, float(e.group(2)) - cy)
                xs.append(cx - r)
                ys.append(cy - r)
            continue
        for pt in re.finditer(r"\((?:start|end|mid|xy)\s+(-?[\d.]+)\s+(-?[\d.]+)\)", chunk):
            xs.append(float(pt.group(1)))
            ys.append(float(pt.group(2)))
    if not xs:
        for match in re.finditer(
            r"^\t\(footprint\b.*?\n\t\t\(at\s+(-?[\d.]+)\s+(-?[\d.]+)",
            pcb_text,
            re.M | re.S,
        ):
            xs.append(float(match.group(1)))
            ys.append(float(match.group(2)))
    if not xs:
        return (10.0, 10.0)
    return (round(min(xs) - 10.0, 3), round(min(ys) - 10.0, 3))


def extract_dru_info(nodes: list) -> tuple[bool, list[dict]]:
    has_version = False
    rules: list[dict] = []
    for node in nodes:
        if not isinstance(node, list) or not node:
            continue
        if node[0] == "version":
            has_version = True
        elif node[0] == "rule" and len(node) >= 2:
            name = str(node[1])
            constraints: list[str] = []
            conditions: list[str] = []
            for child in node[2:]:
                if not isinstance(child, list) or not child:
                    continue
                if child[0] == "constraint" and len(child) >= 2:
                    constraints.append(str(child[1]))
                elif child[0] == "condition" and len(child) >= 2:
                    conditions.append(str(child[1]))
            rules.append({"name": name, "constraints": constraints, "conditions": conditions})
    return has_version, rules


def referenced_nets(condition: str) -> set[str]:
    found: set[str] = set()
    for match in re.finditer(r"NetName\s*[!=]=\s*'([^']*)'", condition):
        if match.group(1):
            found.add(match.group(1))
    return found


def matching_nets(pattern: str, known_nets: set[str]) -> set[str]:
    """Expand a KiCad 10 NetName literal: `*`/`?` wildcards match case-insensitively."""
    if "*" not in pattern and "?" not in pattern:
        return {pattern} & known_nets
    # KiCad has no [...] classes, so keep '[' literal for fnmatch.
    glob = pattern.lower().replace("[", "[[]")
    return {n for n in known_nets if fnmatch.fnmatchcase(n.lower(), glob)}


def missing_referenced_nets(patterns: set[str], known_nets: set[str]) -> list[str]:
    return sorted(p for p in patterns if not matching_nets(p, known_nets))


def copy_project(board: Path, dru: Path, dest: Path, dru_text: str) -> Path:
    stem = board.stem
    target_pcb = dest / f"{stem}.kicad_pcb"
    shutil.copy2(board, target_pcb)
    for ext in (".kicad_pro", ".kicad_sch"):
        sibling = board.with_suffix(ext)
        if sibling.exists():
            shutil.copy2(sibling, dest / f"{stem}{ext}")
    (dest / f"{stem}.kicad_dru").write_bytes(dru_text.encode("utf-8"))
    return target_pcb


def run_drc(cli: str, pcb: Path, out_json: Path) -> dict:
    cmd = [cli, "pcb", "drc", "--severity-all", "--format", "json", "-o", str(out_json), str(pcb)]
    result = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if result.returncode != 0 or not out_json.exists():
        print(f"error: kicad-cli drc failed (rc={result.returncode})\n{result.stdout}{result.stderr}", file=sys.stderr)
        raise SystemExit(2)
    return json.loads(out_json.read_text(encoding="utf-8"))


def inject_probe_tracks(pcb_text: str, net_a: str, net_b: str, center: tuple[float, float]) -> str:
    crlf = "\r\n" in pcb_text
    text = pcb_text.replace("\r\n", "\n")
    cx, cy = center
    qa = '"' + net_a.replace("\\", "\\\\").replace('"', '\\"') + '"'
    qb = '"' + net_b.replace("\\", "\\\\").replace('"', '\\"') + '"'
    segs = (
        f"\t(segment\n\t\t(start {cx - 0.1:.4f} {cy:.4f})\n\t\t(end {cx + 0.1:.4f} {cy:.4f})\n"
        f'\t\t(width 0.1)\n\t\t(layer "F.Cu")\n\t\t(net {qa})\n\t\t(uuid "{uuid.uuid4()}")\n\t)\n'
        f"\t(segment\n\t\t(start {cx - 0.1:.4f} {cy + 0.15:.4f})\n\t\t(end {cx + 0.1:.4f} {cy + 0.15:.4f})\n"
        f'\t\t(width 0.1)\n\t\t(layer "F.Cu")\n\t\t(net {qb})\n\t\t(uuid "{uuid.uuid4()}")\n\t)\n'
    )
    idx = text.rfind(")")
    if idx == -1:
        raise ValueError("malformed .kicad_pcb: missing closing parenthesis")
    out = text[:idx] + segs + text[idx:]
    return out.replace("\n", "\r\n") if crlf else out


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("board", type=Path, help="path to .kicad_pcb")
    parser.add_argument("--dru", type=Path, help="explicit .kicad_dru path (defaults to sibling of board)")
    parser.add_argument("--cli", help="path to kicad-cli")
    parser.add_argument(
        "--probe",
        nargs=2,
        action="append",
        default=[],
        metavar=("NET_A", "NET_B"),
        help="inject two close F.Cu tracks for NET_A and NET_B in a temp copy and report which rules fire",
    )
    parser.add_argument("--probe-at", help="override probe position as X,Y in mm (default: 10 mm outside board)")
    args = parser.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")

    board = args.board.resolve()
    dru = args.dru.resolve() if args.dru else board.with_suffix(".kicad_dru")
    if not board.is_file():
        print(f"error: board not found: {board}", file=sys.stderr)
        return 2
    if not dru.is_file():
        print(f"error: .kicad_dru not found: {dru}", file=sys.stderr)
        return 2

    errors: list[str] = []
    warnings: list[str] = []

    raw_dru = dru.read_bytes()
    if raw_dru.startswith(b"\xef\xbb\xbf"):
        errors.append("UTF-8 BOM detected at start of .kicad_dru (KiCad 10 silently drops the entire file)")
        dru_text = raw_dru[3:].decode("utf-8", errors="replace")
    else:
        try:
            dru_text = raw_dru.decode("utf-8")
        except UnicodeDecodeError as exc:
            print(f"error: .kicad_dru is not valid UTF-8: {exc}", file=sys.stderr)
            return 1

    try:
        nodes = parse_sexp(dru_text)
    except ValueError as exc:
        print(f"FAIL: .kicad_dru S-expression error: {exc}")
        return 1

    has_version, rules = extract_dru_info(nodes)
    if not has_version:
        errors.append("missing (version 1) header in .kicad_dru")
    if not rules:
        errors.append("no (rule ...) entries found in .kicad_dru")

    pcb_text = board.read_bytes().decode("utf-8", errors="replace")
    known_nets = board_nets(pcb_text)

    zone_only_rules: list[str] = []
    non_zone_nets: set[str] = set()
    edge_rules_track_via: list[str] = []
    edge_covers_pad = False
    for rule in rules:
        cond = " ".join(rule["conditions"])
        missing = missing_referenced_nets(referenced_nets(cond), known_nets)
        if missing:
            errors.append(f"rule '{rule['name']}' references unknown board net(s): {', '.join(missing)}")
        if "edge_clearance" in rule["constraints"]:
            has_type_filter = "Type" in cond
            if "'Pad'" in cond or not has_type_filter:
                edge_covers_pad = True
            elif "'Track'" in cond or "'Via'" in cond:
                edge_rules_track_via.append(rule["name"])
        if "clearance" in rule["constraints"]:
            if "Type == 'Zone'" in cond:
                zone_only_rules.append(rule["name"])
            else:
                for pattern in referenced_nets(cond):
                    non_zone_nets.update(matching_nets(pattern, known_nets))

    if edge_rules_track_via and not edge_covers_pad:
        warnings.append(
            f"edge_clearance rule(s) ({', '.join(edge_rules_track_via)}) check Track/Via but no rule covers Pad"
        )

    for rule in rules:
        if rule["name"] in zone_only_rules:
            cond_nets: set[str] = set()
            for pattern in referenced_nets(" ".join(rule["conditions"])):
                cond_nets.update(matching_nets(pattern, known_nets) or {pattern})
            uncovered = sorted(n for n in cond_nets if n not in non_zone_nets)
            if uncovered:
                warnings.append(
                    f"Zone-only clearance rule '{rule['name']}' leaves same-net vias/pads uncovered for: "
                    + ", ".join(uncovered[:6])
                    + (" ..." if len(uncovered) > 6 else "")
                )

    cli = find_cli(args.cli)
    has_copper = board_has_copper(pcb_text)
    has_bom = raw_dru.startswith(b"\xef\xbb\xbf")
    canary_hits: int | None = None
    truncated_cats: list[str] = []

    if not has_bom:
        with tempfile.TemporaryDirectory(prefix="kicad_check_dru_") as tmp:
            tmp_path = Path(tmp)
            # 1. Canary check
            canary_dir = tmp_path / "canary"
            canary_dir.mkdir()
            canary_pcb = copy_project(board, dru, canary_dir, dru_text.rstrip() + "\n" + CANARY_RULE)
            canary_data = run_drc(cli, canary_pcb, canary_dir / "drc.json")
            violations = canary_data.get("violations", [])
            canary_hits = sum(1 for v in violations if CANARY_NAME in v.get("description", ""))
            if has_copper and canary_hits == 0:
                errors.append(
                    "active KiCad 10 canary did NOT trigger (0 hits): KiCad silently rejected .kicad_dru "
                    "(check for invalid field names, operators, or malformed rule expressions)"
                )
            elif not has_copper:
                warnings.append("board has no copper items yet; canary trigger could not be exercised")

            # 2. Truncation check on baseline run
            base_dir = tmp_path / "base"
            base_dir.mkdir()
            base_pcb = copy_project(board, dru, base_dir, dru_text)
            base_data = run_drc(cli, base_pcb, base_dir / "drc.json")
            counts: dict[str, int] = {}
            for v in base_data.get("violations", []):
                counts[v.get("type", "")] = counts.get(v.get("type", ""), 0) + 1
            truncated_cats = sorted(k for k, c in counts.items() if c >= 499)
            if truncated_cats:
                warnings.append(f"DRC category reached >=499 (likely truncated): {', '.join(truncated_cats)}")

            # 3. Optional synthetic probes
            if args.probe:
                if args.probe_at:
                    px, py = (float(v) for v in args.probe_at.split(",", 1))
                    center = (px, py)
                else:
                    center = probe_origin(pcb_text)
                for idx, (net_a, net_b) in enumerate(args.probe):
                    missing_p = [n for n in (net_a, net_b) if n not in known_nets]
                    if missing_p:
                        errors.append(f"--probe {net_a} {net_b}: net not on board: {', '.join(missing_p)}")
                        continue
                    pdir = tmp_path / f"probe_{idx}"
                    pdir.mkdir()
                    ppcb = copy_project(board, dru, pdir, dru_text)
                    ppcb.write_bytes(inject_probe_tracks(pcb_text, net_a, net_b, center).encode("utf-8"))
                    pdata = run_drc(cli, ppcb, pdir / "drc.json")
                    hits = []
                    for v in pdata.get("violations", []):
                        if v.get("type") not in ("clearance", "creepage"):
                            continue
                        items_desc = " | ".join(i.get("description", "") for i in v.get("items", []))
                        if net_a in items_desc and net_b in items_desc:
                            near_probe = any(
                                abs(i.get("pos", {}).get("x", 0) - center[0]) < 1.0
                                and abs(i.get("pos", {}).get("y", 0) - center[1]) < 1.0
                                for i in v.get("items", [])
                            )
                            if near_probe:
                                hits.append(v.get("description", ""))
                    unique_hits = sorted(set(hits))
                    if unique_hits:
                        print(f"probe {net_a} <-> {net_b} at {center}:")
                        for desc in unique_hits:
                            print(f"  FIRED: {desc}")
                    else:
                        errors.append(f"probe {net_a} <-> {net_b} at {center}: no clearance/creepage violation fired")

    canary_label = "skipped (UTF-8 BOM)" if canary_hits is None else str(canary_hits)
    print(f"dru: {dru.name} ({len(rules)} rules, canary hits: {canary_label})")
    for w in warnings:
        print(f"WARN: {w}")
    for e in errors:
        print(f"FAIL: {e}")
    if not errors:
        print("OK: .kicad_dru parsed by KiCad 10 and passed all checks")
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
