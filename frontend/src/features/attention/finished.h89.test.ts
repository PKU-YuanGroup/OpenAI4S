/**
 * H-89: a session whose turn finished while the person was away, and that
 * they have not opened since, is a "Needs attention" card: "Finished, not
 * opened yet", Open, the conversation. It is news rather than a decision, so
 * it is not "waiting on you" and sorts after the decisions (severity low).
 */
import { describe, expect, it } from "vitest";
import { LANG, setLang } from "../../i18n/runtime";
import { cardsFromItems, decisionsFirst, needsDecision } from "./parse";
import { DOCK_FOR, HINT_FOR, SEVERITY_FOR, SOURCE_KINDS, isUnreadEnding } from "./types";

const NOW = 1_700_000_000_000;

const finished = {
  id: "finished:f-done",
  source_kind: "finished",
  source_id: "f-done",
  state: "done",
  severity: "low",
  frame_id: "f-done",
  project_id: "p",
  title: "Overnight differential expression",
  updated_at: NOW - 8 * 3_600_000,
  target: { surface: "session", dock: "conversation", frame_id: "f-done" },
  action_hint: "open",
  step: null,
};

describe("a finished session's card (H-89)", () => {
  it("is a kind of its own that opens the conversation", () => {
    expect(SOURCE_KINDS).toContain("finished");
    expect(DOCK_FOR.finished).toBe("conversation");
    expect(HINT_FOR.finished).toBe("open");
    expect(SEVERITY_FOR.finished).toBe("low");
  });

  it("says it finished and has not been opened, in both languages", async () => {
    const before = LANG;
    try {
      await setLang("en");
      const [card] = cardsFromItems([finished], { now: NOW });
      expect(card).toBeTruthy();
      expect(card!.kindLabel).toBe("Finished, not opened yet");
      expect(card!.actionLabel).toBe("Open");
      expect(card!.updatedLabel).toBe("8h");
      expect(card!.stuckLabel).toBe("");
      expect(card!.navigation.dock).toBe("conversation");
      expect(needsDecision(card!)).toBe(true);
      expect(isUnreadEnding(card!)).toBe(true);
      await setLang("zh");
      const [zh] = cardsFromItems([finished], { now: NOW });
      expect(zh!.kindLabel).toBe("已完成（未读）");
      expect(zh!.actionLabel).toBe("打开");
    } finally {
      await setLang(before);
    }
  });

  it("sits below the decisions on the board, newest first within each group", () => {
    const approval = {
      ...finished,
      id: "approval:perm-1",
      source_kind: "approval",
      source_id: "perm-1",
      state: "pending",
      severity: "high",
      frame_id: "f-ask",
      updated_at: NOW - 9 * 3_600_000,
      target: { surface: "session", dock: "security", frame_id: "f-ask" },
      action_hint: "approve",
    };
    const failed = {
      ...finished,
      id: "failed:f-bad",
      source_kind: "failed",
      source_id: "f-bad",
      state: "failed",
      severity: "high",
      frame_id: "f-bad",
      updated_at: NOW - 10 * 3_600_000,
      target: { surface: "session", dock: "conversation", frame_id: "f-bad" },
    };
    // The page is newest first: the finished run, then the approval, then the failure.
    const cards = decisionsFirst(cardsFromItems([finished, approval, failed], { now: NOW }));
    expect(cards.map((c) => c.frameId)).toEqual(["f-ask", "f-done", "f-bad"]);
  });
});
