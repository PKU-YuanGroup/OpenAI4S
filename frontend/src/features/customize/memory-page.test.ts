import { afterEach, describe, expect, it } from "vitest";
import { setLang } from "../../i18n/runtime";
import { filterMemories, memoryPageT, memorySourceLabel } from "./memory";

// G-125: memory entries say who wrote them, the page searches them, and
// clearing them all asks first.

afterEach(async () => {
  await setLang("en");
});

describe("the Memory page (G-125)", () => {
  it("labels each memory by who wrote it, and an older one not at all", async () => {
    expect(memorySourceLabel("auto")).toBe("auto");
    expect(memorySourceLabel("agent")).toBe("agent");
    expect(memorySourceLabel("user")).toBe("you");
    expect(memorySourceLabel(null)).toBeNull();
    expect(memorySourceLabel("other")).toBeNull();
    await setLang("zh");
    expect(memorySourceLabel("auto")).toBe("自动");
  });

  it("finds memories holding every word of the query, in any case", () => {
    const rows = [
      { content: "Works on Zebrafish fins", block: "fact" },
      { content: "Prefers English axis labels", block: "preference" },
    ];
    expect(filterMemories(rows, "zebrafish").map((r) => r.content)).toEqual(["Works on Zebrafish fins"]);
    expect(filterMemories(rows, "english preference")).toHaveLength(1);
    expect(filterMemories(rows, "zebrafish english")).toEqual([]);
    expect(filterMemories(rows, "  ")).toEqual(rows);
  });

  it("says what a clear-all deletes before it does it", async () => {
    expect(memoryPageT("memory.clearAsk", 7)).toBe("Delete all 7 memories in every scope? This cannot be undone.");
    await setLang("zh");
    expect(memoryPageT("memory.clearAsk", 7)).toContain("无法撤销");
  });
});
