#!/usr/bin/env node

import { readFileSync } from "node:fs";
import process from "node:process";
import { requireExplicitInvocation, syncSingleSkillSnapshot } from "../upstream-sync/lib/snapshot.mjs";

try {
  syncSingleSkillSnapshot({
    sourceId: "i-have-adhd",
    label: "i-have-adhd",
    upstreamSkillPath: "skills/i-have-adhd",
    localSkillPath: "skills/productivity/i-have-adhd",
    transformFile: (relativePath, sourcePath) =>
      relativePath === "SKILL.md"
        ? requireExplicitInvocation(readFileSync(sourcePath, "utf8"), "i-have-adhd SKILL.md")
        : null,
  });
} catch (error) {
  console.error(`error: ${error.message}`);
  process.exitCode = 2;
}
