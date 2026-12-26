// fast-check, configured once for every property test in this directory.
//
// The seed is fixed: the examples a property sees are a function of the test
// alone, so `npm test` gives the same verdict on every run and a red property
// is never the luck of one CI job. To search wider than the gate does:
//
//   OPENAI4S_FC_RUNS=5000 OPENAI4S_FC_SEED=random npm test --prefix frontend
//
// Await every `fc.assert`. It answers with a promise for a synchronous
// property too, and a failure is that promise rejecting: a test that drops it
// has passed by then. `fc.test.ts` looks for dropped ones.

import * as fc from "fast-check";
import { vi } from "vitest";

type Env = Record<string, string | undefined>;
export const env: Env =
  (globalThis as { process?: { env?: Env } }).process?.env ?? {};

export const GATE_SEED = 20261206;
export const GATE_RUNS = 100;

/** The seed and the number of runs `from` asks for; the gate's where it asks for none. */
export function profileFor(from: Env): { numRuns: number; seed?: number } {
  const requestedRuns = Number(from.OPENAI4S_FC_RUNS);
  const requestedSeed = from.OPENAI4S_FC_SEED?.trim();
  return {
    numRuns:
      Number.isInteger(requestedRuns) && requestedRuns > 0
        ? requestedRuns
        : GATE_RUNS,
    ...(requestedSeed === "random"
      ? {}
      : {
          seed: requestedSeed && Number.isInteger(Number(requestedSeed))
            ? Number(requestedSeed)
            : GATE_SEED,
        }),
  };
}

const profile = profileFor(env);
fc.configureGlobal(profile);

// Vitest gives a test five seconds, which is for the gate's runs. More runs
// get the same time each, so a wide search is never red for its size alone.
if (profile.numRuns > GATE_RUNS)
  vi.setConfig({ testTimeout: 5_000 * (profile.numRuns / GATE_RUNS) });

export { fc };
