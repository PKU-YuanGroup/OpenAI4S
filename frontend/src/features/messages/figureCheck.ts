/**
 * G-99: the after-cell geometry check of a figure, under its thumbnail.
 *
 * Every figure a Cell leaves open is checked in the kernel before the gateway
 * saves and closes it (overlapping labels, labels outside the saved image, a
 * legend over data, CJK text without a CJK font). The result rides the
 * figure's Artifact record as `figure_check`; this turns it into one short
 * line on the card, with the label pairs in its tooltip.
 */

import { copyLookup, type CopyTable } from "../../i18n/copy";
import "./figureCheck.css";

const COPY: CopyTable = {
  en: {
    "figureCheck.clean": "Layout check: clean",
    "figureCheck.issues": "Layout check: {0}",
    "figureCheck.overlap.one": "1 overlapping label pair",
    "figureCheck.overlap.many": "{0} overlapping label pairs",
    "figureCheck.outside.one": "1 label outside the image",
    "figureCheck.outside.many": "{0} labels outside the image",
    "figureCheck.legend": "legend covers data",
    "figureCheck.cjk": "CJK text without a CJK font",
    "figureCheck.spent": "re-render limit reached",
  },
  zh: {
    "figureCheck.clean": "版式检查：无问题",
    "figureCheck.issues": "版式检查：{0}",
    "figureCheck.overlap.one": "1 对标签重叠",
    "figureCheck.overlap.many": "{0} 对标签重叠",
    "figureCheck.outside.one": "1 个标签超出图片",
    "figureCheck.outside.many": "{0} 个标签超出图片",
    "figureCheck.legend": "图例遮挡数据",
    "figureCheck.cjk": "有中日韩文字但没有相应字体",
    "figureCheck.spent": "已达重画上限",
  },
};

export const figureCheckT = copyLookup(COPY);

type Check = Record<string, unknown>;

function list(value: unknown): unknown[] {
  return Array.isArray(value) ? value : [];
}

/** The one-line summary and its tooltip, or null when there is no check. */
export function figureCheckSummary(value: unknown): { text: string; detail: string; warn: boolean } | null {
  if (!value || typeof value !== "object") return null;
  const check = value as Check;
  const count = typeof check.overlap_count === "number" ? check.overlap_count : list(check.overlaps).length;
  const outside = list(check.out_of_bounds);
  const legend = list(check.legend_over_data);
  const parts: string[] = [];
  if (count) {
    parts.push(count === 1 ? figureCheckT("figureCheck.overlap.one") : figureCheckT("figureCheck.overlap.many", count));
  }
  if (outside.length) {
    parts.push(
      outside.length === 1
        ? figureCheckT("figureCheck.outside.one")
        : figureCheckT("figureCheck.outside.many", outside.length),
    );
  }
  if (legend.length) parts.push(figureCheckT("figureCheck.legend"));
  if (check.missing_cjk_font === true) parts.push(figureCheckT("figureCheck.cjk"));
  if (!parts.length) return { text: figureCheckT("figureCheck.clean"), detail: "", warn: false };
  if (check.rerender === false) parts.push(figureCheckT("figureCheck.spent"));
  const detail = [
    ...list(check.overlaps)
      .filter((pair): pair is unknown[] => Array.isArray(pair) && pair.length === 2)
      .map((pair) => `"${String(pair[0])}" / "${String(pair[1])}"`),
    ...outside.map((label) => `"${String(label)}"`),
  ].join("\n");
  return { text: figureCheckT("figureCheck.issues", parts.join(" · ")), detail, warn: true };
}

/** The check's line for a figure thumbnail, or null. */
export function figureCheckNote(value: unknown): HTMLElement | null {
  const summary = figureCheckSummary(value);
  if (!summary || typeof document === "undefined") return null;
  const note = document.createElement("div");
  note.className = "s-fig-check" + (summary.warn ? " warn" : "");
  note.textContent = summary.text;
  if (summary.detail) note.title = summary.detail;
  return note;
}
