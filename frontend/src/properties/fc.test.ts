import { describe, expect, it } from "vitest";

import { fc, GATE_RUNS, GATE_SEED } from "./fc";

describe("the property-test gate profile", () => {
  it("draws the same examples on every run", () => {
    const draw = (): string[] => {
      const seen: string[] = [];
      fc.assert(
        fc.property(fc.string(), (value) => {
          seen.push(value);
        }),
      );
      return seen;
    };
    const first = draw();
    expect(first).toHaveLength(GATE_RUNS);
    expect(draw()).toEqual(first);
  });

  it("uses the fixed seed unless a run asks for another", () => {
    expect(fc.readConfigureGlobal()).toMatchObject({
      seed: GATE_SEED,
      numRuns: GATE_RUNS,
    });
  });
});
