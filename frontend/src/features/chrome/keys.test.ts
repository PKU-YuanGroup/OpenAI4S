/**
 * G-40: pickers and the palette say their keys at the bottom, and a list of
 * every shortcut is reachable from the palette.
 */
import { afterEach, describe, expect, it, vi } from "vitest";

type Fake = {
  tagName: string;
  className: string;
  textContent: string;
  innerHTML: string;
  id: string;
  type?: string;
  value?: string;
  children: Fake[];
  attrs: Record<string, string>;
  listeners: Record<string, (e: unknown) => void>;
  classList: { add: (c: string) => void; remove: (c: string) => void; contains: (c: string) => boolean };
  style: Record<string, string>;
  isConnected: boolean;
  appendChild: (child: Fake) => Fake;
  setAttribute: (name: string, value: string) => void;
  hasAttribute: (name: string) => boolean;
  addEventListener: (type: string, fn: (e: unknown) => void) => void;
  querySelector: () => null;
  querySelectorAll: () => Fake[];
  remove: () => void;
  focus: () => void;
};

const made: Fake[] = [];

function fake(tag: string): Fake {
  const classes = (): string[] => node.className.split(/\s+/).filter(Boolean);
  const node: Fake = {
    tagName: tag.toUpperCase(),
    className: "",
    textContent: "",
    innerHTML: "",
    id: "",
    children: [],
    attrs: {},
    listeners: {},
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
    style: {},
    isConnected: true,
    appendChild(child) {
      node.children.push(child);
      return child;
    },
    setAttribute(name, value) {
      node.attrs[name] = value;
    },
    hasAttribute: (name) => name in node.attrs,
    addEventListener(type, fn) {
      node.listeners[type] = fn;
    },
    querySelector: () => null,
    querySelectorAll: () => [],
    remove() {
      node.isConnected = false;
    },
    focus: () => undefined,
  };
  made.push(node);
  return node;
}

function text(node: Fake): string {
  return node.textContent + node.children.map(text).join("");
}

function find(node: Fake, cls: string): Fake | null {
  if (node.className.split(/\s+/).includes(cls)) return node;
  for (const child of node.children) {
    const hit = find(child, cls);
    if (hit) return hit;
  }
  return null;
}

function stubDocument(): { body: Fake } {
  const body = fake("body");
  vi.stubGlobal("document", {
    body,
    activeElement: null,
    createElement: (tag: string) => fake(tag),
    getElementById: () => null,
    contains: () => true,
  });
  vi.stubGlobal("requestAnimationFrame", () => 0);
  vi.stubGlobal("window", {});
  vi.stubGlobal("fetch", vi.fn(() => new Promise(() => undefined)));
  return { body };
}

afterEach(() => {
  made.length = 0;
  vi.unstubAllGlobals();
});

describe("key hints", () => {
  it("name ⌘ on a Mac and Ctrl elsewhere", async () => {
    const { isMacLike, modKey } = await import("./keys");
    expect(isMacLike({ platform: "MacIntel" })).toBe(true);
    expect(isMacLike({ platform: "Win32", userAgent: "Windows NT" })).toBe(false);
    expect(modKey(true)).toBe("⌘");
    expect(modKey(false)).toBe("Ctrl");
  });

  it("sit at the bottom of the palette, one <kbd> per key", async () => {
    stubDocument();
    const { closePalette, openPalette } = await import("./palette");
    const { cmdT } = await import("./commands-copy");
    closePalette();
    openPalette();
    const box = made.find((node) => node.className === "palette")!;
    const foot = box.children.at(-1)!;
    expect(foot.className).toBe("palette-foot");
    const row = foot.children[0]!;
    expect(row.attrs["aria-hidden"]).toBe("true");
    const keys = row.children.map((item) => item.children[0]!);
    expect(keys.every((key) => key.tagName === "KBD")).toBe(true);
    expect(keys.map((key) => key.textContent)[0]).toBe("↑↓");
    expect(keys.map((key) => key.textContent)).toContain("↵");
    expect(keys.map((key) => key.textContent).at(-1)).toBe("esc");
    expect(text(foot)).toContain(cmdT("keys.navigate"));
    expect(text(foot)).toContain(cmdT("keys.close"));
    closePalette();
  });

  it("sit at the bottom of the composer's pickers", async () => {
    const { body } = stubDocument();
    const { ac, acRender } = await import("../autocomplete/composer");
    ac.items = [{ label: "fit.csv", insert: "fit.csv", sub: "" }];
    ac.trigger = "@";
    ac.idx = 0;
    acRender();
    const popup = body.children.find((node) => node.id === "composer-ac")!;
    const keys = popup.children.at(-1)!;
    expect(keys.className).toBe("ac-keys");
    expect(keys.children.map((item) => item.children[0]!.textContent)).toEqual(["↑↓", "↵ / Tab", "esc"]);
    ac.items = [];
  });
});

describe("the shortcuts list", () => {
  it("lists the keys the workbench binds", async () => {
    const { shortcutGroups } = await import("./shortcuts");
    const rows = shortcutGroups("⌘").flatMap((group) => group.rows.map((row) => row.keys.join("+")));
    for (const bound of ["⌘+K", "⌘+B", "⌘+⇧+L", "esc", "↵", "⇧+↵", "@", "#", "/", "⌘+↵", "Tab"]) {
      expect(rows).toContain(bound);
    }
  });

  it("opens from the palette as a dialog, once, and closes on Escape", async () => {
    const { body } = stubDocument();
    const { palActions } = await import("./palette");
    const { cmdT } = await import("./commands-copy");
    const command = palActions().find((item) => item.label === cmdT("cmd.shortcuts"));
    expect(command).toBeTruthy();
    command!.run();
    const modal = body.children.find((node) => node.className.includes("shortcuts-modal"))!;
    expect(modal.attrs.role).toBe("dialog");
    expect(modal.attrs["aria-modal"]).toBe("true");
    expect(text(modal)).toContain(cmdT("shortcuts.palette"));
    expect(find(modal, "shortcuts-list")).not.toBeNull();

    const { openShortcuts } = await import("./shortcuts");
    expect(openShortcuts()).toBe(false); // already open

    modal.listeners.keydown!({ key: "Escape", preventDefault: () => undefined, stopPropagation: () => undefined });
    expect(modal.isConnected).toBe(false);
    expect(openShortcuts()).toBe(true);
  });
});
