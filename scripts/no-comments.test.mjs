/**
 * Checks the no-comments check itself: a fixture with comments hidden inside an empty catch block
 * and an empty object must fail, and strings, template literals, regexes, JSX text and JSDoc must
 * not. Run from the repo root: node scripts/no-comments.test.mjs
 */
import { execFileSync, spawnSync } from "node:child_process";
import { mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const here = dirname(fileURLToPath(import.meta.url));
const dir = mkdtempSync(join(tmpdir(), "no-comments-"));
const slash = "/";
const fixture = [
  "export function f() {",
  "  try { g(); } catch {",
  `    ${slash}${slash} hidden in an empty block`,
  "  }",
  `  const o = { ${slash}* hidden in an empty object *${slash} };`,
  `  return [o, <a href="x">http:${slash}${slash}not.a.comment</a>, "${slash}${slash} str", \`${slash}${slash} tpl\`, /\\${slash}\\${slash}/];`,
  "}",
  `${slash}** JSDoc is allowed *${slash}`,
  "export const x = 1;",
  "",
].join("\n");
try {
  writeFileSync(join(dir, "package.json"), "{}");
  writeFileSync(join(dir, "t.tsx"), fixture);
  execFileSync("git", ["init", "-q"], { cwd: dir });
  execFileSync("git", ["add", "t.tsx"], { cwd: dir });
  const ts = dirname(execFileSync("node", ["-p", "require.resolve('typescript/package.json')"], { cwd: process.cwd(), encoding: "utf8" }).trim());
  const run = spawnSync("node", [join(here, "no-comments.mjs")], {
    cwd: dir,
    encoding: "utf8",
    env: { ...process.env, NODE_PATH: dirname(ts) },
  });
  const found = run.stdout.split("\n").filter((l) => /^t\.tsx:\d+:/.test(l));
  const lines = found.map((l) => Number(l.split(":")[1]));
  if (run.status !== 1 || lines.join(",") !== "3,5") {
    console.log(run.stdout, run.stderr);
    console.log(`Expected comments on lines 3 and 5 only, got: ${lines.join(", ") || "none"}`);
    process.exit(1);
  }
  console.log("no-comments check: ok");
} finally {
  rmSync(dir, { recursive: true, force: true });
}
