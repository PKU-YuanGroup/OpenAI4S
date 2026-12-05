import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const mocks = vi.hoisted(() => ({
  hint: vi.fn(),
  announce: vi.fn(),
  turnDone: vi.fn(),
  openCustomize: vi.fn(async (_tab: string) => undefined),
}));

vi.mock("../customize", () => ({ openCustomize: mocks.openCustomize }));
vi.mock("../customize/host", () => ({ hint: mocks.hint }));
vi.mock("../customize/notebook-sync", () => ({ announceNotebookSwitch: mocks.announce }));
vi.mock("./kernel", () => ({ notebookOnTurnDone: mocks.turnDone }));

import {
  manualCellsBusy,
  manualCellsSwitch,
  parseManualCellsSwitch,
  requestManualCellsSwitch,
  resetManualCellsSwitch,
  showManualCellsSetting,
  turnOnManualCells,
} from "./manual-cells";
import { nbT } from "./copy";

beforeEach(() => {
  resetManualCellsSwitch();
  vi.clearAllMocks();
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("G-74 manual-cells switch from the Notebook", () => {
  it("reads the daemon's switch once per page", async () => {
    const read = vi.fn(async () => ({ repl_enabled: false, env_forced: false, can_change: true }));
    await requestManualCellsSwitch(read);
    await requestManualCellsSwitch(read);
    expect(read).toHaveBeenCalledTimes(1);
    expect(manualCellsSwitch.value).toEqual({ repl_enabled: false, env_forced: false, can_change: true });
  });

  it("keeps the plain path when the daemon has no such switch", async () => {
    await requestManualCellsSwitch(async () => {
      throw new Error("HTTP 404");
    });
    expect(manualCellsSwitch.value).toBeNull();
    expect(parseManualCellsSwitch({ error: "nope" })).toBeNull();
  });

  it("turns the switch on the way Settings does and tells the open Notebook", async () => {
    manualCellsSwitch.value = { repl_enabled: false, env_forced: false, can_change: true };
    const put = vi.fn(async () => ({ repl_enabled: true, env_forced: false, can_change: true }));
    expect(await turnOnManualCells(put)).toBe(true);
    expect(put).toHaveBeenCalledTimes(1);
    expect(manualCellsSwitch.value?.repl_enabled).toBe(true);
    expect(mocks.turnDone).toHaveBeenCalledTimes(1);
    expect(mocks.announce).toHaveBeenCalledTimes(1);
    expect(mocks.hint).toHaveBeenCalledWith(nbT("nb.readonly.turnedOn"));
    expect(manualCellsBusy.value).toBe(false);
  });

  it("never asks the daemon when this user may not change it", async () => {
    manualCellsSwitch.value = { repl_enabled: false, env_forced: false, can_change: false };
    const put = vi.fn(async () => ({}));
    expect(await turnOnManualCells(put)).toBe(false);
    expect(put).not.toHaveBeenCalled();
  });

  it("reports a refusal and leaves the switch off", async () => {
    manualCellsSwitch.value = { repl_enabled: false, env_forced: false, can_change: true };
    const put = vi.fn(async () => {
      throw new Error("HTTP 500");
    });
    expect(await turnOnManualCells(put)).toBe(false);
    expect(manualCellsSwitch.value?.repl_enabled).toBe(false);
    expect(mocks.turnDone).not.toHaveBeenCalled();
    expect(mocks.hint).toHaveBeenCalledWith(nbT("nb.readonly.failed", "HTTP 500"), true);
  });

  it("opens Settings on General with the switch in view and focused", async () => {
    const focus = vi.fn();
    const scrollIntoView = vi.fn();
    const button = { disabled: false, focus };
    const row = { scrollIntoView, querySelector: () => button };
    vi.stubGlobal("document", {
      querySelector: (selector: string) => (selector === '[data-setting="notebook-repl"]' ? row : null),
    });
    expect(await showManualCellsSetting(mocks.openCustomize)).toBe(true);
    expect(mocks.openCustomize).toHaveBeenCalledWith("general");
    expect(scrollIntoView).toHaveBeenCalled();
    expect(focus).toHaveBeenCalled();
  });
});
