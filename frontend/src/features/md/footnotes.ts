/**
 * H-105: GFM footnotes for `renderMd`.
 *
 * `collectFootnotes` lifts top-level `[^label]: text` definitions out of the
 * document (never inside a fenced code block), leaving a blank line in their
 * place so the paragraphs around them stay apart. `mdInline` turns a
 * `[^label]` with a definition into a numbered superscript; one without a
 * definition stays text, as in GFM. The notes are listed at the end in the
 * order they were first referenced; an unreferenced definition is dropped.
 *
 * Every id carries a per-render serial, so two answers that both have a
 * footnote 1 never share an id. A click on a footnote link is handled here
 * (one delegated listener, as `copy.ts` does): it scrolls the note into view
 * instead of navigating to `#…`, because a fragment navigation fires
 * `popstate`, which the workbench answers by re-routing the page.
 */

import { copyLookup, type CopyTable } from "../../i18n/copy";

/** Feature-local copy: `i18n/en.ts` / `zh.ts` are generated extracts of app.js. */
const COPY: CopyTable = {
  zh: {
    "md.footnotes": "脚注",
    "md.footnote.back": "返回正文中的引用 {0}",
  },
  en: {
    "md.footnotes": "Footnotes",
    "md.footnote.back": "Back to reference {0}",
  },
};

export const footnoteT = copyLookup(COPY);

/** A definition line: up to three spaces, `[^label]:`, then the note's text. */
const DEFINITION = /^ {0,3}\[\^([^\]\s]+)\]:[ \t]*(.*)$/;
const FENCE = /^(\s*)(`{3,}|~{3,})/;
/** Lines that start a block of their own and so end a note's lazy continuation. */
const BLOCK_START = /^(\s*(`{3,}|~{3,})|#{1,6}[ \t]|\s*>|\s*([-*+]|\d+[.)])[ \t]|\s*([-*_])[ \t]*(?:\4[ \t]*){2,}$)/;

export type FootnoteContext = {
  /** Lower-cased label -> the note's raw inline text. */
  defs: Map<string, string>;
  /** Lower-cased labels in the order they were first referenced. */
  order: string[];
  /** Whether a note's first reference already carries the back-link target id. */
  anchored: Set<string>;
  serial: number;
};

let renders = 0;

/**
 * The document with its footnote definitions blanked out, and the
 * definitions; null when it has none (the common case renders unchanged).
 */
export function collectFootnotes(lines: string[]): { body: string[]; defs: Map<string, string> } | null {
  if (!lines.some((line) => line.indexOf("[^") !== -1)) return null;
  const defs = new Map<string, string>();
  const body = lines.slice();
  let fence: { char: string; len: number } | null = null;
  for (let i = 0; i < body.length; i++) {
    const line = body[i] || "";
    const fm = FENCE.exec(line);
    if (fence) {
      const tr = line.trim();
      if (tr.length >= fence.len && tr.split("").every((ch) => ch === fence!.char)) fence = null;
      continue;
    }
    if (fm) {
      const marker = fm[2] || "";
      fence = { char: marker.charAt(0), len: marker.length };
      continue;
    }
    const dm = DEFINITION.exec(line);
    if (!dm) continue;
    const text = [dm[2] || ""];
    body[i] = "";
    let j = i + 1;
    for (; j < body.length; j++) {
      const next = body[j] || "";
      if (!next.trim() || DEFINITION.test(next) || (!/^\s/.test(next) && BLOCK_START.test(next))) break;
      text.push(next.trim());
      body[j] = "";
    }
    const key = (dm[1] || "").toLowerCase();
    if (!defs.has(key)) defs.set(key, text.join(" ").trim());
    i = j - 1;
  }
  return defs.size ? { body, defs } : null;
}

export function footnoteContext(defs: Map<string, string>): FootnoteContext {
  renders += 1;
  return { defs, order: [], anchored: new Set(), serial: renders };
}

function noteId(ctx: FootnoteContext, n: number): string {
  return "md-fn-" + ctx.serial + "-" + n;
}

function refId(ctx: FootnoteContext, n: number): string {
  return "md-fnref-" + ctx.serial + "-" + n;
}

/**
 * The superscript for a reference to `label`, or null when the document
 * defines no such note. `links: false` is the no-resources mode: no anchor.
 */
export function footnoteRef(ctx: FootnoteContext, label: string, links: boolean): string | null {
  const key = label.toLowerCase();
  if (!ctx.defs.has(key)) return null;
  let index = ctx.order.indexOf(key);
  if (index < 0) {
    ctx.order.push(key);
    index = ctx.order.length - 1;
  }
  const n = index + 1;
  if (!links) return '<sup class="md-fnref">' + n + "</sup>";
  let idAttr = "";
  if (!ctx.anchored.has(key)) {
    ctx.anchored.add(key);
    idAttr = ' id="' + refId(ctx, n) + '"';
  }
  return (
    '<sup class="md-fnref"><a class="md-fn-link" href="#' +
    noteId(ctx, n) +
    '" data-md-fn="' +
    noteId(ctx, n) +
    '"' +
    idAttr +
    ">" +
    n +
    "</a></sup>"
  );
}

/**
 * The notes section, in first-reference order. `inline` renders a note's
 * text (it may reference further notes, which are appended and listed too).
 */
export function footnoteSection(
  ctx: FootnoteContext,
  inline: (text: string) => string,
  links: boolean,
): string {
  if (!ctx.order.length) return "";
  let items = "";
  for (let i = 0; i < ctx.order.length; i++) {
    const key = ctx.order[i] || "";
    const n = i + 1;
    const back = links
      ? ' <a class="md-fn-link md-fn-back" href="#' +
        refId(ctx, n) +
        '" data-md-fn="' +
        refId(ctx, n) +
        '" aria-label="' +
        footnoteT("md.footnote.back", n).replace(/"/g, "&quot;") +
        '">↩</a>'
      : "";
    items += '<li id="' + noteId(ctx, n) + '">' + inline(ctx.defs.get(key) || "") + back + "</li>";
  }
  return (
    '<section class="md-footnotes" aria-label="' +
    footnoteT("md.footnotes").replace(/"/g, "&quot;") +
    '"><ol>' +
    items +
    "</ol></section>"
  );
}

type Closest = { closest?: (selector: string) => Element | null };

let bound = false;

/**
 * Idempotent. `md/index.ts` binds `document` at import. Only a footnote link
 * that still has its `href` is taken over (a preview that stripped its links
 * stays inert), and only when its target is on the page.
 */
export function bindFootnoteLinks(root: Pick<Document, "addEventListener">): void {
  if (bound) return;
  bound = true;
  root.addEventListener("click", (event) => {
    const target = event.target as Closest | null;
    const link = target && typeof target.closest === "function" ? target.closest("a.md-fn-link[href]") : null;
    if (!link || typeof document === "undefined") return;
    const node = document.getElementById(link.getAttribute("data-md-fn") || "");
    if (!node) return;
    event.preventDefault();
    if (!node.hasAttribute("tabindex")) node.setAttribute("tabindex", "-1");
    node.scrollIntoView({ block: "center" });
    node.focus({ preventScroll: true });
  });
}

/** Test seam: forget the one-time bind. */
export function resetFootnoteBinding(): void {
  bound = false;
}
