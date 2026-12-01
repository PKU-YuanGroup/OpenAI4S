import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

// G-28: with a model already configured (typically by environment variables)
// the wizard still asked for Continue, then Test (a few seconds), then
// Continue again. It now tests that model by itself and moves on once the
// endpoint answered. A failed probe stays on the Test step, says why, and
// shows no tick and no "Connection works".

const hooks = vi.hoisted(() => {
  const slots: unknown[] = [];
  let cursor = 0;
  const set = (index: number, value: unknown) => {
    slots[index] = typeof value === "function" ? (value as (v: unknown) => unknown)(slots[index]) : value;
  };
  return {
    slots,
    actions: [] as string[],
    reset() {
      slots.length = 0;
      cursor = 0;
      this.actions.length = 0;
    },
    begin() {
      cursor = 0;
    },
    useState(initial: unknown) {
      const index = cursor++;
      if (!(index in slots)) slots[index] = initial;
      return [slots[index], (value: unknown) => set(index, value)];
    },
    useRef(initial: unknown) {
      const index = cursor++;
      if (!(index in slots)) slots[index] = { current: initial };
      return slots[index];
    },
    useReducer(reducer: (state: unknown, action: unknown) => unknown, initial: unknown) {
      const index = cursor++;
      if (!(index in slots)) slots[index] = initial;
      return [
        slots[index],
        (action: { type: string }) => {
          hooks.actions.push(action.type);
          set(index, reducer(slots[index], action));
        },
      ];
    },
  };
});

const api = vi.hoisted(() => ({
  fetchOnboarding: vi.fn(),
  probeModelProfile: vi.fn(),
  completeOnboarding: vi.fn(),
  activateExistingModelProfile: vi.fn(),
  saveModelProfile: vi.fn(),
  updateModelProfile: vi.fn(),
  activateModelProfile: vi.fn(),
}));

vi.mock("preact/hooks", () => ({
  useEffect: vi.fn(),
  useReducer: hooks.useReducer,
  useRef: hooks.useRef,
  useState: hooks.useState,
}));

vi.mock("./api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("./api")>()),
  ...api,
}));

import { useEffect } from "preact/hooks";
import { WizardHost, autoTestPath } from "../../components/onboarding/Wizard";
import { reduceWizard, INITIAL_WIZARD, type WizardReceipt, type WizardState } from "./machine";
import type { OnboardingStatus } from "./status";

type VNode = { type?: unknown; props?: Record<string, unknown> & { children?: unknown } };

function find(node: unknown, match: (node: VNode) => boolean): VNode | null {
  if (!node || typeof node !== "object") return null;
  if (Array.isArray(node)) {
    for (const item of node) {
      const hit = find(item, match);
      if (hit) return hit;
    }
    return null;
  }
  const vnode = node as VNode;
  if (match(vnode)) return vnode;
  return find(vnode.props?.children, match);
}

function status(overrides: Record<string, unknown> = {}): OnboardingStatus {
  return {
    provider: "chatgpt",
    model: "gpt-env",
    base_url: "",
    has_api_key: true,
    complete: false,
    completed_explicitly: false,
    can_configure: true,
    platform: "linux",
    native_runtime_supported: true,
    network: { allow_network: false, egress: "off", contacted: false },
    profiles: [],
    active_id: "",
    protocols: ["chatgpt"],
    local_model_catalog: { endpoints: [] },
    environment: {
      schema_version: 1,
      enabled: true,
      ready: true,
      state: "ready",
      reason: "",
      requirements_digest: "",
      missing_environments: [],
      missing_packages: {},
      remediation: null,
    },
    ...overrides,
  } as unknown as OnboardingStatus;
}

const RECEIPT: WizardReceipt = {
  native_tool_call: "true",
  streaming: "true",
  stale: false,
  native_completion: true,
  reachable: true,
};

function render(): unknown {
  hooks.begin();
  return WizardHost();
}

function wizard(): WizardState {
  return hooks.slots[0] as WizardState;
}

async function pageLoad(): Promise<void> {
  hooks.reset();
  vi.mocked(useEffect).mockClear();
  render();
  for (const [effect] of vi.mocked(useEffect).mock.calls) (effect as () => unknown)();
  await vi.waitFor(() => expect(hooks.actions).toContain("hydrate"));
}

const okShown = () => !!find(render(), (n) => !!n.props && "data-onboarding-test-ok" in n.props);

beforeEach(() => {
  Object.values(api).forEach((spy) => spy.mockReset());
  vi.stubGlobal("fetch", () => Promise.resolve(new Response("{}", { status: 200 })));
  api.saveModelProfile.mockResolvedValue({ id: "mp-env" });
  api.activateModelProfile.mockResolvedValue({ ok: true, active_id: "mp-env" });
  api.completeOnboarding.mockResolvedValue(status({ complete: true, completed_explicitly: true }));
});
afterEach(() => {
  vi.unstubAllGlobals();
});

describe("first-run wizard tests a configured model by itself (G-28)", () => {
  it("saves the environment's model, tests it, and moves on when it answers", async () => {
    const saved = status({
      profiles: [{ id: "mp-env", name: "gpt-env (environment)", provider: "chatgpt", model: "gpt-env" }],
      active_id: "mp-env",
      complete: true,
    });
    api.fetchOnboarding.mockResolvedValueOnce(status()).mockResolvedValue(saved);
    api.probeModelProfile.mockResolvedValue({ reachable: true, capability_receipt: RECEIPT });
    await pageLoad();
    await vi.waitFor(() => expect(wizard().step).toBe("readiness"));
    // Saved keyless: the key stays in the environment.
    expect(api.saveModelProfile).toHaveBeenCalledOnce();
    expect(api.saveModelProfile.mock.calls[0]![0]).not.toHaveProperty("api_key");
    expect(api.activateModelProfile).toHaveBeenCalledWith("mp-env");
    expect(api.probeModelProfile).toHaveBeenCalledWith("mp-env");
    expect(wizard().decided).toEqual(["path", "test"]);
    expect(wizard().providerRequests).toBe(1);
    expect(wizard().error).toBeNull();
  });

  it("tests the active saved profile without saving or activating anything", async () => {
    const row = { id: "p1", name: "Lab", provider: "claude", model: "m", has_api_key: true };
    api.fetchOnboarding.mockResolvedValue(status({ has_api_key: false, profiles: [row], active_id: "p1" }));
    api.probeModelProfile.mockResolvedValue({ reachable: true, capability_receipt: RECEIPT });
    await pageLoad();
    await vi.waitFor(() => expect(wizard().step).toBe("readiness"));
    expect(api.probeModelProfile).toHaveBeenCalledWith("p1");
    expect(api.saveModelProfile).not.toHaveBeenCalled();
    expect(api.activateExistingModelProfile).not.toHaveBeenCalled();
  });

  it("stays on the Test step with the reason, no tick and no 'Connection works' when the probe fails", async () => {
    const saved = status({
      profiles: [{ id: "mp-env", name: "gpt-env (environment)", provider: "chatgpt", model: "gpt-env" }],
      active_id: "mp-env",
    });
    api.fetchOnboarding.mockResolvedValueOnce(status()).mockResolvedValue(saved);
    // A stored receipt from an earlier success still says reachable.
    api.probeModelProfile.mockResolvedValue({ reachable: false, detail: "HTTP 401 invalid key", capability_receipt: RECEIPT });
    await pageLoad();
    await vi.waitFor(() => expect(api.probeModelProfile).toHaveBeenCalled());
    await vi.waitFor(() => expect(wizard().error).not.toBeNull());
    expect(wizard().step).toBe("test");
    expect(wizard().decided).not.toContain("test");
    expect(wizard().error?.message).toContain("401");
    expect(wizard().receipt?.reachable).toBe(false);
    expect(okShown()).toBe(false);
  });

  it("stays on the Test step when the probe request itself fails", async () => {
    api.fetchOnboarding.mockResolvedValue(status());
    api.probeModelProfile.mockRejectedValue(Object.assign(new Error("connection refused"), { requestId: "rq-1" }));
    await pageLoad();
    await vi.waitFor(() => expect(wizard().error?.message).toBe("connection refused"));
    expect(wizard().step).toBe("test");
    expect(wizard().decided).not.toContain("test");
    expect(okShown()).toBe(false);
  });

  it("contacts nobody when no model is configured", async () => {
    api.fetchOnboarding.mockResolvedValue(status({ has_api_key: false }));
    await pageLoad();
    await Promise.resolve();
    expect(wizard().step).toBe("path");
    expect(api.saveModelProfile).not.toHaveBeenCalled();
    expect(api.probeModelProfile).not.toHaveBeenCalled();
    expect(wizard().providerRequests).toBe(0);
  });

  it("a Skip while the probe waits moves nothing when the answer arrives", async () => {
    let answer!: (value: unknown) => void;
    api.fetchOnboarding.mockResolvedValue(status());
    api.probeModelProfile.mockReturnValue(new Promise((done) => (answer = done)));
    await pageLoad();
    await vi.waitFor(() => expect(api.probeModelProfile).toHaveBeenCalled());
    const skip = find(render(), (n) => n.type === "button" && !!n.props && "data-onboarding-skip" in n.props)!;
    expect(skip.props?.disabled).toBeFalsy();
    await (skip.props!.onClick as () => Promise<void>)();
    expect(wizard().surface).toBe("done");
    const before = hooks.actions.length;
    answer({ reachable: true, capability_receipt: RECEIPT });
    await new Promise((done) => setTimeout(done, 0));
    expect(hooks.actions.slice(before)).not.toContain("next");
    expect(wizard().step).toBe("test");
  });
});

describe("which configured model is tested without a click (G-28)", () => {
  it("only one that has a credential to test with", () => {
    expect(autoTestPath(status())?.model).toBe("gpt-env");
    expect(autoTestPath(status({ has_api_key: false }))).toBeNull();
    const keyless = { id: "p1", name: "Lab", provider: "claude", model: "m", base_url: "https://api.example/v1" };
    expect(autoTestPath(status({ has_api_key: false, profiles: [keyless], active_id: "p1" }))).toBeNull();
    const local = { ...keyless, base_url: "http://127.0.0.1:11434/v1" };
    expect(autoTestPath(status({ has_api_key: false, profiles: [local], active_id: "p1" }))?.profileId).toBe("p1");
    // Two configured choices and none active: the user picks.
    const a = { id: "a", name: "A", provider: "claude", model: "a", has_api_key: true };
    const b = { id: "b", name: "B", provider: "claude", model: "b", has_api_key: true };
    expect(autoTestPath(status({ has_api_key: false, profiles: [a, b] }))).toBeNull();
  });
});

describe("a failed probe never reads as a passed one (G-28)", () => {
  it("drops the reachability a carried-over receipt claims", () => {
    let state = reduceWizard(INITIAL_WIZARD, {
      type: "choosePath",
      path: { kind: "existing", profileId: "p1", provider: "chatgpt", model: "m", baseUrl: "", name: "P" },
    });
    state = reduceWizard(state, { type: "startTest" });
    state = reduceWizard(state, { type: "testResult", receipt: RECEIPT, detail: "", reachable: true });
    expect(state.receipt?.reachable).toBe(true);
    state = reduceWizard(state, { type: "startTest" });
    state = reduceWizard(state, { type: "testResult", receipt: RECEIPT, detail: "refused", reachable: false });
    expect(state.receipt?.reachable).toBe(false);
    expect(state.receipt?.native_tool_call).toBe("true");
    expect(state.decided).not.toContain("test");
  });
});
