/**
 * G-7: after an upgrade the first load says what changed (once), a moved
 * control gets a one-time pointer, and the home page says when a newer
 * release exists and which command installs it. The page never updates.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("../customize/api", () => ({ getUpdateStatus: vi.fn() }));
vi.mock("./clipboard", () => ({ copyText: vi.fn(async () => true) }));

import { getUpdateStatus } from "../customize/api";
import { copyText } from "./clipboard";
import {
  UPDATE_COMMAND,
  bootWhatsNew,
  compareVersions,
  newsT,
  notesBetween,
  paintUpdateBanner,
  previousVersion,
  runningVersion,
  showPointers,
} from "./whats-new";
import { WHATS_NEW } from "./whats-new-data";

type Fake = {
  tagName: string;
  className: string;
  textContent: string;
  title: string;
  type: string;
  id: string;
  children: Fake[];
  attrs: Record<string, string>;
  style: Record<string, string>;
  listeners: Record<string, (e: unknown) => void>;
  onclick: (() => void) | null;
  isConnected: boolean;
  classList: { add: (c: string) => void; remove: (c: string) => void; contains: (c: string) => boolean };
  appendChild: (c: Fake) => Fake;
  setAttribute: (n: string, v: string) => void;
  hasAttribute: (n: string) => boolean;
  addEventListener: (t: string, fn: (e: unknown) => void) => void;
  querySelector: () => null;
  querySelectorAll: () => Fake[];
  remove: () => void;
  getBoundingClientRect?: () => { top: number; bottom: number; left: number; width: number; height: number };
  innerHTML: string;
};

function fake(tag = "div"): Fake {
  const classes = (): string[] => node.className.split(/\s+/).filter(Boolean);
  const node: Fake = {
    tagName: tag.toUpperCase(),
    className: "",
    textContent: "",
    title: "",
    type: "",
    id: "",
    children: [],
    attrs: {},
    style: {},
    listeners: {},
    onclick: null,
    isConnected: true,
    classList: {
      add: (c) => {
        if (!classes().includes(c)) node.className = [...classes(), c].join(" ");
      },
      remove: (c) => {
        node.className = classes()
          .filter((x) => x !== c)
          .join(" ");
      },
      contains: (c) => classes().includes(c),
    },
    appendChild(c) {
      node.children.push(c);
      return c;
    },
    setAttribute(n, v) {
      node.attrs[n] = v;
    },
    hasAttribute: (n) => n in node.attrs,
    addEventListener(t, fn) {
      node.listeners[t] = fn;
    },
    querySelector: () => null,
    querySelectorAll: () => [],
    remove() {
      node.isConnected = false;
    },
    get innerHTML() {
      return "";
    },
    set innerHTML(_v: string) {
      node.children.length = 0;
    },
  };
  return node;
}

function text(n: Fake): string {
  return [n.textContent, ...n.children.map(text)].join(" ");
}

let store: Map<string, string>;
let body: Fake;
let target: Fake | null;

beforeEach(() => {
  store = new Map();
  body = fake("body");
  target = null;
  vi.stubGlobal("localStorage", {
    getItem: (k: string) => store.get(k) ?? null,
    setItem: (k: string, v: string) => void store.set(k, v),
  });
  vi.stubGlobal("document", {
    body,
    activeElement: null,
    createElement: (tag: string) => fake(tag),
    querySelector: () => target,
    getElementById: () => null,
    contains: () => true,
  });
  vi.stubGlobal("requestAnimationFrame", () => 0);
  vi.stubGlobal("window", { innerWidth: 1024 });
  vi.mocked(getUpdateStatus).mockReset();
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("versions", () => {
  it("compare as dotted numbers", () => {
    expect(compareVersions("1.0.10", "1.0.9")).toBe(1);
    expect(compareVersions("1.0.2", "1.0.2")).toBe(0);
    expect(compareVersions("1.0.2", "1.1")).toBe(-1);
    expect(compareVersions("1.1.0-rc1", "1.1.0")).toBe(0);
  });

  it("pick the notes after the version last run and up to the one running", () => {
    const data = { "1.0.3": { items: [] }, "1.1.0": { items: [] }, "2.0.0": { items: [] } };
    expect(notesBetween("1.0.2", "1.1.0", data).map(([v]) => v)).toEqual(["1.1.0", "1.0.3"]);
    expect(notesBetween("1.1.0", "1.1.0", data)).toEqual([]);
  });

  it("are read from /health", async () => {
    const fetcher = vi.fn(async () => ({ ok: true, json: async () => ({ version: "1.0.3" }) }));
    expect(await runningVersion(fetcher as unknown as typeof fetch)).toBe("1.0.3");
    expect(fetcher).toHaveBeenCalledWith("/health", { credentials: "same-origin" });
    expect(await runningVersion((async () => ({ ok: false })) as unknown as typeof fetch)).toBeNull();
  });
});

describe("the what's-new sheet", () => {
  it("is not shown to a brand-new browser, which just records the version", async () => {
    expect(previousVersion()).toBe("");
    expect(await bootWhatsNew("9.9.9")).toBe(false);
    expect(store.get("os-seen-version")).toBe("9.9.9");
    expect(body.children).toHaveLength(0);
  });

  it("shows the notes once after an upgrade, and a browser used before counts as one", async () => {
    store.set("os-lang", "en"); // used the workbench before versions were recorded
    expect(previousVersion()).toBe("0");
    const shown = bootWhatsNew("1.0.3");
    await Promise.resolve();
    await Promise.resolve();
    const modal = body.children.find((n) => n.className.includes("whats-new-modal"))!;
    expect(modal.attrs.role).toBe("dialog");
    expect(text(modal)).toContain(newsT("whatsNew.title", "1.0.3"));
    expect(text(modal)).toContain(WHATS_NEW["1.0.3"]!.items[0]!.en);
    expect(store.get("os-seen-version")).toBe("1.0.3"); // recorded before it is dismissed
    modal.listeners.keydown!({ key: "Escape", preventDefault: () => undefined, stopPropagation: () => undefined });
    expect(await shown).toBe(true);
    expect(modal.isConnected).toBe(false);
    expect(await bootWhatsNew("1.0.3")).toBe(false); // a reload: not again
  });

  it("points once at a control that moved, beside it", () => {
    target = fake("button");
    target.getBoundingClientRect = () => ({ top: 10, bottom: 40, left: 20, width: 100, height: 30 });
    const notes = notesBetween("1.0.2", "1.0.3");
    expect(showPointers(notes)).toBe(true);
    const bubble = body.children.find((n) => n.className === "coach-pointer")!;
    expect(bubble.style.top).toBe("48px");
    bubble.children[1]!.onclick!();
    expect(bubble.isConnected).toBe(false);
    expect(JSON.parse(store.get("os-pointers-seen")!)).toEqual(["lab-tab-moved"]);
    expect(showPointers(notes)).toBe(false);
  });
});

describe("the update-available line", () => {
  function status(channel: string, latest = "1.1.0") {
    return {
      running: "1.0.2",
      channel: { id: channel, refusal_text_key: "", refusal_command: [] },
      check: { status: "update_available", latest } as never,
      apply_available: false as const,
    };
  }

  it("gives the CLI command on a checkout or venv, copies it, and is dismissed per version", async () => {
    vi.mocked(getUpdateStatus).mockResolvedValue(status("venv"));
    const host = fake("div");
    host.className = "update-banner hidden";
    expect(await paintUpdateBanner(host as unknown as HTMLElement)).toBe(true);
    expect(host.classList.contains("hidden")).toBe(false);
    expect(text(host)).toContain(newsT("news.update.banner", "1.1.0", "1.0.2"));
    const cmd = host.children.find((n) => n.tagName === "CODE")!;
    expect(cmd.textContent).toBe(UPDATE_COMMAND);
    host.children.find((n) => n.tagName === "BUTTON" && n.textContent === newsT("news.update.copy"))!.onclick!();
    expect(copyText).toHaveBeenCalledWith("openai4s update --apply");
    host.children.at(-1)!.onclick!(); // dismiss
    expect(host.classList.contains("hidden")).toBe(true);
    expect(await paintUpdateBanner(host as unknown as HTMLElement)).toBe(false);
    vi.mocked(getUpdateStatus).mockResolvedValue(status("venv", "1.2.0"));
    expect(await paintUpdateBanner(host as unknown as HTMLElement)).toBe(true); // a newer one shows again
  });

  it("gives the install's own procedure elsewhere, and says nothing without a cached answer", async () => {
    vi.mocked(getUpdateStatus).mockResolvedValue(status("container"));
    const host = fake("div");
    expect(await paintUpdateBanner(host as unknown as HTMLElement)).toBe(true);
    expect(host.children.some((n) => n.tagName === "CODE")).toBe(false);
    vi.mocked(getUpdateStatus).mockResolvedValue({ ...status("venv"), check: null });
    expect(await paintUpdateBanner(fake("div") as unknown as HTMLElement)).toBe(false);
    vi.mocked(getUpdateStatus).mockRejectedValue(new Error("admin only"));
    expect(await paintUpdateBanner(fake("div") as unknown as HTMLElement)).toBe(false);
  });
});
