/**
 * G-84: "Export to cloud storage" from an Artifact's menu. Starts the export
 * of the exact version the viewer shows (`POST /object-storage/exports`),
 * shows its progress in the shared modal, and ends with the object's
 * `s3://` address and a presigned link (seven days) to open or copy.
 */
import { copyLookup } from "../../i18n/copy";
import { api, apiErrorText } from "../artifacts/api";
import type { ArtifactRow } from "../artifacts/types";
import { copyText } from "../chrome/clipboard";
import { openModalEl } from "../chrome/modal";
import { formatBytes } from "../compute/monitor";
import "./cloud.css";

export const cloudT = copyLookup({
  zh: {
    "cloud.export": "导出到云存储",
    "cloud.title": "导出到云存储",
    "cloud.progress": "正在上传 {0}：{1} / {2}",
    "cloud.done": "已上传到 {0}",
    "cloud.open": "打开链接（7 天内有效）",
    "cloud.copy": "复制链接",
    "cloud.copied": "已复制",
    "cloud.failed": "导出失败：{0}",
    "cloud.notSetUp": "还没有设置云存储：在 设置 → 存储 → 云存储 中填写。",
    "cloud.noVersion": "这个产物还没有可导出的版本。",
  },
  en: {
    "cloud.export": "Export to cloud storage",
    "cloud.title": "Export to cloud storage",
    "cloud.progress": "Uploading {0}: {1} of {2}",
    "cloud.done": "Uploaded to {0}",
    "cloud.open": "Open link (valid for 7 days)",
    "cloud.copy": "Copy link",
    "cloud.copied": "Copied",
    "cloud.failed": "The export failed: {0}",
    "cloud.notSetUp": "Cloud storage is not set up: fill it in under Settings → Storage → Cloud storage.",
    "cloud.noVersion": "This artifact has no version to export yet.",
  },
});

export type ExportView = {
  id: string;
  state: "running" | "done" | "failed";
  bytes_sent: number;
  total: number;
  filename: string;
  object_uri: string;
  url: string;
  error: string;
};

export function parseExport(raw: unknown): ExportView | null {
  const row = raw && typeof raw === "object" ? (raw as Record<string, unknown>) : null;
  if (!row || typeof row.id !== "string") return null;
  const num = (v: unknown) => (typeof v === "number" && Number.isFinite(v) ? v : 0);
  const str = (v: unknown) => (typeof v === "string" ? v : "");
  const state = row.state === "done" || row.state === "failed" ? row.state : "running";
  return {
    id: row.id,
    state,
    bytes_sent: num(row.bytes_sent),
    total: num(row.total),
    filename: str(row.filename),
    object_uri: str(row.object_uri),
    url: /^https?:\/\//i.test(str(row.url)) ? str(row.url) : "",
    error: str(row.error),
  };
}

/** Paint one state of the export into `panel` (plain DOM: the modal is shared). */
export function paintExport(panel: HTMLElement, view: ExportView, doc: Document = document): void {
  panel.textContent = "";
  const line = doc.createElement("div");
  line.className = "cloud-line";
  line.setAttribute("role", "status");
  panel.appendChild(line);
  if (view.state === "failed") {
    line.className += " err";
    line.textContent = cloudT("cloud.failed", view.error || "?");
    return;
  }
  if (view.state === "running") {
    line.textContent = cloudT("cloud.progress", view.filename, formatBytes(view.bytes_sent), formatBytes(view.total));
    const bar = doc.createElement("progress");
    bar.className = "cloud-progress";
    bar.max = Math.max(1, view.total);
    bar.value = Math.min(view.bytes_sent, view.total);
    panel.appendChild(bar);
    return;
  }
  line.textContent = cloudT("cloud.done", view.object_uri);
  if (!view.url) return;
  const actions = doc.createElement("div");
  actions.className = "cloud-actions";
  const link = doc.createElement("a");
  link.className = "solid-btn small";
  link.href = view.url;
  link.target = "_blank";
  link.rel = "noopener noreferrer";
  link.textContent = cloudT("cloud.open");
  const copy = doc.createElement("button");
  copy.type = "button";
  copy.className = "outline-btn small";
  copy.textContent = cloudT("cloud.copy");
  copy.onclick = () => {
    void copyText(view.url).then((ok) => {
      if (ok) copy.textContent = cloudT("cloud.copied");
    });
  };
  actions.appendChild(link);
  actions.appendChild(copy);
  panel.appendChild(actions);
}

export type ExportDeps = {
  post: (versionId: string) => Promise<unknown>;
  read: (id: string) => Promise<unknown>;
  wait: (ms: number) => Promise<void>;
  show: (title: string) => HTMLElement | null;
  hint: (text: string, err?: boolean) => void;
  /** The document the panel is painted with (tests pass their own). */
  doc?: Document;
};

function showInModal(title: string): HTMLElement | null {
  if (typeof document === "undefined") return null;
  const heading = document.getElementById("modal-title");
  if (heading) heading.textContent = title;
  const download = document.getElementById("modal-download") as HTMLElement | null;
  if (download) download.style.display = "none";
  const body = document.getElementById("modal-body");
  if (!body) return null;
  body.textContent = "";
  const panel = document.createElement("div");
  panel.className = "cloud-export";
  body.appendChild(panel);
  openModalEl(document.getElementById("modal"));
  return panel;
}

const defaultDeps = (hint: (text: string, err?: boolean) => void): ExportDeps => ({
  post: (versionId) => api("/object-storage/exports", { method: "POST", body: JSON.stringify({ version_id: versionId }) }),
  read: (id) => api(`/object-storage/exports/${id}`),
  wait: (ms) => new Promise((resolve) => setTimeout(resolve, ms)),
  show: showInModal,
  hint,
});

/** Export the version `a` shows; resolves with the last state seen. */
export async function exportToCloud(
  a: ArtifactRow,
  hint: (text: string, err?: boolean) => void,
  deps: ExportDeps = defaultDeps(hint),
): Promise<ExportView | null> {
  const versionId = String(a.version_id || a.latest_version_id || "");
  if (!versionId) {
    deps.hint(cloudT("cloud.noVersion"), true);
    return null;
  }
  let view: ExportView | null;
  try {
    view = parseExport(await deps.post(versionId));
  } catch (error) {
    const code = (error as { code?: string } | null)?.code;
    deps.hint(code === "object_storage_not_configured" ? cloudT("cloud.notSetUp") : cloudT("cloud.failed", apiErrorText(error)), true);
    return null;
  }
  if (!view) return null;
  const panel = deps.show(cloudT("cloud.title"));
  while (true) {
    if (panel) paintExport(panel, view, deps.doc);
    if (view.state !== "running") return view;
    await deps.wait(500);
    try {
      view = parseExport(await deps.read(view.id)) || view;
    } catch (error) {
      view = { ...view, state: "failed", error: apiErrorText(error) };
    }
  }
}
