/**
 * "Export as Markdown" (TEAM-12): a record a colleague can read outside the app.
 *
 * It was one `## Assistant` heading per progress line, no code, no output,
 * and figure links to `/api/v1/artifacts/…`, which resolve nowhere else. Now
 * one section per turn, each executed cell's source and (bounded) output in
 * the order it ran, the images each cell saved embedded under it as data URIs,
 * and in-app links reduced to their text.
 *
 * An image is the exact version the execution log ties to its cell, never the
 * artifact's current file: two cells that write `plot.png` one after the other
 * share one artifact, and its current bytes are the last cell's. An image whose
 * version is not certain, or cannot be read, is a sentence saying so.
 */

import { copyLookup } from "../../i18n/copy";
import { ApiError, ArtifactReadError, bytes, isSnapshotUnavailable, readArtifactBytes } from "../artifacts/api";
import { artUrl } from "../artifacts/cache";
import type { ArtifactRow } from "../artifacts/types";
import { followupView, type FollowupView } from "../messages/reviewFollowup";
import { notebookArtifactState } from "../notebook/chrome";
import type { NotebookOutputArtifact } from "../notebook/types";
import { reviewFollowupLabel } from "../send/review-copy";

export const markdownT = copyLookup({
  en: {
    user: "User",
    assistant: "Assistant",
    review: "Automatic review",
    reviewBare: "Review findings",
    finding: "Finding {0} ({1}): {2}",
    cell: "Code · cell {0}",
    background: " (background task)",
    output: "Output",
    error: "Error",
    more: "… {0} more characters not shown",
    artifacts: "Artifacts",
    logUnreadable: "this session's execution log could not be read",
    version: "{0} (version {1})",
    legend: "Each image is the version its cell saved. Its name can differ from the one in the code if the file was renamed later.",
    "missing.unconfirmed": "{0} — not shown: the execution log does not say which version this cell saved",
    "missing.renamed": "{0} — not shown under this name; it may be another image of this cell, whose file was saved or renamed under another name",
    "missing.snapshot": "{0} — not shown: the saved copy of this version is not available",
    "missing.unreadable": "{0} — not shown: this version could not be read just now; export again later",
    "missing.tooLarge": "{0} — not shown: it is over the {1} limit for one image; it is in the session's artifacts",
    "missing.total": "{0} — not shown: one export holds up to {1} of images and has no room left for this one; it is in the session's artifacts",
    // R1-UIC-7: the words Provenance → Review's finding cards use.
    "severity.high": "High",
    "severity.medium": "Medium",
    "severity.low": "Low",
  },
  zh: {
    user: "用户",
    assistant: "助手",
    review: "自动审核",
    reviewBare: "审核发现",
    finding: "发现 {0}（{1}）：{2}",
    cell: "代码 · 单元 {0}",
    background: "（后台任务）",
    output: "输出",
    error: "错误",
    more: "…… 另有 {0} 个字符未显示",
    artifacts: "产物",
    logUnreadable: "无法读取这个会话的执行日志",
    version: "{0}（版本 {1}）",
    legend: "每张图都是对应单元保存的版本。文件后来改过名时，图名可能与代码里的不同。",
    "missing.unconfirmed": "{0} — 未附图：执行日志没有写明这个单元保存的是哪个版本",
    "missing.renamed": "{0} — 此名称下未附图；它可能是这个单元的另一张图，以其他名称保存或后来改过名",
    "missing.snapshot": "{0} — 未附图：这个版本保存的副本不可用",
    "missing.unreadable": "{0} — 未附图：这个版本暂时无法读取，请稍后重新导出",
    "missing.tooLarge": "{0} — 未附图：超过单张图片 {1} 的上限，见会话产物",
    "missing.total": "{0} — 未附图：一次导出最多内嵌 {1} 图片，剩余空间放不下这一张，见会话产物",
    "severity.high": "高",
    "severity.medium": "中",
    "severity.low": "低",
  },
});

export type MarkdownMessage = {
  role?: string;
  content?: unknown;
  created_at?: unknown;
  /** H-10: the label a review follow-up row carries (REST `review_followup`). */
  review_followup?: unknown;
};
export type MarkdownCell = {
  producing_cell_id?: string;
  cell_index?: number | null;
  kernel_id?: string | null;
  language?: string | null;
  source?: string | null;
  code?: string | null;
  stdout?: string | null;
  stderr?: string | null;
  error?: string | null;
  visibility?: string | null;
  started_at?: unknown;
  created_at?: unknown;
  files_written?: unknown;
  figures?: unknown;
  output_artifacts?: unknown;
};
/** Why the document shows no image where a cell saved one. */
type Missing = "unconfirmed" | "renamed" | "snapshot" | "unreadable" | "tooLarge" | "total";
/** One image of one cell. It has ids once the log ties it to a single version, whether or not that could be read. */
export type MarkdownImage = { cell: MarkdownCell; filename: string; artifactId?: string; versionId?: string } & (
  | { dataUri: string }
  | { missing: Missing }
);

export const OUTPUT_CHARS = 3000;

function when(value: unknown): number {
  if (typeof value === "number") return value < 1e12 ? value * 1000 : value;
  if (typeof value === "string" && value) {
    const parsed = /^\d+$/.test(value) ? Number(value) : Date.parse(value);
    return Number.isNaN(parsed) ? 0 : parsed < 1e12 ? parsed * 1000 : parsed;
  }
  return 0;
}

function text(content: unknown): string {
  return Array.isArray(content)
    ? (content as Array<{ text?: string }>).map((block) => block.text || "").join("")
    : String(content || "");
}

/** `[name](/api/…)` and `![name](/api/…)` resolve only inside the app: keep the name. */
export function portableLinks(markdown: string): string {
  return markdown.replace(/!?\[([^\]\n]+)\]\((\/[^)\s]*)\)/g, "$1");
}

function fence(body: string, lang = ""): string {
  const longest = Math.max(2, ...(body.match(/`+/g) || []).map((run) => run.length));
  const ticks = "`".repeat(longest + 1);
  return `${ticks}${lang}\n${body.replace(/\n+$/, "")}\n${ticks}\n\n`;
}

function bounded(value: string): string {
  if (value.length <= OUTPUT_CHARS) return value;
  return value.slice(0, OUTPUT_CHARS) + "\n" + markdownT("more", value.length - OUTPUT_CHARS);
}

function names(value: unknown): string[] {
  return Array.isArray(value) ? value.filter((item): item is string => typeof item === "string") : [];
}

/** A file name as Markdown text: the reader sees the name, whatever markup it spells. */
function nameText(name: string): string {
  return (
    name
      .replace(/\s+/g, " ")
      .trim()
      .replace(/[\\`*_[\]<>~$&]/g, "\\$&")
      // "# ", "- " and "1. " open a block at the start of a line; "1.png" does not.
      .replace(/^(?:#{1,6}|[-+]|\d{1,9}[.)])(?= |$)/, (mark) => mark.slice(0, -1) + "\\" + mark.slice(-1))
  );
}

/**
 * The cells of the execution log. A log without a readable list is refused: an
 * empty one in its place would drop the session's code without a word.
 */
export function executionCells(log: unknown): MarkdownCell[] {
  const entries = log && typeof log === "object" ? (log as { entries?: unknown }).entries : null;
  const isCell = (entry: unknown) => !!entry && typeof entry === "object" && !Array.isArray(entry);
  if (!Array.isArray(entries) || !entries.every(isCell)) throw new Error(markdownT("logUnreadable"));
  return entries as MarkdownCell[];
}

function sourceOf(cell: MarkdownCell): string {
  return String(cell.source ?? cell.code ?? "");
}

type Item = { at: number; order: number } & (
  | { kind: "message"; value: MarkdownMessage }
  | { kind: "cell"; value: MarkdownCell }
);

/** The messages and the cells the document shows, in its order. */
function documentOrder(messages: MarkdownMessage[], cells: MarkdownCell[]): Item[] {
  const items: Item[] = [
    ...messages.map((value, order) => ({ at: when(value.created_at), order, kind: "message" as const, value })),
    ...cells
      .filter((cell) => cell.visibility !== "system" && sourceOf(cell).trim())
      // The execution log gives a cell `started_at`, never `created_at`: that one is for a row without a start.
      .map((value, order) => ({ at: when(value.started_at) || when(value.created_at), order: order + 0.5, kind: "cell" as const, value })),
  ];
  // Stable on time; a row with no time keeps its own list order.
  return items.sort((a, b) => (a.at && b.at ? a.at - b.at : 0) || a.order - b.order);
}

/**
 * H-10: a review follow-up row is the automatic review handing findings back
 * to the agent. Its label line and findings, never the prompt it was sent
 * with (which carries instructions meant for the agent only).
 */
function followupSection(view: FollowupView): string {
  let md = `## 🔎 ${markdownT("review")}\n\n`;
  md += (view.findings ? reviewFollowupLabel(view.findings) : markdownT("reviewBare")) + "\n\n";
  for (const item of view.items) {
    const severity = SEVERITIES.has(item.severity) ? markdownT(`severity.${item.severity}`) : item.severity;
    const line = markdownT("finding", item.id, severity, item.title.replace(/\s+/g, " ").trim());
    const [first = "", ...rest] = item.detail.trim().split(/\r?\n/);
    md += `- ${line}${first.trim() ? ` — ${first.trim()}` : ""}\n`;
    for (const more of rest) md += more.trim() ? `  ${literalLine(more.trim())}\n` : "\n";
  }
  return view.items.length ? md + "\n" : md;
}

const SEVERITIES = new Set(["high", "medium", "low"]);

/**
 * R1-UIC-7: a further line of a finding's detail (model text), indented under
 * its list item. A line-start marker that would make it a heading, item, rule,
 * quote, fence, table or HTML block of the export is escaped to stay text.
 */
function literalLine(line: string): string {
  if (/^\d+[.)]/.test(line)) return line.replace(/^(\d+)/, "$1\\");
  return /^[#>+*=_|<~`-]/.test(line) ? "\\" + line : line;
}

/** An image with its name and version beside it, or the sentence that stands in its place. */
function imageSection(image: MarkdownImage): string {
  const name = nameText(image.filename);
  const label = image.versionId ? markdownT("version", name, nameText(image.versionId)) : name;
  if ("dataUri" in image) return `![${name}](${image.dataUri})\n\n${label}\n\n`;
  const limit = image.missing === "total" ? EMBED_TOTAL : EMBED_BYTES;
  return `- ${markdownT(`missing.${image.missing}`, label, bytes(limit))}\n\n`;
}

export function buildSessionMarkdown(input: {
  title: string;
  truncatedNote?: string | null;
  messages: MarkdownMessage[];
  cells: MarkdownCell[];
  images: MarkdownImage[];
  otherArtifacts: Array<{ filename: string; content_type?: string | null }>;
}): string {
  let md = `# ${input.title}\n\n`;
  if (input.truncatedNote) md += `> ${input.truncatedNote}\n\n`;
  if (input.images.some((image) => "dataUri" in image)) md += `> ${markdownT("legend")}\n\n`;
  let lastRole = "";
  let count = 0;
  for (const item of documentOrder(input.messages, input.cells)) {
    if (item.kind === "message") {
      const message = item.value;
      const followup = message.role === "user" ? followupView(message.review_followup) : null;
      if (followup) {
        md += followupSection(followup);
        lastRole = "review";
        continue;
      }
      const body = portableLinks(text(message.content)).trim();
      if (!body) continue;
      const role = message.role === "user" ? "user" : "assistant";
      // One heading per turn: the assistant's progress lines and its answer
      // are one section, not one heading each.
      if (role !== lastRole || role === "user") {
        md += `## ${role === "user" ? "🧑 " + markdownT("user") : "🤖 " + markdownT("assistant")}\n\n`;
      }
      md += body + "\n\n";
      lastRole = role;
      continue;
    }
    const cell = item.value;
    // The code belongs to the assistant's section of this turn.
    if (lastRole !== "assistant") md += `## 🤖 ${markdownT("assistant")}\n\n`;
    lastRole = "assistant";
    count += 1;
    const background = String(cell.kernel_id || "").includes("background");
    md += `### ${markdownT("cell", count)}${background ? markdownT("background") : ""}\n\n`;
    md += fence(sourceOf(cell), cell.language === "r" ? "r" : "python");
    const output = [cell.stdout, cell.stderr].filter(Boolean).join("\n");
    if (output.trim()) md += `${markdownT("output")}:\n\n` + fence(bounded(output));
    if (cell.error) md += `${markdownT("error")}:\n\n` + fence(bounded(String(cell.error)));
    for (const image of input.images) if (image.cell === cell) md += imageSection(image);
  }
  if (input.otherArtifacts.length) {
    md += `## ${markdownT("artifacts")}\n\n`;
    for (const item of input.otherArtifacts) {
      md += `- ${nameText(item.filename)}${item.content_type ? ` (${item.content_type})` : ""}\n`;
    }
    md += "\n";
  }
  return md;
}

/**
 * The closing list. An image no shown cell is confirmed to have saved is only
 * named: which of its versions belongs in the document is not known.
 */
export function listedArtifacts(
  rows: Array<Pick<ArtifactRow, "id" | "filename" | "content_type">>,
  images: MarkdownImage[],
): Array<{ filename: string; content_type?: string | null }> {
  const confirmed = new Set(images.map((image) => image.artifactId));
  const pictures: Array<{ filename: string }> = [];
  const files: Array<{ filename: string; content_type?: string | null }> = [];
  for (const { id, filename, content_type } of rows) {
    if (!filename || confirmed.has(id)) continue;
    if (imageType(filename, content_type)) pictures.push({ filename });
    else files.push({ filename, content_type });
  }
  return [...pictures, ...files];
}

const IMAGE_TYPES: Record<string, string> = {
  png: "image/png",
  jpg: "image/jpeg",
  jpeg: "image/jpeg",
  gif: "image/gif",
  svg: "image/svg+xml",
  webp: "image/webp",
};
export const EMBED_BYTES = 4 * 1024 * 1024;
export const EMBED_TOTAL = 16 * 1024 * 1024;

export function imageType(filename: string, contentType?: string | null): string | null {
  if (contentType && /^image\/(png|jpeg|gif|svg\+xml|webp)$/.test(contentType)) return contentType;
  const ext = (filename.split(".").pop() || "").toLowerCase();
  return IMAGE_TYPES[ext] || null;
}

/**
 * Whether nothing says what this file is: it is listed without a type, and its
 * name has no ending. What follows the dot in "Fig.1A" or "Fig.S2" is a number.
 */
function isUntyped(row: Pick<ArtifactRow, "filename" | "content_type">): boolean {
  return !row.content_type && !/\.(?![A-Z]\d)[A-Za-z]\w*$/.test(row.filename || "");
}

/** The kind of image these bytes are, by how they begin, or null when they are none that can be embedded. */
function typeOfBytes(bytes: Uint8Array): string | null {
  const start = String.fromCharCode(...bytes.subarray(0, 1024));
  if (start.startsWith("\x89PNG\r\n\x1a\n")) return "image/png";
  if (start.startsWith("\xff\xd8\xff")) return "image/jpeg";
  if (/^GIF8[79]a/.test(start)) return "image/gif";
  if (/^RIFF[^]{4}WEBP/.test(start)) return "image/webp";
  return /^(?:\xef\xbb\xbf)?\s*</.test(start) && /<svg[\s>]/.test(start) ? "image/svg+xml" : null;
}

function base64(bytes: Uint8Array): string {
  let binary = "";
  for (let at = 0; at < bytes.length; at += 0x8000) {
    binary += String.fromCharCode(...bytes.subarray(at, at + 0x8000));
  }
  return btoa(binary);
}

/** What the log ties a cell's files to. A row that names no file ties nothing. */
function bindings(cell: MarkdownCell): NotebookOutputArtifact[] {
  const rows = Array.isArray(cell.output_artifacts) ? (cell.output_artifacts as Array<NotebookOutputArtifact | null>) : [];
  return rows.filter((row): row is NotebookOutputArtifact => typeof row?.filename === "string");
}

/**
 * The images a cell's record names, once each: those it drew, wrote, or has a
 * saved version of. A file saved under a title ("Dose response") has no image
 * ending; its artifact being an image now, or a file of no known type
 * (`pictures`), is reason to read the version, whose own bytes then say what
 * it is.
 */
function imageNames(cell: MarkdownCell, pictures: ReadonlySet<string>): string[] {
  const own = ownNames(cell).filter((name) => imageType(name));
  const bound = bindings(cell).filter((row) => imageType(row.filename) || pictures.has(row.artifact_id || ""));
  return [...new Set([...own, ...bound.map((row) => row.filename)])];
}

/** The names the cell's own run left: paths as its code wrote them. A binding has the artifact's name. */
function ownNames(cell: MarkdownCell): string[] {
  return [...names(cell.figures), ...names(cell.files_written)];
}

/** The ids the server issues. This one becomes part of an address, so nothing else may stand in for it. */
const VERSION_ID = /^v-[A-Za-z0-9_-]+$/;

/** The one saved version the log ties this file of this cell to, or null when that is not certain. */
function savedVersion(cell: MarkdownCell, filename: string): { artifactId: string; versionId: string } | null {
  const { artifact } = notebookArtifactState({ output_artifacts: bindings(cell) }, filename);
  const { artifact_id: artifactId, version_id: versionId } = artifact || {};
  if (typeof artifactId !== "string" || !artifactId) return null;
  return typeof versionId === "string" && VERSION_ID.test(versionId) ? { artifactId, versionId } : null;
}

/** A version's bytes, or why there are none. The artifact's current file never stands in for them. */
async function readVersion(
  { artifactId, versionId }: { artifactId: string; versionId: string },
  maxBytes: number,
): Promise<Uint8Array | Missing> {
  try {
    // A large picture on a slow link takes longer than a preview may: only silence ends the read.
    return await readArtifactBytes(artUrl({ id: artifactId, version_id: versionId, _exactVersion: true }), { maxBytes, timeoutRestarts: true });
  } catch (error) {
    if (error instanceof ArtifactReadError && error.kind === "too_large") {
      // Without a declared length, all that is known is that it passed maxBytes.
      return (error.declared ?? maxBytes + 1) > EMBED_BYTES ? "tooLarge" : "total";
    }
    const gone = isSnapshotUnavailable(error) || (error instanceof ApiError && error.status === 404);
    return gone ? "snapshot" : "unreadable";
  }
}

/**
 * The images of every cell the document shows, read in the document's order so
 * that the first ones get the budget. A version is asked for once, and counted
 * at every place it stands: once in a cell, whatever names the log has for it.
 */
export async function embedImages(input: {
  messages: MarkdownMessage[];
  cells: MarkdownCell[];
  artifacts: Array<Pick<ArtifactRow, "id" | "filename" | "content_type">>;
}): Promise<MarkdownImage[]> {
  const out: MarkdownImage[] = [];
  const reads = new Map<string, Uint8Array | Missing>();
  const untyped = new Set(input.artifacts.filter(isUntyped).map((row) => row.id));
  const pictures = new Set(
    input.artifacts.filter((row) => imageType(row.filename || "", row.content_type) || untyped.has(row.id)).map((row) => row.id),
  );
  let used = 0;
  for (const item of documentOrder(input.messages, input.cells)) {
    if (item.kind !== "cell") continue;
    const cell = item.value;
    const rows: Array<{ filename: string; version: ReturnType<typeof savedVersion> }> = [];
    for (const filename of imageNames(cell, pictures)) {
      const version = savedVersion(cell, filename);
      // Own names come first, so a version that has one stands under it.
      if (!version || !rows.some((row) => row.version?.versionId === version.versionId)) rows.push({ filename, version });
    }
    for (const { filename, version } of rows) {
      if (!version) {
        out.push({ cell, filename, missing: "unconfirmed" });
        continue;
      }
      const left = EMBED_TOTAL - used;
      let read = reads.get(version.versionId);
      // Nothing is asked for once the room is gone: a limit of 0 would mean the reader's own.
      if (!read && left > 0) {
        read = await readVersion(version, Math.min(EMBED_BYTES, left));
        reads.set(version.versionId, read);
      }
      const type = typeof read === "object" ? imageType(filename) || typeOfBytes(read) : "";
      if (type === null) continue; // What this cell saved was no image, whatever its artifact is by now.
      if (!read || (typeof read === "object" && read.byteLength > left)) read = "total";
      if (typeof read === "string") {
        out.push({ cell, filename, ...version, missing: read });
        continue;
      }
      used += read.byteLength;
      out.push({ cell, filename, ...version, dataUri: `data:${type};base64,${base64(read)}` });
    }
  }
  // A limit for images is no word on a file that nobody knows to be one. Such a
  // file is named in the list at the end, unless the document has it already.
  const unknown = (image: MarkdownImage) =>
    "missing" in image && (image.missing === "tooLarge" || image.missing === "total") && untyped.has(image.artifactId || "");
  const here = new Set(out.filter((image) => !unknown(image)).map((image) => image.artifactId));
  const kept = out.filter((image) => !unknown(image) || here.has(image.artifactId));
  // A name the log ties to nothing may be that of a picture it lists under a name the code never used.
  const elsewhere = new Set(
    kept.filter((image) => image.versionId && !ownNames(image.cell).includes(image.filename)).map((image) => image.cell),
  );
  return kept.map((image) => {
    const { cell, filename } = image;
    const renamed = elsewhere.has(cell) && !bindings(cell).some((row) => row.filename === filename);
    return renamed ? { cell, filename, missing: "renamed" } : image;
  });
}
