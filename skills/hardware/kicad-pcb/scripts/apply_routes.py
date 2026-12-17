#!/usr/bin/env python3
"""Apply track and via changes to a KiCad 10 board and write the result to a new file.

Only top-level segments, arcs, and vias change; everything else stays byte for byte the same.
New tracks are written as straight segments. `remove_tracks` matches segments or arcs; add
`"mid": [x, y]` to remove a specific arc (without it, an arc and a segment sharing endpoints
are ambiguous and the removal fails).
Zones are not refilled: run `kicad-cli pcb drc --refill-zones --save-board` on the result.

  python apply_routes.py Board.kicad_pcb changes.json Edited.kicad_pcb

changes.json (mm; every key is optional):
{
  "remove_uuids":  ["14760cea-221c-458c-8848-926fe14246d2"],
  "remove_nets":   ["/5V_UART_RX1"],
  "remove_tracks": [{"net": "/5V", "layer": "B.Cu", "from": [10, 20], "to": [12, 20]}],
  "remove_vias":   [{"net": "/5V", "at": [12, 20]}],
  "tracks": [{"net": "/5V", "layer": "B.Cu", "width": 0.5, "points": [[10, 20], [12, 20], [13, 21]]}],
  "vias":   [{"net": "/5V", "at": [13, 21], "size": 0.8, "drill": 0.4}]
}
Each removal must match exactly one item (remove_nets: at least one).
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import uuid
from pathlib import Path

ITEM = re.compile(r"^\t\((segment|arc|via)\n.*?\n\t\)\n", re.S | re.M)
KEYS = {"remove_uuids", "remove_nets", "remove_tracks", "remove_vias", "tracks", "vias"}
TOL = 0.002  # mm


class ChangeError(Exception):
    pass


def number(value: float) -> str:
    text = f"{value:.6f}".rstrip("0").rstrip(".")
    return "0" if text in ("-0", "") else text


def quoted(text: str) -> str:
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def field(block: str, name: str) -> str:
    match = re.search(rf'\({name} "((?:[^"\\]|\\.)*)"\)', block)
    return match[1].replace('\\"', '"').replace("\\\\", "\\") if match else ""


def point(block: str, name: str) -> tuple[float, float]:
    match = re.search(rf"\({name} (-?[\d.]+) (-?[\d.]+)\)", block)
    return (float(match[1]), float(match[2])) if match else (float("nan"), float("nan"))


def near(a, b) -> bool:
    return abs(a[0] - b[0]) <= TOL and abs(a[1] - b[1]) <= TOL


def parse(text: str) -> list[dict]:
    items = []
    for match in ITEM.finditer(text):
        block = match[0]
        item = {
            "kind": match[1],
            "span": match.span(),
            "net": field(block, "net"),
            "uuid": field(block, "uuid"),
            "numeric_net": bool(re.search(r"\(net \d+\)", block)),
        }
        if match[1] == "segment":
            item.update(layer=field(block, "layer"), ends=(point(block, "start"), point(block, "end")))
        elif match[1] == "arc":
            item.update(
                layer=field(block, "layer"),
                ends=(point(block, "start"), point(block, "end")),
                mid=point(block, "mid"),
            )
        else:
            item.update(at=point(block, "at"))
        items.append(item)
    return items


def one(found: list[dict], label: str) -> dict:
    if len(found) != 1:
        raise ChangeError(f"{label}: matched {len(found)} items, expected 1")
    return found[0]


def select_removals(items: list[dict], changes: dict) -> set[tuple[int, int]]:
    spans = set()
    for value in changes.get("remove_uuids", []):
        spans.add(one([i for i in items if i["uuid"] == value], f"remove_uuids {value}")["span"])
    for net in changes.get("remove_nets", []):
        found = [i["span"] for i in items if i["net"] == net]
        if not found:
            raise ChangeError(f"remove_nets {net}: no tracks or vias")
        spans.update(found)
    for want in changes.get("remove_tracks", []):
        a, b = want["from"], want["to"]
        found = [
            i
            for i in items
            if i["kind"] in ("segment", "arc")
            and (i["net"], i["layer"]) == (want["net"], want["layer"])
            and ((near(i["ends"][0], a) and near(i["ends"][1], b)) or (near(i["ends"][0], b) and near(i["ends"][1], a)))
            and ("mid" not in want or (i["kind"] == "arc" and near(i["mid"], want["mid"])))
        ]
        spans.add(one(found, f"remove_tracks {want}")["span"])
    for want in changes.get("remove_vias", []):
        found = [i for i in items if i["kind"] == "via" and i["net"] == want["net"] and near(i["at"], want["at"])]
        spans.add(one(found, f"remove_vias {want}")["span"])
    return spans


def build(changes: dict, nets: set[str], layers: list[str], any_angle: bool) -> list[str]:
    blocks = []

    def check_net(net: str) -> None:
        if net not in nets:
            raise ChangeError(f"net {net!r} is not on this board")

    for track in changes.get("tracks", []):
        check_net(track["net"])
        if track["layer"] not in layers:
            raise ChangeError(f"layer {track['layer']!r} is not a copper layer here: {layers}")
        if track["width"] <= 0 or len(track["points"]) < 2:
            raise ChangeError(f"track needs a positive width and two or more points: {track}")
        for a, b in zip(track["points"], track["points"][1:]):
            dx, dy = abs(a[0] - b[0]), abs(a[1] - b[1])
            if dx <= TOL and dy <= TOL:
                raise ChangeError(f"zero-length leg {a} -> {b} on {track['net']}")
            if not any_angle and dx > TOL and dy > TOL and abs(dx - dy) > TOL:
                raise ChangeError(f"leg {a} -> {b} on {track['net']} is not 0/45/90 degrees")
            blocks.append(
                f"\t(segment\n\t\t(start {number(a[0])} {number(a[1])})\n\t\t(end {number(b[0])} {number(b[1])})\n"
                f"\t\t(width {number(track['width'])})\n\t\t(layer {quoted(track['layer'])})\n"
                f"\t\t(net {quoted(track['net'])})\n\t\t(uuid \"{uuid.uuid4()}\")\n\t)\n"
            )
    for via in changes.get("vias", []):
        check_net(via["net"])
        if not 0 < via["drill"] < via["size"]:
            raise ChangeError(f"via drill must be smaller than its size: {via}")
        blocks.append(
            f"\t(via\n\t\t(at {number(via['at'][0])} {number(via['at'][1])})\n\t\t(size {number(via['size'])})\n"
            f"\t\t(drill {number(via['drill'])})\n\t\t(layers {quoted(layers[0])} {quoted(layers[-1])})\n"
            f"\t\t(net {quoted(via['net'])})\n\t\t(uuid \"{uuid.uuid4()}\")\n\t)\n"
        )
    return blocks


def apply(raw: str, changes: dict, any_angle: bool = False) -> tuple[str, int, int]:
    unknown = set(changes) - KEYS
    if unknown:
        raise ChangeError(f"unknown keys: {sorted(unknown)}")
    crlf = "\r\n" in raw
    text = raw.replace("\r\n", "\n")
    items = parse(text)
    if not items or any(i["numeric_net"] for i in items):
        raise ChangeError("no tracks with named nets found; this tool needs a KiCad 10 board that is already routed")
    # Copper layer ids are even (F.Cu 0, B.Cu 2, inner 4, 6, ...), so list the outer layers first and last.
    table = re.search(r"\n\t\(layers\n(.*?)\n\t\)", text, re.S)[1]
    copper = [name for _, name in re.findall(r'\((\d+) "([^"]+\.Cu)"', table)]
    layers = [n for n in copper if n == "F.Cu"] + [n for n in copper if n not in ("F.Cu", "B.Cu")] + ["B.Cu"]
    nets = {n.replace('\\"', '"').replace("\\\\", "\\") for n in re.findall(r'\(net "((?:[^"\\]|\\.)*)"\)', text)}
    removed = select_removals(items, changes)
    added = build(changes, nets, layers, any_angle)
    insert_at = items[-1]["span"][1]
    out, position = [], 0
    for start, end in sorted(removed):
        out.append(text[position:start])
        position = end
    if position <= insert_at:
        out.append(text[position:insert_at])
        position = insert_at
    out.extend(added)
    out.append(text[position:])
    result = "".join(out)
    return (result.replace("\n", "\r\n") if crlf else result), len(removed), len(added)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("board", type=Path)
    parser.add_argument("changes", type=Path)
    parser.add_argument("output", type=Path, help="new file; must not exist")
    parser.add_argument("--any-angle", action="store_true", help="allow legs off 0/45/90 degrees")
    args = parser.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    if args.output.exists():
        print(f"error: {args.output} exists; write to a new file", file=sys.stderr)
        return 1
    try:
        changes = json.loads(args.changes.read_text(encoding="utf-8"))
        result, removed, added = apply(args.board.read_bytes().decode("utf-8"), changes, args.any_angle)
    except (ChangeError, KeyError, ValueError, TypeError, OSError) as error:
        print(f"error: {error!r}" if isinstance(error, KeyError) else f"error: {error}", file=sys.stderr)
        return 1
    args.output.write_bytes(result.encode("utf-8"))
    print(f"removed {removed}, added {added} items -> {args.output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
