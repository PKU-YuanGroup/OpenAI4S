/** Read-only source-folder selection and project file browsing. */
import { effect } from "@preact/signals";
import { t } from "../../i18n";
import { _openGen, currentId, openedFrameId } from "../../stores/session";
import { _modalMode } from "../../stores/ui";
import { bytes } from "../artifacts/api";
import { renderSheet } from "../artifacts/sheet";
import { sessionBusyText } from "../chrome/session-busy";
import { createUploadSession, uploadFiles, uploadTarget, type UploadCreation, type UploadResult } from "../chrome/upload";
import { parseTable } from "../csv/csv";
import { API, ApiError, api, apiErrorText } from "./api";
import { projectFilesCopy as copy } from "./copy";
import { $, closeModalEl, el } from "./dom";

type FolderEntry = {
  name: string;
  path: string;
  kind?: "directory" | "file";
  size?: number | null;
  modified_ms?: number | null;
};
type FolderListing = {
  path: string;
  parent_path: string | null;
  folder_path?: string;
  entries: FolderEntry[];
  truncated: boolean;
};
type FilePreview = { path: string; name: string; content: string; size: number; truncated: boolean };

/**
 * ART-3: a project CSV/TSV is drawn as the Artifact viewer draws one -- the
 * same parser and sheet -- rather than as raw text. A preview cut at the size
 * cap ends mid-record, so its partial last line is left out.
 */
function previewRows(name: string, text: string, truncated: boolean): Record<string, unknown>[] | null {
  if (!/\.(csv|tsv)$/i.test(name)) return null;
  const rows = parseTable(text, { filename: name }, truncated);
  return rows && rows.length ? rows : null;
}

function button(label: string, onClick: () => void, cls = "outline-btn small"): HTMLButtonElement {
  const node = el("button", cls, label);
  node.type = "button";
  node.onclick = onClick;
  return node;
}

function showError(
  target: HTMLElement,
  error: unknown,
  retry: () => void,
  describe: (error: unknown) => string = apiErrorText,
): void {
  target.innerHTML = "";
  const message = el("div", "project-folder-error", copy("error", describe(error)));
  message.setAttribute("role", "alert");
  target.appendChild(message);
  target.appendChild(button(copy("retry"), retry));
}

/** Copy keys for the refusal codes of a typed or browsed project folder. */
const FOLDER_REFUSALS: Record<string, string> = {
  project_folder_outside_roots: "outsideRoots",
  project_folder_overlap: "overlapsData",
  project_folder_history: "historyFolder",
  local_project_folders_only: "localOnly",
  project_path_denied: "accessDenied",
};
/** `validate_folder_path`'s other refusals share the catch-all code; the status tells them apart. */
const CATCH_ALL_FOLDER_REFUSALS: Record<number, string> = {
  400: "notAFolder",
  403: "credentialFolder",
  404: "folderNotFound",
};

/**
 * A refused project folder -- on Save or in the folder picker -- in the
 * reader's language; the server's text is English. Only for those two: the
 * project files browser's catch-all 400s are about project-relative paths.
 */
export function projectFolderErrorText(error: unknown): string {
  const rec = error && typeof error === "object" ? (error as { code?: unknown; status?: unknown }) : null;
  const code = typeof rec?.code === "string" ? rec.code : "";
  const key = code === "project_folder" ? CATCH_ALL_FOLDER_REFUSALS[Number(rec?.status)] : FOLDER_REFUSALS[code];
  return key ? copy(key) : apiErrorText(error);
}

let pickerVersion = 0;
// Dot-folders (.cache, .conda…) are left out unless the picker asks for them.
let showHiddenFolders = false;

/** Reset also retires reads from a closed/reopened project editor. */
export function resetProjectFolderPicker(folderPath?: string | null): void {
  pickerVersion += 1;
  const picker = $("#pm-folder-picker");
  if (picker) {
    picker.innerHTML = "";
    picker.classList.add("hidden");
  }
  if (folderPath !== undefined) {
    showHiddenFolders = false;
    const field = $("#pm-folder") as HTMLInputElement | null;
    if (field) field.value = folderPath || "";
  }
}

export async function browseProjectFolder(path?: string, focusHiddenToggle = false): Promise<void> {
  const target = $("#pm-folder-picker");
  const modal = $("#proj-modal");
  if (!target || !modal) return;
  const version = ++pickerVersion;
  const requested = path ?? ($("#pm-folder") as HTMLInputElement | null)?.value.trim() ?? "";
  const active = () => version === pickerVersion && !modal.classList.contains("hidden");
  target.classList.remove("hidden");
  target.innerHTML = "";
  target.appendChild(el("div", "project-folder-note", t("common.loading")));
  try {
    const hidden = showHiddenFolders ? "&hidden=1" : "";
    const data = await api(`/local-folders?path=${encodeURIComponent(requested)}${hidden}`) as FolderListing;
    if (!active()) return;
    target.innerHTML = "";
    target.appendChild(el("div", "project-folder-path", data.path));
    const actions = el("div", "project-folder-actions");
    if (data.parent_path !== null) actions.appendChild(button(copy("up"), () => { void browseProjectFolder(data.parent_path!); }));
    actions.appendChild(button(copy("choose"), () => resetProjectFolderPicker(data.path), "solid-btn small"));
    actions.appendChild(button(copy("closePicker"), () => resetProjectFolderPicker()));
    target.appendChild(actions);
    const toggle = el("label", "project-folder-hidden-toggle");
    const checkbox = el("input");
    checkbox.type = "checkbox";
    checkbox.checked = showHiddenFolders;
    checkbox.onchange = () => {
      showHiddenFolders = checkbox.checked;
      void browseProjectFolder(data.path, true);
    };
    toggle.appendChild(checkbox);
    toggle.appendChild(el("span", null, copy("showHidden")));
    target.appendChild(toggle);
    // The listing is rebuilt; keep a keyboard user on the box they ticked.
    if (focusHiddenToggle) checkbox.focus();
    const list = el("div", "project-folder-list");
    for (const entry of data.entries) {
      list.appendChild(button(entry.name + "/", () => { void browseProjectFolder(entry.path); }, "project-folder-entry"));
    }
    if (!data.entries.length) list.appendChild(el("div", "project-folder-note", copy("noFolders")));
    target.appendChild(list);
    if (data.truncated) target.appendChild(el("div", "project-folder-note", copy("limited")));
  } catch (error) {
    if (active()) showError(target, error, () => { void browseProjectFolder(requested); }, projectFolderErrorText);
  }
}

/** A listed file's size and modification time, as much as the server knows. */
export function entryMeta(entry: Pick<FolderEntry, "size" | "modified_ms">): string {
  const parts: string[] = [];
  if (typeof entry.size === "number") parts.push(bytes(entry.size));
  if (typeof entry.modified_ms === "number") {
    parts.push(new Date(entry.modified_ms).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" }));
  }
  return parts.join(" · ");
}

/** The dialog an import was clicked in: whose folder it reads, and whether it is still open. */
export type ProjectImportSource = { projectId: string; open: () => boolean };

/** An import that stopped before anything was sent. The dialog says which. */
function importStopped(code: "project_import_other_project" | "project_import_target_changed"): Error {
  return Object.assign(new Error(code), { code });
}

function workspaceShown(): boolean {
  const workspace = $("#workspace");
  return !!workspace && !workspace.classList.contains("hidden");
}

/**
 * ART-3 "import and view": read one project file whole and add it to the
 * session as an input, then open it in the Artifact viewer. The upload path
 * is the paperclip's own, so naming conflicts, a busy session and the first
 * session of a project behave as they do there.
 *
 * P0-1: the file goes to the session open at the click. uploadFiles binds to
 * whatever is open when it is called, and the import called it only after the
 * read, so leaving during a slow read sent the file into another session, or
 * another project's. The click now freezes `uploadTarget()` and the view
 * generation. Every await before the hand-over checks them again and stops
 * (aborting the read) once they no longer hold, and the last check and
 * uploadFiles share one synchronous stretch. Once handed over, the bytes go
 * where they were sent; the viewer opens only while that session is still
 * on screen, and only on the Artifact the upload named.
 */
export async function importProjectFile(base: string, path: string, source: ProjectImportSource): Promise<void> {
  // Read before the first await: this is the click.
  const target = uploadTarget();
  const openGen = _openGen.value || 0;
  // With no session open, only this project's own workspace may create its
  // first session. From Home that would add a listed session holding nothing
  // but this file.
  if (target.projectId !== source.projectId || (!target.frameId && !workspaceShown())) {
    throw importStopped("project_import_other_project");
  }
  const owns = (): boolean => {
    const now = uploadTarget();
    return (
      source.open() &&
      now.frameId === target.frameId &&
      now.projectId === target.projectId &&
      (_openGen.value || 0) === openGen &&
      (!!target.frameId || workspaceShown())
    );
  };
  const reading = new AbortController();
  const stop = (): never => {
    reading.abort();
    throw importStopped("project_import_target_changed");
  };
  // Navigation aborts the read at once. Closing the dialog changes no signal;
  // the check after the read catches it.
  const stopWatching = effect(() => {
    if (!owns()) reading.abort();
  });
  let uploading: Promise<UploadResult[]>;
  let creation: UploadCreation | null = null;
  try {
    let response: Response;
    let blob: Blob;
    try {
      response = await fetch(`${API}${base}/file?path=${encodeURIComponent(path)}&raw=1`, { signal: reading.signal });
      if (!owns()) stop();
      if (!response.ok) {
        let body: unknown = null;
        try {
          body = await response.json();
        } catch {
          body = null;
        }
        // An aborted read lost the server's reason; say why it stopped instead.
        if (reading.signal.aborted) stop();
        throw new ApiError(body, response.status);
      }
      blob = await response.blob();
    } catch (error) {
      if (reading.signal.aborted) stop();
      throw error;
    }
    // From this check to uploadFiles nothing awaits, so the destination
    // checked is the one the upload binds.
    if (!owns()) stop();
    uploading = uploadFiles([new File([blob], path.slice(path.lastIndexOf("/") + 1))]);
    // uploadFiles took, or joined, the project's first-session flight. Join it
    // too, to learn when the session it creates has opened.
    if (!target.frameId) creation = createUploadSession(target.projectId);
  } finally {
    stopWatching();
  }
  // Opening the new session is a navigation of its own, caused by this
  // upload. Note the view it leaves the moment it settles, which can be long
  // before the upload ends: leaving that session and coming back meanwhile
  // is then a later navigation, as it is for a session open at the click.
  const opened = creation ? creation.opened.then(() => _openGen.value || 0) : null;
  const [result] = await uploading;
  if (!result || result.skipped) return;
  if (!result.ok) throw result.error instanceof Error ? result.error : new Error(String(result.error || ""));
  const frame = result.frameId;
  const artifactId = result.artifactId;
  if (!frame || !artifactId) return;
  // Continue in the view that opening left, if it is still on screen.
  const generation = opened ? await opened : openGen;
  // The session on screen is the one the bytes went to: the session open at
  // the click, or the first session this upload created and opened.
  const onScreen = (): boolean =>
    currentId.value === frame &&
    (target.frameId ? target.frameId === frame : openedFrameId.value === frame) &&
    uploadTarget().projectId === target.projectId &&
    (_openGen.value || 0) === generation;
  if (!onScreen()) return;
  const [{ loadArtifacts }, { presentViewer }, listed] = await Promise.all([
    import("../artifacts/load"),
    import("../artifacts/ui"),
    import("../../stores/artifacts"),
  ]);
  if (!onScreen()) return;
  await loadArtifacts(frame);
  // The list must be the one read for this session in this view.
  if (!onScreen() || listed.artifactsFrameId.value !== frame || listed.artifactsFrameGeneration.value !== generation) return;
  const rows = (listed.artifacts.value as Array<{ id: string; filename?: string | null }>) || [];
  const row = rows.find((candidate) => candidate.id === artifactId);
  if (row) presentViewer(row);
}

/** Copy keys for an import refused or stopped before anything was sent. */
const IMPORT_STOPS: Record<string, string> = {
  project_file_too_large: "importTooLarge",
  project_import_other_project: "importOpenProject",
  project_import_target_changed: "importTargetChanged",
};

let browserVersion = 0;

export async function openProjectFiles(
  projectId: string,
  projectName: string,
  startPath = "",
  startIsFile = false,
): Promise<void> {
  const mode = `project-files:${++browserVersion}:${projectId}`;
  _modalMode.value = mode;
  const modal = $("#modal");
  const modalBody = $("#modal-body");
  if (!modal || !modalBody) return;
  const title = $("#modal-title");
  if (title) title.textContent = copy("title", projectName);
  const download = $("#modal-download");
  if (download) download.style.display = "none";
  modalBody.innerHTML = "";
  modal.classList.remove("hidden");
  // UP-5: the shared modal body has no padding of its own (previews fill it
  // edge to edge), so this view brings its own: the path, note and input sat
  // flush against the border with their first character cut.
  const body = el("div", "project-files-pane");
  modalBody.appendChild(body);
  const sourcePath = el("div", "project-folder-path");
  body.appendChild(sourcePath);
  body.appendChild(el("p", "project-folder-note", copy("readOnly")));
  const toolbar = el("div", "project-folder-actions");
  const pathInput = el("input", "project-folder-input");
  pathInput.type = "text";
  pathInput.setAttribute("aria-label", copy("path"));
  pathInput.placeholder = copy("root");
  toolbar.appendChild(pathInput);
  body.appendChild(toolbar);
  const content = el("div", "project-files-content");
  content.setAttribute("aria-live", "polite");
  body.appendChild(content);
  let request = 0;
  let directory = "";
  let parentPath: string | null = null;
  // The modal is shared: the viewer's Fullscreen, Ketcher and Context usage
  // repaint and show it without a mode of their own. This dialog is open only
  // while the pane it put there is still attached.
  const open = () => _modalMode.value === mode && !modal.classList.contains("hidden") && body.isConnected;
  const active = (version: number) => open() && request === version;
  const base = `/projects/${encodeURIComponent(projectId)}`;
  // ART-3: any project file opens in the Artifact viewer -- sheets, tables,
  // images, structures -- once it is an input of the session. The bytes are
  // read through the read-only project route and handed to the ordinary
  // upload; nothing is written to the project folder.
  const importButton = (path: string): HTMLButtonElement => {
    // One status line per button: `after` moves it back into place, so a
    // further refusal rewrites it rather than stacking another copy.
    const status = el("p", "project-folder-note");
    status.setAttribute("role", "status");
    const node = button(copy("importView"), () => {
      const version = request;
      node.disabled = true;
      node.textContent = copy("importing");
      // Leaving this dialog stops the import; browsing inside it does not.
      void importProjectFile(base, path, { projectId, open }).then(
        () => { if (active(version)) closeModalEl(modal); },
        (error: unknown) => {
          if (!active(version)) return;
          node.disabled = false;
          node.textContent = copy("importView");
          const stopped = IMPORT_STOPS[String((error as { code?: unknown } | null)?.code || "")];
          status.textContent = stopped ? copy(stopped, projectName) : copy("importFailed", sessionBusyText(error) ?? apiErrorText(error));
          node.after(status);
        },
      );
    }, "solid-btn small");
    return node;
  };
  const showFile = async (path: string): Promise<void> => {
    const version = ++request;
    content.innerHTML = "";
    content.appendChild(el("div", "project-folder-note", t("common.loading")));
    try {
      const data = await api(`${base}/file?path=${encodeURIComponent(path)}`) as FilePreview;
      if (!active(version)) return;
      content.innerHTML = "";
      content.appendChild(button(copy("back"), () => { void showDirectory(directory); }));
      content.appendChild(importButton(data.path));
      content.appendChild(el("div", "project-folder-path", data.path));
      content.appendChild(el("div", "project-folder-note", copy("bytes", data.size.toLocaleString())));
      content.appendChild(el("p", "project-folder-note", copy("previewHelp")));
      if (data.truncated) content.appendChild(el("p", "project-folder-note", copy("previewLimited")));
      const rows = previewRows(data.name || data.path, data.content, data.truncated);
      // textContent only: a project HTML file is data, never executable markup.
      if (rows) renderSheet(content, rows);
      else content.appendChild(el("pre", "project-file-preview", data.content));
    } catch (error) {
      if (!active(version)) return;
      if ((error as { code?: string } | null)?.code === "binary_preview") {
        // Not a failure and nothing a retry changes: this type has no text
        // preview. It used to be a red "cannot read this path" with Retry.
        content.innerHTML = "";
        content.appendChild(button(copy("back"), () => { void showDirectory(directory); }));
        content.appendChild(el("p", "project-folder-path", path));
        content.appendChild(el("p", "project-folder-note", copy("noInlinePreview")));
        content.appendChild(importButton(path));
        return;
      }
      showError(content, error, () => { void showFile(path); });
      content.appendChild(button(copy("back"), () => { void showDirectory(directory); }));
      content.appendChild(el("p", "project-folder-path", path));
      content.appendChild(el("p", "project-folder-note", copy("previewHelp")));
    }
  };
  const showDirectory = async (path: string): Promise<void> => {
    const version = ++request;
    content.innerHTML = "";
    content.appendChild(el("div", "project-folder-note", t("common.loading")));
    try {
      const data = await api(`${base}/files?path=${encodeURIComponent(path)}`) as FolderListing;
      if (!active(version)) return;
      directory = data.path;
      parentPath = data.parent_path;
      up.disabled = parentPath === null;
      pathInput.value = directory;
      sourcePath.textContent = data.folder_path || "";
      content.innerHTML = "";
      const list = el("div", "project-folder-list");
      for (const entry of data.entries) {
        const isFolder = entry.kind === "directory";
        const row = button(entry.name + (isFolder ? "/" : ""), () => {
          if (isFolder) void showDirectory(entry.path);
          else void showFile(entry.path);
        }, "project-folder-entry");
        row.title = entry.path;
        const meta = isFolder ? "" : entryMeta(entry);
        if (meta) row.appendChild(el("span", "project-folder-meta", meta));
        list.appendChild(row);
      }
      if (!data.entries.length) list.appendChild(el("div", "project-folder-note", copy("empty")));
      content.appendChild(list);
      if (data.truncated) content.appendChild(el("p", "project-folder-note", copy("limited")));
    } catch (error) {
      if (active(version)) showError(content, error, () => { void showDirectory(path); });
    }
  };
  toolbar.appendChild(button(copy("open"), () => { void showDirectory(pathInput.value.trim()); }));
  const up = button(copy("up"), () => { if (parentPath !== null) void showDirectory(parentPath); });
  up.disabled = true;
  toolbar.appendChild(up);
  toolbar.appendChild(button(copy("refresh"), () => { void showDirectory(directory); }));
  pathInput.onkeydown = (event) => {
    // Enter that commits an IME candidate must not navigate to a partial path.
    if (event.isComposing || event.keyCode === 229) return;
    if (event.key === "Enter") {
      event.preventDefault();
      void showDirectory(pathInput.value.trim());
    }
  };
  // The Files panel's project-folder section opens here at an entry (UP-5).
  if (startIsFile && startPath) {
    const slash = startPath.lastIndexOf("/");
    directory = slash > 0 ? startPath.slice(0, slash) : "";
    await showFile(startPath);
  } else await showDirectory(startPath);
}
