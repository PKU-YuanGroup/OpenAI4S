/**
 * G-114: the files a finished answer delivered, as thumbnail cards.
 *
 * The completion lists its primary deliverables under "Artifacts:" (产物：),
 * one link per file with the model's one-line description after it (G-105),
 * grouped by kind once there is more than one (`server/completions.py`); the
 * rest are already folded under "Other files" (`otherFiles.ts`). That list was
 * a column of links with up to three full-width images under them. After the
 * message renders, each item becomes a card in a grid: a thumbnail -- the
 * figure itself, a rendered excerpt of a Markdown report, a tinted excerpt of
 * a script, a table's rows × columns with its column types -- above the file's
 * link and description.
 *
 * Nothing is replaced: the list stays a list, each item keeps its own link
 * (so the Viewer still opens on a click, find-in-page still finds the name,
 * and the delivery checks still count the links), and the stored text is
 * unchanged (Copy, the rating key, exports). A list that does not have the
 * server's shape -- an item that is not one daemon Artifact link, the
 * "snapshot unavailable" form -- is left as it was. Thumbnails are read when
 * the card comes into view, three at a time, at most a 256 KiB prefix each;
 * an image card shows the image the way a message figure always has.
 */

import "./answerFiles.css";
import { t } from "../../i18n/runtime";
import { artifacts as artifactsSignal } from "../../stores/artifacts";
import { readArtifactPrefix, THUMB_READ_MAX_BYTES } from "../artifacts/api";
import { countText } from "../artifacts/copy";
import { FOLD_FIRST, FOLD_PAGE, foldItems } from "../artifacts/fold";
import type { ArtifactRow } from "../artifacts/types";
import { readWordExcerpt, WORD_EXT } from "../artifacts/word-summary";
import { delimiterFor, parseDelimited } from "../csv/csv";
import { paintIcon } from "../icons/paths";
import { mdHighlight } from "../md/highlight";
import { renderMd } from "../md/render";
import { API } from "../ws/connect";
import { historyT } from "./copy";

/** The server's heading over the primary deliverables, in either language. */
const HEADING = /^(?:Artifacts|产物)\s*[:：]$/;

export function isArtifactsHeading(text: string | null | undefined): boolean {
  return HEADING.test(String(text || "").trim());
}

export type FileKind = "image" | "markdown" | "code" | "table" | "word" | "file";

const IMAGE = /\.(png|jpe?g|gif|webp|svg)$/i;
const MARKDOWN = /\.(md|markdown)$/i;
const TABLE = /\.(csv|tsv)$/i;
/** Script and config files, with the language their excerpt is tinted as. */
const CODE: Record<string, string> = {
  py: "python",
  r: "r",
  jl: "julia",
  js: "javascript",
  mjs: "javascript",
  ts: "typescript",
  sh: "bash",
  bash: "bash",
  zsh: "bash",
  sql: "sql",
  json: "json",
  yaml: "yaml",
  yml: "yaml",
  toml: "toml",
  c: "c",
  h: "c",
  cpp: "cpp",
  cc: "cpp",
  hpp: "cpp",
  java: "java",
  go: "go",
  rs: "rust",
  rb: "ruby",
  css: "css",
  xml: "xml",
  tex: "latex",
};

function extension(name: string): string {
  const match = /\.([a-z0-9]+)$/i.exec(String(name || "").trim());
  return match ? (match[1] as string).toLowerCase() : "";
}

/** What kind of thumbnail a file gets, by its name. */
export function fileKind(name: string): FileKind {
  const n = String(name || "").trim();
  if (IMAGE.test(n)) return "image";
  if (MARKDOWN.test(n)) return "markdown";
  if (TABLE.test(n)) return "table";
  // H-104: a Word file's card shows the text the server's converter read.
  if (WORD_EXT.test(n)) return "word";
  if (CODE[extension(n)]) return "code";
  return "file";
}

/** The fence language a code excerpt is tinted as. */
export function codeLanguage(name: string): string {
  return CODE[extension(name)] || "";
}

export type ColumnType = "number" | "date" | "boolean" | "text" | "empty";

const NUMBER = /^[-+]?(?:\d+(?:[.,]\d+)*(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?%?$|^[-+]?(?:inf|infinity|nan)$/i;
const DATE = /^\d{4}-\d{2}-\d{2}(?:[ T]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?)?$/;
const BOOLEAN = /^(?:true|false|yes|no)$/i;
const MISSING = /^(?:|na|n\/a|nan|null|none|-)$/i;

/** One column's type from its values: every value present has to agree. */
export function columnType(values: readonly string[]): ColumnType {
  const present = values.map((v) => String(v ?? "").trim()).filter((v) => !MISSING.test(v));
  if (!present.length) return "empty";
  if (present.every((v) => BOOLEAN.test(v))) return "boolean";
  if (present.every((v) => NUMBER.test(v))) return "number";
  if (present.every((v) => DATE.test(v))) return "date";
  return "text";
}

export type TableSummary = {
  /** Data rows (header excluded): exact, or a lower bound when only a prefix was read. */
  rows: number;
  atLeast: boolean;
  /** Without a type where a prefix holds no whole row to read it from. */
  columns: Array<{ name: string; type?: ColumnType }>;
};

/** Data rows a column's type is read from. */
const TYPE_ROWS = 200;

/** The shape and column types of a delimited table from (a prefix of) its text. */
export function tableSummary(text: string, name: string, truncated: boolean): TableSummary | null {
  const src = String(text || "").replace(/^﻿/, "");
  const firstLine = src.split("\n", 1)[0] || "";
  // A prefix ends inside a row: only whole rows are counted.
  const rows = parseDelimited(src, delimiterFor(name, null, firstLine), truncated).filter((row) => row.some((c) => c.trim()));
  const header = rows[0];
  if (!header || !header.length) return null;
  const data = rows.slice(1);
  const width = Math.max(header.length, ...data.slice(0, TYPE_ROWS).map((row) => row.length));
  const columns = Array.from({ length: width }, (_v, i) => {
    const name = String(header[i] ?? "").trim() || String(i + 1);
    if (truncated && !data.length) return { name };
    return { name, type: columnType(data.slice(0, TYPE_ROWS).map((row) => row[i] ?? "")) };
  });
  return { rows: data.length, atLeast: truncated, columns };
}

/** "1,204 rows × 6 columns" / "至少 5,000 行 × 6 列", in the UI language. */
export function tableShapeText(summary: TableSummary): string {
  const n = summary.rows.toLocaleString();
  const rows = summary.atLeast
    ? historyT("answerFiles.rowsAtLeast", n)
    : summary.rows === 1
      ? historyT("answerFiles.row.one")
      : historyT("answerFiles.row.many", n);
  const width = summary.columns.length;
  const cols = width === 1 ? historyT("answerFiles.col.one") : historyT("answerFiles.col.many", width.toLocaleString());
  return rows + " × " + cols;
}

/** Columns a table card names (what fits its thumbnail); the rest are counted. */
export const SHOWN_COLUMNS = 3;

/** The first lines of a text excerpt, short enough for a thumbnail. */
export function excerpt(text: string, lines: number, chars: number): string {
  return String(text || "")
    .replace(/^﻿/, "")
    .replace(/\r/g, "")
    .split("\n")
    .slice(0, lines)
    .join("\n")
    .slice(0, chars)
    .replace(/\s+$/, "");
}

// --------------------------------------------------------------------------
// The answer's DOM
// --------------------------------------------------------------------------

function tag(node: unknown): string {
  return String((node as { tagName?: unknown } | null)?.tagName || "").toUpperCase();
}

function isList(node: unknown): node is HTMLElement {
  const name = tag(node);
  return name === "UL" || name === "OL";
}

function elementKids(node: Element): HTMLElement[] {
  return Array.from(node.children || []) as HTMLElement[];
}

/** A daemon Artifact link: the server wrote it and it serves this origin's bytes. */
function artifactLink(node: unknown): HTMLAnchorElement | null {
  if (tag(node) !== "A") return null;
  const href = (node as HTMLAnchorElement).getAttribute("href") || "";
  return href.startsWith(API + "/artifacts/") ? (node as HTMLAnchorElement) : null;
}

/** An item the server wrote: its first thing is one Artifact link (a description may follow). */
function fileItemLink(li: HTMLElement): HTMLAnchorElement | null {
  if (tag(li) !== "LI" || elementKids(li).some(isList)) return null;
  const link = artifactLink(elementKids(li)[0]);
  if (!link) return null;
  const before = String(li.textContent || "").trimStart();
  return before.startsWith(String(link.textContent || "").trim()) ? link : null;
}

/** The kind groups the server nests the files in ("Reports", "Figures", …), or null. */
function groupedLists(list: HTMLElement): HTMLElement[] | null {
  const items = elementKids(list);
  if (!items.length) return null;
  const nested: HTMLElement[] = [];
  for (const li of items) {
    const inner = elementKids(li).filter(isList);
    if (tag(li) !== "LI" || inner.length !== 1) return null;
    nested.push(inner[0] as HTMLElement);
  }
  return nested;
}

function allFiles(list: HTMLElement): boolean {
  const items = elementKids(list);
  return items.length > 0 && items.every((li) => !!fileItemLink(li));
}

/** Turn each "Artifacts:" list under `root` into cards; returns how many cards. */
export function cardAnswerFiles(root: ParentNode | null | undefined): number {
  if (!root || typeof (root as ParentNode).querySelectorAll !== "function" || typeof document === "undefined") return 0;
  let made = 0;
  for (const para of Array.from(root.querySelectorAll("p"))) {
    if (tag(para) !== "P" || !isArtifactsHeading(para.textContent)) continue;
    const list = (para as HTMLElement).nextElementSibling;
    if (!isList(list) || list.classList.contains("answer-files")) continue;
    const groups = groupedLists(list);
    const items: FileItem[] = [];
    if (groups && groups.every(allFiles)) {
      // One grid in the server's order (reports, figures, tables, other);
      // each card names its group, so a group of one is not a row of one.
      elementKids(list).forEach((group, i) => {
        const inner = groups[i] as HTMLElement;
        const label = Array.from(group.childNodes)
          .filter((node) => node !== inner)
          .map((node) => node.textContent || "")
          .join("")
          .trim();
        for (const li of elementKids(inner)) items.push({ li, link: fileItemLink(li) as HTMLAnchorElement, group: label });
      });
    } else if (allFiles(list)) {
      for (const li of elementKids(list)) items.push({ li, link: fileItemLink(li) as HTMLAnchorElement, group: "" });
    } else continue;
    while (list.firstChild) list.removeChild(list.firstChild);
    markGrid(list);
    made += foldCards(list, items);
  }
  return made;
}

type FileItem = { li: HTMLElement; link: HTMLAnchorElement; group: string };

/** The id or version id an answer's Artifact link names. */
function linkKey(link: HTMLAnchorElement): string {
  const match = /\/artifacts\/(?:versions\/)?([^/?#]+)/.exec(link.getAttribute("href") || "");
  if (!match) return "";
  try {
    return decodeURIComponent(match[1] as string);
  } catch {
    return match[1] as string;
  }
}

/** Ids and versions of the open session's starred or cited files: never folded (H-26, R1-UIB-13). */
function pinnedFiles(): Set<string> {
  const keys = new Set<string>();
  for (const row of (artifactsSignal.value as ArtifactRow[]) || []) {
    if (!row || !(row.cited === true || (Number(row.priority) || 0) > 0)) continue;
    for (const key of [row.id, row.artifact_id, row.version_id, row.latest_version_id]) if (key) keys.add(String(key));
  }
  return keys;
}

/**
 * R1-UIA-20: an answer that delivered 300 files drew 300 cards (1,392 nodes,
 * the transcript 13,261 px tall). As the session's file area folds them
 * (`artifacts/fold.ts`, R1-UIB-13): the first FOLD_FIRST cards, every starred
 * or cited file, and one "+N more" that adds FOLD_PAGE cards in place. A card
 * not shown is not built, so its thumbnail is not read. A reopened session
 * draws its messages before its file list arrives, so a file found starred or
 * cited later comes out of the fold then: live and reopened end the same.
 */
function foldCards(list: HTMLElement, items: FileItem[]): number {
  const pinned = pinnedFiles();
  const { shown, hidden } = foldItems(items, FOLD_FIRST, (item) => pinned.has(linkKey(item.link)));
  for (const item of shown) {
    cardItem(item.li, item.link, item.group);
    list.appendChild(item.li);
  }
  if (!hidden) return shown.length;
  const kept = new Set(shown);
  let rest = items.filter((item) => !kept.has(item));
  const moreItem = document.createElement("li");
  moreItem.className = "af-more-item";
  const more = document.createElement("button");
  more.type = "button";
  more.className = "af-more-files";
  moreItem.appendChild(more);
  list.appendChild(moreItem);
  let stop = (): void => {};
  const show = (batch: FileItem[]): void => {
    const add = new Set(batch);
    rest = rest.filter((item) => !add.has(item));
    // As the file area: one card left over is shown, not folded behind "+1 more".
    if (rest.length === 1) add.add(rest.pop() as FileItem);
    for (const item of items) {
      if (!add.has(item)) continue;
      cardItem(item.li, item.link, item.group);
      list.insertBefore(item.li, moreItem);
    }
    if (rest.length) {
      more.textContent = t("gen.more", countText(rest.length));
      return;
    }
    moreItem.remove();
    stop();
  };
  more.textContent = t("gen.more", countText(rest.length));
  more.onclick = () => show(rest.slice(0, FOLD_PAGE));
  let first = true;
  stop = artifactsSignal.subscribe(() => {
    if (first) {
      first = false;
      return;
    }
    if ((list as { isConnected?: boolean }).isConnected === false) return stop();
    const now = pinnedFiles();
    const found = rest.filter((item) => now.has(linkKey(item.link)));
    if (found.length) show(found);
  });
  return shown.length;
}

/** The grid is still a list: Safari drops a styled-away list's role unless it is said. */
function markGrid(list: HTMLElement): void {
  list.classList.add("answer-files");
  list.setAttribute("role", "list");
}

function cardItem(li: HTMLElement, link: HTMLAnchorElement, group: string): void {
  const name = String(link.textContent || "").trim();
  const kind = fileKind(name);
  li.classList.add("af-card", "af-" + kind);
  // The description: everything after the link, without the server's " — ".
  const desc = document.createElement("div");
  desc.className = "af-desc";
  let node = link.nextSibling;
  while (node) {
    const next = node.nextSibling;
    desc.appendChild(node);
    node = next;
  }
  const lead = desc.firstChild as (ChildNode & { data?: string }) | null;
  if (lead && typeof lead.data === "string") lead.data = lead.data.replace(/^\s*[—–-]\s*/, "");
  const thumb = document.createElement("div");
  thumb.className = "af-thumb";
  // The link is the card's name and its keyboard stop; the picture only repeats it.
  thumb.setAttribute("aria-hidden", "true");
  thumb.onclick = () => link.click();
  const body = document.createElement("div");
  body.className = "af-body";
  link.classList.add("af-name");
  link.title = name;
  while (li.firstChild) li.removeChild(li.firstChild);
  if (group) {
    const kind = document.createElement("span");
    kind.className = "af-kind";
    kind.textContent = group;
    body.appendChild(kind);
  }
  body.appendChild(link);
  if (String(desc.textContent || "").trim()) body.appendChild(desc);
  li.appendChild(thumb);
  li.appendChild(body);
  fillThumb(thumb, kind, link.getAttribute("href") || "", name);
}

// --------------------------------------------------------------------------
// Thumbnails
// --------------------------------------------------------------------------

const KIND_ICON: Record<FileKind, string> = {
  image: "file",
  markdown: "file-text",
  code: "terminal",
  table: "grid",
  word: "file-text",
  file: "file",
};

/** The card's stand-in when there is nothing to draw: the kind's glyph and the file's extension. */
function plainThumb(thumb: HTMLElement, kind: FileKind, name: string): void {
  thumb.textContent = "";
  thumb.classList.add("af-plain");
  const glyph = document.createElement("span");
  glyph.className = "af-glyph";
  paintIcon(glyph, KIND_ICON[kind], 22);
  thumb.appendChild(glyph);
  const ext = extension(name);
  if (ext) {
    const label = document.createElement("span");
    label.className = "af-ext";
    label.textContent = ext.toUpperCase();
    thumb.appendChild(label);
  }
}

/** Reads in flight at once (thumbnails share the page with the Files tab's own four). */
const READS_AT_ONCE = 3;
/** A Markdown or code excerpt needs the file's first few kilobytes, not 256 KiB. */
const EXCERPT_BYTES = 16 * 1024;

let active = 0;
const waiting: Array<() => void> = [];

function slot(): Promise<void> {
  if (active < READS_AT_ONCE) {
    active += 1;
    return Promise.resolve();
  }
  return new Promise((resolve) =>
    waiting.push(() => {
      active += 1;
      resolve();
    }),
  );
}

function release(): void {
  active = Math.max(0, active - 1);
  const next = waiting.shift();
  if (next) next();
}

type Read = { text: string; truncated: boolean };
/** One read per link and size; a failed read is forgotten so a later paint tries again. */
const reads = new Map<string, Promise<Read>>();

function readPrefix(href: string, maxBytes: number): Promise<Read> {
  const key = maxBytes + "|" + href;
  const hit = reads.get(key);
  if (hit) return hit;
  const promise = slot()
    .then(() => readArtifactPrefix(href, { maxBytes }))
    .finally(release);
  reads.set(key, promise);
  promise.catch(() => {
    if (reads.get(key) === promise) reads.delete(key);
  });
  return promise;
}

/** Fill `thumb` once it is about to be seen (at once where nothing can tell). */
function whenSeen(thumb: HTMLElement, fill: () => void): void {
  const Observer = (globalThis as { IntersectionObserver?: typeof IntersectionObserver }).IntersectionObserver;
  if (typeof Observer !== "function") {
    fill();
    return;
  }
  const observer = new Observer(
    (entries) => {
      if (!entries.some((entry) => entry.isIntersecting)) return;
      observer.disconnect();
      fill();
    },
    { rootMargin: "240px" },
  );
  observer.observe(thumb);
}

function fillThumb(thumb: HTMLElement, kind: FileKind, href: string, name: string): void {
  if (kind === "file" || !href) {
    plainThumb(thumb, kind, name);
    return;
  }
  if (kind === "image") {
    // As a message figure always was (`figures.ts`): the browser loads it lazily.
    const img = document.createElement("img");
    img.className = "af-img";
    img.alt = "";
    img.loading = "lazy";
    img.decoding = "async";
    img.onerror = () => plainThumb(thumb, kind, name);
    img.src = href;
    thumb.appendChild(img);
    return;
  }
  thumb.classList.add("af-loading");
  if (kind === "word") {
    whenSeen(thumb, () => fillWordThumb(thumb, href, name));
    return;
  }
  whenSeen(thumb, () => {
    const budget = kind === "table" ? THUMB_READ_MAX_BYTES : EXCERPT_BYTES;
    // A card repainted or gone meanwhile is not drawn into.
    const gone = (): boolean => thumb.isConnected === false || typeof document === "undefined";
    readPrefix(href, budget)
      .then((read) => {
        if (gone()) return;
        thumb.classList.remove("af-loading");
        if (kind === "table") paintTable(thumb, tableSummary(read.text, name, read.truncated), name);
        else paintExcerpt(thumb, kind, read.text, name);
      })
      .catch(() => {
        if (gone()) return;
        thumb.classList.remove("af-loading");
        plainThumb(thumb, kind, name);
      });
  });
}

/** One summary read per link, in the same three slots; a failure is forgotten. */
const wordReads = new Map<string, Promise<string | null>>();

/**
 * H-104: a `.docx` is a zip, so its bytes say nothing; the card asks the
 * server's converter for the document's opening text instead, and sets it as
 * text, one paragraph per line.
 */
function fillWordThumb(thumb: HTMLElement, href: string, name: string): void {
  const gone = (): boolean => thumb.isConnected === false || typeof document === "undefined";
  const key = name + "|" + href;
  let read = wordReads.get(key);
  if (!read) {
    const promise = slot()
      .then(() => readWordExcerpt(href, name))
      .finally(release);
    wordReads.set(key, promise);
    promise.catch(() => {
      if (wordReads.get(key) === promise) wordReads.delete(key);
    });
    read = promise;
  }
  read
    .then((text) => {
      if (gone()) return;
      thumb.classList.remove("af-loading");
      if (!text) {
        plainThumb(thumb, "word", name);
        return;
      }
      const box = document.createElement("div");
      box.className = "af-md af-word";
      for (const line of excerpt(text, 12, 600).split("\n")) {
        const para = document.createElement("p");
        para.textContent = line;
        box.appendChild(para);
      }
      thumb.textContent = "";
      thumb.appendChild(box);
    })
    .catch(() => {
      if (gone()) return;
      thumb.classList.remove("af-loading");
      plainThumb(thumb, "word", name);
    });
}

function paintExcerpt(thumb: HTMLElement, kind: FileKind, text: string, name: string): void {
  if (!text.trim() || /[\u0000-\u0008\u000e-\u001f]/.test(text.slice(0, 2048))) {
    plainThumb(thumb, kind, name);
    return;
  }
  let box: HTMLElement;
  if (kind === "markdown") {
    box = document.createElement("div");
    box.className = "af-md";
    box.innerHTML = renderMd(excerpt(text, 24, 1200));
    // A picture of the report, not a second copy of its links: nothing in it
    // takes focus or a click (the card's own link is the way in).
    for (const a of Array.from(box.querySelectorAll("a"))) a.removeAttribute("href");
  } else {
    box = document.createElement("pre");
    box.className = "af-code";
    const code = document.createElement("code");
    code.innerHTML = mdHighlight(excerpt(text, 14, 700), codeLanguage(name));
    box.appendChild(code);
    thumb.classList.add("af-dark");
  }
  thumb.textContent = "";
  thumb.appendChild(box);
}

function paintTable(thumb: HTMLElement, summary: TableSummary | null, name: string): void {
  if (!summary) {
    plainThumb(thumb, "table", name);
    return;
  }
  thumb.textContent = "";
  const box = document.createElement("div");
  box.className = "af-table";
  const shape = document.createElement("div");
  shape.className = "af-shape";
  shape.textContent = tableShapeText(summary);
  box.appendChild(shape);
  for (const column of summary.columns.slice(0, SHOWN_COLUMNS)) {
    const row = document.createElement("div");
    row.className = "af-col";
    const colName = document.createElement("span");
    colName.className = "af-col-name";
    colName.textContent = column.name;
    row.appendChild(colName);
    if (column.type) {
      const colType = document.createElement("span");
      colType.className = "af-col-type af-type-" + column.type;
      colType.textContent = historyT("answerFiles.type." + column.type);
      row.appendChild(colType);
    }
    box.appendChild(row);
  }
  const more = summary.columns.length - SHOWN_COLUMNS;
  if (more > 0) {
    const rest = document.createElement("div");
    rest.className = "af-more";
    rest.textContent = historyT("answerFiles.moreColumns", more);
    box.appendChild(rest);
  }
  thumb.appendChild(box);
}

/** Test seam: forget reads and queued slots. */
export function resetAnswerFileReads(): void {
  reads.clear();
  wordReads.clear();
  waiting.length = 0;
  active = 0;
}
