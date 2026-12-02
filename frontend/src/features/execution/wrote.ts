/**
 * H-39: the execution log says, under each cell, which files it wrote.
 *
 * The log showed each cell as "language [n] · status · code · output", so a
 * cell that wrote a CSV showed only its own print. The record already carries
 * `files_written` and `figures` (the review evidence bundle reads them) and,
 * per file, the artifact version the capture bound to it
 * (`output_artifacts`). A "Wrote: a.csv, b.png" row now follows each cell;
 * a file with a bound version opens that exact version, one without says it
 * was not saved as an artifact instead of linking nowhere.
 */

import { LANG } from "../../i18n/runtime";
import { applyArtifactDeepLink, dockOpen } from "../artifacts/ui";
import { notebookArtifactState } from "../notebook/chrome";
import type { NotebookCell } from "../notebook/types";
import { provenanceT } from "./copy";

/** Every file the cell wrote, figures included, once each, in record order. */
export function wroteFiles(cell: NotebookCell): string[] {
  const names = [...(cell.files_written || []), ...(cell.figures || [])];
  return [...new Set(names.filter((name): name is string => typeof name === "string" && !!name))];
}

function node(tag: string, cls: string, text: string): HTMLElement {
  const out = document.createElement(tag);
  out.className = cls;
  out.textContent = text;
  return out;
}

/** The "Wrote: …" row under one cell of the execution log, or null when it wrote nothing. */
export function buildWroteRow(cell: NotebookCell): HTMLElement | null {
  const names = wroteFiles(cell);
  if (!names.length) return null;
  const row = node("div", "nb-exec-wrote", "");
  row.appendChild(node("span", "nb-exec-wrote-label", provenanceT("wrote")));
  names.forEach((name, index) => {
    if (index) row.appendChild(node("span", "nb-exec-wrote-sep", LANG === "zh" ? "、" : ", "));
    const { artifact } = notebookArtifactState(cell, name);
    if (!artifact) {
      const plain = node("span", "nb-exec-wrote-file unsaved", name);
      plain.title = provenanceT("wroteNotSaved", name);
      row.appendChild(plain);
      return;
    }
    const open = node("button", "nb-exec-wrote-file", name) as HTMLButtonElement;
    open.type = "button";
    open.title = provenanceT("wroteOpen", name);
    open.setAttribute("aria-label", provenanceT("wroteOpen", name));
    open.onclick = () => {
      dockOpen();
      void applyArtifactDeepLink({ artifactId: artifact.artifact_id, versionId: artifact.version_id });
    };
    row.appendChild(open);
  });
  return row;
}
