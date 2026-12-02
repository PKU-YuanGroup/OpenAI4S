import { afterEach, describe, expect, it, vi } from "vitest";

/**
 * H-94: at 1440 px the right-hand panel was ~400 px: the provenance tabs did
 * not fit on one line and code wrapped at every line. Opening a file gives the
 * panel 40% of the window (680–960 px) unless the reader dragged it to a
 * width, which is remembered; and a narrow moment no longer shrinks the panel
 * for the rest of the visit.
 */

type Env = {
  props: Map<string, string>;
  store: Map<string, string>;
  listeners: Map<string, () => void>;
  window: { innerWidth: number; addEventListener: (name: string, fn: () => void) => void };
};

function stubPage(innerWidth: number, saved: Record<string, string> = {}): Env {
  const props = new Map<string, string>([["--dock-w", "680px"], ["--side-w", "272px"]]);
  const store = new Map<string, string>(Object.entries(saved));
  const listeners = new Map<string, () => void>();
  const win = {
    innerWidth,
    addEventListener: (name: string, fn: () => void) => void listeners.set(name, fn),
  };
  vi.stubGlobal("window", win);
  vi.stubGlobal("document", {
    documentElement: {
      style: {
        setProperty(name: string, value: string) {
          props.set(name, value);
        },
      },
    },
    querySelector: () => null,
  });
  vi.stubGlobal("getComputedStyle", () => ({ getPropertyValue: (name: string) => props.get(name) || "" }));
  vi.stubGlobal("localStorage", {
    getItem: (key: string) => store.get(key) ?? null,
    setItem: (key: string, value: string) => void store.set(key, value),
  });
  return { props, store, listeners, window: win };
}

describe("H-94 the panel's width for an opened file", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.resetModules();
  });

  it("is 40% of the window, at least 680 px and at most 960 px", async () => {
    const { artifactDockWidth } = await import("./resizer");
    expect(artifactDockWidth(1440)).toBe(680);
    expect(artifactDockWidth(1920)).toBe(768);
    expect(artifactDockWidth(1920)).toBeGreaterThanOrEqual(1920 * 0.4);
    expect(artifactDockWidth(3000)).toBe(960);
    expect(artifactDockWidth(1024)).toBe(680);
  });

  it("opening a file sets that width when the reader never dragged the panel", async () => {
    const env = stubPage(1920);
    env.props.set("--dock-w", "400px");
    const { fitDockForArtifact } = await import("./resizer");
    fitDockForArtifact();
    expect(env.props.get("--dock-w")).toBe("768px");
  });

  it("a width the reader dragged to is remembered and wins", async () => {
    const env = stubPage(1920, { "os-dock-w": "520" });
    const { fitDockForArtifact, restoreColWidths } = await import("./resizer");
    restoreColWidths();
    expect(env.props.get("--dock-w")).toBe("520px");
    fitDockForArtifact();
    expect(env.props.get("--dock-w")).toBe("520px");
  });

  it("a narrow moment does not leave the panel narrow at 1440 px", async () => {
    const env = stubPage(1440);
    const { initColResizers } = await import("./resizer");
    initColResizers();
    const resize = env.listeners.get("resize");
    expect(resize).toBeTypeOf("function");
    env.window.innerWidth = 760;
    resize!();
    env.window.innerWidth = 1440;
    resize!();
    // The stylesheet fits the width to a narrow window; the chosen width stays.
    expect(env.props.get("--dock-w")).toBe("680px");
  });

  it("a remembered width is not cut to a narrow first window", async () => {
    const env = stubPage(800, { "os-dock-w": "900" });
    const { restoreColWidths } = await import("./resizer");
    restoreColWidths();
    expect(env.props.get("--dock-w")).toBe("900px");
  });
});
