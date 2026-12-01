#!/usr/bin/env bash
set -euo pipefail

target="$(cd "$(dirname "$0")" && pwd -P)"
config="${1:-$HOME/.gemini/config/plugins.json}"
mkdir -p "$(dirname "$config")"

if [ -r /proc/version ] && grep -qi microsoft /proc/version 2>/dev/null; then
  echo "Note: Running inside WSL; if Antigravity runs on Windows, use Windows PowerShell with plugins/mount.ps1 instead." >&2
fi

if command -v python3 >/dev/null 2>&1; then
  python3 - "$config" "$target" <<'PY'
import json, os, pathlib, sys
config_path = pathlib.Path(sys.argv[1])
target_path = sys.argv[2].rstrip("/")
raw = config_path.read_text("utf-8").strip() if config_path.exists() else ""
doc = json.loads(raw) if raw else {}
if not isinstance(doc, dict):
    raise SystemExit(f"error: {config_path} root must be a JSON object")
raw_entries = doc.get("entries")
if raw_entries is None:
    entries = []
elif isinstance(raw_entries, list):
    entries = raw_entries
else:
    raise SystemExit(f"error: {config_path} 'entries' must be a JSON array")
if not any(isinstance(entry, dict) and str(entry.get("path", "")).replace("\\", "/").rstrip("/") == target_path for entry in entries):
    entries.append({"path": target_path})
doc["entries"] = entries
tmp_path = config_path.with_name(f".{config_path.name}.tmp.{os.getpid()}")
try:
    tmp_path.write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    os.replace(tmp_path, config_path)
finally:
    if tmp_path.exists():
        tmp_path.unlink()
PY
elif command -v node >/dev/null 2>&1; then
  node - "$config" "$target" <<'JS'
const fs = require("node:fs");
const path = require("node:path");
const [config, target] = process.argv.slice(2);
const norm = (p) => String(p ?? "").replace(/\\/g, "/").replace(/\/+$/, "");
const raw = fs.existsSync(config) ? fs.readFileSync(config, "utf8").trim() : "";
const doc = raw ? JSON.parse(raw) : {};
if (!doc || typeof doc !== "object" || Array.isArray(doc)) {
  throw new Error(`${config} root must be a JSON object`);
}
if (Object.hasOwn(doc, "entries") && doc.entries !== null && !Array.isArray(doc.entries)) {
  throw new Error(`${config} 'entries' must be a JSON array`);
}
const entries = Array.isArray(doc.entries) ? doc.entries : [];
if (!entries.some((entry) => entry && typeof entry === "object" && norm(entry.path) === norm(target))) {
  entries.push({ path: norm(target) });
}
doc.entries = entries;
const tmp = path.join(path.dirname(config), `.${path.basename(config)}.tmp.${process.pid}`);
try {
  fs.writeFileSync(tmp, `${JSON.stringify(doc, null, 2)}\n`, "utf8");
  fs.renameSync(tmp, config);
} finally {
  if (fs.existsSync(tmp)) fs.rmSync(tmp, { force: true });
}
JS
elif [ ! -s "$config" ]; then
  escaped="${target//\\/\\\\}"
  escaped="${escaped//\"/\\\"}"
  tmp="${config}.tmp.$$"
  printf '{\n  "entries": [\n    {\n      "path": "%s"\n    }\n  ]\n}\n' "$escaped" > "$tmp"
  mv -f "$tmp" "$config"
else
  echo "error: $config already exists; install python3 or node to merge automatically, or add {\"path\": \"$target\"} manually." >&2
  exit 1
fi

echo "Mounted $target -> $config"
