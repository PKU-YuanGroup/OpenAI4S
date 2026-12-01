/**
 * G-38: a per-session read cursor kept in this browser: "N new since you were
 * here", jump to where you left off, jump to your last message.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { historyLoad, openedFrameId } from "../../stores/session";
import { resetStoreFields } from "../../stores/signal-field";
import { _messagesFollow } from "../../stores/ui";

type Row = {
  dataset: Record<string, string>;
  className: string;
  top: number;
  scrolled: number;
  getBoundingClientRect: () => { top: number; bottom: number };
  scrollIntoView: () => void;
};

function row(id: string, top: number, user = false): Row {
  const node: Row = {
    dataset: { messageId: id },
    className: user ? "msg user" : "msg assistant",
    top,
    scrolled: 0,
    getBoundingClientRect: () => ({ top: node.top, bottom: node.top + 50 }),
    scrollIntoView: () => {
      node.scrolled += 1;
    },
  };
  return node;
}

type Node = {
  tagName: string;
  className: string;
  textContent: string;
  title: string;
  type: string;
  children: Node[];
  attrs: Record<string, string>;
  onclick: (() => void) | null;
  classList: { add: (c: string) => void; remove: (c: string) => void; contains: (c: string) => boolean };
  appendChild: (c: Node) => Node;
  setAttribute: (n: string, v: string) => void;
  innerHTML: string;
};

function node(tag = "div", cls = ""): Node {
  const out: Node = {
    tagName: tag.toUpperCase(),
    className: cls,
    textContent: "",
    title: "",
    type: "",
    children: [],
    attrs: {},
    onclick: null,
    classList: {
      add: (c) => {
        if (!out.className.split(" ").includes(c)) out.className = (out.className + " " + c).trim();
      },
      remove: (c) => {
        out.className = out.className
          .split(" ")
          .filter((x) => x && x !== c)
          .join(" ");
      },
      contains: (c) => out.className.split(" ").includes(c),
    },
    appendChild(c) {
      out.children.push(c);
      return c;
    },
    setAttribute(n, v) {
      out.attrs[n] = v;
    },
    get innerHTML() {
      return "";
    },
    set innerHTML(_v: string) {
      out.children.length = 0;
    },
  };
  return out;
}

let rows: Row[] = [];
let bar: Node;
let store: Map<string, string>;
let visibility = "visible";

function host() {
  return {
    getBoundingClientRect: () => ({ top: 0, bottom: 500 }),
    querySelectorAll: (sel: string) =>
      sel.includes(".msg.user") ? rows.filter((r) => r.className.includes("user")) : rows,
    addEventListener: vi.fn(),
  };
}

beforeEach(() => {
  resetStoreFields();
  rows = [];
  bar = node("div", "read-cursor hidden");
  store = new Map();
  visibility = "visible";
  const messages = host();
  vi.stubGlobal("localStorage", {
    getItem: (k: string) => store.get(k) ?? null,
    setItem: (k: string, v: string) => void store.set(k, v),
  });
  vi.stubGlobal("document", {
    get visibilityState() {
      return visibility;
    },
    querySelector: (sel: string) => (sel === "#messages" ? messages : sel === "#read-cursor" ? bar : null),
    createElement: (tag: string) => node(tag),
    addEventListener: vi.fn(),
  });
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

function texts(n: Node): string[] {
  return [n.textContent, ...n.children.flatMap(texts)].filter(Boolean);
}

describe("the read cursor", () => {
  it("counts what is new since the cursor and offers both jumps", async () => {
    const { readT, showReadBanner, writeCursor } = await import("./read-cursor");
    rows = [row("m1", 0, true), row("m2", 100), row("m3", 200, true), row("m4", 300), row("m5", 400)];
    writeCursor("f1", "m2");
    expect(showReadBanner("f1")).toBe(3);
    expect(bar.classList.contains("hidden")).toBe(false);
    expect(texts(bar)).toEqual([readT("read.new", 3), readT("read.jump"), readT("read.mine"), "×"]);

    _messagesFollow.value = true;
    bar.children[1]!.onclick!(); // where you left off: the first unread row
    expect(rows[2]!.scrolled).toBe(1);
    expect(_messagesFollow.value).toBe(false);
    expect(bar.classList.contains("hidden")).toBe(true);

    showReadBanner("f1");
    bar.children[2]!.onclick!(); // my last message
    expect(rows[2]!.scrolled).toBe(2);
  });

  it("shows nothing on a first visit, when nothing is new, or when the cursor's row is not loaded", async () => {
    const { showReadBanner, writeCursor } = await import("./read-cursor");
    rows = [row("m1", 0), row("m2", 100)];
    expect(showReadBanner("f1")).toBe(0);
    writeCursor("f1", "m2");
    expect(showReadBanner("f1")).toBe(0);
    writeCursor("f1", "older-page");
    expect(showReadBanner("f1")).toBe(0);
    expect(bar.classList.contains("hidden")).toBe(true);
  });

  it("moves only forward, to the last row on screen, and not while the page is hidden", async () => {
    const { noteRead, readCursor, writeCursor } = await import("./read-cursor");
    rows = [row("m1", 0), row("m2", 200), row("m3", 450), row("m4", 700)];
    noteRead("f1");
    expect(readCursor("f1")).toBe("m3"); // m4 starts below the visible bottom
    writeCursor("f1", "m4");
    noteRead("f1");
    expect(readCursor("f1")).toBe("m4"); // scrolling back up does not unread
    rows.push(row("m5", 480));
    visibility = "hidden";
    noteRead("f1");
    expect(readCursor("f1")).toBe("m4");
  });

  it("keeps at most the newest sessions and survives blocked storage", async () => {
    const { MAX_CURSORS, readCursor, writeCursor } = await import("./read-cursor");
    for (let i = 0; i < MAX_CURSORS + 5; i += 1) writeCursor(`f${i}`, "m1", 1000 + i);
    expect(readCursor("f0")).toBeNull();
    expect(readCursor(`f${MAX_CURSORS + 4}`)).toBe("m1");
    vi.stubGlobal("localStorage", {
      getItem: () => {
        throw new Error("blocked");
      },
      setItem: () => {
        throw new Error("blocked");
      },
    });
    expect(() => writeCursor("f1", "m1")).not.toThrow();
    expect(readCursor("f1")).toBeNull();
  });

  it("shows the banner when a session's history has loaded", async () => {
    vi.useFakeTimers();
    const { bindReadCursor, readCursor, writeCursor } = await import("./read-cursor");
    rows = [row("m1", 0), row("m2", 100), row("m3", 200)];
    writeCursor("f9", "m1");
    bindReadCursor();
    openedFrameId.value = "f9";
    historyLoad.value = {
      fid: "f9",
      generation: 41,
      status: "loaded",
      errors: {},
      deferred: false,
      messagesLoaded: true,
      stepsLoaded: true,
      runStateLoaded: true,
      superseded: false,
    };
    expect(bar.classList.contains("hidden")).toBe(false);
    await vi.advanceTimersByTimeAsync(1000);
    expect(readCursor("f9")).toBe("m3"); // the open view counts as read
  });
});
