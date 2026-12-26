/**
 * Self-contained markdown renderer. Port of app.js:12709-12876.
 *
 * Invariants (do not "modernize"):
 *  1. STREAMING SAFETY — an unclosed fence still renders as code, never as
 *     headings / a leaked ```lang line.
 *  2. Inline code spans are tokenized out first so emphasis/link processing
 *     never touches their contents.
 *  3. Whole-string esc() runs before any markup replacement.
 *  4. Attribute captures go through escQuote.
 *  5. Link href scheme whitelist is exactly `(https?:|mailto:|/|#)`.
 *  6. No marked, no DOMPurify.
 *
 * mdCodeBlock's copy chrome reads the real dictionary; `copy.ts` handles its
 * clicks (one delegated listener, like app.js).
 */

import { withBase } from "../../base-path";
import { t } from "../../i18n/runtime";
import { esc, escQuote } from "./esc";
import {
  collectFootnotes,
  footnoteContext,
  footnoteRef,
  footnoteSection,
  type FootnoteContext,
} from "./footnotes";
import { mdHighlight } from "./highlight";

const COPY_ICON =
  '<svg class="ic-svg" width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect width="14" height="14" x="8" y="8" rx="2" ry="2"/><path d="M4 16c-1.1 0-2-.9-2-2V4c0-1.1.9-2 2-2h10c1.1 0 2 .9 2 2"/></svg>';

export function mdCodeBlock(code: string, lang: string): string {
  const label = (lang || "").trim();
  return (
    '<div class="codeblock">' +
    '<div class="cb-head"><span class="cb-lang">' +
    esc(label || "text") +
    "</span>" +
    '<button class="cb-copy" type="button" title="' +
    esc(t("code.copy.title")) +
    '">' +
    COPY_ICON +
    '<span class="cb-copy-t">' +
    esc(t("msgAction.copy")) +
    "</span></button></div>" +
    "<pre><code>" +
    mdHighlight(code, label) +
    "</code></pre></div>"
  );
}

/**
 * 0.2.0 stored every default completion link as `/api/artifacts/<id>`, a path
 * the contract-v1 gateway answers with 404 (it deliberately has no
 * un-versioned alias), so a reopened session's "Artifacts:" list was dead.
 * Exactly that one-segment form is rewritten onto the versioned reader; any
 * other href -- deeper paths, a query or fragment, dot segments -- is left as
 * written.
 */
const LEGACY_ARTIFACT_HREF = /^\/api\/artifacts\/([^/?#]+)$/;

/**
 * G-10: a path-absolute link in stored text names this app's root, so it is
 * drawn with the base path in front (`withBase`); the text itself keeps the
 * root-absolute form. Unset, `withBase` returns the link unchanged.
 */
function mdHref(href: string): string {
  const m = LEGACY_ARTIFACT_HREF.exec(href);
  const segment = m ? m[1] || "" : "";
  if (!segment || segment === "." || segment === "..") return withBase(href);
  return withBase("/api/v1/artifacts/" + segment);
}

const MDC0 = String.fromCharCode(0xe000);
const MDC1 = String.fromCharCode(0xe001);
const mdCodeRestore = new RegExp(MDC0 + "(\\d+)" + MDC1, "g");
const MDM0 = String.fromCharCode(0xe002);
const MDM1 = String.fromCharCode(0xe003);
const mdMathRestore = new RegExp(MDM0 + "(\\d+)" + MDM1, "g");
const MDF0 = String.fromCharCode(0xe004);
const MDF1 = String.fromCharCode(0xe005);
const mdNoteRestore = new RegExp(MDF0 + "(\\d+)" + MDF1, "g");
const MDA0 = String.fromCharCode(0xe006);
const MDA1 = String.fromCharCode(0xe007);
const mdAttrRestore = new RegExp(MDA0 + "(\\d+)" + MDA1, "g");
const MDT0 = String.fromCharCode(0xe008);
const MDT1 = String.fromCharCode(0xe009);
const mdTypedRestore = new RegExp(MDT0 + "(\\d)" + MDT1, "g");
/** Every marker character above, as the text itself may hold it. */
const MD_MARKERS = /[\ue000-\ue009]/g;

/** A marker character in the text (a private font's glyph, or a placeholder typed by hand) is set aside as well. */
function setTypedAside(t: string): string {
  return t.replace(MD_MARKERS, (c) => MDT0 + (c.charCodeAt(0) - 0xe000) + MDT1);
}

function putTypedBack(t: string): string {
  return t.replace(mdTypedRestore, (_m, k: string) => String.fromCharCode(0xe000 + +k));
}
/** H-105: a footnote reference, `[^label]`. */
const FOOTNOTE_REF = /\[\^([^\]\s]+)\]/g;

/** Rendering options. Omitted, every surface renders the same way (math included, H-36). */
export type MdRenderOptions = {
  /**
   * `"none"` is the notebook-only mode (F7): the rendered markdown belongs to a
   * file that must not make the preview load or execute anything. No `<img>`
   * and no `<a>` is produced anywhere (including nested quotes/lists/tables):
   * an image becomes its escaped alt text only, and a link becomes plain
   * `text (url)`. `"default"` / omitted keeps today's behaviour byte for byte.
   */
  resources?: "default" | "none";
  /**
   * TeX math (`$…$`, `$$…$$`, `\(…\)`, `\[…\]`) becomes an inert
   * `.md-math` element holding the escaped source, which `typesetMath`
   * replaces later (the page watcher in `math.ts` does it for every surface).
   * H-36: on by default, so the conversation, its previews and the file
   * viewer share one configuration; `false` opts out, and the no-resources
   * mode (`resources: "none"`) keeps it off unless it asks for `true`.
   */
  math?: boolean;
  /**
   * A relative image (`![a](growth.png)`) becomes `<img data-md-src>` with no
   * `src`, for the Artifact viewer to resolve against sibling Artifacts.
   * Ignored with `resources: "none"`.
   */
  relativeImages?: boolean;
};

/** What `renderMd` hands its own inline calls: the document's footnotes (H-105). */
type MdInternalOptions = MdRenderOptions & { footnotes?: FootnoteContext };

/** H-36: whether these options render TeX (see `MdRenderOptions.math`). */
function mathOn(options: MdRenderOptions): boolean {
  return options.math ?? options.resources !== "none";
}

/** One formula: its TeX, whether it is display math, and the text as written (delimiters included). */
type MdMath = { tex: string; display: boolean; raw: string };

/** How far an inline `$` looks for its closing `$`: bounds the scan on long `$` runs. */
const INLINE_MATH_WINDOW = 1000;

function isSpace(ch: string | undefined): boolean {
  return ch === undefined || /\s/.test(ch);
}

/** TeX's own characters, or a leading subscript: what a formula has and `$HOME/$USER` has not. */
const TEX_MARK = /[\\^{]|^_/;

/** An ordinal written straight onto a formula: "the $i$th row". */
const ORDINAL = /^(?:th|st|nd|rd)(?![A-Za-z])/;

/**
 * R's accessor (`df$col`, `fit1$coef`, `summary(m)$r2`): a `$` a name runs
 * into and a name follows. `H$_2$O` and `37$^\circ$C` are not that.
 */
function isAccessor(before: string, after: string): boolean {
  return /[A-Za-z0-9_)\]]/.test(before) && /[A-Za-z]/.test(after);
}

/** A shell variable in braces (`${HOME}`), matched at its `$`. */
const SHELL_BRACED = /\$\{[A-Za-z_][A-Za-z0-9_]*\}/y;

/** Whether the `$` at `at` writes a shell variable in braces: such a `$` neither opens nor closes TeX. */
function isShellBraced(t: string, at: number): boolean {
  if (t.charAt(at + 1) !== "{") return false;
  SHELL_BRACED.lastIndex = at;
  return SHELL_BRACED.test(t);
}

/**
 * Whether the `$` that ends `tex` closes it, by what comes `after`. Never
 * before a digit (Pandoc), and never before `_`, `^` or `\`: that `$` opens a
 * formula written straight onto a symbol (`H$_2$O`, `37$^\circ$C`), so a
 * price earlier in the line does not pair with it. Before an ASCII letter
 * only when `tex` is plainly TeX or the letters are an ordinal: a unit or an
 * element set straight after a formula is how a scientist writes, two shell
 * variables in a row are not.
 */
function closesMath(tex: string, after: string): boolean {
  if (/^[0-9_^\\]/.test(after)) return false;
  if (!/^[A-Za-z]/.test(after)) return true;
  return TEX_MARK.test(tex) || ORDINAL.test(after);
}

/**
 * Tokenize TeX math out of one inline run, before any escaping or emphasis can
 * touch its `_`, `*`, `<` or `&`. Pandoc's rule decides a single `$`: the
 * opener is followed by a non-space, the closer is preceded by a non-space and
 * not followed by a digit, so "$5 and $10" stays text. Three more keep prose
 * dollars out of formulas (R1-UIA-1): R's accessor never opens (`isAccessor`),
 * a closer an ASCII letter follows needs TeX in front of it (`closesMath`:
 * `$\mu$M` and `H$_2$O` render, `$HOME/$USER` does not), and the first `$`
 * the scan meets that cannot close ends it, so a price never pairs with a
 * dollar further on. A shell variable in braces (`${HOME}/bin:${PATH}`) is
 * text: its `$` neither opens nor closes. `\$` is a literal dollar. A delimiter with no partner is
 * left exactly as written.
 */
function tokenizeMath(t: string, out: MdMath[]): string {
  let result = "";
  let noDisplayClose = false;
  let noParenClose = false;
  let noBracketClose = false;
  const push = (tex: string, display: boolean, raw: string): string => {
    out.push({ tex, display, raw });
    return MDM0 + (out.length - 1) + MDM1;
  };
  let i = 0;
  while (i < t.length) {
    const ch = t.charAt(i);
    const next = t.charAt(i + 1);
    if (ch === "\\" && next === "$") {
      result += "$";
      i += 2;
      continue;
    }
    if (ch === "\\" && (next === "(" || next === "[")) {
      const display = next === "[";
      const closer = display ? "\\]" : "\\)";
      const known = display ? noBracketClose : noParenClose;
      const end = known ? -1 : t.indexOf(closer, i + 2);
      if (end < 0) {
        if (display) noBracketClose = true;
        else noParenClose = true;
      } else if (end > i + 2) {
        result += push(t.slice(i + 2, end), display, t.slice(i, end + 2));
        i = end + 2;
        continue;
      }
    }
    if (ch === "$" && next === "$") {
      const end = noDisplayClose ? -1 : t.indexOf("$$", i + 2);
      if (end < 0) noDisplayClose = true;
      else if (end > i + 2) {
        result += push(t.slice(i + 2, end), true, t.slice(i, end + 2));
        i = end + 2;
        continue;
      }
      result += "$$";
      i += 2;
      continue;
    }
    if (ch === "$" && !isSpace(next) && !isAccessor(t.charAt(i - 1), next) && !isShellBraced(t, i)) {
      const limit = Math.min(t.length, i + 1 + INLINE_MATH_WINDOW);
      let close = -1;
      for (let j = i + 1; j < limit; j++) {
        const c = t.charAt(j);
        if (c === "\\") {
          j++;
          continue;
        }
        if (c === "$") {
          if (!isSpace(t.charAt(j - 1)) && !isShellBraced(t, j) && closesMath(t.slice(i + 1, j), t.slice(j + 1, j + 4))) {
            close = j;
          }
          break;
        }
      }
      if (close > i + 1) {
        result += push(t.slice(i + 1, close), false, t.slice(i, close + 1));
        i = close + 1;
        continue;
      }
    }
    result += ch;
    i++;
  }
  return result;
}

/**
 * The inert element `typesetMath` turns into rendered math. Display math found
 * inside a paragraph stays a `<span>`: a `<div>` there would close the `<p>`.
 */
function mathElement(tex: string, display: boolean, block = false): string {
  const source = esc(tex.trim());
  if (block) return '<div class="md-math md-math-block" data-display="1">' + source + "</div>";
  return '<span class="md-math" data-display="' + (display ? "1" : "0") + '">' + source + "</span>";
}

/** A link/image target with no scheme, no leading `/` and no fragment: a sibling file. */
function isRelativeTarget(src: string): boolean {
  return !!src && !/^[a-z][a-z0-9+.-]*:/i.test(src) && !/^[/#?\\]/.test(src);
}

export function mdInline(t: string | null | undefined, options: MdRenderOptions = {}): string {
  // From here on a placeholder names only what this call took out. One typed by
  // hand used to be given back too, and a few hundred of them, each inside what
  // another names, grew into a page of many megabytes.
  t = setTypedAside(String(t == null ? "" : t));
  const codes: string[] = [];
  t = t.replace(/`([^`]+)`/g, (_m, c: string) => {
    codes.push(c);
    return MDC0 + (codes.length - 1) + MDC1;
  });
  const maths: MdMath[] = [];
  if (mathOn(options)) {
    t = tokenizeMath(t, maths);
    // A code span inside a formula is part of the formula as written, so it
    // goes back here. The passes below restore the markers the text holds; one
    // that a formula took with it was never among them.
    const withCode = (value: string): string =>
      value.replace(mdCodeRestore, (m: string, k: string) => (codes[+k] == null ? m : "`" + codes[+k] + "`"));
    for (const math of maths) {
      math.tex = withCode(math.tex);
      math.raw = withCode(math.raw);
    }
  }
  const notes: string[] = [];
  const noteSources: string[] = [];
  const footnotes = (options as MdInternalOptions).footnotes;
  if (footnotes) {
    t = t.replace(FOOTNOTE_REF, (m: string, label: string) => {
      const ref = footnoteRef(footnotes, putTypedBack(label), options.resources !== "none");
      if (ref == null) return m;
      notes.push(ref);
      noteSources.push(m);
      return MDF0 + (notes.length - 1) + MDF1;
    });
  }
  t = esc(t);
  // What is set aside is text as written. A code span, a formula or a
  // footnote reference inside a link target or an alt text goes back to its
  // source here, not to the element drawn for it later: that element's own
  // quotes ended the attribute it was restored into. The reference goes first:
  // its source may itself hold a code span's or a formula's placeholder.
  const asWritten = (value: string): string =>
    value
      .replace(mdNoteRestore, (_m, k: string) => esc(noteSources[+k]))
      .replace(mdCodeRestore, (_m, k: string) => (codes[+k] == null ? "" : "`" + esc(codes[+k]) + "`"))
      .replace(mdMathRestore, (_m, k: string) => esc(maths[+k]?.raw));
  // A link's or an image's attributes, and a link target shown as text, are
  // set aside until emphasis has run: `_draft_` in a URL became <em> inside
  // the href, and `_see [a](…) now_` opened emphasis inside `target="_blank"`.
  const attrs: string[] = [];
  const keep = (value: string): string => {
    attrs.push(asWritten(value));
    return MDA0 + (attrs.length - 1) + MDA1;
  };
  // esc() now also escapes quotes (F-08). Capture groups interpolated into a
  // double-quoted HTML attribute still go through escQuote so an alt/href/src
  // value cannot close the attribute even if a future edit reorders the chain.
  // Bracket text excludes `[` as well as `]`: with `[^\]]` every `[` of a
  // long run rescanned the rest of it looking for a `]` (quadratic: 20,000
  // `[` took ~170ms per render). An unbalanced `[` is not link text anyway.
  if (options.resources === "none") {
    // F7: an image is only its escaped alt text; a link is plain text plus the
    // URL in parentheses. Nothing here can become an element or an attribute.
    t = t.replace(/!\[([^[\]]*)\]\([^)]*\)/g, (_m, alt: string) => alt);
    t = t.replace(
      /\[([^[\]]+)\]\(([^)]*)\)/g,
      (_m, text: string, href: string) => (href ? text + " (" + keep(href) + ")" : text),
    );
  } else {
    t = t.replace(
      /!\[([^[\]]*)\]\((data:image\/(?:png|jpeg|gif|webp);base64,[A-Za-z0-9+/=]+)\)/g,
      (_m, alt: string, src: string) =>
        '<img' + keep(' alt="' + escQuote(alt) + '" src="' + src + '"') + ">",
    );
    t = t.replace(
      /!\[([^[\]]*)\]\((https?:\/\/[^\s)]+)\)/g,
      (_m, alt: string, src: string) =>
        '<img' + keep(' alt="' + escQuote(alt) + '" src="' + escQuote(src) + '"') + ">",
    );
    if (options.relativeImages) {
      // No `src`: the viewer resolves the path against sibling Artifacts and
      // loads the bytes through its bounded read. `src` here is already
      // escaped, so the attribute decodes back to exactly what was written.
      t = t.replace(/!\[([^[\]]*)\]\(([^\s)]+)\)/g, (m: string, alt: string, src: string) =>
        isRelativeTarget(src)
          ? "<img" + keep(' class="md-relimg" alt="' + escQuote(alt) + '" data-md-src="' + escQuote(src) + '"') + ">"
          : m,
      );
    }
    t = t.replace(
      /\[([^[\]]+)\]\(((?:https?:|mailto:|\/|#)[^\s)]+)\)/g,
      (_m, text: string, href: string) =>
        "<a" + keep(' href="' + escQuote(mdHref(href)) + '" target="_blank" rel="noopener"') + ">" + text + "</a>",
    );
    // A target the whitelist refused stays text, as written. The target
    // stops at a bracket, so a long run of `[x](` is scanned once.
    t = t.replace(/\[([^[\]]+)\]\(([^\s()[\]]+)\)/g, (_m, text: string, target: string) =>
      "[" + text + "](" + keep(target) + ")",
    );
  }
  t = t.replace(/\*\*\*([^*]+?)\*\*\*/g, "<strong><em>$1</em></strong>");
  t = t.replace(/\*\*([^*]+?)\*\*/g, "<strong>$1</strong>");
  // ART-8: `\w` is ASCII-only, so an underscore between CJK letters
  // ("队列_临床_标志物.csv") opened emphasis and the underscores vanished.
  // Intraword means any Unicode letter or digit, as in CommonMark.
  t = t.replace(/(^|[^\p{L}\p{N}_*])__([^_]+?)__(?![\p{L}\p{N}_])/gu, "$1<strong>$2</strong>");
  t = t.replace(/(^|[^*])\*([^*\n]+?)\*/g, "$1<em>$2</em>");
  t = t.replace(/(^|[^\p{L}\p{N}_])_([^_\n]+?)_(?![\p{L}\p{N}_])/gu, "$1<em>$2</em>");
  t = t.replace(/~~([^~]+?)~~/g, "<del>$1</del>");
  if (attrs.length) t = t.replace(mdAttrRestore, (m: string, k: string) => attrs[+k] ?? m);
  t = t.replace(mdCodeRestore, (_m, k: string) => {
    const idx = +k;
    return "<code>" + esc(codes[idx]) + "</code>";
  });
  if (maths.length) {
    t = t.replace(mdMathRestore, (m: string, k: string) => {
      const math = maths[+k];
      return math ? mathElement(math.tex, math.display) : m;
    });
  }
  if (notes.length) t = t.replace(mdNoteRestore, (m: string, k: string) => notes[+k] ?? m);
  return putTypedBack(t);
}

/**
 * A display-math block starting on `lines[start]`: `$$` or `\[` opens it and
 * the matching closer ends a line (possibly the same one). Null when the
 * line opens nothing or the block never closes -- then it stays text.
 */
function mathBlock(
  lines: string[],
  start: number,
  n: number,
): { tex: string; next: number } | null {
  const first = (lines[start] || "").trim();
  const opener = first.startsWith("$$") ? "$$" : first.startsWith("\\[") ? "\\[" : "";
  if (!opener) return null;
  const closer = opener === "$$" ? "$$" : "\\]";
  const rest = first.slice(2);
  // One line: `$$ x $$`. A closer inside the line followed by more text is
  // inline display math in a paragraph, not a block.
  if (rest.endsWith(closer) && rest.length >= closer.length) {
    const body = rest.slice(0, rest.length - closer.length);
    if (body.indexOf(closer) !== -1) return null;
    return body.trim() ? { tex: body, next: start + 1 } : null;
  }
  if (rest.indexOf(closer) !== -1) return null;
  const body = [rest];
  for (let i = start + 1; i < n; i++) {
    const line = (lines[i] || "").trim();
    if (line.endsWith(closer)) {
      body.push(line.slice(0, line.length - closer.length));
      const tex = body.join("\n");
      return tex.trim() ? { tex, next: i + 1 } : null;
    }
    // A blank line ends a paragraph, and an unclosed block must not swallow
    // the rest of the document.
    if (!line) return null;
    body.push(lines[i] || "");
  }
  return null;
}

type MdListItem = { indent: number; ordered: boolean; text: string };
type MdListCursor = { v: number };

/**
 * Nesting past this renders flat. Both nestings recurse once per level, and
 * a pathological answer (12,000 `>`, or 12,000 ever-deeper list items)
 * overflowed the stack and took the whole history render down with it.
 */
const MAX_NESTING = 32;

/** H-37: a GFM task item, `[ ]` / `[x]` opening the item's text. */
const TASK_ITEM = /^\[([ xX])\](?:[ \t]+|$)/;

/**
 * One list item's content. A task item becomes a read-only checkbox before
 * its text (GFM task lists); the box is `disabled`, so the rendered answer
 * can never be mistaken for an editable checklist.
 */
function mdListItem(text: string, nested: string, options: MdRenderOptions): string {
  const task = TASK_ITEM.exec(text);
  if (!task) return "<li>" + mdInline(text, options) + nested + "</li>";
  const checked = task[1] !== " ";
  return (
    '<li class="md-task"><input type="checkbox" class="md-task-box" disabled' +
    (checked ? " checked" : "") +
    "> " +
    mdInline(text.slice(task[0].length), options) +
    nested +
    "</li>"
  );
}

/**
 * One list: every item indented past its `parent` item (-1 at the top), each
 * holding the items indented past itself. An item indented between two levels
 * joins the deeper list, as CommonMark reads it: it is still inside the
 * parent item, so no item is ever left out of the tree (they were dropped,
 * with every item after them).
 */
function mdBuildList(
  items: MdListItem[],
  cur: MdListCursor,
  depth: number,
  options: MdRenderOptions,
  parent = -1,
): string {
  const start = items[cur.v];
  if (!start) return "<ul></ul>";
  const ordered = start.ordered;
  const nests = depth < MAX_NESTING;
  let html = "<" + (ordered ? "ol" : "ul") + ">";
  while (cur.v < items.length) {
    const item = items[cur.v];
    if (!item || item.indent <= parent) break;
    cur.v++;
    let nested = "";
    const next = items[cur.v];
    if (next && next.indent > item.indent && nests) nested = mdBuildList(items, cur, depth + 1, options, item.indent);
    html += mdListItem(item.text, nested, options);
  }
  return html + "</" + (ordered ? "ol" : "ul") + ">";
}

function mdList(
  lines: string[],
  start: number,
  n: number,
  options: MdRenderOptions,
): { html: string; next: number } {
  const itemRe = /^(\s*)([-*+]|\d+[.)])[ \t]+(.*)$/;
  const items: MdListItem[] = [];
  let i = start;
  while (i < n) {
    const line = lines[i] ?? "";
    const m = line.match(itemRe);
    if (m) {
      items.push({
        indent: (m[1] || "").replace(/\t/g, "  ").length,
        ordered: /\d/.test(m[2] || ""),
        text: m[3] || "",
      });
      i++;
    } else if (!line.trim()) {
      let k = i + 1;
      while (k < n && !(lines[k] || "").trim()) k++;
      if (k < n && itemRe.test(lines[k] || "")) {
        i = k;
        continue;
      }
      break;
    } else if (/^\s+\S/.test(line) && items.length) {
      const last = items[items.length - 1];
      if (last) last.text += " " + line.trim();
      i++;
    } else break;
  }
  return { html: mdBuildList(items, { v: 0 }, 0, options), next: i };
}

export function renderMd(src: string | null | undefined, options: MdRenderOptions = {}): string {
  const lines = String(src == null ? "" : src)
    .replace(/\r\n?/g, "\n")
    .split("\n");
  // H-105: footnote definitions leave the body and are listed at the end.
  const notes = collectFootnotes(lines);
  if (!notes) return renderLines(lines, 0, options);
  const inner: MdInternalOptions = { ...options, footnotes: footnoteContext(notes.defs) };
  const html = renderLines(notes.body, 0, inner);
  return (
    html +
    footnoteSection(inner.footnotes!, (text) => mdInline(text, inner), options.resources !== "none")
  );
}

function renderLines(lines: string[], quoteDepth: number, options: MdRenderOptions): string {
  const n = lines.length;
  let i = 0;
  let html = "";
  const fenceRe = /^(\s*)(`{3,}|~{3,})[ \t]*([\w+#.\-]*)[ \t]*$/;
  const listRe = /^(\s*)([-*+]|\d+[.)])[ \t]+/;
  const hrRe = /^\s*([-*_])[ \t]*(?:\1[ \t]*){2,}$/;
  // Table delimiter row, matched cell-by-cell so there is no nested-quantifier
  // regex to catastrophically backtrack (ReDoS-safe). A cell is `:?-+:?` padded.
  const cellDelimRe = /^[ \t]*:?-+:?[ \t]*$/;
  const isDelimRow = (s: string): boolean => {
    let tr = s.trim();
    if (tr.indexOf("-") === -1) return false;
    if (tr.charAt(0) === "|") tr = tr.slice(1);
    if (tr.charAt(tr.length - 1) === "|") tr = tr.slice(0, -1);
    const parts = tr.split("|");
    for (let j = 0; j < parts.length; j++) {
      if (!cellDelimRe.test(parts[j] || "")) return false;
    }
    return true;
  };
  const looksTable = (idx: number): boolean => {
    const row = lines[idx];
    const next = lines[idx + 1];
    return (
      row != null &&
      row.indexOf("|") !== -1 &&
      idx + 1 < n &&
      next != null &&
      isDelimRow(next)
    );
  };
  while (i < n) {
    const line = lines[i] ?? "";
    const fm = line.match(fenceRe);
    if (fm) {
      const marker = fm[2] || "";
      const fchar = marker.charAt(0);
      const flen = marker.length;
      const lang = fm[3] || "";
      const code: string[] = [];
      i++;
      // Closing fence detected without a dynamically-built RegExp (regex-injection
      // safe): a line that trims to >= flen of the same fence char and nothing else.
      const isClose = (s: string): boolean => {
        const tr = s.trim();
        if (tr.length < flen) return false;
        for (let j = 0; j < tr.length; j++) if (tr.charAt(j) !== fchar) return false;
        return true;
      };
      while (i < n && !isClose(lines[i] || "")) {
        code.push(lines[i] || "");
        i++;
      }
      if (i < n) i++;
      html += mdCodeBlock(code.join("\n"), lang);
      continue;
    }
    if (!line.trim()) {
      i++;
      continue;
    }
    if (mathOn(options)) {
      const block = mathBlock(lines, i, n);
      if (block) {
        html += mathElement(block.tex, true, true);
        i = block.next;
        continue;
      }
    }
    const hm = line.match(/^(#{1,6})[ \t]+(.*?)[ \t]*#*$/);
    if (hm) {
      const lv = (hm[1] || "").length;
      html += "<h" + lv + ">" + mdInline(hm[2], options) + "</h" + lv + ">";
      i++;
      continue;
    }
    if (hrRe.test(line)) {
      html += "<hr>";
      i++;
      continue;
    }
    if (quoteDepth < MAX_NESTING && /^\s*>\s?/.test(line)) {
      const q: string[] = [];
      while (i < n && /^\s*>\s?/.test(lines[i] || "")) {
        q.push((lines[i] || "").replace(/^\s*>\s?/, ""));
        i++;
      }
      html += "<blockquote>" + renderLines(q, quoteDepth + 1, options) + "</blockquote>";
      continue;
    }
    if (looksTable(i)) {
      const cells = (r: string): string[] =>
        r
          .trim()
          .replace(/^\||\|$/g, "")
          .split("|")
          .map((x) => x.trim());
      const head = cells(lines[i] || "");
      i += 2;
      let t =
        "<table><thead><tr>" +
        head.map((c) => "<th>" + mdInline(c, options) + "</th>").join("") +
        "</tr></thead><tbody>";
      while (i < n && (lines[i] || "").indexOf("|") !== -1 && (lines[i] || "").trim()) {
        const r = cells(lines[i] || "");
        t +=
          "<tr>" +
          head.map((_c, ci) => "<td>" + mdInline(r[ci] || "", options) + "</td>").join("") +
          "</tr>";
        i++;
      }
      html += '<div class="md-table-wrap">' + t + "</tbody></table></div>";
      continue;
    }
    if (listRe.test(line)) {
      const lr = mdList(lines, i, n, options);
      html += lr.html;
      i = lr.next;
      continue;
    }
    const para = [line];
    i++;
    while (
      i < n &&
      (lines[i] || "").trim() &&
      !listRe.test(lines[i] || "") &&
      !fenceRe.test(lines[i] || "") &&
      !hrRe.test(lines[i] || "") &&
      !/^(#{1,6}[ \t]|\s*>)/.test(lines[i] || "") &&
      !looksTable(i) &&
      !(mathOn(options) && /^\s*(\$\$|\\\[)/.test(lines[i] || ""))
    ) {
      para.push(lines[i] || "");
      i++;
    }
    html += "<p>" + mdInline(para.join(" "), options) + "</p>";
  }
  return html;
}
