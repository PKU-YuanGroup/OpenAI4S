/**
 * H-78: a sub-agent's row shows how long it ran and the tokens its own frame
 * recorded; a row stored before H-78 (no `duration_s`, no `usage`) shows none.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { setLang } from "../../i18n/runtime";
import { childUsagePill } from "./delegationCard";

class Node {
  className = "";
  textContent = "";
  title = "";
  constructor(readonly tagName: string) {}
}

beforeEach(async () => {
  await setLang("en");
  vi.stubGlobal("document", {
    createElement: (tag: string) => new Node(tag),
    querySelector: () => null,
    querySelectorAll: () => [],
  });
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("a sub-agent's time and tokens (H-78)", () => {
  it("are one pill on its row, with the split in the tooltip", () => {
    const pill = childUsagePill({ duration_s: 72, usage: { input_tokens: 41200, output_tokens: 1800 } }) as unknown as Node;
    expect(pill.className).toBe("dlg-pill dlg-usage");
    expect(pill.textContent).toBe("1 min 12 s · 43k tokens");
    expect(pill.title).toBe("This sub-agent ran for 1 min 12 s and used 43k tokens (41k in · 1.8k out)");
  });

  it("say so in Chinese", async () => {
    await setLang("zh");
    const pill = childUsagePill({ duration_s: 5, usage: { input_tokens: 900, output_tokens: 50 } }) as unknown as Node;
    expect(pill.textContent).toContain("950 token");
  });

  it("are absent for a row recorded before they were", () => {
    expect(childUsagePill({ task_status: "completed", turns: 2, max_turns: 64 })).toBeNull();
  });
});
