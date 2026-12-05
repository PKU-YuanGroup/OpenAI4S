import { afterEach, describe, expect, it, vi } from "vitest";
import { labTabChoice, labTabHidden, latestRead, noteLabPrepared, setLabTabHidden } from "./LabPanel";
import { categoryLabel, plainIntro } from "./MarketPanel";

// NAV-6: the Lab tab sits in every session; people who never run instrument
// experiments can hide it, and the choice survives a reload.
describe("hiding the Lab tab", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("is remembered per browser and shown on the page", () => {
    const store = new Map<string, string>();
    vi.stubGlobal("localStorage", {
      getItem: (key: string) => store.get(key) ?? null,
      setItem: (key: string, value: string) => store.set(key, value),
      removeItem: (key: string) => store.delete(key),
    });
    const classes = new Set<string>();
    vi.stubGlobal("document", {
      body: { classList: { toggle: (name: string, on: boolean) => (on ? classes.add(name) : classes.delete(name)) } },
      querySelector: () => null,
    });
    // UI-1: with no choice made the tab is hidden until the lab is set up.
    noteLabPrepared(false);
    expect(labTabHidden()).toBe(true);
    setLabTabHidden(true);
    expect(labTabHidden()).toBe(true);
    expect(classes.has("lab-tab-hidden")).toBe(true);
    setLabTabHidden(false);
    expect(labTabHidden()).toBe(false);
    expect(classes.has("lab-tab-hidden")).toBe(false);
  });

  it("appears on its own once the lab is set up, unless the person chose", () => {
    const store = new Map<string, string>();
    vi.stubGlobal("localStorage", {
      getItem: (key: string) => store.get(key) ?? null,
      setItem: (key: string, value: string) => store.set(key, value),
    });
    const classes = new Set<string>();
    vi.stubGlobal("document", {
      body: { classList: { toggle: (name: string, on: boolean) => (on ? classes.add(name) : classes.delete(name)) } },
      querySelector: () => null,
    });
    noteLabPrepared(false);
    expect(labTabChoice()).toBeNull();
    expect(labTabHidden()).toBe(true);

    noteLabPrepared(true);
    expect(labTabHidden()).toBe(false);
    expect(classes.has("lab-tab-hidden")).toBe(false);

    // An explicit "hidden" outlives a prepared lab ...
    store.set("os-lab-tab", "hidden");
    expect(labTabHidden()).toBe(true);
    // ... and an explicit "shown" outlives one that is not set up.
    noteLabPrepared(false);
    setLabTabHidden(false);
    expect(store.get("os-lab-tab")).toBe("shown");
    expect(labTabHidden()).toBe(false);
  });
});

describe("lab panel helpers", () => {
  it("keeps only the most recent read of the dose-response curves", () => {
    const curve = (read_id: string, row: string) => ({
      read_id,
      row,
      compound_id: row,
      plate_id: "PL-1",
      concentrations_uM: [1],
      activity_pct: [50],
    });
    expect(latestRead([curve("RD-1", "A"), curve("RD-2", "A"), curve("RD-2", "B")]).map((c) => c.row)).toEqual(["A", "B"]);
    expect(latestRead([])).toEqual([]);
  });

  it("shows market introductions without code backticks", () => {
    expect(plainIntro("It reads `x` and `y`.")).toBe("It reads x and y.");
  });

  it("passes unknown categories through", () => {
    expect(categoryLabel("Something new")).toBe("Something new");
  });
});

// G-132: an importable OpenMHS (true on every source checkout, through its
// submodule) used to show the tab; it now waits for a lab the operator started
// or gave a device.
vi.mock("../timeline/api", () => ({ api: vi.fn() }));

describe("the Lab tab waits for a prepared lab", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  const classes = new Set<string>();

  async function bootWith(status: unknown): Promise<boolean> {
    vi.stubGlobal("localStorage", { getItem: () => null, setItem: () => undefined });
    vi.stubGlobal("document", {
      body: { classList: { toggle: (name: string, on: boolean) => (on ? classes.add(name) : classes.delete(name)) } },
      querySelector: () => null,
      getElementById: () => null,
    });
    const { api } = await import("../timeline/api");
    vi.mocked(api).mockResolvedValue(status);
    const { bootLabTab } = await import("./index");
    noteLabPrepared(true);
    noteLabPrepared(false);
    expect(classes.has("lab-tab-hidden")).toBe(true);
    await bootLabTab();
    return labTabHidden();
  }

  it("stays hidden when OpenMHS is importable but the lab was never started", async () => {
    expect(await bootWith({ available: true, prepared: false, endpoints: [] })).toBe(true);
    expect(classes.has("lab-tab-hidden")).toBe(true);
  });

  it("stays hidden on a status without the prepared field", async () => {
    expect(await bootWith({ available: true })).toBe(true);
  });

  it("appears once the lab was started or given a device", async () => {
    expect(await bootWith({ available: true, prepared: true })).toBe(false);
    expect(classes.has("lab-tab-hidden")).toBe(false);
  });
});
