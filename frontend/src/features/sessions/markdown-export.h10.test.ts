/**
 * H-10: the Markdown export shows a review follow-up as the automatic review's
 * section -- its label line and the findings it handed back -- never the
 * follow-up prompt with its protocol words, and never as the user speaking.
 */
import { afterEach, describe, expect, it } from "vitest";

import { setLang } from "../../i18n/runtime";
import { buildSessionMarkdown } from "./markdown-export";

const PROTOCOL = ["finalize_response", "review_outcomes", "not_reproduced", "unresolved", "`fixed`"];

// The row as the REST projection returns it: the stored prompt as content,
// the label (review_followup.stored_label) beside it.
const PROMPT =
  "Review findings on your last answer. An automatic review checked it against the recorded " +
  "code, outputs and files and reported the findings below. ... Then finish with " +
  "finalize_response and include `review_outcomes`: one entry per finding with its `finding` " +
  "number, `outcome` (`fixed`, `not_reproduced` or `unresolved`) and a one-line `note`.\n\n" +
  "Finding 1 (high): Reported IC50 does not match the table\n" +
  "The report says 3.2 uM; ic50.csv row 4 has 32 uM.\nEvidence: ic50.csv:4";

const followup = {
  role: "user",
  content: PROMPT,
  created_at: 3000,
  review_followup: {
    review_step_id: "review-1",
    findings: 2,
    items: [
      {
        id: 1,
        severity: "high",
        title: "Reported IC50 does not match the table",
        detail: "The report says 3.2 uM; ic50.csv row 4 has 32 uM.",
      },
      { id: 3, severity: "medium", title: "n is not stated", detail: "" },
    ],
  },
};

function build(messages: Array<Record<string, unknown>>): string {
  return buildSessionMarkdown({
    title: "IC50",
    messages: [
      { role: "user", content: "Fit the dose-response curve", created_at: 1000 },
      { role: "assistant", content: "IC50 is 3.2 uM.", created_at: 2000 },
      ...messages,
      { role: "assistant", content: "Finding 1 was real; IC50 is 32 uM.", created_at: 4000 },
    ],
    cells: [],
    images: [],
    otherArtifacts: [],
  });
}

afterEach(async () => {
  await setLang("en");
});

describe("H-10: a review follow-up in the Markdown export", () => {
  it("is the automatic review's label and findings, not the prompt", async () => {
    await setLang("en");
    const md = build([followup]);
    for (const word of PROTOCOL) expect(md).not.toContain(word);
    expect(md).toContain(
      "## 🔎 Automatic review\n\nReview findings · 2 to check\n\n" +
        "- Finding 1 (high): Reported IC50 does not match the table — The report says 3.2 uM; ic50.csv row 4 has 32 uM.\n" +
        "- Finding 3 (medium): n is not stated\n\n" +
        "## 🤖 Assistant\n\nFinding 1 was real; IC50 is 32 uM.",
    );
    // The person's own turn is the only user section.
    expect(md.match(/## 🧑 User/g)).toHaveLength(1);
  });

  it("speaks the UI language", async () => {
    await setLang("zh");
    const md = build([followup]);
    expect(md).toContain("## 🔎 自动审核\n\n审核发现 · 待核实 2 条\n\n");
    expect(md).toContain("- 发现 1（high）：Reported IC50 does not match the table — The report says");
    for (const word of PROTOCOL) expect(md).not.toContain(word);
  });

  it("shows the label line alone for a row stored before H-10", async () => {
    await setLang("en");
    const md = build([{ ...followup, review_followup: { review_step_id: "r", findings: 2, items: [] } }]);
    expect(md).toContain("## 🔎 Automatic review\n\nReview findings · 2 to check\n\n## 🤖 Assistant");
    expect(md).not.toContain("Review findings on your last answer");
  });

  it("leaves a person's message that only looks similar alone", async () => {
    await setLang("en");
    const md = build([{ role: "user", content: "Review findings on my plot, please", created_at: 3000 }]);
    expect(md).toContain("## 🧑 User\n\nReview findings on my plot, please");
    expect(md).not.toContain("Automatic review");
  });
});
