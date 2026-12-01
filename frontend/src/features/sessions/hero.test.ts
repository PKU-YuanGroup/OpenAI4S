/**
 * G-36: once the person has sessions, the welcome hero folds away so the
 * first screen is what needs attention, the projects and the recent sessions.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

type FakeEl = {
  children: FakeEl[];
  text: string;
  textContent: string;
  title?: string;
  classes: Set<string>;
  classList: { contains: (c: string) => boolean; add: (c: string) => void; remove: (c: string) => void };
  appendChild: (child: FakeEl) => FakeEl;
  setAttribute: () => void;
  remove: () => void;
  innerHTML: string;
};

function fakeEl(text = ""): FakeEl {
  const classes = new Set<string>();
  const node = {
    children: [] as FakeEl[],
    text,
    textContent: text,
    classes,
    classList: {
      contains: (c: string) => classes.has(c),
      add: (c: string) => void classes.add(c),
      remove: (c: string) => void classes.delete(c),
    },
    appendChild(child: FakeEl) {
      node.children.push(child);
      return child;
    },
    setAttribute: () => undefined,
    remove: () => undefined,
    get innerHTML() {
      return "";
    },
    set innerHTML(_value: string) {
      node.children.length = 0;
    },
  } as FakeEl;
  return node;
}

const dom: Record<string, FakeEl | null> = {};

vi.mock("./api", () => ({ api: vi.fn(), apiErrorText: (e: unknown) => String(e) }));
vi.mock("./chrome", () => ({ ensureActivateKeys: () => {} }));
vi.mock("./dom", () => ({
  $: (sel: string) => (sel in dom ? dom[sel] : null),
  el: (_tag: string, _cls: string | null, text?: string) => fakeEl(text || ""),
  ago: () => "just now",
  navURL: () => {},
  syncMobileChrome: () => {},
}));

import { api } from "./api";
import { loadDashboard, resetDashboardReads, resetExampleRun, stopDashPoll } from "./dashboard";
import { HERO_COMPACT_CLASS, storedHasSessions } from "./hero";

let frames: unknown[] | Error = [];
const store = new Map<string, string>();

beforeEach(() => {
  for (const key of Object.keys(dom)) delete dom[key];
  dom["#dashboard"] = fakeEl();
  dom["#dash-sessions"] = fakeEl();
  dom["#dash-projects"] = fakeEl();
  dom[".dash-hero"] = fakeEl();
  store.clear();
  vi.stubGlobal("localStorage", {
    getItem: (key: string) => store.get(key) ?? null,
    setItem: (key: string, value: string) => void store.set(key, value),
    removeItem: (key: string) => void store.delete(key),
  });
  vi.stubGlobal("document", { hidden: false, createDocumentFragment: () => fakeEl() });
  vi.stubGlobal("window", { setInterval: () => 1 });
  vi.mocked(api).mockReset();
  vi.mocked(api).mockImplementation(async (path: string) => {
    if (path.startsWith("/frames")) {
      if (frames instanceof Error) throw frames;
      return { frames };
    }
    if (path.startsWith("/projects")) return { projects: [] };
    if (path.startsWith("/example/session")) return { seeded: false };
    throw new Error(`unexpected request: ${path}`);
  });
});

afterEach(() => {
  stopDashPoll();
  resetDashboardReads();
  resetExampleRun();
  vi.unstubAllGlobals();
});

const hero = () => dom[".dash-hero"]!;

describe("the welcome hero", () => {
  it("stays open while there are no sessions", async () => {
    frames = [];
    await loadDashboard();
    expect(hero().classList.contains(HERO_COMPACT_CLASS)).toBe(false);
    expect(storedHasSessions()).toBe(false);
  });

  it("folds once a session exists, and a reload starts folded", async () => {
    frames = [{ id: "f1", name: "Titration run", message_count: 2 }];
    await loadDashboard();
    expect(hero().classList.contains(HERO_COMPACT_CLASS)).toBe(true);
    expect(storedHasSessions()).toBe(true);

    // A reload: a fresh hero, the reads not answered yet.
    resetDashboardReads();
    dom[".dash-hero"] = fakeEl();
    let release!: () => void;
    const pending = new Promise<void>((yes) => (release = yes));
    vi.mocked(api).mockImplementation(async (path: string) => {
      await pending;
      if (path.startsWith("/frames")) return { frames };
      return { projects: [] };
    });
    const load = loadDashboard();
    expect(hero().classList.contains(HERO_COMPACT_CLASS)).toBe(true);
    release();
    await load;
  });

  it("does not open again because a read failed", async () => {
    frames = [{ id: "f1", name: "Titration run", message_count: 2 }];
    await loadDashboard();
    frames = new Error("daemon restarting");
    await loadDashboard();
    expect(hero().classList.contains(HERO_COMPACT_CLASS)).toBe(true);
  });

  it("works without browser storage", async () => {
    vi.stubGlobal("localStorage", {
      getItem: () => {
        throw new Error("blocked");
      },
      setItem: () => {
        throw new Error("blocked");
      },
      removeItem: () => {
        throw new Error("blocked");
      },
    });
    frames = [{ id: "f1", name: "Titration run", message_count: 2 }];
    await loadDashboard();
    expect(hero().classList.contains(HERO_COMPACT_CLASS)).toBe(true);
  });
});
