/**
 * G-39: what the ⌘K palette can do beyond opening a row.
 *
 * - `cycleDockTab` moves the right panel to its next or previous tab, in the
 *   order the strip shows them (a hidden Lab tab is skipped).
 * - `mentionInComposer` puts a result into the message being written as the
 *   composer's own pickers would (`#session`, `@file`, the file's version
 *   kept beside the text), for ⇧↵.
 * - `openInNewTab` opens a result's own address in a new browser tab, beside
 *   the current view, for ⌘↵ / Ctrl+↵.
 */

import { withBase } from "../../base-path";
import { currentId } from "../../stores/session";
import { rememberMention, type ComposerMention } from "../autocomplete/mentions";
import { framePath } from "../sessions/dom";
import { $, grow } from "./dom";
import { hostFn, invokeHost } from "./host";

/** Click the next (`1`) or previous (`-1`) visible dock tab. False when there is none. */
export function cycleDockTab(dir: 1 | -1, doc: Document | null = typeof document !== "undefined" ? document : null): boolean {
  const bar = doc ? doc.getElementById("dock-tabs") : null;
  if (!bar || typeof bar.querySelectorAll !== "function") return false;
  const labHidden = !!doc?.body?.classList?.contains("lab-tab-hidden");
  const tabs = Array.from(bar.querySelectorAll<HTMLElement>(".dock-tab")).filter(
    (tab) => !(labHidden && tab.dataset?.dockTab === "lab"),
  );
  if (!tabs.length) return false;
  const at = tabs.findIndex((tab) => tab.classList.contains("active"));
  const next = at < 0 ? 0 : (at + dir + tabs.length) % tabs.length;
  tabs[next]!.click();
  return true;
}

/**
 * Insert `token` at the composer's caret, separated by spaces, as the `#` and
 * `@` pickers do. Only while a session is open (the composer belongs to it);
 * false otherwise, so the caller can open the row instead.
 */
export function mentionInComposer(token: string, pin?: ComposerMention | null): boolean {
  const box = $("#composer") as HTMLTextAreaElement | null;
  if (!box || !currentId.value || !token) return false;
  const value = String(box.value || "");
  const at = typeof box.selectionStart === "number" ? box.selectionStart : value.length;
  const before = value.slice(0, at);
  const text = (before && !/\s$/.test(before) ? " " : "") + token + " ";
  box.value = before + text + value.slice(at);
  const caret = at + text.length;
  if (typeof box.setSelectionRange === "function") box.setSelectionRange(caret, caret);
  if (pin) rememberMention(pin);
  grow();
  invokeHost(hostFn("renderComposerRefChips"));
  box.focus();
  return true;
}

/** A session's address (the router's deep link), with the base path (G-10). */
export function sessionHref(frameId: string, projectId?: string | null): string {
  return withBase(framePath(frameId, projectId));
}

/** A file's address: its session, with the M-03 `?artifact=&version_id=` query. */
export function artifactHref(
  frameId: string,
  projectId: string | null | undefined,
  artifactId: string,
  versionId?: string | null,
): string {
  const query = new URLSearchParams({ artifact: artifactId });
  if (versionId) query.set("version_id", versionId);
  return `${sessionHref(frameId, projectId)}?${query.toString()}`;
}

type Opener = (url: string, target: string, features: string) => unknown;

export function openInNewTab(
  href: string,
  open: Opener | null = typeof window !== "undefined" && typeof window.open === "function" ? window.open.bind(window) : null,
): boolean {
  if (!open || !href) return false;
  open(href, "_blank", "noopener");
  return true;
}
