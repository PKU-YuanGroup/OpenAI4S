import { afterEach, describe, expect, it, vi } from "vitest";

// H-53: the managed Python environment has no torch, xgboost, lightgbm,
// pysam or PyMuPDF, and a session cannot install them. The environment card
// now offers an opt-in "deep-learning" environment in one click, once
// Python and R are ready -- and nothing builds it unless that is clicked.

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
const started = vi.hoisted(() => vi.fn(() => Promise.resolve()));
vi.mock("../../features/onboarding/provision", async (original) => ({
  ...(await original<typeof import("../../features/onboarding/provision")>()),
  startProvision: started,
}));

import { sanitizeStandardProfileReadiness } from "../../features/customize/environment";
import {
  provisionHeadline,
  provisionStatus,
  sanitizeProvisionStatus,
} from "../../features/onboarding/provision";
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

function readiness(state: "ready" | "needs_setup") {
  const ready = state === "ready";
  return sanitizeStandardProfileReadiness({
    schema_version: 1,
    enabled: true,
    ready,
    state,
    reason: ready ? "ready" : "missing_environment",
    requirements_digest: "sha256:" + "0".repeat(64),
    missing_environments: ready ? [] : ["python", "r"],
    missing_packages: {},
    environments: [
      { name: "python", state, issue: ready ? null : "missing_environment", missing_packages: [] },
      { name: "r", state, issue: ready ? null : "missing_environment", missing_packages: [] },
    ],
    remediation: null,
  })!;
}

const isOptional = (node: Node) => node.props?.["data-optional-environment"] === "deep-learning";

afterEach(() => {
  provisionStatus.value = null;
  started.mockClear();
});

describe("H-53 opt-in deep-learning environment", () => {
  it("is offered in one click once Python and R are ready, and builds only itself", async () => {
    const card = EnvironmentCard({ readiness: readiness("ready") }) as Node;
    const section = find(card, isOptional)!;
    expect(section).not.toBeNull();
    const panel = find(section, (node) => node.type === ProvisionPanel)!;
    expect(panel.props!.environments).toEqual(["deep-learning"]);
    expect(panel.props!.label).toBe("onboarding.env.dl.add");

    const rendered = ProvisionPanel(panel.props as Parameters<typeof ProvisionPanel>[0]) as Node;
    const button = find(rendered, (node) => node.type === "button")!;
    await (button.props!.onClick as () => Promise<void>)();
    expect(started).toHaveBeenCalledWith(["deep-learning"], false);
  });

  it("is not offered while Python and R still need building", () => {
    const card = EnvironmentCard({ readiness: readiness("needs_setup") }) as Node;
    expect(find(card, isOptional)).toBeNull();
  });

  it("keeps the name in the job's status and says where it runs once built", () => {
    const status = sanitizeProvisionStatus({
      state: "succeeded",
      environments: ["deep-learning"],
      results: { "deep-learning": { state: "ready" } },
    });
    expect(status.environments).toEqual(["deep-learning"]);
    expect(provisionHeadline(status)).toBe("onboarding.env.buildDoneOptional deep-learning");
    const standard = sanitizeProvisionStatus({ state: "succeeded", environments: ["python", "r"] });
    expect(provisionHeadline(standard)).toBe("onboarding.env.buildDone python + r");
  });

  it("a failed add-on does not make the Python and R panel offer a rebuild", () => {
    provisionStatus.value = sanitizeProvisionStatus({
      state: "failed",
      environments: ["deep-learning"],
      error: "deep-learning: solve failed",
    });
    const standard = ProvisionPanel({ environments: ["python", "r"], offerStart: false }) as Node;
    expect(find(standard, (node) => node.type === "button")).toBeNull();
    const addOn = ProvisionPanel({ environments: ["deep-learning"], compact: true }) as Node;
    expect(find(addOn, (node) => node.type === "button")).not.toBeNull();
  });
});
