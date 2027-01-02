/**
 * R1-UIC-13: a sub-agent's frame has no branches, context, security or
 * delegations of its own (`404 not_a_session_root`). The workbench read all
 * four on every open of a child's page, and the context-usage chip read
 * `/context`; each 404 is a console error.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("../chrome/dialog", () => ({
  askConfirm: async () => false,
  askText: async () => null,
  showNotice: async () => undefined,
}));

import { sessions } from "../../stores/session";
import { currentId } from "../../stores/session";
import { resetStoreFields } from "../../stores/signal-field";
import { loadWorkbenchState } from "../timeline/island";
import { S } from "../timeline/s";
import { showContextUsage } from "./actions";
import { childFrameIfAsked, isChildFrame } from "./frameKind";

const PARENTS: Record<string, string> = { "f-kid": "f-root", "f-kid2": "f-root" };
const ROOT_ONLY = ["branches?outline=1", "context", "security", "delegations"];
let paths: string[] = [];
let hold: Promise<void> | null = null;

beforeEach(() => {
  resetStoreFields();
  paths = [];
  hold = null;
  vi.stubGlobal("document", {
    createElement: () => ({ style: {}, classList: { add() {}, remove() {}, toggle() {} }, appendChild() {} }),
    getElementById: () => null,
    querySelector: () => null,
    querySelectorAll: () => [],
  });
  vi.stubGlobal("fetch", async (url: string) => {
    const path = String(url).replace(/^.*\/api\/v1/, "");
    paths.push(path);
    const fid = path.split("/")[2] || "";
    if (/^\/frames\/[^/]+$/.test(path)) {
      if (hold) await hold;
      return new Response(JSON.stringify({ id: fid, parent_frame_id: PARENTS[fid] ?? null }), { status: 200 });
    }
    const tail = path.split("/")[3] || "";
    if (PARENTS[fid] && ROOT_ONLY.includes(tail)) {
      return new Response(JSON.stringify({ code: "not_a_session_root", status: 404 }), { status: 404 });
    }
    return new Response(path.endsWith("/steps") ? '{"steps":[]}' : "{}", { status: 200 });
  });
});

afterEach(() => {
  vi.unstubAllGlobals();
});

const rootOnlyReads = (fid: string) =>
  paths.filter((p) => ROOT_ONLY.some((name) => p === `/frames/${fid}/${name}`));

describe("a sub-agent's frame and the root-only views (R1-UIC-13)", () => {
  it("the workbench does not read them for a frame known to be a child", async () => {
    sessions.value = [{ id: "f-root", parent_frame_id: null }];
    expect(await isChildFrame("f-kid")).toBe(true);
    S.currentId = "f-kid";
    await loadWorkbenchState("f-kid", true);
    expect(rootOnlyReads("f-kid")).toEqual([]);
    // The views a child does have are still read.
    expect(paths).toContain("/frames/f-kid/recovery");
    expect(paths.some((p) => p.startsWith("/frames/f-kid/action-timeline"))).toBe(true);
    // A root session keeps all four.
    S.currentId = "f-root";
    await loadWorkbenchState("f-root", true);
    expect(rootOnlyReads("f-root").sort()).toEqual(ROOT_ONLY.map((n) => `/frames/f-root/${n}`).sort());
  });

  it("waits for a read still in flight (a deep link) instead of guessing", async () => {
    let open: () => void = () => {};
    hold = new Promise((resolve) => (open = resolve));
    void isChildFrame("f-kid2");
    S.currentId = "f-kid2";
    const load = loadWorkbenchState("f-kid2", true);
    await new Promise((resolve) => setTimeout(resolve, 5));
    expect(rootOnlyReads("f-kid2")).toEqual([]);
    open();
    await load;
    expect(rootOnlyReads("f-kid2")).toEqual([]);
    // A frame nobody asked about is not read here: the open's watcher asks.
    expect(await childFrameIfAsked("f-unasked")).toBe(false);
    expect(paths).not.toContain("/frames/f-unasked");
  });

  it("the context-usage chip on a child's page does not read /context", async () => {
    currentId.value = "f-kid";
    await showContextUsage();
    expect(paths).toContain("/frames/f-kid/steps");
    expect(paths).not.toContain("/frames/f-kid/context");
    currentId.value = "f-root";
    sessions.value = [{ id: "f-root", parent_frame_id: null }];
    await showContextUsage();
    expect(paths).toContain("/frames/f-root/context");
  });
});
