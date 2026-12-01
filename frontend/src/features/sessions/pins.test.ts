/**
 * G-37: pin a session; pinned sessions sit in their own group at the top of
 * the sidebar, from every project, and only there.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("./api", () => ({ api: vi.fn(), apiErrorText: String }));

import { _sessionScope, project, sessions } from "../../stores/session";
import { resetStoreFields } from "../../stores/signal-field";
import { api } from "./api";
import { renderSessions } from "./load";
import { isPinned, loadPins, pinnedForSidebar, pinnedRows, pinsT, setPinned } from "./pins";

class FakeNode {
  tagName = "DIV";
  children: FakeNode[] = [];
  className = "";
  textContent = "";
  tabIndex = -1;
  style: Record<string, string> = {};
  dataset: Record<string, string> = {};
  set innerHTML(_value: string) {
    this.children = [];
  }
  appendChild(child: FakeNode) {
    if (child.tagName === "FRAGMENT") this.children.push(...child.children);
    else this.children.push(child);
    return child;
  }
  setAttribute() {}
  getAttribute() {
    return null;
  }
  addEventListener() {}
  querySelectorAll() {
    return [];
  }
}

let list: FakeNode;

beforeEach(() => {
  resetStoreFields();
  pinnedRows.value = [];
  list = new FakeNode();
  vi.stubGlobal("document", {
    querySelector: (selector: string) => (selector === "#session-list" ? list : null),
    createElement: () => new FakeNode(),
    createDocumentFragment: () => {
      const frag = new FakeNode();
      frag.tagName = "FRAGMENT";
      return frag;
    },
  });
  vi.mocked(api).mockReset();
  project.value = "P";
  _sessionScope.value = "P";
});

afterEach(() => {
  vi.unstubAllGlobals();
});

/** The sidebar's rows as "label" / session-name lines, in order. */
function sidebar(): string[] {
  return list.children.map((node) =>
    node.className.includes("side-label") ? `[${node.textContent}]` : node.children.find((c) => c.className === "s-name")?.textContent || "",
  );
}

describe("pinned sessions", () => {
  it("are read from the daemon and changed through it", async () => {
    vi.mocked(api).mockResolvedValueOnce({ pinned: [{ id: "f2", name: "Plate reader", project_id: "Q" }] });
    await loadPins();
    expect(isPinned("f2")).toBe(true);
    vi.mocked(api).mockResolvedValueOnce({ pinned: [] });
    await setPinned("f2", false);
    expect(api).toHaveBeenLastCalledWith("/session-pins/f2", { method: "DELETE" });
    expect(isPinned("f2")).toBe(false);
    vi.mocked(api).mockResolvedValueOnce({ pinned: [{ id: "a b", name: "x" }] });
    await setPinned("a b", true);
    expect(api).toHaveBeenLastCalledWith("/session-pins/a%20b", { method: "PUT" });
  });

  it("keep the rows on screen when a read fails", async () => {
    pinnedRows.value = [{ id: "f1", name: "Fit" }];
    vi.mocked(api).mockRejectedValueOnce(new Error("offline"));
    await loadPins();
    expect(isPinned("f1")).toBe(true);
  });

  it("use the open project's live row where the sidebar has one", () => {
    pinnedRows.value = [
      { id: "f1", name: "Fit", project_id: "P" },
      { id: "f9", name: "Elsewhere", project_id: "Q" },
    ];
    const rows = pinnedForSidebar([{ id: "f1", name: "Fit", running: true, project_id: "P" }]);
    expect(rows.map((r) => [r.id, !!r.running])).toEqual([
      ["f1", true],
      ["f9", false],
    ]);
  });

  it("sit in their own group at the top of the sidebar, and only there", () => {
    const now = new Date().toISOString();
    sessions.value = [
      { id: "f1", name: "Fit", project_id: "P", updated_at: now },
      { id: "f2", name: "Clean", project_id: "P", updated_at: now },
    ];
    pinnedRows.value = [
      { id: "f9", name: "Elsewhere", project_id: "Q" },
      { id: "f2", name: "Clean", project_id: "P" },
    ];
    renderSessions();
    const shown = sidebar();
    expect(shown.slice(0, 3)).toEqual([`[${pinsT("pins.group")}]`, "Elsewhere", "Clean"]);
    expect(shown.filter((line) => line === "Clean")).toHaveLength(1);
    expect(shown).toContain("Fit");
  });

  it("show the group even when the open project has no session of its own", () => {
    sessions.value = [];
    pinnedRows.value = [{ id: "f9", name: "Elsewhere", project_id: "Q" }];
    renderSessions();
    expect(sidebar().slice(0, 2)).toEqual([`[${pinsT("pins.group")}]`, "Elsewhere"]);
  });
});
