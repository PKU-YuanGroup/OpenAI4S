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
import { waitingText } from "../messages/approval";
import { apiErrorText } from "./api";
import { actionFailedCopy } from "./copy";
import { $, el, isMobile } from "./dom";
import { icon, iconEl } from "./icon";
import { effect } from "@preact/signals";

const ACTIVATE_SEL = ".d-row, .run-card, .tile, .art, .t-close";

export function errorPrefix(lang: string = LANG): string {
  return lang === "en" ? "Error: " : "错误：";
}

/** Write the status line. With no text it is back to what the open session itself has to say (`hintState`). */
export function hint(text?: string | null, err?: boolean, spin?: boolean): void {
  if (!text) return hintState();
  const h = $("#composer-hint");
  if (!h) return;
  h.setAttribute("role", "status");
  h.setAttribute("aria-live", "polite");
  h.innerHTML = "";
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

/**
 * The line that `hintThroughReread` wrote last, how to say it again, and the kind of action that it
 * tells of. `node` is where it stands, or the line of `hintMeanwhile` that lies over it.
 */
let lasting: { node: ChildNode | null; say: () => string; err: boolean; of: HintKind | null } | null = null;

/**
 * Write a line that the next read of this conversation leaves in place. A
 * switch of the branch makes every window read the session again, and the end
 * of that read clears the status line: why a restart was refused, or which
 * files a switch did not bring back, stood there for a tenth of a second.
 * `say` is asked again then, so the words follow the language; with "" the
 * line has had its time. Anything else that is said replaces it as usual, and
 * the next action of the kind `of` takes it away (`dropHint`).
 */
export function hintThroughReread(say: () => string, err: boolean, of: HintKind | null): void {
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
  if (lasting.node === busyLine && underWayText()) return false; // its turn comes after that
  const text = lasting.say();
  if (text) {
    sayOnce(text, lasting.err);
    lasting.node = hintLine();
  } else hint("");
  return !!text;
}
// It is a line of the session that was open.
currentId.subscribe(() => {
  lasting = null;
});

/** Write this, unless the line says it already: a screen reader would read it out once more. */
function sayOnce(text: string, err = false, spin = false): void {
  const there = [...($("#composer-hint")?.childNodes ?? [])].map((node) => node.textContent).join("");
  if (there.trim() !== (err ? errorPrefix() + text : text)) hint(text, err, spin);
}

/** What is under way, the latest first. Each is asked for its words, and has none while they are not true. */
const underWay: Array<() => string> = [];
/** The line that says so, while it is there. */
let busyLine: ChildNode | null = null;

/** What is said to be under way in the open session, or "". */
export function underWayText(): string {
  return underWay.reduce((text, say) => text || say(), "");
}

function sayUnderWay(text: string): void {
  const under = lasting?.node === hintLine() ? lasting : null;
  sayOnce(text, false, true);
  busyLine = hintLine();
  if (under) under.node = busyLine;
}

/**
 * Say that something is under way, until the function that this returns is
 * called. What is said later has the line, but this comes back when that is
 * over, when a turn ends and after a read of the conversation, in the language
 * of the page: `say` is asked again, and gives "" while another session is
 * open. At the end a lasting line or an error that it was said over is there
 * again, as it is now -- or not, when that is `over` as well.
 */
export function hintMeanwhile(say: () => string): (over?: boolean) => void {
  const line = hintLine();
  const words = line?.textContent ?? "";
  const prefix = errorPrefix();
  if (line !== lasting?.node && words.startsWith(prefix)) {
    const error = () => (errorPrefix() === prefix ? words.slice(prefix.length) : "");
    lasting = { node: line, say: error, err: true, of: null };
  }
  underWay.unshift(say);
  if (say()) sayUnderWay(say());
  return (over = false) => {
    if (underWay.includes(say)) underWay.splice(underWay.indexOf(say), 1);
    if (!busyLine || hintLine() !== busyLine) return;
    if (over) lasting = null;
    if (!keepLastingHint()) hint("");
  };
}

/**
 * What the open session itself has to say, when nobody has anything more to
 * say: that it waits for the person, what is under way, how a kernel stop has
 * just ended, or that it runs. The line was left empty instead, over an open
 * approval card for one, when a refusal was taken away.
 */
function hintState(): void {
  const h = $("#composer-hint");
  if (!h) return;
  // What is there has had its time, but not what lies under something that is under way.
  if (hintLine() !== busyLine) lasting = null;
  const busy = underWayText();
  // After a confirmed stop of this session, a turn that this page still counts
  // as running is the stopped one, whose end is to come and says it again, or
  // one just sent from here, and then that line is old.
  const stop = recentStopLine();
  const stopped = running.value && stop.frameId === currentId.value && !stop.error ? "" : stop.say();
  if (waitingText()) sayOnce(waitingText());
  else if (busy) sayUnderWay(busy);
  else if (stopped) sayOnce(stopped, stop.error);
  else if (running.value) sayOnce(t("toast.running"), false, true);
  else h.innerHTML = "";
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

let reconnected: (() => void) | null = null;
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
  // Once: each retry that fails comes here too, and what was said meanwhile stays.
  reconnected ??= hintMeanwhile(disconnectCopy);
  // The banner is the one that announces it. The line has it too because the
  // side panel of a narrow window covers the banner, and repeats the line.
  $("#composer-hint")?.setAttribute("aria-live", "off");
}

export function hideDisconnectBanner(): void {
  const b = bannerEl();
  if (b) {
    b.classList.remove("visible");
    b.setAttribute("hidden", "");
    b.textContent = "";
  }
  reconnected?.();
  reconnected = null;
}

type SocketLike = {
  onopen: ((ev?: unknown) => void) | null;
  onclose: ((ev?: unknown) => void) | null;
};

function wrapSocket(socket: SocketLike, back?: () => void): void {
  const prevOpen = socket.onopen;
  const prevClose = socket.onclose;
  socket.onopen = (ev?: unknown) => {
    const wasLost = !!reconnected;
    hideDisconnectBanner();
    if (prevOpen) prevOpen(ev);
    if (wasLost) back?.();
  };
  socket.onclose = (ev?: unknown) => {
    showDisconnectBanner();
    if (prevClose) prevClose(ev);
  };
}

/**
 * Wrap F-06's socket handlers after they are assigned (ws signal fires first).
 * `back` is called when a connection that was lost is there again.
 */
export function watchDisconnect(back?: () => void): void {
  if (disconnectWatchStarted) return;
  disconnectWatchStarted = true;
  effect(() => {
    const socket = wsSignal.value as SocketLike | null;
    if (!socket || socket === watchingSocket) return;
    watchingSocket = socket;
    queueMicrotask(() => wrapSocket(socket, back));
  });
}
