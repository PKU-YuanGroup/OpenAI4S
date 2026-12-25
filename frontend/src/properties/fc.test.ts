import { readdirSync, readFileSync } from "node:fs";
import { dirname, join, relative } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";

import { env, fc, GATE_RUNS, GATE_SEED, profileFor } from "./fc";

describe("the property-test gate profile", () => {
  const gate = profileFor({});

  it("draws the same examples on every run", async () => {
    const draw = async (): Promise<string[]> => {
      const seen: string[] = [];
      await fc.assert(
        fc.property(fc.string(), (value) => {
          seen.push(value);
        }),
        gate,
      );
      return seen;
    };
    const first = await draw();
    expect(first).toHaveLength(GATE_RUNS);
    expect(await draw()).toEqual(first);
  });

  it("uses the fixed seed unless a run asks for another", () => {
    expect(gate).toEqual({ seed: GATE_SEED, numRuns: GATE_RUNS });
    expect(profileFor({ OPENAI4S_FC_RUNS: "2000", OPENAI4S_FC_SEED: "7" })).toEqual({ seed: 7, numRuns: 2000 });
    expect(profileFor({ OPENAI4S_FC_SEED: "random" })).toEqual({ numRuns: GATE_RUNS });
    // The properties beside this file run with what this run asked for.
    expect(fc.readConfigureGlobal()).toMatchObject(profileFor(env));
  });
});

const SRC = join(dirname(fileURLToPath(import.meta.url)), "..");

function testFiles(dir: string): string[] {
  return readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
    const path = join(dir, entry.name);
    if (entry.isDirectory()) return testFiles(path);
    return /\.tsx?$/.test(entry.name) ? [path] : [];
  });
}

/**
 * The lines of `text` where an `fc.assert` stands as a statement, so its
 * promise is dropped. Only a comment that opens its line is left out: a `/*`
 * or `//` further in may be part of a string.
 */
function droppedAsserts(text: string): number[] {
  const code = text.replace(/^[ \t]*(?:\/\*[\s\S]*?\*\/|\/\/[^\n]*)/gm, (comment) => comment.replace(/[^\n]/g, " "));
  return [...code.matchAll(/(?:^|[;{})])\s*(?=fc\.assert\()/g)].map(
    (match) => code.slice(0, match.index + match[0].length).split("\n").length,
  );
}

describe("a property that fails", () => {
  it("rejects the promise its test awaits", async () => {
    const run = fc.assert(fc.property(fc.nat(), (n) => n < 0));
    await expect(run).rejects.toThrow("Property failed");
  });

  /**
   * Rule: no test drops the promise of an `fc.assert`. Vitest would call that
   * test passed and report the failure at the end of the run, as an unhandled
   * rejection beside no test; only the exit code told.
   */
  it("is awaited by every test that states one", () => {
    expect(droppedAsserts('it("x", () => {\n  fc.assert(\n    p,\n  );\n});')).toEqual([2]);
    expect(droppedAsserts('it("x", async () => {\n  // fc.assert(p) alone is dropped\n  await fc.assert(p);\n});')).toEqual([]);
    const dropped = testFiles(SRC).flatMap((path) =>
      droppedAsserts(readFileSync(path, "utf8")).map((line) => `${relative(SRC, path)}:${line}`),
    );
    expect(dropped).toEqual([]);
  });
});
