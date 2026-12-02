/**
 * Artifact links in rendered markdown open the in-app Viewer.
 *
 * A completion's "Artifacts:" list is markdown, `[report.md](/api/v1/artifacts/<id>)`,
 * which `renderMd` turns into an ordinary `target="_blank"` anchor. Following
 * one left the workbench for the stored bytes: a report as markdown source, a
 * table as CSV text. The Viewer renders that same Artifact, and the tile for
 * it a few lines below the list already opens it there.
 *
 * P1-2: a completion now links the exact version its turn produced,
 * `/api/v1/artifacts/versions/<version_id>`. That opens the Viewer pinned to
 * the version, so an old answer keeps showing its own result after the file
 * moved on; the Files tab is where the current file is.
 *
 * One delegated listener, as `md/copy.ts` has, because the anchors are
 * produced as HTML strings. Only a link to an Artifact of the open session is
 * taken over. Any other link, and any modified click (new tab, new window,
 * download), stays the browser's.
 */

import { stripBase } from "../../base-path";
import { artifacts, dockArtifact } from "../../stores/artifacts";
import { api } from "./api";
import { locateProducer } from "./locate";
import { answerVersionNote } from "./state";
import type { ArtifactRow } from "./types";
import { applyArtifactDeepLink, presentViewer } from "./ui";

const ARTIFACT_HREF = /^\/api\/v1\/artifacts\/([^/?#]+)$/;
const VERSION_HREF = /^\/api\/v1\/artifacts\/versions\/([^/?#]+)$/;

type ClickLike = Pick<
  MouseEvent,
  "altKey" | "button" | "ctrlKey" | "defaultPrevented" | "metaKey" | "preventDefault" | "shiftKey" | "target"
>;

/**
 * The one path segment `pattern` captures, decoded, or null. G-10: a rendered
 * link carries the base path (`md/render.ts`), the patterns name the stored
 * root-absolute form, so the base comes off first.
 */
function segment(pattern: RegExp, href: string | null | undefined): string | null {
  const match = pattern.exec(stripBase(String(href || "")));
  if (!match) return null;
  try {
    return decodeURIComponent(match[1] || "") || null;
  } catch {
    return null;
  }
}

/** The open session's Artifact that `href` reads, or null to leave the link alone. */
export function linkedArtifact(href: string | null | undefined): ArtifactRow | null {
  const id = segment(ARTIFACT_HREF, href);
  if (!id) return null;
  const rows = artifacts.value as ArtifactRow[];
  return rows.find((row) => !!row && (row.id === id || row.artifact_id === id)) || null;
}

/**
 * The session Artifact an exact-version link names, and that version. The URL
 * carries only the version id, so the open session's rows say whose it is:
 * the row whose head is that version (`pinned`, opened at once), else the one
 * row named by the link's text, its filename, which the Viewer then asks for
 * that exact version -- never the latest in its place. Null leaves the link
 * to the browser.
 */
export function linkedArtifactVersion(
  href: string | null | undefined,
  text: string | null | undefined,
): { row: ArtifactRow; versionId: string; pinned: boolean } | null {
  const versionId = segment(VERSION_HREF, href);
  if (!versionId) return null;
  const rows = (artifacts.value as ArtifactRow[]).filter((row) => !!row && !row._exactVersion);
  const head = rows.find((row) => (row.version_id || row.latest_version_id) === versionId);
  if (head) return { row: head, versionId, pinned: true };
  const name = String(text || "").trim();
  const named = name ? rows.filter((row) => row.filename === name) : [];
  return named.length === 1 ? { row: named[0]!, versionId, pinned: false } : null;
}

type VersionStamp = { version_id?: unknown; created_at?: unknown };

/**
 * ART-5: a head link (any completion stored before P1-2, and the current-file
 * link of a turn whose snapshot is unavailable) opens what the file is now.
 * The answer's own time says which version it described: the newest one not
 * written after it. Null when nothing is newer, or when no version from
 * before the answer is known.
 */
export function versionAtAnswer(
  versions: VersionStamp[],
  answeredAt: number,
): { versionId: string; newer: number } | null {
  let then: { id: string; at: number } | null = null;
  let newer = 0;
  for (const version of versions) {
    const at = Date.parse(String(version.created_at || ""));
    const id = typeof version.version_id === "string" ? version.version_id : "";
    if (!id || !Number.isFinite(at)) continue;
    if (at > answeredAt) newer += 1;
    else if (!then || at > then.at) then = { id, at };
  }
  return newer && then ? { versionId: then.id, newer } : null;
}

/** Tell the Viewer when the Artifact it just opened has moved on since the answer. */
export async function noteNewerVersions(row: ArtifactRow, answeredAt: number): Promise<void> {
  let found: { versionId: string; newer: number } | null = null;
  try {
    const data = (await api(`/artifacts/${encodeURIComponent(row.id)}/versions`)) as { versions?: VersionStamp[] } | null;
    found = versionAtAnswer((data && Array.isArray(data.versions) ? data.versions : []), answeredAt);
  } catch {
    return; // The Viewer already shows the latest version; say nothing unproven.
  }
  const shown = dockArtifact.value as ArtifactRow | null;
  if (!found || !shown || shown.id !== row.id || shown._exactVersion) return;
  answerVersionNote.value = { artifactId: row.id, ...found };
}

/** Open the Viewer for a plain click on a session Artifact link in markdown. */
export function openLinkedArtifact(click: ClickLike): boolean {
  if (click.defaultPrevented || click.button !== 0) return false;
  if (click.metaKey || click.ctrlKey || click.shiftKey || click.altKey) return false;
  const target = click.target as { closest?: (selector: string) => Element | null } | null;
  const anchor = target && typeof target.closest === "function" ? target.closest(".md a[href]") : null;
  if (!anchor) return false;
  const row = linkedArtifact(anchor.getAttribute("href"));
  if (!row) {
    const exact = linkedArtifactVersion(anchor.getAttribute("href"), anchor.textContent);
    if (!exact) return false;
    click.preventDefault();
    // The version the answer named, not the file's newer head: no ART-5 note.
    const pinned = { ...exact.row, version_id: exact.versionId, _exactVersion: true };
    if (exact.pinned) presentViewer(pinned);
    else void applyArtifactDeepLink({ artifactId: exact.row.id, versionId: exact.versionId }, exact.row);
    // G-110: and the step that produced that version, in the transcript. The
    // head row's producer is not an older version's: that one is read.
    void locateProducer(exact.pinned ? pinned : { ...pinned, producing_cell_id: null });
    return true;
  }
  click.preventDefault();
  presentViewer(row);
  void locateProducer(row);
  // History renders each message with its time; a live answer has none yet.
  const message = anchor && typeof anchor.closest === "function" ? (anchor.closest("[data-ts]") as HTMLElement | null) : null;
  const answeredAt = Number(message && message.dataset ? message.dataset.ts : 0);
  if (answeredAt > 0) void noteNewerVersions(row, answeredAt);
  return true;
}

let bound = false;

/** Idempotent; needs `document`, not any node in it. */
export function bindArtifactLinks(root: Pick<Document, "addEventListener">): void {
  if (bound) return;
  bound = true;
  root.addEventListener("click", (event) => {
    openLinkedArtifact(event as MouseEvent);
  });
}

/** Test seam: forget the one-time bind. */
export function resetArtifactLinkBinding(): void {
  bound = false;
}
