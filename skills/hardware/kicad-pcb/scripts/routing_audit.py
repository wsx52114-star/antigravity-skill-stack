#!/usr/bin/env python3
"""Audit KiCad 10 routing hygiene and, with --baseline, report GUI-edit patterns. Read-only.

Checks track ends on every net (ground and power included), corner angles, short segments and
SMD pad exits. Zone fills are read as saved; refill and save first
(`kicad-cli pcb drc --refill-zones --save-board` on a copy).

Run with the Python bundled with KiCad (it provides pcbnew), for example:
  "C:/Program Files/KiCad/10.0/bin/python.exe" routing_audit.py Board.kicad_pcb --baseline Old.kicad_pcb --strict

Exit code 0: report produced (with --strict: no hard defect). 1: --strict and a hard defect exists.
2: input error.
"""

from __future__ import annotations

import argparse
import ctypes
import json
import math
import os
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

try:
    import pcbnew
except ImportError as error:
    raise SystemExit(f"error: {error}; run with KiCad's bundled Python (e.g. C:/Program Files/KiCad/10.0/bin/python.exe)")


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

TOL = 2_000  # nm: endpoint and coordinate tolerance
MICRO_MM = 0.05
FRAGMENT_MM = 0.20
VIA_MOVE_MM = 5.0  # a same-net removed/added via pair this close counts as moved
ZONE_AREA_MM2 = 0.005

HARD = (
    "dangling_ends",
    "zone_only_ends",
    "off_center_pad_ends",
    "free_space_90",
    "inside_pad_90",
    "acute_free_space",
    "overlapping_segments",
    "micro_slivers",
    "free_space_fragments",
)
ADVISORY = ("acute_at_pad_via", "pad_via_align", "chamfers_45")
DIFFED = HARD + ("acute_at_pad_via",)


def mm(value: float) -> float:
    return round(value / 1e6, 3)


def xy(point) -> list[float]:
    return [mm(point.x), mm(point.y)]


def dist(a, b) -> float:
    return math.hypot(a.x - b.x, a.y - b.y)


def segment_distance(p, a, b) -> float:
    dx, dy = b.x - a.x, b.y - a.y
    length2 = dx * dx + dy * dy
    t = 0.0 if length2 == 0 else max(0.0, min(1.0, ((p.x - a.x) * dx + (p.y - a.y) * dy) / length2))
    return math.hypot(p.x - a.x - t * dx, p.y - a.y - t * dy)


def direction_deg(start, end) -> float:
    return math.degrees(math.atan2(end.y - start.y, end.x - start.x)) % 180


def bend_angle(vertex, a, b) -> float:
    """Angle between the rays vertex->a and vertex->b, 0..180 degrees."""
    ax, ay, bx, by = a.x - vertex.x, a.y - vertex.y, b.x - vertex.x, b.y - vertex.y
    return math.degrees(math.atan2(abs(ax * by - ay * bx), ax * bx + ay * by))


def is_orthogonal_axis(angle: float) -> bool:
    return min(angle % 90, 90 - angle % 90) <= 1


def point_in_loop(p, loop) -> bool:
    inside = False
    count = loop.PointCount()
    for k in range(count):
        a, b = loop.CPoint(k), loop.CPoint((k + 1) % count)
        if (a.y > p.y) != (b.y > p.y) and p.x < a.x + (p.y - a.y) * (b.x - a.x) / (b.y - a.y):
            inside = not inside
    return inside


def fill_contains(fill, p) -> bool:
    contains = getattr(fill, "Contains", None)
    if contains is not None:
        return bool(contains(p))
    for i in range(fill.OutlineCount()):
        if point_in_loop(p, fill.Outline(i)):
            if not any(point_in_loop(p, fill.Hole(i, h)) for h in range(fill.HoleCount(i))):
                return True
    return False


def loop_area(loop) -> float:
    area = getattr(loop, "Area", None)
    if area is not None:
        return abs(area())
    count = loop.PointCount()
    points = [loop.CPoint(k) for k in range(count)]
    return abs(sum(points[k].x * points[(k + 1) % count].y - points[(k + 1) % count].x * points[k].y for k in range(count))) / 2


class Segment:
    def __init__(self, board, track):
        self.net = track.GetNetname()
        self.layer = track.GetLayer()
        self.layer_name = board.GetLayerName(self.layer)
        self.start, self.end = track.GetStart(), track.GetEnd()
        self.width = track.GetWidth()
        self.arc = track.Type() == getattr(pcbnew, "PCB_ARC_T", None)
        self.mid = track.GetMid() if self.arc else None
        self.length = track.GetLength() if self.arc else dist(self.start, self.end)

    def item(self) -> dict:
        return {
            "net": self.net,
            "layer": self.layer_name,
            "start": xy(self.start),
            "end": xy(self.end),
            "length_mm": round(self.length / 1e6, 4),
        }


class Node:
    """Track ends of one net and layer that meet within TOL."""

    def __init__(self, point):
        self.point = point
        self.ends: list[tuple[Segment, object, object]] = []  # (segment, this end, far end)
        self.arcs = 0

    def straight(self) -> list:
        return [end for end in self.ends if not end[0].arc]


class Copper:
    """Index of a loaded board's copper, shared by the hygiene checks."""

    def __init__(self, board):
        self.board = board
        items = list(board.GetTracks())
        via_type = pcbnew.PCB_VIA_T
        self.vias = [t for t in items if t.Type() == via_type]
        self.segments = [Segment(board, t) for t in items if t.Type() != via_type]
        self.by_layer: dict[tuple, list[Segment]] = defaultdict(list)
        self.buckets: dict[tuple, list[Node]] = defaultdict(list)
        self.nodes: list[tuple[tuple, Node]] = []
        for seg in self.segments:
            key = (seg.net, seg.layer)
            self.by_layer[key].append(seg)
            if dist(seg.start, seg.end) <= TOL and not seg.arc:
                continue  # zero-length dust must not anchor or bend anything
            for here, far in ((seg.start, seg.end), (seg.end, seg.start)):
                node = self.node(key, here, create=True)
                node.ends.append((seg, here, far))
                node.arcs += seg.arc
        self.net_vias: dict[str, list] = defaultdict(list)
        for via in self.vias:
            self.net_vias[via.GetNetname()].append(via)
        self.net_pads: dict[str, list] = defaultdict(list)
        npth = getattr(pcbnew, "PAD_ATTRIB_NPTH", None)
        for footprint in board.GetFootprints():
            for pad in footprint.Pads():
                if pad.GetNetname() and (npth is None or pad.GetAttribute() != npth):
                    self.net_pads[pad.GetNetname()].append((f"{footprint.GetReference()}.{pad.GetNumber()}", pad))

    def node(self, key, point, create: bool = False) -> Node | None:
        bx, by = point.x // TOL, point.y // TOL
        for i in (bx - 1, bx, bx + 1):
            for j in (by - 1, by, by + 1):
                for node in self.buckets.get((key, i, j), ()):
                    if dist(node.point, point) <= TOL:
                        return node
        if not create:
            return None
        node = Node(point)
        self.buckets[key, bx, by].append(node)
        self.nodes.append((key, node))
        return node

    def pads_on(self, net: str, layer) -> list:
        return [pad for _, pad in self.net_pads.get(net, ()) if layer in pad.GetLayerSet().CuStack()]

    def vias_on(self, net: str, layer) -> list:
        return [via for via in self.net_vias.get(net, ()) if layer in via.GetLayerSet().CuStack()]

    def on_via(self, net, layer, p) -> bool:
        return any(dist(p, via.GetPosition()) <= TOL for via in self.vias_on(net, layer))

    def on_pad_center(self, net, layer, p) -> bool:
        return any(dist(p, pad.GetPosition()) <= TOL for pad in self.pads_on(net, layer))

    def in_pad(self, net, layer, p) -> bool:
        return any(pad.HitTest(p) for pad in self.pads_on(net, layer))

    def inside_one_pad_or_via(self, seg: Segment) -> bool:
        if any(pad.HitTest(seg.start) and pad.HitTest(seg.end) for pad in self.pads_on(seg.net, seg.layer)):
            return True
        for via in self.vias_on(seg.net, seg.layer):
            reach = via.GetWidth(seg.layer) / 2 + TOL
            if dist(seg.start, via.GetPosition()) <= reach and dist(seg.end, via.GetPosition()) <= reach:
                return True
        return False

    def is_chamfer(self, seg: Segment) -> bool:
        """A 45-degree cut joining one horizontal and one vertical run with two 135-degree bends."""
        if abs(direction_deg(seg.start, seg.end) % 90 - 45) > 1:
            return False
        neighbour_axes = []
        for here, far in ((seg.start, seg.end), (seg.end, seg.start)):
            node = self.node((seg.net, seg.layer), here)
            if node is None or node.arcs or len(node.ends) != 2:
                return False
            other = [end for end in node.ends if end[0] is not seg]
            if len(other) != 1:
                return False
            _, other_here, other_far = other[0]
            axis = direction_deg(other_here, other_far)
            if not is_orthogonal_axis(axis) or not 134 <= bend_angle(here, far, other_far) <= 136:
                return False
            neighbour_axes.append(round(axis / 90) % 2)
        return neighbour_axes[0] != neighbour_axes[1]

    def short_segments(self, micro_mm: float = MICRO_MM, fragment_mm: float = FRAGMENT_MM) -> dict[str, list[dict]]:
        found: dict[str, list[dict]] = {
            name: [] for name in ("micro_slivers", "pad_via_align", "chamfers_45", "free_space_fragments")
        }
        for seg in self.segments:
            length = seg.length / 1e6
            if length < micro_mm:
                category = "micro_slivers"
            elif seg.arc or length >= fragment_mm:
                continue
            elif self.inside_one_pad_or_via(seg):
                category = "pad_via_align"
            elif self.is_chamfer(seg):
                category = "chamfers_45"
            else:
                category = "free_space_fragments"
            found[category].append(seg.item())
        return found

    def in_zone_fill(self, net, layer, p) -> bool:
        for zone in self.board.Zones():
            if zone.GetIsRuleArea() or zone.GetNetname() != net or layer not in zone.GetLayerSet().CuStack():
                continue
            fill = zone.GetFilledPolysList(layer)
            if fill.OutlineCount() and fill_contains(fill, p):
                return True
        return False

    def _hits_other_segment(self, net, layer, p, excluded: set[Segment]) -> bool:
        return any(
            other not in excluded
            and not other.arc
            and dist(other.start, other.end) > TOL
            and segment_distance(p, other.start, other.end) <= TOL
            for other in self.by_layer[net, layer]
        )

    def track_ends(self) -> dict[str, list[dict]]:
        found: dict[str, list[dict]] = {name: [] for name in ("dangling_ends", "zone_only_ends", "off_center_pad_ends")}
        for (net, layer), node in self.nodes:
            if len(node.ends) != 1:
                continue
            seg, p, _ = node.ends[0]
            if self.on_via(net, layer, p) or self.on_pad_center(net, layer, p):
                continue
            if self._hits_other_segment(net, layer, p, {seg}):
                continue  # T-junction
            if self.in_pad(net, layer, p):
                category = "off_center_pad_ends"
            elif net and self.in_zone_fill(net, layer, p):
                category = "zone_only_ends"
            else:
                category = "dangling_ends"
            found[category].append({"net": net, "layer": seg.layer_name, "at": xy(p)})
        return found

    def corners(self) -> dict[str, list[dict]]:
        found: dict[str, list[dict]] = {
            name: []
            for name in ("free_space_90", "inside_pad_90", "acute_free_space", "overlapping_segments", "acute_at_pad_via")
        }
        for (net, layer), node in self.nodes:
            ends = node.straight()
            if len(ends) < 2:
                continue
            p = node.point
            angles = [bend_angle(a[1], a[2], b[2]) for i, a in enumerate(ends) for b in ends[i + 1 :]]
            overlapping = [ang for ang in angles if ang <= 1.0]
            acute_angles = [ang for ang in angles if 1.0 < ang < 89.0]
            right = len(ends) == 2 and not node.arcs and 89.0 <= angles[0] <= 91.0
            if not (overlapping or acute_angles or right):
                continue
            on_via, in_pad = self.on_via(net, layer, p), self.in_pad(net, layer, p)
            layer_name = ends[0][0].layer_name
            if overlapping:
                found["overlapping_segments"].append(
                    {"net": net, "layer": layer_name, "at": xy(p), "angle_deg": round(min(overlapping), 1)}
                )
            if acute_angles:
                found["acute_at_pad_via" if on_via or in_pad else "acute_free_space"].append(
                    {"net": net, "layer": layer_name, "at": xy(p), "angle_deg": round(min(acute_angles), 1)}
                )
            elif not overlapping and right:
                if on_via or self.on_pad_center(net, layer, p):
                    continue
                if not in_pad:
                    if self._hits_other_segment(net, layer, p, {ends[0][0], ends[1][0]}):
                        continue  # T-junction / intersection with another track segment
                    found["free_space_90"].append(
                        {"net": net, "layer": layer_name, "at": xy(p), "angle_deg": round(angles[0], 1)}
                    )
                else:
                    found["inside_pad_90"].append(
                        {"net": net, "layer": layer_name, "at": xy(p), "angle_deg": round(angles[0], 1)}
                    )
        return found

    def pad_exits(self) -> dict[tuple[str, str], Counter]:
        exits: dict[tuple[str, str], Counter] = defaultdict(Counter)
        for net, pads in self.net_pads.items():
            for name, pad in pads:
                if pad.GetAttribute() != pcbnew.PAD_ATTRIB_SMD:
                    continue
                for layer in pad.GetLayerSet().CuStack():
                    for seg in self.by_layer.get((net, layer), ()):
                        if seg.arc or pad.HitTest(seg.start) == pad.HitTest(seg.end):
                            continue
                        relative = (direction_deg(seg.start, seg.end) + pad.GetOrientationDegrees()) % 90
                        exits[name, net]["axial" if min(relative, 90 - relative) < 1 else "diagonal"] += 1
        return exits

    def zones(self) -> dict[tuple[str, str, str], tuple[float, int]]:
        areas: dict[tuple[str, str, str], list[float]] = defaultdict(list)
        for zone in self.board.Zones():
            if zone.GetIsRuleArea():
                continue
            name = getattr(zone, "GetZoneName", lambda: "")()
            for layer in zone.GetLayerSet().CuStack():
                fill = zone.GetFilledPolysList(layer)
                for i in range(fill.OutlineCount()):
                    area = loop_area(fill.Outline(i))
                    area -= sum(loop_area(fill.Hole(i, h)) for h in range(fill.HoleCount(i)))
                    areas[name, zone.GetNetname(), self.board.GetLayerName(layer)].append(area / 1e12)
        return {key: (sum(values), len(values)) for key, values in areas.items()}

    def signatures(self) -> dict[str, Counter]:
        nets: dict[str, Counter] = defaultdict(Counter)
        for seg in self.segments:
            ends = tuple(sorted((tuple(xy(seg.start)), tuple(xy(seg.end)))))
            mid = tuple(xy(seg.mid)) if seg.arc else None
            nets[seg.net]["track", seg.layer_name, ends, mid, mm(seg.width)] += 1
        for via in self.vias:
            layers = tuple(via.GetLayerSet().CuStack())
            drill = getattr(via, "GetDrillValue", lambda: 0)()
            nets[via.GetNetname()]["via", tuple(xy(via.GetPosition())), layers, mm(via.GetWidth(layers[0])), mm(drill)] += 1
        return nets


class Audit:
    def __init__(self, path: str, ground: re.Pattern[str], micro_mm: float, fragment_mm: float):
        self.copper = Copper(pcbnew.LoadBoard(path))
        found = {**self.copper.track_ends(), **self.copper.corners(), **self.copper.short_segments(micro_mm, fragment_mm)}
        self.findings: dict[str, list[dict]] = {}
        for category in HARD + ADVISORY:
            for item in found[category]:
                item["ground"] = bool(ground.search(item["net"]))
            self.findings[category] = sorted(found[category], key=item_key)
        self.exits = self.copper.pad_exits()
        self.length_mm = sum(seg.length for seg in self.copper.segments) / 1e6
        self.hard_count = sum(len(self.findings[category]) for category in HARD)

    def summary(self) -> dict:
        return {
            "segments": len(self.copper.segments),
            "arcs": sum(seg.arc for seg in self.copper.segments),
            "vias": len(self.copper.vias),
            "track_length_mm": round(self.length_mm, 3),
            "smd_exits_axial": sum(count["axial"] for count in self.exits.values()),
            "smd_exits_diagonal": sum(count["diagonal"] for count in self.exits.values()),
            "counts": {category: len(items) for category, items in self.findings.items()},
        }


def item_key(item: dict) -> tuple:
    if "at" in item:
        points = (tuple(item["at"]),)
    else:
        points = tuple(sorted((tuple(item["start"]), tuple(item["end"]))))
    return (item["net"], item["layer"], points)


def via_diff(old: Copper, new: Copper) -> tuple[list[dict], list[dict], list[dict]]:
    def positions(copper):
        return Counter((via.GetNetname(), tuple(xy(via.GetPosition()))) for via in copper.vias)

    before, after = positions(old), positions(new)
    removed = sorted((before - after).elements())
    added = sorted((after - before).elements())
    candidates = sorted(
        (math.dist(a[1], b[1]), i, j)
        for i, a in enumerate(removed)
        for j, b in enumerate(added)
        if a[0] == b[0] and math.dist(a[1], b[1]) <= VIA_MOVE_MM
    )
    used_old: set[int] = set()
    used_new: set[int] = set()
    moved = []
    for shift, i, j in candidates:
        if i in used_old or j in used_new:
            continue
        used_old.add(i)
        used_new.add(j)
        moved.append({"net": removed[i][0], "from": list(removed[i][1]), "to": list(added[j][1]), "shift_mm": round(shift, 3)})

    def rest(rows, used):
        return [{"net": net, "at": list(at)} for k, (net, at) in enumerate(rows) if k not in used]

    return rest(added, used_new), rest(removed, used_old), moved


def baseline_diff(old: Audit, new: Audit) -> dict:
    before, after = old.copper.signatures(), new.copper.signatures()
    changed = sorted(net for net in set(before) | set(after) if before.get(net) != after.get(net))
    vias_added, vias_removed, vias_moved = via_diff(old.copper, new.copper)

    improved, regressed = [], []
    for key in sorted(set(old.exits) | set(new.exits)):
        was, now = old.exits.get(key, Counter()), new.exits.get(key, Counter())
        row = {
            "pad": key[0],
            "net": key[1],
            "before": {"axial": was["axial"], "diagonal": was["diagonal"]},
            "after": {"axial": now["axial"], "diagonal": now["diagonal"]},
        }
        if now["diagonal"] > was["diagonal"]:
            regressed.append(row)
        elif now["diagonal"] < was["diagonal"] and sum(now.values()):
            improved.append(row)

    hygiene = {}
    for category in DIFFED:
        was = Counter(item_key(item) for item in old.findings[category])
        now = Counter(item_key(item) for item in new.findings[category])

        def pick(items, extra):
            left = Counter(extra)
            chosen = []
            for item in items:
                if left[item_key(item)] > 0:
                    left[item_key(item)] -= 1
                    chosen.append(item)
            return chosen

        hygiene[category] = {
            "before": len(old.findings[category]),
            "after": len(new.findings[category]),
            "resolved": pick(old.findings[category], was - now),
            "added": pick(new.findings[category], now - was),
        }

    old_zones, new_zones = old.copper.zones(), new.copper.zones()
    zone_deltas = []
    for key in sorted(set(old_zones) | set(new_zones)):
        (area_was, pieces_was), (area_now, pieces_now) = old_zones.get(key, (0.0, 0)), new_zones.get(key, (0.0, 0))
        if abs(area_now - area_was) >= ZONE_AREA_MM2 or pieces_was != pieces_now:
            zone_deltas.append(
                {
                    "zone_name": key[0],
                    "net": key[1],
                    "layer": key[2],
                    "area_mm2_before": round(area_was, 3),
                    "area_mm2_after": round(area_now, 3),
                    "delta_mm2": round(area_now - area_was, 3),
                    "pieces_before": pieces_was,
                    "pieces_after": pieces_now,
                }
            )

    return {
        "changed_nets": len(changed),
        "changed_net_names": changed,
        "segment_count_delta": len(new.copper.segments) - len(old.copper.segments),
        "track_length_delta_mm": round(new.length_mm - old.length_mm, 3),
        "vias_added": vias_added,
        "vias_removed": vias_removed,
        "vias_moved": vias_moved,
        "pad_exits_improved": improved,
        "pad_exits_regressed": regressed,
        "hygiene": hygiene,
        "zone_area_deltas": zone_deltas,
    }


def describe(item: dict) -> str:
    where = f"{item['net'] or '(no net)'} {item['layer']}"
    if "at" in item:
        angle = f" {item['angle_deg']:g} deg" if "angle_deg" in item else ""
        return f"{where} ({item['at'][0]}, {item['at'][1]}){angle}"
    return f"{where} {tuple(item['start'])}->{tuple(item['end'])} {item['length_mm']:g} mm"


def listing(title: str, rows: list[str], limit: int) -> None:
    if rows:
        print(f"\n{title} ({len(rows)})")
        for row in rows[:limit]:
            print(f"  {row}")
        if len(rows) > limit:
            print(f"  ... {len(rows) - limit} more")


def print_text(audit: Audit, diff: dict | None, limit: int) -> None:
    summary = audit.summary()
    print(
        f"segments: {summary['segments']} (arcs {summary['arcs']}) | vias: {summary['vias']} "
        f"| track length mm: {summary['track_length_mm']}"
    )
    print(f"SMD pad exits axial / diagonal: {summary['smd_exits_axial']} / {summary['smd_exits_diagonal']}")
    for category, items in audit.findings.items():
        print(f"{category}: {len(items)}{' (advisory)' if category in ADVISORY else ''}")
    for category, items in audit.findings.items():
        listing(category, [describe(item) for item in items], limit)
    if diff is not None:
        print("\nBaseline diff:")
        print(
            f"  changed nets: {diff['changed_nets']} | segments: {diff['segment_count_delta']:+d} "
            f"| track length mm: {diff['track_length_delta_mm']:+.3f}"
        )
        print(
            f"  vias added: {len(diff['vias_added'])} | removed: {len(diff['vias_removed'])} "
            f"| moved: {len(diff['vias_moved'])}"
        )
        for title, key in (("Vias added", "vias_added"), ("Vias removed", "vias_removed")):
            listing(title, [f"{via['net']} {tuple(via['at'])}" for via in diff[key]], limit)
        listing(
            "Vias moved",
            [f"{v['net']} {tuple(v['from'])} -> {tuple(v['to'])} ({v['shift_mm']:g} mm)" for v in diff["vias_moved"]],
            limit,
        )
        for title, key in (("Pad exits improved", "pad_exits_improved"), ("Pad exits regressed", "pad_exits_regressed")):
            listing(
                title,
                [
                    f"{row['pad']} {row['net']}: diagonal {row['before']['diagonal']} -> {row['after']['diagonal']}, "
                    f"axial {row['before']['axial']} -> {row['after']['axial']}"
                    for row in diff[key]
                ],
                limit,
            )
        for category, delta in diff["hygiene"].items():
            print(f"  {category}: {delta['before']} -> {delta['after']}")
        for category, delta in diff["hygiene"].items():
            listing(f"Resolved {category}", [describe(item) for item in delta["resolved"]], limit)
            listing(f"Added {category}", [describe(item) for item in delta["added"]], limit)
        listing(
            "Zone area deltas",
            [
                f"{z['zone_name'] or '(unnamed)'} {z['net'] or '(no net)'} {z['layer']}: "
                f"{z['area_mm2_before']} -> {z['area_mm2_after']} mm2, pieces {z['pieces_before']} -> {z['pieces_after']}"
                for z in diff["zone_area_deltas"]
            ],
            limit,
        )
    verdict = "OK" if audit.hard_count == 0 else "FAIL"
    print(f"\n{verdict}: {audit.hard_count} hard defect(s)")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("board", type=Path, help="path to .kicad_pcb (zones read as saved)")
    parser.add_argument("--baseline", type=Path, help="earlier revision to diff routing patterns against")
    parser.add_argument("--ground", default=r"(?:^|/)(GND|AGND|DGND|PGND)", help="regex naming the ground nets")
    parser.add_argument("--micro-mm", type=float, default=MICRO_MM, help="segments shorter than this are snap slivers")
    parser.add_argument("--fragment-mm", type=float, default=FRAGMENT_MM, help="free-space segments shorter than this are fragments")
    parser.add_argument("--strict", action="store_true", help="exit 1 if any hard defect exists")
    parser.add_argument("--format", choices=("text", "json"), default="text")
    parser.add_argument("--limit", type=int, default=40, help="rows per list (text format)")
    args = parser.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")

    for label, path in (("board", args.board), ("baseline", args.baseline)):
        if path is not None and not path.is_file():
            print(f"error: {label} not found: {path}", file=sys.stderr)
            return 2

    ground = re.compile(args.ground)
    audit = Audit(str(args.board), ground, args.micro_mm, args.fragment_mm)
    diff = None
    if args.baseline:
        diff = baseline_diff(Audit(str(args.baseline), ground, args.micro_mm, args.fragment_mm), audit)

    if args.format == "json":
        report = {
            "summary": audit.summary(),
            "findings": audit.findings,
            "hard_defect_count": audit.hard_count,
            "passed": audit.hard_count == 0,
        }
        if diff is not None:
            report["baseline_diff"] = diff
        print(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        print_text(audit, diff, args.limit)
    return 1 if args.strict and audit.hard_count else 0


if __name__ == "__main__":
    sys.exit(main())
