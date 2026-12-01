/**
 * G-101: the PDF twin of an auto-captured figure, offered for download.
 *
 * The gateway saves a figure a Cell left open as a 200-dpi PNG and also as a
 * PDF, kept as a secondary file of the PNG's own version. The versions list
 * says which versions have it (`vector_twin`) and
 * `GET /artifacts/versions/{id}/vector` serves it. The version history row and
 * the viewer's header carry a "PDF" link to it.
 */

import { copyLookup, type CopyTable } from "../../i18n/copy";
import { API } from "../ws/connect";
import { api, bytes } from "./api";
import type { ArtifactRow } from "./types";

const COPY: CopyTable = {
  en: {
    "vectorTwin.link": "PDF",
    "vectorTwin.title": "Download the vector version (PDF){0}",
  },
  zh: {
    "vectorTwin.link": "PDF",
    "vectorTwin.title": "下载矢量版（PDF）{0}",
  },
};

export const vectorTwinT = copyLookup(COPY);

export type VectorTwin = { format?: unknown; size_bytes?: unknown } | null | undefined;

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

const IMAGE = /\.(png|jpe?g|gif|webp)$/i;

/**
 * Adds the viewer's "PDF" link for an image Artifact whose shown version has
 * a twin. The versions read is asynchronous; nothing is added once `into`
 * has left the page (another Artifact is showing).
 */
type Listed = { version_id?: string; is_latest?: boolean; vector_twin?: VectorTwin };

/** version id -> its twin (or null): a version's twin never changes. */
const known = new Map<string, VectorTwin>();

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
    row = { version_id: wanted, vector_twin: known.get(wanted) };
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
    for (const v of versions) if (v.version_id) known.set(v.version_id, v.vector_twin ?? null);
    row = wanted ? versions.find((v) => v.version_id === wanted) : versions.find((v) => v.is_latest);
  }
  if (!into.isConnected || !row) return;
  const link = vectorTwinLink(row.version_id, row.vector_twin, a.filename);
  if (!link || into.querySelector('[data-action="download-vector-twin"]')) return;
  into.insertBefore(link, before && before.parentNode === into ? before : null);
}

/** Test seam: forget what the versions reads said. */
export function resetVectorTwinCache(): void {
  known.clear();
}
