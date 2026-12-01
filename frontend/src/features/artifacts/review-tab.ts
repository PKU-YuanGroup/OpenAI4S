/**
 * G-109: Provenance -> Review, the checks that concern this file version.
 *
 * Provenance's fifth tab (Origin) says where a file came from; nothing said
 * what a review had found about it. `GET /artifacts/{id}/review?version=`
 * reads the session's existing review steps (G-102/G-103 storage) and
 * returns the reviews that looked at exactly this version -- each finding
 * marked when it names this file, with its follow-up outcome (Fixed / Not
 * reproduced / Unresolved) -- and a line for each review of an earlier
 * version, so a version made to answer a finding says which review it
 * answered. Findings about this file come first; the review's other findings
 * fold under them.
 *
 * Everything shown is review text (model output): painted as text only.
 */

import { agoMs } from "../chrome/dom";
import { reviewOutcomeText, reviewResolutionText } from "../send/review-copy";
import { api, apiErrorText, el } from "./api";
import { artifactMetadataTarget, artifactMetadataUrl } from "./cache";
import { filesT } from "./copy";
import "./review-tab.css";
import type { ArtifactRow } from "./types";

export type ReviewFinding = {
  number: number;
  severity: string;
  title: string;
  detail: string;
  evidence: string;
  about_file: boolean;
  outcome: string | null;
  note: string;
};

export type ReviewEntry = {
  step_id: string;
  mode: string;
  created_at?: number | null;
  verdict: string;
  summary: string;
  reviewed_version_id: string;
  reviewed_ordinal?: number | null;
  resolution: string | null;
  findings?: ReviewFinding[];
  finding_count?: number;
  about_file_count?: number;
};

export type VersionReview = {
  artifact_id: string;
  version_id: string;
  filename?: string | null;
  ordinal?: number | null;
  reviews: ReviewEntry[];
  earlier: ReviewEntry[];
};

function str(value: unknown): string {
  return typeof value === "string" ? value : "";
}

function num(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

function finding(raw: unknown): ReviewFinding | null {
  if (!raw || typeof raw !== "object") return null;
  const f = raw as Record<string, unknown>;
  const number = num(f.number);
  if (number === null) return null;
  return {
    number,
    severity: ["high", "medium", "low"].includes(str(f.severity)) ? str(f.severity) : "medium",
    title: str(f.title),
    detail: str(f.detail),
    evidence: str(f.evidence),
    about_file: f.about_file === true,
    outcome: str(f.outcome) || null,
    note: str(f.note),
  };
}

function entry(raw: unknown): ReviewEntry | null {
  if (!raw || typeof raw !== "object") return null;
  const r = raw as Record<string, unknown>;
  if (!str(r.step_id) || !str(r.verdict)) return null;
  return {
    step_id: str(r.step_id),
    mode: str(r.mode) || "auto",
    created_at: num(r.created_at),
    verdict: str(r.verdict),
    summary: str(r.summary),
    reviewed_version_id: str(r.reviewed_version_id),
    reviewed_ordinal: num(r.reviewed_ordinal),
    resolution: str(r.resolution) || null,
    findings: Array.isArray(r.findings) ? r.findings.map(finding).filter((f): f is ReviewFinding => !!f) : undefined,
    finding_count: num(r.finding_count) ?? undefined,
    about_file_count: num(r.about_file_count) ?? undefined,
  };
}

/** The route's answer, re-typed; a malformed one throws, as a failed read. */
export function validateVersionReview(value: unknown): VersionReview {
  if (!value || typeof value !== "object") throw new Error("invalid review payload");
  const v = value as Record<string, unknown>;
  if (!str(v.artifact_id) || !str(v.version_id) || !Array.isArray(v.reviews) || !Array.isArray(v.earlier)) {
    throw new Error("invalid review payload");
  }
  return {
    artifact_id: str(v.artifact_id),
    version_id: str(v.version_id),
    filename: str(v.filename) || null,
    ordinal: num(v.ordinal),
    reviews: v.reviews.map(entry).filter((e): e is ReviewEntry => !!e),
    earlier: v.earlier.map(entry).filter((e): e is ReviewEntry => !!e),
  };
}

function modeLabel(mode: string): string {
  return filesT(mode === "manual" ? "prov.checks.mode.manual" : mode === "scientific" ? "prov.checks.mode.scientific" : "prov.checks.mode.auto");
}

function verdictLabel(verdict: string): string {
  return filesT(verdict === "pass" ? "prov.checks.verdict.pass" : verdict === "incomplete" ? "prov.checks.verdict.incomplete" : "prov.checks.verdict.issues");
}

function findingNode(f: ReviewFinding): HTMLElement {
  const box = el("div", "rv-finding");
  const head = el("div", "rv-finding-head");
  head.appendChild(el("span", `rv-sev rv-sev-${f.severity}`, filesT(`prov.checks.severity.${f.severity}`)));
  head.appendChild(el("span", "rv-title", f.title || filesT("prov.checks.untitled", f.number)));
  box.appendChild(head);
  if (f.detail) box.appendChild(el("div", "rv-detail", f.detail));
  if (f.evidence) box.appendChild(el("div", "rv-evidence", filesT("prov.checks.evidence", f.evidence)));
  const outcome = reviewOutcomeText(f.outcome);
  if (outcome) {
    const line = el("div", `rv-outcome rv-outcome-${f.outcome}`, outcome);
    if (f.note) line.appendChild(el("span", "rv-note", " · " + f.note));
    box.appendChild(line);
  }
  return box;
}

/** One review of this version: what kind, when, its verdict, its findings. */
export function reviewCard(review: ReviewEntry): HTMLElement {
  const card = el("div", "prov-card rv-card");
  card.dataset.reviewStep = review.step_id;
  const head = el("div", "rv-head");
  head.appendChild(el("span", "prov-h", modeLabel(review.mode)));
  head.appendChild(el("span", `rv-verdict rv-verdict-${review.verdict}`, verdictLabel(review.verdict)));
  if (review.created_at) head.appendChild(el("span", "rv-when", agoMs(review.created_at)));
  card.appendChild(head);
  if (review.summary && review.verdict !== "pass") card.appendChild(el("div", "rv-summary", review.summary));
  const resolution = reviewResolutionText(review.resolution);
  if (resolution) card.appendChild(el("div", "rv-resolution", resolution));
  const findings = review.findings || [];
  const about = findings.filter((f) => f.about_file);
  const others = findings.filter((f) => !f.about_file);
  if (findings.length && !about.length) card.appendChild(el("div", "rv-none", filesT("prov.checks.noneAboutFile")));
  about.forEach((f) => card.appendChild(findingNode(f)));
  if (others.length) {
    const fold = el("details", "rv-others") as HTMLDetailsElement;
    // With nothing about this file, the review's own findings are the content.
    fold.open = !about.length;
    fold.appendChild(el("summary", null, filesT("prov.checks.others", others.length)));
    others.forEach((f) => fold.appendChild(findingNode(f)));
    card.appendChild(fold);
  }
  return card;
}

/** The whole tab for a loaded answer. */
export function paintVersionReview(body: HTMLElement, view: VersionReview): void {
  body.innerHTML = "";
  if (!view.reviews.length) body.appendChild(el("div", "dock-empty", filesT("prov.checks.empty")));
  view.reviews.forEach((review) => body.appendChild(reviewCard(review)));
  if (view.earlier.length) {
    const box = el("div", "rv-earlier");
    box.appendChild(el("div", "rv-earlier-h", filesT("prov.checks.earlier")));
    view.earlier.forEach((review) => {
      const parts = [
        filesT("prov.checks.earlierVersion", review.reviewed_ordinal ?? "?"),
        modeLabel(review.mode),
        verdictLabel(review.verdict),
      ];
      if (review.about_file_count) parts.push(filesT("prov.checks.aboutCount", review.about_file_count));
      const resolution = reviewResolutionText(review.resolution);
      if (resolution) parts.push(resolution);
      box.appendChild(el("div", "rv-earlier-row", parts.join(" · ")));
    });
    body.appendChild(box);
  }
  body.appendChild(el("div", "prov-meta rv-foot", filesT("prov.checks.foot")));
}

let request = 0;

/**
 * Read and paint the Review tab. A newer render or a body that left the page
 * drops a late answer; a failed read says so with a Retry.
 */
export async function renderReviewTab(body: HTMLElement, a: ArtifactRow, current: () => boolean = () => true): Promise<void> {
  const mine = ++request;
  const live = () => mine === request && current() && body.isConnected !== false;
  body.appendChild(el("div", "dock-empty", filesT("prov.checks.loading")));
  let view: VersionReview;
  try {
    view = validateVersionReview(await api(artifactMetadataUrl(artifactMetadataTarget(a), "review")));
  } catch (error) {
    if (!live()) return;
    body.innerHTML = "";
    body.appendChild(el("div", "dock-empty", filesT("prov.checks.failed", apiErrorText(error))));
    const retry = el("button", "outline-btn small prov-retry", filesT("prov.checks.retry"));
    retry.setAttribute("type", "button");
    retry.onclick = () => {
      if (!live()) return;
      body.innerHTML = "";
      void renderReviewTab(body, a, current);
    };
    body.appendChild(retry);
    return;
  }
  if (!live()) return;
  paintVersionReview(body, view);
}

/** The tab's label in the UI language. */
export function reviewTabLabel(): string {
  return filesT("prov.sub.checks");
}
