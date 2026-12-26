import { delimiterFor, firstFilledRecord, parseDelimited, parseTable, tableShape } from "../csv/csv";
import { columnType, excerpt, tableSummary, type ColumnType } from "../messages/answerFiles";
import { renderMd } from "../md/render";
import { historyT } from "../messages/copy";
import { _thumbCache, artifacts as artifactsSignal } from "../../stores/artifacts";
import { artifactCacheKey, artUrl } from "./cache";
import { filesIndexItems } from "./state";
import {
  API,
  ArtifactReadError,
  artifactMediaType,
  el,
  icon,
  isArtifactReadAborted,
  looksBinary,
  PREVIEW_READ_MAX_BYTES,
  readArtifactBytes,
  readArtifactPrefix,
  THUMB_READ_CONCURRENCY,
  THUMB_READ_MAX_BYTES,
} from "./api";
import { filesT, readFailureText } from "./copy";
import { compressedTile, isCompressedArtifact } from "./table-preview";
import { encodingLabel } from "./text-encoding";
import type { ArtifactRow } from "./types";
import { MOL_EXT, TEXT_EXT } from "./types";

export type MolPoint = { x: number; y: number; z: number };

/** Tile previews kept at once; the least recently shown goes first. */
export const THUMB_CACHE_LIMIT = 64;

/**
 * Frozen thumbnail budget (F1): one file contributes at most 256 KiB read as a
 * prefix, at most four reads run at once, and one read (any mode) may not take
 * longer than the shared 15 s deadline measured from when it actually starts.
 */
export { THUMB_READ_CONCURRENCY, THUMB_READ_MAX_BYTES };

type ThumbKind = "text" | "data" | "mol" | "image" | "md" | "html";

/**
 * One in-flight or queued tile read. Every tile DOM element showing the same
 * cache key is a consumer; a read is dropped only when *all* of its consumers
 * have left the document, so one view closing can never cancel another view's
 * shared read.
 */
type ThumbRead = {
  key: string;
  controller: AbortController;
  consumers: Set<Element>;
  /** Blob URL for an image tile. Revoked when every consumer has left. */
  objectUrl?: string;
  /** The in-flight read, so a tile can join after the cache slot was dropped. */
  promise?: Promise<string>;
};

const thumbReads = new Map<string, ThumbRead>();

/** Global FIFO: a read starts in the order it was requested, at most four at a time. */
let thumbActive = 0;
const thumbQueue: Array<() => void> = [];

function acquireThumbSlot(): Promise<void> {
  if (thumbActive < THUMB_READ_CONCURRENCY) {
    thumbActive += 1;
    return Promise.resolve();
  }
  return new Promise<void>((resolve) => {
    thumbQueue.push(() => {
      thumbActive += 1;
      resolve();
    });
  });
}

function releaseThumbSlot(): void {
  thumbActive = Math.max(0, thumbActive - 1);
  const next = thumbQueue.shift();
  if (next) next();
}

function allConsumersDetached(read: ThumbRead): boolean {
  if (!read.consumers.size) return true;
  for (const consumer of read.consumers) {
    // Real Elements always carry a boolean; a test double without the property
    // is treated as attached so it cannot silently cancel the read.
    if (consumer.isConnected !== false) return false;
  }
  return true;
}

/**
 * Abort tile reads whose every consumer has left the document. Called on every
 * conversation/Files repaint and whenever the Files pane is left, so a read
 * nobody can see does not keep downloading or later write into a detached tile.
 * A read shared with a mounted view is kept.
 */
export function pruneThumbReads(): void {
  for (const [key, read] of thumbReads) {
    if (!allConsumersDetached(read)) continue;
    read.controller.abort();
    if (read.objectUrl) {
      try {
        URL.revokeObjectURL(read.objectUrl);
      } catch {
        /* already revoked */
      }
    }
    thumbReads.delete(key);
    const cache = _thumbCache.value as Record<string, Promise<unknown>>;
    delete cache[key];
  }
}

/** Drop the oldest cached previews down to the frozen limit. */
function evictThumbCache(cache: Record<string, Promise<unknown>>): void {
  const keys = Object.keys(cache);
  for (const stale of keys.slice(0, Math.max(0, keys.length - THUMB_CACHE_LIMIT))) {
    delete cache[stale];
    const held = thumbReads.get(stale);
    // A tile still on screen keeps its blob URL; the cache slot is what the
    // limit counts. pruneThumbReads revokes the URL once every consumer leaves.
    if (!held || !allConsumersDetached(held)) continue;
    if (held.objectUrl) {
      try {
        URL.revokeObjectURL(held.objectUrl);
      } catch {
        /* already revoked */
      }
    }
    held.controller.abort();
    thumbReads.delete(stale);
  }
}

/**
 * app.js:8428-8432, keyed and bounded. One read per artifact version and
 * preview kind, keeping only what the tile shows.
 *
 * The key was id + size, so a new version of the same length kept the old
 * preview; an error page, or a read that failed, stayed cached for the page's
 * life; and data tiles downloaded and parsed the whole file again on every
 * Files repaint. Entries now live in a bounded LRU, a failed or cancelled read
 * is evicted so the next paint retries it, and only the prefix the tile needs
 * is read (256 KiB, four at a time, shared 15 s deadline).
 */
function thumbRead<T>(
  kind: ThumbKind,
  a: ArtifactRow,
  derive: (read: { text: string; truncated: boolean; encoding?: string }) => T,
  consumer: HTMLElement,
): Promise<T> {
  const cache = _thumbCache.value as Record<string, Promise<unknown>>;
  const key = `${kind}|${artifactCacheKey(a)}|${a.size_bytes ?? ""}`;
  const hit = cache[key] as Promise<T> | undefined;
  if (hit) {
    delete cache[key];
    cache[key] = hit;
    thumbReads.get(key)?.consumers.add(consumer);
    return hit;
  }
  const controller = new AbortController();
  const read: ThumbRead = { key, controller, consumers: new Set([consumer]) };
  thumbReads.set(key, read);
  const promise = acquireThumbSlot()
    .then(() => {
      // Dropped before it started: every tile that wanted it has gone.
      if (allConsumersDetached(read)) {
        throw new ArtifactReadError("aborted", "thumbnail read has no attached consumer", {
          maxBytes: THUMB_READ_MAX_BYTES,
        });
      }
      return readArtifactPrefix(artUrl(a), {
        maxBytes: THUMB_READ_MAX_BYTES,
        signal: controller.signal,
      });
    })
    .then(derive)
    .finally(() => {
      releaseThumbSlot();
      if (thumbReads.get(key) === read) thumbReads.delete(key);
    });
  cache[key] = promise;
  // A failed or cancelled read must not stay cached: the next paint retries it.
  promise.catch(() => {
    if (cache[key] === promise) delete cache[key];
  });
  evictThumbCache(cache);
  return promise;
}

/** The header's cells, for a data tile that only has a prefix. */
function partialColumns(text: string, a: ArtifactRow): string[] {
  const header = firstFilledRecord(text.replace(/\r/g, ""));
  const separator = delimiterFor(a.filename, a.content_type, header);
  const row = parseDelimited(header, separator)[0] || [];
  return row.map((cell) => cell.trim()).filter(Boolean);
}

/** A text tile: its first 16 lines, at most 900 characters; null when binary. */
function textSnippet(txt: string): string | null {
  if (looksBinary(txt)) return null;
  return txt
    .slice(0, 4096)
    .replace(/\r/g, "")
    .split("\n")
    .slice(0, 16)
    .join("\n")
    .slice(0, 900)
    .replace(/\s+$/, "");
}

/** app.js:8435 */
export function thumbFallback(d: HTMLElement, name?: string): void {
  d.className = "big";
  d.innerHTML = icon(name || "file", 28);
}

/**
 * app.js:8455-8473. Prefers CA backbone (PDB fixed columns); falls back to
 * all atoms, then to whitespace-split xyz. Caps at 500 points.
 */
export function parseMolPoints(txt: string | null | undefined): MolPoint[] {
  const lines = (txt || "").split("\n");
  const all: MolPoint[] = [];
  const ca: MolPoint[] = [];
  for (const ln of lines) {
    if (ln.startsWith("ATOM") || ln.startsWith("HETATM")) {
      const x = parseFloat(ln.slice(30, 38));
      const y = parseFloat(ln.slice(38, 46));
      const z = parseFloat(ln.slice(46, 54));
      if (!isFinite(x) || !isFinite(y)) continue;
      const p = { x, y, z: isFinite(z) ? z : 0 };
      all.push(p);
      if (ln.slice(12, 16).trim() === "CA") ca.push(p);
    }
  }
  let pts: MolPoint[] = ca.length >= 3 ? ca : all;
  if (!pts.length) {
    pts = [];
    for (const ln of lines) {
      const m = ln.trim().split(/\s+/);
      if (m.length >= 4) {
        const x = parseFloat(m[1] || "");
        const y = parseFloat(m[2] || "");
        const z = parseFloat(m[3] || "");
        if (isFinite(x) && isFinite(y) && isFinite(z)) pts.push({ x, y, z });
      }
    }
  }
  if (pts.length > 500) {
    const step = Math.ceil(pts.length / 500);
    pts = pts.filter((_, i) => i % step === 0);
  }
  return pts;
}

/**
 * app.js:8477-8490. Spectrum-colored XY projection (blue→red along the chain),
 * Z as depth cue for radius/opacity.
 */
export function molSvg(pts: MolPoint[]): string {
  const W = 180,
    H = 104,
    pad = 12;
  let minx = Infinity,
    maxx = -Infinity,
    miny = Infinity,
    maxy = -Infinity,
    minz = Infinity,
    maxz = -Infinity;
  for (const p of pts) {
    minx = Math.min(minx, p.x);
    maxx = Math.max(maxx, p.x);
    miny = Math.min(miny, p.y);
    maxy = Math.max(maxy, p.y);
    minz = Math.min(minz, p.z);
    maxz = Math.max(maxz, p.z);
  }
  const sx = maxx - minx || 1;
  const sy = maxy - miny || 1;
  const zr = maxz - minz || 1;
  const scale = (Math.min(W, H) - 2 * pad) / Math.max(sx, sy);
  const ox = (W - sx * scale) / 2;
  const oy = (H - sy * scale) / 2;
  const last = pts.length - 1 || 1;
  let dots = "";
  pts.forEach((p, i) => {
    const cx = ox + (p.x - minx) * scale;
    const cy = H - (oy + (p.y - miny) * scale);
    const hue = 240 - 240 * (i / last);
    const depth = (p.z - minz) / zr;
    dots += `<circle cx="${cx.toFixed(1)}" cy="${cy.toFixed(1)}" r="${(1.4 + depth * 1.6).toFixed(1)}" fill="hsl(${hue.toFixed(0)} 65% 52%)" opacity="${(0.45 + depth * 0.5).toFixed(2)}"/>`;
  });
  return `<svg viewBox="0 0 ${W} ${H}" width="100%" height="100%" preserveAspectRatio="xMidYMid meet">${dots}</svg>`;
}

/** H-92: the glyph in front of a column name, by the type its values share. */
const COLUMN_ICON: Record<ColumnType, string> = {
  number: "hash",
  date: "calendar",
  boolean: "toggle",
  text: "type",
  empty: "minus",
};

function dataCol(iconName: string, label: string, type?: ColumnType): HTMLElement {
  const c = el("div", type ? "col col-" + type : "col");
  if (type) c.title = label + " · " + historyT("answerFiles.type." + type);
  const ic = el("span", "ic");
  ic.innerHTML = icon(type ? COLUMN_ICON[type] : iconName, 12);
  c.appendChild(ic);
  c.appendChild(el("span", null, label));
  return c;
}

/** Data rows a column's type is read from, as the answer cards read it. */
const TYPE_ROWS = 200;

/**
 * H-92: the type of each of the first `count` columns, by the inference the
 * answer cards use (`messages/answerFiles.ts` `columnType`). Every column was
 * shown with the same "T", numeric ones included. A delimited file is read
 * through the answer card's own `tableSummary` (whole rows of a prefix only);
 * a JSON table, read whole, by its rows' values.
 */
export function tileColumnTypes(
  text: string,
  a: ArtifactRow,
  truncated: boolean,
  count = 3,
): ColumnType[] {
  const name = String(a.filename || "");
  const delimited = /\.(csv|tsv)$/i.test(name) || /\bcsv\b|tab-separated/i.test(String(a.content_type || ""));
  if (delimited) {
    const summary = tableSummary(text, name, truncated);
    return summary ? summary.columns.slice(0, count).map((column) => column.type) : [];
  }
  if (truncated) return [];
  const rows = parseTable(text, a);
  if (!rows || !rows.length) return [];
  return Object.keys(rows[0] || {})
    .slice(0, count)
    .map((key) =>
      columnType(
        rows.slice(0, TYPE_ROWS).map((row) => {
          const value = row[key];
          return value == null ? "" : typeof value === "object" ? JSON.stringify(value) : String(value);
        }),
      ),
    );
}

/** "241 行 · 11 列" / "241 rows · 11 columns", in the reader's language. */
export function thumbShapeLabel(rows: number, columns: number): string {
  return (
    filesT(rows === 1 ? "files.thumb.row" : "files.thumb.rows", rows.toLocaleString()) +
    " · " +
    filesT(columns === 1 ? "files.thumb.col" : "files.thumb.cols", columns.toLocaleString())
  );
}

/** A non-UTF-8 tile names its encoding (UP-4), so "GB18030" is visible before opening. */
function encodingBadge(d: HTMLElement, encoding: string | undefined): void {
  if (!encoding || encoding === "utf-8") return;
  const badge = el("span", "thumb-encoding", encodingLabel(encoding));
  badge.title = filesT("files.thumb.encoding", encodingLabel(encoding));
  d.appendChild(badge);
}

function fillDataPreview(d: HTMLElement, a: ArtifactRow): void {
  thumbRead(
    "data",
    a,
    (read) => ({
      truncated: read.truncated,
      shape: read.truncated ? null : tableShape(read.text, a),
      columns: read.truncated ? partialColumns(read.text, a) : [],
      types: tileColumnTypes(read.text, a, read.truncated),
      encoding: read.encoding,
    }),
    d,
  )
    .then((state) => {
      if (d.isConnected === false) return;
      d.innerHTML = "";
      if (state.truncated) {
        // Only a prefix was read: name the columns, never a row count.
        const rc = d.appendChild(el("div", "rc", filesT("files.thumb.partial")));
        encodingBadge(rc, state.encoding);
        state.columns.slice(0, 3).forEach((cn, i) => d.appendChild(dataCol("type", cn, state.types[i])));
        return;
      }
      if (!state.shape) {
        // R1-UIB-8: in the reader's language ("数据"), not a fixed English word.
        d.appendChild(dataCol("table", filesT("files.thumb.data")));
        return;
      }
      const { rows, columns: cols } = state.shape;
      const rc = d.appendChild(el("div", "rc", thumbShapeLabel(rows, cols.length)));
      encodingBadge(rc, state.encoding);
      cols.slice(0, 3).forEach((cn, i) => d.appendChild(dataCol("type", cn, state.types[i])));
    })
    .catch((error: unknown) => {
      if (d.isConnected === false) return;
      d.innerHTML = "";
      d.appendChild(dataCol("table", filesT("files.thumb.data")));
      // A structured tile cannot show a reason inline, but it must not hide
      // why it fell back: keep the classified reason as the tile's tooltip.
      if (!isArtifactReadAborted(error)) d.title = readFailureText(error);
    });
}

function fillTextPreview(d: HTMLElement, a: ArtifactRow): void {
  thumbRead(
    "text",
    a,
    (read) => ({ snippet: textSnippet(read.text), truncated: read.truncated, encoding: read.encoding }),
    d,
  )
    .then(({ snippet: snip, truncated, encoding }) => {
      if (d.isConnected === false) return;
      if (snip === null) return thumbFallback(d, "file");
      if (!snip.trim()) return thumbFallback(d, "file-text");
      // Only a thumbnail text preview may show a prefix: the rest of the body
      // was never read, and the download keeps the complete exact version.
      const decodedAs =
        encoding && encoding !== "utf-8" ? filesT("files.thumb.encoding", encodingLabel(encoding)) + "\n" : "";
      d.textContent = (truncated ? filesT("files.thumb.partial") + "\n" : "") + decodedAs + snip;
    })
    .catch((error: unknown) => {
      if (d.isConnected === false || isArtifactReadAborted(error)) return;
      thumbFallback(d, "file-text");
      d.title = readFailureText(error);
    });
}

/** H-91: what a Markdown card renders: its opening lines, pictures left out. */
export function markdownExcerpt(text: string): string {
  return excerpt(text, 24, 1200)
    // A picture would be a read per card (and its link points at the file's
    // own folder); its alt text stands in for it.
    .replace(/!\[([^\]]*)\]\([^)]*\)/g, "$1")
    .replace(/<img\b[^>]*>/gi, "");
}

const HTML_ENTITIES: Record<string, string> = {
  amp: "&", lt: "<", gt: ">", quot: '"', apos: "'", nbsp: " ", plusmn: "\u00b1", times: "\u00d7",
  middot: "\u00b7", hellip: "\u2026", mdash: "\u2014", ndash: "\u2013", deg: "\u00b0", micro: "\u00b5",
  copy: "\u00a9", reg: "\u00ae", laquo: "\u00ab", raquo: "\u00bb", lsquo: "\u2018", rsquo: "\u2019",
  ldquo: "\u201c", rdquo: "\u201d", le: "\u2264", ge: "\u2265", alpha: "\u03b1", beta: "\u03b2",
};

function decodeEntities(text: string): string {
  return text.replace(/&(#x[0-9a-f]+|#\d+|[a-z]+);/gi, (whole, code: string) => {
    if (code[0] === "#") {
      const n = code[1] === "x" || code[1] === "X" ? parseInt(code.slice(2), 16) : parseInt(code.slice(1), 10);
      return Number.isFinite(n) && n > 0 && n <= 0x10ffff ? String.fromCodePoint(n) : whole;
    }
    return HTML_ENTITIES[code.toLowerCase()] ?? whole;
  });
}

function oneLine(text: string): string {
  return decodeEntities(text.replace(/<[^>]*>/g, " ")).replace(/\s+/g, " ").trim();
}

/**
 * H-91: an HTML document's title and the opening of its visible text, read
 * from its source without running or loading anything in it (no parser, no
 * frame): scripts, styles, comments and the head are dropped, every tag is
 * stripped, entities decoded. The title falls back to the first heading.
 */
export function htmlSummary(source: string): { title: string; text: string } {
  const src = String(source || "");
  const titleTag = /<title\b[^>]*>([\s\S]*?)<\/title\s*>/i.exec(src);
  const heading = /<h[1-3]\b[^>]*>([\s\S]*?)<\/h[1-3]\s*>/i.exec(src);
  const title = oneLine((titleTag && titleTag[1]) || (heading && heading[1]) || "").slice(0, 160);
  const body = src
    .replace(/<!--[\s\S]*?(?:-->|$)/g, " ")
    .replace(/<(script|style|noscript|template|svg|head)\b[\s\S]*?(?:<\/\1\s*>|$)/gi, " ")
    .replace(/<\/?(?:p|div|h[1-6]|li|tr|br|section|article|header|footer|table|ul|ol|pre|blockquote)\b[^>]*>/gi, "\n")
    .replace(/<[^>]*>/g, " ");
  let text = decodeEntities(body)
    .split("\n")
    .map((line) => line.replace(/\s+/g, " ").trim())
    .filter(Boolean)
    .join("\n");
  // The page's own heading usually repeats its title.
  if (title && text.startsWith(title)) text = text.slice(title.length).replace(/^\s+/, "");
  return { title, text: text.slice(0, 600) };
}

function fillMarkdownPreview(d: HTMLElement, a: ArtifactRow): void {
  thumbRead("md", a, (read) => (looksBinary(read.text) ? null : markdownExcerpt(read.text)), d)
    .then((source) => {
      if (d.isConnected === false) return;
      if (source === null || !source.trim()) return thumbFallback(d, "file-text");
      d.className = "md-thumb";
      // A picture of the report: nothing in it loads, takes a click or focus.
      // R1-UIB-3: the renderer's no-resources mode (the Notebook's, F7), not
      // only the excerpt's picture filter: removing one picture's source could
      // join the text around it into another (`!![](z)[p](https://…)`), which
      // the default mode rendered as a remote <img> on every repaint.
      d.innerHTML = renderMd(source, { resources: "none", math: true });
    })
    .catch((error: unknown) => {
      if (d.isConnected === false || isArtifactReadAborted(error)) return;
      thumbFallback(d, "file-text");
      d.title = readFailureText(error);
    });
}

function fillHtmlPreview(d: HTMLElement, a: ArtifactRow): void {
  thumbRead("html", a, (read) => (looksBinary(read.text) ? null : htmlSummary(read.text)), d)
    .then((summary) => {
      if (d.isConnected === false) return;
      if (!summary || (!summary.title && !summary.text)) return thumbFallback(d, "file-text");
      d.className = "html-thumb";
      d.innerHTML = "";
      if (summary.title) d.appendChild(el("div", "html-thumb-title", summary.title));
      if (summary.text) d.appendChild(el("div", "html-thumb-text", summary.text));
    })
    .catch((error: unknown) => {
      if (d.isConnected === false || isArtifactReadAborted(error)) return;
      thumbFallback(d, "file-text");
      d.title = readFailureText(error);
    });
}

function fillMolPreview(d: HTMLElement, a: ArtifactRow): void {
  thumbRead(
    "mol",
    a,
    (read) => ({ points: parseMolPoints(read.text), truncated: read.truncated }),
    d,
  )
    .then(({ points: pts, truncated }) => {
      if (d.isConnected === false) return;
      if (pts.length < 3) return thumbFallback(d, "atom");
      d.innerHTML = molSvg(pts);
      if (truncated) d.appendChild(el("div", "renderer-note", filesT("files.thumb.partial")));
    })
    .catch((error: unknown) => {
      if (d.isConnected === false) return;
      thumbFallback(d, "atom");
      if (!isArtifactReadAborted(error)) d.title = readFailureText(error);
    });
}

/**
 * The longest edge a raster tile keeps: tiles are at most ~240 CSS px wide,
 * and this covers that on a 2× display.
 */
export const THUMB_IMAGE_EDGE = 480;

/**
 * Shrink a raster image to tile size before a tile holds on to it. A grid of
 * figures otherwise kept every file whole (up to 8 MiB each) for as long as any
 * tile showed it. SVG and an image already within the tile budget are kept as
 * read; so is anything this engine cannot decode or re-encode, and the tile then
 * behaves as before.
 */
async function tileImageBlob(full: Blob): Promise<Blob> {
  if (full.size <= THUMB_READ_MAX_BYTES || full.type === "image/svg+xml") return full;
  if (typeof createImageBitmap !== "function" || typeof document === "undefined") return full;
  let bitmap: ImageBitmap | null = null;
  try {
    bitmap = await createImageBitmap(full);
    const scale = Math.min(1, THUMB_IMAGE_EDGE / Math.max(bitmap.width, bitmap.height, 1));
    const canvas = document.createElement("canvas") as HTMLCanvasElement;
    canvas.width = Math.max(1, Math.round(bitmap.width * scale));
    canvas.height = Math.max(1, Math.round(bitmap.height * scale));
    const context = canvas.getContext?.("2d");
    if (!context || typeof canvas.toBlob !== "function") return full;
    context.drawImage(bitmap, 0, 0, canvas.width, canvas.height);
    const small = await new Promise<Blob | null>((resolve) => canvas.toBlob(resolve, "image/png"));
    return small && small.size < full.size ? small : full;
  } catch {
    return full;
  } finally {
    bitmap?.close();
  }
}

/**
 * Image tiles cannot use a 256 KiB prefix: a cut-off PNG does not decode.
 * They still share the four-wide queue and the 15 s deadline, and they stop
 * at the main preview cap (8 MiB). Over that, the tile is the file glyph and
 * the download remains the way to get the bytes. The artifact URL is never
 * assigned to `img.src`, and what a tile keeps is `tileImageBlob`'s copy.
 */
function fillImageThumb(tile: HTMLElement, a: ArtifactRow, source?: ImageSource): void {
  const cache = _thumbCache.value as Record<string, Promise<unknown>>;
  const key = source?.key ?? `image|${artifactCacheKey(a)}|${a.size_bytes ?? ""}`;
  const apply = (objectUrl: string) => {
    if (tile.isConnected === false) return;
    tile.innerHTML = "";
    const im = el("img");
    im.alt = a.filename || "";
    im.src = objectUrl;
    tile.appendChild(im);
  };
  const fail = (error: unknown) => {
    if (tile.isConnected === false || isArtifactReadAborted(error)) return;
    tile.innerHTML = "";
    const holder = el("div");
    tile.appendChild(holder);
    thumbFallback(holder, "file");
  };
  const hit = cache[key] as Promise<string> | undefined;
  if (hit) {
    delete cache[key];
    cache[key] = hit;
    thumbReads.get(key)?.consumers.add(tile);
    hit.then(apply).catch(fail);
    return;
  }
  // Eviction drops the cache slot and leaves the blob on `thumbReads` so a
  // tile still on screen can keep showing it. A later paint of the same
  // version must join that blob. Revoking it here would blank those tiles
  // and never hand them the replacement. The blob is released only once
  // every consumer has left.
  const previous = thumbReads.get(key);
  if (previous && !allConsumersDetached(previous)) {
    previous.consumers.add(tile);
    if (previous.objectUrl) {
      const url = previous.objectUrl;
      const restored = Promise.resolve(url);
      cache[key] = restored;
      // The tile is created, then inserted. A synchronous paint sees
      // `isConnected === false` and skips it, so the thumb stays empty.
      // The in-flight join below already waits for that insertion.
      restored.then(apply).catch(fail);
      evictThumbCache(cache);
      return;
    }
    if (previous.promise) {
      cache[key] = previous.promise;
      previous.promise.then(apply).catch(fail);
      evictThumbCache(cache);
      return;
    }
  } else if (previous) {
    previous.controller.abort();
    if (previous.objectUrl) {
      try {
        URL.revokeObjectURL(previous.objectUrl);
      } catch {
        /* already revoked */
      }
    }
    thumbReads.delete(key);
  }
  const controller = new AbortController();
  const read: ThumbRead = { key, controller, consumers: new Set([tile]) };
  thumbReads.set(key, read);
  const promise = acquireThumbSlot()
    .then(() => {
      if (allConsumersDetached(read)) {
        throw new ArtifactReadError("aborted", "thumbnail read has no attached consumer", {
          maxBytes: PREVIEW_READ_MAX_BYTES,
        });
      }
      return readArtifactBytes(source?.url ?? artUrl(a), {
        maxBytes: PREVIEW_READ_MAX_BYTES,
        signal: controller.signal,
      });
    })
    .then((bytes) =>
      // Still inside the thumb slot, so at most four full images decode at once.
      tileImageBlob(
        new Blob([bytes], {
          type: source?.type ?? artifactMediaType(a.filename, a.content_type, "application/octet-stream"),
        }),
      ),
    )
    .then((blob) => {
      if (typeof URL === "undefined" || typeof URL.createObjectURL !== "function") {
        throw new Error("object URLs are unavailable");
      }
      const objectUrl = URL.createObjectURL(blob);
      read.objectUrl = objectUrl;
      return objectUrl;
    })
    .finally(() => {
      releaseThumbSlot();
    });
  read.promise = promise;
  cache[key] = promise;
  promise.then(apply).catch((error: unknown) => {
    if (cache[key] === promise) delete cache[key];
    if (thumbReads.get(key) === read && !read.objectUrl) thumbReads.delete(key);
    fail(error);
  });
  evictThumbCache(cache);
}

/** What an image tile reads instead of the row's own bytes (H-90). */
type ImageSource = { url: string; key: string; type: string };

const PDF_SIBLING_IMAGE = /\.(png|jpe?g|webp|gif|svg)$/i;

/**
 * H-90: a raster image saved beside a PDF under the same name (`fig.png`
 * next to `fig.pdf`, in the same session). Its tile is the same read the
 * image's own card makes, so the PDF card costs no extra request.
 */
export function pdfSiblingImage(a: ArtifactRow, rows: readonly (ArtifactRow | null | undefined)[]): ArtifactRow | null {
  const name = a.filename || "";
  const stem = name.replace(/\.pdf$/i, "");
  if (!stem || stem === name) return null;
  const session = a.root_frame_id || "";
  // R1-UIB-19: an image the agent deleted (H-23, `exists: false` in the
  // session listing; the project index does not say) is no picture of the
  // PDF: the card showed it although the image was gone from the session.
  const deleted = new Set(rows.filter((row) => row?.exists === false).map((row) => row?.id));
  for (const row of rows) {
    const other = row?.filename || "";
    if (!row || row.id === a.id || (row.root_frame_id || "") !== session || deleted.has(row.id)) continue;
    if (PDF_SIBLING_IMAGE.test(other) && other.replace(PDF_SIBLING_IMAGE, "") === stem) return row;
  }
  return null;
}

/**
 * H-90: a PDF card shows its first page instead of an icon. A figure a Cell
 * saved as a PDF had a small PNG of it kept at capture (`page_preview`); a PDF
 * saved beside a same-named image shows that image. Anything else keeps the
 * icon: the browser cannot draw a PDF page without reading the whole file.
 */
function fillPdfThumb(tile: HTMLElement, a: ArtifactRow): boolean {
  const version = a.version_id || a.latest_version_id;
  if (a.page_preview && version) {
    fillImageThumb(tile, a, {
      url: `${API}/artifacts/versions/${encodeURIComponent(String(version))}/page-preview`,
      key: `page|${String(version)}`,
      type: "image/png",
    });
    return true;
  }
  const listed = [
    ...((artifactsSignal.value as ArtifactRow[] | null) || []),
    ...((filesIndexItems.value as ArtifactRow[] | null) || []),
  ];
  const sibling = pdfSiblingImage(a, listed);
  if (!sibling) return false;
  fillImageThumb(tile, sibling);
  return true;
}

/** app.js:8416-8424 */
export function tileThumb(a: ArtifactRow): HTMLElement {
  const t = el("div", "thumb");
  const ct = a.content_type || "";
  const nm = (a.filename || "").toLowerCase();
  // ART-11: checked first, because a `.csv.gz` may still carry `text/csv`;
  // its bytes are compressed and a text preview of them is noise.
  if (isCompressedArtifact(a)) {
    t.appendChild(compressedTile());
  } else if (ct.startsWith("image/") || /\.(png|jpe?g|gif|webp|svg)$/i.test(nm)) {
    fillImageThumb(t, a);
  } else if ((/\.pdf$/i.test(nm) || ct === "application/pdf") && fillPdfThumb(t, a)) {
    // H-90: the PDF's first page (or its same-named image), not an icon.
  } else if (/csv|tsv/.test(ct) || /\.(csv|tsv)$/i.test(nm)) {
    const d = el("div", "data");
    d.appendChild(el("div", "rc", "…"));
    t.appendChild(d);
    fillDataPreview(d, a);
  } else if (MOL_EXT.test(nm)) {
    const d = el("div", "molmini");
    t.appendChild(d);
    fillMolPreview(d, a);
  } else if (/\bjson\b/.test(ct) || /\.json$/i.test(nm)) {
    const d = el("div", "data");
    d.appendChild(el("div", "rc", "…"));
    t.appendChild(d);
    fillDataPreview(d, a);
  } else if (/\.(md|markdown)$/i.test(nm) || ct.startsWith("text/markdown")) {
    // H-91: rendered, not its source.
    const d = el("div", "md-thumb");
    t.appendChild(d);
    fillMarkdownPreview(d, a);
  } else if (/\.html?$/i.test(nm) || ct.startsWith("text/html")) {
    // H-91: the page's title and text, not "<!doctype html>…".
    const d = el("div", "html-thumb");
    t.appendChild(d);
    fillHtmlPreview(d, a);
  } else if (TEXT_EXT.test(nm) || ct.startsWith("text/")) {
    const d = el("div", "txt");
    t.appendChild(d);
    fillTextPreview(d, a);
  } else {
    const b = el("span", "big");
    b.innerHTML = icon("file", 28);
    t.appendChild(b);
  }
  return t;
}

export function tileThumbBig(a: ArtifactRow): HTMLElement {
  const t = tileThumb(a);
  t.className = "a-thumb";
  return t;
}
