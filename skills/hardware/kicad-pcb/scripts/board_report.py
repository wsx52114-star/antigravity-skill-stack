#!/usr/bin/env python3
"""Measure a KiCad 10 board and, with --baseline, report what changed. Read-only.

Zone fills are read as saved in the file; zones are not refilled. Refill and save first
(`kicad-cli pcb drc --refill-zones --save-board`) when the report must reflect current pours.

Run with the Python bundled with KiCad (it provides pcbnew), for example:
  "C:/Program Files/KiCad/10.0/bin/python.exe" board_report.py Board.kicad_pcb --baseline Old.kicad_pcb
"""

from __future__ import annotations

import argparse
import ctypes
import math
import os
import re
import sys
from collections import Counter, defaultdict

try:
    import pcbnew
except ImportError as error:
    raise SystemExit(f"error: {error}; run with KiCad's bundled Python (e.g. C:/Program Files/KiCad/10.0/bin/python.exe)")

from routing_audit import Copper


def _quiet_wx_log() -> None:
    """Disable wxLogError modal dialogs on Windows headless pcbnew runs."""
    if sys.platform != "win32":
        return
    try:
        base = os.path.dirname(sys.executable)
        for name in os.listdir(base):
            if name.lower().startswith("wxbase") and name.lower().endswith(".dll"):
                dll = ctypes.WinDLL(os.path.join(base, name))
                fn = getattr(dll, "?EnableLogging@wxLog@@SA_N_N@Z", None)
                if fn is not None:
                    fn.restype = ctypes.c_bool
                    fn.argtypes = [ctypes.c_bool]
                    fn(False)
                    return
    except Exception:
        return


_quiet_wx_log()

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
    def __init__(
        self, path: str, ground: re.Pattern[str], via_gap: float, silk_height: float, silk_stroke: float
    ):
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
        short = Copper(self.board).short_segments()
        self.slivers, self.fragments = (
            [f"{s['net']} {s['layer']} {tuple(s['start'])}->{tuple(s['end'])}" for s in short[category]]
            for category in ("micro_slivers", "free_space_fragments")
        )
        self.exits: Counter = Counter()
        self.diagonal: list[str] = []
        self.uncentred: list[str] = []
        self.near: list[str] = []
        self.via_in_pad: list[str] = []
        self.width_changes: list[str] = []
        self.check_pads(via_gap)
        self.check_vias()
        self.check_width_runs()
        self.silkscreen: list[str] = []
        self.check_silkscreen(silk_height, silk_stroke)

    def check_silkscreen(self, height_mm: float, stroke_mm: float) -> None:
        """Side, drawn reading angle and size of visible RefDes text (references/silkscreen.md)."""
        silk_layers = {pcbnew.F_SilkS, pcbnew.B_SilkS}
        expected_silk = {pcbnew.F_Cu: pcbnew.F_SilkS, pcbnew.B_Cu: pcbnew.B_SilkS}
        for fp in self.board.GetFootprints():
            ref_item = fp.Reference()
            if ref_item is None or not ref_item.IsVisible():
                continue
            layer_id = ref_item.GetLayer()
            if layer_id not in silk_layers:
                continue
            layer = self.board.GetLayerName(layer_id)
            name = f"{fp.GetReference()} {layer}"
            expected = expected_silk.get(fp.GetLayer())
            if expected is not None and layer_id != expected:
                self.silkscreen.append(f"{name}: wrong side, expected {self.board.GetLayerName(expected)}")
            draw_rot = getattr(ref_item, "GetDrawRotation", None)
            raw_angle = draw_rot().AsDegrees() if draw_rot is not None else ref_item.GetTextAngleDegrees()
            angle = raw_angle % 360
            allowed = (0, 90) if layer_id == pcbnew.F_SilkS else (0, 270)
            if all(min(abs(angle - a), 360 - abs(angle - a)) > 0.5 for a in allowed):
                self.silkscreen.append(f"{name}: angle {angle:g}, allowed {allowed[0]} or {allowed[1]}")
            raw_stroke = ref_item.GetTextThickness() or getattr(ref_item, "GetEffectiveTextPenWidth", lambda: 0)()
            height, stroke = mm(ref_item.GetTextHeight()), mm(raw_stroke)
            if abs(height - height_mm) > 0.01 or abs(stroke - stroke_mm) > 0.01:
                self.silkscreen.append(
                    f"{name}: size/stroke {height:g}/{stroke:g} mm, expected {height_mm:g}/{stroke_mm:g}"
                )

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
        mask_exp = max(0, self.board.GetDesignSettings().m_SolderMaskExpansion)
        shape = pad.GetEffectiveShape(layer)
        for via in self.vias:
            reach = int(via.GetWidth(layer) / 2 + via_gap * 1e6)
            if shape.Collide(via.GetPosition(), reach):
                self.near.append(f"{name} {via.GetNetname()} via {xy(via.GetPosition())}")
            drill_r = int(via.GetDrillValue() / 2 + mask_exp)
            if shape.Collide(via.GetPosition(), drill_r):
                filled = getattr(via, "GetPrimaryDrillFilledFlag", lambda: False)()
                capped = getattr(via, "GetPrimaryDrillCappedFlag", lambda: False)()
                state = "filled/capped" if (filled or capped) else "unplugged"
                self.via_in_pad.append(f"{name} ({pad.GetNetname()}) <- {via.GetNetname()} via {xy(via.GetPosition())} [{state}]")

    def check_width_runs(self) -> None:
        pads_by_net: dict[str, list] = defaultdict(list)
        for fp in self.board.GetFootprints():
            for pad in fp.Pads():
                if pad.GetNetname():
                    pads_by_net[pad.GetNetname()].append((pad, f"{fp.GetReference()}.{pad.GetNumber()}"))
        tracks_by_net: dict[str, list] = defaultdict(list)
        vias_by_net: dict[str, set[tuple[int, int]]] = defaultdict(set)
        for track in self.tracks:
            if track.GetNetname():
                tracks_by_net[track.GetNetname()].append(track)
        for via in self.vias:
            if via.GetNetname():
                pos = via.GetPosition()
                vias_by_net[via.GetNetname()].add((pos.x, pos.y))

        for net, tracks in sorted(tracks_by_net.items()):
            viapos = vias_by_net[net]
            nodes: dict[tuple[tuple[int, int], object], list] = defaultdict(list)
            for tr in tracks:
                for end in (tr.GetStart(), tr.GetEnd()):
                    pt = (end.x, end.y)
                    key = (pt, "V") if pt in viapos else (pt, tr.GetLayer())
                    nodes[key].append(tr)
            for (pt, loc), segs in sorted(nodes.items()):
                ws = sorted({mm(t.GetWidth()) for t in segs})
                if len(ws) < 2:
                    continue
                vec = pcbnew.VECTOR2I(pt[0], pt[1])
                on_pad = any(
                    (loc == "V" or pad.IsOnLayer(loc)) and pad.HitTest(vec)
                    for pad, _ in pads_by_net[net]
                )
                if on_pad:
                    continue
                kind = "via" if loc == "V" else "mid-track"
                if len(segs) > 2:
                    kind += "/branch"
                self.width_changes.append(f"{net} {kind} ({mm(pt[0])}, {mm(pt[1])}): {ws} mm")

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

    def zones(self) -> dict[tuple[str, str], tuple[float, float, int]]:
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
        return {
            key: (round(sum(areas), 1), round(max(areas), 1), len(areas))
            for key, areas in pieces.items()
        }

    def outline(self) -> list[tuple]:
        edges = []
        for drawing in self.board.GetDrawings():
            if drawing.GetLayer() != pcbnew.Edge_Cuts:
                continue
            ends = sorted([xy(drawing.GetStart()), xy(drawing.GetEnd())])
            edges.append((drawing.GetShape(), ends[0], ends[1]))
        return sorted(edges)

    def thickness_mm(self) -> float:
        return mm(self.board.GetDesignSettings().GetBoardThickness())

    def part_specs(self) -> dict[str, tuple]:
        result = {}
        items = list(self.board.GetFootprints())
        counts = Counter(item.GetReference() for item in items)
        for item in items:
            ref = item.GetReference()
            key = f"{ref}#{item.m_Uuid.AsString()[:8]}" if counts[ref] > 1 else ref
            pads = tuple(sorted((p.GetNumber(), p.GetNetname()) for p in item.Pads() if p.IsOnCopperLayer()))
            result[key] = (
                item.GetValue(),
                item.GetFPIDAsString(),
                item.IsDNP(),
                item.IsExcludedFromBOM(),
                item.IsExcludedFromPosFiles(),
                pads,
            )
        return result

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
            "mid-run width changes": len(self.width_changes),
            "micro-slivers under 0.05 mm": len(self.slivers),
            "free-space fragments under 0.2 mm": len(self.fragments),
            "vias close to SMD pads": len(self.near),
            "vias with drill in SMD pad": len(self.via_in_pad),
            "silkscreen refdes issues": len(self.silkscreen),
            "pours total/max mm2, pieces": dict(sorted(self.zones().items())),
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
    parser.add_argument("--fixed", default=r"^(?:H|J)\d+$", help="regex for fixed mechanical/connector refs checked against baseline")
    parser.add_argument("--via-gap", type=float, default=0.2, help="via-to-SMD-pad edge gap to report, mm")
    parser.add_argument("--silk-height", type=float, default=0.6, help="expected RefDes text height, mm")
    parser.add_argument("--silk-stroke", type=float, default=0.1, help="expected RefDes text stroke, mm")
    parser.add_argument("--limit", type=int, default=40, help="rows per list")
    args = parser.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    ground = re.compile(args.ground)
    fixed_re = re.compile(args.fixed)
    silk = (args.silk_height, args.silk_stroke)
    new = Board(args.board, ground, args.via_gap, *silk)
    old = Board(args.baseline, ground, args.via_gap, *silk) if args.baseline else None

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
    listing("Micro-slivers under 0.05 mm", new.slivers, args.limit)
    listing("Free-space fragments under 0.2 mm", new.fragments, args.limit)
    listing("Pads or vias without a centred track end", new.uncentred, args.limit)
    listing("Mid-run / via width changes (away from a pad)", new.width_changes, args.limit)
    listing("SMD pads entered diagonally", sorted(set(new.diagonal)), args.limit)
    listing(f"Vias within {args.via_gap} mm of an SMD pad", new.near, args.limit)
    listing("Vias with drill touching/inside SMD pad (wicking/plug check)", sorted(set(new.via_in_pad)), args.limit)
    listing("Silkscreen refdes issues (side, angle, size/stroke)", new.silkscreen, args.limit)
    if not old:
        return 0

    was, now = old.footprints(), new.footprints()
    moved_fixed = [
        f"{ref}: {was.get(ref)[:3]} -> {now.get(ref)[:3]}"
        for ref in sorted(set(was) | set(now))
        if fixed_re.search(ref) and (was.get(ref)[:3] if ref in was else None) != (now.get(ref)[:3] if ref in now else None)
    ]
    old_specs, new_specs = old.part_specs(), new.part_specs()
    spec_diffs = [ref for ref in sorted(set(old_specs) | set(new_specs)) if old_specs.get(ref) != new_specs.get(ref)]
    old_z, new_z = old.zones(), new.zones()
    pour_splits = [
        f"{net}@{lay}: {old_z.get((net, lay), (0, 0, 0))[2]} -> {new_z[(net, lay)][2]} pieces"
        for (net, lay) in sorted(new_z)
        if ground.search(net) and new_z[(net, lay)][2] > old_z.get((net, lay), (0, 0, 0))[2]
    ]
    print("\nBaseline invariants:")
    print(f"  outline identical: {old.outline() == new.outline()} | thickness mm: {old.thickness_mm()} -> {new.thickness_mm()}")
    print(f"  fixed parts ({args.fixed}) moved: {len(moved_fixed)}" + (f" -> {', '.join(moved_fixed[:10])}" if moved_fixed else ""))
    print(f"  parts with changed value/footprint/DNP/BOM/POS/pad-nets: {len(spec_diffs)}" + (f" -> {', '.join(spec_diffs[:15])}" if spec_diffs else ""))
    print(f"  ground pour piece count increased: {len(pour_splits)}" + (f" -> {', '.join(pour_splits)}" if pour_splits else " (OK)"))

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
