/**
 * R1-UIC-7: a handed-back finding's detail is model text and may run over
 * several lines. It went into one "- " list item, so a blank line ended the
 * item and a line starting with "#" or "-" became a heading or a new item of
 * the export; a Chinese export printed the raw severity token ("high"). Now
 * the detail's further lines are indented under the item with any line-start
 * Markdown marker escaped, and the severity uses the words the review card in
 * Provenance → Review shows.
 */
import { afterEach, describe, expect, it } from "vitest";

import { setLang } from "../../i18n/runtime";
import { filesT } from "../artifacts/copy";
import { buildSessionMarkdown } from "./markdown-export";

const DETAIL = [
  "The report says 3.2 uM; ic50.csv row 4 has 32 uM.",
  "",
  "# Steps to check",
  "- open ic50.csv",
  "1. compare row 4",
  "---",
  "```",
  "> quoted",
].join("\n");

function build(): string {
  return buildSessionMarkdown({
    title: "IC50",
    messages: [
      { role: "user", content: "Fit the curve", created_at: 1000 },
      { role: "assistant", content: "IC50 is 3.2 uM.", created_at: 2000 },
      {
        role: "user",
        content: "(the stored follow-up prompt)",
        created_at: 3000,
        review_followup: {
          review_step_id: "review-1",
          findings: 2,
          items: [
            { id: 1, severity: "high", title: "IC50 does not match\nthe table", detail: DETAIL },
            { id: 2, severity: "low", title: "n is not stated", detail: "" },
          ],
        },
      },
      { role: "assistant", content: "Finding 1 was real.", created_at: 4000 },
    ],
    cells: [],
    images: [],
    otherArtifacts: [],
  });
}

/** The review section's lines, between its heading and the next one. */
function section(md: string): string[] {
  const start = md.indexOf("## 🔎");
  const end = md.indexOf("\n## ", start + 1);
  return md.slice(start, end).split("\n").slice(1);
}

afterEach(async () => {
  await setLang("en");
});

describe("R1-UIC-7: a multi-line finding in the Markdown export", () => {
  it("stays inside its list item, with no heading, item or rule of its own", async () => {
    await setLang("en");
    const md = build();
    const lines = section(md);
    const items = lines.filter((line) => line.startsWith("- "));
    expect(items).toHaveLength(2);
    // After the first item every line is blank or indented under an item.
    const first = lines.findIndex((line) => line.startsWith("- "));
    for (const line of lines.slice(first)) expect(line === "" || line.startsWith("- ") || line.startsWith("  ")).toBe(true);
    // A line-start marker is literal text, not Markdown.
    expect(lines).toContain("  \\# Steps to check");
    expect(lines).toContain("  \\- open ic50.csv");
    expect(lines).toContain("  1\\. compare row 4");
    expect(lines).toContain("  \\---");
    expect(lines).toContain("  \\```");
    expect(lines).toContain("  \\> quoted");
    expect(items[0]).toBe("- Finding 1 (High): IC50 does not match the table — The report says 3.2 uM; ic50.csv row 4 has 32 uM.");
    // The document's title and four sections are its only headings, and no
    // line opens a fence (at the tip one swallowed the rest of the export).
    expect(md.match(/^#/gm)).toHaveLength(5);
    expect(md).not.toMatch(/^ {0,3}(```|~~~)/m);
  });

  it("names the severity in the page's language, as the review card does", async () => {
    await setLang("zh");
    const md = build();
    expect(md).toContain(`- 发现 1（${filesT("prov.checks.severity.high")}）：IC50 does not match the table — `);
    expect(md).toContain(`- 发现 2（${filesT("prov.checks.severity.low")}）：n is not stated\n`);
    expect(filesT("prov.checks.severity.high")).toBe("高");
    expect(md).not.toMatch(/（high）|（low）/);
    await setLang("en");
    expect(build()).toContain(`- Finding 2 (${filesT("prov.checks.severity.low")}): n is not stated\n`);
  });

  it("keeps a severity it has no word for as it came", async () => {
    await setLang("zh");
    const md = buildSessionMarkdown({
      title: "t",
      messages: [{ role: "user", content: "x", review_followup: { findings: 1, items: [{ id: 4, severity: "critical", title: "T", detail: "" }] } }],
      cells: [],
      images: [],
      otherArtifacts: [],
    });
    expect(md).toContain("- 发现 4（critical）：T\n");
  });
});
