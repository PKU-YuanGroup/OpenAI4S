/**
 * G-108: Provenance -> Code offers a standalone reproduction script.
 *
 * The Code tab showed the raw code of the Cell that wrote the file, which
 * leans on whatever earlier Cells left in the kernel. Above it there is now a
 * "Standalone script" card. It reads `GET /artifacts/{id}/reproduction` (no
 * model call): which Cells the script would be built from and any script
 * already generated for this exact version. Only a click on "Generate
 * script" makes the one metered model call (`POST`, with the existing
 * "Generating reproduction code…" line while it runs); the result is cached
 * with the version on the server and shown labelled as generated -- by which
 * model, from which Cells, when, and to be checked before use -- with Copy
 * and Download. The raw Cell code stays below it. With no model configured,
 * or no Python/R Cell behind the version, the button is disabled and says
 * why. Up to 1.0.4 a script could be made from the wrong Cells: one that was
 * is shown with the right ones and the advice to generate it again.
 */

import { agoMs } from "../chrome/dom";
import { copyFailedText, copyText } from "../chrome/clipboard";
import { lineageReviewModel } from "../execution/lineage";
import { backgroundJob } from "../notebook/backgroundJob";
import { nbT } from "../notebook/copy";
import { codeBlock } from "../send/step";
import { _lineageFor, lineage } from "../../stores/notebook";
import { api, ApiError, apiErrorText, callWindow, el, translate } from "./api";
import { artifactMetadataCacheKey, artifactMetadataTarget, artifactMetadataUrl } from "./cache";
import { filesT } from "./copy";
import "./repro-panel.css";
import type { ArtifactRow } from "./types";

export type ReproScript = {
  code: string;
  language: string;
  filename: string;
  model: string;
  generated_at: number | null;
  cell_indices: Array<number | null>;
  input_files: string[];
  truncated: boolean;
};

export type ReproState = {
  available: boolean;
  reason: string | null;
  in_progress: boolean;
  language: string | null;
  cells: Array<{ cell_index: number | null }>;
  input_files: string[];
  truncated: boolean;
  script: ReproScript | null;
  script_outdated: boolean;
};

function strings(value: unknown): string[] {
  return Array.isArray(value) ? value.filter((v): v is string => typeof v === "string") : [];
}

function index(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

function script(raw: unknown): ReproScript | null {
  if (!raw || typeof raw !== "object") return null;
  const s = raw as Record<string, unknown>;
  if (typeof s.code !== "string" || !s.code) return null;
  return {
    code: s.code,
    language: s.language === "r" ? "r" : "python",
    filename: typeof s.filename === "string" && s.filename ? s.filename : "reproduce.py",
    model: typeof s.model === "string" ? s.model : "",
    generated_at: index(s.generated_at),
    cell_indices: Array.isArray(s.cell_indices) ? s.cell_indices.map(index) : [],
    input_files: strings(s.input_files),
    truncated: s.truncated === true,
  };
}

/** The route's answer, re-typed; a malformed one throws, as a failed read. */
export function validateReproState(value: unknown): ReproState {
  if (!value || typeof value !== "object") throw new Error("invalid reproduction payload");
  const v = value as Record<string, unknown>;
  if (typeof v.available !== "boolean" || !Array.isArray(v.cells)) throw new Error("invalid reproduction payload");
  return {
    available: v.available,
    reason: typeof v.reason === "string" ? v.reason : null,
    in_progress: v.in_progress === true,
    language: typeof v.language === "string" ? v.language : null,
    cells: v.cells.map((c) => ({ cell_index: index((c as { cell_index?: unknown } | null)?.cell_index) })),
    input_files: strings(v.input_files),
    truncated: v.truncated === true,
    script: script(v.script),
    script_outdated: v.script_outdated === true,
  };
}

/** Why the button is disabled, or why a generation failed, in the UI language. */
export function reproReasonText(code: string | null | undefined, detail = ""): string {
  switch (code) {
    case "no_model":
    case "reproduction_no_model":
      return filesT("repro.reason.noModel");
    case "no_cell":
    case "unsupported_language":
    case "reproduction_unavailable":
      return filesT("repro.reason.noCell");
    case "history_damaged":
    case "reproduction_history_damaged":
      return filesT("repro.reason.damaged");
    case "reproduction_in_progress":
      return filesT("repro.reason.busy");
    case "reproduction_too_long":
      return filesT("repro.reason.tooLong");
    case "reproduction_empty":
      return filesT("repro.reason.empty");
    case "reproduction_model_error":
      return filesT("repro.reason.modelError", detail);
    default:
      return filesT("repro.reason.failed", detail);
  }
}

/** Last known state per exact version; generations under way, by version. */
const states = new Map<string, ReproState>();
const running = new Set<string>();
const errors = new Map<string, string>();
/** The card each version is painted into now (a repaint replaces it). */
const cards = new Map<string, HTMLElement>();

/** Test seam. */
export function resetReproPanel(): void {
  states.clear();
  running.clear();
  errors.clear();
  cards.clear();
}

function cellList(indices: Array<number | null>): string {
  return indices.map((i) => (i === null ? "?" : String(i))).join(", ");
}

function download(s: ReproScript): void {
  const blob = new Blob([s.code], { type: s.language === "r" ? "text/x-r" : "text/x-python" });
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = s.filename;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 2000);
}

function paint(card: HTMLElement, key: string, a: ArtifactRow): void {
  card.innerHTML = "";
  const state = states.get(key);
  const head = el("div", "repro-head");
  head.appendChild(el("span", "prov-h", filesT("repro.title")));
  if (state?.script) head.appendChild(el("span", "repro-badge", filesT("repro.generated")));
  card.appendChild(head);
  if (!state) {
    card.appendChild(el("div", "repro-note", translate("common.loading")));
    return;
  }
  if (state.reason === READ_FAILED) {
    const box = el("div", "repro-note repro-error", errors.get(key) || filesT("repro.readFailed", ""));
    box.setAttribute("role", "alert");
    card.appendChild(box);
    const retry = el("button", "outline-btn small", filesT("repro.retry")) as HTMLButtonElement;
    retry.setAttribute("type", "button");
    retry.onclick = () => retryRead(key, a);
    card.appendChild(retry);
    return;
  }
  const busy = running.has(key) || state.in_progress;
  const s = state.script;
  const needed = cellList(state.cells.map((c) => c.cell_index));
  if (s) {
    const when = s.generated_at ? agoMs(s.generated_at) : "";
    card.appendChild(
      el("div", "repro-note", filesT("repro.label", s.model || filesT("repro.unknownModel"), cellList(s.cell_indices), when)),
    );
    if (state.script_outdated) card.appendChild(el("div", "repro-note repro-error", filesT("repro.outdated", needed)));
    card.appendChild(el("div", "repro-note repro-warn", filesT("repro.check")));
    if (s.truncated) card.appendChild(el("div", "repro-note", filesT("repro.truncated")));
    card.appendChild(codeBlock(s.code, { lang: s.language, langLabel: s.filename }));
  } else {
    const n = state.cells.length;
    card.appendChild(
      el("div", "repro-note", n ? filesT("repro.offer", n, needed) : filesT("repro.offerNone")),
    );
    card.appendChild(el("div", "repro-note", filesT("repro.privacy")));
  }
  const acts = el("div", "repro-acts");
  const go = el("button", s && !state.script_outdated ? "outline-btn small" : "solid-btn small", busy ? translate("prov.code.generating") : filesT(s ? "repro.regenerate" : "repro.generate")) as HTMLButtonElement;
  go.setAttribute("type", "button");
  go.dataset.action = "generate-reproduction";
  go.disabled = busy || !state.available;
  go.onclick = () => void generate(a, key);
  acts.appendChild(go);
  if (s) {
    const copy = el("button", "outline-btn small", filesT("repro.copy")) as HTMLButtonElement;
    copy.setAttribute("type", "button");
    copy.onclick = () => {
      void copyText(s.code).then((ok) => {
        if (ok) copy.textContent = filesT("repro.copied");
        else callWindow("hint", copyFailedText(), true);
      });
    };
    acts.appendChild(copy);
    const dl = el("button", "outline-btn small", filesT("repro.download")) as HTMLButtonElement;
    dl.setAttribute("type", "button");
    dl.onclick = () => download(s);
    acts.appendChild(dl);
  }
  card.appendChild(acts);
  if (busy) {
    const status = el("div", "repro-note", translate("prov.code.generating"));
    status.setAttribute("role", "status");
    card.appendChild(status);
  } else if (!state.available) {
    card.appendChild(el("div", "repro-note repro-reason", reproReasonText(state.reason)));
  }
  const failed = errors.get(key);
  if (failed && !busy) {
    const box = el("div", "repro-note repro-error", failed);
    box.setAttribute("role", "alert");
    card.appendChild(box);
  }
}

function repaint(key: string, a: ArtifactRow): void {
  const card = cards.get(key);
  if (card && card.isConnected !== false) paint(card, key, a);
}

async function generate(a: ArtifactRow, key: string): Promise<void> {
  if (running.has(key)) return;
  running.add(key);
  errors.delete(key);
  repaint(key, a);
  try {
    const target = artifactMetadataTarget(a);
    const next = validateReproState(await api(artifactMetadataUrl(target, "reproduction"), { method: "POST" }));
    states.set(key, next);
  } catch (error) {
    const code = error instanceof ApiError ? error.code : "";
    errors.set(key, reproReasonText(code, apiErrorText(error)));
  } finally {
    running.delete(key);
    repaint(key, a);
  }
}

/**
 * R1-UIB-21: the heading above the code the Code tab shows. It named "the
 * cell that produced this version" above a background job's script (a job
 * is no Cell) and above the Cell that only called `host.delegate(...)` for a
 * file a sub-agent wrote. The Origin card (R1-UIA-17/19) tells those apart
 * from the same lineage read, and so does this heading now: the job by its
 * marker on the Notebook row, the sub-agent by the producer's
 * `frame_kind: "delegate"`. An ordinary Cell keeps its heading.
 */
function rawLabel(a: ArtifactRow): string {
  const lin = _lineageFor.value === artifactMetadataCacheKey(a) ? lineage.value : null;
  const model = lin ? lineageReviewModel(lin) : null;
  const cell = model?.cell;
  const producer = model?.producer;
  if (cell) {
    const job = backgroundJob({
      kernel_id: cell.kernel_id,
      producing_cell_id: producer?.producing_cell_id,
      status: cell.exit_status || cell.status,
    });
    if (job) return filesT("repro.rawLabel.job", job.id, nbT("nb.cell.backgroundJob." + job.state));
    if (producer?.frame_kind === "delegate" && producer.frame_id)
      return filesT("repro.rawLabel.delegated", cell.cell_index != null ? cell.cell_index : "?");
  }
  return filesT("repro.rawLabel");
}

/**
 * Put the card at the top of the Code tab's body, label the raw Cell code
 * below it, and fill the card from the version's reproduction state.
 */
export function mountReproduction(body: HTMLElement, a: ArtifactRow): HTMLElement {
  const key = artifactMetadataCacheKey(artifactMetadataTarget(a));
  const card = el("section", "prov-card repro-card");
  card.setAttribute("aria-label", filesT("repro.title"));
  const raw = el("div", "repro-raw-label", rawLabel(a));
  body.insertBefore(raw, body.firstChild);
  body.insertBefore(card, raw);
  cards.set(key, card);
  paint(card, key, a);
  // A version waiting for a model asks again on every visit: the reader may
  // have added one in Settings since.
  const known = states.get(key);
  if (!known || (known.reason === "no_model" && !running.has(key))) void load(key, a);
  return card;
}

/** Read the version's state (no model call). A failed read offers Retry. */
async function load(key: string, a: ArtifactRow): Promise<void> {
  try {
    const state = validateReproState(await api(artifactMetadataUrl(artifactMetadataTarget(a), "reproduction")));
    states.set(key, state);
    errors.delete(key);
  } catch (error) {
    states.set(key, { ...UNREAD, reason: READ_FAILED });
    errors.set(key, filesT("repro.readFailed", apiErrorText(error)));
  }
  repaint(key, a);
}

const READ_FAILED = "read_failed";
const UNREAD: ReproState = {
  available: false, reason: null, in_progress: false, language: null,
  cells: [], input_files: [], truncated: false, script: null, script_outdated: false,
};

/** Forget a failed read and ask again. */
function retryRead(key: string, a: ArtifactRow): void {
  states.delete(key);
  errors.delete(key);
  repaint(key, a);
  void load(key, a);
}
