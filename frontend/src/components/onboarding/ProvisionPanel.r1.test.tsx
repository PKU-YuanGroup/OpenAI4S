import { afterEach, describe, expect, it, vi } from "vitest";

// R1-UIC-2: the environment card holds two build panels -- Python and R, and
// the opt-in deep-learning one (H-53) -- over one daemon job. Each panel
// printed whatever that job last did: a failed deep-learning build put "The
// build failed" and its log under the ready Python and R, and a finished
// Python and R build put "Built: python + r" under "Deep learning
// (optional)". A settled job is now reported only by the panel that builds
// what it built; a running one still names itself everywhere, so a panel
// with no button says why.

vi.mock("preact/hooks", () => ({
  useState: (initial: unknown) => [initial, () => undefined],
  useEffect: vi.fn(),
}));
vi.mock("../../features/onboarding/copy", () => ({
  ot: (key: string, ...args: unknown[]) => [key, ...args].join(" "),
}));

import { provisionStatus, sanitizeProvisionStatus } from "../../features/onboarding/provision";
import { ProvisionPanel } from "./ProvisionPanel";

type Node = { type?: unknown; props?: Record<string, unknown> & { children?: unknown } };

function text(node: unknown): string {
  if (Array.isArray(node)) return node.map(text).join(" ");
  if (node == null || typeof node === "boolean") return "";
  if (typeof node !== "object") return String(node);
  return text((node as Node).props?.children);
}

const standard = () => ProvisionPanel({ environments: ["python", "r"], offerStart: false });
const addOn = () => ProvisionPanel({ environments: ["deep-learning"], compact: true });

afterEach(() => {
  provisionStatus.value = null;
});

describe("each build panel reports its own job (R1-UIC-2)", () => {
  it("a failed deep-learning build is said under deep learning, not under Python and R", () => {
    provisionStatus.value = sanitizeProvisionStatus({
      state: "failed",
      environments: ["deep-learning"],
      error: "deep-learning: solve failed",
      log_tail: ["Solving environment: failed"],
      results: { "deep-learning": { state: "failed" } },
    });
    expect(text(standard())).not.toContain("onboarding.env.buildFailed");
    expect(text(standard())).not.toContain("Solving environment");
    expect(text(addOn())).toContain("onboarding.env.buildFailed deep-learning: solve failed");
  });

  it("a finished Python and R build is said under Python and R, not under deep learning", () => {
    provisionStatus.value = sanitizeProvisionStatus({
      state: "succeeded",
      environments: ["python", "r"],
      results: { python: { state: "ready" }, r: { state: "ready" } },
    });
    expect(text(standard())).toContain("onboarding.env.buildDone python + r");
    expect(text(addOn())).not.toContain("onboarding.env.buildDone");
  });

  it("a running build still names itself in the other panel", () => {
    provisionStatus.value = sanitizeProvisionStatus({
      state: "running",
      running: true,
      current: "deep-learning",
      environments: ["deep-learning"],
    });
    expect(text(standard())).toContain("onboarding.env.building deep-learning");
  });
});
