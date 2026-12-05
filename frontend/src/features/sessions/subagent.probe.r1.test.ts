/**
 * R1-UIC-6: every opened session was asked `GET /frames/{id}/subagent`, and
 * a root session answers 404, which the browser logs as a console error on
 * each open (twice after "Back to parent", once for every new session). A
 * frame the session list shows as a root is not asked; while the list is
 * being read the question waits; any other frame is read first
 * (`GET /frames/{id}`, 200 for every frame) and asked only when it has a
 * parent, once per open.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("./dom", () => ({
  $: () => null,
  el: () => ({ appendChild: () => {}, setAttribute: () => {}, classList: { add: () => {} } }),
  enableComposer: vi.fn(),
  setTitle: () => {},
  framePath: (fid: string) => "/frames/" + fid,
}));
vi.mock("./icon", () => ({ iconEl: () => ({}) }));
vi.mock("../artifacts/ui", () => ({ applyArtifactDeepLink: vi.fn(async () => {}), dockOpen: vi.fn() }));

import { currentId, sessions, sessionsLoading } from "../../stores/session";
import { resetStoreFields } from "../../stores/signal-field";
import { knownRoot, watchSubagentPage } from "./subagent";

const PARENTS: Record<string, string> = { "f-kid": "f-root" };
let asked: string[] = [];
let reads: string[] = [];
let stop: () => void = () => {};

beforeEach(() => {
  resetStoreFields();
  asked = [];
  reads = [];
  vi.stubGlobal("document", { createElement: () => ({}), querySelector: () => null, querySelectorAll: () => [], getElementById: () => null });
  vi.stubGlobal("fetch", async (url: string) => {
    const [fid, tail] = String(url).split("/frames/")[1]!.split("/");
    if (tail === "subagent") {
      asked.push(fid!);
      return new Response("{}", { status: 404 });
    }
    reads.push(fid!);
    return new Response(JSON.stringify({ id: fid, parent_frame_id: PARENTS[fid!] ?? null }), { status: 200 });
  });
  stop = watchSubagentPage();
});

afterEach(() => {
  stop();
  vi.unstubAllGlobals();
});

const ROWS = [
  { id: "f-root", parent_frame_id: null },
  { id: "f-other", parent_frame_id: null },
];

const tick = () => new Promise((resolve) => setTimeout(resolve, 5));

describe("the sub-agent probe (R1-UIC-6)", () => {
  it("does not ask about a session the list shows as a root", async () => {
    sessions.value = ROWS;
    currentId.value = "f-root";
    await tick();
    currentId.value = "f-other";
    await tick();
    currentId.value = "f-root";
    await tick();
    expect(reads).toEqual([]);
    expect(asked).toEqual([]);
    expect(knownRoot("f-root", ROWS)).toBe(true);
    expect(knownRoot("f-kid", [{ id: "f-kid", parent_frame_id: "f-root" }])).toBe(false);
  });

  it("asks about a child once per open, and not again on a list refresh", async () => {
    sessions.value = ROWS;
    currentId.value = "f-kid";
    await tick();
    sessions.value = [...ROWS];
    await tick();
    expect(asked).toEqual(["f-kid"]);
    currentId.value = "f-root";
    await tick();
    currentId.value = "f-kid";
    await tick();
    expect(asked).toEqual(["f-kid", "f-kid"]);
  });

  it("waits for the list on a deep link, then asks only if the frame is not a root", async () => {
    sessionsLoading.value = true;
    currentId.value = "f-root";
    await tick();
    expect(reads).toEqual([]);
    sessions.value = ROWS;
    sessionsLoading.value = false;
    await tick();
    expect(reads).toEqual([]);
    sessionsLoading.value = true;
    currentId.value = "f-kid";
    await tick();
    sessionsLoading.value = false;
    await tick();
    expect(asked).toEqual(["f-kid"]);
  });

  it("a new session the list does not show yet is read, not asked", async () => {
    sessions.value = ROWS;
    // adoptCreatedFrame: currentId first, then a list read that omits an empty session.
    currentId.value = "f-new";
    sessionsLoading.value = true;
    await tick();
    sessionsLoading.value = false;
    await tick();
    expect(reads).toEqual(["f-new"]);
    expect(asked).toEqual([]);
  });
});
