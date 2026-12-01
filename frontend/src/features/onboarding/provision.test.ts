import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("./copy", () => ({
  ot: (key: string, ...args: unknown[]) => [key, ...args].join(" "),
}));

import {
  provisionError,
  provisionHeadline,
  provisionResultLines,
  provisionStatus,
  refreshProvisionStatus,
  resetProvisionForTests,
  sanitizeProvisionStatus,
  startProvision,
  watchProvision,
} from "./provision";

function reply(status: number, body: unknown) {
  return {
    ok: status >= 200 && status < 300,
    status,
    text: async () => JSON.stringify(body),
  };
}

const RUNNING = {
  state: "running",
  job_id: "prov-1",
  environments: ["python", "r"],
  current: "python",
  results: { python: { state: "building" }, r: { state: "pending" } },
  log_tail: ["solving python"],
};

describe("G-16 managed-environment build", () => {
  beforeEach(() => resetProvisionForTests());
  afterEach(() => {
    resetProvisionForTests();
    vi.unstubAllGlobals();
    vi.useRealTimers();
  });

  it("sanitizes the daemon's status and drops what it does not know", () => {
    const status = sanitizeProvisionStatus({
      ...RUNNING,
      environments: ["python", "../etc", "r"],
      results: { python: { state: "ready", generation_id: null }, struct: { state: "ready" } },
      error_tail: ["x", 3],
    });
    expect(status.running).toBe(true);
    expect(status.environments).toEqual(["python", "r"]);
    expect(Object.keys(status.results)).toEqual(["python"]);
    expect(status.results.python?.generation_id).toBe("");
    expect(sanitizeProvisionStatus({ state: "exploded" }).state).toBe("idle");
    expect(sanitizeProvisionStatus(null).running).toBe(false);
  });

  it("words each state, the failure reason and every environment", () => {
    expect(provisionHeadline(null)).toBe("");
    expect(provisionHeadline(sanitizeProvisionStatus(RUNNING))).toBe(
      "onboarding.env.building python",
    );
    expect(
      provisionHeadline(sanitizeProvisionStatus({ ...RUNNING, current: null })),
    ).toBe("onboarding.env.buildStarting");
    expect(
      provisionHeadline(
        sanitizeProvisionStatus({ state: "failed", error_code: "no_tool", environments: ["r"] }),
      ),
    ).toBe("onboarding.env.buildFailed onboarding.env.buildNoTool");
    expect(
      provisionHeadline(
        sanitizeProvisionStatus({ state: "failed", error_code: "build_failed", error: "python: conda exited 1" }),
      ),
    ).toBe("onboarding.env.buildFailed python: conda exited 1");
    expect(provisionHeadline(sanitizeProvisionStatus({ state: "interrupted" }))).toBe(
      "onboarding.env.buildInterrupted",
    );
    expect(provisionResultLines(sanitizeProvisionStatus(RUNNING))).toEqual([
      "onboarding.env.result.building python",
      "onboarding.env.result.pending r",
    ]);
  });

  it("starts a build with the requested environments and repair flag", async () => {
    const calls: Array<{ url: string; init?: RequestInit }> = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init?: RequestInit) => {
        calls.push({ url, init });
        return reply(202, RUNNING);
      }),
    );
    vi.useFakeTimers();
    const status = await startProvision(["r"], true);
    expect(status && status.running).toBe(true);
    expect(calls[0]?.url).toBe("/api/v1/environments/provision");
    expect(calls[0]?.init?.method).toBe("POST");
    expect(JSON.parse(String(calls[0]?.init?.body))).toEqual({ environments: ["r"], repair: true });
    expect(provisionStatus.value?.current).toBe("python");
  });

  it("adopts a build that is already running instead of reporting an error", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () =>
        reply(409, { error: "already running", code: "provision_running", status: RUNNING }),
      ),
    );
    vi.useFakeTimers();
    const status = await startProvision(["python", "r"], false);
    expect(status && status.running).toBe(true);
    expect(provisionError.value).toBe("");
  });

  it("says why a start failed, e.g. an administrator-only refusal", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => reply(403, { error: "admin only", code: "admin_only" })),
    );
    expect(await startProvision(["python", "r"], false)).toBeNull();
    expect(provisionError.value).toContain("onboarding.env.buildStartFailed");
  });

  it("keeps polling while the build runs and tells watchers when it ends", async () => {
    const replies = [RUNNING, { ...RUNNING, current: "r" }, { state: "succeeded", environments: ["python", "r"] }];
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => reply(200, replies.shift() ?? { state: "succeeded" })),
    );
    vi.useFakeTimers();
    const finished = vi.fn();
    const stop = watchProvision(finished);
    await vi.advanceTimersByTimeAsync(0);
    expect(provisionStatus.value?.current).toBe("python");
    await vi.advanceTimersByTimeAsync(2000);
    expect(provisionStatus.value?.current).toBe("r");
    await vi.advanceTimersByTimeAsync(2000);
    expect(provisionStatus.value?.state).toBe("succeeded");
    expect(finished).toHaveBeenCalledTimes(1);
    stop();
    // No further reads once it ended and nobody watches.
    const fetchMock = globalThis.fetch as unknown as ReturnType<typeof vi.fn>;
    const count = fetchMock.mock.calls.length;
    await vi.advanceTimersByTimeAsync(6000);
    expect(fetchMock.mock.calls.length).toBe(count);
  });

  it("reports a failed read without dropping the last known status", async () => {
    provisionStatus.value = sanitizeProvisionStatus({ state: "failed", error_code: "build_failed" });
    vi.stubGlobal("fetch", vi.fn(async () => reply(500, { error: "boom" })));
    expect(await refreshProvisionStatus()).toBeNull();
    expect(provisionStatus.value?.state).toBe("failed");
    expect(provisionError.value).toContain("onboarding.env.buildReadFailed");
  });
});
