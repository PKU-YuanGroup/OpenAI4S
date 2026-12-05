/**
 * G-42: tell the person when the open session needs them or is done while
 * they are in another tab.
 *
 * Only the tab title changed (⏳, "(Approval needed)"), and an approval card
 * once waited almost two minutes in a tab nobody was looking at. Three
 * switches in Settings -> General, each kept in this browser:
 *
 * - desktop: a system notification through the browser's Notification API.
 *   Permission is asked only from the click that turns the switch on, never
 *   on load; a refused permission leaves it off and says why.
 * - sound: a short tone (Web Audio, no file). The audio context is created by
 *   that switch's click, which is what lets it play later from a hidden tab.
 * - badge: a dot on the tab's icon until the tab is looked at again.
 *
 * Something happens only while the page is hidden: a turn of the open session
 * finishing, an approval it waits for, a question it asks. Storage is a
 * convenience: every read and write is wrapped, and blocked storage means the
 * defaults (badge on, the other two off).
 */

import { effect } from "@preact/signals";
import { copyLookup, type CopyTable } from "../../i18n/copy";
import { _titleName, currentId } from "../../stores/session";
import { running } from "../../stores/stream";
import { approvalPendingFor } from "../messages/approval";

const COPY: CopyTable = {
  zh: {
    "notify.head": "通知",
    "notify.desc": "当前会话完成、需要批准或向你提问时，如果你在别的标签页，就提醒你。",
    "notify.desktop": "系统通知",
    "notify.desktopDesc": "由浏览器显示的通知；打开时浏览器会请求一次权限。",
    "notify.desktopDenied": "浏览器拒绝了通知权限；请在浏览器的网站设置里允许本站通知后再打开。",
    "notify.desktopUnsupported": "这个浏览器不支持系统通知。",
    "notify.sound": "提示音",
    "notify.soundDesc": "播放一声短提示音。",
    "notify.badge": "标签页图标角标",
    "notify.badgeDesc": "在标签页图标上显示一个圆点，回到该标签页后消失。",
    "notify.done": "已完成",
    "notify.approval": "需要你批准",
    "notify.question": "有问题要问你",
  },
  en: {
    "notify.head": "Notifications",
    "notify.desc": "When the open session finishes, needs an approval or asks you something while you are in another tab.",
    "notify.desktop": "Desktop notifications",
    "notify.desktopDesc": "Shown by the browser; turning this on asks the browser for permission once.",
    "notify.desktopDenied": "The browser refused notifications. Allow them for this site in the browser's site settings, then turn this on again.",
    "notify.desktopUnsupported": "This browser has no desktop notifications.",
    "notify.sound": "Sound",
    "notify.soundDesc": "Play a short tone.",
    "notify.badge": "Tab icon badge",
    "notify.badgeDesc": "A dot on the tab's icon until you look at the tab again.",
    "notify.done": "Finished",
    "notify.approval": "Needs your approval",
    "notify.question": "Has a question for you",
  },
};

export const notifyT = copyLookup(COPY);

export type NotifyPrefs = { desktop: boolean; sound: boolean; badge: boolean };
export type NotifyKind = "done" | "approval" | "question";

const KEY = "os-notify";
export const DEFAULT_PREFS: NotifyPrefs = { desktop: false, sound: false, badge: true };

export function readPrefs(): NotifyPrefs {
  try {
    const raw = localStorage.getItem(KEY);
    const value = raw ? (JSON.parse(raw) as Partial<NotifyPrefs>) : {};
    return {
      desktop: typeof value.desktop === "boolean" ? value.desktop : DEFAULT_PREFS.desktop,
      sound: typeof value.sound === "boolean" ? value.sound : DEFAULT_PREFS.sound,
      badge: typeof value.badge === "boolean" ? value.badge : DEFAULT_PREFS.badge,
    };
  } catch {
    return { ...DEFAULT_PREFS };
  }
}

function writePrefs(prefs: NotifyPrefs): void {
  try {
    localStorage.setItem(KEY, JSON.stringify(prefs));
  } catch {
    /* blocked storage: the switch lasts for this page */
  }
}

let sessionPrefs: NotifyPrefs | null = null;

export function prefs(): NotifyPrefs {
  return sessionPrefs || (sessionPrefs = readPrefs());
}

function setPref(name: keyof NotifyPrefs, on: boolean): NotifyPrefs {
  const next = { ...prefs(), [name]: on };
  sessionPrefs = next;
  writePrefs(next);
  return next;
}

type NotificationCtor = {
  permission: string;
  requestPermission: () => Promise<string>;
  new (title: string, options?: { body?: string; tag?: string }): { onclick: (() => void) | null; close: () => void };
};

function notificationApi(): NotificationCtor | null {
  const api = (globalThis as { Notification?: unknown }).Notification;
  return typeof api === "function" ? (api as unknown as NotificationCtor) : null;
}

export function desktopSupported(): boolean {
  return !!notificationApi();
}

export function desktopPermission(): string {
  return notificationApi()?.permission || "unsupported";
}

/**
 * The desktop switch's click. Turning it on asks for permission here, from
 * the click, and stays off unless the browser grants it.
 */
export async function setDesktop(on: boolean): Promise<{ on: boolean; denied: boolean }> {
  const api = notificationApi();
  if (!on || !api) {
    setPref("desktop", false);
    return { on: false, denied: false };
  }
  let permission = api.permission;
  if (permission === "default") {
    try {
      permission = await api.requestPermission();
    } catch {
      permission = "denied";
    }
  }
  const granted = permission === "granted";
  setPref("desktop", granted);
  return { on: granted, denied: !granted };
}

type ToneContext = {
  state: string;
  currentTime: number;
  destination: unknown;
  resume: () => Promise<void>;
  createOscillator: () => { frequency: { value: number }; connect: (n: unknown) => unknown; start: (t?: number) => void; stop: (t?: number) => void };
  createGain: () => { gain: { value: number; setValueAtTime: (v: number, t: number) => void; exponentialRampToValueAtTime: (v: number, t: number) => void }; connect: (n: unknown) => unknown };
};

let audio: ToneContext | null = null;

function playTone(): boolean {
  const ctx = audio;
  if (!ctx) return false;
  try {
    if (ctx.state === "suspended") void ctx.resume();
    const osc = ctx.createOscillator();
    const gain = ctx.createGain();
    const now = ctx.currentTime;
    osc.frequency.value = 880;
    gain.gain.setValueAtTime(0.12, now);
    gain.gain.exponentialRampToValueAtTime(0.0001, now + 0.35);
    osc.connect(gain);
    gain.connect(ctx.destination);
    osc.start(now);
    osc.stop(now + 0.35);
    return true;
  } catch {
    return false;
  }
}

/** The sound switch's click: the audio context is made here (a user gesture) and plays once. */
export function setSound(on: boolean): boolean {
  setPref("sound", on);
  if (!on) return false;
  if (!audio) {
    const Ctor = (globalThis as { AudioContext?: new () => ToneContext }).AudioContext;
    if (typeof Ctor !== "function") return false;
    try {
      audio = new Ctor();
    } catch {
      return false;
    }
  }
  return playTone();
}

export function setBadge(on: boolean): void {
  setPref("badge", on);
  if (!on) clearBadge();
}

// ------------------------------------------------------------- tab icon badge

let unseen = 0;
let savedIcon: string | null = null;

function iconLink(): HTMLLinkElement | null {
  if (typeof document === "undefined" || typeof document.querySelector !== "function") return null;
  return document.querySelector("link[rel~='icon']");
}

export function unseenCount(): number {
  return unseen;
}

/** Draw a dot on the current tab icon. The animated icon pauses while the tab is hidden, so it stays. */
function paintBadge(): void {
  const link = iconLink();
  if (!link || typeof document.createElement !== "function") return;
  if (savedIcon == null) savedIcon = link.href;
  const canvas = document.createElement("canvas");
  const ctx = typeof canvas.getContext === "function" ? canvas.getContext("2d") : null;
  if (!ctx) return;
  canvas.width = canvas.height = 64;
  const dot = (): void => {
    ctx.beginPath();
    ctx.arc(48, 16, 14, 0, Math.PI * 2);
    ctx.fillStyle = "#c2412d";
    ctx.fill();
    try {
      link.href = canvas.toDataURL("image/png");
    } catch {
      /* a tainted canvas: no badge */
    }
  };
  if (typeof Image !== "function" || !savedIcon) {
    dot();
    return;
  }
  const img = new Image();
  img.onload = () => {
    ctx.drawImage(img, 0, 0, 64, 64);
    dot();
  };
  img.onerror = dot;
  img.src = savedIcon;
}

export function clearBadge(): void {
  unseen = 0;
  const link = iconLink();
  if (link && savedIcon != null) link.href = savedIcon;
  savedIcon = null;
}

// ------------------------------------------------------------------- events

function pageHidden(): boolean {
  return typeof document !== "undefined" && document.visibilityState === "hidden";
}

const told = new Set<string>();

/**
 * Something the person should know about happened in the open session. Does
 * nothing while they are looking at the page, or twice for the same `key`.
 */
export function notifyEvent(kind: NotifyKind, key?: string): boolean {
  if (!pageHidden()) return false;
  if (key) {
    if (told.has(key)) return false;
    told.add(key);
  }
  const p = prefs();
  if (p.badge) {
    unseen += 1;
    paintBadge();
  }
  if (p.sound) playTone();
  const api = notificationApi();
  if (p.desktop && api && api.permission === "granted") {
    try {
      const n = new api(_titleName.value || "OpenAI4S", { body: notifyT("notify." + kind), tag: "openai4s-" + kind });
      n.onclick = () => {
        try {
          window.focus();
        } catch {
          /* nothing to focus */
        }
        n.close();
      };
    } catch {
      /* a browser that refuses page notifications (some mobile ones) */
    }
  }
  return true;
}

/** A question card arrived for the open session (send/handlers.ts). */
export function noteQuestionAsked(questionId: string): void {
  notifyEvent("question", "question:" + questionId);
}

let booted = false;

/** Watch the open session's turn and approval; clear the badge when the tab is seen. */
export function bootNotifications(): void {
  if (booted || typeof document === "undefined") return;
  booted = true;
  let wasRunning = !!running.value;
  let runningFor: string | null = wasRunning ? currentId.value : null;
  effect(() => {
    const now = !!running.value;
    const fid = currentId.value;
    if (now && !wasRunning) runningFor = fid;
    if (!now && wasRunning && fid && fid === runningFor) notifyEvent("done");
    wasRunning = now;
  });
  let approvalFor: string | null = approvalPendingFor.value;
  effect(() => {
    const fid = approvalPendingFor.value;
    if (fid && fid !== approvalFor) notifyEvent("approval");
    approvalFor = fid;
  });
  if (typeof document.addEventListener === "function") {
    document.addEventListener("visibilitychange", () => {
      if (!pageHidden()) clearBadge();
    });
  }
}

/** Tests: forget what was told and the cached switches. */
export function resetNotifications(): void {
  told.clear();
  sessionPrefs = null;
  unseen = 0;
  savedIcon = null;
  audio = null;
}
