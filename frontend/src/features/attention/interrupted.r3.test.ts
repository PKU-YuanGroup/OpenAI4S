/**
 * R3-RUN-3: a session whose turn a server restart ended is carded
 * `source_kind: "failed"` with `state: "interrupted"` (severity medium), and
 * the card says so. With no line for that state it fell back to "Failed, not
 * seen yet", the wording of a real error, on the one page where the session
 * is not also listed with its "Interrupted" tag.
 */
import { describe, expect, it } from "vitest";

import { LANG, setLang } from "../../i18n/runtime";
import { cardsFromItems, kindLabelFor, needsDecision } from "./parse";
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

describe("a restart-interrupted session's card (R3-RUN-3)", () => {
  it("says Interrupted, not Failed, in both languages", async () => {
    const before = LANG;
    try {
      await setLang("en");
      const [cut, broken] = cardsFromItems([ended("interrupted", "medium"), ended("failed", "high")], { now: NOW });
      expect(cut!.kindLabel).toBe("Interrupted, not seen yet");
      expect(broken!.kindLabel).toBe("Failed, not seen yet");
      expect(cut!.severity).toBe("medium");
      // It is still an unread ending: on the board, opened with Open.
      expect(cut!.actionLabel).toBe("Open");
      expect(needsDecision(cut!)).toBe(true);
      expect(isUnreadEnding(cut!)).toBe(true);
      await setLang("zh");
      expect(kindLabelFor("failed", "interrupted")).toBe("已中断（未读）");
      expect(kindLabelFor("failed", "failed")).toBe("失败（未读）");
    } finally {
      await setLang(before);
    }
  });

  it("still words a state it has no line for as a failure", async () => {
    const before = LANG;
    try {
      await setLang("en");
      expect(kindLabelFor("failed", "something_new")).toBe("Failed, not seen yet");
    } finally {
      await setLang(before);
    }
  });
});
