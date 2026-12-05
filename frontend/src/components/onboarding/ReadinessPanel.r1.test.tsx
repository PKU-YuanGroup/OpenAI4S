import { afterEach, describe, expect, it, vi } from "vitest";

// R1-UIC-9: the opt-in deep-learning panel (H-53) was drawn `compact` -- the
// mode for a second place on the page whose job another panel reports. No
// other panel reports the deep-learning job (R1-UIC-2), so after a failed
// build it said only "The build failed: …" under a button still reading "Add
// deep learning": no failing lines, no log. It is now a full panel.

vi.mock("preact/hooks", () => ({
  useState: (initial: unknown) => [initial, () => undefined],
  useEffect: vi.fn(),
}));
vi.mock("../../i18n", () => ({
  LANG: "en",
  t: (key: string, ...args: unknown[]) => [key, ...args].join(" "),
  tOptional: () => null,
}));
vi.mock("../../features/onboarding/copy", () => ({
  ot: (key: string, ...args: unknown[]) => [key, ...args].join(" "),
}));

import { sanitizeStandardProfileReadiness } from "../../features/customize/environment";
import { provisionStatus, sanitizeProvisionStatus } from "../../features/onboarding/provision";
import { ProvisionPanel } from "./ProvisionPanel";
import { EnvironmentCard } from "./ReadinessPanel";

type Node = { type?: unknown; props?: Record<string, unknown> & { children?: unknown } };

function find(node: unknown, match: (node: Node) => boolean): Node | null {
  if (Array.isArray(node)) {
    for (const child of node) {
      const found = find(child, match);
      if (found) return found;
    }
    return null;
  }
  if (!node || typeof node !== "object") return null;
  const current = node as Node;
  if (match(current)) return current;
  return find(current.props?.children, match);
}

function text(node: unknown): string {
  if (Array.isArray(node)) return node.map(text).join(" ");
  if (node == null || typeof node === "boolean") return "";
  if (typeof node !== "object") return String(node);
  return text((node as Node).props?.children);
}

const READY = sanitizeStandardProfileReadiness({
  schema_version: 1,
  enabled: true,
  ready: true,
  state: "ready",
  reason: "ready",
  requirements_digest: "sha256:" + "0".repeat(64),
  missing_environments: [],
  missing_packages: {},
  environments: [
    { name: "python", state: "ready", issue: null, missing_packages: [] },
    { name: "r", state: "ready", issue: null, missing_packages: [] },
  ],
  remediation: null,
})!;

/** The add-on panel exactly as the environment card draws it. */
function addOn(): Node {
  const card = EnvironmentCard({ readiness: READY }) as Node;
  const section = find(card, (node) => node.props?.["data-optional-environment"] === "deep-learning")!;
  const panel = find(section, (node) => node.type === ProvisionPanel)!;
  return ProvisionPanel(panel.props as Parameters<typeof ProvisionPanel>[0]) as Node;
}

afterEach(() => {
  provisionStatus.value = null;
});

describe("the deep-learning add-on after a failed build (R1-UIC-9)", () => {
  it("shows the failing lines, the log and a retry", () => {
    provisionStatus.value = sanitizeProvisionStatus({
      state: "failed",
      environments: ["deep-learning"],
      error_code: "solve_failed",
      error: "deep-learning: solve failed",
      error_tail: ["LibMambaUnsatisfiableError: nothing provides cuda"],
      log_tail: ["Solving environment: failed"],
      results: { "deep-learning": { state: "failed" } },
    });
    const panel = addOn();
    const shown = text(panel);
    expect(shown).toContain("onboarding.env.buildFailTail");
    expect(shown).toContain("LibMambaUnsatisfiableError: nothing provides cuda");
    const log = find(panel, (node) => node.type === "details")!;
    expect(text(log)).toContain("onboarding.env.buildLog");
    expect(text(log)).toContain("Solving environment: failed");
    const button = find(panel, (node) => node.type === "button")!;
    expect(text(button)).toBe("onboarding.env.buildRetry");
  });

  it("still reads Add before any build, with no log", () => {
    const panel = addOn();
    expect(text(find(panel, (node) => node.type === "button"))).toBe("onboarding.env.dl.add");
    expect(find(panel, (node) => node.type === "details")).toBeNull();
  });
});
