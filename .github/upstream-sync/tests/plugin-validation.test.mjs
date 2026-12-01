import assert from "node:assert/strict";
import { mkdtempSync, mkdirSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import test from "node:test";
import { validatePlugins } from "../lib/validate-plugins.mjs";

function write(root, relative, content) {
  const file = path.join(root, relative);
  mkdirSync(path.dirname(file), { recursive: true });
  writeFileSync(file, content);
}

function baseFixture() {
  const root = mkdtempSync(path.join(tmpdir(), "antigravity-plugins-"));
  write(root, "plugins/alpha/plugin.json", JSON.stringify({
    name: "alpha",
    version: "1.0.0",
    description: "Alpha plugin",
    logo: "assets/logo.svg",
    disabled: false,
    suggestedPrompts: ["One", "Two", "Three"],
  }));
  write(root, "plugins/alpha/assets/logo.svg", "<svg/>\n");
  write(root, "plugins/alpha/skills.json", JSON.stringify({
    entries: [{ path: "../../skills/alpha" }],
  }));
  write(root, "skills/alpha/one/SKILL.md", "---\nname: one\ndescription: One.\n---\n");
  return { root, runtimeNames: new Map([["one", "skills/alpha/one/SKILL.md"]]) };
}

test("validatePlugins passes for a valid plugin layout", () => {
  const { root, runtimeNames } = baseFixture();
  try {
    const errors = [];
    validatePlugins(root, runtimeNames, errors);
    assert.deepEqual(errors, []);
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

test("validatePlugins requires the plugins directory", () => {
  const root = mkdtempSync(path.join(tmpdir(), "antigravity-no-plugins-"));
  try {
    const errors = [];
    validatePlugins(root, new Map(), errors);
    assert.ok(errors.some((e) => e.includes("Missing plugins directory")));
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

test("validatePlugins enforces suggestedPrompts limit, disabled type, and logo file", () => {
  const { root, runtimeNames } = baseFixture();
  try {
    write(root, "plugins/alpha/plugin.json", JSON.stringify({
      name: "alpha",
      version: "1.0.0",
      description: "Alpha plugin",
      logo: "assets/missing.svg",
      disabled: "yes",
      suggestedPrompts: ["1", "2", "3", "4"],
    }));
    const errors = [];
    validatePlugins(root, runtimeNames, errors);
    assert.ok(errors.some((e) => e.includes("disabled flag")));
    assert.ok(errors.some((e) => e.includes("logo file does not exist")));
    assert.ok(errors.some((e) => e.includes("exceeds maximum of 3")));

    write(root, "plugins/alpha/plugin.json", JSON.stringify({
      name: "alpha",
      version: "1.0.0",
      description: "Alpha plugin",
      logo: "../../outside.svg",
    }));
    const escapeErrors = [];
    validatePlugins(root, runtimeNames, escapeErrors);
    assert.ok(escapeErrors.some((e) => e.includes("escapes plugin directory")));
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

test("validatePlugins rejects non-array filters, invalid regex, overlaps, and unmapped skills", () => {
  const { root, runtimeNames } = baseFixture();
  try {
    write(root, "plugins/alpha/skills.json", JSON.stringify({
      entries: [{ path: "../../skills/alpha", include_only: "one", exclude: ["[unclosed"] }],
    }));
    const filterErrors = [];
    validatePlugins(root, runtimeNames, filterErrors);
    assert.ok(filterErrors.some((e) => e.includes("include_only must be an array")));
    assert.ok(filterErrors.some((e) => e.includes("Invalid regex pattern")));

    write(root, "plugins/alpha/skills.json", JSON.stringify({
      entries: [{ path: "../../skills/alpha" }],
    }));
    write(root, "plugins/beta/plugin.json", JSON.stringify({
      name: "beta",
      version: "1.0.0",
      description: "Beta plugin",
    }));
    write(root, "plugins/beta/skills.json", JSON.stringify({
      entries: [{ path: "../../skills/alpha" }],
    }));
    runtimeNames.set("two", "skills/alpha/two/SKILL.md");
    const coverageErrors = [];
    validatePlugins(root, runtimeNames, coverageErrors);
    assert.ok(coverageErrors.some((e) => e.includes("mapped by multiple plugins")));
    assert.ok(coverageErrors.some((e) => e.includes("missing: two")));
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

test("validatePlugins rejects frontmatter and oversized plugin rules/AGENTS.md", () => {
  const { root, runtimeNames } = baseFixture();
  try {
    write(root, "plugins/alpha/rules/AGENTS.md", "---\ntrigger: always_on\n---\n# Rule\n");
    const fmErrors = [];
    validatePlugins(root, runtimeNames, fmErrors);
    assert.ok(fmErrors.some((e) => e.includes("must not include YAML frontmatter")));

    write(root, "plugins/alpha/rules/AGENTS.md", "a".repeat(24_001));
    const sizeErrors = [];
    validatePlugins(root, runtimeNames, sizeErrors);
    assert.ok(sizeErrors.some((e) => e.includes("exceeds 24,000 bytes")));
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});
