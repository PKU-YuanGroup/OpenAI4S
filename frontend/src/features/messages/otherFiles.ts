/**
 * G-106: a finished answer leads with its primary deliverables; the rest are
 * folded.
 *
 * The server writes them after the primary list as a paragraph "Other files
 * (n):" (or "其他文件（n 个）：") followed by a list. After the message renders,
 * that pair becomes a closed `<details>` whose summary is the heading, so
 * twelve files -- ten of them CSVs -- no longer bury the report and figures.
 * The stored text is unchanged; Copy still gives the whole list.
 */

import "./otherFiles.css";

const HEADING = /^(?:Other files \(\d+\):|其他文件（\d+ 个）：)$/;

type NodeLike = {
  tagName?: string;
  textContent: string | null;
  className?: string;
  nextElementSibling?: NodeLike | null;
  parentNode?: { insertBefore(node: unknown, ref: unknown): unknown } | null;
  appendChild?(node: unknown): unknown;
  remove?(): void;
  closest?(selector: string): unknown;
};
type RootLike = { querySelectorAll(selector: string): ArrayLike<NodeLike> };

/** Whether ``text`` is the server's "Other files (n):" heading. */
export function isOtherFilesHeading(text: string | null | undefined): boolean {
  return HEADING.test(String(text || "").trim());
}

/** Fold each "Other files (n):" list under ``root``; returns how many. */
export function foldOtherFiles(root: RootLike | null | undefined): number {
  if (!root || typeof root.querySelectorAll !== "function" || typeof document === "undefined") return 0;
  let folded = 0;
  for (const para of Array.from(root.querySelectorAll("p"))) {
    if (String(para.tagName || "").toUpperCase() !== "P" || !isOtherFilesHeading(para.textContent)) continue;
    const list = para.nextElementSibling;
    const tag = String(list?.tagName || "").toUpperCase();
    if (!list || (tag !== "UL" && tag !== "OL") || !para.parentNode) continue;
    const details = document.createElement("details");
    details.className = "answer-other-files";
    const summary = document.createElement("summary");
    summary.textContent = String(para.textContent || "").trim().replace(/[:：]$/, "");
    details.appendChild(summary);
    para.parentNode.insertBefore(details, para);
    details.appendChild(list as unknown as Node);
    para.remove?.();
    folded += 1;
  }
  return folded;
}
