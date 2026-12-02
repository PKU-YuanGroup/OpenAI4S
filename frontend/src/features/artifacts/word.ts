import { applyArtifactIframeSandbox } from "../../islands/frames";
import { API } from "../../base-path";
import { api, el, isArtifactReadAborted, previewReadSignal } from "./api";
import { countKey, countText } from "./copy";
import { viewerT } from "./viewer-copy";
import { previewDownload } from "./partial";
import type { ArtifactRow } from "./types";
import { isWordSummary, wordQuery, wordSummaryPath } from "./word-summary";
import "./word.css";

/** The inert HTML document the frame shows. */
export function wordDocumentSrc(a: ArtifactRow): string {
  return `${API}/artifacts/${encodeURIComponent(a.id)}/word-preview/document${wordQuery(a)}`;
}

/** "1,234 words" / "1,234 字", for the viewer's header. */
export function wordCountText(count: number): string {
  return count === 1 ? viewerT("viewer.word.count.one") : viewerT("viewer.word.count", count.toLocaleString());
}

function refusalText(error: unknown): string {
  const e = error as { status?: unknown; code?: unknown; message?: unknown } | null;
  const code = e && typeof e.code === "string" ? e.code : "";
  if (code === "unsupported_format") return viewerT("viewer.word.unsupported");
  if (code === "too_large_to_inspect") return viewerT("viewer.word.tooLarge");
  if (code === "invalid_file") return viewerT("viewer.word.invalid");
  const status = e && typeof e.status === "number" ? e.status : 0;
  return status ? viewerT("viewer.word.failedStatus", status) : viewerT("viewer.word.failed");
}

/**
 * H-104: a `.docx` opens as a read-only document. The server converts it
 * (standard library only) into escaped HTML that this view frames with the
 * empty sandbox -- no script, no same-origin -- and that is served with the
 * inert Artifact policy, so nothing in the file can run or fetch. The header
 * gets the word count from the small summary read; a refusal (legacy `.doc`,
 * a damaged or oversized file) says why and keeps the download.
 */
export function renderWordPreview(content: HTMLElement, a: ArtifactRow, url: string): void {
  const signal = previewReadSignal(content);
  const status = el("div", "renderer-note word-status", viewerT("viewer.word.loading"));
  content.appendChild(status);
  api(wordSummaryPath(a), signal ? { signal } : {})
    .then((summary) => {
      if (!content.isConnected) return;
      if (!isWordSummary(summary)) throw new Error("malformed word preview summary");
      status.remove();
      const shell = content.parentNode as HTMLElement | null;
      const meta = shell && typeof shell.querySelector === "function" ? shell.querySelector(".renderer-meta") : null;
      const count = el("span", "renderer-detail word-count", wordCountText(summary.word_count));
      if (meta) meta.insertBefore(count, meta.querySelector(".renderer-version"));
      else content.appendChild(count);
      const notes: string[] = [];
      if (summary.truncated) notes.push(viewerT("viewer.word.truncated"));
      if (summary.images_omitted) {
        notes.push(viewerT(countKey("viewer.word.imagesOmitted", summary.images_omitted), countText(summary.images_omitted)));
      }
      for (const text of notes) content.appendChild(el("div", "renderer-note word-note", text));
      const frame = el("iframe", "word-frame") as HTMLIFrameElement;
      applyArtifactIframeSandbox(frame, "html-preview");
      frame.title = a.filename || "Word";
      frame.src = wordDocumentSrc(a);
      content.appendChild(frame);
      if (summary.truncated) previewDownload(content, a, url);
    })
    .catch((error: unknown) => {
      if (isArtifactReadAborted(error) || !content.isConnected) return;
      if ((error as { name?: unknown } | null)?.name === "AbortError") return;
      status.remove();
      const card = el("div", "renderer-fallback");
      const text = el("div", "renderer-fallback-text", refusalText(error));
      text.setAttribute("role", "alert");
      card.appendChild(text);
      content.appendChild(card);
      previewDownload(content, a, url);
    });
}
