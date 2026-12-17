#!/usr/bin/env python3
"""Measure a KiCad 10 board and, with --baseline, report what changed. Read-only.

Zone fills are read as saved in the file; zones are not refilled. Refill and save first
(`kicad-cli pcb drc --refill-zones --save-board`) when the report must reflect current pours.

Run with the Python bundled with KiCad (it provides pcbnew), for example:
  "C:/Program Files/KiCad/10.0/bin/python.exe" board_report.py Board.kicad_pcb --baseline Old.kicad_pcb
"""

from __future__ import annotations

import argparse
import math
import re
import sys
from collections import Counter, defaultdict

try:
    import pcbnew
except ImportError as error:
    raise SystemExit(f"error: {error}; run with KiCad's bundled Python (e.g. C:/Program Files/KiCad/10.0/bin/python.exe)")

VIA_TYPES = {
    value: label
    for name, label in (
        ("VIATYPE_THROUGH", "through"),
        ("VIATYPE_BLIND", "blind"),
        ("VIATYPE_BURIED", "buried"),
        ("VIATYPE_MICROVIA", "micro"),
    )
    if (value := getattr(pcbnew, name, None)) is not None
}

TOL = 2_000  # nm: endpoint and coordinate tolerance
SHORT = 200_000  # nm: segments below this are listed as fragments


def mm(value: float) -> float:
    return round(value / 1e6, 3)


def xy(point) -> tuple[float, float]:
    return (mm(point.x), mm(point.y))


def dist(a, b) -> float:
    return math.hypot(a.x - b.x, a.y - b.y)


def track_angle(track) -> float:
    start, end = track.GetStart(), track.GetEnd()
    return math.degrees(math.atan2(end.y - start.y, end.x - start.x)) % 180


def off_grid_angle(track) -> bool:
    if track.Type() == pcbnew.PCB_ARC_T:
        return False  # a curved arc has no straight 0/45/90 chord angle
    start, end = track.GetStart(), track.GetEnd()
    dx, dy = abs(start.x - end.x), abs(start.y - end.y)
    return dx > TOL and dy > TOL and abs(dx - dy) > TOL


class Board:
    def __init__(self, path: str, ground: re.Pattern[str], via_gap: float):
        self.board = pcbnew.LoadBoard(path)
        items = list(self.board.GetTracks())
        self.vias = [t for t in items if t.Type() == pcbnew.PCB_VIA_T]
        self.tracks = [t for t in items if t.Type() != pcbnew.PCB_VIA_T]
        self.ground = ground
        self.length: dict[str, float] = defaultdict(float)
        self.widths: dict[str, dict[float, float]] = defaultdict(lambda: defaultdict(float))
        for track in self.tracks:
            net = track.GetNetname()
            self.length[net] += track.GetLength() / 1e6
            self.widths[net][mm(track.GetWidth())] += track.GetLength() / 1e6
        self.via_count = Counter(v.GetNetname() for v in self.vias)
        self.odd = [self.describe(t) for t in self.tracks if off_grid_angle(t)]
        self.short = [self.describe(t) for t in self.tracks if t.GetLength() < SHORT]
        self.exits: Counter = Counter()
        self.diagonal: list[str] = []
        self.uncentred: list[str] = []
        self.near: list[str] = []
        self.check_pads(via_gap)
        self.check_vias()

    def describe(self, track) -> str:
        layer = self.board.GetLayerName(track.GetLayer())
        return f"{track.GetNetname()} {layer} {xy(track.GetStart())}->{xy(track.GetEnd())}"

    def check_pads(self, via_gap: float) -> None:
        by_net = defaultdict(list)
        for track in self.tracks:
            by_net[track.GetNetCode()].append(track)
        for footprint in self.board.GetFootprints():
            for pad in footprint.Pads():
                if not pad.GetLayerSet().CuStack():
                    continue  # paste-only aperture
                name = f"{footprint.GetReference()}.{pad.GetNumber()}"
                smd = pad.GetAttribute() == pcbnew.PAD_ATTRIB_SMD
                if smd:
                    self.check_via_gap(pad, name, via_gap)
                if not pad.GetNetname() or self.ground.search(pad.GetNetname()):
                    continue
                for layer in pad.GetLayerSet().CuStack():
                    self.check_pad_layer(pad, name, smd, layer, by_net[pad.GetNetCode()])

    def check_pad_layer(self, pad, name, smd, layer, tracks) -> None:
        touching, centred = False, False
        shape = pad.GetEffectiveShape(layer)
        for track in tracks:
            if track.GetLayer() != layer:
                continue
            start, end = track.GetStart(), track.GetEnd()
            if shape.Collide(track.GetEffectiveShape(layer), 0):
                touching = True
            if min(dist(start, pad.GetPosition()), dist(end, pad.GetPosition())) <= TOL:
                centred = True
            if pad.HitTest(start) == pad.HitTest(end):
                continue
            if track.Type() == pcbnew.PCB_ARC_T:
                continue  # exit-angle classification only applies to straight segments
            relative = (track_angle(track) + pad.GetOrientationDegrees()) % 90
            axial = min(relative, 90 - relative) < 1
            kind = "SMD" if smd else "THT"
            self.exits[kind, "axial" if axial else "diagonal"] += 1
            if smd and not axial:
                self.diagonal.append(f"{name} {track.GetNetname()}")
        if touching and not centred:
            self.uncentred.append(f"pad {name} {pad.GetNetname()} {self.board.GetLayerName(layer)}")

    def check_via_gap(self, pad, name, via_gap: float) -> None:
        layer = pad.GetLayerSet().CuStack()[0]
        for via in self.vias:
            reach = int(via.GetWidth(layer) / 2 + via_gap * 1e6)
            if pad.GetEffectiveShape(layer).Collide(via.GetPosition(), reach):
                self.near.append(f"{name} {via.GetNetname()} via {xy(via.GetPosition())}")

    def check_vias(self) -> None:
        by_net_layer: dict[tuple[int, int], list] = defaultdict(list)
        for track in self.tracks:
            by_net_layer[track.GetNetCode(), track.GetLayer()].append(track)
        for via in self.vias:
            if not via.GetNetname() or self.ground.search(via.GetNetname()):
                continue
            via_pos = via.GetPosition()
            for layer in via.GetLayerSet().CuStack():
                peers = by_net_layer.get((via.GetNetCode(), layer), [])
                if not peers:
                    continue
                via_shape = via.GetEffectiveShape(layer)
                touching = any(via_shape.Collide(t.GetEffectiveShape(layer), 0) for t in peers)
                centred = any(min(dist(t.GetStart(), via_pos), dist(t.GetEnd(), via_pos)) <= TOL for t in peers)
                if touching and not centred:
                    self.uncentred.append(f"via {via.GetNetname()} {xy(via_pos)} {self.board.GetLayerName(layer)}")
        self.uncentred = sorted(set(self.uncentred))

    def zones(self) -> dict[tuple[str, str], tuple[float, int]]:
        pieces: dict[tuple[str, str], list[float]] = defaultdict(list)
        for zone in self.board.Zones():
            if zone.GetIsRuleArea():
                continue
            for layer in zone.GetLayerSet().CuStack():
                fill = zone.GetFilledPolysList(layer)
                for i in range(fill.OutlineCount()):
                    area = abs(fill.Outline(i).Area())
                    area -= sum(abs(fill.Hole(i, j).Area()) for j in range(fill.HoleCount(i)))
                    pieces[zone.GetNetname(), self.board.GetLayerName(layer)].append(area / 1e12)
        return {key: (round(max(areas), 1), len(areas)) for key, areas in pieces.items()}

    def footprints(self) -> dict[str, tuple]:
        result = {}
        items = list(self.board.GetFootprints())
        counts = Counter(item.GetReference() for item in items)
        for item in items:
            ref = item.GetReference()
            key = f"{ref}#{item.m_Uuid.AsString()[:8]}" if counts[ref] > 1 else ref
            result[key] = (
                xy(item.GetPosition()),
                item.GetOrientationDegrees(),
                self.board.GetLayerName(item.GetLayer()),
                item.GetFPIDAsString(),
                item.GetValue(),
                item.IsDNP(),
            )
        return result

    def copper(self) -> Counter:
        result: Counter = Counter()
        for via in self.vias:
            top, bot = via.TopLayer(), via.BottomLayer()
            size = mm(via.GetWidth(top))
            span = f"{self.board.GetLayerName(top)}-{self.board.GetLayerName(bot)}"
            kind = VIA_TYPES.get(via.GetViaType(), str(via.GetViaType()))
            result[via.GetNetname(), f"via {kind} {span} {xy(via.GetPosition())} {size}/{mm(via.GetDrill())}"] += 1
        for track in self.tracks:
            ends = sorted([xy(track.GetStart()), xy(track.GetEnd())])
            layer = self.board.GetLayerName(track.GetLayer())
            if track.Type() == pcbnew.PCB_ARC_T:
                text = f"{layer} arc {ends[0]}-{xy(track.GetMid())}-{ends[1]} w{mm(track.GetWidth())}"
            else:
                text = f"{layer} {ends[0]}-{ends[1]} w{mm(track.GetWidth())}"
            result[track.GetNetname(), text] += 1
        return result

    def summary(self) -> dict[str, object]:
        ground_vias = sum(n for net, n in self.via_count.items() if self.ground.search(net))
        return {
            "segments": len(self.tracks),
            "arcs": sum(1 for t in self.tracks if t.Type() == pcbnew.PCB_ARC_T),
            "track length mm": round(sum(self.length.values()), 1),
            "vias ground / other": f"{ground_vias} / {len(self.vias) - ground_vias}",
            "SMD pad exits axial / diagonal": f"{self.exits['SMD', 'axial']} / {self.exits['SMD', 'diagonal']}",
            "THT pad exits axial / diagonal": f"{self.exits['THT', 'axial']} / {self.exits['THT', 'diagonal']}",
            "angles off 0/45/90": len(self.odd),
            "uncentred pad or via ends": len(self.uncentred),
            "segments under 0.2 mm": len(self.short),
            "vias close to SMD pads": len(self.near),
            "largest fill mm2, pieces": dict(sorted(self.zones().items())),
        }


def channel_report(board: Board, pairs: list[str]) -> None:
    """Compare repeated channels: matching parts should share one offset, angle and side."""
    parts = board.footprints()
    rows = []
    for pair in pairs:
        first, _, second = pair.partition("=")
        missing = [ref for ref in (first, second) if ref not in parts]
        if missing:
            raise SystemExit(f"--pair {pair}: not on this board: {', '.join(missing)}")
        (a, angle_a, side_a, *_), (b, angle_b, side_b, *_) = parts[first], parts[second]
        shift = (round(b[0] - a[0], 2), round(b[1] - a[1], 2))
        rows.append((pair, shift, round((angle_b - angle_a) % 360), side_a == side_b))
    common = Counter(shift for _, shift, turn, same in rows if same and turn == 0).most_common(1)
    block = common[0][0] if common else None
    print(f"\nRepeated channels (most common offset {block})")
    for pair, shift, turn, same in rows:
        match = same and turn == 0 and shift == block
        detail = f"offset {shift}, turned {turn}, {'same side' if same else 'OTHER SIDE'}"
        print(f"  {'ok  ' if match else 'DIFF'} {pair}: {detail}")


def listing(title: str, rows: list[str], limit: int) -> None:
    if rows:
        print(f"\n{title} ({len(rows)})")
        for row in rows[:limit]:
            print(f"  {row}")
        if len(rows) > limit:
            print(f"  ... {len(rows) - limit} more")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("board")
    parser.add_argument("--baseline", help="earlier revision to compare against")
    parser.add_argument("--net", action="append", default=[], help="print length, vias and widths of this net (repeatable)")
    parser.add_argument("--pair", action="append", default=[], help="matching parts of two channels, e.g. IC1=IC2 (repeatable)")
    parser.add_argument("--ground", default=r"(?:^|/)(GND|AGND|DGND|PGND)", help="regex naming the ground nets")
    parser.add_argument("--via-gap", type=float, default=0.2, help="via-to-SMD-pad edge gap to report, mm")
    parser.add_argument("--limit", type=int, default=40, help="rows per list")
    args = parser.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    ground = re.compile(args.ground)
    new = Board(args.board, ground, args.via_gap)
    old = Board(args.baseline, ground, args.via_gap) if args.baseline else None

    before = old.summary() if old else {}
    for key, value in new.summary().items():
        print(f"{key}: {before[key]} -> {value}" if old else f"{key}: {value}")
    known = {str(name) for item in (old, new) if item for name in item.board.GetNetsByName().keys()}
    unknown = [net for net in args.net if net not in known]
    if unknown:
        hint = " (Git Bash rewrites a leading '/': set MSYS_NO_PATHCONV=1)" if sys.platform == "win32" else ""
        raise SystemExit(f"net not on this board: {', '.join(unknown)}{hint}")
    for net in args.net:
        for label, item in (("before", old), ("now", new)):
            if item:
                widths = {w: round(v, 1) for w, v in sorted(item.widths[net].items())}
                print(f"net {net} {label}: {item.length[net]:.2f} mm, {item.via_count[net]} vias, width:length {widths}")

    if args.pair:
        channel_report(new, args.pair)
    listing("Angles off 0/45/90", new.odd, args.limit)
    listing("Pads or vias without a centred track end", new.uncentred, args.limit)
    listing("SMD pads entered diagonally", sorted(set(new.diagonal)), args.limit)
    listing(f"Vias within {args.via_gap} mm of an SMD pad", new.near, args.limit)
    if not old:
        return 0

    was, now = old.footprints(), new.footprints()
    moved = [f"{ref}: {was.get(ref)} -> {now.get(ref)}" for ref in sorted(set(was) | set(now)) if was.get(ref) != now.get(ref)]
    listing("Footprints changed (position, angle, side, footprint, value, DNP)", moved, args.limit)
    changes = defaultdict(list)
    for sign, delta in (("-", old.copper() - new.copper()), ("+", new.copper() - old.copper())):
        for net, text in delta:
            changes[net].append(f"{sign} {text}")
    print(f"\nNets with changed copper ({len(changes)})")
    for net in sorted(changes):
        vias = f"vias {old.via_count[net]} -> {new.via_count[net]}"
        print(f"{net or '(no net)'}: {old.length[net]:.2f} -> {new.length[net]:.2f} mm, {vias}")
        listing("  items", sorted(changes[net]), args.limit)
    return 0


if __name__ == "__main__":
    sys.exit(main())
