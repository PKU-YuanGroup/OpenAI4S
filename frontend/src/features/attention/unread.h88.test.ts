/**
 * H-88: a session whose turn failed, was stopped or was blocked, and that the
 * person has not opened since, is a "Needs attention" card. Opening the
 * session marks it seen (`POST /frames/{id}/seen`) and the board's next read
 * waits for that mark, so the card leaves and does not flash back.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const calls = vi.hoisted(() => ({ list: [] as Array<{ path: string; method: string }> }));
const pending = vi.hoisted(() => ({ release: null as null | (() => void) }));
vi.mock("../sessions/api", () => ({
  api: vi.fn((path: string, o: RequestInit = {}) => {
    calls.list.push({ path, method: String(o.method || "GET") });
    if (path.endsWith("/seen") && pending.release === null) {
      return new Promise((resolve) => {
        pending.release = () => resolve({ frame_id: "x", seen_at: 1 });
      });
    }
    return Promise.resolve(path.startsWith("/attention") ? { items: [], next_cursor: null, has_more: false } : {});
  }),
}));

import { LANG, setLang } from "../../i18n/runtime";
import { currentId } from "../../stores/session";
import { refreshAttention } from "./api";
import { applyNavigation, navigationFromTarget } from "./navigate";
import { cardsFromItems, needsDecision } from "./parse";
import { bootSeenMarks, markSeen, resetSeenMarks, seenSettled } from "./seen";
import { isUnreadEnding } from "./types";

const NOW = 1_700_000_000_000;

function ended(state: string, severity: string) {
  return {
    id: `failed:f-${state}`,
    source_kind: "failed",
    source_id: `f-${state}`,
    state,
    severity,
    frame_id: `f-${state}`,
    project_id: "p",
    title: `A ${state} run`,
    updated_at: NOW - 3 * 3_600_000,
    target: { surface: "session", dock: "conversation", frame_id: `f-${state}` },
    action_hint: "open",
    step: null,
  };
}

beforeEach(() => {
  calls.list = [];
  pending.release = null;
  currentId.value = null;
  resetSeenMarks();
});

afterEach(() => {
  resetSeenMarks();
  currentId.value = null;
  vi.unstubAllGlobals();
});

describe("an ended session's card (H-88)", () => {
  it("says how the turn ended, offers Open, and is on the board", async () => {
    const before = LANG;
    await setLang("en");
    try {
      const cards = cardsFromItems(
        [ended("failed", "high"), ended("stopped", "medium"), ended("blocked", "high")],
        { now: NOW },
      );
      expect(cards.map((c) => c.kindLabel)).toEqual([
        "Failed, not seen yet",
        "Stopped, not seen yet",
        "Blocked, not seen yet",
      ]);
      for (const card of cards) {
        expect(card.actionLabel).toBe("Open");
        expect(card.navigation.dock).toBe("conversation");
        expect(card.stuckLabel).toBe("");
        expect(card.updatedLabel).toBe("3h");
        expect(needsDecision(card)).toBe(true);
        expect(isUnreadEnding(card)).toBe(true);
      }
      await setLang("zh");
      const zh = cardsFromItems([ended("failed", "high"), ended("stopped", "medium")], { now: NOW });
      expect(zh.map((c) => c.kindLabel)).toEqual(["失败（未读）", "已停止（未读）"]);
      expect(zh[0]!.actionLabel).toBe("打开");
    } finally {
      await setLang(before);
    }
  });

  it("opens the conversation and no pane", async () => {
    const opened: unknown[] = [];
    const panes: unknown[] = [];
    vi.stubGlobal("openConversation", (fid: string, pid: string | null) => {
      opened.push([fid, pid]);
    });
    vi.stubGlobal("setActiveTab", (pane: unknown) => panes.push(pane));
    await applyNavigation(navigationFromTarget({ surface: "session", dock: "conversation", frame_id: "f-x" }, "p")!);
    expect(opened).toEqual([["f-x", "p"]]);
    expect(panes).toEqual([]);
  });
});

describe("the seen mark", () => {
  it("is written for the session opened and for the one left", async () => {
    pending.release = () => {};
    bootSeenMarks();
    expect(calls.list).toEqual([]);
    currentId.value = "f-a";
    currentId.value = "f-b";
    currentId.value = null;
    await seenSettled();
    expect(calls.list).toEqual([
      { path: "/frames/f-a/seen", method: "POST" },
      { path: "/frames/f-a/seen", method: "POST" },
      { path: "/frames/f-b/seen", method: "POST" },
      { path: "/frames/f-b/seen", method: "POST" },
    ]);
  });

  it("is in place before the board is read again", async () => {
    vi.stubGlobal("document", {
      hidden: false,
      getElementById: (id: string) => (id === "dashboard" ? { classList: { contains: () => false } } : null),
    });
    void markSeen("f-left");
    const read = refreshAttention();
    await Promise.resolve();
    await Promise.resolve();
    expect(calls.list.map((c) => c.path)).toEqual(["/frames/f-left/seen"]);
    pending.release!();
    await read;
    expect(calls.list.map((c) => c.path)).toEqual(["/frames/f-left/seen", "/attention?limit=50"]);
  });

  it("a refused mark keeps the card and does not break the board", async () => {
    pending.release = () => {};
    const { api } = await import("../sessions/api");
    vi.mocked(api).mockImplementationOnce(() => Promise.reject(new Error("forbidden")));
    await expect(markSeen("f-other")).resolves.toBeUndefined();
    await expect(seenSettled()).resolves.toBeUndefined();
  });
});
