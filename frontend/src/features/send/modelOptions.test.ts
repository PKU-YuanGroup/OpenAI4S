/**
 * G-44: reasoning effort in the session options menu -- the choices, what
 * "Default" means here, and a disabled entry that says why for a model that
 * cannot take one.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { setLang } from "../../i18n/runtime";
import {
  SAME_AS_MAIN,
  effortMenuModel,
  setReasoningEffort,
  setSubagentModel,
  subagentMenuModel,
  type ModelOptions,
} from "./modelOptions";

const options = (over: Partial<ModelOptions> = {}): ModelOptions => ({
  reasoning_effort: "",
  effective_reasoning_effort: "",
  reasoning_effort_source: "provider",
  default_reasoning_effort: "",
  efforts: ["low", "medium", "high"],
  reasoning_effort_support: { supported: true, parameter: "output_config.effort", reason: "" },
  ...over,
});

beforeEach(async () => {
  await setLang("en");
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("reasoning effort (G-44)", () => {
  it("offers Default plus the three levels and marks the session's own choice", () => {
    const fresh = effortMenuModel(options());
    expect(fresh.disabled).toBe(false);
    expect(fresh.label).toBe("Reasoning effort · Default (The model's default)");
    expect(fresh.choices.map((c) => [c.value, c.label, c.current])).toEqual([
      ["", "Default (The model's default)", true],
      ["low", "Low", false],
      ["medium", "Medium", false],
      ["high", "High", false],
    ]);
    const chosen = effortMenuModel(options({ reasoning_effort: "high", default_reasoning_effort: "low" }));
    expect(chosen.label).toBe("Reasoning effort · High");
    expect(chosen.choices[0]!.label).toBe("Default (Low)");
    expect(chosen.choices.find((c) => c.current)?.value).toBe("high");
  });

  it("is disabled with the reason when the model cannot take an effort", async () => {
    const local = effortMenuModel(
      options({ reasoning_effort_support: { supported: false, parameter: "", reason: "local_server" } }),
    );
    expect(local.disabled).toBe(true);
    expect(local.choices).toEqual([]);
    expect(local.desc).toBe("A local model server takes no reasoning-effort setting");
    expect(effortMenuModel(null).desc).toBe("No model is available for this session yet");
    await setLang("zh");
    expect(effortMenuModel(null).label).toBe("推理强度 · 此模型不可调整");
  });

  it("patches the session's choice, and an empty value returns to the default", async () => {
    const calls: Array<{ url: string; method?: string; body?: string }> = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init?: { method?: string; body?: string }) => {
        calls.push({ url: String(url), method: init?.method, body: init?.body });
        return { ok: true, status: 200, text: async () => "{}" };
      }),
    );
    expect(await setReasoningEffort("f-1", "medium")).toBe(true);
    expect(await setReasoningEffort("f-1", "")).toBe(true);
    expect(calls.map((c) => [c.method, c.url.replace(/^.*\/api\/v1/, ""), JSON.parse(c.body || "{}")])).toEqual([
      ["PATCH", "/frames/f-1/model-options", { reasoning_effort: "medium" }],
      ["PATCH", "/frames/f-1/model-options", { reasoning_effort: "" }],
    ]);
  });
});

describe("sub-agent model (G-51)", () => {
  const list = [
    { id: "mp-small", name: "Small" },
    { id: "big-model", name: "big-model" },
  ];

  it("offers Default, the main model and every listed model, marking the session's choice", () => {
    const fresh = subagentMenuModel(options({ default_subagent_model: "mp-small" }), list);
    expect(fresh.label).toBe("Sub-agent model · Default (Small)");
    expect(fresh.choices.map((c) => [c.value, c.label, c.current])).toEqual([
      ["", "Default (Small)", true],
      [SAME_AS_MAIN, "Same as the main model", false],
      ["mp-small", "Small", false],
      ["big-model", "big-model", false],
    ]);
    const main = subagentMenuModel(options({ subagent_model: SAME_AS_MAIN }), list);
    expect(main.label).toBe("Sub-agent model · Same as the main model");
    expect(main.choices[0]!.label).toBe("Default (Same as the main model)");
    // A stored choice the list lost is still shown as current.
    const gone = subagentMenuModel(options({ subagent_model: "mp-deleted" }), list);
    expect(gone.choices.at(-1)).toEqual({ value: "mp-deleted", label: "mp-deleted", current: true });
  });

  it("patches the session override", async () => {
    const bodies: unknown[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (_url: string, init?: { body?: string }) => {
        bodies.push(JSON.parse(init?.body || "{}"));
        return { ok: true, status: 200, text: async () => "{}" };
      }),
    );
    expect(await setSubagentModel("f-2", "mp-small")).toBe(true);
    expect(bodies).toEqual([{ subagent_model: "mp-small" }]);
  });
});
