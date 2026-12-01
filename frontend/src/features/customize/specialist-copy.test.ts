import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { afterEach, describe, expect, it } from "vitest";
import { setLang } from "../../i18n/runtime";
import { specialistHasDetails, specialistSummary, specialistTitle } from "./copy";

// G-127: Settings -> Specialists listed SCIENTIST, SCOUT, GENERAL,
// REMOTE_GPU_PROVISIONER, PLAN and REVIEWER with descriptions such as "Writes
// Python that calls the full host.* toolset (bash, web_search/web_fetch, ...)".

const REPO = join(dirname(fileURLToPath(import.meta.url)), "..", "..", "..", "..");
const specialists = readFileSync(join(REPO, "openai4s", "specialists.py"), "utf8");
const BUILTIN = [...specialists.matchAll(/^\s+name="([A-Z_]+)",$/gm)].map((m) => m[1]!);

afterEach(async () => {
  await setLang("en");
});

describe("built-in specialists in a person's words (G-127)", () => {
  it("give every built-in role a name and one sentence, in both languages", async () => {
    expect(BUILTIN.length).toBeGreaterThan(3);
    for (const lang of ["en", "zh"] as const) {
      await setLang(lang);
      for (const name of BUILTIN) {
        const row = { name, source: "bundled", description: "Writes Python that calls host.* tools." };
        const title = specialistTitle(row);
        const summary = specialistSummary(row);
        expect(title, name).not.toBe(name);
        expect(title, name).not.toMatch(/_/);
        expect(summary, name).not.toMatch(/host\.|[A-Z]{3,}_/);
        // One sentence: a single terminal stop, at the end.
        expect(summary.match(/[.。]/g)?.length, `${lang} ${name}`).toBe(1);
        expect(specialistHasDetails(row)).toBe(true);
      }
    }
  });

  it("keeps the scout's name from decision 31", async () => {
    const scout = { name: "SCOUT", source: "bundled" };
    expect(specialistTitle(scout)).toBe("Scout");
    await setLang("zh");
    expect(specialistTitle(scout)).toBe("侦察");
  });

  it("leaves a person's own specialist as they wrote it", () => {
    const mine = { name: "assay-reader", source: "custom", description: "Reads plate files." };
    expect(specialistTitle(mine)).toBe("assay-reader");
    expect(specialistSummary(mine)).toBe("Reads plate files.");
    expect(specialistHasDetails(mine)).toBe(false);
  });
});
