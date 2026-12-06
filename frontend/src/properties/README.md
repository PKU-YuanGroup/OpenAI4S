# Property tests

[中文说明](README_zh.md)

Vitest property tests for the workbench, written with fast-check. Each one states a rule over generated inputs and names the fix commits it generalises, so a bug that was fixed once for one input stays fixed for the whole class. They run with the rest of the suite: `npm test --prefix frontend`.

| File | What it holds |
| --- | --- |
| [`fc.ts`](fc.ts) | fast-check configured once for this directory: a fixed seed and 100 runs, so the gate gives the same verdict on every run. `OPENAI4S_FC_RUNS` and `OPENAI4S_FC_SEED` (a number, or `random`) widen the search. |
| [`fc.test.ts`](fc.test.ts) | Checks that profile: two runs draw the same examples, and the seed and run count are the gate's. |
