/**
 * G-43: one documentation entry, in the sidebar footer and the command
 * palette, where there were only scattered links inside Settings.
 *
 * The canonical bilingual documentation (the project's `Documentation` URL in
 * pyproject.toml). It opens in a new tab with no opener and no referrer: the
 * docs site learns nothing about the workbench's address.
 */

export const DOCS_URL = "https://openai4s.org/docs/";

type Opener = (url: string, target: string, features: string) => unknown;

export function openDocs(open: Opener | null = typeof window !== "undefined" ? window.open.bind(window) : null): boolean {
  if (!open) return false;
  open(DOCS_URL, "_blank", "noopener,noreferrer");
  return true;
}
