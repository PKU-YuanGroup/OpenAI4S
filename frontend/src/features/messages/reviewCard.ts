/**
 * The body of a review card: one row per finding.
 *
 * G-103: a finding handed back to the agent shows how it ended.
 * H-12: a finding the reviewer could not check from the evidence says
 * "Could not verify" instead of reading like a mistake in the answer; only a
 * finding that says the answer is wrong is handed back.
 */

import { copyLookup, type CopyTable } from "../../i18n/copy";
import { sendCopy } from "../send/copy";
import { reviewOutcomeText } from "../send/review-copy";
import { el } from "./dom";
import "./reviewCard.css";

const COPY: CopyTable = {
  en: {
    "reviewCard.unverified": "Could not verify",
    "reviewCard.unverifiedHint": "The reviewer could not check this from the recorded evidence; it is not a confirmed error.",
  },
  zh: {
    "reviewCard.unverified": "未能核实",
    "reviewCard.unverifiedHint": "审阅模型无法从已记录的证据核实这一点；这不是已确认的错误。",
  },
};

export const reviewCardT = copyLookup(COPY);

type Rec = Record<string, unknown>;

function rec(value: unknown): Rec {
  return value && typeof value === "object" && !Array.isArray(value) ? (value as Rec) : {};
}

/** H-12: "unverified" when the reviewer could not check the finding. */
export function findingKind(issue: Rec): "wrong" | "unverified" | "" {
  const kind = String(issue.kind || "");
  return kind === "wrong" || kind === "unverified" ? kind : "";
}

/** One finding's row: severity, title, its outcome if handed back, detail, evidence. */
function issueRow(issue: Rec, settled: Rec | undefined): HTMLElement {
  const kind = findingKind(issue);
  const row = el("div", "review-issue " + String(issue.severity || "medium") + (kind ? " " + kind : ""));
  const head = el("div", "review-issue-head");
  head.appendChild(el("span", "review-severity", String(issue.severity || "medium")));
  head.appendChild(el("strong", null, String(issue.title || sendCopy("reviewFinding"))));
  if (kind === "unverified") {
    const chip = el("span", "review-unverified", reviewCardT("reviewCard.unverified"));
    chip.title = reviewCardT("reviewCard.unverifiedHint");
    head.appendChild(chip);
  }
  const outcome = settled ? reviewOutcomeText(settled.outcome) : "";
  if (outcome) head.appendChild(el("span", "review-outcome " + String(settled!.outcome), outcome));
  row.appendChild(head);
  if (settled && settled.note) row.appendChild(el("div", "review-outcome-note", String(settled.note)));
  if (issue.detail) row.appendChild(el("div", "review-detail", String(issue.detail)));
  if (issue.evidence) row.appendChild(el("div", "review-evidence", String(issue.evidence)));
  return row;
}

/** Append a finished review's findings to its card body. */
export function reviewIssuesBody(out: Rec, box: HTMLElement): HTMLElement {
  const issues = Array.isArray(out.issues) ? out.issues : [];
  if (out.verdict === "pass") return box;
  const resolution = rec(out.resolution);
  const resolved = (Array.isArray(resolution.items) ? resolution.items : []).map(rec);
  issues.forEach((raw, index) => {
    const settled = resolved.find((item) => item.finding === index + 1);
    box.appendChild(issueRow(rec(raw), settled));
  });
  return box;
}
