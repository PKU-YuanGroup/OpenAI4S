/**
 * H-87: a waiting card says what it waits for. A question's card used to show
 * only "Question for you"; it now says what the question is about, as an
 * approval's card names its tool.
 */
import { afterEach, describe, expect, it } from "vitest";
import { LANG, setLang } from "../../i18n/runtime";
import { cardsFromItems } from "./parse";
import { stepLabel } from "./step";
import { DOCK_FOR } from "./types";

const NOW = 1_700_000_000_000;

function question(step: unknown) {
  return {
    id: "question:q-1",
    source_kind: "question",
    source_id: "q-1",
    state: "waiting",
    severity: "high",
    frame_id: "frame-q",
    project_id: null,
    title: "Choose a genome",
    updated_at: NOW - 3 * 60_000,
    target: { surface: "session", dock: DOCK_FOR.question, frame_id: "frame-q" },
    action_hint: "answer",
    step,
  };
}

const before = LANG;
afterEach(async () => {
  await setLang(before);
});

describe("a question's card names what it asks", () => {
  it("says the question's topic and how long it has waited", async () => {
    await setLang("en");
    const [card] = cardsFromItems([question({ tool: "ask_user", target: "Reference genome" })], { now: NOW });
    expect(card?.stuckLabel).toBe("Stuck at: your answer: Reference genome · waiting 3m");
    await setLang("zh");
    const [zh] = cardsFromItems([question({ tool: "ask_user", target: "Reference genome" })], { now: NOW });
    expect(zh?.stuckLabel).toBe("卡在：等你回答：Reference genome · 已等 3 分钟");
  });

  it("still says it waits for an answer when the server sent no topic", async () => {
    await setLang("en");
    const [card] = cardsFromItems([question(null)], { now: NOW });
    expect(card?.stuckLabel).toBe("Stuck at: your answer to a question · waiting 3m");
    expect(stepLabel("question", "waiting", null)).toBe("your answer to a question");
  });
});
