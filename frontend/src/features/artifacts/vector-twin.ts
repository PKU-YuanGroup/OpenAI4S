/**
 * G-101: the PDF twin of an auto-captured figure, offered for download.
 *
 * The gateway saves a figure a Cell left open as a 200-dpi PNG and also as a
 * PDF, kept as a secondary file of the PNG's own version. The versions list
 * says which versions have it (`vector_twin`) and
 * `GET /artifacts/versions/{id}/vector` serves it. The version history row and
 * the viewer's header carry a "PDF" link to it.
 *
 * R1-UIB-20: a figure too dense for a PDF copy has none, and the versions list
 * says why (`vector_twin_omitted`: `reason` "marks" or "points", the `count`
 * the figure has and the `limit` a copy is made for). Where the link would be,
 * the viewer now says so in the page's language. Only those two reasons are
 * worded: an unknown one says nothing rather than a reason the server did not
 * give.
 */

import { copyLookup, type CopyTable } from "../../i18n/copy";
import { API } from "../ws/connect";
import { api, bytes } from "./api";
import { countText } from "./copy";
import type { ArtifactRow } from "./types";
import "./vector-twin.css";

const COPY: CopyTable = {
  en: {
    "vectorTwin.link": "PDF",
    "vectorTwin.title": "Download the vector version (PDF){0}",
    "vectorTwin.omitted.short.marks": "No PDF: {0} marks",
    "vectorTwin.omitted.short.points": "No PDF: {0} line points",
    "vectorTwin.omitted.marks":
      "No PDF version was kept: the figure draws {0} separate marks (points, markers, cells or shapes), more than the {1} a PDF copy is made for.",
    "vectorTwin.omitted.points":
      "No PDF version was kept: the figure's lines have {0} points, more than the {1} a PDF copy is made for.",
  },
  zh: {
    "vectorTwin.link": "PDF",
    "vectorTwin.title": "下载矢量版（PDF）{0}",
    "vectorTwin.omitted.short.marks": "无 PDF：{0} 个标记",
    "vectorTwin.omitted.short.points": "无 PDF：{0} 个折线点",
    "vectorTwin.omitted.marks":
      "未保留 PDF 矢量版：此图单独绘制了 {0} 个标记（散点、标记符、网格单元或图形），超过生成 PDF 副本的上限 {1} 个。",
    "vectorTwin.omitted.points": "未保留 PDF 矢量版：此图的折线共有 {0} 个点，超过生成 PDF 副本的上限 {1} 个。",
  },
};

export const vectorTwinT = copyLookup(COPY);

export type VectorTwin = { format?: unknown; size_bytes?: unknown } | null | undefined;
/** R1-ART-19: why a version has no twin; absent when it has one or on older servers. */
export type VectorTwinOmitted = { reason?: unknown; count?: unknown; limit?: unknown } | null | undefined;

export function vectorTwinUrl(versionId: string): string {
  return `${API}/artifacts/versions/${encodeURIComponent(versionId)}/vector`;
}

/** Where, under which name and with which tooltip a twin downloads; null without one. */
export function vectorTwinDownload(
  versionId: string | null | undefined,
  twin: VectorTwin,
  filename?: string | null,
): { href: string; download: string; title: string } | null {
  if (!versionId || !twin || typeof twin !== "object" || twin.format !== "pdf") return null;
  const stem = String(filename || "figure").split("/").pop()!.replace(/\.[^.]+$/, "") || "figure";
  const size = typeof twin.size_bytes === "number" ? " · " + bytes(twin.size_bytes) : "";
  return {
    href: vectorTwinUrl(versionId),
    download: stem + ".pdf",
    title: vectorTwinT("vectorTwin.title", size),
  };
}

/** A download link for a version's PDF twin, or null when it has none. */
export function vectorTwinLink(
  versionId: string | null | undefined,
  twin: VectorTwin,
  filename?: string | null,
  className = "outline-btn small",
): HTMLAnchorElement | null {
  const target = vectorTwinDownload(versionId, twin, filename);
  if (!target || typeof document === "undefined") return null;
  const link = document.createElement("a");
  link.className = className;
  link.href = target.href;
  link.textContent = vectorTwinT("vectorTwin.link");
  link.setAttribute("download", target.download);
  link.title = target.title;
  link.dataset.action = "download-vector-twin";
  return link;
}

const isCount = (n: unknown): n is number => typeof n === "number" && Number.isSafeInteger(n) && n >= 0;

/**
 * R1-UIB-20: the short label and the whole sentence saying why a version has
 * no PDF twin, or null when the server gave no reason this page can word.
 */
export function vectorTwinOmittedText(omitted: VectorTwinOmitted): { label: string; title: string } | null {
  if (!omitted || typeof omitted !== "object") return null;
  const { reason, count, limit } = omitted;
  if ((reason !== "marks" && reason !== "points") || !isCount(count) || !isCount(limit)) return null;
  return {
    label: vectorTwinT("vectorTwin.omitted.short." + reason, countText(count)),
    title: vectorTwinT("vectorTwin.omitted." + reason, countText(count), countText(limit)),
  };
}

/**
 * Where the "PDF" link would be: the short label with the sentence as its
 * tooltip, or (`full`, for a row with room) the sentence itself.
 */
export function vectorTwinOmittedNote(omitted: VectorTwinOmitted, className: string, full = false): HTMLElement | null {
  const text = vectorTwinOmittedText(omitted);
  if (!text || typeof document === "undefined") return null;
  const note = document.createElement("span");
  note.className = className + " vector-twin-omitted";
  note.textContent = full ? text.title : text.label;
  if (!full) note.title = text.title;
  return note;
}

const IMAGE = /\.(png|jpe?g|gif|webp)$/i;

/**
 * Adds the viewer's "PDF" link for an image Artifact whose shown version has
 * a twin. The versions read is asynchronous; nothing is added once `into`
 * has left the page (another Artifact is showing).
 */
type Listed = {
  version_id?: string;
  is_latest?: boolean;
  vector_twin?: VectorTwin;
  vector_twin_omitted?: VectorTwinOmitted;
};

/** version id -> its twin (or null) and why it has none: neither changes. */
const known = new Map<string, Pick<Listed, "vector_twin" | "vector_twin_omitted">>();

export async function appendVectorTwinLink(
  into: HTMLElement,
  a: ArtifactRow,
  before: Node | null = null,
): Promise<void> {
  const ct = String(a.content_type || "");
  if (!ct.startsWith("image/") && !IMAGE.test(String(a.filename || ""))) return;
  const wanted = String(a.version_id || a.latest_version_id || "");
  let row: Listed | undefined;
  if (wanted && known.has(wanted)) {
    row = { version_id: wanted, ...known.get(wanted) };
  } else {
    let body: { versions?: Listed[] } | null;
    try {
      body = (await api(`/artifacts/${encodeURIComponent(a.id)}/versions`)) as typeof body;
    } catch {
      return;
    }
    // Read defensively: a malformed list must not reject an unawaited promise.
    const versions = (Array.isArray(body?.versions) ? body!.versions : []).filter(
      (v): v is Listed => !!v && typeof v === "object",
    );
    for (const v of versions)
      if (v.version_id)
        known.set(v.version_id, { vector_twin: v.vector_twin ?? null, vector_twin_omitted: v.vector_twin_omitted ?? null });
    row = wanted ? versions.find((v) => v.version_id === wanted) : versions.find((v) => v.is_latest);
  }
  if (!into.isConnected || !row) return;
  if (into.querySelector('[data-action="download-vector-twin"]') || into.querySelector(".vector-twin-omitted")) return;
  const shown =
    vectorTwinLink(row.version_id, row.vector_twin, a.filename) ||
    vectorTwinOmittedNote(row.vector_twin_omitted, "vh-note");
  if (!shown) return;
  into.insertBefore(shown, before && before.parentNode === into ? before : null);
}

/** Test seam: forget what the versions reads said. */
export function resetVectorTwinCache(): void {
  known.clear();
}
