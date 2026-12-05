/**
 * H-10: the row a review follow-up leaves in the conversation.
 *
 * The follow-up turn's input is the platform handing review findings back to
 * the agent, with instructions meant for the agent only (how to finish, which
 * fields to report). It is stored as a user-role row marked as harness text;
 * the conversation shows one muted line, "Review findings · 2 to check", that
 * expands to the findings it handed back (severity, title, detail). The
 * prompt itself is never shown, not even as a tooltip.
 */

import { copyLookup, type CopyTable } from "../../i18n/copy";
import { reviewFollowupLabel } from "../send/review-copy";
import { el } from "./dom";
import { severityLabel } from "./reviewCard";
import "./reviewFollowup.css";

const COPY: CopyTable = {
  en: {
    "reviewFollowup.hint": "The automatic review sent these findings back to the agent to check and fix.",
  },
  zh: {
    "reviewFollowup.hint": "自动审阅把这些发现交回给智能体核实并修正。",
  },
};

export const reviewFollowupT = copyLookup(COPY);

export interface FollowupItem {
  id: number;
  severity: string;
  title: string;
  detail: string;
}

export interface FollowupView {
  findings: number;
  items: FollowupItem[];
}

type Rec = Record<string, unknown>;

/** The `review_followup` label a stored or live user row carries, or null. */
export function followupView(raw: unknown): FollowupView | null {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return null;
  const label = raw as Rec;
  const items: FollowupItem[] = [];
  for (const entry of Array.isArray(label.items) ? label.items : []) {
    if (!entry || typeof entry !== "object") continue;
    const item = entry as Rec;
    if (typeof item.id !== "number") continue;
    items.push({
      id: item.id,
      severity: String(item.severity || "medium"),
      title: String(item.title || ""),
      detail: String(item.detail || ""),
    });
  }
  const count = typeof label.findings === "number" && label.findings > 0 ? label.findings : items.length;
  return { findings: count, items };
}

/** One handed-back finding: severity, title, then its detail. */
function findingRow(item: FollowupItem): HTMLElement {
  const row = el("li", "review-followup-item " + item.severity);
  const head = el("div", "review-followup-head");
  head.appendChild(el("span", "review-severity", severityLabel(item.severity)));
  head.appendChild(el("strong", null, item.title));
  row.appendChild(head);
  if (item.detail) row.appendChild(el("div", "review-followup-detail", item.detail));
  return row;
}

/**
 * The muted platform line that stands in for the follow-up prompt, live and
 * on reopen. Rows stored before H-10 carry only the count: the line alone.
 */
export function reviewFollowupMarker(view: FollowupView): HTMLElement {
  const box = el("div", "msg-review-followup");
  box.dataset.reviewFollowup = "1";
  const label = reviewFollowupLabel(view.findings);
  if (!view.items.length) {
    box.appendChild(el("span", "lbl", label));
    return box;
  }
  const details = el("details", "review-followup-findings");
  const summary = el("summary", "lbl", label);
  summary.title = reviewFollowupT("reviewFollowup.hint");
  details.appendChild(summary);
  const list = el("ol", "review-followup-list");
  for (const item of view.items) list.appendChild(findingRow(item));
  details.appendChild(list);
  box.appendChild(details);
  return box;
}
