/**
 * The body of a review card: one row per finding.
 *
 * G-103: a finding handed back to the agent shows how it ended.
 * H-12: a finding the reviewer could not check from the evidence says
 * "Could not verify" instead of reading like a mistake in the answer; only a
 * finding that says the answer is wrong is handed back.
 * H-11: low findings that were not handed back fold into one line.
 * H-17: evidence is links to the step or answer sentence it names
 * (`reviewRefs.ts`); the raw fragment sits behind "View evidence".
 */

import { copyLookup, type CopyTable } from "../../i18n/copy";
import { sendCopy } from "../send/copy";
import { reviewOutcomeText } from "../send/review-copy";
import { el } from "./dom";
import { reviewRefLinks } from "./reviewRefs";
import "./reviewCard.css";

const COPY: CopyTable = {
  en: {
    "reviewCard.unverified": "Could not verify",
    "reviewCard.unverifiedHint": "The reviewer could not check this from the recorded evidence; it is not a confirmed error.",
    "reviewCard.minor": "{0} minor suggestions",
    "reviewCard.minorMore": "{0} more minor suggestions",
    "reviewCard.minor.one": "1 minor suggestion",
    "reviewCard.minorMore.one": "1 more minor suggestion",
    "reviewCard.viewEvidence": "View evidence",
    "reviewCard.severity.high": "high",
    "reviewCard.severity.medium": "medium",
    "reviewCard.severity.low": "low",
  },
  zh: {
    "reviewCard.unverified": "未能核实",
    "reviewCard.unverifiedHint": "审阅模型无法从已记录的证据核实这一点；这不是已确认的错误。",
    "reviewCard.minor": "{0} 条次要建议",
    "reviewCard.minorMore": "另有 {0} 条次要建议",
    "reviewCard.minor.one": "1 条次要建议",
    "reviewCard.minorMore.one": "另有 1 条次要建议",
    "reviewCard.viewEvidence": "查看证据",
    "reviewCard.severity.high": "高",
    "reviewCard.severity.medium": "中",
    "reviewCard.severity.low": "低",
  },
};

export const reviewCardT = copyLookup(COPY);

/** R1-UIA-7: a finding's severity in the UI language; a level the card does not know reads as stored. */
export function severityLabel(severity: string): string {
  return severity === "high" || severity === "medium" || severity === "low"
    ? reviewCardT("reviewCard.severity." + severity)
    : severity;
}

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
  head.appendChild(el("span", "review-severity", severityLabel(String(issue.severity || "medium"))));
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
  // H-17: what the finding points at, as links; the raw fragment
  // ("cell 43 stdout: …", "findings[3]: …") one click away.
  const links = reviewRefLinks(issue.refs);
  if (links) row.appendChild(links);
  if (issue.evidence) {
    const raw = el("details", "review-evidence-raw");
    raw.appendChild(el("summary", null, reviewCardT("reviewCard.viewEvidence")));
    raw.appendChild(el("div", "review-evidence", String(issue.evidence)));
    row.appendChild(raw);
  }
  return row;
}

/**
 * H-11: the low findings that were not handed back, folded into one line
 * that expands ("3 more minor suggestions"), so they do not sit open under
 * the answer as if it still had work to do.
 */
function minorFold(rows: HTMLElement[], others: boolean): HTMLElement {
  const fold = el("details", "review-minor");
  const key = (others ? "reviewCard.minorMore" : "reviewCard.minor") + (rows.length === 1 ? ".one" : "");
  fold.appendChild(el("summary", "review-minor-summary", reviewCardT(key, rows.length)));
  for (const row of rows) fold.appendChild(row);
  return fold;
}

/** Append a finished review's findings to its card body. */
export function reviewIssuesBody(out: Rec, box: HTMLElement): HTMLElement {
  const issues = Array.isArray(out.issues) ? out.issues : [];
  if (out.verdict === "pass") return box;
  const resolution = rec(out.resolution);
  const resolved = (Array.isArray(resolution.items) ? resolution.items : []).map(rec);
  const minor: HTMLElement[] = [];
  issues.forEach((raw, index) => {
    const issue = rec(raw);
    const settled = resolved.find((item) => item.finding === index + 1);
    const row = issueRow(issue, settled);
    if (!settled && String(issue.severity || "") === "low") minor.push(row);
    else box.appendChild(row);
  });
  if (minor.length) box.appendChild(minorFold(minor, minor.length < issues.length));
  return box;
}
