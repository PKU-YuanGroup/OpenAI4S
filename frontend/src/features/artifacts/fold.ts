/**
 * R1-UIB-13: how many files a list shows before "+N more".
 *
 * A Cell that wrote 1000 CSVs unfolded all of them everywhere: 1000 tiles in
 * the session's file area under the answer (18.7k DOM nodes, the page
 * 33,000 px taller), 1000 chips under the Cell in the Notebook, and 1000
 * names in the execution log's "Wrote" row and the provenance view. Each list
 * now shows its first files, every file an answer cited (H-26: nothing it
 * cites is folded away), and one "+N more" control that unfolds the rest in
 * place.
 */

import { artifacts as artifactsSignal } from "../../stores/artifacts";
import type { ArtifactRow } from "./types";

/** Files a list shows before its "+N more" control. */
export const FOLD_FIRST = 12;
/** Tiles the session's file area adds per "+N more" click (a tile is ~19 nodes and a read). */
export const FOLD_PAGE = 48;

/**
 * The items a folded list shows: the first `first` and every item `keep`
 * holds, in their own order, and how many are left out. One item left over
 * is shown rather than folded behind "+1 more".
 */
export function foldItems<T>(
  items: readonly T[],
  first: number = FOLD_FIRST,
  keep: (item: T) => boolean = () => false,
): { shown: T[]; hidden: number } {
  if (items.length <= first + 1) return { shown: [...items], hidden: 0 };
  const shown = items.filter((item, index) => index < first || keep(item));
  const hidden = items.length - shown.length;
  return hidden <= 1 ? { shown: [...items], hidden: 0 } : { shown, hidden };
}

/** Ids of the open session's files an answer cited or the user asked for (H-26 `cited`). */
export function citedArtifactIds(): Set<string> {
  const ids = new Set<string>();
  for (const row of (artifactsSignal.value as ArtifactRow[]) || []) {
    if (!row || row.cited !== true) continue;
    if (row.id) ids.add(String(row.id));
    if (row.artifact_id) ids.add(String(row.artifact_id));
  }
  return ids;
}
