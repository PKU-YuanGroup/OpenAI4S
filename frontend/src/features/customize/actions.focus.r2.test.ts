/**
 * R2-23: Settings opened on a tab other than the first -- a "Network
 * settings" link, a failure card's "Open model settings" -- showed that tab
 * and put keyboard focus on General, the first control in the dialog. Enter
 * or Space then switched to General and lost the page the link had opened.
 * The shown tab now carries the mark the modal focuses on open
 * (`[data-autofocus]`, chrome/modal.ts), and no other tab does.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

class Tab {
  dataset: Record<string, string>;
  attrs = new Map<string, string>();
  classes = new Set<string>();
  classList = {
    toggle: (name: string, on: boolean) => (on ? this.classes.add(name) : this.classes.delete(name)),
  };
  constructor(tab: string) {
    this.dataset = { tab };
  }
  setAttribute(name: string, value: string): void {
    this.attrs.set(name, value);
  }
  removeAttribute(name: string): void {
    this.attrs.delete(name);
  }
}

const mocks = vi.hoisted(() => ({ open: vi.fn(), close: vi.fn() }));
vi.mock("./host", () => ({ openCustomizeDom: mocks.open, closeCustomizeDom: mocks.close }));
vi.mock("./load", () => ({ beginCustomizeLoad: vi.fn() }));

import { custTab, openCust } from "./actions";
import { customizeOpen, customizeTab } from "./state";

let tabs: Tab[] = [];
const marked = (): string[] => tabs.filter((tab) => tab.attrs.has("data-autofocus")).map((tab) => tab.dataset.tab!);

beforeEach(() => {
  tabs = ["general", "skills", "permissions", "network", "models"].map((name) => new Tab(name));
  vi.stubGlobal("document", { querySelectorAll: (sel: string) => (sel === ".cust-tab" ? tabs : []) });
  mocks.open.mockClear();
});

afterEach(() => {
  vi.unstubAllGlobals();
  customizeOpen.value = false;
  customizeTab.value = "general";
});

describe("the tab Settings opens on takes the focus (R2-23)", () => {
  it("marks the shown tab, and only it, for the modal's first focus", () => {
    openCust("network");
    expect(customizeTab.value).toBe("network");
    expect(marked()).toEqual(["network"]);
    // The mark is in place before the modal's deferred focus runs: it is set
    // in the same call that opens the dialog.
    expect(mocks.open).toHaveBeenCalledTimes(1);
    expect(tabs.find((tab) => tab.dataset.tab === "network")!.attrs.get("aria-selected")).toBe("true");
  });

  it("follows the tab when it changes, so a reopen focuses where the reader was", () => {
    openCust("network");
    custTab("models");
    expect(marked()).toEqual(["models"]);
  });

  it("opened with no tab, it is General as before", () => {
    openCust();
    expect(marked()).toEqual(["general"]);
  });
});
