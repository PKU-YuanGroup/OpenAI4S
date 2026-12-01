/**
 * G-52: Settings -> General -> Model shows the default model, reasoning
 * effort, sub-agent model, review model and title model together, and saves
 * each through `PUT /settings/model-defaults`.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const hookState: unknown[] = [];
let hookCursor = 0;
const effects: Array<() => void> = [];

vi.mock("preact/hooks", () => ({
  useState: (initial: unknown) => {
    const index = hookCursor++;
    if (hookState.length === index) {
      hookState.push(typeof initial === "function" ? (initial as () => unknown)() : initial);
    }
    return [
      hookState[index],
      (value: unknown) => {
        hookState[index] =
          typeof value === "function" ? (value as (prev: unknown) => unknown)(hookState[index]) : value;
      },
    ];
  },
  useRef: (initial: unknown) => {
    const index = hookCursor++;
    if (hookState.length === index) hookState.push({ current: initial });
    return hookState[index];
  },
  useEffect: (fn: () => void, deps: unknown[]) => {
    const index = hookCursor++;
    const old = hookState[index] as unknown[] | undefined;
    if (old && deps.every((value, i) => value === old[i])) return;
    hookState[index] = deps;
    effects.push(() => void fn());
  },
}));
vi.mock("./use-timer-lease", () => ({ useAlive: () => () => true, useTimerLease: () => ({}) }));
const opened = vi.hoisted(() => ({ tabs: [] as string[] }));
vi.mock("../../features/customize", () => ({
  openCustomize: async (tab: string) => {
    opened.tabs.push(tab);
  },
}));

import { setLang } from "../../i18n/runtime";
import { defaultModel, models } from "../../stores/customize";
import { ModelDefaultsSection } from "./ModelDefaultsSection";
import { GeneralTab } from "./GeneralTab";
import { Seg } from "./ui";

type VNode = { type?: unknown; props?: Record<string, any> };

function collect(node: unknown, test: (n: VNode) => boolean, out: VNode[] = []): VNode[] {
  if (Array.isArray(node)) {
    node.forEach((child) => collect(child, test, out));
    return out;
  }
  if (!node || typeof node !== "object") return out;
  const current = node as VNode;
  if (test(current)) out.push(current);
  collect(current.props?.children, test, out);
  return out;
}

function text(node: unknown): string {
  if (Array.isArray(node)) return node.map(text).join("");
  if (node == null || typeof node === "boolean") return "";
  if (typeof node !== "object") return String(node);
  const current = node as VNode;
  if (typeof current.type === "function") return text((current.type as (p: unknown) => unknown)(current.props));
  return text(current.props?.children);
}

function render(): VNode {
  hookCursor = 0;
  return ModelDefaultsSection() as VNode;
}

const flush = () => new Promise((resolve) => setTimeout(resolve, 0));

const DEFAULTS = {
  default_reasoning_effort: "medium",
  env_reasoning_effort: "",
  efforts: ["low", "medium", "high"],
  subagent_model: "mp-small",
  reviewer_model: "",
  title_model: "",
  env_title_model: "cheap-model",
};

let puts: unknown[] = [];

beforeEach(async () => {
  hookState.length = 0;
  hookCursor = 0;
  effects.length = 0;
  opened.tabs = [];
  puts = [];
  await setLang("en");
  models.value = [
    { id: "mp-main", name: "Main" },
    { id: "mp-small", name: "Small" },
  ];
  defaultModel.value = "mp-main";
  vi.stubGlobal(
    "fetch",
    vi.fn(async (_url: string, init?: { method?: string; body?: string }) => {
      if (init?.method === "PUT") puts.push(JSON.parse(init.body || "{}"));
      return { ok: true, status: 200, text: async () => JSON.stringify(DEFAULTS) };
    }),
  );
  vi.stubGlobal("hint", vi.fn());
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("Settings -> General -> Model (G-52)", () => {
  it("shows the five model defaults together and saves each one", async () => {
    render();
    effects.splice(0).forEach((effect) => effect());
    await flush();
    const tree = render();
    const shown = text(tree);
    for (const label of ["Default model", "Reasoning effort", "Sub-agent model", "Review model", "Title model"]) {
      expect(shown).toContain(label);
    }
    expect(shown).toContain("Main");
    expect(shown).toContain("OPENAI4S_TITLE_MODEL is cheap-model");

    const [effort] = collect(tree, (n) => n.type === Seg);
    expect(effort!.props!.value).toBe("medium");
    effort!.props!.onPick("high");
    await flush();

    const selects = collect(tree, (n) => n.type === "select");
    expect(selects.map((s) => s.props!.value)).toEqual(["mp-small", ""]);
    selects[1]!.props!.onChange({ target: { value: "mp-small" } });
    await flush();

    const [form] = collect(tree, (n) => n.type === "form");
    hookCursor = 0;
    const [input] = collect(render(), (n) => n.type === "input");
    // Preact keeps an input event handler lowercased on the vnode.
    (input!.props!.oninput || input!.props!.onInput)({ target: { value: " tiny-model " } });
    hookCursor = 0;
    const [nextForm] = collect(render(), (n) => n.type === "form");
    nextForm!.props!.onSubmit({ preventDefault: () => undefined });
    await flush();
    expect(form).toBeDefined();

    expect(puts).toEqual([
      { default_reasoning_effort: "high" },
      { reviewer_model: "mp-small" },
      { title_model: "tiny-model" },
    ]);

    const [open] = collect(render(), (n) => n.type === "button" && text(n) === "Open Models");
    open!.props!.onClick();
    expect(opened.tabs).toEqual(["models"]);
  });

  it("is part of the General tab's server settings", () => {
    hookCursor = 0;
    const tree = GeneralTab() as VNode;
    expect(collect(tree, (n) => n.type === ModelDefaultsSection)).toHaveLength(1);
  });
});
