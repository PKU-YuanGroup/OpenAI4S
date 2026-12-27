import { beginNavigation } from "./navigation";
/** Tiny DOM helpers ported from app.js:3-4, 81, 2678-2706, 12918, 12927-12941. */

import { withBase } from "../../base-path";
import { t } from "../../i18n";
import { _openGen, _titleName, currentId } from "../../stores/session";
import { ago as chromeAgo } from "../chrome/dom";
import { callLane } from "./lane";

export function $(sel: string): HTMLElement | null {
  if (typeof document === "undefined") return null;
  return document.querySelector(sel);
}

export function el<K extends keyof HTMLElementTagNameMap>(
  tag: K,
  className?: string | null,
  text?: string | null,
): HTMLElementTagNameMap[K] {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text != null) node.textContent = text;
  return node;
}

/** The shared relative time, in the UI language (chrome/dom.ts). */
export function ago(iso: string | undefined | null): string {
  return chromeAgo(iso);
}

export function framePath(fid: string, pid?: string | null): string {
  return `/projects/${encodeURIComponent(pid || "default")}/frames/${encodeURIComponent(fid)}`;
}

/** The two paths `routeInitialView` opens in the workspace rather than on the dashboard. */
export const FRAME_ROUTE = /^\/projects\/([^/]+)\/frames\/([^/]+)/;
export const PROJECT_ROUTE = /^\/projects\/([^/]+)\/?$/;

export function routesToWorkspace(pathname: string): boolean {
  return FRAME_ROUTE.test(pathname) || PROJECT_ROUTE.test(pathname);
}

/**
 * Put the app path `path` in the address bar. G-10: the address carries the
 * base path (`withBase`); routing reads it back through `stripBase`.
 */
export function navURL(path: string, replace?: boolean): void {
  try {
    const url = withBase(path);
    if (typeof location !== "undefined" && url === location.pathname) return;
    history[replace ? "replaceState" : "pushState"]({ path }, "", url);
  } catch {
    /* history API unavailable */
  }
}

export function setTitle(name: string | null | undefined): void {
  const ct = $("#conv-title") as HTMLInputElement | null;
  if (!ct) return;
  // From here on the value is the session's name, not a static label. Left in
  // place, data-i18n-val let every static repaint (the locale chunks landing,
  // a language switch) put "Session" back -- and the input commits on blur,
  // so clicking in and out renamed the session on the server.
  ct.removeAttribute("data-i18n-val");
  const value = name || t("conv.title.default");
  ct.value = value;
  // `size` counts average Latin character widths; a Chinese character is
  // about two of them, so "询问身份与能力" was cut to "询问身份…" with half the
  // header free (VIEW-4). The wrap's 520px max-width (style.css) still caps it.
  ct.size = Math.max(6, Math.min(TITLE_SIZE_CAP, displayWidth(value) + 1));
}

/** About 520px of 14px header text; the CSS max-width is the real bound. */
const TITLE_SIZE_CAP = 64;

/** East Asian wide and full-width characters, which take two columns. */
const WIDE =
  /[ᄀ-ᅟ⺀-〾ぁ-㏿㐀-䶿一-鿿ꀀ-꓏가-힣豈-﫿︰-﹏＀-｠￠-￦]|[\uD840-\uD87F][\uDC00-\uDFFF]/g;

/** The text's width in Latin character columns: a wide character counts as two. */
export function displayWidth(text: string): number {
  const wide = text.match(WIDE);
  const wideUnits = wide ? wide.reduce((n, ch) => n + ch.length, 0) : 0;
  // A surrogate pair is two code units and one wide character: two columns.
  return text.length - wideUnits + (wide ? wide.length * 2 : 0);
}

/**
 * At most `max` characters of `text` on one line, with "…" when it was cut:
 * the browser tab's session name, which is the whole first message until the
 * automatic title arrives (VIEW-4).
 */
export function clipTitle(text: string, max = 40): string {
  const flat = text.replace(/\s+/g, " ").trim();
  const chars = Array.from(flat);
  return chars.length <= max ? flat : chars.slice(0, max).join("").trimEnd() + "…";
}

export function enableComposer(on: boolean): void {
  const c = $("#composer") as HTMLTextAreaElement | null;
  if (!c) return;
  c.disabled = false;
  c.classList.toggle("queueing", !on);
  c.placeholder = t(on ? "composer.placeholder" : "composer.placeholderQueue");
  callLane("renderQueueStrip");
}

export function grow(): void {
  const box = $("#composer") as HTMLTextAreaElement | null;
  if (!box) return;
  box.style.height = "auto";
  box.style.height = Math.min(220, box.scrollHeight) + "px";
}

export function showConv(): void {
  const view = $("#conv-view");
  if (view) view.classList.remove("hidden");
}

export function setSidebar(collapsed: boolean): void {
  if (typeof document === "undefined") return;
  document.body.classList.toggle("sidebar-collapsed", collapsed);
  const reopen = $("#sidebar-reopen");
  if (reopen) reopen.classList.toggle("hidden", !collapsed);
  let scrim = document.getElementById("mobile-scrim");
  if (!scrim) {
    scrim = el("div");
    scrim.id = "mobile-scrim";
    scrim.className = "mobile-scrim hidden";
    scrim.onclick = () => setSidebar(true);
    document.body.appendChild(scrim);
    // SYNC-29: the phone overlay closes on Escape as it does on a tap outside,
    // unless a menu, dialog or the palette above it takes that Escape.
    document.addEventListener("keydown", (e) => {
      if (e.key !== "Escape" || e.defaultPrevented || !scrim || scrim.classList.contains("hidden")) return;
      if (document.querySelector(".ctx-menu, .palette-ov, .modal:not(.hidden)")) return;
      setSidebar(true);
      ($("#sidebar-reopen") as HTMLElement | null)?.focus();
    });
  }
  const mobile = typeof window !== "undefined" && window.matchMedia("(max-width: 900px)").matches;
  scrim.classList.toggle("hidden", collapsed || !mobile);
}

export function syncMobileChrome(resetDesktop: boolean): void {
  if (typeof window === "undefined") return;
  const mobile = window.matchMedia("(max-width: 900px)").matches;
  if (mobile) setSidebar(true);
  else if (resetDesktop) setSidebar(false);
}

export function isMobile(): boolean {
  if (typeof window === "undefined") return false;
  return window.matchMedia("(max-width: 900px)").matches;
}

// One follow-scroll implementation: the messages lane's rAF-coalesced one.
// This copy wrote scrollTop synchronously and was what the jump pill and the
// scroll listener were bound to, beside the one everything else called.
export { down, messagesAtBottom, paintJumpPill, updateJumpPill } from "../messages/scroll";

export function openModalEl(modal: HTMLElement | null): void {
  if (!modal) return;
  modal.classList.remove("hidden");
}

export function closeModalEl(modal: HTMLElement | null): void {
  if (!modal || modal.classList.contains("hidden")) return;
  modal.classList.add("hidden");
}

/** Clear the open-conversation chrome when no session remains. */
export function clearConversationChrome(): void {
  // Navigation: a continuation parked on an await for the conversation being
  // cleared (an older history page, a resume tick) must see a stale token
  // rather than paint into the emptied view.
  beginNavigation();
  currentId.value = null;
  const messages = $("#messages");
  if (messages) messages.innerHTML = "";
  _titleName.value = t("conv.title.default");
  setTitle(_titleName.value);
}
