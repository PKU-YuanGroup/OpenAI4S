/**
 * G-41: the `#` session picker groups its rows by project and says when each
 * session was last active and what state it is in.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("./api", () => ({ api: vi.fn(), apiErrorText: (e: unknown) => String(e) }));

import { approvalCopy } from "../messages/approval";
import { t } from "../../i18n";
import { api } from "./api";
import { dashCopy } from "./copy";
import {
  OTHER_SESSIONS_TTL_MS,
  otherProjectSessions,
  resetPickerSessions,
  sessionPickerItems,
  sessionStateLabel,
} from "./picker";

const PROJECTS = [
  { project_id: "p-here", name: "Here" },
  { project_id: "p-there", name: "Growth assay" },
];

beforeEach(() => {
  resetPickerSessions();
  vi.mocked(api).mockReset();
});

afterEach(() => {
  vi.useRealTimers();
});

describe("the # picker's rows", () => {
  it("lists this project first, then the other projects named with their project", () => {
    const items = sessionPickerItems(
      [
        { id: "a", name: "Fit the curve", running: true, project_id: "p-here" },
        { id: "b", name: "Clean the table", status: "done", project_id: "p-here" },
      ],
      [
        { id: "a", name: "Fit the curve", project_id: "p-here" },
        { id: "c", name: "Plate reader", status: "failed", project_id: "p-there" },
        { id: "d", name: "Same project, older", project_id: "p-here" },
        { id: "e", name: "A child", parent_frame_id: "c", project_id: "p-there" },
      ],
      "p-here",
      PROJECTS,
    );
    expect(items.map((item) => item.insert)).toEqual(["Fit the curve", "Clean the table", "Plate reader"]);
    expect(items.map((item) => item.group)).toEqual([
      dashCopy("picker.thisProject"),
      dashCopy("picker.thisProject"),
      dashCopy("picker.otherProjects"),
    ]);
    expect(items[0]!.sub).toContain(t("dash.badge.running"));
    expect(items[1]!.sub).toContain(dashCopy("dash.status.done"));
    expect(items[2]!.sub.startsWith("Growth assay · ")).toBe(true);
    expect(items[2]!.sub).toContain(dashCopy("dash.status.failed"));
  });

  it("names the state a session is in", () => {
    expect(sessionStateLabel({ running: true, awaiting_approval: true })).toBe(approvalCopy("badge"));
    expect(sessionStateLabel({ running: true })).toBe(t("dash.badge.running"));
    expect(sessionStateLabel({ status: "cancelled" })).toBe(dashCopy("dash.status.cancelled"));
    // R2-21: a turn the app's restart ended is "Interrupted", not "Failed".
    expect(sessionStateLabel({ status: "failed" })).toBe(dashCopy("dash.status.failed"));
    expect(sessionStateLabel({ status: "failed", status_reason: "daemon_restart" })).toBe(
      dashCopy("dash.status.interrupted"),
    );
    expect(sessionStateLabel({})).toBe("");
  });
});

describe("the other projects' sessions", () => {
  it("are read once a minute, not on every keystroke", async () => {
    vi.mocked(api).mockResolvedValue({ frames: [{ id: "c", name: "Plate reader", project_id: "p-there" }] });
    const now = Date.now();
    expect((await otherProjectSessions(now)).map((f) => f.id)).toEqual(["c"]);
    await otherProjectSessions(now + 1000);
    expect(api).toHaveBeenCalledTimes(1);
    expect(api).toHaveBeenCalledWith("/frames?limit=50");
    await otherProjectSessions(now + OTHER_SESSIONS_TTL_MS + 1000);
    expect(api).toHaveBeenCalledTimes(2);
  });

  it("are left out when the read fails or is slow", async () => {
    vi.mocked(api).mockRejectedValueOnce(new Error("daemon restarting"));
    expect(await otherProjectSessions()).toEqual([]);
    vi.useFakeTimers();
    vi.mocked(api).mockReturnValue(new Promise(() => undefined));
    const slow = otherProjectSessions(Date.now(), 50);
    await vi.advanceTimersByTimeAsync(60);
    expect(await slow).toEqual([]);
  });
});

describe("the picker's group headings", () => {
  it("head each group, and the highlight still lands on the right row", async () => {
    type Node = {
      id: string;
      className: string;
      textContent: string;
      children: Node[];
      attrs: Record<string, string>;
      classList: { add: () => void; remove: () => void };
      appendChild: (c: Node) => Node;
      setAttribute: (n: string, v: string) => void;
      scrollIntoView?: () => void;
      scrolled?: boolean;
      set innerHTML(v: string);
    };
    const make = (): Node => {
      const node: Node = {
        id: "",
        className: "",
        textContent: "",
        children: [],
        attrs: {},
        classList: { add: () => undefined, remove: () => undefined },
        appendChild(c) {
          node.children.push(c);
          return c;
        },
        setAttribute(n, v) {
          node.attrs[n] = v;
        },
        scrollIntoView() {
          node.scrolled = true;
        },
        set innerHTML(_v: string) {
          node.children.length = 0;
        },
      };
      return node;
    };
    const body = make();
    vi.stubGlobal("document", { body, createElement: () => make(), getElementById: () => null });
    try {
      const { ac, acRender } = await import("../autocomplete/composer");
      ac.trigger = "#";
      ac.items = [
        { label: "Fit", insert: "Fit", sub: "", group: "This project" },
        { label: "Plate", insert: "Plate", sub: "", group: "Other projects" },
      ];
      ac.idx = 1;
      acRender();
      const list = body.children[0]!.children[0]!;
      expect(list.children.map((n) => n.className)).toEqual(["ac-group", "ac-item", "ac-group", "ac-item on"]);
      expect(list.children[0]!.attrs.role).toBe("presentation");
      expect(list.children[3]!.scrolled).toBe(true);
      ac.items = [];
    } finally {
      vi.unstubAllGlobals();
    }
  });
});
