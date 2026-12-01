/**
 * The Files panel's cards and how they are arranged.
 *
 * G-111: in project scope every card said "From <session>" on its own line,
 * so a project of ten sessions was one long grid where telling them apart
 * meant reading every card. The project listing is now grouped by session:
 * one collapsible group per session, in the listing's own order (the session
 * with the newest file first), whose heading names the session and says how
 * many files it holds and when the newest was made. The reader's choice to
 * fold a group is kept across repaints; every group starts open.
 *
 * Session scope keeps its single grid. In both, ART-4's process files fold
 * under the results of their group.
 *
 * G-112: beside the grid, a list -- one compact row per file (kind icon,
 * name, description, kind and size, when it was made), no thumbnail read --
 * for when there are too many files to find by picture. Rows keep the cards'
 * `.art` / `data-artifact-id` / `.a-name` identity, so every selector that
 * finds a file finds it in either layout. Cards and rows are focusable and
 * open on Enter or Space, as they do on a click.
 */

import { ago } from "../chrome/dom";
import { bytes, el, icon } from "./api";
import { filesT } from "./copy";
import { artifactKind, isProcessFile } from "./files-index";
import "./files-view.css";
import { tileThumbBig } from "./thumbs";
import type { FilesView } from "./state";
import type { ArtifactRow } from "./types";

/** What a card needs from the panel that owns it. */
export type CardActions = {
  open: (a: ArtifactRow) => void;
  unhide: (a: ArtifactRow) => void;
  sessionName: (frameId: string | null) => string;
};

/** One session's files, in the listing's order. */
export type SessionGroup = { frameId: string; rows: ArtifactRow[]; newest: number | null };

function stamp(a: ArtifactRow): number | null {
  const at = Date.parse(String(a.created_at || ""));
  return Number.isFinite(at) ? at : null;
}

/**
 * The rows grouped by session, groups in order of their first row (the
 * server lists newest first, so the session with the newest file leads).
 */
export function groupBySession(rows: readonly ArtifactRow[]): SessionGroup[] {
  const groups = new Map<string, SessionGroup>();
  for (const row of rows) {
    const frameId = typeof row.root_frame_id === "string" ? row.root_frame_id : "";
    let group = groups.get(frameId);
    if (!group) {
      group = { frameId, rows: [], newest: null };
      groups.set(frameId, group);
    }
    group.rows.push(row);
    const at = stamp(row);
    if (at !== null && (group.newest === null || at > group.newest)) group.newest = at;
  }
  return [...groups.values()];
}

/** "3 files · 2h ago": the group heading's count and time. */
export function sessionGroupMeta(group: SessionGroup): string {
  const n = group.rows.length;
  const count = filesT(n === 1 ? "files.session.one" : "files.session.many", n);
  const when = group.newest === null ? "" : ago(new Date(group.newest).toISOString());
  return when ? `${count} · ${when}` : count;
}

/** One file's card. */
export function artCard(a: ArtifactRow, actions: CardActions): HTMLElement {
  const hidden = (a.priority || 0) < 0;
  const card = el("div", hidden ? "art art-hidden" : "art");
  card.dataset.artifactId = a.id;
  card.appendChild(tileThumbBig(a));
  card.appendChild(el("div", "a-name", ((a.priority || 0) > 0 ? "⭐ " : "") + (a.filename || "artifact")));
  // G-105: one line on what the file holds, when the agent gave one.
  if (typeof a.description === "string" && a.description.trim()) {
    const desc = el("div", "a-desc", a.description.trim());
    desc.title = a.description.trim();
    card.appendChild(desc);
  }
  // ART-12: a kind a person reads ("表格"), not a MIME type that overflows.
  const meta = el("div", "a-meta", filesT("files.filter.kind." + artifactKind(a)) + " · " + bytes(a.size_bytes));
  meta.title = String(a.content_type || "");
  card.appendChild(meta);
  if (hidden) {
    // Hidden used to be one-way: listed again only through "show hidden".
    const row = el("div", "a-hidden");
    row.appendChild(el("span", "a-hidden-badge", filesT("files.hiddenBadge")));
    const unhide = el("button", "outline-btn small", filesT("artifact.unhide"));
    unhide.setAttribute("type", "button");
    unhide.onclick = (event: Event) => {
      event.stopPropagation();
      actions.unhide(a);
    };
    row.appendChild(unhide);
    card.appendChild(row);
  }
  openable(card, a, actions);
  return card;
}

/** A card or row opens on a click, and on Enter or Space once focused. */
function openable(node: HTMLElement, a: ArtifactRow, actions: CardActions): void {
  node.setAttribute("tabindex", "0");
  node.setAttribute("role", "button");
  node.setAttribute("aria-label", String(a.filename || "artifact"));
  node.onclick = () => actions.open(a);
  node.onkeydown = (event: KeyboardEvent) => {
    if (event.target !== node || (event.key !== "Enter" && event.key !== " ")) return;
    event.preventDefault();
    actions.open(a);
  };
}

const KIND_ICON: Record<string, string> = {
  table: "table",
  image: "file",
  report: "file-text",
  code: "type",
  structure: "atom",
  other: "file",
};

/** G-112: one file as a compact list row. */
export function artRow(a: ArtifactRow, actions: CardActions): HTMLElement {
  const hidden = (a.priority || 0) < 0;
  const row = el("div", hidden ? "art art-row art-hidden" : "art art-row");
  row.dataset.artifactId = a.id;
  const kind = artifactKind(a);
  const ic = el("span", "ar-icon");
  ic.innerHTML = icon(KIND_ICON[kind] || "file", 16);
  row.appendChild(ic);
  const main = el("div", "ar-main");
  const name = el("div", "a-name", ((a.priority || 0) > 0 ? "⭐ " : "") + (a.filename || "artifact"));
  name.title = String(a.filename || "");
  main.appendChild(name);
  if (typeof a.description === "string" && a.description.trim()) {
    const desc = el("div", "a-desc", a.description.trim());
    desc.title = a.description.trim();
    main.appendChild(desc);
  }
  row.appendChild(main);
  const meta = el("div", "a-meta", filesT("files.filter.kind." + kind) + " · " + bytes(a.size_bytes));
  meta.title = String(a.content_type || "");
  row.appendChild(meta);
  const when = ago(typeof a.created_at === "string" ? a.created_at : null);
  if (when) row.appendChild(el("div", "ar-when", when));
  if (hidden) {
    const box = el("div", "a-hidden");
    box.appendChild(el("span", "a-hidden-badge", filesT("files.hiddenBadge")));
    const unhide = el("button", "outline-btn small", filesT("artifact.unhide"));
    unhide.setAttribute("type", "button");
    unhide.onclick = (event: Event) => {
      event.stopPropagation();
      actions.unhide(a);
    };
    box.appendChild(unhide);
    row.appendChild(box);
  }
  openable(row, a, actions);
  return row;
}

/** The reader's choice to unfold a group's process files, by group. */
const processOpen = new Map<string, boolean>();
/** The reader's choice to fold a session group, by session. */
const sessionOpen = new Map<string, boolean>();

/** Test seam: forget the reader's fold choices. */
export function resetFilesViewState(): void {
  processOpen.clear();
  sessionOpen.clear();
}

/**
 * `rows` into `host`: results first, then ART-4's process files folded under
 * them (kept open or shut per `foldKey`), as cards or, G-112, as list rows.
 */
export function paintCards(
  host: HTMLElement,
  rows: readonly ArtifactRow[],
  foldKey: string,
  actions: CardActions,
  view: FilesView = "grid",
): void {
  const list = view === "list";
  const make = list ? artRow : artCard;
  const working = rows.filter(isProcessFile);
  const results = working.length ? rows.filter((a) => !isProcessFile(a)) : rows;
  if (results.length) {
    const box = list ? (host.appendChild(el("div", "files-rows")) as HTMLElement) : host;
    for (const a of results) box.appendChild(make(a, actions));
  }
  if (!working.length) return;
  const fold = el("div", list ? "files-rows" : "files-process-grid");
  for (const a of working) fold.appendChild(make(a, actions));
  const group = el("details", "files-process") as HTMLDetailsElement;
  group.open = processOpen.get(foldKey) === true;
  group.ontoggle = () => {
    processOpen.set(foldKey, group.open);
  };
  group.appendChild(el("summary", "files-process-label", filesT("files.process", working.length)));
  group.appendChild(fold);
  host.appendChild(group);
}

/** G-111: the project listing, one collapsible group per session. */
export function paintSessionGroups(
  list: HTMLElement,
  rows: readonly ArtifactRow[],
  actions: CardActions,
  view: FilesView = "grid",
): void {
  for (const group of groupBySession(rows)) {
    const box = el("details", "files-session") as HTMLDetailsElement;
    box.dataset.frameId = group.frameId;
    box.open = sessionOpen.get(group.frameId) ?? true;
    box.ontoggle = () => {
      sessionOpen.set(group.frameId, box.open);
    };
    const head = el("summary", "files-session-head");
    const name = el("span", "files-session-name", actions.sessionName(group.frameId || null));
    name.title = name.textContent || "";
    head.appendChild(name);
    head.appendChild(el("span", "files-session-meta", sessionGroupMeta(group)));
    box.appendChild(head);
    const body = el("div", "files-session-body");
    paintCards(body, group.rows, "session:" + group.frameId, actions, view);
    box.appendChild(body);
    list.appendChild(box);
  }
}
