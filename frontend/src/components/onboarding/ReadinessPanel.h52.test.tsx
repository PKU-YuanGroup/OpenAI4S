import { describe, expect, it, vi } from "vitest";

// H-52: a standard environment found without its interpreter is its own
// state. The card said "The environments exist but are missing some
// packages", listed all twelve R packages, and offered a rebuild.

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
import { EnvironmentCard } from "./ReadinessPanel";
import { ProvisionPanel } from "./ProvisionPanel";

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
  if (Array.isArray(node)) return node.map(text).join("");
  if (typeof node === "string" || typeof node === "number") return String(node);
  return node && typeof node === "object" ? text((node as Node).props?.children) : "";
}

/** The projection `standard_profile_readiness` sends for an `r` without Rscript. */
const MISMATCH = {
  schema_version: 1,
  enabled: true,
  ready: false,
  state: "runtime_mismatch",
  reason: "runtime_mismatch",
  requirements_digest: "sha256:" + "0".repeat(64),
  missing_environments: [],
  missing_packages: {},
  environments: [
    { name: "python", state: "ready", issue: null, missing_packages: [] },
    { name: "r", state: "runtime_mismatch", issue: "runtime_mismatch", missing_packages: [] },
  ],
  remediation: null,
};

describe("H-52 runtime mismatch", () => {
  it("is kept as its own state, with the environments it names", () => {
    const readiness = sanitizeStandardProfileReadiness(MISMATCH)!;
    expect(readiness.state).toBe("runtime_mismatch");
    expect(readiness.ready).toBe(false);
    expect(readiness.runtime_mismatch).toEqual(["r"]);
  });

  it("has its own words and neither the missing-packages list nor a rebuild", () => {
    const readiness = sanitizeStandardProfileReadiness(MISMATCH)!;
    const card = EnvironmentCard({ readiness }) as Node;
    const all = text(card);
    expect(all).toContain("onboarding.env.state.runtime_mismatch");
    expect(all).toContain("onboarding.env.runtimeMismatch r R (Rscript)");
    expect(all).not.toContain("onboarding.env.state.needs_repair");
    expect(all).not.toContain("onboarding.env.missingPackages");
    const provision = find(card, (node) => node.type === ProvisionPanel)!;
    expect(provision.props!.offerStart).toBe(false);
    expect(provision.props!.repair).toBe(false);
  });
});
