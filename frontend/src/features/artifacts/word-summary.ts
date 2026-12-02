import { stripBase } from "../../base-path";
import { artifacts } from "../../stores/artifacts";
import { api } from "./api";
import type { ArtifactRow } from "./types";

/**
 * H-104: what the server reads from a Word file, without the viewer.
 *
 * The answer card's excerpt and the catalog's compatibility rule need these,
 * and neither should pull the viewer's frame, stylesheet and download control
 * into the message list, so they live apart from `word.ts`.
 */

/** Word files the server previews (the `word` renderer). Legacy `.doc` is not one. */
export const WORD_EXT = /\.docx$/i;
export const WORD_TYPE = /wordprocessingml\.document/i;

/** What `GET /artifacts/{id}/word-preview` answers. */
export type WordSummary = {
  word_count: number;
  paragraphs: number;
  tables: number;
  images: number | null;
  images_omitted: number | null;
  excerpt: string;
  truncated: boolean;
  version_id?: string;
  filename?: string;
};

/** The frozen paint target: an exact version is named, the latest is not. */
export function wordQuery(a: ArtifactRow): string {
  return a._exactVersion && a.version_id ? `?version_id=${encodeURIComponent(String(a.version_id))}` : "";
}

/** The summary route for one Artifact (and exact version, when pinned). */
export function wordSummaryPath(a: ArtifactRow): string {
  return `/artifacts/${encodeURIComponent(a.id)}/word-preview${wordQuery(a)}`;
}

export function isWordSummary(value: unknown): value is WordSummary {
  const v = value as Partial<WordSummary> | null;
  return !!v && typeof v === "object" && typeof v.word_count === "number" && typeof v.excerpt === "string";
}

/*
 * A completion links `/api/v1/artifacts/versions/<version_id>` (or, before
 * P1-2, `/api/v1/artifacts/<id>`), while the summary route is addressed by
 * Artifact. The open session's rows say whose version it is, by the rule
 * `links.ts` uses to open the Viewer: the row whose head is that version, else
 * the one row with the link's file name -- asked for that exact version, never
 * the latest in its place. Kept here rather than importing `links.ts`, which
 * brings the whole Files UI into the message list.
 */
const ARTIFACT_HREF = /^\/api\/v1\/artifacts\/([^/?#]+)$/;
const VERSION_HREF = /^\/api\/v1\/artifacts\/versions\/([^/?#]+)$/;

function segment(pattern: RegExp, path: string): string | null {
  const match = pattern.exec(path);
  if (!match) return null;
  try {
    return decodeURIComponent(match[1] || "") || null;
  } catch {
    return null;
  }
}

/** The Artifact (and exact version) an answer's link reads, or null. */
export function wordRowForLink(href: string | null | undefined, name: string): ArtifactRow | null {
  const path = stripBase(String(href || ""));
  const rows = ((artifacts.value as ArtifactRow[]) || []).filter((row) => !!row && !row._exactVersion);
  const versionId = segment(VERSION_HREF, path);
  if (versionId) {
    const head = rows.find((row) => (row.version_id || row.latest_version_id) === versionId);
    const named = rows.filter((row) => row.filename === name);
    const row = head || (named.length === 1 ? named[0] : null);
    return row ? { ...row, version_id: versionId, _exactVersion: true } : null;
  }
  const id = segment(ARTIFACT_HREF, path);
  if (!id) return null;
  return rows.find((row) => row.id === id || row.artifact_id === id) || null;
}

/** The excerpt the server read from the file, or null when there is none to show. */
export async function readWordExcerpt(href: string | null | undefined, name: string): Promise<string | null> {
  const row = wordRowForLink(href, name);
  if (!row) return null;
  const summary = await api(wordSummaryPath(row));
  if (!isWordSummary(summary)) return null;
  return summary.excerpt.trim() ? summary.excerpt : null;
}
