import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

// The standard-profile readiness card is shared by first-run setup and
// Settings -> Compute; its Copy buttons go through the one clipboard helper.

const hookState: unknown[] = [];
let hookCursor = 0;

vi.mock("preact/hooks", () => ({
  useState: (initial: unknown) => {
    const index = hookCursor++;
    if (hookState.length === index) hookState.push(initial);
    return [
      hookState[index],
      (value: unknown) => {
        hookState[index] =
          typeof value === "function" ? (value as (prev: unknown) => unknown)(hookState[index]) : value;
      },
    ];
  },
  useEffect: vi.fn(),
}));

const mocks = vi.hoisted(() => ({ hint: vi.fn() }));
vi.mock("../../i18n", () => ({
  LANG: "en",
  t: (key: string, ...args: unknown[]) => [key, ...args].join(" "),
  tOptional: () => null,
}));
vi.mock("../../features/onboarding/copy", () => ({
  ot: (key: string, ...args: unknown[]) => [key, ...args].join(" "),
}));
vi.mock("../../features/customize/host", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../features/customize/host")>()),
  hint: mocks.hint,
}));

import { copyFailedText } from "../../features/chrome/clipboard";
import type { StandardReadiness } from "../../features/customize/environment";
import type { OnboardingStatus } from "../../features/onboarding/status";
import { CopyCommand, EnvironmentCard, ReadinessPanel, environmentsToBuild } from "./ReadinessPanel";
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

const ITEM = { command: "openai4s setup --profile standard", label: "Install" };

function copyButton(): Node {
  hookCursor = 0;
  return find(CopyCommand({ item: ITEM }), (node) => node.type === "button")!;
}

/** A plain-http page: no async clipboard, only the selection copy. */
function plainHttp(execCopy: boolean) {
  vi.stubGlobal("navigator", {});
  const area = { value: "", style: {}, setAttribute() {}, select() {}, remove() {} };
  vi.stubGlobal("document", {
    body: { appendChild() {} },
    activeElement: null,
    createElement: () => area,
    execCommand: () => execCopy,
  });
  return area;
}

beforeEach(() => {
  hookState.length = 0;
  hookCursor = 0;
  mocks.hint.mockReset();
});
afterEach(() => {
  vi.unstubAllGlobals();
});

describe("readiness Copy", () => {
  it("copies over plain http through the selection copy", async () => {
    const area = plainHttp(true);
    await (copyButton().props!.onClick as () => Promise<void>)();
    expect(area.value).toBe(ITEM.command);
    expect(text(copyButton())).toBe("code.copied");
    expect(mocks.hint).toHaveBeenCalledWith("environment.readiness.copied");
  });

  it("says so when no copy happened, and does not claim one", async () => {
    plainHttp(false);
    await (copyButton().props!.onClick as () => Promise<void>)();
    expect(text(copyButton())).toBe("environment.readiness.copy");
    expect(mocks.hint).toHaveBeenCalledWith(copyFailedText(), true);
  });
});

describe("readiness card", () => {
  it("carries the action a host puts in its head", () => {
    const readiness = {
      enabled: true,
      ready: false,
      state: "missing",
      missing_environments: [],
      missing_packages: {},
      remediation: null,
    } as unknown as StandardReadiness;
    const card = EnvironmentCard({ readiness, action: <button data-refresh="1" /> }) as Node;
    const head = find(card, (node) => node.props?.class === "standard-readiness-head")!;
    expect(find(head, (node) => node.props?.["data-refresh"] === "1")).not.toBeNull();
  });

  it("gives one instruction for missing environments, not the daemon's plan/apply pair (FR-3)", () => {
    // The remediation exactly as GET /onboarding sends it.
    const remediation = {
      requires_explicit_action: true,
      commands: [
        { label: "plan", command: "openai4s env plan python r --repair" },
        { label: "apply", command: "openai4s env apply python r --repair" },
      ],
    };
    const card = (missing: string[]) =>
      EnvironmentCard({
        readiness: {
          enabled: true, ready: false, state: missing.length ? "needs_setup" : "needs_repair",
          missing_environments: missing, missing_packages: missing.length ? {} : { python: ["scanpy"] },
          remediation,
        } as unknown as StandardReadiness,
      }) as Node;
    const codes = (node: Node) => {
      const found: string[] = [];
      find(node, (child) => {
        if (child.type === CopyCommand) found.push((child.props!.item as { command: string }).command);
        return false;
      });
      return found;
    };
    const absent = card(["python", "r"]);
    expect(text(absent)).toContain("onboarding.env.remediation");
    expect(codes(absent)).toEqual(["openai4s setup"]);
    // Only packages are missing: `openai4s setup` skips an existing env, and
    // the instruction already says where single packages are installed.
    const partial = card([]);
    expect(text(partial)).toContain("onboarding.env.remediation");
    expect(codes(partial)).toEqual([]);
  });
});

// O1: first-run setup can re-read the local readiness projection in place.
// The same card that lists the missing environments owns the refresh action;
// the read state (in flight / last read / failed but retryable) is shown next
// to the cards rather than replacing them.

const ONBOARDING = {
  provider: "chatgpt",
  model: "gpt-test",
  base_url: "",
  has_api_key: true,
  complete: false,
  platform: "linux",
  native_runtime_supported: true,
  outbound: 0,
  contacted: false,
  network: { allow_network: false, egress: "off", contacted: false },
  profiles: [],
  active_id: "",
  protocols: [],
  local_model_catalog: { endpoints: [] },
  environment: {
    schema_version: 1,
    enabled: true,
    ready: false,
    state: "needs_setup",
    reason: "",
    requirements_digest: "",
    missing_environments: ["python"],
    missing_packages: {},
    remediation: null,
  },
} as unknown as OnboardingStatus;

/** Invoke the EnvironmentCard child; its head (and the action slot) is inside it. */
function environmentCard(panel: Node): Node {
  const card = find(panel, (node) => node.type === EnvironmentCard)!;
  const built = (card.type as (props: unknown) => unknown)(card.props) as Node;
  return built;
}

describe("readiness in-place refresh", () => {
  it("puts the refresh action in the readiness card head and reports the last read", () => {
    const onRefresh = vi.fn();
    const panel = ReadinessPanel({
      status: ONBOARDING,
      onRefresh,
      refreshing: false,
      // The plan's timestamp is the client time of the last successful
      // refresh; it is shown as "last read: <time>".
      refreshedAt: Date.UTC(2026, 0, 2, 3, 4, 5),
      refreshError: "",
    }) as Node;
    const head = find(environmentCard(panel), (node) => node.props?.class === "standard-readiness-head")!;
    const button = find(head, (node) => node.type === "button")!;
    expect(text(button)).toBe("onboarding.readiness.refresh");
    expect(button.props?.disabled).toBe(false);
    (button.props!.onClick as () => void)();
    expect(onRefresh).toHaveBeenCalledTimes(1);
    expect(text(panel)).toContain("onboarding.readiness.lastRead");
  });

  it("disables the action and says it is refreshing while a read is in flight", () => {
    const panel = ReadinessPanel({
      status: ONBOARDING,
      onRefresh: vi.fn(),
      refreshing: true,
    }) as Node;
    const button = find(environmentCard(panel), (node) => node.type === "button")!;
    expect(button.props?.disabled).toBe(true);
    expect(text(button)).toBe("onboarding.readiness.refreshing");
    expect(text(panel)).toContain("onboarding.readiness.refreshing");
  });

  it("keeps the old snapshot visible, says it was not refreshed, and stays retryable", () => {
    const onRefresh = vi.fn();
    const panel = ReadinessPanel({
      status: ONBOARDING,
      onRefresh,
      refreshing: false,
      refreshedAt: Date.UTC(2026, 0, 2, 3, 4, 5),
      refreshError: "disconnected",
    }) as Node;
    const button = find(environmentCard(panel), (node) => node.type === "button")!;
    expect(button.props?.disabled).toBe(false);
    const alert = find(panel, (node) => node.props?.role === "alert")!;
    expect(text(alert)).toContain("onboarding.readiness.refreshFailed");
    expect(text(alert)).toContain("disconnected");
    // The previous readiness result is still rendered, not cleared.
    expect(text(environmentCard(panel))).toContain("onboarding.env.state.needs_setup");
    // The action is the retry.
    (button.props!.onClick as () => void)();
    expect(onRefresh).toHaveBeenCalledTimes(1);
  });

  it("still offers the action when the daemon reports no environment card", () => {
    const status = { ...ONBOARDING, environment: null } as unknown as OnboardingStatus;
    const onRefresh = vi.fn();
    const panel = ReadinessPanel({ status, onRefresh }) as Node;
    const button = find(panel, (node) => node.type === "button")!;
    expect(text(button)).toBe("onboarding.readiness.refresh");
    (button.props!.onClick as () => void)();
    expect(onRefresh).toHaveBeenCalled();
  });

  it("renders the old panel unchanged when no refresh action is supplied", () => {
    const panel = ReadinessPanel({ status: ONBOARDING }) as Node;
    expect(find(panel, (node) => node.type === "button")).toBeNull();
    expect(text(panel)).not.toContain("onboarding.readiness.lastRead");
  });
});

// NAV-3: "Packages missing from python: numpy, scipy, pandas …" named the
// conda environment called python (not created yet), read as the Python the
// sessions run on, and said nothing about whether any of it mattered.
describe("readiness card wording", () => {
  const base = {
    enabled: true,
    ready: false,
    state: "needs_setup",
    remediation: null,
  };

  it("lists an environment that does not exist once, not its manifest as missing packages", () => {
    const readiness = {
      ...base,
      missing_environments: ["python"],
      missing_packages: { python: ["numpy", "pandas"], r: [] },
    } as unknown as StandardReadiness;
    const card = text(EnvironmentCard({ readiness }));
    expect(card).toContain("onboarding.env.missing");
    expect(card).toContain("onboarding.env.optional");
    expect(card).not.toContain("numpy");
    expect(card).not.toContain("onboarding.env.missingPackages");
  });

  it("names the environment a package is missing from when that environment exists", () => {
    const readiness = {
      ...base,
      state: "needs_repair",
      missing_environments: [],
      missing_packages: { python: ["scipy"] },
    } as unknown as StandardReadiness;
    const card = text(EnvironmentCard({ readiness }));
    expect(card).toContain("onboarding.env.missingPackages python");
    expect(card).toContain("scipy");
  });

  it("does not call a ready environment optional", () => {
    const readiness = {
      ...base,
      ready: true,
      state: "ready",
      missing_environments: [],
      missing_packages: {},
    } as unknown as StandardReadiness;
    expect(text(EnvironmentCard({ readiness }))).not.toContain("onboarding.env.optional");
  });
});

// ENV-3 follow-up: the network card says what the app reaches for the agent
// and what code in cells can do, instead of naming flags.
describe("network card", () => {
  function networkCard(status: OnboardingStatus): string {
    const panel = ReadinessPanel({ status }) as Node;
    const node = find(panel, (n) => typeof n.type === "function" && "network" in (n.props || {}))!;
    return text((node.type as (props: unknown) => unknown)(node.props));
  }

  it("tells app networking from kernel networking", () => {
    const card = networkCard(ONBOARDING);
    expect(card).toContain("onboarding.readiness.appNetwork onboarding.readiness.appNetworkOff");
    expect(card).toContain("onboarding.readiness.kernelNetwork");
    expect(card).toContain("onboarding.readiness.egressOff");
    expect(card).not.toContain("egress:");
  });

  it("says when the domain limit is on and app networking is allowed", () => {
    const status = {
      ...ONBOARDING,
      network: { allow_network: true, egress: "allowlist", contacted: false },
    } as unknown as OnboardingStatus;
    const card = networkCard(status);
    expect(card).toContain("onboarding.readiness.appNetworkOn");
    expect(card).toContain("onboarding.readiness.egressOn");
  });
});

// G-16: the card that said "Environments not created yet" now offers to
// build them, for the environments that have a gap, as a repair when they
// exist but lack packages, and not to a team member.
describe("one-click environment build", () => {
  function panelOf(readiness: StandardReadiness, props: Record<string, unknown> = {}) {
    const card = EnvironmentCard({ readiness, ...props }) as Node;
    return find(card, (node) => node.type === ProvisionPanel)!;
  }
  const missing = {
    enabled: true,
    ready: false,
    state: "needs_setup",
    missing_environments: ["r"],
    missing_packages: {},
    remediation: null,
  } as unknown as StandardReadiness;

  it("offers to build only what is missing", () => {
    const panel = panelOf(missing);
    expect(panel).not.toBeNull();
    expect(panel.props!.environments).toEqual(["r"]);
    expect(panel.props!.repair).toBe(false);
    expect(panel.props!.offerStart).toBe(true);
    expect(panel.props!.canBuild).toBe(true);
    expect(
      environmentsToBuild({ ...missing, missing_environments: [] } as StandardReadiness),
    ).toEqual(["python", "r"]);
  });

  it("rebuilds an environment that lacks packages, and stays quiet when ready", () => {
    const repair = panelOf({
      ...missing,
      state: "needs_repair",
      missing_environments: [],
      missing_packages: { python: ["plotly"] },
    } as unknown as StandardReadiness);
    expect(repair.props!.environments).toEqual(["python"]);
    expect(repair.props!.repair).toBe(true);
    const ready = panelOf({
      ...missing,
      ready: true,
      state: "ready",
      missing_environments: [],
    } as unknown as StandardReadiness);
    expect(ready.props!.offerStart).toBe(false);
  });

  it("passes the host's permission and refresh through", () => {
    const onBuilt = vi.fn();
    const panel = panelOf(missing, { canBuild: false, onBuilt });
    expect(panel.props!.canBuild).toBe(false);
    (panel.props!.onFinished as () => void)();
    expect(onBuilt).toHaveBeenCalledTimes(1);
  });

  it("first-run setup lets the wizard's reader build and re-reads afterwards", () => {
    const onRefresh = vi.fn();
    const panel = ReadinessPanel({ status: ONBOARDING, onRefresh }) as Node;
    const card = find(panel, (node) => node.type === EnvironmentCard)!;
    expect(card.props!.canBuild).toBe(ONBOARDING.can_configure);
    expect(card.props!.onBuilt).toBe(onRefresh);
  });
});
