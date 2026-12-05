/**
 * G-131: Settings remembers the sections visited for Back / Forward and can
 * be maximised.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("preact/hooks", () => ({
  useEffect: vi.fn(),
  useRef: (initial: unknown) => ({ current: initial }),
  useState: (initial: unknown) => [typeof initial === "function" ? (initial as () => unknown)() : initial, vi.fn()],
}));

import { customizeOpen, customizeTab } from "../../features/customize/state";
import { Customize } from "./Customize";
import {
  MAX_SECTIONS,
  SettingsNav,
  canGo,
  noteSection,
  sectionHistory,
  setSettingsMaximized,
  settingsMaximized,
  settingsNavT,
  stepSection,
  visit,
} from "./SettingsNav";

type Node = { type?: unknown; props?: Record<string, unknown> & { children?: unknown } };

function all(node: unknown, match: (node: Node) => boolean, out: Node[] = []): Node[] {
  if (Array.isArray(node)) {
    node.forEach((child) => all(child, match, out));
    return out;
  }
  if (!node || typeof node !== "object") return out;
  const current = node as Node;
  if (match(current)) out.push(current);
  all(current.props?.children, match, out);
  return out;
}

const store = new Map<string, string>();

beforeEach(() => {
  store.clear();
  vi.stubGlobal("localStorage", {
    getItem: (k: string) => store.get(k) ?? null,
    setItem: (k: string, v: string) => void store.set(k, v),
    removeItem: (k: string) => void store.delete(k),
  });
  sectionHistory.value = { stack: [], index: -1 };
  settingsMaximized.value = false;
});

afterEach(() => {
  customizeOpen.value = false;
  customizeTab.value = "general";
  vi.unstubAllGlobals();
});

describe("the section history", () => {
  it("retraces the sections visited, and a new visit drops what was ahead", () => {
    let h = visit({ stack: [], index: -1 }, "general");
    h = visit(h, "models");
    h = visit(h, "network");
    expect(h).toEqual({ stack: ["general", "models", "network"], index: 2 });
    expect(visit(h, "network")).toBe(h); // a repaint of the same section
    h = { ...h, index: 1 };
    h = visit(h, "memory");
    expect(h).toEqual({ stack: ["general", "models", "memory"], index: 2 });
    let long = { stack: [] as string[], index: -1 };
    for (let i = 0; i < MAX_SECTIONS + 5; i += 1) long = visit(long, `s${i}`);
    expect(long.stack).toHaveLength(MAX_SECTIONS);
  });

  it("goes Back and Forward through what Settings showed, and closing forgets it", () => {
    const shown: string[] = [];
    const show = (tab: string) => {
      shown.push(tab);
      noteSection(tab, true); // what the modal's own effect then reports
    };
    noteSection("general", true);
    noteSection("models", true);
    noteSection("network", true);
    expect(stepSection(-1, show)).toBe(true);
    expect(stepSection(-1, show)).toBe(true);
    expect(shown).toEqual(["models", "general"]);
    expect(canGo(sectionHistory.value, -1)).toBe(false);
    expect(stepSection(-1, show)).toBe(false);
    expect(stepSection(1, show)).toBe(true);
    expect(shown.at(-1)).toBe("models");
    expect(sectionHistory.value.stack).toEqual(["general", "models", "network"]);
    noteSection("models", false);
    expect(sectionHistory.value.stack).toEqual([]);
  });
});

describe("the Settings modal's head", () => {
  it("has Back, Forward and Maximise beside the close button", () => {
    customizeOpen.value = true;
    customizeTab.value = "general";
    const tree = Customize();
    const nav = all(tree, (n) => n.type === SettingsNav);
    expect(nav).toHaveLength(1);
    const buttons = all(SettingsNav({ tab: "general", open: true }), (n) => n.type === "button");
    expect(buttons.map((b) => b.props?.["aria-label"])).toEqual([
      settingsNavT("settingsNav.back"),
      settingsNavT("settingsNav.forward"),
      settingsNavT("settingsNav.maximize"),
    ]);
    // Only one section seen: nowhere to go yet.
    expect(buttons[0]!.props?.disabled).toBe(true);
    expect(buttons[1]!.props?.disabled).toBe(true);
  });

  it("maximises, remembers it in this browser, and survives blocked storage", () => {
    customizeOpen.value = true;
    const box = () => all(Customize(), (n) => String(n.props?.class || "").includes("cust-box"))[0]!;
    expect(String(box().props?.class)).not.toContain("maximized");
    setSettingsMaximized(true);
    expect(String(box().props?.class)).toContain("maximized");
    expect(store.get("os-settings-maximized")).toBe("1");
    setSettingsMaximized(false);
    expect(store.has("os-settings-maximized")).toBe(false);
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
    expect(() => setSettingsMaximized(true)).not.toThrow();
    expect(settingsMaximized.value).toBe(true);
  });
});
