import {
  dockArtifact,
  filesScope,
} from "../../stores/artifacts";
import { currentId, projects, sessions } from "../../stores/session";
import { activeTab, dock, openTabs, provMode } from "../../stores/ui";
import { api, apiErrorText, callWindow, el, icon, translate } from "./api";
import { artifactTabKey, newerVersionThan } from "./cache";
import { countText, filesT } from "./copy";
import { FOLD_FIRST, FOLD_PAGE } from "./fold";
import {
  parseArtifactDeepLink,
  rememberViewerVersion,
  resolveArtifactVersion,
  versionResolveMessage,
} from "./deeplink";
import { labTabLabel, mountLab } from "../lab";
import { computeTabLabel, mountCompute } from "../compute";
import { fitDockForArtifact } from "../chrome/resizer";
import { browseFiles, currentFilesFilter, filesGridArtifacts, filesGridPending, filesListingIsCurrent, filesPanelCounted, filesReadFailed, sessionStripFiles, visibleArtifacts } from "./files-index";
import { paintCards, paintSessionGroups, type CardActions } from "./files-view";
import { loadArtifacts, loadProjectArtifacts } from "./load";
import { answerVersionNote, filesIndexError, filesIndexItems, filesView, viewerVersionState } from "./state";
import { abortPreviewReads } from "./api";
import { pruneThumbReads, tileThumb } from "./thumbs";
import { bindFileTab, setTabStripRepaint } from "./tab-order";
import type { ArtifactDeepLink, ArtifactRow, VersionResolve } from "./types";

export function addOpenTab(a: ArtifactRow): void {
  const tabs = (openTabs.value as ArtifactRow[]) || [];
  const existing = tabs.find((x) => x && artifactTabKey(x) === artifactTabKey(a));
  if (!existing) openTabs.value = [...tabs, a];
  else {
    // A bare deep link can precede a real listing row for the same exact tab.
    // Enrich stable ownership without importing another head's producer/data.
    if (a.root_frame_id != null) existing.root_frame_id = a.root_frame_id;
    if (a.project_id != null) existing.project_id = a.project_id;
  }
}

export function closeTab(id: string): void {
  const tabs = ((openTabs.value as ArtifactRow[]) || []).filter((x) => x && artifactTabKey(x) !== id);
  openTabs.value = tabs;
  if (activeTab.value === id) {
    const last = tabs[tabs.length - 1];
    if (last) {
      dockArtifact.value = last;
      provMode.value = false;
      setActiveTab(artifactTabKey(last));
    } else setActiveTab("notebook");
  } else renderDockTabs(); // app.js:2756: a background tab must still leave the bar
}

function artIcon(a: ArtifactRow): string {
  const nm = String(a.filename || "").toLowerCase();
  const ct = String(a.content_type || "");
  if (ct.startsWith("image/") || /\.(png|jpe?g|gif|webp|svg)$/i.test(nm)) return "file";
  if (/\.(pdb|cif|mol|mol2|sdf|xyz)$/i.test(nm)) return "atom";
  if (/csv|json|tsv/.test(ct) || /\.(csv|json|tsv)$/i.test(nm)) return "table";
  return "file";
}

/**
 * VIEW-3: a pinned tab read "pca.png · v-7331c85411a5". It says which kind of
 * version it shows -- pinned, or an earlier one once the file has moved on --
 * and keeps the id for the tooltip.
 *
 * H-95: the title then read "probe_out/… · Pinned version", cut off before
 * the file's own name. The label is the file name alone; the path, the kind
 * of version and its id are the tooltip, and `version` says which small icon
 * marks the tab (a pin, or a clock for an earlier version).
 */
export function dockTabLabel(a: ArtifactRow): {
  label: string;
  title: string;
  version: "pinned" | "older" | null;
} {
  const path = String(a.filename || "artifact");
  const label = path.split(/[\\/]/).filter(Boolean).pop() || path;
  if (!a._exactVersion) return { label, title: path, version: null };
  const older = !!newerVersionThan(a);
  const kind = filesT(older ? "viewer.tab.older" : "viewer.version.pinned");
  return {
    label,
    title: filesT("viewer.tab.versionTip", path + " · " + kind, String(a.version_id || "")),
    version: older ? "older" : "pinned",
  };
}

/**
 * R1-UIB-15: what tells apart open tabs whose files share a name. H-95 put
 * the path in the tooltip only, so `run_a/results.csv` and
 * `run_b/results.csv` were two tabs reading "results.csv". For each tab
 * whose file name another open tab also has (at a different path), this is
 * the shortest end of its folder path no other such tab shares ("run_a",
 * "x/same"), as editors show it; "" for every other tab, and for a file at
 * the top, whose name alone then reads as the top one.
 */
export function dockTabHints(tabs: readonly ArtifactRow[]): string[] {
  const parts = tabs.map((a) => String(a.filename || "artifact").split(/[\\/]/).filter(Boolean));
  const base = (i: number) => (parts[i] as string[])[(parts[i] as string[]).length - 1] || "";
  const dirs = (i: number) => (parts[i] as string[]).slice(0, -1);
  return tabs.map((_a, i) => {
    const mine = dirs(i);
    const others = new Set<string>();
    parts.forEach((_p, j) => {
      const theirs = dirs(j);
      if (base(j) === base(i) && theirs.join("/") !== mine.join("/")) others.add(theirs.join("/"));
    });
    if (!others.size || !mine.length) return "";
    const theirs = [...others].map((path) => (path ? path.split("/") : []));
    for (let k = 1; k <= mine.length; k++) {
      const end = mine.slice(-k).join("/");
      if (theirs.every((other) => other.slice(-k).join("/") !== end)) return end;
    }
    return mine.join("/");
  });
}

/**
 * A pane another feature adds to the dock (G-62: the plan's document tab).
 * `tab` builds its tab button, or returns null while there is nothing to
 * show; `render` paints `#dock-<id>` when the tab is selected. Registered
 * from the feature, so this module imports none of them.
 */
export type DockPane = { id: string; tab: () => HTMLElement | null; render: () => void };

const extraPanes: DockPane[] = [];

export function registerDockPane(pane: DockPane): void {
  if (!extraPanes.some((known) => known.id === pane.id)) extraPanes.push(pane);
}

function tabBtn(kind: "div" | "button", iconName: string, label: string): HTMLElement {
  const node = el(kind, "dock-tab");
  const ic = el("span", "ic");
  ic.innerHTML = icon(iconName, 14);
  node.appendChild(ic);
  node.appendChild(el("span", "t-name", label));
  return node;
}

export function renderDockTabs(): void {
  if (typeof document === "undefined") return;
  const bar = document.getElementById("dock-tabs");
  if (!bar) return;
  bar.innerHTML = "";
  // The fixed tabs (Notebook, Timeline, Files) keep their place at the left;
  // file tabs follow them. Every opened file used to be put in front, so two
  // of them pushed Timeline and Files out of view.
  const fileTabs: HTMLElement[] = [];
  const opened = (openTabs.value as ArtifactRow[]) || [];
  const hints = dockTabHints(opened);
  opened.forEach((a, index) => {
    const named = dockTabLabel(a);
    const tab = tabBtn("div", artIcon(a), named.label);
    tab.title = named.title + "\n" + filesT("tab.reorder.hint");
    // R1-UIB-15: a folder hint after the name, only where two names collide.
    if (hints[index]) {
      tab.appendChild(el("span", "t-dir", hints[index]));
      tab.setAttribute("aria-label", named.label + " — " + hints[index]);
    }
    if (named.version) {
      // H-95: which version the tab holds is a small icon, worded in the tooltip.
      const mark = el("span", "t-ver t-ver-" + named.version);
      mark.innerHTML = icon(named.version === "older" ? "clock" : "pin", 12);
      mark.title = filesT(named.version === "older" ? "viewer.tab.older" : "viewer.version.pinned");
      tab.appendChild(mark);
    }
    if (activeTab.value === artifactTabKey(a)) tab.classList.add("active");
    const close = el("span", "t-close");
    close.innerHTML = icon("x", 14);
    close.title = translate("common.close");
    close.onclick = (event) => {
      event.stopPropagation();
      closeTab(artifactTabKey(a));
    };
    tab.appendChild(close);
    const open = () => {
      dockArtifact.value = a;
      provMode.value = false;
      setActiveTab(artifactTabKey(a));
    };
    tab.onclick = open;
    // G-113: focusable, opens on Enter/Space, reorders by drag or Ctrl+Shift+←/→.
    bindFileTab(tab, a, open);
    fileTabs.push(tab);
  });
  const notebook = tabBtn("button", "notebook", "Notebook");
  if (activeTab.value === "notebook") notebook.classList.add("active");
  notebook.onclick = () => setActiveTab("notebook");
  bar.appendChild(notebook);
  // The OpenMHS Lab sits beside the Notebook: devices, live receipts, results, evidence.
  const lab = tabBtn("button", "server", labTabLabel());
  if (lab.dataset) lab.dataset.dockTab = "lab";
  if (activeTab.value === "lab") lab.classList.add("active");
  lab.onclick = () => setActiveTab("lab");
  bar.appendChild(lab);
  const timeline = tabBtn("button", "clock", translate("dock.tab.timeline"));
  if (activeTab.value === "timeline") timeline.classList.add("active");
  timeline.onclick = () => setActiveTab("timeline");
  bar.appendChild(timeline);
  for (const pane of extraPanes) {
    const tab = pane.tab();
    if (!tab) continue;
    if (activeTab.value === pane.id) tab.classList.add("active");
    tab.onclick = () => setActiveTab(pane.id);
    bar.appendChild(tab);
  }
  // G-72: the kernel monitor joins the strip once it has been opened (from
  // the sidebar summary or Settings → Compute), as Files does.
  if (activeTab.value === "compute") computeTabShown = true;
  if (computeTabShown) {
    const compute = tabBtn("button", "grid", computeTabLabel());
    if (compute.dataset) compute.dataset.dockTab = "compute";
    if (activeTab.value === "compute") compute.classList.add("active");
    compute.onclick = () => setActiveTab("compute");
    bar.appendChild(compute);
  }
  // ART-15: Files stays a tab once the dock has shown it, so opening a file
  // from the list no longer makes the way back disappear.
  if (activeTab.value === "files") filesTabShown = true;
  if (filesTabShown) {
    const files = tabBtn("button", "files", translate("dock.tab.files"));
    if (activeTab.value === "files") files.classList.add("active");
    files.onclick = () => setActiveTab("files");
    bar.appendChild(files);
  }
  fileTabs.forEach((tab) => bar.appendChild(tab));
  // Many open files overflow the strip; the active tab is scrolled into view
  // instead of being pushed off the right edge (ART-15).
  const active = typeof bar.querySelector === "function" ? bar.querySelector(".dock-tab.active") : null;
  if (active && typeof (active as HTMLElement).scrollIntoView === "function") {
    (active as HTMLElement).scrollIntoView({ block: "nearest", inline: "nearest" });
  }
}

setTabStripRepaint(() => renderDockTabs());

/** The Files tab joins the strip the first time the Files pane is shown. */
let filesTabShown = false;
/** Likewise the Compute tab (G-72). */
let computeTabShown = false;

export function showDockPane(pane: string): void {
  if (typeof document === "undefined") return;
  ["viewer", "notebook", "lab", "timeline", "files", "compute", ...extraPanes.map((x) => x.id)].forEach((p) => {
    const n = document.getElementById("dock-" + p);
    if (n) n.classList.toggle("hidden", p !== pane);
  });
  // Leaving Files drops every tile read no mounted card still uses; leaving the
  // Viewer aborts the preview read that was only for it.
  if (pane !== "files") pruneThumbReads();
  if (pane !== "viewer") abortPreviewReads(viewerEl());
}

function dockEl(): HTMLElement | null {
  if (typeof document === "undefined") return null;
  return document.getElementById("rightdock");
}

function viewerEl(): HTMLElement | null {
  if (typeof document === "undefined") return null;
  return document.getElementById("dock-viewer");
}

export function dockOpen(): void {
  const d = dock.value as { open: boolean; tab: string };
  dock.value = { ...d, open: true, tab: d.tab };
  dockEl()?.classList.remove("collapsed");
}

export function dockClose(): void {
  // Closing the dock leaves both preview kinds: cancel the artifact read (and
  // release its blob URLs, a notebook's images included) and the tile reads no
  // card shows any more.
  abortPreviewReads(viewerEl());
  pruneThumbReads();
  const d = dock.value as { open: boolean; tab: string };
  dock.value = { ...d, open: false, tab: d.tab };
  dockEl()?.classList.add("collapsed");
}

export function dockToggle(): void {
  const d = dock.value as { open: boolean; tab: string };
  if (d.open) dockClose();
  else setActiveTab(activeTab.value || "notebook");
}

export function setActiveTab(tab: string, selectArtifact = true): void {
  viewerRequest += 1;
  activeTab.value = tab;
  const selected = (openTabs.value as ArtifactRow[]).find((row) => artifactTabKey(row) === tab);
  if (selected && selectArtifact) {
    dockArtifact.value = selected;
    rememberViewerVersion(viewerVersionFor(selected));
  }
  dockOpen();
  renderDockTabs();
  const extra = extraPanes.find((known) => known.id === tab);
  const pane = extra
    ? extra.id
    : tab === "notebook"
      ? "notebook"
      : tab === "lab"
        ? "lab"
        : tab === "timeline"
          ? "timeline"
          : tab === "files"
            ? "files"
            : tab === "compute"
              ? "compute"
              : "viewer";
  if (pane !== "viewer") abortPreviewReads(viewerEl());
  showDockPane(pane);
  if (extra) extra.render();
  else if (tab === "notebook") callWindow("renderNotebook");
  else if (tab === "lab") mountLab();
  else if (tab === "compute") mountCompute();
  else if (tab === "timeline") {
    callWindow("loadWorkbenchState", currentId.value);
    callWindow("renderActionTimeline");
  } else if (tab === "files") {
    void (async () => {
      if (filesScope.value === "project") await loadProjectArtifacts();
      else if (currentId.value) await loadArtifacts(currentId.value);
      else await browseFiles({ reset: true });
      renderFilesGrid();
    })();
  } else renderViewer();
}

export function sessionNameFor(frameId: string | null | undefined): string {
  const list = (sessions.value as Array<{ id?: string; name?: string; task_summary?: string }>) || [];
  const f = list.find((s) => s.id === frameId);
  return (f && (f.name || f.task_summary)) || translate("conv.title.default");
}

/** ART-9: strips the reader opened, by `session:kind`; collapsed is the default. */
const stripOpen = new Map<string, boolean>();

/**
 * G2 / SCI-02: the example session exists to show what a run delivers, and
 * its deliverables sat in a collapsed one-line strip. Its files strip opens
 * by default; the reader's own choice still wins, and every other session
 * keeps ART-9's collapsed default.
 */
function isExampleSession(frameId: string | null): boolean {
  if (!frameId) return false;
  const frame = ((sessions.value as Array<{ id?: string; project_id?: string | null }>) || []).find(
    (s) => s.id === frameId,
  );
  const pid = frame && frame.project_id;
  if (!pid) return false;
  const list = (projects.value as Array<{ id?: string; project_id?: string; is_example?: boolean }>) || [];
  return list.some((p) => (p.id === pid || p.project_id === pid) && p.is_example === true);
}

export function renderConversationArtifacts(): void {
  if (typeof document === "undefined") return;
  document.querySelectorAll(".generated, .uploaded").forEach((n) => n.remove());
  // Repaint: reads whose tiles were just removed have no attached consumer.
  pruneThumbReads();
  const arts = visibleArtifacts();
  const generated = sessionStripFiles();
  if (!arts.length && !generated.working.length) return;
  const mkTile = (a: ArtifactRow) => {
    const tile = el("div", "tile");
    tile.appendChild(tileThumb(a));
    const fn = el("div", "tfn", a.filename || "artifact");
    if ((a.priority || 0) > 0) fn.textContent = "⭐ " + fn.textContent;
    tile.appendChild(fn);
    // Strip rows are `_artifact_json` heads whose `version_id` is the current
    // latest; like the Files grid they must open the latest tab, not pin the
    // head-at-click (which the cache would then refuse to advance).
    tile.onclick = () => presentViewer(a);
    return tile;
  };
  const CAP = 6;
  // H-26: the results come first in their order (starred, cited, figures and
  // reports); `working` (process files) folds behind its own "Working files
  // · N" tile. H-27: the heading counts both. R1-UIB-13: past FOLD_FIRST
  // results (never a starred or cited one) the rest fold behind "+N more",
  // which adds FOLD_PAGE tiles in place per click.
  const fold = (tiles: HTMLElement, rows: ArtifactRow[], first: number, slack: number, cls: string, label: (left: number, opened: boolean) => string, title?: string) => {
    if (!rows.length) return;
    let next = 0;
    const more = el("div", cls);
    if (title) more.title = title;
    const count = el("div", "tile-more-n");
    more.appendChild(count);
    tiles.appendChild(more);
    const page = (size: number) => {
      const end = rows.length - next - size <= slack ? rows.length : next + size;
      rows.slice(next, end).forEach((a) => tiles.insertBefore(mkTile(a), more));
      next = end;
      if (next >= rows.length) more.remove();
      else count.textContent = label(rows.length - next, next > 0);
    };
    more.onclick = () => page(FOLD_PAGE);
    page(first);
  };
  const section = (cls: string, label: string, list: ArtifactRow[], title?: string, working: ArtifactRow[] = []) => {
    if (!list.length && !working.length) return;
    // ART-9: the strips sat at the end of the conversation as two rows of
    // cards, ~60% of a 1024x768 viewport, pushing the running cell and the
    // latest narration out of view. They are one collapsed line now; the
    // reader's choice to open one is kept for the session across repaints,
    // and tiles (and their thumbnail reads) are built only once opened.
    const g = el("details", cls) as HTMLDetailsElement;
    const key = `${currentId.value || ""}:${cls}`;
    const heading = el("summary", "gen-label", `${label} · ${list.length + working.length}`);
    if (title) heading.title = title;
    g.appendChild(heading);
    const tiles = el("div", "gen-tiles");
    let built = false;
    const build = () => {
      if (built) return;
      built = true;
      const moreText = (left: number) => translate("gen.more", countText(left));
      if (cls === "generated") {
        // `list` is ordered starred, then cited, first: that prefix is never folded.
        const pinned = list.filter((a) => (a.priority || 0) > 0 || a.cited === true).length;
        fold(tiles, list, Math.max(FOLD_FIRST, pinned), 1, "tile tile-more", moreText);
        fold(
          tiles,
          working,
          0,
          0,
          "tile tile-more tile-working",
          (left, opened) => (opened ? moreText(left) : filesT("art.session.working", countText(left))),
          filesT("art.session.working.title"),
        );
      } else {
        fold(tiles, list, CAP - 1, 1, "tile tile-more", moreText);
      }
    };
    g.ontoggle = () => {
      stripOpen.set(key, !!g.open);
      if (g.open) build();
    };
    if (stripOpen.get(key) ?? (cls === "generated" && isExampleSession(currentId.value))) {
      g.open = true;
      build();
    }
    g.appendChild(tiles);
    const host = document.getElementById("messages");
    if (!host) return;
    // One rule for both strips: last in the transcript (`messages/dom.ts`
    // `keepStripsLast` holds them there while a turn adds rows). They list
    // the session's files, so they belong to no single turn.
    host.appendChild(g);
  };
  // UP-5: the person's own files -- uploads and project-folder imports -- are
  // inputs; only what the agent produced is "generated". CHAT-6: both labels
  // say "this session": a bare "GENERATED · 3" under a failed follow-up read
  // as if that turn had produced three files.
  section("uploaded", filesT("art.session.inputs"), arts.filter((a) => a.is_user_upload), filesT("art.inputs.title"));
  section(
    "generated",
    filesT("art.session.files"),
    generated.shown,
    filesT("art.session.files.title"),
    generated.working,
  );
  callWindow("down");
}

function paintVersionBanner(list: HTMLElement): void {
  const state = viewerVersionState.value;
  if (!state) return;
  const msg = versionResolveMessage(state);
  if (!msg) return;
  const note = el("div", "files-version-error", msg);
  list.appendChild(note);
}

/** A failed session read says so and offers Retry; it is never "no files". */
function paintReadError(list: HTMLElement, confirmed: boolean): void {
  const note = el("div", "files-version-error files-read-error", filesT(confirmed ? "files.read.stale" : "files.read.failed"));
  note.setAttribute("role", "alert");
  const retry = el("button", "outline-btn small", translate("common.retry"));
  retry.onclick = () => {
    if (currentId.value) void loadArtifacts(currentId.value);
  };
  note.appendChild(retry);
  list.appendChild(note);
}

export function renderFilesGrid(): void {
  if (typeof document === "undefined") return;
  paintFilesGrid();
}

/** What the Files cards do, and the name a session group shows. */
const cardActions: CardActions = {
  open: (a) => presentViewer(a),
  unhide: (a) => void unhideArtifact(a),
  sessionName: (frameId) => sessionNameFor(frameId),
};

function paintFilesGrid(): void {
  const list = document.getElementById("results-list");
  const count = document.getElementById("results-count");
  if (!list) return;
  const arts = filesGridArtifacts();
  const readFailed = filesReadFailed();
  // No cards yet is not zero files while the read that decides it is pending.
  const pending = !arts.length && !readFailed && filesGridPending();
  list.innerHTML = "";
  // The previous grid's cards are detached now: drop the tile reads no other
  // view still shows before painting their replacements.
  pruneThumbReads();
  if (count) {
    // H-27: every listed file, working files included; the parts are the tooltip.
    // R1-UIB-5: in a session, every matching file, not only the cards shown so far.
    // R1-UIB-12: in a project, every file the index says matches.
    const counted = filesPanelCounted();
    count.textContent = pending ? "…" : String(counted.total);
    count.title = pending || !arts.length ? "" : counted.title;
  }
  paintVersionBanner(list);
  if (readFailed) paintReadError(list, arts.length > 0);
  const indexErr = filesListingIsCurrent() ? filesIndexError.value : null;
  if (indexErr && filesIndexItems.value.length === 0 && !arts.length) {
    list.appendChild(el("div", "files-empty", indexErr));
    return;
  }
  if (!arts.length) {
    if (readFailed) return;
    if (pending) {
      list.appendChild(el("div", "files-empty", translate("common.loading")));
      return;
    }
    const filter = currentFilesFilter();
    const msg = filter.q || filter.contentType || filter.origin || filter.kind
      ? filesT("files.noMatches")
      : filesScope.value === "project" ? translate("files.emptyProject") : translate("files.empty");
    list.appendChild(el("div", "files-empty", msg));
    return;
  }
  // ART-4: scratch scripts and logs are how the results were made. They stay
  // one click away, folded under the results; H-27: the panel's count includes
  // them, as the session's file area and the answer's total do.
  // G-111: the project listing is grouped by session.
  if (filesScope.value === "project") paintSessionGroups(list, arts, cardActions, filesView.value);
  else paintCards(list, arts, "frame", cardActions, filesView.value);
}

/** ART-12: put a hidden file back in the list. */
export async function unhideArtifact(a: ArtifactRow): Promise<void> {
  try {
    await api(`/artifacts/${encodeURIComponent(a.id)}/priority`, {
      method: "POST",
      body: JSON.stringify({ priority: 0 }),
    });
    a.priority = 0;
    callWindow("hint", filesT("artifact.unhidden", a.filename || ""));
    if (currentId.value) await loadArtifacts(currentId.value);
    if (filesScope.value === "project") await browseFiles({ refresh: true });
    renderFilesGrid();
  } catch (error) {
    callWindow("hint", filesT("artifact.unhideFailed", apiErrorText(error)), true);
  }
}

let renderViewerImpl: (() => void) | null = null;

/**
 * The Viewer is the F-18 island (islands/viewer.ts), installed by
 * `bootIslands` at startup. It imports this module, so it is injected here
 * rather than imported. The F-17 skeleton that stood in before it was never
 * reached once main.tsx booted both lanes, and has been removed.
 */
export function setRenderViewerImpl(fn: (() => void) | null): void {
  renderViewerImpl = fn;
}

export function renderViewer(): void {
  // A repaint/replacement owns the Viewer: abort the previous render's read
  // before the new body is built (the new render starts its own controller).
  abortPreviewReads(viewerEl());
  if (renderViewerImpl) renderViewerImpl();
}

let viewerRequest = 0;

/** The viewer state a row already carries: pinned rows are exact, others latest. */
function viewerVersionFor(a: ArtifactRow): VersionResolve {
  return a._exactVersion
    ? { status: "exact", artifact: a, versionId: String(a.version_id || "") }
    : { status: "latest", artifact: a, versionId: a.version_id || a.latest_version_id || null };
}

export function presentViewer(a: ArtifactRow): void {
  viewerRequest += 1;
  answerVersionNote.value = null;
  rememberViewerVersion(viewerVersionFor(a));
  dockArtifact.value = a;
  provMode.value = false;
  // H-94: room for the file, unless the reader has dragged the panel to a width.
  fitDockForArtifact();
  addOpenTab(a);
  setActiveTab(artifactTabKey(a));
}

/**
 * app.js:9437. Artifact click → dock Viewer tab.
 *
 * A provided `version_id` that is not already an exact pin is resolved
 * immutably: missing exact → stale/not-found, never silent latest.
 * Palette ⌘K hits forward `version_id` as-is (F-20); this is the pin.
 * Files-grid cards call `presentViewer` instead — those rows carry the
 * current head `version_id` and must not wait on `/versions`.
 */
export function openViewer(a: ArtifactRow): void | Promise<void> {
  if (a.version_id && !a._exactVersion) {
    return applyArtifactDeepLink({
      artifactId: a.id,
      versionId: String(a.version_id),
    }, a);
  }
  presentViewer(a);
}

export async function applyArtifactDeepLink(link: ArtifactDeepLink, source?: Pick<ArtifactRow, "id" | "root_frame_id" | "project_id">): Promise<void> {
  // The versions endpoint does not carry owning-session metadata. Keep only
  // the stable ownership supplied by the selected real row, never its head's
  // producing Cell or version-specific metadata.
  const ownership = source?.id === link.artifactId ? { root_frame_id: source.root_frame_id, project_id: source.project_id } : {};
  const request = ++viewerRequest;
  let result: VersionResolve;
  try {
    result = await resolveArtifactVersion(link);
  } catch {
    result = {
      status: "not-found" as const,
      artifactId: link.artifactId,
      versionId: link.versionId,
    };
  }
  if (request !== viewerRequest) return;
  rememberViewerVersion(result);
  if (result.status === "exact" || result.status === "latest") {
    presentViewer({ ...result.artifact, ...ownership });
    return;
  }
  // stale / not-found: show the banner and do not substitute latest.
  dockArtifact.value = { id: link.artifactId, artifact_id: link.artifactId };
  setActiveTab(artifactTabKey({ id: link.artifactId, version_id: link.versionId, _exactVersion: !!link.versionId }), false);
  renderViewer();
}

export function consumeArtifactDeepLink(
  search: string | null | undefined = typeof location !== "undefined" ? location.search : "",
): void | Promise<void> {
  const link = parseArtifactDeepLink(search);
  if (!link) return;
  return applyArtifactDeepLink(link);
}
