/**
 * ⌘K command palette. Port of app.js:10940-11057.
 *
 * Artifact hits follow M-03: open the owning session, then openViewer at the
 * exact version when `version_id` is present (never silently drop it). If
 * F-17 has not yet assigned `openViewer`, open the Files tab and leave a
 * TODO — B-06 is in this tree, the viewer is not.
 */

import { publicText } from "../scrub/scrub";
import { cycleTheme, themeIsDark } from "../theme/theme";
import { LANG, t } from "../../i18n/runtime";
import { artifacts, artifactsFrameId } from "../../stores/artifacts";
import { skillsCatalog } from "../../stores/customize";
import { currentId, project, projects, sessions } from "../../stores/session";
import type { ComposerMention } from "../autocomplete/mentions";
import { displayProjectName } from "../sessions/copy";
import { recentDashboardSessions, type SessionLike } from "../sessions/paging";
import { api } from "./api";
import { $, agoMs, el, grow, icon } from "./dom";
import { hostFn, invokeHost, isReady } from "./host";
import { anyModalOpen } from "./modal";
import { loadSkillsCatalog } from "../autocomplete/catalog";
import { cmdT } from "./commands-copy";
import { openDocs } from "./docs";
import { artifactHref, cycleDockTab, mentionInComposer, openInNewTab, sessionHref } from "./commands";
import { keyHintRow, paletteKeyHints } from "./keys";
import { openShortcuts } from "./shortcuts";

export type PaletteItem = {
  group: string;
  label: string;
  sub?: string;
  /** The query, when `sub` is a snippet whose match should be marked. */
  mark?: string;
  icon?: string;
  run: () => void;
  /** G-39: ⇧↵ puts this token into the message (`#session`, `@file`). */
  mention?: string;
  /** The file version an `@` mention keeps beside its text. */
  pin?: ComposerMention | null;
  /** G-39: ⌘↵ / Ctrl+↵ opens this address in a new tab, beside the current view. */
  href?: string;
};

/** What Enter does with a row: open it, mention it in the message, or open it in a new tab. */
export type PickMode = "run" | "mention" | "beside";

/** Feature-local copy (EXP-2): where in a session the query was found. */
const FOUND_IN: Record<"en" | "zh", Record<string, string>> = {
  en: { message: "Conversation", code: "Cell code", output: "Cell output" },
  zh: { message: "对话", code: "单元代码", output: "单元输出" },
};

/** Feature-local copy (VIEW-5): the empty palette's own groups. */
const RECENT_GROUPS: Record<"en" | "zh", Record<"sessions" | "files", string>> = {
  en: { sessions: "Recent sessions", files: "Files in this session" },
  zh: { sessions: "最近的会话", files: "本会话的文件" },
};

function recentGroup(key: "sessions" | "files"): string {
  return RECENT_GROUPS[LANG === "zh" ? "zh" : "en"][key];
}

/**
 * `text` split around every case-insensitive occurrence of `needle`. The
 * snippet is a session's own text, so it is only ever placed as text nodes;
 * this never builds markup.
 */
export function matchSegments(text: string, needle: string): Array<{ text: string; hit: boolean }> {
  const out: Array<{ text: string; hit: boolean }> = [];
  const find = needle.trim().toLowerCase();
  const lower = text.toLowerCase();
  // A case fold that changes length (rare) would misplace the cut: no marks.
  if (!find || lower.length !== text.length) return text ? [{ text, hit: false }] : out;
  let at = 0;
  for (;;) {
    const next = lower.indexOf(find, at);
    if (next < 0) break;
    if (next > at) out.push({ text: text.slice(at, next), hit: false });
    out.push({ text: text.slice(next, next + find.length), hit: true });
    at = next + find.length;
  }
  if (at < text.length) out.push({ text: text.slice(at), hit: false });
  return out;
}

export type PaletteState = {
  open: boolean;
  items: PaletteItem[];
  idx: number;
  el: HTMLElement | null;
  listEl: HTMLElement | null;
  gen: number;
  /** The latest query's skills + /search read, while it is in flight. */
  pending: Promise<void> | null;
  /** SYNC-9: what had focus when the palette opened; Escape and the scrim give it back. */
  returnFocus?: Element | null;
  /** G-39: search every project, or only the open one. Kept while the page lives. */
  scope: "all" | "project";
};

/** app.js:10940 */
export const PAL: PaletteState = {
  open: false,
  items: [],
  idx: 0,
  el: null,
  listEl: null,
  gen: 0,
  pending: null,
  scope: "all",
};

export function isPaletteOpen(): boolean {
  return PAL.open;
}

type SkillRow = { name?: string; displayName?: string; description?: string };
type SessionHit = {
  id: string;
  name?: string;
  task_summary?: string;
  project_id?: string | null;
  /** Where the query was found (`title`, `message`, `code`, `output`) and the text around it. */
  match?: string;
  snippet?: string | null;
  /** Epoch ms the session was last active (M-47). */
  updated_at?: number | null;
};

/**
 * M-47: "Growth assay · KM analysis · 3d" -- the project, the session and how
 * long ago, so a hit in a project's imported copy no longer looks exactly like
 * the original. Each part is left out when unknown.
 */
export function hitPlace(projectId: string | null | undefined, sessionName?: string | null, updatedAt?: unknown): string {
  const parts: string[] = [];
  const rows = (projects.value as Array<{ project_id?: string; id?: string; name?: string }>) || [];
  const row = projectId ? rows.find((p) => (p.project_id || p.id) === projectId) : undefined;
  const project = row ? displayProjectName(row) : "";
  if (project) parts.push(publicText(project, 60));
  if (sessionName) parts.push(publicText(sessionName, 60));
  const at = typeof updatedAt === "number" && updatedAt > 0 ? agoMs(updatedAt) : "";
  if (at) parts.push(at);
  return parts.join(" · ");
}

/** "Cell output · …B1 22.0 OVRFLW event" for a hit inside a session's content. */
function sessionHitSub(hit: SessionHit): string | undefined {
  const snippet = publicText(hit.snippet || "", 200);
  if (!snippet) return undefined;
  const where = FOUND_IN[LANG === "zh" ? "zh" : "en"][String(hit.match || "")];
  return where ? `${where} · ${snippet}` : snippet;
}
type ArtifactHit = {
  id?: string;
  artifact_id?: string;
  filename?: string;
  content_type?: string;
  root_frame_id?: string | null;
  project_id?: string | null;
  version_id?: string | null;
  latest_version_id?: string | null;
  /** The session the file belongs to, and when it last changed (M-47). */
  session_name?: string | null;
  updated_at?: number | null;
};
type DataproHit = {
  artifact_id?: string;
  root_frame_id?: string | null;
  project_id?: string | null;
  dataset_type?: string;
  json_pointer?: string;
  content?: unknown;
  query?: string;
};



/** M-03 query `?artifact={id}&version_id={vid}`: the Files lane's one parser. */
export { parseArtifactDeepLink as parseArtifactQuery } from "../artifacts/deeplink";

/**
 * M-03 palette artifact hit: session first, then exact-version viewer.
 * `version_id` is forwarded as-is; it is never rewritten to latest here.
 *
 * TODO(F-17): when `openViewer` is assigned, it must refuse silent-latest
 * if `version_id` is set and show stale/not-found when that version is gone.
 */
export function openPaletteArtifact(hit: ArtifactHit): void {
  closePalette();
  const id = String(hit.id || hit.artifact_id || "");
  if (!id) return;
  const view = {
    id,
    filename: hit.filename || "",
    content_type: hit.content_type || "",
    root_frame_id: hit.root_frame_id || null,
    project_id: hit.project_id || null,
    // Exact version when the search row carries one. Do not drop this field.
    ...(hit.version_id ? { version_id: hit.version_id } : {}),
    ...(hit.latest_version_id ? { latest_version_id: hit.latest_version_id } : {}),
  };
  const go = (): void => {
    const openViewer = hostFn("openViewer");
    if (isReady(openViewer)) {
      openViewer(view);
      return;
    }
    // F-17 viewer not mounted yet. Open Files so the hit is not dropped.
    const setActiveTab = hostFn("setActiveTab");
    if (isReady(setActiveTab)) setActiveTab("files");
  };
  const openConversation = hostFn("openConversation");
  const frameId = hit.root_frame_id;
  if (frameId && isReady(openConversation) && frameId !== currentId.value) {
    // A session that failed to open has nothing to show the hit in; the
    // rejection is handled here rather than surfacing as an unhandled one.
    void Promise.resolve(openConversation(frameId, hit.project_id || null)).then(go, () => undefined);
    return;
  }
  go();
}

/** app.js:10973-10985 */
export function dataproPaletteSummary(hit: DataproHit | null | undefined): string {
  const parts: string[] = [];
  if (hit && hit.dataset_type) parts.push(publicText(hit.dataset_type, 60));
  if (hit && hit.json_pointer) parts.push(publicText(hit.json_pointer, 80));
  if (hit && hit.content != null) {
    let content: unknown = hit.content;
    if (typeof content !== "string") {
      try {
        content = JSON.stringify(content);
      } catch {
        content = String(content);
      }
    }
    if (content) parts.push(publicText(content, 180));
  }
  return parts.join(" · ");
}

/** app.js:10986-11014 */
export function openDataproSearchHit(hit: DataproHit): void {
  closePalette();
  if (hit && hit.artifact_id) {
    const view = {
      id: String(hit.artifact_id),
      filename: t("palette.datapro.result") + ".json",
      content_type: "application/json",
      root_frame_id: hit.root_frame_id || null,
      project_id: hit.project_id || null,
    };
    const openViewer = hostFn("openViewer");
    const openArtifact = hostFn("openArtifact");
    const openConversation = hostFn("openConversation");
    if (hit.root_frame_id && hit.root_frame_id !== currentId.value) {
      if (isReady(openConversation)) {
        void Promise.resolve(openConversation(hit.root_frame_id, hit.project_id || null)).then(
          () => {
            if (isReady(openViewer)) openViewer(view);
          },
          () => undefined,
        );
      }
      return;
    }
    if (!hit.root_frame_id && !currentId.value) {
      if (isReady(openArtifact)) openArtifact(view);
      return;
    }
    if (isReady(openViewer)) openViewer(view);
    return;
  }
  const openCust = hostFn("openCust");
  if (isReady(openCust)) openCust("connectors");
}

/** app.js:10963-10972 */
export function palActions(): PaletteItem[] {
  return [
    {
      group: t("palette.group.commands"),
      label: t("palette.action.newSession"),
      icon: "plus",
      run: () => {
        invokeHost(hostFn("newSession"));
      },
    },
    {
      group: t("palette.group.commands"),
      label: t("palette.action.newProject"),
      icon: "plus",
      run: () => {
        invokeHost(hostFn("openProjectModal"));
      },
    },
    {
      group: t("palette.group.commands"),
      label: t("palette.action.openNotebook"),
      icon: "notebook",
      run: () => {
        invokeHost(hostFn("setActiveTab"), "notebook");
      },
    },
    {
      group: t("palette.group.commands"),
      // M-35: the sidebar entry and the gear open one modal, called Settings.
      label: t("common.settings"),
      icon: "sliders",
      run: () => {
        invokeHost(hostFn("openCust"));
      },
    },
    {
      group: t("palette.group.commands"),
      label: t("theme.toggle"),
      icon: themeIsDark() ? "sun" : "moon",
      run: () => cycleTheme(),
    },
    {
      group: t("palette.group.commands"),
      label: t("palette.action.backHome"),
      icon: "arrow-left",
      run: () => {
        invokeHost(hostFn("showDashboard"));
      },
    },
    {
      // G-43: the documentation, as the sidebar footer offers it.
      group: t("palette.group.commands"),
      label: cmdT("cmd.docs"),
      sub: cmdT("cmd.docsTip"),
      icon: "book",
      run: () => {
        closePalette();
        openDocs();
      },
    },
    {
      // G-40: every shortcut in one list.
      group: t("palette.group.commands"),
      label: cmdT("cmd.shortcuts"),
      sub: cmdT("cmd.shortcutsTip"),
      icon: "terminal",
      run: () => {
        // Focus goes back where it was first, so closing the list returns there.
        dismissPalette();
        openShortcuts();
      },
    },
    {
      // G-39: the kernel monitor (G-72) in the right panel.
      group: t("palette.group.commands"),
      label: cmdT("cmd.compute"),
      sub: cmdT("cmd.computeTip"),
      icon: "grid",
      run: () => {
        closePalette();
        invokeHost(hostFn("setActiveTab"), "compute");
      },
    },
    {
      group: t("palette.group.commands"),
      label: cmdT("cmd.nextTab"),
      icon: "chevron-right",
      run: () => {
        closePalette();
        cycleDockTab(1);
      },
    },
    {
      group: t("palette.group.commands"),
      label: cmdT("cmd.prevTab"),
      icon: "arrow-left",
      run: () => {
        closePalette();
        cycleDockTab(-1);
      },
    },
  ];
}

/** G-39: in "this project" scope, a hit of another project is left out. */
export function inScope(projectId: string | null | undefined): boolean {
  if (PAL.scope !== "project") return true;
  const here = project.value;
  return !here || projectId === here;
}

function scopeLabel(): string {
  return cmdT("scope.label", cmdT(PAL.scope === "project" ? "scope.project" : "scope.all"));
}

/**
 * G-39: search every project or only the open one. Offered while a project is
 * open; a keyboard user reaches it with Tab from the search box, and the
 * search runs again in the new scope with the focus back in the box.
 */
function scopeButton(input: HTMLInputElement): HTMLElement | null {
  if (!project.value) {
    PAL.scope = "all";
    return null;
  }
  const btn = el("button", "palette-scope", scopeLabel()) as HTMLButtonElement;
  btn.type = "button";
  btn.title = cmdT("scope.tip");
  btn.setAttribute("aria-pressed", PAL.scope === "project" ? "true" : "false");
  btn.onclick = () => {
    PAL.scope = PAL.scope === "project" ? "all" : "project";
    btn.textContent = scopeLabel();
    btn.setAttribute("aria-pressed", PAL.scope === "project" ? "true" : "false");
    void palSearch(input.value);
    input.focus();
  };
  return btn;
}

/** app.js:11041 */
export function openPalette(): void {
  if (PAL.open) return;
  PAL.open = true;
  PAL.returnFocus = typeof document !== "undefined" ? document.activeElement : null;
  const ov = el("div", "palette-ov");
  const box = el("div", "palette");
  const inp = el("input", "palette-input") as HTMLInputElement;
  inp.placeholder = t("palette.searchPlaceholder");
  inp.spellcheck = false;
  const list = el("div", "palette-list");
  box.appendChild(inp);
  box.appendChild(list);
  // G-40: the keys the palette answers to, at its bottom; G-39: the scope.
  const foot = el("div", "palette-foot");
  foot.appendChild(keyHintRow(paletteKeyHints(), "palette-keys", (tag) => el(tag)));
  const scope = scopeButton(inp);
  if (scope) foot.appendChild(scope);
  box.appendChild(foot);
  ov.appendChild(box);
  document.body.appendChild(ov);
  PAL.el = ov;
  PAL.listEl = list;
  ov.onclick = (e) => {
    if (e.target === ov) dismissPalette();
  };
  inp.addEventListener("input", () => {
    void palSearch(inp.value);
  });
  inp.addEventListener("keydown", (e) => {
    if (e.isComposing || e.keyCode === 229) return;
    if (e.key === "Escape") {
      e.preventDefault();
      dismissPalette();
    } else if (e.key === "ArrowDown") {
      e.preventDefault();
      PAL.idx = Math.min(PAL.idx + 1, PAL.items.length - 1);
      palRender();
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      PAL.idx = Math.max(PAL.idx - 1, 0);
      palRender();
    } else if (e.key === "Enter") {
      e.preventDefault();
      void palEnter(pickMode(e));
    }
  });
  void palSearch("");
  inp.focus();
}

/**
 * Enter acts on the current query's list. When the query has no local match
 * yet, wait for its own results rather than pick from an older list.
 */
export async function palEnter(mode: PickMode = "run"): Promise<void> {
  const gen = PAL.gen;
  if (!PAL.items.length && PAL.pending) {
    await PAL.pending;
    if (!PAL.open || gen !== PAL.gen) return;
  }
  palPick(PAL.idx, mode);
}

/** G-39: ⇧ mentions the row in the message; ⌘ / Ctrl opens it in a new tab. */
export function pickMode(e: { shiftKey?: boolean; metaKey?: boolean; ctrlKey?: boolean } | null | undefined): PickMode {
  if (e && e.shiftKey) return "mention";
  if (e && (e.metaKey || e.ctrlKey)) return "beside";
  return "run";
}

/** app.js:11062 */
export function closePalette(): void {
  if (PAL.el) PAL.el.remove();
  PAL.el = null;
  PAL.listEl = null;
  PAL.open = false;
  PAL.items = [];
  PAL.idx = 0;
  PAL.pending = null;
  PAL.returnFocus = null;
}

/**
 * SYNC-9: Escape or the scrim closes the palette without picking anything, so
 * focus goes back where it was (the composer, a button) instead of <body>.
 */
export function dismissPalette(): void {
  const back = PAL.returnFocus as HTMLElement | null | undefined;
  closePalette();
  if (back && typeof back.focus === "function" && back.isConnected) back.focus();
}

export function resetPalette(): void {
  closePalette();
  PAL.gen = 0;
}

function skillItems(q: string, sk: SkillRow[]): PaletteItem[] {
  return sk
    .filter(
      (s) =>
        !q ||
        (s.name || "").toLowerCase().includes(q) ||
        (s.displayName || "").toLowerCase().includes(q),
    )
    .slice(0, 6)
    .map((s) => ({
      group: t("palette.group.skills"),
      label: s.displayName || s.name || "",
      sub: s.description || "",
      icon: "sparkles",
      run: () => {
        closePalette();
        const c = $("#composer") as HTMLTextAreaElement | null;
        if (c) {
          c.value = (c.value ? c.value + " " : "") + "/" + s.name + " ";
          c.focus();
          grow();
        }
      },
    }));
}

const RECENT_SESSIONS = 5;
const RECENT_FILES = 3;

function epochMs(value: unknown): number {
  const ms = typeof value === "number" ? value : Date.parse(String(value || ""));
  return Number.isFinite(ms) ? ms : 0;
}

/**
 * VIEW-5: the sessions most recently worked on, from the list the sidebar
 * already holds (no request): newest first, never the open one, and never
 * an untouched empty session.
 */
function recentSessionItems(): PaletteItem[] {
  const rows = ((sessions.value as SessionLike[]) || []).filter(
    (row) => row && row.id && row.id !== currentId.value && !row.parent_frame_id,
  );
  return recentDashboardSessions(rows)
    .slice(0, RECENT_SESSIONS)
    .map((row) => ({
      group: recentGroup("sessions"),
      label: publicText(row.name || row.task_summary, 140) || t("conv.title.default"),
      sub: hitPlace(row.project_id, null, epochMs(row.updated_at)) || undefined,
      icon: "message-square",
      mention: "#" + (row.name || row.task_summary || ""),
      href: sessionHref(String(row.id), row.project_id || null),
      run: () => {
        closePalette();
        invokeHost(hostFn("openConversation"), row.id, row.project_id || null);
      },
    }));
}

type FileRow = {
  id?: string;
  artifact_id?: string;
  version_id?: string | null;
  filename?: string | null;
  content_type?: string | null;
  project_id?: string | null;
  created_at?: unknown;
  role?: string | null;
};

/** G-39: a file row's ⇧↵ (`@name`, its version kept) and ⌘↵ (its session with the file open). */
function fileActions(
  artifactId: string,
  filename: string,
  frameId: string | null | undefined,
  projectId: string | null,
  versionId?: string | null,
): Pick<PaletteItem, "mention" | "pin" | "href"> {
  return {
    mention: filename ? "@" + filename : undefined,
    pin:
      filename && versionId
        ? { filename, version_id: versionId, artifact_id: artifactId, root_frame_id: frameId || "" }
        : null,
    href: frameId ? artifactHref(frameId, projectId, artifactId, versionId) : undefined,
  };
}

/** VIEW-5: the open session's newest result files (its process files are not results). */
function recentFileItems(): PaletteItem[] {
  const fid = currentId.value;
  if (!fid || artifactsFrameId.value !== fid) return [];
  return ((artifacts.value as FileRow[]) || [])
    .filter((row) => row && (row.id || row.artifact_id) && row.filename && row.role !== "process" && row.role !== "internal")
    .sort((a, b) => epochMs(b.created_at) - epochMs(a.created_at))
    .slice(0, RECENT_FILES)
    .map((row) => ({
      group: recentGroup("files"),
      label: publicText(row.filename, 140),
      sub: row.content_type || undefined,
      icon: "file",
      ...fileActions(String(row.id || row.artifact_id), row.filename || "", fid, row.project_id || null, row.version_id),
      run: () =>
        openPaletteArtifact({
          id: String(row.id || row.artifact_id),
          filename: row.filename || "",
          content_type: row.content_type || "",
          root_frame_id: fid,
          project_id: row.project_id || null,
        }),
    }));
}

/** app.js:11015-11041 */
export async function palSearch(query: string): Promise<void> {
  const q = (query || "").trim().toLowerCase();
  const gen = (PAL.gen = (PAL.gen || 0) + 1);
  // VIEW-5: an empty palette opens on what was worked on; the skills follow
  // everything else (the catalogue's first six, in English, were the list).
  const items: PaletteItem[] = q ? [] : [...recentSessionItems(), ...recentFileItems()];
  palActions().forEach((a) => {
    if (!q || a.label.toLowerCase().includes(q)) items.push(a);
  });
  const cached = skillsCatalog.value as SkillRow[] | null;
  if (cached) items.push(...skillItems(q, cached));
  // This query's local matches show at once. The list used to keep the
  // previous query's rows until /search answered, and Enter picked from
  // them: "cust" + Enter created an empty session instead of opening
  // settings. The rows this query still waits on are appended below.
  const remote = !!q || !cached;
  PAL.items = items.slice();
  PAL.idx = 0;
  PAL.pending = null;
  if (PAL.items.length || !remote) palRender();
  else if (PAL.listEl) PAL.listEl.innerHTML = "";
  if (!remote) return;
  const pending = palSearchRemote(q, gen, items, !cached);
  PAL.pending = pending;
  await pending;
  if (PAL.pending === pending) PAL.pending = null;
}

async function palSearchRemote(
  q: string,
  gen: number,
  items: PaletteItem[],
  loadSkills: boolean,
): Promise<void> {
  // The shared loader stores nothing on a failed read, so the next open
  // retries; this query just shows no skill rows.
  if (loadSkills) items.push(...skillItems(q, await loadSkillsCatalog().catch((): SkillRow[] => [])));
  if (q) {
    try {
      const r = (await api("/search?q=" + encodeURIComponent(q))) as {
        sessions?: SessionHit[];
        artifacts?: ArtifactHit[];
        datapro?: DataproHit[];
      };
      // G-39: "This project" scope keeps the open project's hits only.
      (r.sessions || []).filter((s) => inScope(s.project_id)).slice(0, 8).forEach((s) =>
        items.push({
          group: t("conv.title.default"),
          label: s.name || s.task_summary || t("conv.title.default"),
          sub: [hitPlace(s.project_id, null, s.updated_at), sessionHitSub(s)].filter(Boolean).join(" · ") || undefined,
          mark: q,
          icon: "message-square",
          mention: "#" + (s.name || s.task_summary || ""),
          href: sessionHref(s.id, s.project_id || null),
          run: () => {
            closePalette();
            invokeHost(hostFn("openConversation"), s.id, s.project_id || null);
          },
        }),
      );
      (r.artifacts || []).filter((a) => inScope(a.project_id)).slice(0, 8).forEach((a) =>
        items.push({
          group: t("palette.group.artifacts"),
          label: a.filename || "",
          sub: [hitPlace(a.project_id, a.session_name, a.updated_at), a.content_type || ""].filter(Boolean).join(" · "),
          icon: "file",
          ...fileActions(
            String(a.id || a.artifact_id || ""),
            a.filename || "",
            a.root_frame_id,
            a.project_id || null,
            a.version_id || a.latest_version_id,
          ),
          run: () => openPaletteArtifact(a),
        }),
      );
      (r.datapro || []).filter((hit) => inScope(hit && hit.project_id)).slice(0, 8).forEach((hit) =>
        items.push({
          group: t("palette.group.datapro"),
          label: publicText((hit && hit.query) || t("palette.datapro.result"), 140),
          sub: dataproPaletteSummary(hit),
          icon: "search",
          run: () => openDataproSearchHit(hit),
        }),
      );
    } catch {
      /* search is best-effort */
    }
  }
  if (gen !== PAL.gen) return;
  // The local rows are a prefix of `items`, so a highlight moved with the
  // arrow keys while this was in flight still points at the same row.
  PAL.items = items;
  PAL.idx = Math.min(PAL.idx, Math.max(0, items.length - 1));
  palRender();
}

/** app.js:11043-11056 */
export function palRender(): void {
  const list = PAL.listEl;
  if (!list) return;
  list.innerHTML = "";
  if (!PAL.items.length) {
    list.appendChild(el("div", "palette-empty", t("palette.empty")));
    return;
  }
  let lastGroup: string | null = null;
  PAL.items.forEach((it, i) => {
    if (it.group !== lastGroup) {
      lastGroup = it.group;
      list.appendChild(el("div", "palette-group", it.group));
    }
    const row = el("div", "palette-item" + (i === PAL.idx ? " on" : ""));
    if (it.icon) {
      const ic = el("span", "pi-ic");
      ic.innerHTML = icon(it.icon, 15);
      row.appendChild(ic);
    }
    const txt = el("div", "pi-txt");
    txt.appendChild(el("div", "pi-label", it.label));
    if (it.sub && it.mark) {
      // A snippet: the match is marked, every piece set as text.
      const sub = el("div", "pi-sub");
      matchSegments(it.sub, it.mark).forEach((part) =>
        sub.appendChild(el(part.hit ? "mark" : "span", null, part.text)),
      );
      txt.appendChild(sub);
    } else if (it.sub) txt.appendChild(el("div", "pi-sub", it.sub));
    row.appendChild(txt);
    row.onmouseenter = () => {
      PAL.idx = i;
      [...list.querySelectorAll(".palette-item")].forEach((x) => x.classList.remove("on"));
      row.classList.add("on");
    };
    row.onclick = (e: MouseEvent) => palPick(i, pickMode(e));
    list.appendChild(row);
  });
}

/** app.js:11057 */
export function palPick(i: number, mode: PickMode = "run"): void {
  const it = PAL.items[i];
  if (!it) return;
  // G-39. A row without that action (a command, a skill) just opens; so does a
  // mention while no session's composer is open.
  if (mode === "mention" && it.mention && currentId.value) {
    closePalette();
    if (mentionInComposer(it.mention, it.pin)) return;
  }
  if (mode === "beside" && it.href) {
    closePalette();
    openInNewTab(it.href);
    return;
  }
  if (it.run) it.run();
}

/** app.js:13370-13373 — ⌘K / Ctrl-K. */
export function handlePaletteHotkey(e: KeyboardEvent): boolean {
  if (!(e.metaKey || e.ctrlKey) || (e.key !== "k" && e.key !== "K")) return false;
  if (PAL.open) {
    e.preventDefault();
    closePalette();
    return true;
  }
  if (anyModalOpen()) return true;
  e.preventDefault();
  openPalette();
  return true;
}

export function bindPaletteButton(): void {
  const btn = $("#search-btn");
  if (btn) btn.addEventListener("click", () => openPalette());
}
