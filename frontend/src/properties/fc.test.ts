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
    // An empty input of a CI form asks for nothing.
    expect(profileFor({ OPENAI4S_FC_RUNS: "", OPENAI4S_FC_SEED: " " })).toEqual(gate);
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
 * The lines of `text` where an `fc.assert` does not stand behind `await`, so
 * its promise can be dropped. Only a comment that opens its line is left out:
 * a `/*` or `//` further in may be part of a string. An awaited one is not
 * reported when the callback around it is async and dropped itself, as in
 * `forEach(async () => …)`.
 */
function unawaitedAsserts(text: string): number[] {
  const code = text.replace(/^[ \t]*(?:\/\*[\s\S]*?\*\/|\/\/[^\n]*)/gm, (comment) => comment.replace(/[^\n]/g, " "));
  return [...code.matchAll(/(\bawait[ \t]+)?\bfc\s*\.\s*assert\b/g)]
    .filter((match) => !match[1])
    .map((match) => code.slice(0, match.index).split("\n").length);
}

describe("a property that fails", () => {
  it("rejects the promise its test awaits", async () => {
    const run = async () => {
      await fc.assert(fc.property(fc.nat(), (n) => n < 0));
    };
    await expect(run()).rejects.toThrow("Property failed");
  });

  /**
   * Rule: every `fc.assert` is written behind `await`. Vitest calls a test that
   * drops the promise passed and reports the failure at the end of the run, as
   * an unhandled rejection beside no test; only the exit code told.
   */
  it("is awaited by every test that states one", () => {
    // Spelled in two parts, so that this file is held to the rule as well.
    const call = "fc" + ".assert(p)";
    expect(unawaitedAsserts(`it("x", () => {\n  ${call};\n});`)).toEqual([2]);
    expect(unawaitedAsserts(`const limit = 0; // never true\n${call};`)).toEqual([2]);
    expect(unawaitedAsserts(`const limit = 0; // must await\n${call};`)).toEqual([2]);
    expect(unawaitedAsserts(`[0].forEach((n) => ${call});`)).toEqual([1]);
    expect(unawaitedAsserts(`const run = ${call};`)).toEqual([1]);
    expect(unawaitedAsserts(`it("x", async () => {\n  // ${call} alone is dropped\n  await ${call};\n});`)).toEqual([]);
    const unawaited = testFiles(SRC).flatMap((path) =>
      unawaitedAsserts(readFileSync(path, "utf8")).map((line) => `${relative(SRC, path)}:${line}`),
    );
    expect(unawaited).toEqual([]);
  });
});
