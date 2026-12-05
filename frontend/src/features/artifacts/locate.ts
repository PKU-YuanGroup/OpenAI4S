/**
 * G-110: from a file back to where the conversation produced it.
 *
 * The Viewer had no way back: a file opened from the Files panel, a palette
 * hit or a link said nothing about which step wrote it. "Show in
 * conversation" (the Viewer's menu) now scrolls the transcript to the card of
 * the Cell that produced the shown version and flashes it, opening the step
 * group it is folded into; a file a native tool wrote (no Cell) falls back to
 * the answer that links it. A file of another session opens that session
 * first. Clicking a file name in an answer opens the file in the panel, as
 * before, and also locates its producing step (`locateProducer`).
 *
 * The transcript is not this lane's: the card is found through the
 * transcript's own `cellCardOnScreen`, and the step group is opened by
 * pressing its own disclosure button, so nothing here reaches into how the
 * transcript builds or groups its cards.
 */

import { dockArtifact } from "../../stores/artifacts";
import { cells, kernelFilter, liveCells } from "../../stores/notebook";
import { currentId } from "../../stores/session";
import { _messagesFollow } from "../../stores/ui";
import { cellCardOnScreen } from "../messages/cellCard";
import { processHead } from "../messages/turnProcess";
import { API } from "../../base-path";
import { api, callWindow } from "./api";
import { filesT } from "./copy";
import "./locate.css";
import type { ArtifactRow } from "./types";
import { dockClose, presentViewer, setActiveTab } from "./ui";

type VersionStamp = { version_id?: unknown; producing_cell_id?: unknown; is_latest?: unknown };

/** How long the located node stays highlighted. */
export const FLASH_MS = 1600;
/** Frames to wait for a just-opened session's transcript to paint its cards. */
const PAINT_FRAMES = 60;

/** The version a row shows: its pin, else its head. */
export function shownVersionId(a: Pick<ArtifactRow, "version_id" | "latest_version_id" | "_exactVersion">): string | null {
  const id = a._exactVersion ? a.version_id : a.version_id || a.latest_version_id;
  return typeof id === "string" && id ? id : null;
}

/**
 * The Cell that produced `versionId`, read from the artifact's version list;
 * with no version named, the latest one's. Null when the version was written
 * by something other than a Cell (a native tool, an upload) or is unknown.
 */
export function producingCellOf(versions: readonly VersionStamp[], versionId: string | null): string | null {
  const row = versionId
    ? versions.find((v) => v && v.version_id === versionId)
    : versions.find((v) => v && v.is_latest === true);
  const id = row && row.producing_cell_id;
  return typeof id === "string" && id ? id : null;
}

type NotebookEntry = {
  producing_cell_id?: unknown;
  cell_id?: unknown;
  output_artifacts?: Array<{ artifact_id?: unknown; version_id?: unknown }>;
};

/**
 * The producing Cell as the open session's Notebook already knows it: each
 * Cell lists the exact versions it wrote (`output_artifacts`). No read.
 */
export function producerInNotebook(entries: readonly unknown[], a: ArtifactRow): string | null {
  const versionId = shownVersionId(a);
  if (!versionId) return null;
  for (const raw of entries) {
    const cell = (raw && typeof raw === "object" ? raw : {}) as NotebookEntry;
    const rows = Array.isArray(cell.output_artifacts) ? cell.output_artifacts : [];
    if (!rows.some((row) => row && row.version_id === versionId)) continue;
    const id = cell.producing_cell_id || cell.cell_id;
    if (typeof id === "string" && id) return id;
  }
  return null;
}

/**
 * The artifact's producing Cell: what the row or the Notebook already says,
 * else (when `read`) the artifact's version list.
 */
export async function producingCellFor(a: ArtifactRow, read = true): Promise<string | null> {
  const versionId = shownVersionId(a);
  if (typeof a.producing_cell_id === "string" && a.producing_cell_id && (a._exactVersion || !versionId)) {
    return a.producing_cell_id;
  }
  const known = producerInNotebook([...(liveCells.value as unknown[]), ...(cells.value as unknown[])], a);
  if (known || !read) return known;
  try {
    const data = (await api(`/artifacts/${encodeURIComponent(a.id)}/versions`)) as { versions?: VersionStamp[] } | null;
    return producingCellOf(data && Array.isArray(data.versions) ? data.versions : [], versionId);
  } catch {
    return null;
  }
}

type LinkHost = { querySelectorAll: (selector: string) => ArrayLike<Element> };

/**
 * The latest answer link to this artifact in the transcript: its head link
 * (`/api/v1/artifacts/<id>`) or the exact version shown (`…/versions/<vid>`),
 * as the renderer drew it: with the base path in front (G-10).
 */
export function answerLinkFor(host: LinkHost | null, a: ArtifactRow): HTMLElement | null {
  if (!host) return null;
  const head = `${API}/artifacts/${encodeURIComponent(a.id)}`;
  const version = shownVersionId(a);
  const exact = version ? `${API}/artifacts/versions/${encodeURIComponent(version)}` : null;
  const anchors = Array.from(host.querySelectorAll(".md a[href]")) as HTMLElement[];
  for (let i = anchors.length - 1; i >= 0; i -= 1) {
    const href = anchors[i]!.getAttribute("href");
    if (href === head || (exact && href === exact)) return anchors[i]!;
  }
  return null;
}

function hasClass(node: Element | null | undefined, name: string): boolean {
  return !!node && !!node.classList && node.classList.contains(name);
}

/**
 * Make a transcript node visible: press the disclosure of the step group that
 * hides it, open any `<details>` around it, scroll it to the middle and
 * flash it.
 */
export function revealInTranscript(node: HTMLElement): void {
  // R1-UIC-8: a card folded in a finished turn's process ("Worked through …")
  // is opened by pressing that turn's own row first.
  if (hasClass(node, "tp-hidden")) {
    const head = processHead(node.parentElement);
    if (head && head.getAttribute("aria-expanded") !== "true" && typeof head.click === "function") head.click();
  }
  if (hasClass(node, "sg-hidden") && node.id) {
    let head = node.previousElementSibling as HTMLElement | null;
    while (head && !(hasClass(head, "step-group-head") &&
      String(head.getAttribute("aria-controls") || "").split(" ").includes(node.id))) {
      head = head.previousElementSibling as HTMLElement | null;
    }
    if (head && head.getAttribute("aria-expanded") !== "true" && typeof head.click === "function") head.click();
  }
  let parent = node.parentElement;
  while (parent) {
    if (parent.tagName === "DETAILS") (parent as HTMLDetailsElement).open = true;
    parent = parent.parentElement;
  }
  const reduce = typeof window !== "undefined" && typeof window.matchMedia === "function" &&
    window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  // R1-UIC-8: the reader asked for this node, not the end: a transcript that
  // was following would take the view back down as the opened rows grow.
  _messagesFollow.value = false;
  if (typeof node.scrollIntoView === "function") {
    node.scrollIntoView({ behavior: reduce ? "auto" : "smooth", block: "center" });
  }
  node.classList.add("locate-flash");
  setTimeout(() => node.classList.remove("locate-flash"), FLASH_MS);
}

function messages(): LinkHost | null {
  return typeof document === "undefined" ? null : document.getElementById("messages");
}

function nextFrame(): Promise<void> {
  return new Promise((resolve) => {
    if (typeof requestAnimationFrame === "function") requestAnimationFrame(() => resolve());
    else setTimeout(resolve, 16);
  });
}

/** Where a locate request ended. */
export type LocateResult = "cell" | "answer" | "notebook" | "missing";

/** Find the producing card, waiting a few frames for a just-opened transcript. */
async function findCard(cellId: string, frames: number): Promise<HTMLElement | null> {
  for (let i = 0; ; i += 1) {
    const card = cellCardOnScreen(cellId);
    if (card || i >= frames) return card;
    await nextFrame();
  }
}

/**
 * Answer-link clicks: the file is already opening in the panel; scroll the
 * transcript to the step that produced it, as the open session's Notebook
 * records it. Says nothing when that step is not on screen -- the reader is
 * looking at the answer that links it.
 */
export async function locateProducer(a: ArtifactRow): Promise<boolean> {
  // What the page already knows only: a click on a link makes no extra read.
  const cellId = await producingCellFor(a, false);
  if (!cellId) return false;
  const card = cellCardOnScreen(cellId);
  if (!card) return false;
  revealInTranscript(card);
  return true;
}

/**
 * The Viewer menu's "Show in conversation": the producing step, else the
 * answer that links the file; a file of another session opens that session
 * first. A hint says so when neither is in the loaded conversation.
 */
export async function locateInConversation(a: ArtifactRow): Promise<LocateResult> {
  const root = typeof a.root_frame_id === "string" ? a.root_frame_id : "";
  let waitFrames = 0;
  if (root && root !== currentId.value) {
    await Promise.resolve(callWindow("openConversation", root, a.project_id || null));
    if (currentId.value !== root) return "missing";
    // Opening a session repaints the dock; keep this file in the panel.
    const shown = dockArtifact.value as ArtifactRow | null;
    if (!shown || shown.id !== a.id) presentViewer(a);
    waitFrames = PAINT_FRAMES;
  }
  // On a phone the panel covers the conversation; step out of its way.
  if (typeof window !== "undefined" && typeof window.matchMedia === "function" &&
      window.matchMedia("(max-width: 900px)").matches) dockClose();
  const cellId = await producingCellFor(a);
  const card = cellId ? await findCard(cellId, waitFrames) : null;
  if (card) {
    revealInTranscript(card);
    return "cell";
  }
  const link = answerLinkFor(messages(), a);
  if (link) {
    revealInTranscript(link);
    return "answer";
  }
  if (cellId && (await revealInNotebook(cellId))) return "notebook";
  callWindow("hint", filesT("artifact.locate.missing", a.filename || ""));
  return "missing";
}

/**
 * A Cell the conversation never shows -- a manual Notebook cell -- is found
 * in the Notebook instead: the dock switches to it and the Cell flashes, as
 * Provenance's "View the code that produced it" does.
 */
export async function revealInNotebook(cellId: string): Promise<boolean> {
  if (typeof document === "undefined") return false;
  const entries = [...(liveCells.value as unknown[]), ...(cells.value as unknown[])] as NotebookEntry[];
  if (!entries.some((cell) => cell && (cell.producing_cell_id || cell.cell_id) === cellId)) return false;
  kernelFilter.value = null;
  setActiveTab("notebook");
  for (let i = 0; i <= PAINT_FRAMES; i += 1) {
    const root = document.getElementById("dock-notebook");
    const node = Array.from(root?.querySelectorAll<HTMLElement>(".notebook-cell[data-producing-cell]") || [])
      .find((cell) => cell.getAttribute("data-producing-cell") === cellId);
    if (node) {
      let parent = node.parentElement;
      while (parent && parent !== root) {
        if (parent.tagName === "DETAILS") (parent as HTMLDetailsElement).open = true;
        parent = parent.parentElement;
      }
      if (typeof node.scrollIntoView === "function") node.scrollIntoView({ block: "center" });
      node.classList.add("flash");
      setTimeout(() => node.classList.remove("flash"), FLASH_MS);
      return true;
    }
    await nextFrame();
  }
  return false;
}
