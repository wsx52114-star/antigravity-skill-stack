#!/usr/bin/env python3
"""Measure exact same-layer copper-to-copper and exposed pad/via clearances on a KiCad 10 board. Read-only.

KiCad 10 zone-to-zone DRC is incomplete; this script measures actual copper geometry
(tracks, arcs, vias, non-NPTH pads, and saved zone fills) across all copper layers.
Refill and save zones first (`kicad-cli pcb drc --refill-zones --save-board` on a copy).

Run with KiCad's bundled Python (provides pcbnew):
  "C:/Program Files/KiCad/10.0/bin/python.exe" clearance_check.py Board.kicad_pcb \\
      --voltages voltages.json --min-dv 50 --target 0.50

Voltage JSON format (all fields optional; zero eval):
  {
    "default_v": 0,
    "domains": {"AC": [0, 311], "U": [0, 311]},
    "nets": {
      "/HV": 311,
      "/L1": {"domain": "AC"},
      "/N1": {"domain": "AC", "scale": -1, "offset": 311},
      "/U": {"domain": "U"},
      "Net-(U4-VB)": {"domain": "U", "offset": 15}
    },
    "states": [{"/HV": 311, "/VCC": 15}]
  }

With --baseline OLD.kicad_pcb, also report per net-pair/layer clearance regressions and
improvements; --max-regression MM fails on an all-copper decrease larger than MM (plus --tol).

Exit code 0: clean (or no --target / --max-regression given). 1: one or more pairs below --target or
regressed beyond --max-regression. 2: input error, or (with --target or --max-regression) a
voltage-file net missing from a board or an empty zone fill.
"""

from __future__ import annotations

import argparse
import ctypes
import json
import math
import os
import sys
from collections import OrderedDict
from pathlib import Path

try:
    import pcbnew
except ImportError as exc:
    raise SystemExit(
        f"error: {exc}; run with KiCad's bundled Python (e.g. C:/Program Files/KiCad/10.0/bin/python.exe)"
    )

try:
    import numpy as np
except ImportError:
    np = None  # type: ignore[assignment]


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

M = 1e6  # nm per mm


VOLTAGE_KEYS = {"default_v", "domains", "nets", "states"}


class VoltageModel:
    def __init__(self, data: dict):
        if not isinstance(data, dict):
            raise ValueError("voltage file root must be a JSON object")
        unknown_keys = sorted(set(data) - VOLTAGE_KEYS)
        if unknown_keys:
            raise ValueError(f"unknown top-level key(s) in voltage file: {', '.join(unknown_keys)}")
        self.default_v = float(data.get("default_v", 0.0))
        self.domains: dict[str, tuple[float, float]] = {}
        for dom, bounds in data.get("domains", {}).items():
            if not isinstance(bounds, list) or len(bounds) != 2:
                raise ValueError(f"domain '{dom}' must be [min_v, max_v]")
            self.domains[str(dom)] = (float(bounds[0]), float(bounds[1]))

        self.nets: dict[str, tuple[str | None, float, float, float, float]] = {}
        for net, spec in data.get("nets", {}).items():
            if isinstance(spec, (int, float)):
                v = float(spec)
                self.nets[net] = (None, 0.0, v, v, v)
            elif isinstance(spec, list) and len(spec) == 2:
                self.nets[net] = (f"__indep_{net}", 1.0, 0.0, float(spec[0]), float(spec[1]))
            elif isinstance(spec, dict):
                dom = spec.get("domain")
                scale = float(spec.get("scale", 1.0))
                offset = float(spec.get("offset", 0.0))
                if dom is None:
                    self.nets[net] = (None, 0.0, offset, offset, offset)
                else:
                    if dom not in self.domains:
                        raise ValueError(f"net '{net}' references unknown domain '{dom}'")
                    lo, hi = self.domains[dom]
                    self.nets[net] = (dom, scale, offset, lo, hi)
            else:
                raise ValueError(f"invalid voltage spec for net '{net}': {spec!r}")

        self.states: list[dict[str, float]] = []
        for state in data.get("states", []):
            if not isinstance(state, dict):
                raise ValueError("each entry in 'states' must be a {net: voltage} object")
            self.states.append({str(k): float(v) for k, v in state.items()})
        if not self.known_nets():
            raise ValueError("voltage file defines no nets or states")

    def known_nets(self) -> set[str]:
        found = set(self.nets.keys())
        for state in self.states:
            found.update(state.keys())
        return found

    def max_dv(self, net_a: str, net_b: str) -> float:
        if net_a == net_b:
            return 0.0
        dv = 0.0
        if self.nets or not self.states:
            da, sa, oa, loa, hia = self.nets.get(net_a, (None, 0.0, self.default_v, self.default_v, self.default_v))
            db, sb, ob, lob, hib = self.nets.get(net_b, (None, 0.0, self.default_v, self.default_v, self.default_v))
            if da is not None and da == db:
                for x in (loa, hia):
                    dv = max(dv, abs((sa * x + oa) - (sb * x + ob)))
            else:
                vals_a = (oa,) if da is None else (sa * loa + oa, sa * hia + oa)
                vals_b = (ob,) if db is None else (sb * lob + ob, sb * hib + ob)
                for va in vals_a:
                    for vb in vals_b:
                        dv = max(dv, abs(va - vb))
        for state in self.states:
            va = state.get(net_a, self.default_v)
            vb = state.get(net_b, self.default_v)
            dv = max(dv, abs(va - vb))
        return dv


def poly_loops(polyset) -> list[list[tuple[float, float]]]:
    loops: list[list[tuple[float, float]]] = []
    for i in range(polyset.OutlineCount()):
        outline = polyset.Outline(i)
        if outline.PointCount() >= 2:
            loops.append([(outline.CPoint(k).x / M, outline.CPoint(k).y / M) for k in range(outline.PointCount())])
        for h in range(polyset.HoleCount(i)):
            hole = polyset.Hole(i, h)
            if hole.PointCount() >= 2:
                loops.append([(hole.CPoint(k).x / M, hole.CPoint(k).y / M) for k in range(hole.PointCount())])
    return loops


def build_segments(loops: list[list[tuple[float, float]]]):
    if np is not None:
        chunks = []
        for loop in loops:
            arr = np.asarray(loop, dtype=float)
            if len(arr) >= 2:
                chunks.append(np.hstack([arr, np.roll(arr, -1, axis=0)]))
        if not chunks:
            return np.zeros((0, 4), dtype=float), None
        segs = np.vstack(chunks)
        bb = (
            float(np.minimum(segs[:, 0], segs[:, 2]).min()),
            float(np.minimum(segs[:, 1], segs[:, 3]).min()),
            float(np.maximum(segs[:, 0], segs[:, 2]).max()),
            float(np.maximum(segs[:, 1], segs[:, 3]).max()),
        )
        return segs, bb
    segs_list: list[tuple[float, float, float, float]] = []
    for loop in loops:
        n = len(loop)
        for i in range(n):
            x0, y0 = loop[i]
            x1, y1 = loop[(i + 1) % n]
            segs_list.append((x0, y0, x1, y1))
    if not segs_list:
        return [], None
    bb = (
        min(min(s[0], s[2]) for s in segs_list),
        min(min(s[1], s[3]) for s in segs_list),
        max(max(s[0], s[2]) for s in segs_list),
        max(max(s[1], s[3]) for s in segs_list),
    )
    return segs_list, bb


def _p2s_np(pts, segs):
    a = segs[:, :2]
    b = segs[:, 2:]
    d = b - a
    l2 = (d * d).sum(axis=1)
    l2 = np.where(l2 == 0.0, 1.0, l2)
    t = ((pts[:, None, :] - a[None, :, :]) * d[None, :, :]).sum(axis=2) / l2[None, :]
    t = np.clip(t, 0.0, 1.0)
    q = a[None, :, :] + t[..., None] * d[None, :, :]
    r = np.hypot(pts[:, None, 0] - q[..., 0], pts[:, None, 1] - q[..., 1])
    k = np.unravel_index(int(r.argmin()), r.shape)
    return float(r[k]), (float(pts[k[0], 0]), float(pts[k[0], 1])), (float(q[k[0], k[1], 0]), float(q[k[0], k[1], 1]))


def _p2s_py(pts, segs):
    best = (float("inf"), (0.0, 0.0), (0.0, 0.0))
    for px, py in pts:
        for ax, ay, bx, by in segs:
            dx, dy = bx - ax, by - ay
            l2 = dx * dx + dy * dy
            t = 0.0 if l2 == 0.0 else max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / l2))
            qx, qy = ax + t * dx, ay + t * dy
            d = math.hypot(px - qx, py - qy)
            if d < best[0]:
                best = (d, (px, py), (qx, qy))
    return best


def item_distance(a: dict, b: dict, lim: float):
    if a["poly"].Collide(b["poly"], 0):
        c_a = ((a["bb"][0] + a["bb"][2]) / 2, (a["bb"][1] + a["bb"][3]) / 2)
        c_b = ((b["bb"][0] + b["bb"][2]) / 2, (b["bb"][1] + b["bb"][3]) / 2)
        return 0.0, c_a, c_b

    if np is not None:
        sa, sb = a["seg"], b["seg"]
        bb = b["bb"]
        mask_a = (
            (np.minimum(sa[:, 0], sa[:, 2]) <= bb[2] + lim)
            & (np.maximum(sa[:, 0], sa[:, 2]) >= bb[0] - lim)
            & (np.minimum(sa[:, 1], sa[:, 3]) <= bb[3] + lim)
            & (np.maximum(sa[:, 1], sa[:, 3]) >= bb[1] - lim)
        )
        sa = sa[mask_a]
        if not len(sa):
            return None
        ba = (
            float(np.minimum(sa[:, 0], sa[:, 2]).min()),
            float(np.minimum(sa[:, 1], sa[:, 3]).min()),
            float(np.maximum(sa[:, 0], sa[:, 2]).max()),
            float(np.maximum(sa[:, 1], sa[:, 3]).max()),
        )
        mask_b = (
            (np.minimum(sb[:, 0], sb[:, 2]) <= ba[2] + lim)
            & (np.maximum(sb[:, 0], sb[:, 2]) >= ba[0] - lim)
            & (np.minimum(sb[:, 1], sb[:, 3]) <= ba[3] + lim)
            & (np.maximum(sb[:, 1], sb[:, 3]) >= ba[1] - lim)
        )
        sb = sb[mask_b]
        if not len(sb):
            return None
        r1 = _p2s_np(np.vstack([sa[:, :2], sa[:, 2:]]), sb)
        r2 = _p2s_np(np.vstack([sb[:, :2], sb[:, 2:]]), sa)
        return r1 if r1[0] <= r2[0] else (r2[0], r2[2], r2[1])

    bb = b["bb"]
    sa = [
        s
        for s in a["seg"]
        if min(s[0], s[2]) <= bb[2] + lim
        and max(s[0], s[2]) >= bb[0] - lim
        and min(s[1], s[3]) <= bb[3] + lim
        and max(s[1], s[3]) >= bb[1] - lim
    ]
    if not sa:
        return None
    ba = (
        min(min(s[0], s[2]) for s in sa),
        min(min(s[1], s[3]) for s in sa),
        max(max(s[0], s[2]) for s in sa),
        max(max(s[1], s[3]) for s in sa),
    )
    sb = [
        s
        for s in b["seg"]
        if min(s[0], s[2]) <= ba[2] + lim
        and max(s[0], s[2]) >= ba[0] - lim
        and min(s[1], s[3]) <= ba[3] + lim
        and max(s[1], s[3]) >= ba[1] - lim
    ]
    if not sb:
        return None
    pts_a = [(s[0], s[1]) for s in sa] + [(s[2], s[3]) for s in sa]
    pts_b = [(s[0], s[1]) for s in sb] + [(s[2], s[3]) for s in sb]
    r1 = _p2s_py(pts_a, sb)
    r2 = _p2s_py(pts_b, sa)
    return r1 if r1[0] <= r2[0] else (r2[0], r2[2], r2[1])


def collect_items(board, layer_ids: list[int]) -> tuple[list[dict], list[str]]:
    items: list[dict] = []
    unfilled_zones: list[str] = []
    err = pcbnew.ERROR_INSIDE

    for lid in layer_ids:
        lname = board.GetLayerName(lid)
        mask_layer = pcbnew.F_Mask if lid == pcbnew.F_Cu else pcbnew.B_Mask if lid == pcbnew.B_Cu else None

        for tr in board.GetTracks():
            if not tr.IsOnLayer(lid):
                continue
            ps = pcbnew.SHAPE_POLY_SET()
            tr.TransformShapeToPolygon(ps, lid, 0, 1000, err)
            segs, bb = build_segments(poly_loops(ps))
            if bb is None:
                continue
            is_via = tr.Type() == pcbnew.PCB_VIA_T
            kind = "via" if is_via else "track"
            exposed = (not tr.IsTented(lid)) if (is_via and mask_layer is not None) else False
            pos = tr.GetPosition()
            items.append(
                {
                    "layer": lname,
                    "net": tr.GetNetname(),
                    "kind": kind,
                    "name": f"{kind}({pos.x / M:.2f},{pos.y / M:.2f})",
                    "exposed": exposed,
                    "poly": ps,
                    "seg": segs,
                    "bb": bb,
                }
            )

        for fp in board.GetFootprints():
            ref = fp.GetReference()
            for pad in fp.Pads():
                if not pad.IsOnLayer(lid) or pad.GetAttribute() == pcbnew.PAD_ATTRIB_NPTH:
                    continue
                ps = pcbnew.SHAPE_POLY_SET()
                pad.TransformShapeToPolygon(ps, lid, 0, 1000, err)
                segs, bb = build_segments(poly_loops(ps))
                if bb is None:
                    continue
                net = pad.GetNetname() or f"(unconnected {ref}.{pad.GetNumber()})"
                exposed = pad.IsOnLayer(mask_layer) if mask_layer is not None else False
                items.append(
                    {
                        "layer": lname,
                        "net": net,
                        "kind": "pad",
                        "name": f"{ref}.{pad.GetNumber()}",
                        "exposed": exposed,
                        "poly": ps,
                        "seg": segs,
                        "bb": bb,
                    }
                )

        for zone in board.Zones():
            if zone.GetIsRuleArea() or not zone.IsOnLayer(lid):
                continue
            ps = zone.GetFilledPolysList(lid)
            if ps.OutlineCount() == 0:
                unfilled_zones.append(f"{zone.GetNetname() or '(no net)'}@{lname}")
                continue
            segs, bb = build_segments(poly_loops(ps))
            if bb is None:
                continue
            items.append(
                {
                    "layer": lname,
                    "net": zone.GetNetname(),
                    "kind": "zone",
                    "name": f"zone {zone.GetNetname() or '(no net)'}",
                    "exposed": False,
                    "poly": ps,
                    "seg": segs,
                    "bb": bb,
                }
            )

    return items, unfilled_zones


def analyze_board(
    board_path: Path,
    layer_filter: str | None,
    vmodel: VoltageModel | None,
    min_dv: float,
    search_lim: float,
    fail_closed: bool,
) -> dict:
    """Closest copper per (net pair, layer) within search_lim, for all copper and for exposed copper.

    With fail_closed, pairs are not measured when voltage-file nets or zone fills are missing.
    Raises ValueError for unknown --layers names.
    """
    board = pcbnew.LoadBoard(str(board_path))
    all_copper = list(board.GetEnabledLayers().CuStack())
    if layer_filter:
        want = {name.strip() for name in layer_filter.split(",") if name.strip()}
        layer_ids = [lid for lid in all_copper if board.GetLayerName(lid) in want]
        unknown_layers = want - {board.GetLayerName(lid) for lid in layer_ids}
        if unknown_layers:
            raise ValueError(f"unknown copper layer(s): {', '.join(sorted(unknown_layers))}")
    else:
        layer_ids = all_copper

    missing: list[str] = []
    if vmodel is not None:
        board_net_names = {str(n) for n in board.GetNetsByName().keys()}
        missing = sorted(n for n in vmodel.known_nets() if n not in board_net_names)

    items, unfilled_zones = collect_items(board, layer_ids)
    info = {
        "board": board,
        "layer_names": [board.GetLayerName(lid) for lid in layer_ids],
        "items": items,
        "unfilled_zones": unfilled_zones,
        "missing": missing,
        "best_all": OrderedDict(),
        "best_exp": OrderedDict(),
        "evaluated_pairs": 0,
    }
    if fail_closed and (missing or unfilled_zones):
        return info

    by_layer: dict[str, list[dict]] = {}
    for item in items:
        by_layer.setdefault(item["layer"], []).append(item)

    dv_cache: dict[tuple[str, str], float] = {}

    def pair_dv(na: str, nb: str) -> float:
        if vmodel is None:
            return 0.0
        key = (na, nb) if na <= nb else (nb, na)
        if key not in dv_cache:
            dv_cache[key] = vmodel.max_dv(na, nb)
        return dv_cache[key]

    results = []
    for lname, group in by_layer.items():
        n = len(group)
        for i in range(n):
            a = group[i]
            ba = a["bb"]
            for j in range(i + 1, n):
                b = group[j]
                if a["net"] == b["net"] and not a["net"].startswith("(unconnected"):
                    continue
                if vmodel is not None and pair_dv(a["net"], b["net"]) < min_dv:
                    continue
                info["evaluated_pairs"] += 1
                bb = b["bb"]
                if (
                    ba[0] > bb[2] + search_lim
                    or bb[0] > ba[2] + search_lim
                    or ba[1] > bb[3] + search_lim
                    or bb[1] > ba[3] + search_lim
                ):
                    continue
                hit = item_distance(a, b, search_lim)
                if hit is not None and hit[0] < search_lim:
                    results.append((hit[0], lname, pair_dv(a["net"], b["net"]), a, b, hit[1], hit[2]))

    results.sort(key=lambda r: r[0])

    for row in results:
        _, lname, _, a, b, _, _ = row
        key = (tuple(sorted((a["net"], b["net"]))), lname)
        info["best_all"].setdefault(key, row)
        if a["exposed"] and b["exposed"]:
            info["best_exp"].setdefault(key, row)
    return info


def compare_pairs(old: dict, new: dict, report_below: float, search_lim: float, tol: float) -> tuple[list, list]:
    """Split pair minimums into (regressions, improvements) as (delta, old mm | None, new mm | None, row).

    None means no copper of that pair lies within search_lim; delta then uses search_lim as a lower bound.
    """
    worse, better = [], []
    for key, row in new.items():
        if key in old:
            delta = row[0] - old[key][0]
            if delta < -tol:
                worse.append((delta, old[key][0], row[0], row))
            elif delta > tol:
                better.append((delta, old[key][0], row[0], row))
        elif row[0] < report_below:
            worse.append((row[0] - search_lim, None, row[0], row))
    for key, row in old.items():
        if key not in new and row[0] < report_below:
            better.append((search_lim - row[0], row[0], None, row))
    worse.sort(key=lambda change: change[0])
    better.sort(key=lambda change: -change[0])
    return worse, better


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("board", type=Path, help="path to .kicad_pcb (zones read as saved)")
    parser.add_argument("--voltages", type=Path, help="JSON file describing net voltages / domains / states")
    parser.add_argument("--min-dv", type=float, default=50.0, help="minimum peak voltage difference to check (V)")
    parser.add_argument("--target", type=float, help="minimum required clearance in mm (exit 1 if any pair is below)")
    parser.add_argument("--tol", type=float, default=0.001, help="polygonization tolerance in mm for --target check (default: 0.001)")
    parser.add_argument("--report-below", type=float, help="print pairs closer than this mm (default: max(target, 1.0))")
    parser.add_argument("--exposed-below", type=float, default=1.5, help="print exposed pad/via pairs closer than this mm")
    parser.add_argument("--layers", help="comma-separated copper layer names (default: all board copper layers)")
    parser.add_argument("--limit", type=int, default=40, help="maximum rows to print per section")
    parser.add_argument("--baseline", type=Path, help="earlier revision: report clearance regressions and improvements")
    parser.add_argument("--max-regression", type=float, help="largest allowed all-copper clearance decrease in mm (needs --baseline)")
    args = parser.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")

    if not args.board.is_file():
        print(f"error: board not found: {args.board}", file=sys.stderr)
        return 2
    if args.baseline is not None and not args.baseline.is_file():
        print(f"error: baseline not found: {args.baseline}", file=sys.stderr)
        return 2
    if args.max_regression is not None and args.baseline is None:
        print("error: --max-regression needs --baseline", file=sys.stderr)
        return 2

    vmodel: VoltageModel | None = None
    if args.voltages:
        if not args.voltages.is_file():
            print(f"error: voltages file not found: {args.voltages}", file=sys.stderr)
            return 2
        try:
            vmodel = VoltageModel(json.loads(args.voltages.read_text(encoding="utf-8-sig")))
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            print(f"error: invalid voltages JSON: {exc}", file=sys.stderr)
            return 2

    report_below = args.report_below if args.report_below is not None else max(args.target or 0.0, 1.0)
    search_lim = max(report_below, args.exposed_below, args.target or 0.0)
    gated = args.target is not None or args.max_regression is not None

    reports: dict[str, dict] = {}
    for label, path in (("", args.board), ("baseline: ", args.baseline)):
        if path is None:
            continue
        try:
            info = analyze_board(path, args.layers, vmodel, args.min_dv, search_lim, gated)
        except ValueError as exc:
            print(f"error: {label}{exc}", file=sys.stderr)
            return 2
        missing, unfilled_zones = info["missing"], info["unfilled_zones"]
        if missing and not gated:
            print(f"WARN: {label}voltage file net(s) not found on board: {', '.join(missing)}")
        if gated and (missing or unfilled_zones):
            if missing:
                print(
                    f"error: {label}voltage file net(s) not found on board: {', '.join(missing)} "
                    "(fix the net names in the voltages JSON)",
                    file=sys.stderr,
                )
            if unfilled_zones:
                print(
                    f"error: {label}empty zone fill(s): {', '.join(unfilled_zones)} (refill & save zones, then rerun)",
                    file=sys.stderr,
                )
            return 2
        if unfilled_zones:
            print(
                f"WARN: {label}empty zone fill(s) found (refill & save zones before trusting zone clearances): "
                + ", ".join(unfilled_zones[:10])
                + (" ..." if len(unfilled_zones) > 10 else "")
            )
        reports[label] = info

    new, old = reports[""], reports.get("baseline: ")
    best_all, best_exp = new["best_all"], new["best_exp"]
    layer_names = ", ".join(new["layer_names"])
    items = new["items"]
    mode_desc = f"dV >= {args.min_dv:g} V" if vmodel else "all net pairs"
    print(f"board: {args.board.name} | layers: {layer_names} | copper items: {len(items)} | filter: {mode_desc}")

    def fmt(row) -> str:
        dist_mm, lname, dv, a, b, pa, pb = row
        flag = " FAIL" if (args.target is not None and dist_mm < args.target - args.tol) else ""
        dv_str = f" {dv:.0f}V" if vmodel else ""
        return (
            f"  {dist_mm:6.3f} mm {lname:5s}{dv_str} "
            f"{a['net']} [{a['name']}] <-> {b['net']} [{b['name']}] "
            f"at ({pa[0]:.2f},{pa[1]:.2f})-({pb[0]:.2f},{pb[1]:.2f}){flag}"
        )

    shown_all = [r for r in best_all.values() if r[0] < report_below]
    print(f"\nAll-copper pair minimums < {report_below:g} mm ({len(shown_all)}):")
    for row in shown_all[: args.limit]:
        print(fmt(row))
    if len(shown_all) > args.limit:
        print(f"  ... {len(shown_all) - args.limit} more")

    shown_exp = [r for r in best_exp.values() if r[0] < args.exposed_below]
    print(f"\nExposed copper (pad/untented via) pair minimums < {args.exposed_below:g} mm ({len(shown_exp)}):")
    for row in shown_exp[: args.limit]:
        print(fmt(row))
    if len(shown_exp) > args.limit:
        print(f"  ... {len(shown_exp) - args.limit} more")

    def fmt_change(change) -> str:
        delta, was, now, row = change
        _, lname, dv, a, b, pa, pb = row
        floor = f">={search_lim:g}"
        was_str = floor if was is None else f"{was:.3f}"
        now_str = floor if now is None else f"{now:.3f}"
        bound = "<=" if was is None else ">=" if now is None else ""
        dv_str = f" {dv:.0f}V" if vmodel else ""
        return (
            f"  {was_str} -> {now_str} ({bound}{delta:+.3f}) mm {lname}{dv_str} "
            f"{a['net']} [{a['name']}] <-> {b['net']} [{b['name']}] "
            f"at ({pa[0]:.2f},{pa[1]:.2f})-({pb[0]:.2f},{pb[1]:.2f})"
        )

    def print_changes(title: str, changes: list) -> None:
        print(f"\n{title} ({len(changes)}):")
        for change in changes[: args.limit]:
            print(fmt_change(change))
        if len(changes) > args.limit:
            print(f"  ... {len(changes) - args.limit} more")

    worse: list = []
    if old is not None:
        worse, better = compare_pairs(old["best_all"], best_all, report_below, search_lim, args.tol)
        print_changes("Clearance regressions vs baseline", worse)
        print_changes("Clearance improvements vs baseline", better)
        exposed_worse, _ = compare_pairs(old["best_exp"], best_exp, args.exposed_below, search_lim, args.tol)
        if exposed_worse:
            print_changes("Exposed copper regressions vs baseline", exposed_worse)

    if not gated:
        return 0
    if vmodel is not None and args.min_dv > 0 and new["evaluated_pairs"] == 0:
        print(
            f"error: no copper pairs met --min-dv {args.min_dv:g} V (check voltage map and board nets)",
            file=sys.stderr,
        )
        return 2
    status = 0
    if args.target is not None:
        failures = [r for r in best_all.values() if r[0] < args.target - args.tol]
        if failures:
            print(f"\nFAIL: {len(failures)} net-pair/layer combination(s) below target {args.target:g} mm (tol {args.tol:g} mm)")
            status = 1
        else:
            print(f"\nOK: 0 net-pair/layer combinations below target {args.target:g} mm (tol {args.tol:g} mm)")
    if args.max_regression is not None:
        exceeded = [change for change in worse if -change[0] > args.max_regression + args.tol]
        if exceeded:
            print(
                f"\nFAIL: {len(exceeded)} regression(s) exceeded --max-regression {args.max_regression:g} mm "
                f"(tol {args.tol:g} mm)"
            )
            status = 1
        else:
            print(f"\nOK: 0 regressions exceeded --max-regression {args.max_regression:g} mm (tol {args.tol:g} mm)")
    return status


if __name__ == "__main__":
    sys.exit(main())
