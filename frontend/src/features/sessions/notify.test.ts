/**
 * G-42: a turn that finishes, an approval it needs or a question it asks
 * while the tab is hidden reaches the person: a desktop notification
 * (permission asked only from the switch's click), a sound, a tab-icon badge.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { _titleName, currentId } from "../../stores/session";
import { resetStoreFields } from "../../stores/signal-field";
import { running } from "../../stores/stream";
import { approvalPendingFor } from "../messages/approval";
import {
  DEFAULT_PREFS,
  bootNotifications,
  clearBadge,
  noteQuestionAsked,
  notifyEvent,
  notifyT,
  prefs,
  readPrefs,
  resetNotifications,
  setBadge,
  setDesktop,
  setSound,
  unseenCount,
} from "./notify";

let visibility = "hidden";
let store: Map<string, string>;
const link = { href: "/static/favicon_anim_64.gif" };
const listeners: Record<string, () => void> = {};
const shown: Array<{ title: string; body?: string }> = [];
let permission = "default";
const requestPermission = vi.fn(async () => permission);

class FakeNotification {
  static get permission(): string {
    return permission;
  }
  static requestPermission = requestPermission;
  onclick: (() => void) | null = null;
  constructor(title: string, options?: { body?: string }) {
    shown.push({ title, body: options?.body });
  }
  close(): void {}
}

const tones: number[] = [];

class FakeAudio {
  state = "running";
  currentTime = 0;
  destination = {};
  resume = async () => undefined;
  createOscillator() {
    return { frequency: { value: 0 }, connect: () => undefined, start: () => void tones.push(1), stop: () => undefined };
  }
  createGain() {
    return { gain: { value: 0, setValueAtTime: () => undefined, exponentialRampToValueAtTime: () => undefined }, connect: () => undefined };
  }
}

beforeEach(() => {
  resetStoreFields();
  resetNotifications();
  visibility = "hidden";
  store = new Map();
  link.href = "/static/favicon_anim_64.gif";
  shown.length = 0;
  tones.length = 0;
  permission = "default";
  requestPermission.mockClear();
  vi.stubGlobal("localStorage", {
    getItem: (k: string) => store.get(k) ?? null,
    setItem: (k: string, v: string) => void store.set(k, v),
  });
  vi.stubGlobal("document", {
    get visibilityState() {
      return visibility;
    },
    querySelector: (sel: string) => (sel.includes("icon") ? link : null),
    createElement: () => ({
      width: 0,
      height: 0,
      getContext: () => ({ beginPath() {}, arc() {}, fill() {}, drawImage() {}, fillStyle: "" }),
      toDataURL: () => "data:image/png;base64,BADGE",
    }),
    addEventListener: (type: string, fn: () => void) => {
      listeners[type] = fn;
    },
  });
  vi.stubGlobal("Notification", FakeNotification);
  vi.stubGlobal("AudioContext", FakeAudio);
  vi.stubGlobal("window", { focus: vi.fn() });
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("the notification switches", () => {
  it("default to the badge only, and survive blocked storage", () => {
    expect(readPrefs()).toEqual(DEFAULT_PREFS);
    vi.stubGlobal("localStorage", {
      getItem: () => {
        throw new Error("blocked");
      },
      setItem: () => {
        throw new Error("blocked");
      },
    });
    expect(readPrefs()).toEqual(DEFAULT_PREFS);
    expect(() => setBadge(false)).not.toThrow();
    expect(prefs().badge).toBe(false);
  });

  it("ask for desktop permission only from the switch, and stay off when refused", async () => {
    bootNotifications();
    expect(requestPermission).not.toHaveBeenCalled(); // never on load
    permission = "denied";
    expect(await setDesktop(true)).toEqual({ on: false, denied: true });
    expect(prefs().desktop).toBe(false);
    permission = "default";
    requestPermission.mockImplementationOnce(async () => "granted");
    expect(await setDesktop(true)).toEqual({ on: true, denied: false });
    // Asked once: a refusal already given is not asked again.
    expect(requestPermission).toHaveBeenCalledTimes(1);
    expect(JSON.parse(store.get("os-notify")!).desktop).toBe(true);
  });
});

describe("a notice", () => {
  it("is nothing while the person looks at the page", () => {
    visibility = "visible";
    expect(notifyEvent("done")).toBe(false);
    expect(unseenCount()).toBe(0);
  });

  it("badges the tab icon, plays the tone and shows a desktop notification while hidden", async () => {
    _titleName.value = "Titration fit";
    permission = "granted";
    await setDesktop(true);
    setSound(true); // the switch's click makes the audio context and plays once
    tones.length = 0;
    expect(notifyEvent("approval")).toBe(true);
    expect(unseenCount()).toBe(1);
    expect(link.href).toBe("data:image/png;base64,BADGE");
    expect(tones).toHaveLength(1);
    expect(shown).toEqual([{ title: "Titration fit", body: notifyT("notify.approval") }]);
    clearBadge();
    expect(link.href).toBe("/static/favicon_anim_64.gif");
  });

  it("follows the open session's turn and approval, once per question", () => {
    bootNotifications();
    currentId.value = "f1";
    running.value = true;
    running.value = false;
    expect(unseenCount()).toBe(1);
    approvalPendingFor.value = "f1";
    expect(unseenCount()).toBe(2);
    noteQuestionAsked("q-1");
    noteQuestionAsked("q-1"); // a replayed request
    expect(unseenCount()).toBe(3);
    visibility = "visible";
    listeners.visibilitychange!();
    expect(unseenCount()).toBe(0);
  });
});
