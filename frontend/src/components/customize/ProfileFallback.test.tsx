/** G-53: a profile's fallback model on Settings -> Models. */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const state: unknown[] = [];
let cursor = 0;
vi.mock("preact/hooks", () => ({
  useState: (initial: unknown) => {
    const index = cursor++;
    if (state.length === index) state.push(initial);
    return [state[index], (value: unknown) => (state[index] = value)];
  },
}));

import { setLang } from "../../i18n/runtime";
import { models } from "../../stores/customize";
import { ProfileFallback, fallbackCandidates } from "./ProfileFallback";

type VNode = { type?: unknown; props?: Record<string, any> };

function find(node: unknown, type: string): VNode | null {
  if (Array.isArray(node)) {
    for (const child of node) {
      const hit = find(child, type);
      if (hit) return hit;
    }
    return null;
  }
  if (!node || typeof node !== "object") return null;
  const current = node as VNode;
  if (current.type === type) return current;
  return find(current.props?.children, type);
}

const LIST = [
  { id: "live-model", name: "live-model", revision: 0 },
  { id: "mp-a", name: "Model A", revision: 1 },
  { id: "mp-b", name: "Model B", revision: 2 },
];

beforeEach(async () => {
  state.length = 0;
  cursor = 0;
  await setLang("en");
  models.value = LIST;
  vi.stubGlobal("hint", vi.fn());
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("profile fallback (G-53)", () => {
  it("offers every other saved profile, never itself or the live entry", () => {
    expect(fallbackCandidates("mp-a", LIST).map((e) => e.id)).toEqual(["mp-b"]);
  });

  it("saves the choice with a PATCH and keeps the old one when that fails", async () => {
    const bodies: unknown[] = [];
    let fail = false;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init?: { method?: string; body?: string }) => {
        bodies.push([init?.method, String(url).replace(/^.*\/api\/v1/, ""), JSON.parse(init?.body || "{}")]);
        return fail
          ? { ok: false, status: 400, text: async () => JSON.stringify({ error: "no" }) }
          : { ok: true, status: 200, text: async () => "{}" };
      }),
    );
    const tree = ProfileFallback({ p: { id: "mp-a", fallback_profile_id: "" } }) as VNode;
    const select = find(tree, "select")!;
    expect(select.props!.value).toBe("");
    const options = select.props!.children as unknown[];
    expect(JSON.stringify(options)).toContain("Model B");
    expect(JSON.stringify(options)).not.toContain("Model A");

    await select.props!.onChange({ target: { value: "mp-b" } });
    expect(bodies).toEqual([["PATCH", "/model-profiles/mp-a", { fallback_profile_id: "mp-b" }]]);
    expect(state[0]).toBe("mp-b");

    fail = true;
    cursor = 0;
    const again = find(ProfileFallback({ p: { id: "mp-a", fallback_profile_id: "" } }), "select")!;
    expect(again.props!.value).toBe("mp-b");
    await again.props!.onChange({ target: { value: "" } });
    expect(state[0]).toBe("mp-b");
  });
});
