/**
 * H-77: a delegation card says whether every child ran the attached inputs'
 * recorded bytes, and each child's details list its inputs and deviations.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { setLang } from "../../i18n/runtime";
import { childDetailRows, inputsVerdict } from "./delegationCard";

class Node {
  className = "";
  textContent = "";
  title = "";
  constructor(readonly tagName: string) {}
}

const HASH = "3f2a1b9c0d4e5f60718293a4b5c6d7e8f9a0b1c2d3e4f5a6b7c8d9e0f1a2b3c4";

function child(unchanged: boolean, deviations: unknown, check: Record<string, unknown>) {
  return {
    title: "seed",
    task_status: "completed",
    inputs: [{ path: "sim.py", sha256: HASH, bytes: 40, sha256_after: unchanged ? HASH : "ffff", unchanged }],
    deviations,
    inputs_check: check,
  };
}

beforeEach(async () => {
  await setLang("en");
  vi.stubGlobal("document", {
    createElement: (tag: string) => new Node(tag),
    querySelector: () => null,
    querySelectorAll: () => [],
  });
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("attached inputs on a delegation card (H-77)", () => {
  it("say all children ran the same bytes, unchanged", () => {
    const check = { children: 3, same_bytes: true, deviations: 0, silent: 0, files: [{ path: "sim.py", sha256: HASH, children: 3, unchanged: 3, same: true }] };
    const out = { children: [child(true, [], check), child(true, [], check), child(true, [], check)] };
    const verdict = inputsVerdict(out) as unknown as Node;
    expect(verdict.className).toBe("dlg-inputs same");
    expect(verdict.textContent).toBe(
      "Inputs: sim.py (sha256 3f2a1b9c0d4e) — the same bytes, unchanged, in all 3 sub-agents · no deviations declared",
    );
  });

  it("flag a child that changed the file or did not say", () => {
    const check = {
      children: 3,
      same_bytes: false,
      deviations: 1,
      silent: 1,
      files: [{ path: "sim.py", sha256: HASH, children: 3, unchanged: 2, same: false }],
    };
    const verdict = inputsVerdict({ children: [child(false, null, check)] }) as unknown as Node;
    expect(verdict.className).toBe("dlg-inputs differ");
    expect(verdict.textContent).toBe(
      "Inputs: sim.py changed or differed in 1 of 3 · 1 declared a deviation · 1 did not say whether it deviated",
    );
    const rows = Object.fromEntries(childDetailRows(child(false, null, check)));
    expect(rows.kvInputs).toBe("sim.py · sha256 3f2a1b9c0d4e · changed during the run");
    expect(rows.kvDeviations).toBe("not reported");
  });

  it("are absent without inputs, and worded in Chinese", async () => {
    expect(inputsVerdict({ children: [{ task_status: "completed" }] })).toBeNull();
    await setLang("zh");
    const rows = Object.fromEntries(childDetailRows(child(true, [], {})));
    expect(rows.kvInputs).toBe("sim.py · sha256 3f2a1b9c0d4e · 未改动");
    expect(rows.kvDeviations).toBe("申报无偏离");
  });
});
