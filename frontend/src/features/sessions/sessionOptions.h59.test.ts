/**
 * H-59: the session options menu's Memory, Specialist and Compute rows opened
 * the Settings page, where a switch changed every session. Each now acts on
 * this session in one line -- a switch, a picker, the run-location dialog --
 * and a single gear item is the menu's one way to Settings.
 */

import { beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("./chrome", () => ({ hint: vi.fn(), openMenu: vi.fn(), ensureActivateKeys: vi.fn() }));
vi.mock("./conversation", () => ({ openConversation: vi.fn(), resumeWatch: vi.fn() }));
vi.mock("./compute", () => ({ openRunLocationDialog: vi.fn() }));
vi.mock("../customize", () => ({ openCustomize: vi.fn(async () => {}) }));
vi.mock("../automode", () => ({
  autoModeMenuItem: () => ({ node: { autoMode: true } }),
  beginAutoModeStatusRead: vi.fn(),
}));

import { t } from "../../i18n";
import { currentId } from "../../stores/session";
import { resetStoreFields } from "../../stores/signal-field";
import { openCustomize } from "../customize";
import { sessionOptionsMenu } from "./actions";
import { openMenu, type MenuItem } from "./chrome";
import { openRunLocationDialog } from "./compute";
import { optionsMenuCopy } from "./copy";

const SPECIALISTS = [
  { name: "SCOUT", description: "Read-only scout", source: "bundled", enabled: true },
  { name: "qpcr-checker", description: "Checks qPCR plates", source: "custom", enabled: false },
];

let patches: Array<{ url: string; body: unknown }> = [];

async function openOptions(settings: Record<string, unknown>): Promise<MenuItem[]> {
  vi.stubGlobal("document", {
    createElement: () => ({ setAttribute() {}, appendChild() {}, classList: { add() {} }, style: {} }),
    querySelector: () => null,
  });
  vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
    if (init?.method === "PATCH") {
      patches.push({ url: String(url), body: JSON.parse(String(init.body)) });
      return new Response("{}");
    }
    return new Response(JSON.stringify(String(url).endsWith("/review-settings") ? settings : {}));
  });
  currentId.value = "f";
  await sessionOptionsMenu({} as Element);
  return vi.mocked(openMenu).mock.calls.at(-1)![1] as MenuItem[];
}

const byLabel = (items: MenuItem[], start: string) =>
  items.find((item) => typeof item.label === "string" && item.label.replace(/^✓ {2}/, "").startsWith(start))!;

beforeEach(() => {
  resetStoreFields();
  patches = [];
  vi.mocked(openMenu).mockReset();
  vi.mocked(openRunLocationDialog).mockReset();
  vi.mocked(openCustomize).mockClear();
  vi.unstubAllGlobals();
});

describe("session options act on this session (H-59)", () => {
  it("switches this session's memory, picks its specialists and opens its compute", async () => {
    const items = await openOptions({ memory_enabled: true, memory_global: true, specialists: SPECIALISTS });
    const memory = byLabel(items, t("composer.option.memory"));
    const specialist = byLabel(items, t("composer.option.specialist"));
    const compute = byLabel(items, t("composer.option.compute"));
    // One line each: no second "what Settings has" line.
    expect([memory.desc, specialist.desc, compute.desc]).toEqual([undefined, undefined, undefined]);
    expect(memory.label).toBe("✓  " + t("composer.option.memory"));
    expect(specialist.label).toBe(t("composer.option.specialist") + " · 1/2");

    memory.onClick!();
    await vi.waitFor(() => expect(patches).toHaveLength(1));
    expect(patches[0]).toEqual({ url: expect.stringMatching(/\/frames\/f\/review-settings$/), body: { memory_enabled: false } });

    compute.onClick!();
    expect(openRunLocationDialog).toHaveBeenCalledExactlyOnceWith("f");

    specialist.onClick!();
    const picker = vi.mocked(openMenu).mock.calls.at(-1)![1] as MenuItem[];
    expect(picker.map((item) => item.label)).toEqual(["✓  SCOUT", "qpcr-checker"]);
    picker[1]!.onClick!();
    await vi.waitFor(() => expect(patches).toHaveLength(2));
    expect(patches[1]!.body).toEqual({ specialists: { "qpcr-checker": true } });

    // None of the three went to the Settings page.
    expect(openCustomize).not.toHaveBeenCalled();
  });

  it("has one gear item that leads to Settings", async () => {
    const items = await openOptions({ memory_enabled: true, memory_global: true, specialists: SPECIALISTS });
    const gears = items.filter((item) => item.icon === "settings");
    expect(gears).toHaveLength(1);
    expect(gears[0]!.label).toBe(optionsMenuCopy("groupSettings"));
    gears[0]!.onClick!();
    expect(openCustomize).toHaveBeenCalledExactlyOnceWith();
  });

  it("says when Settings has memory off, instead of a switch that cannot turn it on", async () => {
    const items = await openOptions({ memory_enabled: true, memory_global: false, specialists: [] });
    const memory = byLabel(items, t("composer.option.memory"));
    expect(memory.label).toBe(`${t("composer.option.memory")} · ${optionsMenuCopy("memoryOffInSettings")}`);
    memory.onClick!();
    expect(openCustomize).toHaveBeenCalledExactlyOnceWith("memory");
    expect(patches).toEqual([]);
  });
});
