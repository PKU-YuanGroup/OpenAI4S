import { isReady } from "../../compat/stub";
import { t } from "../../i18n/runtime";
import { API } from "../ws/connect";
import { decodeArtifactBytes } from "./text-encoding";
import {
  FILES_MAX_PAGE_SIZE,
  FILES_PAGE_SIZE,
  type ArtifactIndexPage,
  type ArtifactRow,
  type ArtifactVersionRow,
} from "./types";

export { API };

export type FetchFn = (input: string, init?: RequestInit) => Promise<Response>;

let fetchImpl: FetchFn | null = null;

export function setArtifactsFetch(fn: FetchFn | null): void {
  fetchImpl = fn;
}

export function artifactsFetch(input: string, init?: RequestInit): Promise<Response> {
  const impl = fetchImpl ?? (globalThis as { fetch?: FetchFn }).fetch;
  if (!impl) return Promise.reject(new Error("fetch is not available"));
  return impl(input, init);
}

/** app.js:93-101 */
export class ApiError extends Error {
  code: string;
  status: number;
  requestId: string;
  body: unknown;
  constructor(body: unknown, httpStatus: number) {
    const rec = body && typeof body === "object" ? (body as Record<string, unknown>) : null;
    super(String((rec && (rec.error || rec.detail)) || "HTTP " + httpStatus));
    this.name = "ApiError";
    this.code = rec && rec.code != null ? String(rec.code) : "";
    this.status = rec && rec.status != null ? Number(rec.status) : httpStatus;
    this.requestId = rec && rec.request_id != null ? String(rec.request_id) : "";
    this.body = body;
  }
}

/** app.js:107-109 */
export function apiErrorText(e: unknown): string {
  const err = e as { message?: unknown; requestId?: unknown } | null;
  const msg = err && err.message != null ? String(err.message) : String(e);
  return err && err.requestId ? `${msg} [${err.requestId}]` : msg;
}

/**
 * app.js:111-118. `p` must be an internal same-origin API path.
 */
export async function api(p: string, o: RequestInit = {}): Promise<unknown> {
  if (typeof p !== "string" || p[0] !== "/" || p[1] === "/") {
    throw new Error("invalid api path");
  }
  const r = await artifactsFetch(API + p, {
    headers: { "content-type": "application/json" },
    ...o,
  });
  const text = await r.text();
  let j: unknown = null;
  try {
    j = text ? JSON.parse(text) : null;
  } catch {
    j = text;
  }
  if (!r.ok) throw new ApiError(j, r.status);
  return j;
}

export function asArtifactList(value: unknown): ArtifactRow[] {
  if (!Array.isArray(value)) return [];
  const rows: ArtifactRow[] = [];
  for (const item of value) {
    if (!item || typeof item !== "object") continue;
    const rec = item as Record<string, unknown>;
    const id = rec.id || rec.artifact_id;
    if (id == null || id === "") continue;
    rows.push({ ...rec, id: String(id) } as ArtifactRow);
  }
  return rows;
}

export type ArtifactIndexQuery = {
  /** Filename substring. Omitted when empty — the page is then the most recent rows. */
  q?: string;
  contentType?: string;
  origin?: string;
  /** ART-12 human category (`table`, `image`, `report`, `code`, `other`). */
  kind?: string;
  /** ART-12: include rows hidden from the list. */
  hidden?: boolean;
  cursor?: string | null;
  /** Clamped to 1…100. Omitted uses the Files page size (50). */
  limit?: number;
  signal?: AbortSignal;
};

/** Page size for artifact-index. Empty, non-finite, or <1 falls back to the Files page. */
export function clampIndexLimit(limit: number | undefined): number {
  if (limit == null || !Number.isFinite(limit) || limit < 1) return FILES_PAGE_SIZE;
  return Math.min(Math.max(1, Math.floor(limit)), FILES_MAX_PAGE_SIZE);
}

/**
 * One page of `GET /projects/{pid}/artifact-index`. The only URL builder and
 * DTO parse for that route: Files and composer autocomplete both call it.
 * `pid` is encoded. An empty `q` is left off the query string.
 */
export async function fetchArtifactIndexPage(
  pid: string,
  query: ArtifactIndexQuery = {},
): Promise<ArtifactIndexPage> {
  const params = new URLSearchParams();
  if (query.q) params.set("q", query.q);
  if (query.contentType) params.set("content_type", query.contentType);
  if (query.origin) params.set("origin", query.origin);
  if (query.kind) params.set("kind", query.kind);
  if (query.hidden) params.set("hidden", "1");
  if (query.cursor) params.set("cursor", query.cursor);
  params.set("limit", String(clampIndexLimit(query.limit)));
  const init: RequestInit = {};
  if (query.signal) init.signal = query.signal;
  const body = await api(
    `/projects/${encodeURIComponent(pid)}/artifact-index?${params.toString()}`,
    init,
  );
  if (!body || typeof body !== "object") {
    return { artifacts: [], next_cursor: null, has_more: false, total: null };
  }
  const rec = body as Record<string, unknown>;
  return {
    artifacts: asArtifactList(rec.artifacts),
    next_cursor: rec.next_cursor == null ? null : String(rec.next_cursor),
    has_more: !!rec.has_more,
    total: typeof rec.total === "number" && Number.isFinite(rec.total) && rec.total >= 0 ? rec.total : null,
  };
}

export function asVersionList(value: unknown): ArtifactVersionRow[] {
  if (!value || typeof value !== "object") return [];
  const raw = (value as { versions?: unknown }).versions;
  if (!Array.isArray(raw)) return [];
  const rows: ArtifactVersionRow[] = [];
  for (const item of raw) {
    if (!item || typeof item !== "object") continue;
    const rec = item as Record<string, unknown>;
    if (typeof rec.version_id !== "string" || !rec.version_id) continue;
    rows.push(rec as ArtifactVersionRow);
  }
  return rows;
}

/** app.js:12919 */
export function bytes(b: number | null | undefined): string {
  b = b || 0;
  if (b < 1024) return b + " B";
  if (b < 1048576) return (b / 1024).toFixed(1) + " KB";
  return (b / 1048576).toFixed(1) + " MB";
}

/** Shortest unbroken `[A-Za-z0-9+/=]` run that can be an encoded blob. */
const BLOB_RUN = 1200;
/** Consecutive `\xNN` escapes that make an escape dump. */
const ESCAPE_RUN = 400;
/**
 * Characters examined for blobs and escape dumps. A kernel stream is capped at
 * 1,000,000 characters plus a truncation marker (MAX_OUTPUT_CHARS in
 * `openai4s/kernel/protocol.py`), so every cell output is judged whole; a
 * longer file is judged by its first MiB, well past the 300,000 characters
 * its text preview shows before "Show complete text".
 */
export const BINARY_SCAN_LIMIT = 1 << 20;

function isHexDigit(c: number): boolean {
  return (c >= 48 && c <= 57) || (c >= 65 && c <= 70) || (c >= 97 && c <= 102);
}

/**
 * One pass over the scan window for an encoded blob or an escape dump.
 *
 * This was `/[A-Za-z0-9+/=]{1200,}/` and `/(?:\\x[0-9a-fA-F]{2}){400,}/` over
 * the whole string, on every call -- once per streamed Notebook chunk. A run
 * shorter than the minimum made the engine retry from every start inside it,
 * so line-wrapped sequence output cost about a second per MiB.
 *
 * Length alone is not evidence of a blob: a protein or DNA sequence written
 * on one line is exactly such a run (a 1273-residue spike FASTA record).
 * Base64 of real bytes mixes both letter cases with digits, `+` and `/` --
 * 2.7-26% of its characters across random, float, integer and text payloads
 * -- while a sequence is letters, carrying at most a name's serial number or
 * a trailing length. A run counts only with both cases and that punctuation
 * at 1% or more of its length; a dump of zero bytes ("AAAA...") stays text,
 * as a poly-A tract must.
 */
function encodedSpan(s: string): boolean {
  const end = Math.min(s.length, BINARY_SCAN_LIMIT);
  let run = 0;
  let upper = false;
  let lower = false;
  let marks = 0;
  let escapes = 0;
  let escapeEnd = -1;
  for (let i = 0; i <= end; i++) {
    const c = i < end ? s.charCodeAt(i) : -1;
    if (c >= 97 && c <= 122) lower = true;
    else if (c >= 65 && c <= 90) upper = true;
    else if ((c >= 48 && c <= 57) || c === 43 || c === 47) marks++;
    else if (c !== 61) {
      if (run >= BLOB_RUN && upper && lower && marks * 100 >= run) return true;
      run = 0;
      upper = lower = false;
      marks = 0;
      if (c === 92 && s.charCodeAt(i + 1) === 120 && isHexDigit(s.charCodeAt(i + 2)) && isHexDigit(s.charCodeAt(i + 3))) {
        escapes = i === escapeEnd ? escapes + 1 : 1;
        if (escapes >= ESCAPE_RUN) return true;
        escapeEnd = i + 4;
      }
      continue;
    }
    run++;
  }
  return false;
}

/**
 * Raw bytes decoded as text: control characters (other than tab, newline and
 * carriage return), DEL and U+FFFD over 12% of the first 4 KiB. This is the
 * whole test for JSON, whose long string values look like encoded blobs.
 */
export function controlDense(text: string): boolean {
  const sample = text.slice(0, 4096);
  let ctrl = 0;
  for (let i = 0; i < sample.length; i++) {
    const c = sample.charCodeAt(i);
    if (c === 9 || c === 10 || c === 13) continue;
    if (c < 32 || c === 127 || c === 0xfffd) ctrl++;
  }
  return sample.length > 0 && ctrl / sample.length > 0.12;
}

/**
 * app.js:6055-6066. Heuristic: raw binary, a giant base64 blob, or a long
 * `\xNN` escape dump.
 */
export function looksBinary(s: string | null | undefined): boolean {
  if (!s) return false;
  return controlDense(s) || encodedSpan(s);
}

/** The element helper for this lane and islands/dom.ts. */
export function el<K extends keyof HTMLElementTagNameMap>(
  tag: K,
  className?: string | null,
  text?: string | number | null,
): HTMLElementTagNameMap[K] {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text != null) node.textContent = String(text);
  return node;
}

export function svgElement(name: string, attrs?: Record<string, string | number>): SVGElement {
  const node = document.createElementNS("http://www.w3.org/2000/svg", name);
  if (attrs) {
    for (const [key, value] of Object.entries(attrs)) node.setAttribute(key, String(value));
  }
  return node;
}

const ICONS: Record<string, string> = {
  file: '<path d="M14.5 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7.5L14.5 2z"/><polyline points="14 2 14 8 20 8"/>',
  clock: '<circle cx="12" cy="12" r="10"/><path d="M12 6v6l4 2"/>',
  files:
    '<path d="M20 7h-3a2 2 0 0 1-2-2V2"/><path d="M9 18a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h7l4 4v10a2 2 0 0 1-2 2Z"/><path d="M3 7.6v12.8A1.6 1.6 0 0 0 4.6 22h9.8"/>',
  notebook:
    '<path d="M2 6h4"/><path d="M2 10h4"/><path d="M2 14h4"/><path d="M2 18h4"/><rect width="16" height="20" x="4" y="2" rx="2"/><path d="M16 2v20"/>',
  x: '<path d="M18 6 6 18"/><path d="m6 6 12 12"/>',
  "file-text":
    '<path d="M14.5 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7.5L14.5 2z"/><polyline points="14 2 14 8 20 8"/><line x1="16" x2="8" y1="13" y2="13"/><line x1="16" x2="8" y1="17" y2="17"/><line x1="10" x2="8" y1="9" y2="9"/>',
  table:
    '<path d="M9 3H5a2 2 0 0 0-2 2v4m6-6h10a2 2 0 0 1 2 2v4M9 3v18m0 0h10a2 2 0 0 0 2-2V9M9 21H5a2 2 0 0 1-2-2V9m0 0h18"/>',
  type: '<polyline points="4 7 4 4 20 4 20 7"/><line x1="9" x2="15" y1="20" y2="20"/><line x1="12" x2="12" y1="4" y2="20"/>',
  // H-92: a table card's column types (the answer cards' inference).
  hash: '<line x1="4" x2="20" y1="9" y2="9"/><line x1="4" x2="20" y1="15" y2="15"/><line x1="10" x2="8" y1="3" y2="21"/><line x1="16" x2="14" y1="3" y2="21"/>',
  calendar: '<rect width="18" height="18" x="3" y="4" rx="2"/><path d="M16 2v4"/><path d="M8 2v4"/><path d="M3 10h18"/>',
  toggle: '<rect width="20" height="12" x="2" y="6" rx="6" ry="6"/><circle cx="8" cy="12" r="2"/>',
  minus: '<path d="M5 12h14"/>',
  // H-95: a dock tab pinned to one version.
  pin: '<path d="M12 17v5"/><path d="M9 10.76a2 2 0 0 1-1.11 1.79l-1.78.9A2 2 0 0 0 5 15.24V16a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1v-.76a2 2 0 0 0-1.11-1.79l-1.78-.9A2 2 0 0 1 15 10.76V7a1 1 0 0 1 1-1 2 2 0 0 0 0-4H8a2 2 0 0 0 0 4 1 1 0 0 1 1 1z"/>',
  atom: '<circle cx="12" cy="12" r="1"/><path d="M20.2 20.2c2.04-2.03.02-7.36-4.5-11.9-4.54-4.52-9.87-6.54-11.9-4.5-2.04 2.03-.02 7.36 4.5 11.9 4.54 4.52 9.87 6.54 11.9 4.5Z"/><path d="M15.7 15.7c4.52-4.54 6.54-9.87 4.5-11.9-2.03-2.04-7.36-.02-11.9 4.5-4.52 4.54-6.54 9.87-4.5 11.9 2.03 2.04 7.36.02 11.9-4.5Z"/>',
  package:
    '<path d="M16.5 9.4 7.55 4.24"/><path d="M21 16V8a2 2 0 0 0-1-1.73l-7-4a2 2 0 0 0-2 0l-7 4A2 2 0 0 0 3 8v8a2 2 0 0 0 1 1.73l7 4a2 2 0 0 0 2 0l7-4A2 2 0 0 0 21 16z"/>',
  "alert-triangle":
    '<path d="m21.73 18-8-14a2 2 0 0 0-3.48 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.73-3Z"/><path d="M12 9v4"/><path d="M12 17h.01"/>',
  loader:
    '<path d="M12 2v4"/><path d="m16.2 7.8 2.9-2.9"/><path d="M18 12h4"/><path d="m16.2 16.2 2.9 2.9"/><path d="M12 18v4"/><path d="m4.9 19.1 2.9-2.9"/><path d="M2 12h4"/><path d="m4.9 4.9 2.9 2.9"/>',
};

export function icon(name: string, size = 16): string {
  const path = ICONS[name] || ICONS.file || "";
  return `<svg class="ic-svg" width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${path}</svg>`;
}

export function iconEl(name: string, size = 16, extraClass?: string): HTMLElement {
  const span = el("span", extraClass ? "ic " + extraClass : "ic");
  span.innerHTML = icon(name, size);
  return span;
}

type HostWindow = Record<string, unknown> & {
  t?: (key: string, ...args: unknown[]) => string;
};

export function hostWindow(): HostWindow {
  return globalThis as unknown as HostWindow;
}

/** Call a later-lane window export. Stubs are functions; `isReady` is the only gate. */
export function callWindow(name: string, ...args: unknown[]): unknown {
  const fn = hostWindow()[name];
  if (!isReady(fn)) return undefined;
  return (fn as (...a: unknown[]) => unknown)(...args);
}

export function translate(key: string, ...args: unknown[]): string {
  const fromWindow = hostWindow().t;
  if (isReady(fromWindow)) return fromWindow(key, ...args);
  return t(key, ...args);
}

/** F1: frozen preview read numbers. */
export const PREVIEW_READ_MAX_BYTES = 8 * 1024 * 1024;
export const THUMB_READ_MAX_BYTES = 256 * 1024;
export const THUMB_READ_CONCURRENCY = 4;
export const PREVIEW_READ_TIMEOUT_MS = 15_000;

/** Display limits stay frozen; A3 owns their truncation semantics. */
export const MARKDOWN_PREVIEW_CHARACTERS = 1_000_000;
export const CHEMISTRY_SOURCE_PREVIEW_CHARACTERS = 300_000;
export const LATEX_SOURCE_PREVIEW_CHARACTERS = 500_000;
export const MOLECULE_FALLBACK_PREVIEW_CHARACTERS = 8_000;
export const LEGACY_TABLE_PREVIEW_CHARACTERS = 300_000;
export const TEXT_SOURCE_PREVIEW_CHARACTERS = 300_000;

/** Why a bounded read stopped. HTTP and network failures are not read-budget failures. */
export type ArtifactReadKind = "too_large" | "timeout" | "aborted";

/** A read that the preview budget, its deadline, or its owner stopped. */
export class ArtifactReadError extends Error {
  kind: ArtifactReadKind;
  /** Byte budget the read was enforcing. */
  maxBytes: number;
  /** Bytes actually read from the response body before stopping. */
  bytes: number;
  /** The size the server declared, when the refusal came from it. */
  declared: number | null;
  constructor(
    kind: ArtifactReadKind,
    message: string,
    context: { maxBytes: number; bytes?: number; declared?: number | null },
  ) {
    super(message);
    this.name = "ArtifactReadError";
    this.kind = kind;
    this.maxBytes = context.maxBytes;
    this.bytes = context.bytes || 0;
    this.declared = context.declared ?? null;
  }
}

export type ArtifactReadOptions = {
  /** Byte budget; defaults to the main preview budget. */
  maxBytes?: number;
  /** Time from actually starting the request; defaults to PREVIEW_READ_TIMEOUT_MS. */
  timeoutMs?: number;
  /** Start that time again with every part that arrives: a slow download may finish, a silent one still ends. */
  timeoutRestarts?: boolean;
  /** Cancels the read when its view goes away or is replaced. */
  signal?: AbortSignal | null;
  /** Told which encoding decoded a text read ("utf-8", "gb18030", …), before it resolves (UP-4). */
  onEncoding?: (encoding: string) => void;
};

export type ArtifactPrefixRead = { text: string; truncated: boolean; encoding: string };

function isAbortError(error: unknown): boolean {
  const e = error as { name?: unknown } | null;
  if (e && e.name === "AbortError") return true;
  return error instanceof DOMException && error.name === "AbortError";
}

function parseContentLength(response: Response): number | null {
  const raw = response.headers.get("content-length");
  if (raw == null || raw === "") return null;
  const value = Number(raw.trim());
  return Number.isFinite(value) && value >= 0 ? Math.floor(value) : null;
}

function identityEncoding(response: Response): boolean {
  const encoding = (response.headers.get("content-encoding") || "").trim().toLowerCase();
  return encoding === "" || encoding === "identity";
}

/** The code an exact version answers with when its saved bytes are gone or corrupt. */
export const SNAPSHOT_UNAVAILABLE = "artifact_version_unavailable";

/** Only a small JSON envelope is read for its reason; anything else is cancelled unread. */
const ERROR_BODY_MAX_BYTES = 16 * 1024;

/** At most `limit` bytes of a body as text, or null past it (the rest is cancelled). */
async function boundedText(response: Response, limit: number): Promise<string | null> {
  const body = response.body;
  if (!body || typeof body.getReader !== "function") {
    // A minimal response object: read whole only when its length is known small.
    const declared = parseContentLength(response);
    return declared !== null && declared <= limit && typeof response.text === "function"
      ? await response.text()
      : null;
  }
  const reader = body.getReader();
  const parts: Uint8Array[] = [];
  let total = 0;
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    total += value.byteLength;
    if (total > limit) {
      await cancelReader(reader);
      return null;
    }
    parts.push(value.slice());
  }
  return new TextDecoder().decode(concatBytes(parts, total));
}

/**
 * The ApiError for a failed byte read. A status alone cannot say that an
 * exact version exists but its snapshot does not (P1-2: both are 404), so a
 * small JSON error body is read for its `code`; any other body is cancelled.
 */
export async function responseError(response: Response): Promise<ApiError> {
  const headers = response.headers as Headers | undefined;
  const type = typeof headers?.get === "function" ? String(headers.get("content-type") || "") : "";
  let body: unknown = null;
  if (/^application\/json\b/i.test(type)) {
    try {
      const text = await boundedText(response, ERROR_BODY_MAX_BYTES);
      body = text === null ? null : JSON.parse(text);
    } catch {
      body = null;
    }
  } else {
    try {
      await response.body?.cancel();
    } catch {
      /* already closed */
    }
  }
  const error = new ApiError(body, response.status);
  // The body lends its code and message; the status line stays the status.
  error.status = response.status;
  return error;
}

/** True for an exact version whose snapshot the server could not serve. */
export function isSnapshotUnavailable(error: unknown): boolean {
  return error instanceof ApiError && error.code === SNAPSHOT_UNAVAILABLE;
}

async function cancelReader(
  reader: ReadableStreamDefaultReader<Uint8Array> | null,
): Promise<void> {
  if (!reader) return;
  try {
    await reader.cancel();
  } catch {
    /* already closed */
  }
}

/**
 * One streaming reader behind the text and byte entry points. The budget is
 * enforced on the bytes that actually arrive (after HTTP content decoding,
 * before UTF-8 decoding), so a missing, wrong or compressed Content-Length
 * cannot bypass it.
 *
 * Strict text (`prefix: false`, `binary: false`) returns only a complete file:
 * a parse result can never be a half document. Prefix mode stops at `maxBytes`,
 * cancels the transport and returns the prefix; an incomplete trailing UTF-8
 * sequence is dropped instead of decoded into U+FFFD. Strict bytes is the same
 * complete-or-reject rule for image and PDF previews, which cannot be decoded
 * from a cut-off prefix and must not be loaded through an unbounded element URL.
 */
function concatBytes(parts: Uint8Array[], total: number): Uint8Array<ArrayBuffer> {
  const out = new Uint8Array(total);
  let offset = 0;
  for (const part of parts) {
    out.set(part, offset);
    offset += part.byteLength;
  }
  return out;
}

async function readArtifactText(
  url: string,
  options: ArtifactReadOptions,
  prefix: boolean,
  binary = false,
): Promise<{ text: string; bytes: number; truncated: boolean; raw?: Uint8Array<ArrayBuffer>; encoding?: string }> {
  const requestedMax = options.maxBytes;
  const maxBytes =
    requestedMax != null && Number.isFinite(requestedMax) && requestedMax > 0
      ? Math.floor(requestedMax)
      : PREVIEW_READ_MAX_BYTES;
  const timeoutMs =
    options.timeoutMs != null && Number.isFinite(options.timeoutMs) && options.timeoutMs > 0
      ? Math.floor(options.timeoutMs)
      : PREVIEW_READ_TIMEOUT_MS;
  const external = options.signal || null;
  const controller = new AbortController();
  let timedOut = false;
  const onAbort = (): void => controller.abort();
  if (external) {
    if (external.aborted) controller.abort();
    else external.addEventListener("abort", onAbort, { once: true });
  }
  const expire = (): void => {
    timedOut = true;
    controller.abort();
  };
  let timer = setTimeout(expire, timeoutMs);
  const finish = (): void => {
    clearTimeout(timer);
    if (external) external.removeEventListener("abort", onAbort);
  };
  const stopReason = (): ArtifactReadError =>
    timedOut
      ? new ArtifactReadError("timeout", `artifact read timed out after ${timeoutMs} ms`, {
          maxBytes,
        })
      : new ArtifactReadError("aborted", "artifact read was aborted", { maxBytes });
  try {
    let response: Response;
    try {
      response = await artifactsFetch(url, { signal: controller.signal });
    } catch (error) {
      if (timedOut || controller.signal.aborted || isAbortError(error)) throw stopReason();
      // A transport failure is not a budget decision: let the caller report it
      // as a failed read with whatever detail it has.
      throw error;
    }
    // The HTTP status is checked before any body byte is interpreted; only a
    // small JSON error envelope is read, for its reason code.
    if (!response.ok) throw await responseError(response);
    const declared = parseContentLength(response);
    if (!prefix && declared !== null && declared > maxBytes) {
      // Trusted headers may only reject early; the streamed count below still
      // decides when they lie or are missing.
      try {
        await response.body?.cancel();
      } catch {
        /* already closed */
      }
      throw new ArtifactReadError(
        "too_large",
        `artifact is ${declared} bytes, over the ${maxBytes}-byte preview limit`,
        { maxBytes, bytes: 0, declared },
      );
    }
    const body = response.body;
    if (!body || typeof body.getReader !== "function") {
      // No readable stream: only a response whose size can be proven bounded
      // may fall back to Response.text(); otherwise automatic preview is refused.
      if (!prefix && identityEncoding(response) && declared !== null && declared <= maxBytes) {
        if (binary) {
          const raw = new Uint8Array(await response.arrayBuffer());
          if (raw.byteLength > maxBytes) {
            throw new ArtifactReadError(
              "too_large",
              `artifact exceeds the ${maxBytes}-byte preview limit`,
              { maxBytes, bytes: raw.byteLength },
            );
          }
          return { text: "", bytes: raw.byteLength, truncated: false, raw };
        }
        // Bytes when the response can give them, so the encoding is detected
        // here too; a minimal response object only offers UTF-8 text.
        const decoded =
          typeof response.arrayBuffer === "function"
            ? decodeArtifactBytes(new Uint8Array(await response.arrayBuffer()))
            : { text: await response.text(), encoding: "utf-8" };
        options.onEncoding?.(decoded.encoding);
        return { text: decoded.text, bytes: declared, truncated: false, encoding: decoded.encoding };
      }
      throw new ArtifactReadError(
        "too_large",
        "response size cannot be proven bounded; automatic preview refused",
        { maxBytes },
      );
    }
    const reader = body.getReader();
    const parts: Uint8Array[] = [];
    let bytes = 0;
    // Text is decoded once, from all the bytes read, so the encoding can be
    // chosen from the whole prefix rather than guessed per chunk (UP-4).
    const decodeRead = (truncated: boolean) => {
      const decoded = decodeArtifactBytes(concatBytes(parts, bytes), truncated);
      options.onEncoding?.(decoded.encoding);
      return { text: decoded.text, bytes, truncated, encoding: decoded.encoding };
    };
    // A body read may stay pending forever on a stalled transport; racing the
    // abort signal turns the deadline/cancellation into a real stop even for a
    // stream that is not wired to the fetch's own abort handling.
    const stop = new Promise<"aborted">((resolve) => {
      if (controller.signal.aborted) resolve("aborted");
      else controller.signal.addEventListener("abort", () => resolve("aborted"), { once: true });
    });
    try {
      for (;;) {
        const pending = reader.read();
        pending.catch(() => {
          /* an aborted stream may reject after this read was abandoned */
        });
        const step = await Promise.race([pending, stop]);
        if (step === "aborted") {
          await cancelReader(reader);
          throw stopReason();
        }
        const { done, value } = step;
        if (done) {
          if (binary) return { text: "", bytes, truncated: false, raw: concatBytes(parts, bytes) };
          break;
        }
        if (!value || !value.byteLength) continue;
        if (options.timeoutRestarts) {
          clearTimeout(timer);
          timer = setTimeout(expire, timeoutMs);
        }
        if (binary) {
          const remaining = maxBytes - bytes;
          if (value.byteLength > remaining) {
            await cancelReader(reader);
            throw new ArtifactReadError(
              "too_large",
              `artifact exceeds the ${maxBytes}-byte preview limit`,
              { maxBytes, bytes: maxBytes },
            );
          }
          // Copy: the stream may reuse this buffer on the next pull.
          parts.push(value.slice());
          bytes += value.byteLength;
          continue;
        }
        const remaining = maxBytes - bytes;
        if (value.byteLength > remaining) {
          if (prefix) {
            if (remaining > 0) {
              parts.push(value.slice(0, remaining));
              bytes += remaining;
            }
            // Decoded as a prefix: an incomplete multi-byte sequence at the
            // cut is dropped instead of becoming U+FFFD.
            await cancelReader(reader);
            return decodeRead(true);
          }
          await cancelReader(reader);
          throw new ArtifactReadError(
            "too_large",
            `artifact exceeds the ${maxBytes}-byte preview limit`,
            { maxBytes, bytes: maxBytes },
          );
        }
        // Copy: the stream may reuse this buffer on the next pull.
        parts.push(value.slice());
        bytes += value.byteLength;
        if (prefix && bytes >= maxBytes) {
          // Read exactly to the budget: stop and cancel without waiting for the
          // next chunk (which might be the rest of the file or a stall). An
          // identity body whose declared length is exactly what arrived is the
          // whole file, not a prefix of it.
          await cancelReader(reader);
          const whole = declared !== null && identityEncoding(response) && declared === bytes;
          return decodeRead(!whole);
        }
      }
      return decodeRead(false);
    } catch (error) {
      if (error instanceof ArtifactReadError) throw error;
      await cancelReader(reader);
      if (timedOut || controller.signal.aborted || isAbortError(error)) throw stopReason();
      throw error;
    }
  } finally {
    finish();
  }
}

/**
 * Strict mode: the complete file inside the preview budget, or a rejection.
 * Structure parsers, Notebooks and result lists must use this so they can never
 * claim a half document is complete.
 */
export function fetchArtifactText(url: string, options: ArtifactReadOptions = {}): Promise<string> {
  return readArtifactText(url, options, false).then((read) => read.text);
}

/**
 * Strict bytes: the complete file inside the preview budget, or a rejection.
 * Image and PDF previews use this. A cut-off image is not a preview, and an
 * element `src` pointed at the artifact URL would download the whole file
 * with no budget and no cancel.
 */
export function readArtifactBytes(
  url: string,
  options: ArtifactReadOptions = {},
): Promise<Uint8Array<ArrayBuffer>> {
  return readArtifactText(url, options, false, true).then((read) => read.raw ?? new Uint8Array());
}

/**
 * Whether an exact-version URL answers that its snapshot is unavailable, for
 * an element (`<img>`) that cannot say why its load failed. The one-byte
 * budget refuses a 200 at its headers, so a version that works is not
 * downloaded a second time.
 */
export async function exactSnapshotGone(url: string): Promise<boolean> {
  try {
    await readArtifactBytes(url, { maxBytes: 1 });
  } catch (error) {
    return isSnapshotUnavailable(error);
  }
  return false;
}

const previewObjectUrls = new Map<Element, Set<string>>();

function dropPreviewUrl(url: string): void {
  try {
    URL.revokeObjectURL(url);
  } catch {
    /* already revoked or unsupported */
  }
}

/** Forget every blob URL registered to `owner`. */
function revokePreviewOwner(owner: Element): void {
  const urls = previewObjectUrls.get(owner);
  if (!urls) return;
  for (const url of urls) dropPreviewUrl(url);
  previewObjectUrls.delete(owner);
}

/**
 * A repaint of `root` replaces the bytes it was showing. Blob URLs that belong
 * to another still-mounted preview (the dock while the modal opens, or the
 * reverse) stay valid.
 */
function revokePreviewUrlsWithin(root: Element): void {
  for (const owner of [...previewObjectUrls.keys()]) {
    if (owner === root || (typeof root.contains === "function" && root.contains(owner))) {
      revokePreviewOwner(owner);
    }
  }
}

/** A view that has left the document no longer needs the bytes it decoded. */
function revokeDetachedPreviewUrls(): void {
  for (const owner of [...previewObjectUrls.keys()]) {
    if (owner.isConnected === false) revokePreviewOwner(owner);
  }
}

/**
 * A blob URL for bytes this preview already bounded. `owner` is the element
 * that displays them; revoking is scoped to that element, not to every preview
 * on the page.
 */
export function previewObjectUrl(bytes: Uint8Array<ArrayBuffer>, type: string, owner: Element): string {
  const blob = new Blob([bytes], { type });
  const url = URL.createObjectURL(blob);
  const urls = previewObjectUrls.get(owner) ?? new Set<string>();
  urls.add(url);
  previewObjectUrls.set(owner, urls);
  return url;
}

/** image/* or application/pdf from the row, else a filename guess, else fallback. */
export function artifactMediaType(
  filename: string | null | undefined,
  contentType: string | null | undefined,
  fallback: string,
): string {
  const declared = String(contentType || "").split(";", 1)[0]?.trim().toLowerCase() || "";
  if (declared.startsWith("image/") || declared === "application/pdf") return declared;
  const name = String(filename || "").toLowerCase();
  if (name.endsWith(".svg")) return "image/svg+xml";
  if (name.endsWith(".png")) return "image/png";
  if (name.endsWith(".jpg") || name.endsWith(".jpeg")) return "image/jpeg";
  if (name.endsWith(".gif")) return "image/gif";
  if (name.endsWith(".webp")) return "image/webp";
  if (name.endsWith(".pdf")) return "application/pdf";
  return fallback;
}

/**
 * Prefix mode: the first `maxBytes` bytes (UTF-8 boundary respected) plus the
 * fact that the file continues. Only thumbnail previews may use this.
 */
export function readArtifactPrefix(
  url: string,
  options: { maxBytes: number; timeoutMs?: number; signal?: AbortSignal | null },
): Promise<ArtifactPrefixRead> {
  return readArtifactText(url, options, true).then(({ text, truncated, encoding }) => ({
    text,
    truncated,
    encoding: encoding || "utf-8",
  }));
}

/** True when a read stopped only because its view went away. */
export function isArtifactReadAborted(error: unknown): boolean {
  return error instanceof ArtifactReadError && error.kind === "aborted";
}

// The dock and fullscreen modal may both be mounted and loading. A controller
// belongs to one render root, never to whichever preview happened to open last.
const previewReads = new Map<Element, AbortController>();

/** Replace this container's read while keeping other mounted previews alive. */
export function beginPreviewRead(container: Element): AbortSignal {
  abortPreviewReads(container);
  abortDetachedPreviews();
  const controller = new AbortController();
  previewReads.set(container, controller);
  return controller.signal;
}

/** The signal of the render containing this renderer or island. */
export function previewReadSignal(container: Element): AbortSignal | undefined {
  for (const [root, controller] of previewReads) {
    if (root === container || root.contains?.(container)) return controller.signal;
  }
  return undefined;
}

/** Abort the read whose container has left the document (viewer closed/replaced). */
export function abortDetachedPreviews(): void {
  for (const [container, controller] of previewReads) {
    if (container.isConnected !== false) continue;
    controller.abort();
    previewReads.delete(container);
  }
  revokeDetachedPreviewUrls();
}

/** Close one view's reads/URLs. Omitting the root cleans up every preview. */
export function abortPreviewReads(root?: Element | null): void {
  if (root === null) return;
  for (const [container, controller] of previewReads) {
    if (root && root !== container && !root.contains?.(container)) continue;
    controller.abort();
    previewReads.delete(container);
  }
  if (root) revokePreviewUrlsWithin(root);
  else for (const owner of [...previewObjectUrls.keys()]) revokePreviewOwner(owner);
  revokeDetachedPreviewUrls();
}

export function isApiStatus(e: unknown, status: number, code?: string): boolean {
  if (!(e instanceof ApiError)) return false;
  if (e.status !== status) return false;
  if (code && e.code !== code) return false;
  return true;
}
