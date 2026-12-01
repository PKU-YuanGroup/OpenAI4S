import { beforeEach, describe, expect, it, vi } from "vitest";

// G-30: onboarding asked nothing about the researcher. The wizard's last step
// now has three optional questions (field, usual data, language); the answers
// are saved with the project, and they put the starter prompts (and, with
// G-29, the example sessions) for that work first.

const hooks = vi.hoisted(() => {
  const slots: unknown[] = [];
  let cursor = 0;
  const set = (index: number, value: unknown) => {
    slots[index] = typeof value === "function" ? (value as (v: unknown) => unknown)(slots[index]) : value;
  };
  return {
    slots,
    reset() {
      slots.length = 0;
      cursor = 0;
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
      return [slots[index], (action: unknown) => set(index, reducer(slots[index], action))];
    },
  };
});

const calls = vi.hoisted(() => [] as string[]);
const api = vi.hoisted(() => ({
  saveResearchProfile: vi.fn(async (profile: unknown) => {
    calls.push("profile");
    return profile;
  }),
  completeOnboarding: vi.fn(async () => ({})),
}));
const projectsApi = vi.hoisted(() => ({
  createProject: vi.fn(async () => {
    calls.push("create");
  }),
  openProject: vi.fn(async () => {
    calls.push("open");
  }),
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
vi.mock("../sessions/projects", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../sessions/projects")>()),
  ...projectsApi,
}));

import { ResearchProfileCard } from "../../components/onboarding/ResearchProfileCard";
import { WizardHost } from "../../components/onboarding/Wizard";
import { starterPrompts } from "../messages/list";
import { startOnboarding } from "./boot";
import { INITIAL_WIZARD } from "./machine";
import {
  EMPTY_PROFILE,
  rankByProfile,
  researchProfile,
  sanitizeResearchProfile,
} from "./profile";
import { sanitizeOnboardingStatus } from "./status";

type VNode = { type?: unknown; props?: Record<string, unknown> & { children?: unknown } };

function all(node: unknown, match: (node: VNode) => boolean, out: VNode[] = []): VNode[] {
  if (Array.isArray(node)) {
    for (const child of node) all(child, match, out);
    return out;
  }
  if (!node || typeof node !== "object") return out;
  const vnode = node as VNode;
  if (match(vnode)) out.push(vnode);
  return all(vnode.props?.children, match, out);
}

function textOf(node: unknown): string {
  if (node == null || typeof node === "boolean") return "";
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(textOf).join("");
  return textOf((node as VNode).props?.children);
}

beforeEach(() => {
  hooks.reset();
  calls.length = 0;
  researchProfile.value = EMPTY_PROFILE;
  Object.values(api).forEach((spy) => spy.mockClear());
  Object.values(projectsApi).forEach((spy) => spy.mockClear());
});

describe("research profile answers (G-30)", () => {
  it("keeps only answers from the vocabularies", () => {
    expect(sanitizeResearchProfile({ field: "chemistry", data: "spectra", language: "zh" })).toEqual({
      field: "chemistry",
      data: "spectra",
      language: "zh",
    });
    expect(sanitizeResearchProfile({ field: "astrology", data: 3, language: "fr" })).toEqual(EMPTY_PROFILE);
    expect(sanitizeResearchProfile(null)).toEqual(EMPTY_PROFILE);
    // GET /onboarding carries them.
    expect(sanitizeOnboardingStatus({ research_profile: { field: "physics" } }).research_profile.field).toBe(
      "physics",
    );
  });

  it("puts what suits the field first, then the data, keeping the authored order", () => {
    const items = [
      { id: "a" },
      { id: "b", data: ["tables"] },
      { id: "c", fields: ["chemistry"] },
      { id: "d", fields: ["chemistry"], data: ["tables"] },
    ];
    const ids = (profile: typeof EMPTY_PROFILE) => rankByProfile(items, profile).map((item) => item.id);
    expect(ids(EMPTY_PROFILE)).toEqual(["a", "b", "c", "d"]);
    expect(ids({ field: "chemistry", data: "", language: "" })).toEqual(["c", "d", "a", "b"]);
    expect(ids({ field: "chemistry", data: "tables", language: "" })).toEqual(["d", "c", "b", "a"]);
    expect(ids({ field: "", data: "tables", language: "zh" })).toEqual(["b", "d", "a", "c"]);
  });

  it("orders the empty session's starter prompts by the answers", () => {
    const titles = (profile: typeof EMPTY_PROFILE) =>
      rankByProfile(starterPrompts(), profile).map((item) => item.title);
    const authored = starterPrompts().map((item) => item.title);
    expect(titles(EMPTY_PROFILE)).toEqual(authored);
    // A tables person sees the data-analysis starter first.
    expect(titles({ field: "", data: "tables", language: "" })[0]).toBe(authored[1]);
    // A biologist working with sequences: the phylogenetics starter first.
    expect(titles({ field: "biology", data: "sequences", language: "" }).slice(0, 2)).toEqual([
      authored[2],
      authored[3],
    ]);
  });

  it("reads the saved answers from the status the boot already fetches", async () => {
    const status = sanitizeOnboardingStatus({
      complete: true,
      can_configure: true,
      research_profile: { field: "mathematics", data: "", language: "en" },
    });
    await startOnboarding(async () => status, async () => undefined);
    expect(researchProfile.value).toEqual({ field: "mathematics", data: "", language: "en" });
  });
});

describe("the wizard's optional questions (G-30)", () => {
  it("offers three questions, each starting on 'Not saying'", () => {
    const onChange = vi.fn();
    const card = ResearchProfileCard({ value: EMPTY_PROFILE, disabled: false, onChange });
    const selects = all(card, (n) => n.type === "select");
    expect(selects.map((n) => n.props?.id)).toEqual([
      "onb-profile-field",
      "onb-profile-data",
      "onb-profile-language",
    ]);
    for (const select of selects) {
      const options = all(select, (n) => n.type === "option");
      expect(options[0]!.props?.value).toBe("");
      expect(textOf(options[0])).toBe("Not saying");
    }
    expect(textOf(card)).toMatch(/sent nowhere else/);
    (selects[0]!.props!.onChange as (e: unknown) => void)({ currentTarget: { value: "physics" } });
    expect(onChange).toHaveBeenCalledWith({ field: "physics", data: "", language: "" });
  });

  function wizard() {
    hooks.begin();
    return WizardHost();
  }

  function onProjectStep() {
    hooks.slots[0] = { ...INITIAL_WIZARD, surface: "wizard", step: "project" };
    hooks.slots[1] = sanitizeOnboardingStatus({ can_configure: true });
    const tree = wizard();
    const card = all(tree, (n) => n.type === ResearchProfileCard)[0]!;
    return card;
  }

  it("saves the answers before the project is created", async () => {
    const card = onProjectStep();
    (card.props!.onChange as (value: unknown) => void)({ field: "chemistry", data: "spectra", language: "" });
    const step = all(wizard(), (n) => typeof n.props?.onCreate === "function")[0]!;
    await (step.props!.onCreate as (n: string, d: string, i: string) => Promise<void>)("Titrations", "", "");
    await vi.waitFor(() => expect(calls).toEqual(["profile", "create"]));
    expect(api.saveResearchProfile).toHaveBeenCalledWith({ field: "chemistry", data: "spectra", language: "" });
  });

  it("saves nothing when the questions were left alone", async () => {
    onProjectStep();
    const step = all(wizard(), (n) => typeof n.props?.onCreate === "function")[0]!;
    await (step.props!.onCreate as (n: string, d: string, i: string) => Promise<void>)("Plain", "", "");
    await vi.waitFor(() => expect(calls).toEqual(["create"]));
    expect(api.saveResearchProfile).not.toHaveBeenCalled();
  });

  it("a refused save is said and makes no project", async () => {
    api.saveResearchProfile.mockRejectedValueOnce(new Error("disk full"));
    const card = onProjectStep();
    (card.props!.onChange as (value: unknown) => void)({ field: "physics", data: "", language: "" });
    const step = all(wizard(), (n) => typeof n.props?.onCreate === "function")[0]!;
    await (step.props!.onCreate as (n: string, d: string, i: string) => Promise<void>)("X", "", "");
    await vi.waitFor(() => expect((hooks.slots[0] as { error: { message: string } | null }).error).not.toBeNull());
    expect((hooks.slots[0] as { error: { message: string } }).error.message).toContain("disk full");
    expect(projectsApi.createProject).not.toHaveBeenCalled();
  });
});
