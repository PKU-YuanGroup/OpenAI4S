import { signal } from "@preact/signals";
import type { ArtifactRow, FilesKind, FilesOrigin, FilesSort, VersionResolve } from "./types";
import { ArtifactEditorStore } from "./editor";
import { FILES_PAGE_SIZE } from "./types";

/** Memory drafts survive Files resets, tab switches and session navigation. */
export const artifactDraftRevision = signal(0);
export const artifactEditors = new ArtifactEditorStore();
artifactEditors.onChange = () => { artifactDraftRevision.value += 1; };

/** How the Files dock obtained the current project listing. */
export type FilesIndexMode = "idle" | "index" | "error";

/** Filename substring. Bound into the artifact-index `q` query. */
export const filesQuery = signal("");
/** Content-type substring. Bound into `content_type`. */
export const filesContentType = signal("");
/** Origin closed set: "" | uploaded | generated. */
export const filesOrigin = signal<FilesOrigin>("");
/** ART-12 human category: "" | table | image | report | code | other. Bound into `kind`. */
export const filesKind = signal<FilesKind>("");
/** ART-12 order of the session list: newest first (default), oldest first, or by name. */
export const filesSort = signal<FilesSort>("newest");
/** ART-12: list files hidden from the list too, so they can be shown again. */
export const filesShowHidden = signal(false);
export const filesHasMore = signal(false);
export const filesNextCursor = signal<string | null>(null);
/** R1-UIB-12: project scope, every file the current filter matches (the index's `total`); null when unknown. */
export const filesIndexTotal = signal<number | null>(null);
/**
 * Filter fingerprint the current cursor was issued under.
 * A mismatch (q / content_type / origin / project) drops the cursor
 * rather than sending it to a different listing.
 */
export const filesCursorFilter = signal<string | null>(null);
/** Accumulated pages currently painted. First screen ≤ FILES_PAGE_SIZE. */
export const filesIndexItems = signal<ArtifactRow[]>([]);
/** Requested capacity survives a short last page and refresh-time deletions. */
export const filesLoadedLimit = signal(FILES_PAGE_SIZE);
export const filesIndexLoading = signal(false);
export const filesIndexMode = signal<FilesIndexMode>("idle");
export const filesIndexError = signal<string | null>(null);
/** Generation token: Project/filter switch drops late responses. */
export const filesIndexReq = signal(0);
/** Exact-version resolve outcome for the open Viewer. */
export const viewerVersionState = signal<VersionResolve | null>(null);
/**
 * ART-5: the Artifact was opened from an answer and has versions newer than
 * that answer. `versionId` is the one that was current when it was written.
 */
export const answerVersionNote = signal<{ artifactId: string; versionId: string; newer: number } | null>(null);
/** The session whose last `/frames/{id}/artifacts` read failed. Failed is not empty. */
export const artifactsReadError = signal<{ frameId: string; generation: number } | null>(null);

/** G-112: how the Files panel lays its files out. */
export type FilesView = "grid" | "list";
const FILES_VIEW_KEY = "openai4s.files.view";

function storedFilesView(): FilesView {
  try {
    const stored = (globalThis as { localStorage?: Storage }).localStorage?.getItem(FILES_VIEW_KEY);
    return stored === "list" ? "list" : "grid";
  } catch {
    return "grid";
  }
}

/** The reader's grid/list choice; remembered in this browser when storage allows. */
export const filesView = signal<FilesView>(storedFilesView());

export function setFilesView(view: FilesView): void {
  filesView.value = view === "list" ? "list" : "grid";
  try {
    (globalThis as { localStorage?: Storage }).localStorage?.setItem(FILES_VIEW_KEY, filesView.value);
  } catch {
    /* A private window or blocked storage: the choice lasts for this page. */
  }
}

export function resetFilesIndexState(): void {
  filesQuery.value = "";
  filesContentType.value = "";
  filesOrigin.value = "";
  filesKind.value = "";
  filesShowHidden.value = false;
  filesHasMore.value = false;
  filesNextCursor.value = null;
  filesIndexTotal.value = null;
  filesCursorFilter.value = null;
  filesIndexItems.value = [];
  filesLoadedLimit.value = FILES_PAGE_SIZE;
  filesIndexLoading.value = false;
  filesIndexMode.value = "idle";
  filesIndexError.value = null;
  filesIndexReq.value = (filesIndexReq.value || 0) + 1;
  viewerVersionState.value = null;
  artifactsReadError.value = null;
}
