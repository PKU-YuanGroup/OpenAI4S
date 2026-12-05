import { effect } from "@preact/signals";
import { artifacts as artifactsSignal } from "../../stores/artifacts";
import { filesT } from "./copy";
import type { ArtifactRow } from "./types";

/**
 * H-38: one figure redrawn over several Cells is one Artifact with several
 * versions, and each step that saved a draft says which draft it was and
 * whether it is the final one. "Final" is the file's current version, read
 * from the session listing (`version_id`, `version_count`,
 * `version_number`), so an earlier step stops saying "final" once a later
 * draft exists. A working file (`role: "process"`) or a deleted one is
 * never called final.
 */
export type DraftRecord = {
  artifact_id?: unknown;
  version_id?: unknown;
  /** The capture record's ordinal of this version (1 for the first). */
  version_number?: unknown;
};

export type DraftInfo = { number: number | null; total: number; final: boolean };

function ordinal(value: unknown, total: number): number | null {
  const n = typeof value === "number" ? value : Number(value);
  return Number.isInteger(n) && n >= 1 && n <= total ? n : null;
}

/** Which draft a saved version is, or null for a file with one version. */
export function draftInfo(record: DraftRecord): DraftInfo | null {
  const id = String(record.artifact_id || "");
  const version = String(record.version_id || "");
  if (!id || !version) return null;
  const rows = (artifactsSignal.value as ArtifactRow[]) || [];
  const row = rows.find((a) => !!a && (a.artifact_id === id || a.id === id));
  const total = row && typeof row.version_count === "number" ? row.version_count : 0;
  if (!row || total < 2) return null;
  const current = row.version_id === version;
  const final = current && row.role !== "process" && row.exists !== false;
  const number = current ? ordinal(row.version_number, total) : ordinal(record.version_number, total);
  return { number, total, final };
}

/** "Draft 2 of 3" / "Final · draft 3 of 3"; empty for a single version. */
export function draftLabel(record: DraftRecord): string {
  const info = draftInfo(record);
  if (!info) return "";
  if (info.number === null) return filesT("files.draft.earlier", info.total);
  return filesT(info.final ? "files.draft.final" : "files.draft.of", info.number, info.total);
}

/** Re-labels every draft badge on the page from the current listing. */
export function paintDraftBadges(root: ParentNode = document): void {
  root.querySelectorAll<HTMLElement>(".art-draft").forEach((badge) => {
    const text = draftLabel({
      artifact_id: badge.dataset.artifactId,
      version_id: badge.dataset.versionId,
      version_number: badge.dataset.versionNumber,
    });
    badge.textContent = text;
    badge.hidden = !text;
  });
}

let watching = false;

/**
 * A step's draft line. One watcher re-labels every badge whenever the
 * session listing changes, so a card painted before a later draft existed
 * does not keep saying "final".
 */
export function draftBadge(record: DraftRecord, className = "s-fig-cap"): HTMLElement {
  const badge = document.createElement("div");
  badge.className = className + " art-draft";
  badge.dataset.artifactId = String(record.artifact_id || "");
  badge.dataset.versionId = String(record.version_id || "");
  if (record.version_number != null) badge.dataset.versionNumber = String(record.version_number);
  const text = draftLabel(record);
  badge.textContent = text;
  badge.hidden = !text;
  if (!watching && typeof document !== "undefined") {
    watching = true;
    effect(() => {
      void artifactsSignal.value;
      // The watcher outlives the page that started it only in a test run,
      // where the next file's store reset fires it with no document.
      if (typeof document !== "undefined") paintDraftBadges(document);
    });
  }
  return badge;
}
