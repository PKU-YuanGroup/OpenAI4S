// fast-check, configured once for every property test in this directory.
//
// The seed is fixed: the examples a property sees are a function of the test
// alone, so `npm test` gives the same verdict on every run and a red property
// is never the luck of one CI job. To search wider than the gate does:
//
//   OPENAI4S_FC_RUNS=5000 OPENAI4S_FC_SEED=random npm test --prefix frontend

import * as fc from "fast-check";

type Env = Record<string, string | undefined>;
const env: Env =
  (globalThis as { process?: { env?: Env } }).process?.env ?? {};

export const GATE_SEED = 20261206;
export const GATE_RUNS = 100;

const requestedRuns = Number(env.OPENAI4S_FC_RUNS);
const requestedSeed = env.OPENAI4S_FC_SEED;

fc.configureGlobal({
  numRuns:
    Number.isInteger(requestedRuns) && requestedRuns > 0
      ? requestedRuns
      : GATE_RUNS,
  ...(requestedSeed === "random"
    ? {}
    : {
        seed: Number.isInteger(Number(requestedSeed))
          ? Number(requestedSeed)
          : GATE_SEED,
      }),
});

export { fc };
