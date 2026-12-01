/**
 * Notebook cell merge + live protocol.
 * Port of app.js:9765-9899 (nbEventCellId / merge / draft / start / chunk / finished / live fallback).
 *
 * `_seenChunks` replay dedup at 9851-9853 is load-bearing: a reconnect replays
 * the same chunk_id and must not append twice.
 */

import { signal, type Signal } from "@preact/signals";
import { artUrl } from "../artifacts/cache";
import { dockArtifact } from "../../stores/artifacts";
import {
  _executionLoadReq,
  _lineageFor,
  _lineageReq,
  _liveCell,
  _nbDirty,
  _nbReading,
  cells,
  kernels,
  lineage,
  liveCells,
} from "../../stores/notebook";
import { currentId } from "../../stores/session";
import { running } from "../../stores/stream";
import { provMode } from "../../stores/ui";
import { publicText } from "../scrub/scrub";
import { appendLiveOutput } from "../stream/cap";
import { API } from "../ws/connect";
import type { WsMessage } from "../ws/types";
import { followStreamingOutput, nbRender, setNotebookBottomHook } from "./scroll";
import type { NotebookCell, NotebookOutputArtifact } from "./types";

export function asCells(value: unknown): NotebookCell[] {
  return Array.isArray(value) ? (value as NotebookCell[]) : [];
}

/** app.js:9765 */
export function nbEventCellId(event: WsMessage | null | undefined): string {
  if (!event) return "";
  const id = event.producing_cell_id || event.cell_id;
  return id == null ? "" : String(id);
}

/** app.js:9766-9768 */
export function nbCellKey(cell: NotebookCell | null | undefined): string {
  if (cell && (cell.producing_cell_id || cell.cell_id)) {
    return String(cell.producing_cell_id || cell.cell_id);
  }
  return (
    "legacy:" +
    String((cell && cell.kernel_id) || "python") +
    ":" +
    String(cell && cell.cell_index != null ? cell.cell_index : "?")
  );
}

/** app.js:9770-9779. Server record wins on an identical Cell ID. */
export function mergeNotebookCells(
  serverCells: NotebookCell[] | null | undefined,
  localCells: NotebookCell[] | null | undefined,
): NotebookCell[] {
  const merged = new Map<string, NotebookCell>();
  (localCells || []).forEach((cell) => merged.set(nbCellKey(cell), cell));
  (serverCells || []).forEach((cell) => merged.set(nbCellKey(cell), cell));
  return Array.from(merged.values()).sort((a, b) => {
    const ai = Number(a.cell_index);
    const bi = Number(b.cell_index);
    if (Number.isFinite(ai) && Number.isFinite(bi) && ai !== bi) return ai - bi;
    return String(nbCellKey(a)).localeCompare(String(nbCellKey(b)));
  });
}

/** app.js:9781-9785 */
export function nbFindCell(producingCellId: unknown): NotebookCell | null {
  const key = String(producingCellId || "");
  return (
    asCells(liveCells.value).find((cell) => nbCellKey(cell) === key) ||
    asCells(cells.value).find((cell) => nbCellKey(cell) === key) ||
    null
  );
}


/** Only an explicit server producer can attach a persisted output to a Cell. */
export function bindNotebookArtifact(event: WsMessage): boolean {
  const art = event.artifact && typeof event.artifact === "object" ? event.artifact : {};
  const producer = art.producing_cell_id || event.producing_cell_id;
  const cell = producer ? nbFindCell(producer) : null;
  if (!cell) return false;
  const root = art.root_frame_id || event.root_frame_id;
  if (root && currentId.value && root !== currentId.value) return false;
  const filename = typeof art.filename === "string" ? art.filename : String(event.filename || "");
  if (!filename) return false;
  const id = art.id || art.artifact_id || event.artifact_id;
  const version = art.version_id;
  const next = cell.live ? cell : { ...cell };
  let changed = false;
  if (typeof id === "string" && id && typeof version === "string" && version) {
    const url = artUrl({ id, version_id: version, _exactVersion: true });
    const row: NotebookOutputArtifact = { filename, artifact_id: id, version_id: version, url };
    const rows = next.output_artifacts || [];
    if (!rows.some((r) => r.filename === filename && r.artifact_id === id && r.version_id === version)) {
      next.output_artifacts = [...rows, row];
      changed = true;
    }
  }
  const image = /^image\//.test(String(art.content_type || "")) || /\.(png|jpe?g|gif|svg|webp|bmp)$/i.test(filename);
  if (image && !(next.figures || []).includes(filename)) {
    next.figures = [...(next.figures || []), filename];
    changed = true;
  }
  if (!changed) return false;
  if (!cell.live) setSaved(mergeNotebookCells([next], asCells(cells.value)));
  syncCellOutput(next);
  nbRender();
  return true;
}

export type CellOutputSignals = {
  stdout: Signal<string>;
  stderr: Signal<string>;
  source: Signal<string>;
  figures: Signal<string[]>;
  status: Signal<string>;
};

const outputByKey = new Map<string, CellOutputSignals>();

export function resetCellOutputs(): void {
  outputByKey.clear();
}

export function cellOutput(key: string): CellOutputSignals {
  let rec = outputByKey.get(key);
  if (!rec) {
    rec = {
      stdout: signal(""),
      stderr: signal(""),
      source: signal(""),
      figures: signal([] as string[]),
      status: signal(""),
    };
    outputByKey.set(key, rec);
  }
  return rec;
}

export function syncCellOutput(cell: NotebookCell): CellOutputSignals {
  const rec = cellOutput(nbCellKey(cell));
  rec.stdout.value = String(cell.stdout || "");
  rec.stderr.value = String(cell.stderr || "");
  rec.source.value = String(cell.source || "");
  rec.figures.value = Array.isArray(cell.figures) ? cell.figures.slice() : [];
  rec.status.value = String(cell.status || (cell.live ? "running" : "ok"));
  return rec;
}

/**
 * textNode.appendData delta. Returns the new seen length.
 * A shorter `next` (truncation / replay reset) replaces the whole node.
 */
export function appendTextNodeDelta(
  node: { data: string; appendData: (s: string) => void },
  previousLength: number,
  next: string,
): number {
  const text = String(next || "");
  if (previousLength <= 0 || text.length < previousLength) {
    node.data = text;
    return text.length;
  }
  const delta = text.slice(previousLength);
  if (delta) node.appendData(delta);
  return text.length;
}

/**
 * Paint streaming output into its `<pre>`. `seen` is how much of `text` that
 * `<pre>` already shows. No `<pre>` (the output was empty or elided as
 * binary) or a new, empty one starts from zero: the count used to survive
 * the unmount, so a new `<pre>` received only `text.slice(oldSeen)` and the
 * start of the output was gone. `final` is a finished cell's record: shown
 * exactly, not as a tail appended to what streamed. Returns the new count.
 */
export function paintStreamedText(
  pre: { firstChild: ChildNode | null; appendChild: (node: Text) => unknown } | null,
  seen: number,
  text: string,
  final = false,
): number {
  if (!pre) return 0;
  let node = pre.firstChild as Text | null;
  if (!node) {
    node = document.createTextNode("");
    pre.appendChild(node);
    seen = 0;
  }
  if (final) {
    if (node.data !== text) node.data = text;
    return text.length;
  }
  return appendTextNodeDelta(node, seen, text);
}

function setLive(next: NotebookCell[]): void {
  liveCells.value = next;
}

function setSaved(next: NotebookCell[]): void {
  cells.value = next;
}

/** app.js:9787-9814 */
export function nbCellDraft(event: WsMessage): void {
  const draftId = publicText(event && event.draft_id, 160);
  if (!draftId) return;
  const revision = Math.max(0, Number(event.revision) || 0);
  const previous = nbFindCell(draftId);
  if (previous && Number(previous._draftRevision || 0) > revision) return;
  if (event.status === "discarded") {
    setLive(asCells(liveCells.value).filter((cell) => nbCellKey(cell) !== draftId));
    const remaining = asCells(liveCells.value);
    _liveCell.value = remaining[remaining.length - 1] || null;
    nbRender();
    return;
  }
  const language = String(event.language || "").toLowerCase() === "r" ? "r" : "python";
  const status = event.status === "ready" ? "ready" : "drafting";
  const cell: NotebookCell = {
    producing_cell_id: draftId,
    cell_id: draftId,
    cell_index: null,
    kernel_id: language,
    language,
    origin: "agent",
    source: typeof event.source === "string" ? event.source.slice(0, 200000) : "",
    stdout: "",
    stderr: "",
    error: "",
    status,
    figures: [],
    files_written: [],
    files_read: [],
    complete: event.complete === true,
    draft: true,
    live: true,
    _draftRevision: revision,
  };
  // One Agent writer owns the session. A new turn replaces any stale draft
  // left by a dropped terminal event instead of appending another partial Cell.
  setLive(
    mergeNotebookCells(
      [cell],
      asCells(liveCells.value).filter(
        (candidate) => !candidate.draft || nbCellKey(candidate) === draftId,
      ),
    ),
  );
  _liveCell.value = cell;
  syncCellOutput(cell);
  nbRender();
}

/** app.js:9815-9844 */
export function nbCellStart(event: WsMessage): void {
  const id = nbEventCellId(event);
  if (!id) return;
  setLive(asCells(liveCells.value).filter((candidate) => !candidate.draft));
  const previous = nbFindCell(id) || ({} as NotebookCell);
  // A persisted finished Cell may still be present when a live-turn replay
  // begins.  Never inherit its complete output and then append replay chunks a
  // second time; only an already-live in-memory Cell may continue its stream.
  const inheritLiveOutput = previous.live === true && previous.status === "running";
  const cell: NotebookCell = {
    ...previous,
    producing_cell_id: String(id),
    cell_id: String(event.cell_id || previous.cell_id || id),
    cell_index: event.cell_index != null ? (event.cell_index as number) : previous.cell_index,
    kernel_id: String(event.kernel_id || previous.kernel_id || "python"),
    language: String(event.language || previous.language || "python"),
    origin: (event.origin as string | null | undefined) || previous.origin || null,
    // G-55: the live Cell keeps its title, as the execution log's record does.
    title: typeof event.title === "string" ? event.title : previous.title,
    source: event.source != null ? String(event.source) : previous.source || "",
    stdout: inheritLiveOutput ? previous.stdout || "" : "",
    stderr: inheritLiveOutput ? previous.stderr || "" : "",
    error: "",
    status: "running",
    figures: previous.figures || [],
    files_written: previous.files_written || [],
    files_read: previous.files_read || [],
    generation_id: String(event.generation_id || previous.generation_id || "") || undefined,
    state_revision:
      event.state_revision != null ? (event.state_revision as number) : previous.state_revision,
    attempt_group_id: String(event.attempt_group_id || previous.attempt_group_id || "") || undefined,
    revision_of: (event.revision_of as string | undefined) || previous.revision_of,
    replay_policy: (event.replay_policy as string | undefined) || previous.replay_policy,
    visibility: (event.visibility as string | undefined) || previous.visibility,
    _seenChunks: inheritLiveOutput ? previous._seenChunks : undefined,
    live: true,
  };
  setLive(mergeNotebookCells([cell], asCells(liveCells.value)));
  setSaved(asCells(cells.value).filter((saved) => nbCellKey(saved) !== String(id)));
  const found = nbFindCell(id);
  _liveCell.value = found;
  if (found) syncCellOutput(found);
  nbRender();
}

/**
 * app.js:9845-9856.
 * `_seenChunks` key is `stream + ":" + chunkId`. Duplicate replay is a no-op.
 * Chunk updates only this cell's output signal (no pane rebuild).
 */
export function nbCellChunk(event: WsMessage): void {
  const producingCellId = event && (event.producing_cell_id || event.cell_id);
  const cell = event && nbFindCell(producingCellId);
  if (!cell) return;
  const stream = event.stream === "stderr" ? "stderr" : "stdout";
  const chunkId =
    event.chunk_id != null
      ? event.chunk_id
      : event.sequence != null
        ? event.sequence
        : null;
  if (chunkId != null) {
    const seen: Record<string, boolean> = cell._seenChunks || Object.create(null);
    cell._seenChunks = seen;
    const seenKey = stream + ":" + String(chunkId);
    if (seen[seenKey]) return;
    seen[seenKey] = true;
  }
  cell[stream] = appendLiveOutput(cell[stream], String(event.chunk || ""));
  const rec = cellOutput(nbCellKey(cell));
  rec[stream].value = String(cell[stream] || "");
  followStreamingOutput();
}

/** app.js:9858-9876 */
export function nbCellFinished(event: WsMessage): void {
  const id = event && (event.producing_cell_id || event.cell_id);
  if (!id) return;
  const active = nbFindCell(id) || ({} as NotebookCell);
  const cell: NotebookCell = {
    ...active,
    ...(event as NotebookCell),
    producing_cell_id: String(id),
    cell_id: String(event.cell_id || active.cell_id || id),
    source: event.source != null ? String(event.source) : active.source || "",
    stdout:
      event.stdout != null
        ? appendLiveOutput("", String(event.stdout))
        : active.stdout || "",
    stderr:
      event.stderr != null
        ? appendLiveOutput("", String(event.stderr))
        : active.stderr || "",
    error: event.error ? String(event.error) : "",
    status: String(event.status || (event.error ? "error" : "ok")),
    figures: (event.figures as string[] | undefined) || active.figures || [],
    files_written:
      (event.files_written as string[] | undefined) || active.files_written || [],
    files_read: (event.files_read as string[] | undefined) || active.files_read || [],
    live: false,
    draft: false,
    _artifactBindingsPending: true,
  };
  setLive(asCells(liveCells.value).filter((candidate) => nbCellKey(candidate) !== String(id)));
  setSaved(mergeNotebookCells([cell], asCells(cells.value)));
  const remaining = asCells(liveCells.value);
  _liveCell.value = remaining[remaining.length - 1] || null;
  syncCellOutput(cell);
  nbRender();
}

/** A record and the grouping fields its projection carries. */
type Attempt = {
  cell: NotebookCell;
  groupId: string;
  revisionOf: string | null | undefined;
  attempt: number | undefined;
  /** Grouping filled in here rather than sent by the server. */
  derived: boolean;
};

let projections = new Map<string, { records: NotebookCell[]; cell: NotebookCell }>();

const CODE_TOKEN = /[A-Za-z_][A-Za-z0-9_]*|[0-9]+/g;

function tokenBag(text: string): Map<string, number> {
  const bag = new Map<string, number>();
  for (const token of text.match(CODE_TOKEN) || []) bag.set(token, (bag.get(token) || 0) + 1);
  return bag;
}

/**
 * Whether two sources share most of their identifiers and numbers: token
 * bags, Dice coefficient >= 0.6, in integers. The twin of `_similar_code` in
 * openai4s/server/execution_views.py, so a cell groups the same way live and
 * after a reload. The step after a failed cell is often an unrelated one.
 */
export function similarCode(left: string, right: string): boolean {
  const first = tokenBag(left);
  const second = tokenBag(right);
  let total = 0;
  let shared = 0;
  first.forEach((count, token) => {
    total += count;
    shared += Math.min(count, second.get(token) || 0);
  });
  second.forEach((count) => (total += count));
  if (!total) return left.trim() === right.trim();
  return 10 * shared >= 3 * total;
}

/**
 * app.js:10076-10112. A group whose members are the same finished records
 * as on the last call returns the same projected object, so the memoized
 * cell view skips it; every call used to clone every cell, and that memo
 * never hit. The grouping reads only a record and the one before it, so the
 * same members in the same order project the same way. A group with a
 * running or draft member is rebuilt: those records change in place.
 */
export function projectNotebookCells(
  rawEntries: NotebookCell[] | null | undefined,
): NotebookCell[] {
  const attempts: Attempt[] = [];
  let previous: Attempt | null = null;
  for (const cell of rawEntries || []) {
    let entry: Attempt;
    if (cell.attempt_group_id) {
      entry = {
        cell,
        groupId: cell.attempt_group_id,
        revisionOf: cell.revision_of,
        attempt: cell.attempt,
        derived: false,
      };
    } else {
      const prev = previous ? previous.cell : null;
      const previousFailed = prev && ["error", "failed"].includes(String(prev.status));
      const agentRetry = prev && prev.origin === "agent" && cell.origin === "agent";
      const sameRuntime =
        prev &&
        (prev.kernel_id || "python") === (cell.kernel_id || "python") &&
        (prev.language || "python") === (cell.language || "python");
      // A draft's source is still arriving: it is judged once, when it runs.
      const sameCode =
        prev && !cell.draft && similarCode(String(prev.source || ""), String(cell.source || ""));
      entry =
        previous && prev && previousFailed && sameRuntime && agentRetry && sameCode
          ? {
              cell,
              groupId: previous.groupId || nbCellKey(prev),
              revisionOf: nbCellKey(prev),
              attempt: (previous.attempt || 1) + 1,
              derived: true,
            }
          : { cell, groupId: nbCellKey(cell), revisionOf: null, attempt: 1, derived: true };
    }
    attempts.push(entry);
    previous = entry;
  }
  const groups = new Map<string, Attempt[]>();
  attempts.forEach((entry) => {
    const group = String(entry.groupId || nbCellKey(entry.cell));
    const list = groups.get(group);
    if (list) list.push(entry);
    else groups.set(group, [entry]);
  });
  const next = new Map<string, { records: NotebookCell[]; cell: NotebookCell }>();
  const projected: NotebookCell[] = [];
  groups.forEach((members, group) => {
    const records = members.map((entry) => entry.cell);
    const stable = records.every((cell) => !cell.live && !cell.draft);
    const hit = projections.get(group);
    let cell: NotebookCell;
    if (stable && hit && hit.records.length === records.length && hit.records.every((r, i) => r === records[i])) {
      cell = hit.cell;
    } else {
      const clones = members.map((entry) =>
        entry.derived
          ? { ...entry.cell, attempt_group_id: entry.groupId, revision_of: entry.revisionOf, attempt: entry.attempt }
          : { ...entry.cell },
      );
      const latest = clones[clones.length - 1] as NotebookCell;
      cell = {
        ...latest,
        attempt: clones.length,
        attempt_count: clones.length,
        is_latest_attempt: true,
        _revisions: clones.slice(0, -1),
      };
    }
    if (stable) next.set(group, { records, cell });
    projected.push(cell);
  });
  projections = next;
  return projected;
}

export function notebookDisplayEntries(): NotebookCell[] {
  const saved = asCells(cells.value);
  const live = asCells(liveCells.value);
  const combined = live.length ? saved.concat(live) : saved.slice();
  return projectNotebookCells(combined);
}

/**
 * NB-2: the cells that were on screen the last time the view was at the
 * bottom. During a turn the list holds still for a reader who scrolled up,
 * and a growing output pushes the view away from the bottom by itself; either
 * way new cells arrived unannounced. What is not in this set is new.
 */
const seenKeys = signal<ReadonlySet<string>>(new Set());

export function markNotebookSeen(): void {
  const keys = notebookDisplayEntries().map(nbCellKey);
  const seen = seenKeys.value;
  if (keys.length === seen.size && keys.every((key) => seen.has(key))) return;
  seenKeys.value = new Set(keys);
}

/** How many cells arrived since the reader last saw the bottom of the Notebook. */
export function unseenNotebookCells(): number {
  const seen = seenKeys.value;
  return notebookDisplayEntries().filter((cell) => !seen.has(nbCellKey(cell))).length;
}

setNotebookBottomHook(markNotebookSeen);

let painted: { frameId: string | null; entries: NotebookCell[] } | null = null;

/**
 * The cell list a Notebook render paints (scroll.ts reading gate). While a
 * turn runs and the reader is scrolled up, the list last painted stays and
 * the pane is marked dirty; returning to the bottom flushes it. CellList used
 * to read the cell stores itself, which subscribed it to them and repainted
 * past the gate: a failed cell being read was folded into the next attempt's
 * revisions under the reader. Output chunks still stream into the cells on
 * screen through their own signals.
 */
export function notebookViewEntries(): NotebookCell[] {
  const frameId = currentId.value || null;
  if (painted && painted.frameId === frameId && running.value && _nbReading.value) {
    _nbDirty.value = true;
    return painted.entries;
  }
  painted = { frameId, entries: notebookDisplayEntries() };
  if (_nbDirty.value) _nbDirty.value = false;
  return painted.entries;
}

let loadArtifactsFn: ((id: string) => void) | null = null;
let showProvenanceFn: ((a: unknown) => void) | null = null;
let notebookApi: import("./types").NotebookApi | null = null;

export function setNotebookApi(fn: import("./types").NotebookApi | null): void {
  notebookApi = fn;
}

export function setNotebookLoadArtifacts(fn: ((id: string) => void) | null): void {
  loadArtifactsFn = fn;
}

export function setShowProvenance(fn: ((a: unknown) => void) | null): void {
  showProvenanceFn = fn;
}

export async function notebookFetch(
  path: string,
  init?: RequestInit,
): Promise<Record<string, unknown> | null> {
  if (notebookApi) return notebookApi(path, init);
  if (typeof path !== "string" || path[0] !== "/" || path[1] === "/") {
    throw new Error("invalid api path");
  }
  const r = await fetch(API + path, {
    headers: { "content-type": "application/json" },
    ...init,
  });
  const text = await r.text();
  let j: unknown = null;
  try {
    j = text ? JSON.parse(text) : null;
  } catch {
    j = text;
  }
  if (!r.ok) {
    const body = j && typeof j === "object" ? (j as { error?: string; code?: unknown; request_id?: unknown }) : null;
    // The HTTP status rides on the error (P0-2): a 4xx refusal, a 5xx and a
    // lost connection (a fetch rejection, which has none) are three answers,
    // and a manual Cell's lost 202 is only recoverable if they stay apart.
    const error = new Error((body && body.error) || "HTTP " + r.status) as NotebookFetchError;
    error.status = r.status;
    error.code = body && body.code != null ? String(body.code) : "";
    error.requestId = body && body.request_id != null ? String(body.request_id) : "";
    throw error;
  }
  return j && typeof j === "object" ? (j as Record<string, unknown>) : null;
}

/** What `notebookFetch` throws for an HTTP error answer. */
export type NotebookFetchError = Error & { status: number; code: string; requestId: string };

/** Equal JSON-shaped values, a few levels deep; anything deeper counts as changed. */
function sameRecord(a: unknown, b: unknown, depth = 4): boolean {
  if (a === b) return true;
  if (!a || !b || typeof a !== "object" || typeof b !== "object" || depth <= 0) return false;
  if (Array.isArray(a) !== Array.isArray(b)) return false;
  const left = a as Record<string, unknown>;
  const right = b as Record<string, unknown>;
  const keys = Object.keys(left);
  if (keys.length !== Object.keys(right).length) return false;
  return keys.every(
    (key) => Object.prototype.hasOwnProperty.call(right, key) && sameRecord(left[key], right[key], depth - 1),
  );
}

/** app.js:9746-9763 */
export async function loadExecutionLog(id: string): Promise<void> {
  const request = (_executionLoadReq.value = (_executionLoadReq.value || 0) + 1);
  let d: Record<string, unknown> | null = null;
  try {
    d = await notebookFetch(`/frames/${id}/execution-log`);
  } catch {
    d = null;
  }
  if (id !== currentId.value || request !== _executionLoadReq.value) return;
  // A record the server sends back unchanged keeps the object already held,
  // so its projection and memoized view are reused after every reload.
  const held = new Map(asCells(cells.value).map((cell) => [nbCellKey(cell), cell] as const));
  const serverCells = ((d && (d.entries as NotebookCell[])) || []).map((cell) => {
    const next = { ...cell, _artifactBindingsPending: false };
    const known = held.get(nbCellKey(next));
    return known && sameRecord(known, next) ? known : next;
  });
  if (!d) {
    setSaved(
      asCells(cells.value).map((cell) =>
        cell._artifactBindingsPending === false ? cell : { ...cell, _artifactBindingsPending: false },
      ),
    );
  }
  setSaved(mergeNotebookCells(serverCells, asCells(cells.value)));
  const nextKernels = ((d && d.kernels) as string[]) || [];
  kernels.value = nextKernels;
  asCells(cells.value).forEach((cell) => {
    const k = cell.kernel_id || "python";
    if (!nextKernels.includes(k)) nextKernels.push(k);
  });
  kernels.value = nextKernels;
  nbRender();
  if (provMode.value && dockArtifact.value) {
    lineage.value = null;
    _lineageFor.value = null;
    _lineageReq.value = (_lineageReq.value || 0) + 1;
    if (showProvenanceFn) showProvenanceFn(dockArtifact.value);
  }
}

export function notifyLoadArtifacts(id: string): void {
  if (loadArtifactsFn) loadArtifactsFn(id);
}
