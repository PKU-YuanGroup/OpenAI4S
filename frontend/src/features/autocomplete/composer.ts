/**
 * Composer autocomplete. Port of app.js:12946-13033, 13125 + the keydown
 * branch at 13403-13411.
 *
 * `@` files (one artifact-index page + this session, version-pinned),
 * `#` sessions, `/` skills (every match ranked by name, description and
 * Chinese keywords, scrolling, with a count or a "no match" line; `/` also
 * opens straight after CJK text). Popup is `#composer-ac`, hung above the
 * composer card so it never covers the line being typed. `ac` is the live
 * controller hung on window so F-11's send() keydown can see `ac.open`.
 * `acPending()` is true while an `@` search is debouncing or in flight;
 * Enter and Tab wait for that page instead of sending a bare `@name`.
 *
 * `@` does not keep a project-wide cache and does not call
 * `GET /projects/{pid}/artifacts`. A page is one filename query, limit 20.
 * A response whose project, session, or update generation no longer matches
 * is discarded. Hidden rows (`priority < 0`) stay out. A user dismiss
 * (Escape, blur, pick) bumps the generation so a late page cannot reopen
 * the popup. An empty paint inside `showFilePopup` does not.
 *
 * "This session's files" are the artifact list accepted for the session on
 * screen (`artifactsFrameId` and its view generation, as the Files grid
 * reads it). Right after a switch the store still holds the previous
 * session's list until the new read lands; those rows are not offered. A
 * switch also closes the popup, so nothing built for the previous session
 * stays on screen, and its late page is dropped.
 */

import "./autocomplete.css";
import { effect, untracked } from "@preact/signals";
import { t } from "../../i18n/runtime";
import { artifacts, artifactsFrameGeneration, artifactsFrameId, dockArtifact } from "../../stores/artifacts";
import { _openGen, currentId, projects, sessions } from "../../stores/session";
import { api, fetchArtifactIndexPage } from "../artifacts/api";
import { filesT } from "../artifacts/copy";
import { effProject } from "../customize/host";
import { $, el, grow } from "../sessions/dom";
import { renderComposerRefChips } from "../sessions/transcript";
import { keyHintRow, pickerKeyHints } from "../chrome/keys";
import type { SessionLike } from "../sessions/paging";
import { otherProjectSessions, sessionPickerItems } from "../sessions/picker";
import { loadSkillsCatalog } from "./catalog";
import { acT } from "./copy";
import { acDetectFrom, type ComposerDetect } from "./detect";
import { rememberMention } from "./mentions";
import {
  arrangeSkillPicker,
  artifactToAcItem,
  bySection,
  mergeArtifactCandidates,
  rankComposerItems,
  rankSkillItems,
  SKILL_AC_ROWS,
  skillToAcItem,
  type AcItem,
  type ArtifactLike,
  type FileSection,
} from "./rank";

export type AcState = {
  open: boolean;
  items: AcItem[];
  idx: number;
  trigger: string;
  start: number;
};

export const ac: AcState = {
  open: false,
  items: [],
  idx: 0,
  trigger: "",
  start: 0,
};

/** Input settles for this long before an `@` index request. `#` and `/` do not wait. */
export const AC_DEBOUNCE_MS = 150;
/** Rows asked of artifact-index. The popup still caps at `AC_LIMIT` (8). */
export const AC_INDEX_LIMIT = 20;
/** Abort an index request that has not settled. A user abort is not a failure hint. */
export const AC_INDEX_TIMEOUT_MS = 8000;

type AcNotice = "loading" | "error" | "recent";

const NOTICE_KEY: Record<AcNotice, string> = {
  loading: "ac.files.searching",
  error: "ac.files.failed",
  recent: "ac.files.recent",
};

type AcToken = {
  pid: string;
  sessionKey: string;
  query: string;
  seq: number;
};

type AcDecision =
  | { kind: "apply"; now: ComposerDetect }
  | { kind: "drop" }
  | { kind: "local" }
  | { kind: "close" };

/**
 * Bumped by every `acUpdate` and by a user dismiss. A load that settles
 * after a newer generation started is dropped.
 */
let acSeq = 0;
let acNotice: AcNotice | null = null;
/** The `/` picker's count or empty-state line, shown under its rows. */
let acFooter: string | null = null;
let acTimer: ReturnType<typeof setTimeout> | null = null;
let acAbort: AbortController | null = null;
let debounceResolve: (() => void) | null = null;
/** Last rows actually applied for this anchor. Keystrokes re-filter these, not a fresh session list. */
let appliedItems: AcItem[] = [];
let appliedPid = "";
let appliedSession = "";
/** Enter/Tab landed while a search was in flight. Completed when that page settles, if the token is still there. */
let acAcceptArmed = false;
/** Token start Enter/Tab armed on; the accept only lands there. */
let acArmedStart = -1;

function projectId(): string {
  return effProject() || "";
}

function sessionKey(): string {
  return currentId.value || "";
}

/** True while an `@` search is waiting out the debounce or the index request. */
export function acPending(): boolean {
  return acTimer !== null || acAbort !== null;
}

function isShownArtifact(row: ArtifactLike | null | undefined): row is ArtifactLike {
  if (!row || !row.filename) return false;
  const priority = (row as { priority?: number | null }).priority;
  return !(typeof priority === "number" && priority < 0);
}

/**
 * The open session's own files: the store's artifact list, only while it is
 * this session's in this view. Until the new read lands after a switch, the
 * store still holds the previous session's list, and this session has no
 * files to offer yet.
 */
function sessionCandidates(): ArtifactLike[] {
  const fid = currentId.value;
  if (!fid || artifactsFrameId.value !== fid || artifactsFrameGeneration.value !== _openGen.value) return [];
  return ((artifacts.value || []) as ArtifactLike[]).filter(isShownArtifact);
}

/** Artifact identity per row: a newer version of the same file is still the highlighted row. */
const itemKey = new WeakMap<AcItem, string>();
/** G-49: a row's own line before a chosen version is named on it. */
const baseSub = new WeakMap<AcItem, string>();

type VersionStep = { version_id: string; ordinal?: number };
/** Each artifact's versions, oldest first, read once per page of the picker. */
const versionLists = new Map<string, Promise<VersionStep[]>>();

function versionsOf(artifactId: string): Promise<VersionStep[]> {
  let pending = versionLists.get(artifactId);
  if (!pending) {
    pending = api(`/artifacts/${encodeURIComponent(artifactId)}/versions`)
      .then((body) => {
        const raw = (body as { versions?: unknown } | null)?.versions;
        const rows = (Array.isArray(raw) ? raw : []).filter(
          (row): row is VersionStep => !!row && typeof (row as VersionStep).version_id === "string",
        );
        return [...rows].sort((a, b) => Number(a.ordinal || 0) - Number(b.ordinal || 0));
      })
      .catch(() => {
        versionLists.delete(artifactId);
        return [];
      });
    versionLists.set(artifactId, pending);
  }
  return pending;
}

/**
 * G-49: ← older, → newer version of the highlighted `@` row. The row keeps
 * its name; its pin (`mention.version_id`) and its line say which version.
 */
export async function stepMentionVersion(item: AcItem, direction: -1 | 1): Promise<boolean> {
  const mention = item.mention;
  if (!mention || !mention.artifact_id) return false;
  const versions = await versionsOf(mention.artifact_id);
  if (!versions.length) return false;
  const at = versions.findIndex((row) => row.version_id === mention.version_id);
  const next = Math.max(0, Math.min(versions.length - 1, (at < 0 ? versions.length - 1 : at) + direction));
  const chosen = versions[next];
  if (!chosen || chosen.version_id === mention.version_id) return false;
  item.mention = { ...mention, version_id: chosen.version_id };
  const base = baseSub.has(item) ? baseSub.get(item) || "" : item.sub;
  baseSub.set(item, base);
  const label = acT("ac.files.version", next + 1, versions.length);
  item.sub = [label, base].filter(Boolean).join(" · ");
  if (ac.open && ac.items[ac.idx] === item) acRender();
  return true;
}

/** G-49: the `@` picker's section headings. */
const SECTION_KEY: Record<FileSection, string> = {
  open: "ac.files.open",
  session: "ac.files.session",
  project: "ac.files.project",
  folder: "ac.files.folder",
};

/** G-49: what an `@` row needs to say where it belongs and where it was made. */
function fileRowContext() {
  const dock = dockArtifact.value as { id?: unknown } | null;
  const own = new Set(
    sessionCandidates()
      .map((row) => String(row.artifact_id || row.id || ""))
      .filter(Boolean),
  );
  const named = (rootFrameId: string): string => {
    const rows = (sessions.value || []) as Array<{ id?: string; frame_id?: string; name?: string; task_summary?: string }>;
    const row = rows.find((item) => (item.id || item.frame_id) === rootFrameId);
    return (row && (row.name || row.task_summary)) || "";
  };
  return {
    openArtifactId: dock && typeof dock.id === "string" ? dock.id : null,
    sessionName: named,
    fromSession: (name: string) => acT("ac.files.fromSession", name),
    inSession: (id: string) => own.has(id),
  };
}

function toItems(rows: ArtifactLike[]): AcItem[] {
  const context = fileRowContext();
  return rows.map((a) => {
    const folderPath = (a as ProjectFolderRow).projectFolderPath;
    if (folderPath) {
      // UP-5: a file in the bound project folder. `@project:<path>` is a
      // reference the agent reads or imports with its project tools; it is
      // not an Artifact, so no version travels with it.
      const item: AcItem = {
        label: folderPath,
        insert: PROJECT_REF_PREFIX + folderPath,
        sub: filesT("ac.projectFolder"),
        section: "folder",
      };
      itemKey.set(item, PROJECT_REF_PREFIX + folderPath);
      return item;
    }
    const item = artifactToAcItem(a, currentId.value, t("ac.fromOtherSession"), context);
    baseSub.set(item, item.sub);
    itemKey.set(item, String(a.artifact_id || a.id || a.filename));
    return item;
  });
}

/** `@project:<path>` names a file in the session's project folder (UP-5). */
export const PROJECT_REF_PREFIX = "project:";
type ProjectFolderRow = ArtifactLike & { projectFolderPath?: string };
type FolderEntry = { name?: string; path?: string; kind?: string };
/** Root listings of project folders, briefly reused across keystrokes. */
const folderListings = new Map<string, { at: number; rows: FolderEntry[] }>();
const FOLDER_LISTING_TTL_MS = 30_000;
/** At most this many project-folder rows join an `@` popup. */
const PROJECT_FOLDER_AC_LIMIT = 5;

function boundFolder(pid: string): boolean {
  const rows = (projects.value as Array<{ id?: string; project_id?: string; folder_path?: string | null }>) || [];
  const row = rows.find((p) => (p.project_id || p.id) === pid);
  return !!(row && row.folder_path);
}

/** Files at the top of the project's bound folder whose path contains `query`. */
export async function projectFolderCandidates(
  pid: string,
  query: string,
  signal?: AbortSignal,
): Promise<ProjectFolderRow[]> {
  if (!pid || !boundFolder(pid)) return [];
  const held = folderListings.get(pid);
  let rows: FolderEntry[] = held ? held.rows : [];
  if (!held || Date.now() - held.at > FOLDER_LISTING_TTL_MS) {
    try {
      const init: RequestInit = {};
      if (signal) init.signal = signal;
      const data = (await api(`/projects/${encodeURIComponent(pid)}/files?path=`, init)) as {
        entries?: FolderEntry[];
      } | null;
      rows = data && Array.isArray(data.entries) ? data.entries : [];
      folderListings.set(pid, { at: Date.now(), rows });
    } catch {
      // The folder may be unlinked or unreadable; the popup keeps its files.
      return [];
    }
  }
  const needle = query.trim().toLowerCase();
  return rows
    .filter((entry) => entry && entry.kind !== "directory" && typeof entry.path === "string")
    .filter((entry) => !needle || String(entry.path).toLowerCase().includes(needle))
    .slice(0, PROJECT_FOLDER_AC_LIMIT)
    .map((entry) => ({
      filename: String(entry.path),
      id: PROJECT_REF_PREFIX + String(entry.path),
      projectFolderPath: String(entry.path),
    }));
}

function clearDebounce(): void {
  if (acTimer !== null) {
    clearTimeout(acTimer);
    acTimer = null;
  }
  if (debounceResolve) {
    const resolve = debounceResolve;
    debounceResolve = null;
    resolve();
  }
}

function abortInFlight(): void {
  const ctrl = acAbort;
  acAbort = null;
  if (ctrl) ctrl.abort();
}

function cancelFileSearch(): void {
  clearDebounce();
  abortInFlight();
}

function forgetApplied(): void {
  appliedItems = [];
  appliedPid = "";
  appliedSession = "";
}

/**
 * A newer keystroke owns the popup: leave it alone.
 * The project or session moved under this same update: do not render the
 * page that was fetched for the old one.
 * The caret left the token this update searched: close.
 */
function decide(token: AcToken): AcDecision {
  if (token.seq !== acSeq) return { kind: "drop" };
  if (token.pid !== projectId() || token.sessionKey !== sessionKey()) return { kind: "local" };
  const now = acDetect();
  if (!now || now.trigger !== "@" || now.query !== token.query) return { kind: "close" };
  return { kind: "apply", now };
}

function sameAnchor(d: { trigger: string; start: number }): boolean {
  return ac.trigger === d.trigger && ac.start === d.start;
}

function canRefine(d: ComposerDetect): boolean {
  return (
    d.trigger === "@" &&
    sameAnchor(d) &&
    appliedPid === projectId() &&
    appliedSession === sessionKey() &&
    appliedItems.length > 0
  );
}

function nextIndex(items: AcItem[], keep: boolean): number {
  if (!keep || items.length === 0) return 0;
  const prev = ac.items[ac.idx];
  if (!prev) return 0;
  const key = itemKey.get(prev) ?? prev.insert;
  return Math.max(0, items.findIndex((item) => (itemKey.get(item) ?? item.insert) === key));
}

function sameItemList(a: AcItem[], b: AcItem[]): boolean {
  if (a.length !== b.length) return false;
  for (let i = 0; i < a.length; i++) {
    const x = a[i]!;
    const y = b[i]!;
    if (x.insert !== y.insert || x.label !== y.label || x.sub !== y.sub) return false;
    if ((x.mention?.version_id || "") !== (y.mention?.version_id || "")) return false;
  }
  return true;
}

function isHintNode(node: Element): boolean {
  return String(node.className).split(/\s+/).includes("ac-hint");
}

function settle(token: AcToken, rows: ArtifactLike[], notice: AcNotice | null): void {
  const decision = decide(token);
  if (decision.kind === "drop") return;
  if (decision.kind === "apply") {
    showFilePopup(rows, decision.now, notice);
    finishArmedAccept();
    return;
  }
  if (decision.kind === "local") {
    const now = acDetect();
    if (!now || now.trigger !== "@") {
      acAcceptArmed = false;
      hidePopup();
    } else {
      showFilePopup(sessionCandidates(), now, null);
      finishArmedAccept();
    }
    return;
  }
  acAcceptArmed = false;
  hidePopup();
}

export function acDetect(): ComposerDetect | null {
  const c = $("#composer") as HTMLTextAreaElement | null;
  if (!c) return null;
  const pos = c.selectionStart;
  const before = (c.value || "").slice(0, pos);
  return acDetectFrom(before, pos);
}

/**
 * One index page for `query` (empty → most recent page, no `q`), merged with
 * this session's visible files. No shared cache: callers that outlive their
 * `{pid, sessionKey, query, seq}` token drop the array.
 */
export async function acProjectFiles(query = "", signal?: AbortSignal): Promise<ArtifactLike[]> {
  const pid = projectId();
  const sessionList = sessionCandidates();
  if (!pid) return sessionList;
  const [page, folderRows] = await Promise.all([
    fetchArtifactIndexPage(pid, {
      q: query,
      limit: AC_INDEX_LIMIT,
      signal,
    }),
    projectFolderCandidates(pid, query, signal),
  ]);
  return [...mergeArtifactCandidates(page.artifacts.filter(isShownArtifact), sessionList), ...folderRows];
}

export function ensureComposerAc(): HTMLElement | null {
  if (typeof document === "undefined") return null;
  let box = document.getElementById("composer-ac");
  if (box) return box;
  box = el("div", "composer-ac hidden");
  box.id = "composer-ac";
  const refs = document.getElementById("composer-refs");
  const hint = document.getElementById("composer-hint");
  const composer = document.getElementById("composer");
  const parent =
    (refs && refs.parentNode) ||
    (hint && hint.parentNode) ||
    (composer && composer.parentNode) ||
    document.body;
  if (refs && refs.parentNode === parent) parent.insertBefore(box, refs.nextSibling);
  else if (hint && hint.parentNode === parent) parent.insertBefore(box, hint);
  else parent.appendChild(box);
  return box;
}

/** Hide the popup without invalidating an in-flight search. */
function hidePopup(): void {
  ac.open = false;
  ac.items = [];
  ac.idx = 0;
  acNotice = null;
  acFooter = null;
  const b = $("#composer-ac");
  if (!b) return;
  b.classList.add("hidden");
  b.innerHTML = "";
}

export function acClose(): void {
  acSeq += 1;
  skillShowAll = false;
  acAcceptArmed = false;
  cancelFileSearch();
  forgetApplied();
  ac.trigger = "";
  ac.start = 0;
  hidePopup();
}

function rememberApplied(items: AcItem[]): void {
  appliedItems = items;
  appliedPid = projectId();
  appliedSession = sessionKey();
}

/**
 * Paint `@` rows. `replaceApplied` stores them as the set later keystrokes
 * re-filter. An empty non-loading paint hides without bumping `acSeq`.
 * Recent-page and failure hints with no rows are not left on screen.
 */
function publishFileItems(
  items: AcItem[],
  d: ComposerDetect,
  notice: AcNotice | null,
  replaceApplied: boolean,
): void {
  if (!items.length && notice !== "loading") {
    if (replaceApplied) forgetApplied();
    hidePopup();
    return;
  }
  const keep = sameAnchor(d);
  const idx = nextIndex(items, keep);
  const rowsSame = keep && ac.idx === idx && sameItemList(ac.items, items);
  acNotice = notice;
  ac.items = items;
  ac.idx = items.length ? idx : 0;
  ac.trigger = d.trigger;
  ac.start = d.start;
  ac.open = items.length > 0;
  if (replaceApplied) rememberApplied(items);
  if (rowsSame) {
    syncHint();
    return;
  }
  acRender();
}

function showFilePopup(rows: ArtifactLike[], d: ComposerDetect, notice: AcNotice | null): void {
  publishFileItems(rankComposerItems(bySection(toItems(rows)), d.query), d, notice, true);
}

function refineApplied(d: ComposerDetect, notice: AcNotice | null): void {
  publishFileItems(rankComposerItems(appliedItems, d.query), d, notice, false);
}

function syncHint(): void {
  const box = ensureComposerAc();
  if (!box) return;
  const kids = Array.from(box.children);
  const hint = kids.find((node) => isHintNode(node)) as HTMLElement | undefined;
  if (!acNotice) {
    hint?.remove();
  } else {
    const text = filesT(NOTICE_KEY[acNotice]);
    if (hint) hint.textContent = text;
    else box.appendChild(el("div", "ac-hint", text));
  }
  box.classList.remove("hidden");
}

function setAttr(node: HTMLElement, name: string, value: string): void {
  if (typeof node.setAttribute === "function") node.setAttribute(name, value);
}

/**
 * Hang the popup above the composer card, whatever its height.
 *
 * A fixed `bottom` assumed a one-line composer with nothing below it, so the
 * popup's last row covered the line being typed into.
 */
function placeAboveComposer(box: HTMLElement): void {
  const composer = document.getElementById("composer");
  const card =
    (composer && typeof composer.closest === "function" && composer.closest(".nb-card")) ||
    composer;
  const host = box.offsetParent;
  if (
    !card ||
    !host ||
    typeof card.getBoundingClientRect !== "function" ||
    typeof host.getBoundingClientRect !== "function"
  ) {
    return;
  }
  const top = card.getBoundingClientRect().top;
  const bottom = host.getBoundingClientRect().bottom - top + 6;
  if (!Number.isFinite(bottom) || bottom <= 0) return;
  box.style.bottom = `${Math.round(bottom)}px`;
  // The room above the card, so a tall list scrolls instead of leaving the screen.
  if (Number.isFinite(top)) box.style.maxHeight = `${Math.round(Math.max(120, Math.min(360, top - 12)))}px`;
}

export function acRender(): void {
  const box = ensureComposerAc();
  if (!box) return;
  box.innerHTML = "";
  const list = el("div", "ac-list");
  setAttr(list, "role", "listbox");
  const rows: HTMLElement[] = [];
  let group: string | undefined;
  let section = "";
  ac.items.forEach((it, i) => {
    // G-41: a heading where the `#` rows change group (this project / other projects).
    if (it.group && it.group !== group) {
      group = it.group;
      const head = el("div", "ac-group", it.group);
      setAttr(head, "role", "presentation");
      list.appendChild(head);
    }
    // G-49: an `@` list in sections, each under its heading.
    if (ac.trigger === "@" && it.section && it.section !== section) {
      section = it.section;
      const head = el("div", "ac-section", acT(SECTION_KEY[it.section]));
      setAttr(head, "role", "presentation");
      list.appendChild(head);
    }
    const row = el(
      "div",
      "ac-item" + (i === ac.idx ? " on" : "") + (it.dimmed ? " ac-dim" : "") + (it.kind === "show-all" ? " ac-more" : ""),
    );
    rows.push(row);
    setAttr(row, "role", "option");
    setAttr(row, "aria-selected", i === ac.idx ? "true" : "false");
    row.appendChild(el("span", "ac-lbl", (it.kind === "show-all" ? "" : ac.trigger) + (it.label || "")));
    if (it.sub) {
      row.appendChild(el("span", "ac-sub", it.sub));
      // The description is cut to one line; the whole of it on hover.
      row.title = it.sub;
    }
    row.onmousedown = (e) => {
      e.preventDefault();
      acPick(i);
    };
    list.appendChild(row);
  });
  box.appendChild(list);
  if (acNotice) box.appendChild(el("div", "ac-hint", filesT(NOTICE_KEY[acNotice])));
  if (acFooter) box.appendChild(el("div", "ac-hint", acFooter));
  if (ac.trigger === "@" && ac.items[ac.idx]?.mention?.artifact_id) {
    box.appendChild(el("div", "ac-keys", acT("ac.files.versionsHint")));
  }
  // G-40: the keys the picker answers to, at its bottom.
  if (ac.items.length) box.appendChild(keyHintRow(pickerKeyHints(), "ac-keys", (tag) => el(tag as "div")));
  box.classList.remove("hidden");
  placeAboveComposer(box);
  // The list is rebuilt each render; keep the highlighted row in view.
  const on = rows[ac.idx];
  if (on && typeof on.scrollIntoView === "function") on.scrollIntoView({ block: "nearest" });
}

export function acPick(i: number): void {
  const it = ac.items[i];
  if (!it) return;
  if (it.kind === "show-all") {
    // G-50: the whole catalog, this time; nothing is inserted.
    skillShowAll = true;
    const now = acDetect();
    if (now && now.trigger === "/") showSkillPopup(lastSkillCatalog, now);
    return;
  }
  if (ac.trigger === "/" && it.kind !== "command") rememberRecentSkill(it.insert);
  const c = $("#composer") as HTMLTextAreaElement | null;
  if (!c) return;
  const val = c.value;
  const pos = c.selectionStart;
  // A `/` picked straight after CJK text gets a space before it: `send()`
  // reads a `/skill` token only at a word boundary.
  const glued = ac.trigger === "/" && ac.start > 0 && !/\s/.test(val.charAt(ac.start - 1));
  const token = (glued ? " " : "") + ac.trigger + it.insert + " ";
  c.value = val.slice(0, ac.start) + token + val.slice(pos);
  // The text says `@name`; the version the row named is kept beside it.
  if (it.mention) rememberMention(it.mention);
  const np = ac.start + token.length;
  c.setSelectionRange(np, np);
  acClose();
  grow();
  renderComposerRefChips();
  c.focus();
}

function finishArmedAccept(): void {
  if (!acAcceptArmed) return;
  acAcceptArmed = false;
  if (!ac.open || ac.items.length === 0) return;
  const now = acDetect();
  if (!now || now.trigger !== "@" || now.start !== acArmedStart) return;
  acPick(ac.idx);
}

function armAccept(): void {
  const d = acDetect();
  acAcceptArmed = !!d && d.trigger === "@";
  acArmedStart = d ? d.start : -1;
}

/** The send button while an `@` search is pending: wait like Enter does. */
export function acHoldSend(): boolean {
  if (!acPending()) return false;
  armAccept();
  return true;
}

/** `AbortSignal.any` is Chrome 116 / Firefox 124 / Safari 17.4; older engines get a child controller. */
function requestSignal(user: AbortSignal, ms: number): { signal: AbortSignal; done: () => void } {
  const any = (AbortSignal as { any?: (signals: AbortSignal[]) => AbortSignal }).any;
  if (typeof any === "function" && typeof AbortSignal.timeout === "function") {
    return { signal: any.call(AbortSignal, [user, AbortSignal.timeout(ms)]), done: () => {} };
  }
  const child = new AbortController();
  const onUser = (): void => child.abort(user.reason);
  if (user.aborted) onUser();
  else user.addEventListener("abort", onUser, { once: true });
  const timer = setTimeout(() => child.abort(new DOMException("timed out", "TimeoutError")), ms);
  return {
    signal: child.signal,
    done: () => {
      clearTimeout(timer);
      user.removeEventListener("abort", onUser);
    },
  };
}

async function runFileSearch(seq: number): Promise<void> {
  if (seq !== acSeq) return;
  const d = acDetect();
  if (!d || d.trigger !== "@") {
    acClose();
    return;
  }
  const token: AcToken = {
    pid: projectId(),
    sessionKey: sessionKey(),
    query: d.query,
    seq,
  };
  if (!token.pid) {
    settle(token, sessionCandidates(), null);
    return;
  }
  if (canRefine(d)) refineApplied(d, "loading");
  else showFilePopup(sessionCandidates(), d, "loading");
  const ctrl = new AbortController();
  const req = requestSignal(ctrl.signal, AC_INDEX_TIMEOUT_MS);
  acAbort = ctrl;
  try {
    const merged = await acProjectFiles(token.query, req.signal);
    settle(token, merged, token.query ? null : "recent");
  } catch {
    if (ctrl.signal.aborted) return;
    settle(token, sessionCandidates(), "error");
  } finally {
    req.done();
    if (acAbort === ctrl) acAbort = null;
  }
}

function scheduleFileSearch(seq: number): Promise<void> {
  const d = acDetect();
  const refine = !!d && d.trigger === "@" && canRefine(d);
  clearDebounce();
  abortInFlight();
  if (!d || d.trigger !== "@" || seq !== acSeq) return Promise.resolve();
  if (refine) refineApplied(d, null);
  else showFilePopup(sessionCandidates(), d, null);
  if (!projectId()) return Promise.resolve();
  return new Promise((resolve) => {
    debounceResolve = resolve;
    acTimer = setTimeout(() => {
      acTimer = null;
      debounceResolve = null;
      void runFileSearch(seq).then(resolve, resolve);
    }, AC_DEBOUNCE_MS);
  });
}

async function finishOther(seq: number, d: ComposerDetect): Promise<void> {
  let items: AcItem[] = [];
  if (d.trigger === "#") {
    // G-41: this project's sessions, then the other projects', with time and state.
    items = sessionPickerItems(
      (sessions.value || []) as SessionLike[],
      await otherProjectSessions(),
      projectId() || null,
    );
  } else if (d.trigger === "/") {
    // A failed read offers nothing this time; the next `/` asks again.
    const sk = await loadSkillsCatalog().catch(() => []);
    items = sk.map(skillToAcItem);
  }
  // The skill list loads asynchronously. Keystrokes in the meantime started
  // newer updates, and the caret may have moved without one.
  if (seq !== acSeq) return;
  const now = acDetect();
  if (!now || now.trigger !== d.trigger) {
    acClose();
    return;
  }
  acNotice = null;
  if (now.trigger === "/") {
    showSkillPopup(items, now);
    return;
  }
  acFooter = null;
  items = rankComposerItems(items, now.query);
  if (!items.length) {
    acClose();
    return;
  }
  const keep = sameAnchor(now);
  ac.open = true;
  ac.idx = nextIndex(items, keep);
  ac.items = items;
  ac.trigger = now.trigger;
  ac.start = now.start;
  acRender();
}

/** G-50: whether the `/` picker shows the whole catalog this time it is open. */
let skillShowAll = false;
/** The catalog the `/` picker last arranged, for "Show all". */
let lastSkillCatalog: AcItem[] = [];

const RECENT_SKILLS_KEY = "openai4s.recentSkills";
const RECENT_SKILLS_MAX = 8;

/** Skills this browser picked recently, newest first (a per-viewer convenience). */
export function recentSkills(): string[] {
  try {
    const raw = JSON.parse(globalThis.localStorage?.getItem(RECENT_SKILLS_KEY) || "[]");
    return Array.isArray(raw) ? raw.filter((name): name is string => typeof name === "string").slice(0, RECENT_SKILLS_MAX) : [];
  } catch {
    return [];
  }
}

export function rememberRecentSkill(name: string): void {
  if (!name) return;
  try {
    const next = [name, ...recentSkills().filter((item) => item !== name)].slice(0, RECENT_SKILLS_MAX);
    globalThis.localStorage?.setItem(RECENT_SKILLS_KEY, JSON.stringify(next));
  } catch {
    /* storage unavailable: the picker still works, without the recent row order */
  }
}

/** G-50: the commands the `/` picker offers beside skills. */
function commandRows(query: string): AcItem[] {
  const q = (query || "").toLowerCase();
  if (!"btw".startsWith(q)) return [];
  return [{ label: "btw", insert: "btw", sub: acT("ac.command.btw"), kind: "command" }];
}

function skillFooter(total: number, matches: number, shown: number, query: string): string {
  if (!query) {
    return shown < total ? acT("ac.skills.allMore", total, shown) : acT("ac.skills.all", total);
  }
  if (shown < matches) return acT("ac.skills.matchesMore", matches, shown);
  return matches === 1 ? acT("ac.skills.one") : acT("ac.skills.matches", matches);
}

/**
 * The `/` picker: every match ranked, the first `SKILL_AC_ROWS` in a
 * scrolling list, and a line saying how many there are -- or that there are
 * none. It used to show eight rows of a 612-skill catalog with no count, and
 * vanish when nothing matched.
 */
function showSkillPopup(catalog: AcItem[], now: ComposerDetect): void {
  if (!catalog.length) {
    // An unread or empty catalog: nothing to say "no match" against.
    acClose();
    return;
  }
  lastSkillCatalog = catalog;
  const ranked = rankSkillItems(catalog, now.query, { byCollection: true });
  if (!ranked.length && now.afterCjk && /^[^\x00-\x7f]/.test(now.query)) {
    // "和/或" is prose, not a skill lookup that failed.
    acClose();
    return;
  }
  // G-50: curated and recent skills first; the rest (and what this machine
  // cannot run, dimmed with the reason) behind "Show all".
  const arranged = arrangeSkillPicker(catalog, now.query, recentSkills(), skillShowAll, (missing) =>
    acT("ac.skills.needs", missing.join(", ")),
  );
  const shown = [...commandRows(now.query), ...arranged.rows.slice(0, SKILL_AC_ROWS)];
  if (arranged.hidden > 0) {
    shown.push({ label: acT("ac.skills.showAll", arranged.hidden), insert: "", sub: "", kind: "show-all" });
  }
  acFooter = ranked.length
    ? skillFooter(catalog.length, ranked.length, Math.min(arranged.rows.length, SKILL_AC_ROWS), now.query)
    : acT("ac.skills.none", now.query);
  const keep = sameAnchor(now);
  ac.open = shown.length > 0;
  ac.idx = nextIndex(shown, keep);
  ac.items = shown;
  ac.trigger = now.trigger;
  ac.start = now.start;
  acRender();
}

export function acUpdate(): Promise<void> {
  acAcceptArmed = false;
  const seq = ++acSeq;
  const d = acDetect();
  if (!d) {
    acClose();
    return Promise.resolve();
  }
  // The skill picker's count line belongs to a `/` token only.
  if (d.trigger !== "/") acFooter = null;
  if (d.trigger !== "@") {
    cancelFileSearch();
    acNotice = null;
    return finishOther(seq, d);
  }
  return scheduleFileSearch(seq);
}

function onComposerKeydown(e: KeyboardEvent): void {
  if (e.isComposing || e.keyCode === 229) return;
  const pending = acPending();
  if (e.key === "Escape" && (ac.open || acNotice || acFooter || pending)) {
    e.preventDefault();
    e.stopImmediatePropagation();
    acClose();
    return;
  }
  // Shift+Enter is a newline, never a send: with no rows showing it stays one.
  if (e.key === "Enter" && e.shiftKey && !ac.open) return;
  if (e.key === "Enter" || e.key === "Tab") {
    if (ac.open || pending) {
      e.preventDefault();
      e.stopImmediatePropagation();
      if (pending) {
        armAccept();
        return;
      }
      if (ac.items.length > 0) acPick(ac.idx);
      return;
    }
    // Send clears the composer without an input event. A notice-only popup
    // (or the picker's "no match" line) would otherwise stay up over the box.
    if (e.key === "Enter" && !e.shiftKey && (acNotice || acFooter)) acClose();
    return;
  }
  if (!ac.open || ac.items.length === 0) return;
  if (e.key === "ArrowDown") {
    e.preventDefault();
    e.stopImmediatePropagation();
    ac.idx = (ac.idx + 1) % ac.items.length;
    acRender();
    return;
  }
  if (e.key === "ArrowUp") {
    e.preventDefault();
    e.stopImmediatePropagation();
    ac.idx = (ac.idx - 1 + ac.items.length) % ac.items.length;
    acRender();
    return;
  }
  // G-49: ← → pick an older or newer version of the highlighted file.
  const item = ac.items[ac.idx];
  if ((e.key === "ArrowLeft" || e.key === "ArrowRight") && ac.trigger === "@" && item?.mention?.artifact_id) {
    e.preventDefault();
    e.stopImmediatePropagation();
    void stepMentionVersion(item, e.key === "ArrowLeft" ? -1 : 1);
  }
}

const boundComposers = new WeakSet<HTMLTextAreaElement>();
let autocompleteWatching = false;
let stopFollowingSession: (() => void) | null = null;

/**
 * A session switch hands the composer that session's draft without an input
 * event (chrome/drafts.ts). The popup on screen, the rows it applied, an
 * armed Enter and a search in flight were built for the session that was
 * shown: close them, so none of its rows is offered in the next session and
 * its late page is dropped.
 */
function followSession(): void {
  if (stopFollowingSession) return;
  let shown = sessionKey();
  stopFollowingSession = effect(() => {
    const next = currentId.value || "";
    if (next === shown) return;
    shown = next;
    untracked(acClose);
  });
}

/** Tests: stop following the session on screen, as before a composer was bound. */
export function _stopFollowingSession(): void {
  if (stopFollowingSession) stopFollowingSession();
  stopFollowingSession = null;
}

function attachComposer(c: HTMLTextAreaElement): void {
  followSession();
  if (boundComposers.has(c)) return;
  boundComposers.add(c);
  ensureComposerAc();
  c.addEventListener("input", () => {
    void acUpdate();
  });
  c.addEventListener("keydown", onComposerKeydown, true);
  c.addEventListener("blur", () => {
    cancelFileSearch();
    acAcceptArmed = false;
    const seq = ++acSeq;
    setTimeout(() => {
      if (seq === acSeq) hidePopup();
    }, 120);
  });
}

export function bindComposerAutocomplete(): void {
  if (typeof document === "undefined") return;
  const tryBind = (): boolean => {
    const c = document.getElementById("composer") as HTMLTextAreaElement | null;
    if (!c) return false;
    attachComposer(c);
    return true;
  };
  if (tryBind()) return;
  if (autocompleteWatching || typeof MutationObserver !== "function") return;
  autocompleteWatching = true;
  const ob = new MutationObserver(() => {
    if (!tryBind()) return;
    autocompleteWatching = false;
    ob.disconnect();
  });
  ob.observe(document.documentElement || document.body, {
    childList: true,
    subtree: true,
  });
}
