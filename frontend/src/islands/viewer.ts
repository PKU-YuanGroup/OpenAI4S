/**
 * Dock Viewer chrome, artifact editor, and version history.
 * Port of app.js:9430-9609 plus retrievalSourcePanel 13105-13124.
 *
 * M-03 deep-link copy + stale-version banner from F-17 are kept.
 */

import { effect } from "@preact/signals";
import { _artBust, _editing, dockArtifact } from "../stores/artifacts";
import { currentId } from "../stores/session";
import { _modalMode, provMode } from "../stores/ui";
import { abortPreviewReads, api, ApiError, apiErrorText, bytes } from "../features/artifacts/api";
import { artifactMetadataTarget, artifactMetadataUrl, artifactTabKey, artUrl, syncArtifactVersion } from "../features/artifacts/cache";
import { validateArtifactVersions } from "../features/artifacts/validation";
import { validateLineage } from "../features/execution/validation";
import { filesT } from "../features/artifacts/copy";
import { artifactDeepLinkHref, versionResolveMessage } from "../features/artifacts/deeplink";
import { loadArtifacts } from "../features/artifacts/load";
import { renderArtifactBody, setVersionHistoryOpener } from "../features/artifacts/renderers";
import { loadWorkbenchFlag, readWorkbenchFlag } from "../features/table/workbench";
import { scienceSourceStatus } from "../features/artifacts/science-results";
import { publicText } from "../features/scrub/scrub";
import { answerVersionNote, viewerVersionState } from "../features/artifacts/state";
import type { ArtifactRow } from "../features/artifacts/types";
import {
  appendVectorTwinLink,
  vectorTwinLink,
  vectorTwinOmittedNote,
  type VectorTwin,
  type VectorTwinOmitted,
} from "../features/artifacts/vector-twin";
import { closeTab, openViewer } from "../features/artifacts/ui";
import { locateInConversation } from "../features/artifacts/locate";
import { detachArtifactEditor, renderArtifactEditor } from "../features/artifacts/editor-view";
import {
  decorateViewerWithProvenance,
  renderProvenanceInto,
} from "../features/execution/provenance";
import { edacTeardown } from "../features/autocomplete/editor";
import { copyFailedText, copyText } from "../features/chrome/clipboard";
import { openModalEl } from "../features/chrome/modal";
import { askConfirm, askText } from "../features/chrome/dialog";
import { sessionBusyText } from "../features/chrome/session-busy";
import { hint, openMenu, type MenuItem } from "../features/sessions/chrome";
import { ago } from "../features/sessions/dom";
import { $, el, ghostIconBtn, icon } from "./dom";
import { callWindow, translate } from "./host";
import { molTeardown } from "./mol";
import { cloudT, exportToCloud } from "../features/cloud/export";

type DiffPanel = HTMLElement & { _diffRequest?: number };

type VersionRow = {
  version_id: string;
  ordinal?: number;
  is_latest?: boolean;
  size_bytes?: number;
  created_at?: string;
  /** P1-2: false when the exact read cannot serve this version; absent on older servers. */
  snapshot_available?: boolean;
  retrieval_source?: Record<string, unknown>;
  /** G-101: an auto-captured figure's PDF twin; absent on older servers. */
  vector_twin?: VectorTwin;
  /** R1-ART-19: why it has none, when it was too dense for one. */
  vector_twin_omitted?: VectorTwinOmitted;
};

const RETRIEVAL_FIELD_ORDER = [
  "database",
  "source",
  "retrieved_at",
  "request_url",
  "query",
  "normalization_version",
  "response_sha256",
  "record_count",
];

export function retrievalSourcePanel(src: Record<string, unknown>): HTMLElement {
  const box = el("div", "ver-src");
  box.appendChild(el("div", "ver-src-head", translate("versions.retrievalSource")));
  // A withheld digest says so instead of rendering marker text a reader cannot
  // interpret; conflicts and normalized legacy aliases are named explicitly
  // rather than silently resolved.
  // F13/S1: `scienceSourceStatus` reads the projection's `alias_conflicts`
  // (sorted canonical field names) and its earlier spellings.
  const status = scienceSourceStatus(src);
  const conflicts = status.conflicts;
  RETRIEVAL_FIELD_ORDER.forEach((field) => {
    if (field === "response_sha256") {
      // Say which digest this is: the retrieval response recorded in the
      // source, not the Artifact file's own checksum. For a dataset source the
      // digest is of the metadata response, which has its own longer label.
      const label = src.dataset
        ? filesT("versions.datasetMetadataFingerprint")
        : filesT("science.field.responseSha256");
      if (status.digestHidden) {
        const row = el("div", "ver-src-row");
        row.appendChild(el("span", "ver-src-k", label));
        row.appendChild(el("span", "ver-src-v", filesT("science.responseHidden")));
        box.appendChild(row);
        box.appendChild(el("div", "ver-src-note", filesT("science.responseHiddenNote")));
        return;
      }
      if (!status.digest) return;
      const row = el("div", "ver-src-row");
      row.appendChild(el("span", "ver-src-k", label));
      row.appendChild(el("span", "ver-src-v", status.digest));
      box.appendChild(row);
      return;
    }
    if (src[field] === undefined || src[field] === null || src[field] === "") return;
    const row = el("div", "ver-src-row");
    row.appendChild(el("span", "ver-src-k", field));
    const value = typeof src[field] === "string" ? publicText(src[field], 2000) : String(src[field]);
    row.appendChild(el("span", "ver-src-v", value));
    box.appendChild(row);
  });
  if (status.aliases.length) {
    box.appendChild(el("div", "ver-src-note", filesT("science.aliasNote", status.aliases.join(", "))));
  }
  if (conflicts.length) {
    box.appendChild(el("div", "ver-src-note", filesT("science.conflictNote", conflicts.join(", "))));
  }
  if (src.dataset && typeof src.dataset === "object" && !Array.isArray(src.dataset)) {
    const dataset = src.dataset as Record<string, unknown>;
    const section = el("div", "ver-src-dataset");
    section.appendChild(el("div", "ver-src-head", filesT("versions.datasetSource")));
    section.appendChild(el("div", "ver-src-note", filesT("versions.datasetRecordedNote")));
    const fields: Array<[string, string]> = [
      ["title", filesT("versions.datasetTitle")],
      ["record_id", filesT("versions.datasetRecord")],
      ["record_doi", filesT("versions.datasetRecordDoi")],
      ["concept_doi", filesT("versions.datasetConceptDoi")],
      ["version", filesT("versions.datasetVersion")],
      ["record_url", filesT("versions.datasetRecordUrl")],
      ["file_key", filesT("versions.datasetFile")],
      ["declared_license", filesT("versions.datasetLicense")],
      ["access_right", filesT("versions.datasetAccess")],
      ["declared_size_bytes", filesT("versions.datasetDeclaredSize")],
      ["declared_checksum", filesT("versions.datasetDeclaredChecksum")],
      ["downloaded_bytes", filesT("versions.datasetRecordedSize")],
      ["local_sha256", filesT("versions.datasetRecordedHash")],
      ["file_verification", filesT("versions.datasetRecordedCheck")],
    ];
    fields.forEach(([field, label]) => {
      if (!(field in dataset)) return;
      const value = dataset[field];
      if (value !== null && typeof value !== "string" && typeof value !== "number") return;
      if (typeof value === "number" && !Number.isFinite(value)) return;
      const row = el("div", "ver-src-row");
      row.appendChild(el("span", "ver-src-k", label));
      const rendered = value === null || value === ""
        ? filesT(field === "file_verification"
          ? "versions.datasetVerificationUnknown"
          : "versions.datasetUnknown")
        : field === "file_verification" && value === "size_and_source_checksum_verified"
          ? filesT("versions.datasetChecksMatched")
          : field === "file_verification" && value === "not_downloaded"
            ? filesT("versions.datasetNotDownloaded")
          : field === "file_key" && typeof value === "string" && value !== value.trim()
            ? JSON.stringify(value)
            : String(value);
      let valueNode: HTMLElement = el("span", "ver-src-v", rendered);
      if (field === "record_url" && typeof value === "string" &&
          !(Array.isArray(dataset.truncated_fields) && dataset.truncated_fields.includes(field)) &&
          !(Array.isArray(dataset.redacted_fields) && dataset.redacted_fields.includes(field))) {
        try {
          const url = new URL(value);
          if (["https:", "http:"].includes(url.protocol) && !url.username && !url.password) {
            const link = el("a", "ver-src-v", rendered) as HTMLAnchorElement;
            link.href = url.href;
            link.target = "_blank";
            link.rel = "noopener noreferrer";
            valueNode = link;
          }
        } catch { /* Keep an invalid recorded URL as text. */ }
      }
      row.appendChild(valueNode);
      section.appendChild(row);
    });
    if (Array.isArray(dataset.truncated_fields) && dataset.truncated_fields.length) {
      // Name a clipped field by the label its row carries, not its wire key.
      const labels = new Map(fields);
      const clipped = dataset.truncated_fields.map((field) => labels.get(String(field)) ?? String(field));
      section.appendChild(el("div", "ver-src-note", translate("versions.retrievalTruncated", clipped.join(", "))));
    }
    if (typeof dataset.undisclosed_field_count === "number" && dataset.undisclosed_field_count > 0)
      section.appendChild(el("div", "ver-src-note", translate("versions.retrievalWithheld", dataset.undisclosed_field_count)));
    box.appendChild(section);
  }
  if (Array.isArray(src.truncated_fields) && src.truncated_fields.length) {
    box.appendChild(
      el(
        "div",
        "ver-src-note",
        translate("versions.retrievalTruncated", (src.truncated_fields as unknown[]).join(", ")),
      ),
    );
  }
  if (src.undisclosed_field_count) {
    box.appendChild(
      el("div", "ver-src-note", translate("versions.retrievalWithheld", src.undisclosed_field_count)),
    );
  }
  return box;
}

/**
 * app.js:9458-9461. ART-11: a gzip stream or an Office Open XML zip is a
 * binary container (`…openxmlformats…` contains "xml"); the server refuses a
 * text save over one, so the editor is not offered.
 */
export function isTextEditable(a: ArtifactRow | null | undefined): boolean {
  if (!a) return false;
  const nm = (a.filename || "").toLowerCase();
  const ct = a.content_type || "";
  if (ct.startsWith("image/") || /\.(png|jpe?g|gif|webp|svg|pdb|cif|mol|mol2|sdf|xyz|pdf)$/i.test(nm))
    return false;
  if (/\.(gz|gzip|tgz|xlsx)$/i.test(nm) || /gzip|openxmlformats/i.test(ct)) return false;
  return (
    /\.(md|markdown|txt|log|csv|tsv|json|py|js|ts|fasta|fa|nwk|treefile|xml|ya?ml|sh|r|tex|html?|css)$/i.test(
      nm,
    ) ||
    ct.startsWith("text/") ||
    /json|csv|xml|javascript/.test(ct)
  );
}

/** app.js:9430-9435 */
export function openArtifact(a: ArtifactRow): void {
  if (typeof document === "undefined") return;
  const title = $("#modal-title");
  if (title) title.textContent = a.filename || translate("modal.title.preview");
  const dl = $("#modal-download") as HTMLAnchorElement | null;
  if (dl) {
    dl.style.display = "";
    dl.href = artUrl(a);
    dl.setAttribute("download", a.filename || "artifact");
  }
  const body = $("#modal-body");
  if (body) renderArtifactBody(body, a);
  openModalEl($("#modal"));
}

/**
 * Copy the Viewer deep link. A refused write puts the link in the status
 * line to copy by hand, instead of claiming a copy nobody made.
 */
async function copyDeepLink(a: ArtifactRow): Promise<boolean> {
  // ART-12: the whole URL, host and port included, so it opens when pasted
  // into an address bar or a note; it was a bare `/projects/…?artifact=…`.
  const href = absoluteLink(artifactDeepLinkHref(a.id, a._exactVersion ? a.version_id : null));
  if (await copyText(href)) return true;
  hint(copyFailedText() + " " + href, true);
  return false;
}

export function editArtifact(a: ArtifactRow): void {
  if (a._exactVersion || !isTextEditable(a)) return;
  _editing.value = a.id;
  renderViewer();
}

/** An app-relative link as a full URL; unchanged where the origin is unknown. */
export function absoluteLink(href: string): string {
  try {
    const origin = typeof location !== "undefined" ? location.origin : "";
    return origin && origin !== "null" ? new URL(href, origin).href : href;
  } catch {
    return href;
  }
}

async function renameArtifact(a: ArtifactRow): Promise<void> {
  const name = await askText(filesT("artifact.rename.promptFile"), a.filename || "");
  if (!name || name === a.filename) return;
  try {
    // ART-12: the server renames the workspace file too, keeps the extension
    // when none was typed, and refuses a name another file already uses.
    const result = (await api(`/artifacts/${a.id}/rename`, {
      method: "PATCH",
      body: JSON.stringify({ filename: name }),
    })) as { filename?: unknown; moved?: unknown } | null;
    const stored = result && typeof result.filename === "string" && result.filename ? result.filename : name;
    a.filename = stored;
    if (currentId.value) void loadArtifacts(currentId.value);
    renderViewer();
    hint(filesT(result && result.moved === false ? "artifact.rename.metaOnly" : "artifact.rename.moved", stored));
  } catch (e) {
    if (e instanceof ApiError && e.code === "artifact_exists") {
      hint(filesT("artifact.rename.exists", name), true);
      return;
    }
    hint(translate("toast.renameFailed", sessionBusyText(e) ?? apiErrorText(e)), true);
  }
}

async function deleteArtifact(a: ArtifactRow): Promise<void> {
  const ok = await askConfirm(translate("artifact.delete.confirm"), {
    danger: true,
    okLabel: translate("common.delete"),
  });
  if (!ok) return;
  try {
    await api(`/artifacts/${a.id}`, { method: "DELETE" });
    closeTab(artifactTabKey(a));
    if (currentId.value) void loadArtifacts(currentId.value);
    hint(translate("artifact.deleted", a.filename || ""));
  } catch (e) {
    hint(translate("toast.deleteFailed", sessionBusyText(e) ?? apiErrorText(e)), true);
  }
}

async function setArtPriority(a: ArtifactRow, p: number, closeAfter?: boolean): Promise<void> {
  try {
    await api(`/artifacts/${a.id}/priority`, { method: "POST", body: JSON.stringify({ priority: p }) });
    a.priority = p;
    hint(p > 0 ? translate("artifact.starred") : p < 0 ? translate("artifact.hidden") : translate("artifact.unstarred"));
    if (currentId.value) void loadArtifacts(currentId.value);
    if (closeAfter && dockArtifact.value === a) closeTab(artifactTabKey(a));
  } catch (e) {
    hint(translate("artifact.priority.err", apiErrorText(e)), true);
  }
}

async function exportMetadata(a: ArtifactRow): Promise<void> {
  try {
    const target = artifactMetadataTarget({ ...a });
    const [versions, lineage] = await Promise.all([
      api(`/artifacts/${encodeURIComponent(target.id)}/versions`).then((value) => validateArtifactVersions(value, target.id)),
      api(artifactMetadataUrl(target, "lineage")).then((value) => validateLineage(value, target)),
    ]);
    const meta = {
      id: target.id,
      version_id: target._exactVersion ? target.version_id : null,
      filename: target.filename,
      content_type: target.content_type,
      size_bytes: target.size_bytes,
      priority: target.priority || 0,
      versions,
      lineage,
    };
    const blob = new Blob([JSON.stringify(meta, null, 2)], { type: "application/json" });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = (target.filename || "artifact") + ".metadata.json";
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 2000);
    hint(translate("artifact.metadataExported"));
  } catch (e) {
    hint(translate("toast.exportFailed", apiErrorText(e)), true);
  }
}

function artifactMenu(anchor: Element, a: ArtifactRow): void {
  const starred = (a.priority || 0) > 0;
  const items: MenuItem[] = [
    { label: translate("menu.versionHistory"), icon: "clock", onClick: () => void showVersions(a) },
    { label: translate("menu.provenance"), icon: "provenance", onClick: () => callWindow("showProvenance", a) },
    // G-110: back to the step that produced this version (or the answer that links it).
    { label: filesT("artifact.locate"), icon: "message-square", onClick: () => void locateInConversation(a) },
    { sep: true },
    {
      label: starred ? translate("menu.unstar") : translate("menu.star"),
      icon: "star",
      onClick: () => void setArtPriority(a, starred ? 0 : 1),
    },
    // Hiding is reversible (ART-12): a hidden file offers to come back. The
    // copy-link item was a second copy of the header's button; one remains.
    (a.priority || 0) < 0
      ? { label: filesT("artifact.unhide"), icon: "eye", onClick: () => void setArtPriority(a, 0) }
      : { label: translate("menu.hideFromList"), icon: "eye-off", onClick: () => void setArtPriority(a, -1, true) },
    {
      label: translate("common.edit"),
      icon: "pencil",
      onClick: () => {
        if (a._exactVersion) hint(filesT("artifact.editPinned"));
        else if (isTextEditable(a)) editArtifact(a);
        else hint(translate("artifact.notEditable"));
      },
    },
    { label: translate("folder.menu.rename"), icon: "pencil", onClick: () => void renameArtifact(a) },
    { label: translate("menu.exportMetadata"), icon: "file-text", onClick: () => void exportMetadata(a) },
    // G-84: this exact version to the S3-compatible bucket set up in Settings → Storage.
    { label: cloudT("cloud.export"), icon: "cloud-upload", onClick: () => void exportToCloud(a, hint) },
    { sep: true },
    { label: translate("common.delete"), icon: "trash-2", danger: true, onClick: () => void deleteArtifact(a) },
  ];
  openMenu(anchor, items);
}

async function renderArtifactVersionDiff(
  panel: DiffPanel,
  a: ArtifactRow,
  fromVersion: string,
  toVersion: string,
  fromOrdinal: unknown,
  toOrdinal: unknown,
): Promise<void> {
  const request = (panel._diffRequest = (panel._diffRequest || 0) + 1);
  panel.classList.remove("hidden");
  panel.innerHTML = "";
  panel.appendChild(el("div", "ver-diff-title", translate("versions.diff.title", fromOrdinal, toOrdinal)));
  const status = el("div", "dock-empty", translate("versions.diff.loading"));
  panel.appendChild(status);
  try {
    const query = `from=${encodeURIComponent(fromVersion)}&to=${encodeURIComponent(toVersion)}`;
    const payload = (await api(`/artifacts/${encodeURIComponent(a.id)}/diff?${query}`)) as {
      diff?: string;
      changed?: boolean;
    };
    if (panel._diffRequest !== request) return;
    status.remove();
    const raw = String((payload && payload.diff) || "");
    if (!raw || (payload && payload.changed === false)) {
      panel.appendChild(el("div", "dock-empty", translate("versions.diff.empty")));
      return;
    }
    const limit = 200000,
      pre = el("pre", "ver-diff-body");
    // The unified diff is untrusted Artifact content. textContent keeps file
    // bytes inert even when they contain HTML/script syntax.
    pre.textContent = raw.slice(0, limit);
    panel.appendChild(pre);
    if (raw.length > limit)
      panel.appendChild(el("div", "ver-diff-note", translate("versions.diff.truncated", limit)));
  } catch (error) {
    if (panel._diffRequest !== request) return;
    status.textContent = translate("versions.diff.err", apiErrorText(error));
    status.classList.add("error");
  }
}

export async function showVersions(a: ArtifactRow): Promise<void> {
  if (typeof document === "undefined") return;
  _modalMode.value = "versions:" + a.id;
  const title = $("#modal-title");
  if (title) title.textContent = translate("versions.modal.title", a.filename || "");
  const dl = $("#modal-download");
  if (dl) dl.style.display = "none";
  const body = $("#modal-body");
  if (!body) return;
  body.innerHTML = "";
  // The modal body is shared: another artifact's versions, the fullscreen
  // preview, Ketcher and the project view all clear it and paint their own.
  // A read paints only while a node this view put there is still attached,
  // so A's late list cannot land in B's modal (where "Restore" acts on A).
  let shown: HTMLElement = el("div", "dock-empty", translate("common.loading"));
  body.appendChild(shown);
  openModalEl($("#modal"));
  const render = async (): Promise<void> => {
    const owner = shown;
    let d: { versions?: VersionRow[] } | null = null;
    try {
      // The diff button below needs the workbench flag, which only the
      // Notebook used to read (SCI-31); read it alongside the versions.
      [d] = (await Promise.all([api(`/artifacts/${a.id}/versions`), loadWorkbenchFlag()])) as [
        { versions?: VersionRow[] },
        boolean,
      ];
    } catch (e) {
      if (!owner.isConnected) return;
      body.textContent = translate("versions.load.err", (e as { message?: string }).message || String(e));
      return;
    }
    if (!owner.isConnected) return;
    const vs = (d && d.versions) || [];
    body.innerHTML = "";
    const wrap = el("div", "ver-list"),
      diffPanel = el("section", "ver-diff hidden") as DiffPanel;
    if (!vs.length) wrap.appendChild(el("div", "dock-empty", translate("versions.empty")));
    vs.forEach((v) => {
      const row = el("div", "ver-row" + (v.is_latest ? " current" : ""));
      const info = el("div", "ver-info");
      const vt = el("div", "ver-title");
      vt.appendChild(el("span", "ver-ord", "v" + v.ordinal));
      if (v.is_latest) vt.appendChild(el("span", "ver-badge", translate("cust.models.activePill")));
      info.appendChild(vt);
      info.appendChild(el("div", "ver-meta", (bytes(v.size_bytes) || "") + " · " + ago(v.created_at)));
      row.appendChild(info);
      const acts = el("div", "ver-acts");
      if (v.snapshot_available === false) {
        // P1-2: the exact read serves only a verified snapshot; a View link
        // here would open a 404. The Files tab still opens the current file.
        acts.appendChild(el("span", "ver-meta", filesT("versions.snapshotUnavailable")));
      } else {
        const view = el("a", "outline-btn small", translate("common.view"));
        view.href = artUrl({ id: a.id, version_id: v.version_id, _exactVersion: true });
        view.target = "_blank";
        acts.appendChild(view);
      }
      const pdf = vectorTwinLink(v.version_id, v.vector_twin, a.filename);
      if (pdf) acts.appendChild(pdf);
      else {
        // R1-UIB-20: a figure too dense for a PDF copy says so, and why.
        const omitted = vectorTwinOmittedNote(v.vector_twin_omitted, "ver-meta", true);
        if (omitted) info.appendChild(omitted);
      }
      // Version diffs are served only by the Stage 9 workbench routes; with
      // the flag off every comparison answered 403 "artifact workbench is
      // disabled", so the button is not offered at all (ART-3).
      const previous =
        isTextEditable(a) && readWorkbenchFlag()
          ? vs.find((candidate) => Number(candidate.ordinal) === Number(v.ordinal) - 1)
          : null;
      if (previous) {
        const compare = el(
          "button",
          "outline-btn small",
          translate("versions.diff", previous.ordinal, v.ordinal),
        );
        compare.dataset.action = "compare-artifact-versions";
        compare.onclick = () =>
          void renderArtifactVersionDiff(
            diffPanel,
            a,
            previous.version_id,
            v.version_id,
            previous.ordinal,
            v.ordinal,
          );
        acts.appendChild(compare);
      }
      if (!v.is_latest) {
        const rb = el("button", "solid-btn small", translate("versions.restore"));
        let refusal: HTMLElement | null = null;
        rb.onclick = async () => {
          if (refusal) refusal.remove();
          refusal = null;
          rb.disabled = true;
          rb.textContent = translate("versions.restoring");
          try {
            const restored = (await api(`/artifacts/${a.id}/versions/${v.version_id}/restore`, {
              method: "POST",
            })) as { artifact?: ArtifactRow } | null;
            syncArtifactVersion((restored && restored.artifact) || { id: a.id, version_id: v.version_id }, true);
            hint(translate("versions.restored", v.ordinal));
            _artBust.value = { ..._artBust.value, [a.id]: Date.now() };
            if (currentId.value) void loadArtifacts(currentId.value);
            const docked = dockArtifact.value as ArtifactRow | null;
            if (docked && docked.id === a.id) {
              if (provMode.value) callWindow("showProvenance", docked);
              else renderViewer();
            }
            void render();
          } catch (e) {
            rb.disabled = false;
            rb.textContent = translate("versions.restore");
            const why = translate("versions.restore.err", sessionBusyText(e) ?? apiErrorText(e));
            // This dialog covers the session's status line, so while it is open
            // the reason goes beside the button that was pressed.
            if (row.isConnected && !$("#modal")?.classList.contains("hidden")) {
              refusal = el("div", "ver-meta ver-refusal", why);
              refusal.setAttribute("role", "alert");
              info.appendChild(refusal);
            } else hint(why, true);
          }
        };
        acts.appendChild(rb);
      }
      row.appendChild(acts);
      wrap.appendChild(row);
      // Where this version's data came from, when it came from anywhere. The
      // envelope has been recorded on every retrieved version since retrieval
      // provenance existed and read by nothing, so a figure built on a live
      // API fetch looked exactly like one computed from thin air. Read-only,
      // and already allowlisted, bounded and redacted by the server -- the
      // client renders what it is given and derives nothing.
      if (v.retrieval_source) wrap.appendChild(retrievalSourcePanel(v.retrieval_source));
    });
    body.appendChild(wrap);
    body.appendChild(diffPanel);
    shown = wrap;
  };
  void render();
}

/**
 * ART-5: opened from an answer, and the file has newer versions than that
 * answer. Says so and offers the version that was current then. Painted on
 * its own, so the preview already on screen is not read again.
 */
let paintedAnswerNote: HTMLElement | null = null;

export function paintAnswerNote(): void {
  if (typeof document === "undefined") return;
  const v = document.getElementById("dock-viewer");
  if (!v) return;
  if (paintedAnswerNote) paintedAnswerNote.remove();
  paintedAnswerNote = null;
  const note = answerVersionNote.value;
  const a = dockArtifact.value as ArtifactRow | null;
  if (!note || !a || a.id !== note.artifactId || a._exactVersion) return;
  const box = el("div", "files-version-error viewer-answer-note");
  box.setAttribute("role", "status");
  box.appendChild(el("span", null, filesT("viewer.answer.newer", note.newer)));
  const open = el("button", "outline-btn small", filesT("viewer.answer.open"));
  open.setAttribute("type", "button");
  open.onclick = () => {
    void openViewer({ ...a, version_id: note.versionId, _exactVersion: false });
  };
  box.appendChild(open);
  v.insertBefore(box, v.firstChild);
  paintedAnswerNote = box;
}

setVersionHistoryOpener((a) => void showVersions(a));
effect(() => {
  answerVersionNote.value;
  paintAnswerNote();
});

export function renderViewer(): void {
  paintViewer();
  paintAnswerNote();
}

/** app.js:9438-9456 plus F-17 M-03 version banner / deep-link copy. */
function paintViewer(): void {
  if (typeof document === "undefined") return;
  const a = dockArtifact.value as ArtifactRow | null;
  const v = document.getElementById("dock-viewer");
  if (!v) return;
  abortPreviewReads(v);
  molTeardown(v);
  edacTeardown();
  detachArtifactEditor();
  v.innerHTML = "";
  if (!a) {
    v.appendChild(el("div", "dock-empty", translate("viewer.empty")));
    return;
  }
  const banner = versionResolveMessage(viewerVersionState.value);
  if (banner) {
    v.appendChild(el("div", "files-version-error", banner));
    if (viewerVersionState.value?.status === "stale" || viewerVersionState.value?.status === "not-found") {
      return;
    }
  }
  const head = el("div", "viewer-head");
  head.appendChild(el("div", "vh-name", a.filename || "artifact"));
  const acts = el("div", "vh-acts");
  const copy = el("button", "outline-btn small", filesT("files.deeplink.copy"));
  copy.onclick = () => {
    void copyDeepLink(a).then((ok) => {
      if (ok) copy.textContent = filesT("files.deeplink.copied");
    });
  };
  const menuBtn = ghostIconBtn("more-vertical", translate("viewer.act.more"));
  menuBtn.onclick = () => artifactMenu(menuBtn, a);
  acts.appendChild(menuBtn);
  acts.appendChild(copy);
  // A pinned tab shows immutable bytes; `/edit` always writes the head, so an
  // editor seeded from an older version would silently supersede newer ones.
  if (!provMode.value && !a._exactVersion && isTextEditable(a)) {
    const editBtn = ghostIconBtn("pencil", translate("common.edit"));
    editBtn.onclick = () => editArtifact(a);
    acts.appendChild(editBtn);
  }
  const maxBtn = ghostIconBtn("maximize-2", translate("viewer.act.fullscreen"));
  maxBtn.onclick = () => openArtifact(a);
  const dl = el("a", "icon-ghost") as HTMLAnchorElement;
  dl.innerHTML = icon("download", 16);
  dl.href = artUrl(a);
  dl.setAttribute("download", a.filename || "artifact");
  dl.title = translate("common.download");
  const closeBtn = ghostIconBtn("x", translate("common.close"));
  closeBtn.onclick = () => {
    if (provMode.value) {
      provMode.value = false;
      renderViewer();
    } else closeTab(artifactTabKey(a));
  };
  acts.appendChild(maxBtn);
  acts.appendChild(dl);
  acts.appendChild(closeBtn);
  void appendVectorTwinLink(acts, a, closeBtn);
  head.appendChild(acts);
  v.appendChild(head);
  if (provMode.value) {
    renderProvenanceInto(v, a);
    decorateViewerWithProvenance();
    return;
  }
  const body = el("div", "viewer-body");
  v.appendChild(body);
  if (_editing.value === a.id && !a._exactVersion) {
    const sessionId = currentId.value || "";
    const artifactId = a.id;
    const active = () => {
      const current = dockArtifact.value as ArtifactRow | null;
      return currentId.value === sessionId && current?.id === artifactId &&
        !current?._exactVersion && _editing.value === artifactId;
    };
    renderArtifactEditor(body, a, {
      sessionId,
      active,
      close: () => { _editing.value = null; renderViewer(); },
      reload: () => {
        // A new load resolves the current head. Never reuse the stale baseline.
        const current = dockArtifact.value;
        if (current) dockArtifact.value = { ...current, version_id: undefined, latest_version_id: undefined };
        renderViewer();
      },
      saved: (versionId) => {
        syncArtifactVersion({ id: artifactId, version_id: versionId }, true);
        _editing.value = null;
        _artBust.value = { ..._artBust.value, [artifactId]: Date.now() };
        hint(translate("artifact.saved", a.filename || ""));
        if (sessionId) void loadArtifacts(sessionId);
        // The lineage cache is keyed on the pre-save row, so renderViewer on
        // its own repaints the previous version's provenance. Only
        // showProvenance bumps _lineageReq and starts a fresh read.
        if (provMode.value) callWindow("showProvenance", dockArtifact.value || a);
        else renderViewer();
      },
      latest: (row) => { void openViewer(row); },
    });
  } else renderArtifactBody(body, a);
  decorateViewerWithProvenance();
}
