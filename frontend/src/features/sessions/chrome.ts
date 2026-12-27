/**
 * Hint, disconnect banner, context menu, and keyboard-activate helpers.
 *
 * hint — app.js:12920 with a11y: role=status aria-live=polite on #composer-hint,
 * and an i18n "错误：/Error: " prefix on the err branch (no new dictionary key).
 * Menu — app.js:7744-7763 plus Esc / role=menu / focus into the first item.
 * #conn-dot is dead (no such node). The banner + hint take over ws onclose/onopen.
 */

import { LANG, t } from "../../i18n";
import { currentId } from "../../stores/session";
import { _menu } from "../../stores/ui";
import { running, ws as wsSignal } from "../../stores/stream";
import { showNotice } from "../chrome/dialog";
import { forgetStopLine, recentStopLine } from "../compute/monitor";
import { apiErrorText } from "./api";
import { actionFailedCopy } from "./copy";
import { $, el, isMobile } from "./dom";
import { icon, iconEl } from "./icon";
import { effect } from "@preact/signals";

const ACTIVATE_SEL = ".d-row, .run-card, .tile, .art, .t-close";

export function errorPrefix(lang: string = LANG): string {
  return lang === "en" ? "Error: " : "错误：";
}

export function hint(text?: string | null, err?: boolean, spin?: boolean): void {
  const h = $("#composer-hint");
  if (!h) return;
  h.setAttribute("role", "status");
  h.setAttribute("aria-live", "polite");
  h.innerHTML = "";
  if (!text) return;
  if (spin) {
    h.appendChild(iconEl("loader", 13, "spin"));
    h.appendChild(document.createTextNode(" "));
  }
  const shown = err ? errorPrefix() + text : text;
  const s = el("span", null, shown);
  if (err) s.style.color = "var(--danger)";
  h.appendChild(s);
  if (err) {
    // SYNC-29: an error line stays until the next hint; on a short screen it
    // costs two lines of the conversation, so it can be put away. An icon,
    // not a "×" character: readers of the hint's text must not see one.
    const close = el("button", "hint-dismiss");
    close.type = "button";
    close.title = t("common.close");
    close.setAttribute("aria-label", close.title);
    close.appendChild(iconEl("x", 12));
    close.onclick = putHintAway;
    h.appendChild(close);
  }
}

/** The line that is there now, to tell later whether it still is: every line has nodes of its own. */
export function hintLine(): ChildNode | null {
  return $("#composer-hint")?.firstChild ?? null;
}

/** The kinds of action whose line outlasts a re-read, and goes when the next action of the kind starts. */
export type HintKind = "branch" | "deletion" | "export" | "kernel" | "location" | "recovery" | "share";

/** The line that `hintThroughReread` wrote last, how to say it again, and the kind of action that it tells of. */
let lasting: { node: ChildNode | null; say: () => string; err: boolean; of: HintKind } | null = null;

/**
 * Write a line that the next read of this conversation leaves in place. A
 * switch of the branch makes every window read the session again, and the end
 * of that read clears the status line: why a restart was refused, or which
 * files a switch did not bring back, stood there for a tenth of a second.
 * `say` is asked again then, so the words follow the language; with "" the
 * line has had its time. Anything else that is said replaces it as usual, and
 * the next action of the kind `of` takes it away (`dropHint`).
 */
export function hintThroughReread(say: () => string, err: boolean, of: HintKind): void {
  hint(say(), err);
  lasting = { node: hintLine(), say, err, of };
}

/**
 * Say why something was refused, so that it is read: such a line, or a notice
 * where the status line is out of sight. The start page hides it, and in a
 * narrow window the open sidebar lies over it.
 */
export function hintRefusal(say: () => string, of: HintKind): void {
  const underSidebar = isMobile() && !document.body.classList.contains("sidebar-collapsed");
  if (underSidebar || $("#workspace")?.classList.contains("hidden")) void showNotice(say());
  else hintThroughReread(say, true, of);
}

/** An action of this kind starts: what the last one said goes. Not a line that somebody else wrote since. */
export function dropHint(of: HintKind): void {
  if (lasting?.of !== of) return;
  lasting.say = () => "";
  keepLastingHint();
}

/**
 * True when such a line is still there, and stays. Asked at the end of a read
 * of the conversation, and whenever what a line tells of has changed: it is
 * said again as it is now, and goes when there is nothing left to say.
 */
export function keepLastingHint(): boolean {
  if (!lasting?.node || hintLine() !== lasting.node) return false;
  const { node, say, err, of } = lasting;
  const text = say();
  // Not written again as it was: a screen reader would read it out once more.
  if (node.textContent !== (err ? errorPrefix() + text : text)) hintThroughReread(say, err, of);
  return !!text;
}

/** What lay under a line of `hintMeanwhile` that is over, for another one that still lies over it. */
const uncovered = new WeakMap<ChildNode, ChildNode[]>();

/**
 * Say that something is under way, over the line that is there. The function
 * that it returns takes that away, unless something else was said since, and
 * puts back what was there, as it is now -- or not, when that is `over` as well.
 */
export function hintMeanwhile(text: string): (over?: boolean) => void {
  const host = $("#composer-hint");
  let before = [...(host?.childNodes ?? [])];
  hint(text, false, true);
  const line = hintLine();
  return (over = false) => {
    if (!host || !line) return;
    while (before[0] && uncovered.has(before[0])) before = uncovered.get(before[0])!;
    if (over) before = [];
    uncovered.set(line, before);
    if (hintLine() !== line) return;
    host.replaceChildren(...before);
    keepLastingHint();
  };
}

/** The reader puts the line away, so nothing repeats it. */
function putHintAway(): void {
  forgetStopLine();
  hint("");
}

/**
 * Repeat the status line at the foot of the side panel. In a window of 900 px
 * or less the panel covers the whole page, that line too, so what a button in
 * the panel did could not be read. CSS shows `#dock-hint` only there.
 */
export function watchCoveredHint(): void {
  const line = $("#composer-hint");
  const copy = $("#dock-hint");
  if (!line || !copy || typeof MutationObserver === "undefined") return;
  copy.onclick = (event) => {
    if ((event.target as Element).closest(".hint-dismiss")) putHintAway();
  };
  new MutationObserver(() => {
    copy.replaceChildren(...[...line.childNodes].map((node) => node.cloneNode(true)));
  }).observe(line, { childList: true, characterData: true, subtree: true });
}

/**
 * The rejection handler for a fire-and-forget action (a row click that
 * navigates, a menu opened through a dynamic import): the failure is shown
 * instead of surfacing as an unhandled rejection nobody sees.
 */
export function reportFailure(error: unknown): void {
  hint(actionFailedCopy(apiErrorText(error)), true);
}

/**
 * A separator, a button, or a caller-owned `node` placed as is: a read-only
 * block (the Auto Mode status) that repaints itself while the menu is open,
 * which is why it is not a button that closes the menu on click.
 */
export type MenuItem =
  | { sep: true; label?: undefined; icon?: undefined; danger?: undefined; onClick?: undefined; node?: undefined; desc?: undefined }
  | {
      sep?: false;
      label: string;
      icon?: string;
      danger?: boolean;
      onClick?: () => void;
      node?: undefined;
      /** One muted line under the label saying what the item does. */
      desc?: string;
    }
  | { node: HTMLElement; sep?: undefined; label?: undefined; icon?: undefined; danger?: undefined; onClick?: undefined; desc?: undefined };

let menuAnchor: Element | null = null;

function menuOutside(e: MouseEvent): void {
  const menu = _menu.value as HTMLElement | null;
  if (menu && e.target instanceof Node && !menu.contains(e.target)) closeMenu();
}

function menuKeydown(e: KeyboardEvent): void {
  if (e.key === "Escape") {
    e.preventDefault();
    closeMenuToAnchor();
    return;
  }
  // SYNC-10: a role=menu moves between its items with the arrow keys and
  // Home / End, as the palette's list does; Tab still walks them as well.
  const menu = _menu.value as HTMLElement | null;
  if (!menu || !menu.contains(document.activeElement)) return;
  const items = [...menu.querySelectorAll<HTMLElement>('[role="menuitem"]')].filter(
    (item) => !(item as HTMLButtonElement).disabled,
  );
  if (!items.length) return;
  const at = items.indexOf(document.activeElement as HTMLElement);
  const last = items.length - 1;
  let next: number;
  if (e.key === "ArrowDown") next = at < 0 || at === last ? 0 : at + 1;
  else if (e.key === "ArrowUp") next = at <= 0 ? last : at - 1;
  else if (e.key === "Home") next = 0;
  else if (e.key === "End") next = last;
  else return;
  e.preventDefault();
  items[next]!.focus();
}

/**
 * SYNC-9: Escape or a chosen item closes the menu with focus back on the
 * button that opened it, not on <body> (a keyboard user then had to Tab
 * twenty-odd times to reach the composer again). A click elsewhere leaves
 * focus where that click put it.
 */
function closeMenuToAnchor(): void {
  const menu = _menu.value as HTMLElement | null;
  const anchor = menuAnchor as HTMLElement | null;
  const hadFocus = !!menu && menu.contains(document.activeElement);
  closeMenu();
  if (hadFocus && anchor && anchor.isConnected && typeof anchor.focus === "function") anchor.focus();
}

export function closeMenu(): void {
  const menu = _menu.value as HTMLElement | null;
  if (menu) {
    menu.remove();
    _menu.value = null;
    menuAnchor = null;
    document.removeEventListener("mousedown", menuOutside);
    document.removeEventListener("keydown", menuKeydown);
  }
}

function placeMenu(m: HTMLElement, anchor: Element): void {
  const r = anchor.getBoundingClientRect();
  let top = r.bottom + 4;
  if (top + m.offsetHeight > window.innerHeight - 8) {
    top = Math.max(8, r.top - m.offsetHeight - 4);
  }
  m.style.top = top + "px";
  m.style.left = Math.max(8, Math.min(r.left, window.innerWidth - m.offsetWidth - 8)) + "px";
}

/** Re-place the open menu against its anchor after a `node` item changed its height. */
export function repositionMenu(): void {
  const menu = _menu.value as HTMLElement | null;
  if (menu && menuAnchor && menu.isConnected) placeMenu(menu, menuAnchor);
}

export function openMenu(anchor: Element, items: MenuItem[]): void {
  closeMenu();
  const m = el("div", "ctx-menu");
  m.setAttribute("role", "menu");
  items.forEach((it) => {
    if (it.sep) {
      m.appendChild(el("div", "ctx-sep"));
      return;
    }
    if (it.node) {
      m.appendChild(it.node);
      return;
    }
    const b = el("button", "ctx-item" + (it.danger ? " danger" : ""));
    b.setAttribute("role", "menuitem");
    b.type = "button";
    if (it.icon) {
      const ic = el("span", "ic");
      ic.innerHTML = icon(it.icon, 16);
      b.appendChild(ic);
    }
    if (it.desc) {
      const text = el("span", "ctx-text");
      text.appendChild(el("span", null, it.label));
      text.appendChild(el("span", "ctx-desc", it.desc));
      b.appendChild(text);
      b.classList.add("has-desc");
    } else b.appendChild(el("span", null, it.label));
    b.onclick = (e) => {
      e.stopPropagation();
      closeMenuToAnchor();
      if (it.onClick) it.onClick();
    };
    m.appendChild(b);
  });
  document.body.appendChild(m);
  _menu.value = m;
  menuAnchor = anchor;
  placeMenu(m, anchor);
  const first = m.querySelector("button");
  if (first instanceof HTMLElement) first.focus();
  setTimeout(() => {
    document.addEventListener("mousedown", menuOutside);
    document.addEventListener("keydown", menuKeydown);
  }, 0);
}

/** sessionRow 7030-7032: role=button + tabIndex + Enter/Space. */
export function bindActivate(node: HTMLElement, activate: () => void): void {
  if (node.tagName !== "BUTTON" && node.tagName !== "A") node.setAttribute("role", "button");
  node.tabIndex = 0;
  node.addEventListener("keydown", (e) => {
    if (e.target === node && (e.key === "Enter" || e.key === " ")) {
      e.preventDefault();
      activate();
    }
  });
  node.addEventListener("click", activate);
}

/**
 * Add Enter/Space without replacing an existing click handler.
 * Used on dashboard rows we create and, via the observer, on artifact tiles
 * / dock close buttons later lanes insert (`.tile` / `.art` / `.t-close`).
 */
export function ensureActivateKeys(node: HTMLElement): void {
  if (node.dataset.a11yActivate === "1") return;
  node.dataset.a11yActivate = "1";
  if (node.tagName !== "BUTTON" && node.tagName !== "A" && !node.getAttribute("role")) {
    node.setAttribute("role", "button");
  }
  if (node.tabIndex < 0) node.tabIndex = 0;
  node.addEventListener("keydown", (e) => {
    if (e.target === node && (e.key === "Enter" || e.key === " ")) {
      e.preventDefault();
      node.click();
    }
  });
}

export function bindArtifactTile(node: HTMLElement, activate: () => void): void {
  bindActivate(node, activate);
}

export function bindCloseTab(node: HTMLElement, activate: () => void): void {
  bindActivate(node, activate);
}

let activateObserver: MutationObserver | null = null;

/**
 * Where later lanes insert `.tile` / `.art` / `.t-close` nodes: the dock's tab
 * bar, the Files pane, and the transcript's artifact strips, which are direct
 * children of `#messages` and grow later inside their `.gen-tiles` ("more").
 * Watching only these, instead of the whole body with its subtree, keeps a
 * streaming transcript's mutations out of the callback.
 */
const ACTIVATE_HOSTS: ReadonlyArray<[string, MutationObserverInit]> = [
  ["#dock-tabs", { childList: true }],
  ["#dock-files", { childList: true, subtree: true }],
  ["#messages", { childList: true }],
];
const TILE_ROWS = ".gen-tiles";

export function watchActivateKeys(root: ParentNode = document): void {
  root.querySelectorAll(ACTIVATE_SEL).forEach((n) => ensureActivateKeys(n as HTMLElement));
  if (activateObserver || typeof MutationObserver === "undefined") return;
  const observer = new MutationObserver((records) => {
    for (const rec of records) {
      rec.addedNodes.forEach((n) => {
        if (!(n instanceof HTMLElement)) return;
        if (n.matches(ACTIVATE_SEL)) ensureActivateKeys(n);
        n.querySelectorAll(ACTIVATE_SEL).forEach((child) => ensureActivateKeys(child as HTMLElement));
        n.querySelectorAll(TILE_ROWS).forEach((row) => observer.observe(row, { childList: true }));
      });
    }
  });
  activateObserver = observer;
  for (const [selector, init] of ACTIVATE_HOSTS) {
    const host = root.querySelector(selector);
    if (host) observer.observe(host, init);
  }
  root.querySelectorAll(TILE_ROWS).forEach((row) => observer.observe(row, { childList: true }));
}

function disconnectCopy(): string {
  return LANG === "en" ? "Disconnected, reconnecting…" : "连接已断开，正在重连…";
}

let disconnectHintShown = false;
let watchingSocket: unknown = null;
let disconnectWatchStarted = false;

function bannerEl(): HTMLElement | null {
  return $("#conn-banner");
}

export function showDisconnectBanner(): void {
  const b = bannerEl();
  if (b) {
    b.textContent = disconnectCopy();
    b.classList.add("visible");
    b.removeAttribute("hidden");
  }
  hint(disconnectCopy());
  disconnectHintShown = true;
}

export function hideDisconnectBanner(): void {
  const b = bannerEl();
  if (b) {
    b.classList.remove("visible");
    b.setAttribute("hidden", "");
    b.textContent = "";
  }
  if (disconnectHintShown) {
    // The notice took the place of how a kernel stop had just ended. After a
    // confirmed stop of this session, a turn that this page still counts as
    // running is the stopped one, whose end is to come and puts the line back,
    // or one just sent from here, and then the line is old.
    const stop = recentStopLine();
    if (running.value && stop.frameId === currentId.value && !stop.error) hint("");
    else hint(stop.say(), stop.error);
    disconnectHintShown = false;
  }
}

type SocketLike = {
  onopen: ((ev?: unknown) => void) | null;
  onclose: ((ev?: unknown) => void) | null;
};

function wrapSocket(socket: SocketLike): void {
  const prevOpen = socket.onopen;
  const prevClose = socket.onclose;
  socket.onopen = (ev?: unknown) => {
    hideDisconnectBanner();
    if (prevOpen) prevOpen(ev);
  };
  socket.onclose = (ev?: unknown) => {
    showDisconnectBanner();
    if (prevClose) prevClose(ev);
  };
}

/** Wrap F-06's socket handlers after they are assigned (ws signal fires first). */
export function watchDisconnect(): void {
  if (disconnectWatchStarted) return;
  disconnectWatchStarted = true;
  effect(() => {
    const socket = wsSignal.value as SocketLike | null;
    if (!socket || socket === watchingSocket) return;
    watchingSocket = socket;
    queueMicrotask(() => wrapSocket(socket));
  });
}
