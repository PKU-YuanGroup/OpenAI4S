import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

// G-29: the Example project offered one biology analysis. Its empty session
// now also lists five examples from other fields, the researcher's own field
// first, with one button that adds the missing ones and an Open for each
// that exists.

const sent = vi.hoisted(() => [] as Array<{ path: string; init?: RequestInit }>);
const answers = vi.hoisted(() => ({ next: [] as unknown[] }));

vi.mock("../sessions/api", () => ({
  api: vi.fn(async (path: string, init?: RequestInit) => {
    sent.push({ path, init });
    return answers.next.shift();
  }),
  apiErrorText: (error: unknown) => String((error as Error)?.message ?? error),
}));

import { setLang } from "../../i18n/runtime";
import { currentId } from "../../stores/session";
import { starterPrompts, STARTERS_SHOWN } from "../messages/list";
import { EMPTY_PROFILE, rankByProfile, researchProfile } from "../onboarding/profile";
import { fieldStarters } from "./copy";
import { mountDisciplineCard, orderedExamples, sanitizeDisciplines } from "./disciplines";

class Node {
  tagName: string;
  children: Node[] = [];
  className = "";
  id = "";
  hidden = false;
  disabled = false;
  type = "";
  isConnected = true;
  dataset: Record<string, string> = {};
  attrs: Record<string, string> = {};
  onclick: (() => void) | null = null;
  private text = "";
  constructor(tag: string) {
    this.tagName = tag.toUpperCase();
  }
  get textContent(): string {
    return this.children.length ? this.children.map((c) => c.textContent).join(" ") : this.text;
  }
  set textContent(value: string) {
    this.children = [];
    this.text = String(value ?? "");
  }
  setAttribute(name: string, value: string) {
    this.attrs[name] = value;
  }
  appendChild(child: Node) {
    this.children.push(child);
    return child;
  }
  get firstChild(): Node | null {
    return this.children[0] ?? null;
  }
  removeChild(child: Node) {
    this.children = this.children.filter((c) => c !== child);
  }
  all(match: (n: Node) => boolean, out: Node[] = []): Node[] {
    for (const child of this.children) {
      if (match(child)) out.push(child);
      child.all(match, out);
    }
    return out;
  }
}

const ROWS = [
  { key: "chemistry_titration", field: "chemistry", data: ["spectra"], name: { en: "Chemistry: titration", zh: "化学" }, frame_id: "f-chem" },
  { key: "clinical_kaplan_meier", field: "clinical", data: ["tables"], name: { en: "Clinical: survival", zh: "临床" }, frame_id: null },
  { key: "social_schelling", field: "social_science", data: ["survey"], name: { en: "Social: Schelling", zh: "社会" }, frame_id: null },
];

beforeEach(async () => {
  await setLang("en");
  sent.length = 0;
  answers.next = [];
  researchProfile.value = EMPTY_PROFILE;
  currentId.value = "f-empty";
  vi.stubGlobal("document", { createElement: (tag: string) => new Node(tag) });
});
afterEach(() => {
  vi.unstubAllGlobals();
});

describe("examples from other fields (G-29)", () => {
  it("keeps well-formed rows and orders them by the researcher's field", () => {
    const status = sanitizeDisciplines({ examples: [...ROWS, { nope: 1 }, null], running: false });
    expect(status.examples.map((row) => row.key)).toEqual(ROWS.map((row) => row.key));
    expect(orderedExamples(status.examples).map((row) => row.key)).toEqual(ROWS.map((row) => row.key));
    const social = orderedExamples(status.examples, { field: "social_science", data: "", language: "" });
    expect(social[0]!.key).toBe("social_schelling");
  });

  it("lists them, opens a seeded one and adds the missing ones in that order", async () => {
    researchProfile.value = { field: "clinical", data: "", language: "" };
    answers.next.push({ examples: ROWS, running: false }, { examples: ROWS, running: true });
    const slot = new Node("div");
    const opened: string[] = [];
    vi.stubGlobal("openConversation", (fid: string, pid: string) => opened.push(fid + "@" + pid));
    mountDisciplineCard(slot as unknown as HTMLElement);
    await vi.waitFor(() => expect(slot.children).toHaveLength(1));
    const card = slot.children[0]!;
    const items = card.all((n) => n.tagName === "LI");
    expect(items.map((n) => n.dataset.example)).toEqual([
      "clinical_kaplan_meier",
      "chemistry_titration",
      "social_schelling",
    ]);
    expect(items[1]!.textContent).toContain("Chemistry: titration");
    const open = items[1]!.all((n) => n.tagName === "BUTTON")[0]!;
    open.onclick!();
    expect(opened).toEqual(["f-chem@proj_example"]);
    expect(items[0]!.textContent).toContain("Not added yet");

    const run = card.all((n) => "examplesRun" in n.dataset)[0]!;
    expect(run.hidden).toBe(false);
    run.onclick!();
    await vi.waitFor(() => expect(sent).toHaveLength(2));
    expect(sent[1]!.path).toBe("/example/disciplines");
    const body = JSON.parse(String(sent[1]!.init?.body));
    expect(body).toEqual({
      confirm: true,
      lang: "en",
      order: ["clinical_kaplan_meier", "chemistry_titration", "social_schelling"],
    });
    await vi.waitFor(() => expect(run.disabled).toBe(true));
    expect(run.textContent).toBe("Running the examples…");
  });

  it("hides the button once every example exists", async () => {
    answers.next.push({ examples: ROWS.map((row) => ({ ...row, frame_id: "f-" + row.key })), running: false });
    const slot = new Node("div");
    mountDisciplineCard(slot as unknown as HTMLElement);
    await vi.waitFor(() => expect(slot.children).toHaveLength(1));
    const run = slot.children[0]!.all((n) => "examplesRun" in n.dataset)[0]!;
    expect(run.hidden).toBe(true);
  });

  it("shows nothing when the list cannot be read", async () => {
    answers.next.push(undefined);
    const slot = new Node("div");
    mountDisciplineCard(slot as unknown as HTMLElement);
    await new Promise((done) => setTimeout(done, 0));
    expect(slot.children).toHaveLength(0);
  });
});

describe("starter prompts per field (G-29)", () => {
  it("adds one starter per field behind the general four", () => {
    const all = starterPrompts();
    expect(all.length).toBe(4 + fieldStarters().length);
    const fields = new Set(fieldStarters().flatMap((s) => s.fields || []));
    for (const field of ["chemistry", "clinical", "physics", "social_science", "engineering", "cs_ml"]) {
      expect(fields.has(field)).toBe(true);
    }
  });

  it("puts the researcher's field among the starters shown", () => {
    for (const field of ["chemistry", "clinical", "physics", "social_science", "engineering", "cs_ml"]) {
      const shown = rankByProfile(starterPrompts(), { field, data: "", language: "" }).slice(0, STARTERS_SHOWN);
      expect(shown[0]!.fields).toContain(field);
    }
  });

  it("says them in Chinese in a Chinese UI", async () => {
    vi.unstubAllGlobals();
    await setLang("zh");
    expect(fieldStarters()[1]!.title).toBe("生存分析");
    await setLang("en");
  });
});
