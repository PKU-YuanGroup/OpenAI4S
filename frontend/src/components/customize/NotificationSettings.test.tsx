/**
 * G-42: Settings -> General has three notification switches; turning desktop
 * notifications on asks the browser from that click.
 */
import { afterEach, describe, expect, it, vi } from "vitest";

vi.mock("preact/hooks", () => ({
  useState: (initial: unknown) => [typeof initial === "function" ? (initial as () => unknown)() : initial, () => undefined],
  useEffect: () => undefined,
  useRef: (value: unknown) => ({ current: value }),
}));

const calls = vi.hoisted(() => ({ desktop: [] as boolean[], sound: [] as boolean[], badge: [] as boolean[] }));
vi.mock("../../features/sessions/notify", async (orig) => ({
  ...(await orig<typeof import("../../features/sessions/notify")>()),
  setDesktop: async (on: boolean) => {
    calls.desktop.push(on);
    return { on, denied: false };
  },
  setSound: (on: boolean) => {
    calls.sound.push(on);
    return true;
  },
  setBadge: (on: boolean) => void calls.badge.push(on),
  desktopSupported: () => true,
  desktopPermission: () => "default",
}));

import { notifyT } from "../../features/sessions/notify";
import { NotificationSettings } from "./GeneralTab";
import { Toggle } from "./ui";

type VNode = { type?: unknown; props?: Record<string, unknown> & { children?: unknown } };

function toggles(node: unknown, out: VNode[] = []): VNode[] {
  if (!node || typeof node !== "object") return out;
  if (Array.isArray(node)) {
    node.forEach((child) => toggles(child, out));
    return out;
  }
  const vnode = node as VNode;
  if (vnode.type === Toggle) out.push(vnode);
  toggles(vnode.props?.children, out);
  return out;
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("the notification switches in Settings", () => {
  it("are three, labelled, and each calls its own setter from the click", () => {
    vi.stubGlobal("localStorage", { getItem: () => null, setItem: () => undefined });
    const found = toggles(NotificationSettings());
    expect(found.map((t) => t.props?.label)).toEqual([
      notifyT("notify.desktop"),
      notifyT("notify.sound"),
      notifyT("notify.badge"),
    ]);
    expect(found.map((t) => t.props?.on)).toEqual([false, false, true]);
    found.forEach((t) => (t.props?.onClick as () => void)());
    expect(calls).toEqual({ desktop: [true], sound: [true], badge: [false] });
  });
});
