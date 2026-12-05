/**
 * G-7: after an upgrade, say what changed; point at a control that moved;
 * say when a newer release is available and how to install it.
 *
 * - What's new: the first load after the running version changes shows one
 *   dismissible sheet with the bundled notes (`whats-new-data.ts`) newer than
 *   the version this browser last ran. A brand-new browser records the
 *   version silently (onboarding is its introduction). A browser that used the
 *   workbench before this feature existed has no recorded version but has
 *   other workbench settings, and counts as an upgrade.
 * - Pointers: a one-time bubble beside a control that moved, after the sheet.
 * - Update available: when the daemon's cached update check
 *   (`GET /updates/status`, which never reaches the network) says a newer
 *   release exists, the home page says so and gives the command to run
 *   (`openai4s update --apply` on a checkout or venv, the install's own
 *   procedure otherwise). The page never runs an update. Dismissed per version.
 *
 * Everything remembered lives in browser storage, every access wrapped.
 */

import { withBase } from "../../base-path";
import { copyLookup, type CopyTable } from "../../i18n/copy";
import { LANG } from "../../i18n/runtime";
import { getUpdateStatus } from "../customize/api";
import { updateT } from "../customize/update";
import { copyText } from "./clipboard";
import { closeModalEl, openModalEl } from "./modal";
import { WHATS_NEW, type WhatsNewEntry } from "./whats-new-data";
import "./whats-new.css";

const COPY: CopyTable = {
  zh: {
    "whatsNew.title": "OpenAI4S {0} 有哪些新变化",
    "whatsNew.ok": "知道了",
    "whatsNew.pointerOk": "好的",
    "news.update.banner": "OpenAI4S {0} 已发布（当前 {1}）。",
    "news.update.bannerRun": "在终端运行下面的命令安装，然后重启 OpenAI4S。网页不会自行更新。",
    "news.update.copy": "复制命令",
    "news.update.copied": "已复制",
    "news.update.dismiss": "关闭",
  },
  en: {
    "whatsNew.title": "What's new in OpenAI4S {0}",
    "whatsNew.ok": "Got it",
    "whatsNew.pointerOk": "OK",
    "news.update.banner": "OpenAI4S {0} is available (you run {1}).",
    "news.update.bannerRun": "Run this in a terminal to install it, then restart OpenAI4S. The page never updates itself.",
    "news.update.copy": "Copy command",
    "news.update.copied": "Copied",
    "news.update.dismiss": "Dismiss",
  },
};

export const newsT = copyLookup(COPY);

const SEEN_KEY = "os-seen-version";
const POINTERS_KEY = "os-pointers-seen";
const UPDATE_KEY = "os-update-dismissed";
/** Settings a browser that used the workbench before keeps. */
const EARLIER_USE_KEYS = ["os-lang", "os-theme", "os-side-w", "os-dock-w", "os-lab-tab", "os-layout"];

/** The command that installs a release on the channels that can update in place. */
export const UPDATE_COMMAND = "openai4s update --apply";
const IN_PLACE_CHANNELS = new Set(["source", "venv"]);

function get(key: string): string | null {
  try {
    return localStorage.getItem(key);
  } catch {
    return null;
  }
}

function set(key: string, value: string): void {
  try {
    localStorage.setItem(key, value);
  } catch {
    /* blocked storage: the sheet may show again next time */
  }
}

/** -1, 0 or 1 for two dotted release numbers ("1.0.10" > "1.0.9"); a suffix after "-"/"+" is ignored. */
export function compareVersions(a: string, b: string): number {
  const parts = (v: string) =>
    v
      .split(/[-+]/)[0]!
      .split(".")
      .map((x) => parseInt(x, 10) || 0);
  const x = parts(a);
  const y = parts(b);
  for (let i = 0; i < Math.max(x.length, y.length); i += 1) {
    const d = (x[i] || 0) - (y[i] || 0);
    if (d) return d > 0 ? 1 : -1;
  }
  return 0;
}

/** The notes newer than `seen` and no newer than `running`, newest first. */
export function notesBetween(
  seen: string,
  running: string,
  data: Record<string, WhatsNewEntry> = WHATS_NEW,
): Array<[string, WhatsNewEntry]> {
  return Object.entries(data)
    .filter(([version]) => compareVersions(version, seen) > 0 && compareVersions(version, running) <= 0)
    .sort((a, b) => compareVersions(b[0], a[0]));
}

/**
 * The version this browser ran before, "" for a brand-new browser, "0" for
 * one that used the workbench before versions were recorded.
 */
export function previousVersion(): string {
  const seen = get(SEEN_KEY);
  if (seen) return seen;
  return EARLIER_USE_KEYS.some((key) => get(key) != null) ? "0" : "";
}

function lang(): "zh" | "en" {
  return LANG === "zh" ? "zh" : "en";
}

function node<K extends keyof HTMLElementTagNameMap>(tag: K, cls?: string, text?: string): HTMLElementTagNameMap[K] {
  const out = document.createElement(tag);
  if (cls) out.className = cls;
  if (text != null) out.textContent = text;
  return out;
}

/** Show the sheet; resolves when it is dismissed. */
export function showWhatsNew(running: string, notes: Array<[string, WhatsNewEntry]>): Promise<void> {
  return new Promise((resolve) => {
    if (typeof document === "undefined" || !document.body || !notes.length) {
      resolve();
      return;
    }
    const modal = node("div", "modal hidden whats-new-modal");
    modal.setAttribute("role", "dialog");
    modal.setAttribute("aria-modal", "true");
    modal.setAttribute("aria-labelledby", "whats-new-title");
    const box = node("div", "modal-box small-box");
    const head = node("div", "modal-head");
    const title = node("span", undefined, newsT("whatsNew.title", running));
    title.id = "whats-new-title";
    head.appendChild(title);
    box.appendChild(head);
    const body = node("div", "whats-new-body");
    const list = node("ul", "whats-new-list");
    for (const [, entry] of notes) {
      for (const item of entry.items) list.appendChild(node("li", undefined, item[lang()]));
    }
    body.appendChild(list);
    const actions = node("div", "form-actions");
    const ok = node("button", "solid-btn", newsT("whatsNew.ok"));
    ok.type = "button";
    ok.setAttribute("data-autofocus", "");
    actions.appendChild(ok);
    body.appendChild(actions);
    box.appendChild(body);
    modal.appendChild(box);
    document.body.appendChild(modal);
    let done = false;
    const finish = (): void => {
      if (done) return;
      done = true;
      closeModalEl(modal);
      modal.remove();
      resolve();
    };
    ok.addEventListener("click", finish);
    modal.addEventListener("keydown", (event) => {
      if (event.key === "Escape") {
        event.preventDefault();
        event.stopPropagation();
        finish();
      }
    });
    modal.addEventListener("click", (event) => {
      if (event.target === modal) finish();
    });
    openModalEl(modal);
  });
}

function seenPointers(): Set<string> {
  try {
    const value = JSON.parse(get(POINTERS_KEY) || "[]") as unknown;
    return new Set(Array.isArray(value) ? value.filter((x): x is string => typeof x === "string") : []);
  } catch {
    return new Set();
  }
}

/** One bubble beside the first visible moved control not pointed at yet. True when one is shown. */
export function showPointers(notes: Array<[string, WhatsNewEntry]>): boolean {
  if (typeof document === "undefined" || !document.body) return false;
  const seen = seenPointers();
  for (const [, entry] of notes) {
    for (const pointer of entry.pointers || []) {
      if (seen.has(pointer.id)) continue;
      const target = document.querySelector(pointer.selector) as HTMLElement | null;
      const rect = target && typeof target.getBoundingClientRect === "function" ? target.getBoundingClientRect() : null;
      if (!rect || (!rect.width && !rect.height)) continue;
      const bubble = node("div", "coach-pointer");
      bubble.setAttribute("role", "status");
      bubble.appendChild(node("span", "coach-pointer-text", pointer[lang()]));
      const ok = node("button", "outline-btn small", newsT("whatsNew.pointerOk"));
      ok.type = "button";
      ok.onclick = () => {
        seen.add(pointer.id);
        set(POINTERS_KEY, JSON.stringify([...seen]));
        bubble.remove();
      };
      bubble.appendChild(ok);
      const width = typeof window !== "undefined" ? window.innerWidth : 1024;
      bubble.style.top = `${Math.round(rect.bottom + 8)}px`;
      bubble.style.left = `${Math.round(Math.max(16, Math.min(rect.left, width - 296)))}px`;
      document.body.appendChild(bubble);
      return true;
    }
  }
  return false;
}

/** The daemon's version, from the unauthenticated `/health`. */
export async function runningVersion(fetcher: typeof fetch = fetch): Promise<string | null> {
  try {
    const res = await fetcher(withBase("/health"), { credentials: "same-origin" });
    if (!res.ok) return null;
    const body = (await res.json()) as { version?: unknown };
    return typeof body.version === "string" && body.version ? body.version : null;
  } catch {
    return null;
  }
}

/**
 * First load after an upgrade: the sheet, then a pointer. The version is
 * recorded at once (a reload before the sheet shows does not show it twice);
 * the sheet itself waits `delayMs` so it does not compete with the first view.
 */
export async function bootWhatsNew(version?: string | null, delayMs = 0): Promise<boolean> {
  const running = version === undefined ? await runningVersion() : version;
  if (!running) return false;
  const before = previousVersion();
  if (before === running) return false;
  set(SEEN_KEY, running);
  if (!before || compareVersions(before, running) >= 0) return false;
  const notes = notesBetween(before, running);
  if (!notes.length) return false;
  if (delayMs > 0) await new Promise((resolve) => setTimeout(resolve, delayMs));
  await showWhatsNew(running, notes);
  showPointers(notes);
  return true;
}

// --------------------------------------------------------------- update banner

/** The home-page line: a newer release, and the command or procedure that installs it. */
export async function paintUpdateBanner(host: HTMLElement | null = typeof document !== "undefined" ? document.getElementById("update-banner") : null): Promise<boolean> {
  if (!host) return false;
  let status: Awaited<ReturnType<typeof getUpdateStatus>> = null;
  try {
    status = await getUpdateStatus();
  } catch {
    return false; // a team member (admin only) or an older daemon: nothing to say
  }
  const check = status && status.check;
  if (!status || !check || check.status !== "update_available" || !check.latest) return false;
  if (get(UPDATE_KEY) === check.latest) return false;
  host.innerHTML = "";
  const text = node("div", "update-banner-text");
  text.appendChild(node("strong", undefined, newsT("news.update.banner", check.latest, status.running)));
  const channel = status.channel && status.channel.id;
  const inPlace = IN_PLACE_CHANNELS.has(channel);
  text.appendChild(
    node("span", undefined, " " + (inPlace ? newsT("news.update.bannerRun") : updateT("update.channelGuide." + (channel || "unknown")))),
  );
  host.appendChild(text);
  if (inPlace) {
    host.appendChild(node("code", "update-banner-cmd", UPDATE_COMMAND));
    const copy = node("button", "outline-btn small", newsT("news.update.copy"));
    copy.type = "button";
    copy.onclick = () => {
      void copyText(UPDATE_COMMAND).then(() => {
        copy.textContent = newsT("news.update.copied");
      });
    };
    host.appendChild(copy);
  }
  const close = node("button", "icon-ghost update-banner-close", "×");
  close.type = "button";
  close.setAttribute("aria-label", newsT("news.update.dismiss"));
  close.title = newsT("news.update.dismiss");
  close.onclick = () => {
    set(UPDATE_KEY, check.latest);
    host.classList.add("hidden");
  };
  host.appendChild(close);
  host.classList.remove("hidden");
  return true;
}
