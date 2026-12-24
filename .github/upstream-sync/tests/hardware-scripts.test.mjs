import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

const repoRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..", "..", "..");
const hardware = path.join(repoRoot, "skills", "hardware");
const pcbScripts = path.join(hardware, "kicad-pcb", "scripts");
const releaseScripts = path.join(hardware, "kicad-release", "scripts");
const schematicScripts = path.join(hardware, "kicad-schematic", "scripts");
const python = process.env.PYTHON ?? (process.platform === "win32" ? "python" : "python3");

function run(args, pythonPath) {
  const env = { ...process.env, PYTHONDONTWRITEBYTECODE: "1", PYTHONUTF8: "1" };
  if (pythonPath) env.PYTHONPATH = pythonPath.join(path.delimiter);
  const result = spawnSync(python, args, { encoding: "utf8", env });
  if (result.error) {
    throw new Error(`Cannot start Python (${python}): ${result.error.message}. Install Python 3.10+ or set PYTHON to its executable path.`);
  }
  return result;
}

function snippet(code, pythonPath) {
  const result = run(["-c", code], pythonPath);
  assert.equal(result.status, 0, result.stderr);
}

function inTemp(body) {
  const root = mkdtempSync(path.join(tmpdir(), "hardware-scripts-"));
  const file = (name, content) => {
    const target = path.join(root, name);
    writeFileSync(target, typeof content === "string" ? content : JSON.stringify(content));
    return target;
  };
  try {
    body(root, file);
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
}

// Stub pcbnew: the "board" file is JSON describing what LoadBoard returns.
const CLEARANCE_STUB = `
import json
F_Cu, B_Cu, F_Mask, B_Mask = 0, 2, 1, 3
ERROR_INSIDE, PCB_VIA_T, PAD_ATTRIB_NPTH = 0, 9, 3

class P:
    def __init__(self, x, y): self.x, self.y = x, y

class Outline:
    def __init__(self, pts): self.pts = pts
    def PointCount(self): return len(self.pts)
    def CPoint(self, k): return P(*self.pts[k])

class SHAPE_POLY_SET:
    def __init__(self): self.pts = []
    def OutlineCount(self): return 1 if self.pts else 0
    def Outline(self, i): return Outline(self.pts)
    def HoleCount(self, i): return 0
    def Collide(self, other, gap): return False

class Track:
    def __init__(self, net, y): self.net, self.y = net, y
    def IsOnLayer(self, lid): return lid == F_Cu
    def Type(self): return 0
    def GetNetname(self): return self.net
    def GetPosition(self): return P(0, int(self.y * 1e6))
    def TransformShapeToPolygon(self, ps, *args):
        lo, hi = int(self.y * 1e6), int((self.y + 0.2) * 1e6)
        ps.pts = [(0, lo), (1000000, lo), (1000000, hi), (0, hi)]

class Zone:
    def __init__(self, net): self.net = net
    def GetIsRuleArea(self): return False
    def IsOnLayer(self, lid): return lid == F_Cu
    def GetNetname(self): return self.net
    def GetFilledPolysList(self, lid): return SHAPE_POLY_SET()

class Layers:
    def CuStack(self): return [F_Cu]

class Board:
    def __init__(self, data): self.data = data
    def GetEnabledLayers(self): return Layers()
    def GetLayerName(self, lid): return "F.Cu"
    def GetNetsByName(self): return {t[0]: None for t in self.data["tracks"]}
    def GetTracks(self): return [Track(*t) for t in self.data["tracks"]]
    def GetFootprints(self): return []
    def Zones(self): return [Zone(n) for n in self.data.get("zones", [])]

def LoadBoard(path):
    with open(path, encoding="utf-8") as handle:
        return Board(json.load(handle))
`;

test("clearance_check VoltageModel covers domains, independent ranges and states", () => inTemp((root, file) => {
  file("pcbnew.py", CLEARANCE_STUB);
  snippet(`
from clearance_check import VoltageModel
m = VoltageModel({"domains": {"AC": [0, 311]}, "nets": {
    "/L": {"domain": "AC"}, "/N": {"domain": "AC", "scale": -1, "offset": 311},
    "/A": [0, 10], "/B": [0, 10]}, "states": [{"/X": 40}]})
assert m.max_dv("/L", "/N") == 311
assert m.max_dv("/A", "/B") == 10
assert m.max_dv("/X", "/Y") == 40
assert {"/L", "/N", "/A", "/B", "/X"} == m.known_nets()
try:
    VoltageModel({"nets": {"/L": {"domain": "nope"}}})
except ValueError as exc:
    assert "unknown domain" in str(exc)
else:
    raise AssertionError("unknown domain accepted")
for bad, word in (({"net": {"/HV": 311}}, "unknown top-level"), ({}, "no nets or states")):
    try:
        VoltageModel(bad)
    except ValueError as exc:
        assert word in str(exc), exc
    else:
        raise AssertionError(bad)
`, [root, pcbScripts]);
}));

test("clearance_check --target fails closed and keeps the no-target warning", () => inTemp((root, file) => {
  file("pcbnew.py", CLEARANCE_STUB);
  const volts = file("v.json", { nets: { "/HV": 311, "/GONE": 5 } });
  const known = file("k.json", { nets: { "/HV": 311 } });
  const near = file("near.kicad_pcb", { tracks: [["/HV", 0], ["/GND", 0.3]] });
  const far = file("far.kicad_pcb", { tracks: [["/HV", 0], ["/GND", 5]] });
  const unfilled = file("z.kicad_pcb", { tracks: [["/HV", 0], ["/GND", 5]], zones: ["/GND"] });
  const check = (...args) => run([path.join(pcbScripts, "clearance_check.py"), ...args], [root]);

  let result = check(far, "--voltages", volts, "--target", "0.5");
  assert.equal(result.status, 2, result.stderr);
  assert.match(result.stderr, /not found on board: \/GONE/);
  assert.doesNotMatch(result.stdout, /OK:/);

  result = check(unfilled, "--target", "0.5");
  assert.equal(result.status, 2, result.stderr);
  assert.match(result.stderr, /empty zone fill\(s\): \/GND@F\.Cu/);
  assert.doesNotMatch(result.stdout, /OK:/);

  result = check(unfilled, "--voltages", volts, "--target", "0.5");
  assert.equal(result.status, 2, result.stderr);
  assert.match(result.stderr, /\/GONE[\s\S]*empty zone fill/);

  const lowV = file("low.json", { nets: { "/HV": 12 } });
  result = check(far, "--voltages", lowV, "--min-dv", "50", "--target", "0.5");
  assert.equal(result.status, 2, result.stderr);
  assert.match(result.stderr, /no copper pairs met --min-dv/);

  result = check(near, "--voltages", known, "--target", "0.5");
  assert.equal(result.status, 1, result.stderr);
  assert.match(result.stdout, /FAIL:/);

  result = check(far, "--voltages", known, "--target", "0.5");
  assert.equal(result.status, 0, result.stderr);
  assert.match(result.stdout, /OK:/);

  result = check(unfilled, "--voltages", volts);
  assert.equal(result.status, 0, result.stderr);
  assert.match(result.stdout, /WARN: voltage file net\(s\) not found/);
  assert.match(result.stdout, /WARN: empty zone fill/);
}));

test("clearance_check --baseline reports changes and gates --max-regression", () => inTemp((root, file) => {
  file("pcbnew.py", CLEARANCE_STUB);
  const volts = file("v.json", `\ufeff${JSON.stringify({ nets: { "/HV": 311 } })}`);
  const wide = file("wide.kicad_pcb", { tracks: [["/HV", 0], ["/GND", 0.7]] });
  const near = file("near.kicad_pcb", { tracks: [["/HV", 0], ["/GND", 0.5]] });
  const far = file("far.kicad_pcb", { tracks: [["/HV", 0], ["/GND", 5]] });
  const unfilled = file("z.kicad_pcb", { tracks: [["/HV", 0], ["/GND", 5]], zones: ["/GND"] });
  const check = (board, baseline, ...args) => run(
    [path.join(pcbScripts, "clearance_check.py"), board, "--voltages", volts, "--baseline", baseline, ...args],
    [root],
  );
  const expect = (status, result) => {
    assert.equal(result.status, status, result.stdout + result.stderr);
    return result.stdout;
  };

  let output = expect(0, check(near, wide));
  assert.match(output, /Clearance regressions vs baseline \(1\):\s+0\.500 -> 0\.300 \(-0\.200\) mm F\.Cu 311V/);
  assert.match(output, /Clearance improvements vs baseline \(0\):/);

  output = expect(0, check(wide, near, "--max-regression", "0"));
  assert.match(output, /Clearance improvements vs baseline \(1\):\s+0\.300 -> 0\.500 \(\+0\.200\)/);
  assert.match(output, /OK: 0 regressions exceeded --max-regression 0 mm/);

  assert.match(expect(1, check(near, wide, "--max-regression", "0")), /FAIL: 1 regression\(s\) exceeded --max-regression/);
  expect(0, check(near, wide, "--max-regression", "0.25"));
  assert.match(expect(1, check(near, far, "--max-regression", "0")), />=1\.5 -> 0\.300 \(<=-1\.200\)/);
  assert.match(expect(0, check(far, near)), /0\.300 -> >=1\.5 \(>=\+1\.200\)/);

  expect(2, check(near, path.join(root, "gone.kicad_pcb")));
  const result = check(near, unfilled, "--max-regression", "0");
  expect(2, result);
  assert.match(result.stderr, /baseline: empty zone fill/);
}));

// Stub pcbnew for single-layer routing boards; coordinates and sizes in mm.
const ROUTING_STUB = `
import json, math
F_Cu, B_Cu, F_SilkS, B_SilkS, Edge_Cuts = 0, 2, 5, 7, 25
PCB_VIA_T, PCB_ARC_T, PAD_ATTRIB_SMD, PAD_ATTRIB_NPTH = 9, 8, 1, 3
VECTOR2I = tuple

def nm(v): return round(v * 1e6)

class P:
    def __init__(self, x, y): self.x, self.y = x, y

class Shape:
    def Collide(self, other, gap): return False

class LayerSet:
    def CuStack(self): return [F_Cu]

class Item:
    def GetNetname(self): return self.net
    def GetNetCode(self): return self.net
    def GetLayer(self): return F_Cu
    def GetLayerSet(self): return LayerSet()
    def IsOnLayer(self, lid): return lid == F_Cu
    def GetEffectiveShape(self, layer): return Shape()

class Track(Item):
    def __init__(self, net, x1, y1, x2, y2):
        self.net, self.a, self.b = net, P(nm(x1), nm(y1)), P(nm(x2), nm(y2))
    def Type(self): return 0
    def GetStart(self): return self.a
    def GetEnd(self): return self.b
    def GetWidth(self): return nm(0.25)
    def GetLength(self): return math.hypot(self.a.x - self.b.x, self.a.y - self.b.y)

class Via(Item):
    def __init__(self, net, x, y): self.net, self.p = net, P(nm(x), nm(y))
    def Type(self): return PCB_VIA_T
    def GetPosition(self): return self.p
    def GetWidth(self, layer): return nm(0.6)
    def GetDrillValue(self): return nm(0.3)

class Pad(Item):
    def __init__(self, net, x, y): self.net, self.p = net, P(nm(x), nm(y))
    def GetNumber(self): return "1"
    def GetPosition(self): return self.p
    def HitTest(self, p): return abs(p.x - self.p.x) <= nm(0.5) and abs(p.y - self.p.y) <= nm(0.5)
    def GetAttribute(self): return PAD_ATTRIB_SMD
    def GetOrientationDegrees(self): return 0

class Footprint:
    def __init__(self, ref, *pad): self.ref, self.pad = ref, Pad(*pad)
    def GetReference(self): return self.ref
    def Pads(self): return [self.pad]
    def Reference(self): return None

class Outline:
    def __init__(self, pts): self.pts = [P(nm(x), nm(y)) for x, y in pts]
    def PointCount(self): return len(self.pts)
    def CPoint(self, k): return self.pts[k]

class Fill:
    def __init__(self, pts): self.pts = pts
    def OutlineCount(self): return 1
    def Outline(self, i): return Outline(self.pts)
    def HoleCount(self, i): return 0

class Zone:
    def __init__(self, net, pts): self.net, self.pts = net, pts
    def GetIsRuleArea(self): return False
    def GetNetname(self): return self.net
    def GetZoneName(self): return "pour"
    def GetLayerSet(self): return LayerSet()
    def GetFilledPolysList(self, lid): return Fill(self.pts)

class Settings:
    m_SolderMaskExpansion = 0

class Board:
    def __init__(self, data): self.data = data
    def GetTracks(self):
        return [Track(*t) for t in self.data.get("tracks", [])] + [Via(*v) for v in self.data.get("vias", [])]
    def GetFootprints(self): return [Footprint(*f) for f in self.data.get("pads", [])]
    def Zones(self): return [Zone(*z) for z in self.data.get("zones", [])]
    def GetLayerName(self, lid): return "F.Cu"
    def GetNetsByName(self): return {}
    def GetDesignSettings(self): return Settings()

def LoadBoard(path):
    with open(path, encoding="utf-8") as handle:
        return Board(json.load(handle))
`;

// Inside-pad alignment bend, clean 45-degree chamfer and a 0.04 mm snap sliver.
const SHORT_OK = {
  pads: [["U8", "/ALIGN", 0, 70], ["R8", "/ALIGN", 5, 70.1], ["U9", "/CHAMFER", 0, 80], ["R9", "/CHAMFER", 3.1, 83],
         ["U7", "/MICRO", 0, 60], ["R7", "/MICRO", 3.04, 60]],
  tracks: [["/ALIGN", 0, 70, 4.8, 70], ["/ALIGN", 4.8, 70, 4.9, 70.1], ["/ALIGN", 4.9, 70.1, 5, 70.1],
           ["/CHAMFER", 0, 80, 3, 80], ["/CHAMFER", 3, 80, 3.1, 80.1], ["/CHAMFER", 3.1, 80.1, 3.1, 83],
           ["/MICRO", 0, 60, 3, 60], ["/MICRO", 3, 60, 3.04, 60]],
};
// A short jog between two parallel runs is a free-space fragment.
const JOG = {
  pads: [["U10", "/JOG", 0, 90], ["R10", "/JOG", 3, 90.1]],
  tracks: [["/JOG", 0, 90, 1.5, 90], ["/JOG", 1.5, 90, 1.6, 90.1], ["/JOG", 1.6, 90.1, 3, 90.1]],
};
const merge = (...boards) => ({
  pads: boards.flatMap((board) => board.pads ?? []),
  tracks: boards.flatMap((board) => board.tracks ?? []),
  zones: boards.flatMap((board) => board.zones ?? []),
});

test("routing_audit classifies ends, corners and short segments and gates --strict", () => inTemp((root, file) => {
  file("pcbnew.py", ROUTING_STUB);
  const defects = {
    pads: [["U1", "/DANGLE", 0, 0], ["U2", "GND", 0, 10], ["U3", "/OFF", 0, 20], ["R3", "/OFF", 5, 20],
           ["U4", "/RIGHT", 0, 30], ["R4", "/RIGHT", 3, 33], ["U5", "/HOOK", 0, 40], ["R5", "/HOOK", 5, 40.3],
           ["U6", "/ACUTE", 0, 50], ["R6", "/ACUTE", 0, 52], ["U11", "/OVLP", 0, 100], ["R11", "/OVLP", 3, 100]],
    tracks: [["/DANGLE", 0, 0, 3, 0], ["GND", 0, 10, 3, 10], ["/OFF", 0, 20, 4.7, 20],
             ["/RIGHT", 0, 30, 3, 30], ["/RIGHT", 3, 30, 3, 33], ["/HOOK", 0, 40, 5, 40], ["/HOOK", 5, 40, 5, 40.3],
             ["/ACUTE", 0, 50, 3, 50], ["/ACUTE", 3, 50, 0, 52],
             ["/OVLP", 0, 100, 3, 100], ["/OVLP", 0, 100, 1.5, 100]],
    zones: [["GND", [[2, 9], [5, 9], [5, 11], [2, 11]]]],
  };
  const audit = (board, ...args) => run(
    [path.join(pcbScripts, "routing_audit.py"), file("b.kicad_pcb", board), ...args],
    [root],
  );

  let result = audit(merge(defects, SHORT_OK, JOG), "--format", "json", "--strict");
  assert.equal(result.status, 1, result.stderr);
  const report = JSON.parse(result.stdout);
  assert.deepEqual(report.summary.counts, {
    dangling_ends: 1, zone_only_ends: 1, off_center_pad_ends: 1, free_space_90: 1, inside_pad_90: 1,
    acute_free_space: 1, overlapping_segments: 1, micro_slivers: 1, free_space_fragments: 1,
    acute_at_pad_via: 0, pad_via_align: 2, chamfers_45: 1,
  });
  assert.equal(report.hard_defect_count, 9);
  assert.equal(report.passed, false);
  assert.equal(report.findings.zone_only_ends[0].ground, true);
  assert.equal(report.findings.overlapping_segments[0].net, "/OVLP");
  assert.equal(report.findings.free_space_fragments[0].net, "/JOG");

  result = audit(merge(defects));
  assert.equal(result.status, 0, result.stderr);
  assert.match(result.stdout, /FAIL: 7 hard defect\(s\)/);

  // T-junctions (unsplit or 3-way split) and via-centre ends are anchored; duplicate overlaps fail --strict.
  result = audit({
    pads: [["U1", "/T", 0, 0], ["R1", "/T", 6, 0], ["U2", "/X", 0, 10], ["R2", "/X", 6, 10], ["R3", "/X", 3, 12]],
    tracks: [["/T", 0, 0, 6, 0], ["/T", 3, 0, 3, 2],
             ["/X", 0, 10, 3, 10], ["/X", 3, 10, 6, 10], ["/X", 3, 10, 3, 12]],
    vias: [["/T", 3, 2]],
  }, "--strict");
  assert.equal(result.status, 0, result.stdout + result.stderr);
  assert.match(result.stdout, /OK: 0 hard defect\(s\)/);
  assert.equal(audit(SHORT_OK, "--strict", "--micro-mm", "0.01", "--fragment-mm", "0.03").status, 0);
}));

test("routing_audit --baseline reports resolved and added defects, exits, vias and zones", () => inTemp((root, file) => {
  file("pcbnew.py", ROUTING_STUB);
  const pads = [["U1", "/A", 0, 0], ["R1", "/A", 3, 1], ["U2", "/B", 0, 10], ["U3", "/C", 0, 20]];
  const old = file("old.kicad_pcb", {
    pads,
    tracks: [["/A", 0, 0, 1, 1], ["/A", 1, 1, 3, 1], ["/B", 0, 10, 2, 10]],
    vias: [["/V", 10, 10]],
    zones: [["GND", [[0, 30], [2, 30], [2, 32], [0, 32]]]],
  });
  const next = file("new.kicad_pcb", {
    pads,
    tracks: [["/A", 0, 0, 1, 0], ["/A", 1, 0, 2, 1], ["/A", 2, 1, 3, 1], ["/C", 0, 20, 2, 20]],
    vias: [["/V", 11, 10]],
    zones: [["GND", [[0, 30], [3, 30], [3, 32], [0, 32]]]],
  });
  const audit = (...args) => run(
    [path.join(pcbScripts, "routing_audit.py"), next, "--baseline", old, ...args],
    [root],
  );

  const result = audit("--format", "json");
  assert.equal(result.status, 0, result.stderr);
  const diff = JSON.parse(result.stdout).baseline_diff;
  assert.equal(diff.changed_nets, 4);
  assert.equal(diff.segment_count_delta, 1);
  assert.deepEqual(diff.hygiene.dangling_ends.resolved.map((item) => item.net), ["/B"]);
  assert.deepEqual(diff.hygiene.dangling_ends.added.map((item) => item.net), ["/C"]);
  assert.deepEqual(diff.pad_exits_improved.map((row) => row.pad), ["U1.1"]);
  assert.deepEqual(diff.pad_exits_regressed, []);
  assert.deepEqual(diff.vias_moved, [{ net: "/V", from: [10, 10], to: [11, 10], shift_mm: 1 }]);
  assert.deepEqual([diff.vias_added, diff.vias_removed], [[], []]);
  assert.equal(diff.zone_area_deltas[0].delta_mm2, 2);

  const text = audit();
  assert.equal(text.status, 0, text.stderr);
  assert.match(text.stdout, /Pad exits improved \(1\)/);
  assert.match(text.stdout, /Resolved dangling_ends \(1\)/);
}));

test("board_report ignores pad alignment bends and chamfers but flags slivers and jogs", () => inTemp((root, file) => {
  file("pcbnew.py", ROUTING_STUB);
  const report = (board) => {
    const result = run([path.join(pcbScripts, "board_report.py"), file("b.kicad_pcb", board)], [root]);
    assert.equal(result.status, 0, result.stderr);
    return result.stdout;
  };

  const clean = report(SHORT_OK);
  assert.match(clean, /micro-slivers under 0\.05 mm: 1/);
  assert.match(clean, /free-space fragments under 0\.2 mm: 0/);
  assert.match(report(JOG), /Free-space fragments under 0\.2 mm \(1\)\s+\/JOG F\.Cu/);
}));

test("check_dru parsing helpers and wildcard net matching", () => {
  snippet(`
from check_dru import *
assert strip_comments('a # gone\\n"#kept"') == 'a \\n"#kept"'
assert parse_sexp('(version 1) (rule "a#b")') == [["version", "1"], ["rule", "a#b"]]
for bad, word in (("(a))", "unmatched"), ("((a)", "unclosed")):
    try:
        parse_sexp(bad)
    except ValueError as exc:
        assert word in str(exc)
    else:
        raise AssertionError(bad)
pcb = '(net 1 "/HV") (net "/L1") (segment)'
assert board_nets(pcb) == {"/HV", "/L1"}
assert board_has_copper(pcb) and not board_has_copper("(kicad_pcb)")
edge_line = '(gr_line (start 100 50) (end 200 80) (stroke (width 0.1) (type solid)) (layer "Edge.Cuts"))'
edge_poly = '(gr_poly (pts (xy 90 60) (xy 110 60)) (stroke (width 0.1)) (layer "Edge.Cuts"))'
edge_circle = '(gr_circle (center 50 50) (end 80 50) (stroke (width 0.1)) (layer "Edge.Cuts"))'
non_edge = '(gr_line (start 1 2) (end 3 4) (stroke (width 0.1)) (layer "F.Silkscreen"))'
assert probe_origin(non_edge + edge_line + edge_poly) == (80.0, 40.0)
assert probe_origin(edge_circle) == (10.0, 10.0)
assert probe_origin('\\t(footprint "R"\\n\\t\\t(at 30 40)\\n\\t)\\n') == (20.0, 30.0)
assert probe_origin("(kicad_pcb)") == (10.0, 10.0)
ok, rules = extract_dru_info(parse_sexp('(version 1)(rule r (constraint clearance)(condition "x"))'))
assert ok and rules == [{"name": "r", "constraints": ["clearance"], "conditions": ["x"]}]
assert referenced_nets("A.NetName == '/HV' && B.NetName != '/L*'") == {"/HV", "/L*"}
known = {"/HV", "/L1", "/D[0]"}
assert missing_referenced_nets({"/HV", "/l*", "/L?", "/D[*"}, known) == []
assert missing_referenced_nets({"/hv", "/Z*", "/L??"}, known) == ["/L??", "/Z*", "/hv"]
out = inject_probe_tracks("(kicad_pcb\\r\\n)\\r\\n", "/HV", "/L1", (1.0, 2.0))
assert out.count("(segment") == 2 and "\\n" not in out.replace("\\r\\n", "")
assert board_nets(out) == {"/HV", "/L1"}
`, [releaseScripts]);
});

test("check_dru CLI rejects a BOM and malformed S-expressions", () => inTemp((root, file) => {
  const board = file("b.kicad_pcb", '(kicad_pcb (net 1 "/HV1") (segment))');
  const check = (dru) => run([path.join(releaseScripts, "check_dru.py"), board, "--dru", dru, "--cli", process.execPath]);
  const rules = [
    "(version 1)",
    `(rule z (constraint clearance (min 1mm)) (condition "A.Type == 'Zone' && A.NetName == '/hv*'"))`,
    `(rule t (constraint clearance (min 1mm)) (condition "A.NetName == '/HV?'"))`,
  ].join("\n");

  // A BOM skips the KiCad runs, so static checks are testable without KiCad.
  let result = check(file("bom.kicad_dru", `\ufeff${rules}`));
  assert.equal(result.status, 1, result.stderr);
  assert.match(result.stdout, /UTF-8 BOM/);
  assert.doesNotMatch(result.stdout, /unknown board net|Zone-only/);

  result = check(file("bad.kicad_dru", "(version 1) (rule x"));
  assert.equal(result.status, 1, result.stderr);
  assert.match(result.stdout, /S-expression error/);
}));

test("apply_routes edits, preserves newlines and rejects unsafe changes", () => inTemp((root, file) => {
  snippet(`
from apply_routes import apply, ChangeError
seg = '\\t(segment\\n\\t\\t(start 10 20)\\n\\t\\t(end 12 20)\\n\\t\\t(width 0.5)\\n\\t\\t(layer "B.Cu")\\n\\t\\t(net "/5V")\\n\\t\\t(uuid "%s")\\n\\t)\\n'
head = '(kicad_pcb\\n\\t(layers\\n\\t\\t(0 "F.Cu" signal)\\n\\t\\t(2 "B.Cu" signal)\\n\\t)\\n'
board = head + seg % "a" + ")\\n"
remove = {"net": "/5V", "layer": "B.Cu", "from": [10, 20], "to": [12, 20]}
track = {"net": "/5V", "layer": "F.Cu", "width": 0.5, "points": [[1, 1], [2, 2]]}
for raw in (board, board.replace("\\n", "\\r\\n")):
    out, removed, added = apply(raw, {"remove_tracks": [remove], "tracks": [track]})
    assert (removed, added) == (1, 1) and "(start 10 20)" not in out and "(start 1 1)" in out
    if "\\r\\n" in raw:
        assert "\\n" not in out.replace("\\r\\n", "")
    else:
        assert "\\r" not in out
odd = {"tracks": [dict(track, points=[[0, 0], [2, 1]])]}
assert apply(board, odd, any_angle=True)[2] == 1
for raw, changes, word in (
    (board, odd, "0/45/90"),
    (head + seg % "a" + seg % "b" + ")\\n", {"remove_tracks": [remove]}, "matched 2"),
    (board, {"tracks": [dict(track, net="/NOPE")]}, "not on this board"),
):
    try:
        apply(raw, changes)
    except ChangeError as exc:
        assert word in str(exc), exc
    else:
        raise AssertionError(word)
`, [pcbScripts]);
  const existing = file("out.kicad_pcb", "keep");
  const result = run([path.join(pcbScripts, "apply_routes.py"), file("in.kicad_pcb", ""), file("c.json", {}), existing]);
  assert.equal(result.status, 1);
  assert.match(result.stderr, /exists/);
  assert.equal(readFileSync(existing, "utf8"), "keep");
}));

test("netlist_diff compare reports part and net differences", () => {
  snippet(`
from netlist_diff import compare
part = {"value": "1k", "footprint": "R_0402", "mpn": "", "dnp": False, "excluded from BOM": False, "excluded from POS": False}
base = ({"R1": part, "R2": part}, {"/A": frozenset({"R1.1"}), "/B": frozenset({"R2.1"})})
assert compare(base, base) == []
changed = dict(part, value="2k", footprint="R_0603", dnp=True)
changed["excluded from BOM"] = changed["excluded from POS"] = True
text = "\\n".join(compare(base, ({"R1": changed, "R3": part}, {"/A": frozenset({"R1.2"}), "/C": frozenset({"R3.1"})})))
for expected in ("- part R2", "+ part R3", "R1 value", "R1 footprint", "R1 dnp", "R1 excluded from BOM",
                 "R1 excluded from POS", "net /A: -R1.1 +R1.2", "net /B (net gone)", "net /C (new net)"):
    assert expected in text, expected
`, [schematicScripts]);
});

test("audit_reports gates errors, truncation, exclusions and bad input", () => inTemp((root, file) => {
  const erc = (violations) => ({ sheets: [{ violations }], ignored_checks: [{ key: "lib_symbol_issues" }] });
  const drc = (extra = {}) => ({ violations: [], unconnected_items: [], schematic_parity: [], ...extra });
  const audit = (ercData, drcData, ...args) => run([
    path.join(releaseScripts, "audit_reports.py"),
    "--erc", file("erc.json", ercData), "--drc", file("drc.json", drcData), ...args,
  ]);
  const expect = (status, ercData, drcData) => {
    const result = audit(ercData, drcData);
    assert.equal(result.status, status, result.stdout + result.stderr);
  };

  expect(0, erc([]), drc());
  expect(1, erc([{ severity: "error" }]), drc());
  expect(1, erc([{}]), drc());
  expect(1, erc([]), drc({ violations: [{ severity: "error" }] }));
  expect(1, erc([]), drc({ unconnected_items: [{}] }));
  expect(1, erc([]), drc({ unconnected_items: [{ severity: "warning" }] }));
  expect(1, erc([]), drc({ schematic_parity: [{ severity: "error" }] }));
  expect(1, erc([]), drc({ schematic_parity: [{ severity: "warning", type: "net_conflict" }] }));
  expect(1, erc(Array(499).fill({ severity: "warning", type: "t" })), drc());
  expect(1, erc([]), drc({ violations: Array(499).fill({ severity: "warning", type: "t" }) }));
  expect(1, erc([]), drc({ unconnected_items: Array(499).fill({ severity: "warning" }) }));
  expect(1, erc([]), drc({ schematic_parity: Array(499).fill({ severity: "warning" }) }));

  const excluded = [{ severity: "error", excluded: true }, { severity: "exclusion" }, { severity: "ignore" }];
  const result = audit(erc(excluded), drc({ violations: excluded, unconnected_items: excluded }), "--format", "json");
  assert.equal(result.status, 0, result.stderr);
  const summary = JSON.parse(result.stdout);
  assert.equal(summary.erc_errors + summary.drc_errors + summary.unconnected, 0);
  assert.equal(summary.excluded.length, 9);
  assert.equal(summary.ignored_checks.length, 1);

  expect(2, "{not json", drc());
  expect(2, {}, drc());
  expect(2, erc([]), {});
  expect(2, erc([]), { violations: [] });
  expect(2, erc([]), { violations: [], unconnected_items: [] });
  assert.equal(run([path.join(releaseScripts, "audit_reports.py")]).status, 2);
}));

test("check_bom_pos compares reference sets", () => inTemp((root, file) => {
  const pos = file("pos.csv", "Ref,Val\nR1,1k\nR2,1k\n");
  const check = (bom, ...args) => run([
    path.join(releaseScripts, "check_bom_pos.py"), "--bom", file("bom.csv", bom), "--pos", pos, ...args,
  ]);
  const expect = (status, bom, ...args) => {
    const result = check(bom, ...args);
    assert.equal(result.status, status, result.stdout + result.stderr);
    return result.stdout;
  };

  expect(0, '\ufeff" Reference ",Value\n"R1, R2",1k\n');
  assert.match(expect(1, "Refs\nR1\n"), /missing_from_bom \(1\): R2/);
  assert.match(expect(1, 'Refs\n"R1,R2,R3"\n'), /missing_from_pos \(1\): R3/);
  assert.match(expect(1, 'Refs\n"R1,R2"\nR1\n'), /bom_duplicates \(1\): R1/);
  expect(0, 'Designator\n"R1;R2 H1"\n', "--bom-only-re", "H\\d+");
  expect(2, "Value\n1k\n");
  expect(2, "");
  expect(2, "Ref\nR1\n", "--pos-only-re", "(");
  const emptyPos = file("empty-pos.csv", "Ref,Val\n");
  assert.equal(
    run([path.join(releaseScripts, "check_bom_pos.py"), "--bom", file("empty-bom.csv", "Ref\n"), "--pos", emptyPos]).status,
    2,
  );
}));

// Each footprint: [ref, side layer id, text layer id, angle, height mm, stroke mm, eff_stroke, keep_upright]
const SILK_STUB = `
import json
F_Cu, B_Cu, F_SilkS, B_SilkS, Edge_Cuts, PCB_VIA_T, PCB_ARC_T, PAD_ATTRIB_SMD = 0, 2, 5, 7, 25, 9, 8, 1
VECTOR2I = tuple
NAMES = {0: "F.Cu", 2: "B.Cu", 5: "Top Overlay", 7: "Bottom Overlay"}

class Angle:
    def __init__(self, deg): self.deg = deg
    def AsDegrees(self): return self.deg

class Text:
    def __init__(self, layer, angle, height, stroke, eff_stroke=None, keep_upright=False):
        self.v = (layer, angle, height, stroke, eff_stroke, keep_upright)
    def IsVisible(self): return True
    def GetLayer(self): return self.v[0]
    def GetTextAngleDegrees(self): return self.v[1]
    def GetDrawRotation(self):
        ang = self.v[1] % 360
        if self.v[5] and 90 < ang <= 270:
            ang = (ang - 180) % 360
        return Angle(ang)
    def GetTextHeight(self): return int(self.v[2] * 1e6)
    def GetTextThickness(self): return int(self.v[3] * 1e6)
    def GetEffectiveTextPenWidth(self): return int((self.v[4] if self.v[4] is not None else self.v[3]) * 1e6)

class Footprint:
    def __init__(self, ref, side, *text): self.ref, self.side, self.text = ref, side, text
    def Reference(self): return Text(*self.text)
    def GetReference(self): return self.ref
    def GetLayer(self): return self.side
    def Pads(self): return []

class Board:
    def __init__(self, data): self.data = data
    def GetTracks(self): return []
    def GetFootprints(self): return [Footprint(*f) for f in self.data]
    def GetLayerName(self, lid): return NAMES[lid]
    def Zones(self): return []
    def GetNetsByName(self): return {}

def LoadBoard(path):
    with open(path, encoding="utf-8") as handle:
        return Board(json.load(handle))
`;

test("board_report audits silkscreen RefDes side, drawn angle, renamed layers and size", () => inTemp((root, file) => {
  file("pcbnew.py", SILK_STUB);
  const report = (footprints) => {
    const result = run([path.join(pcbScripts, "board_report.py"), file("b.kicad_pcb", footprints)], [root]);
    assert.equal(result.status, 0, result.stderr);
    return result.stdout;
  };

  assert.match(report([
    ["R1", 0, 5, 0, 0.6, 0.1],
    ["R2", 0, 5, 90, 0.6, 0.1],
    ["R3", 2, 7, 270, 0.6, 0.1],
    ["R4", 0, 5, 359.8, 0.6, 0.1],
    ["R5", 2, 7, -90, 0.6, 0.1],
    ["R6", 0, 5, 0, 0.6, 0.0, 0.1],
    ["R7", 0, 5, 180, 0.6, 0.1, 0.1, true],
  ]), /silkscreen refdes issues: 0/);

  const output = report([
    ["U1", 0, 7, 0, 0.6, 0.1],
    ["U2", 0, 5, 180, 0.6, 0.1],
    ["U3", 0, 5, 270, 0.6, 0.1],
    ["U4", 2, 7, 90, 0.6, 0.1],
    ["U5", 0, 5, 0, 0.8, 0.1],
    ["U6", 0, 5, 0, 0.6, 0.15],
    ["U7", 2, 7, 270, 0.6, 0.1, 0.1, true],
  ]);
  assert.match(output, /silkscreen refdes issues: 7/);
  assert.match(output, /U1 Bottom Overlay: wrong side/);
  assert.match(output, /U2 Top Overlay: angle 180/);
  assert.match(output, /U3 Top Overlay: angle 270/);
  assert.match(output, /U4 Bottom Overlay: angle 90/);
  assert.match(output, /U5 Top Overlay: size\/stroke 0\.8\/0\.1/);
  assert.match(output, /U6 Top Overlay: size\/stroke 0\.6\/0\.15/);
  assert.match(output, /U7 Bottom Overlay: angle 90/);
}));
