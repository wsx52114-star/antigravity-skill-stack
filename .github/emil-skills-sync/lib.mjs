import { loadSources, parseSkillFrontmatter } from "../upstream-sync/lib/snapshot.mjs";

export const upstreamRepository = loadSources()["emil-skills"].repository;
export const destinationCategory = "ui-design";
export const destinationPrefix = `skills/${destinationCategory}/`;

export function runtimeSkillName(sourceName) {
  return sourceName === "prototype" ? "ui-prototype" : sourceName;
}

export function upstreamSkillName(runtimeName) {
  return runtimeName === "ui-prototype" ? "prototype" : runtimeName;
}

export function adaptSkill(content, sourceName) {
  const metadata = parseSkillFrontmatter(content);
  if (!metadata || metadata.name !== sourceName || !metadata.description) {
    throw new Error(`Invalid Emil skill frontmatter: ${sourceName}/SKILL.md`);
  }
  if (sourceName !== "prototype") return content;
  return content.replace(/^(name:[ \t]*)prototype([ \t]*\r?)$/m, "$1ui-prototype$2");
}
