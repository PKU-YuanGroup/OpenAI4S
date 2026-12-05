/**
 * H-79: "Continue in a new session" in the Send menu. The draft goes to
 * `/frames/{id}/continuation`; the new session it returns is opened, and its
 * first row is a note linking back to the session it came from.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const wsMock = vi.hoisted(() => ({ sub: vi.fn(), unsub: vi.fn() }));
const loadMock = vi.hoisted(() => ({ loadSessions: vi.fn(async () => {}) }));
vi.mock("../ws/connect", () => wsMock);
vi.mock("../sessions/load", () => loadMock);

import { setLang } from "../../i18n/runtime";
import { currentId, project } from "../../stores/session";
import { resetStoreFields } from "../../stores/signal-field";
import { sendMenuItems } from "../send/sendMenu";
import { binds } from "../sessions/binds";
import { lastStoredTurnKey, renderStored } from "./list";

type FakeEl = Record<string, unknown> & {
  value: string;
  children: FakeEl[];
  textContent: string;
  className: string;
  dataset: Record<string, string>;
};

function fakeEl(tag = "div"): FakeEl {
  const node: FakeEl = {
    tagName: tag.toUpperCase(),
    classList: { add: () => {}, remove: () => {}, toggle: () => {}, contains: () => false },
    className: "",
    value: "",
    children: [],
    dataset: {},
    style: {},
    innerHTML: "",
    textContent: "",
    appendChild(child: FakeEl) {
      node.children.push(child);
      return child;
    },
    remove() {},
    focus() {},
    setAttribute() {},
    removeAttribute() {},
    querySelector: () => null,
    querySelectorAll: () => [],
    addEventListener() {},
    scrollTo() {},
  };
  return node;
}

function find(node: FakeEl, className: string): FakeEl | undefined {
  if (String(node.className).split(" ").includes(className)) return node;
  for (const child of node.children || []) {
    const hit = find(child, className);
    if (hit) return hit;
  }
  return undefined;
}

const nodes: Record<string, FakeEl> = {};
let posted: Array<{ path: string; body: Record<string, unknown> }> = [];
let reply: Record<string, unknown> = {};
const opened = vi.fn();

beforeEach(async () => {
  await setLang("en");
  resetStoreFields();
  for (const id of ["composer", "messages", "composer-hint", "cancel-btn", "send-btn", "workspace"]) {
    nodes[id] = fakeEl();
  }
  vi.stubGlobal("document", {
    querySelector: (sel: string) => nodes[sel.replace(/^#/, "")] ?? null,
    querySelectorAll: () => [],
    getElementById: (id: string) => nodes[id] ?? null,
    createElement: (tag: string) => fakeEl(tag),
    createElementNS: () => fakeEl(),
    createTextNode: (text: string) => ({ text }),
    documentElement: fakeEl(),
    body: fakeEl(),
  });
  vi.stubGlobal("window", {});
  posted = [];
  reply = { ok: true, frame_id: "frame_2", project_id: "proj_1", from_frame_id: "frame_1", sent: true };
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    const path = String(url).replace("/api/v1", "");
    if (init?.method === "POST") posted.push({ path, body: JSON.parse(String(init.body || "{}")) });
    return Promise.resolve({ ok: true, status: 200, text: () => Promise.resolve(JSON.stringify(reply)) });
  });
  opened.mockReset();
  binds.openConversation = opened;
  currentId.value = "frame_1";
  project.value = "proj_1";
});

afterEach(() => {
  vi.unstubAllGlobals();
});

const hintText = () => (nodes["composer-hint"]!.children as FakeEl[]).map((c) => c.textContent).join("");

describe("Continue in a new session (H-79)", () => {
  it("is offered in the Send menu and refuses an empty draft", () => {
    const items = sendMenuItems(() => undefined);
    const item = items.find((entry) => entry.label === "Continue in a new session")!;
    expect(item.desc).toContain("summary of this one");
    nodes.composer!.value = "   ";
    item.onClick!();
    expect(posted).toEqual([]);
    expect(hintText()).toContain("Type what the new session should do first");
  });

  it("sends the draft, opens the new session and clears the composer", async () => {
    nodes.composer!.value = "Compare plate 3 with plate 4";
    const item = sendMenuItems(() => undefined).find((entry) => entry.label === "Continue in a new session")!;
    item.onClick!();
    await vi.waitFor(() => expect(opened).toHaveBeenCalledTimes(1));
    expect(posted).toEqual([
      { path: "/frames/frame_1/continuation", body: { message: "Compare plate 3 with plate 4" } },
    ]);
    expect(opened).toHaveBeenCalledWith("frame_2", "proj_1");
    expect(nodes.composer!.value).toBe("");
  });

  it("keeps the draft and says so when the new session did not take it", async () => {
    reply = { ...reply, sent: false, error: "no model" };
    nodes.composer!.value = "Compare plate 3 with plate 4";
    sendMenuItems(() => undefined).find((entry) => entry.label === "Continue in a new session")!.onClick!();
    await vi.waitFor(() => expect(opened).toHaveBeenCalledTimes(1));
    expect(nodes.composer!.value).toBe("Compare plate 3 with plate 4");
    expect(hintText()).toContain("the message was not sent: no model");
  });

  it("opens the new session with a note that links back to the original", () => {
    const stored = {
      role: "assistant",
      content: 'Continued from "Plate 3 qPCR".',
      created_at: "2026-12-02T10:00:00Z",
      continuation: {
        from_frame_id: "frame_1",
        from_title: "Plate 3 qPCR",
        summary: "## Objective\nQuantify GAPDH",
        artifacts: [{ filename: "ct_values.csv", version_id: "v-1" }],
      },
    };
    const target = fakeEl();
    const row = renderStored(stored, target as unknown as ParentNode) as unknown as FakeEl;
    expect(row.className).toBe("continuation-note");
    expect(find(row, "lbl")!.textContent).toBe("Continued from “Plate 3 qPCR”");
    expect(find(row, "continuation-files")!.textContent).toBe("1 file from it can be brought over");
    expect(find(row, "continuation-text")!.textContent).toContain("Quantify GAPDH");
    const link = find(row, "continuation-open")!;
    expect(link.textContent).toBe("Open the original session");
    (link.onclick as (event?: unknown) => void)();
    expect(opened).toHaveBeenCalledWith("frame_1", "proj_1");
    // A note, not an answer: it is no turn's prose.
    expect(lastStoredTurnKey([stored])).toBeNull();
  });
});
