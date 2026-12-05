/**
 * G-39: the palette's new commands (compute monitor, next / previous panel
 * tab), a result mentioned into the message (⇧↵) or opened beside the current
 * view in a new tab (⌘↵), and the scope switch between this project and
 * every project.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { skillsCatalog } from "../../stores/customize";
import { currentId, project } from "../../stores/session";
import { resetStoreFields } from "../../stores/signal-field";
import { clearMentions, composerMentions } from "../autocomplete/mentions";
import { cmdT } from "./commands-copy";

type Tab = { dataset: Record<string, string>; active: boolean; clicked: number; classList: { contains: (c: string) => boolean }; click: () => void };

function tab(id: string, active = false): Tab {
  const node: Tab = {
    dataset: { dockTab: id },
    active,
    clicked: 0,
    classList: { contains: (c: string) => c === "active" && node.active },
    click: () => {
      node.clicked += 1;
    },
  };
  return node;
}

function dockDoc(tabs: Tab[], labHidden = false): Document {
  return {
    body: { classList: { contains: (c: string) => labHidden && c === "lab-tab-hidden" } },
    getElementById: (id: string) => (id === "dock-tabs" ? { querySelectorAll: () => tabs } : null),
  } as unknown as Document;
}

beforeEach(() => {
  resetStoreFields();
  clearMentions();
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("the palette's new commands", () => {
  it("open the compute monitor and step through the panel's tabs", async () => {
    const setActiveTab = vi.fn();
    vi.stubGlobal("window", { setActiveTab });
    const { palActions } = await import("./palette");
    const labels = palActions().map((item) => item.label);
    for (const key of ["cmd.compute", "cmd.nextTab", "cmd.prevTab", "cmd.docs", "cmd.shortcuts"]) {
      expect(labels).toContain(cmdT(key));
    }
    palActions()
      .find((item) => item.label === cmdT("cmd.compute"))!
      .run();
    expect(setActiveTab).toHaveBeenCalledWith("compute");
  });

  it("move to the next and previous visible tab, skipping a hidden Lab tab", async () => {
    const { cycleDockTab } = await import("./commands");
    const tabs = [tab("notebook", true), tab("lab"), tab("timeline")];
    expect(cycleDockTab(1, dockDoc(tabs, true))).toBe(true);
    expect(tabs[2]!.clicked).toBe(1); // the Lab tab is hidden: Notebook → Timeline
    expect(cycleDockTab(-1, dockDoc(tabs, true))).toBe(true);
    expect(tabs[2]!.clicked).toBe(2); // and back round from the first
    expect(cycleDockTab(1, dockDoc([]))).toBe(false);
  });
});

describe("a result's other keys", () => {
  function composer(value: string) {
    const box = {
      value,
      selectionStart: value.length,
      style: {} as Record<string, string>,
      scrollHeight: 20,
      setSelectionRange(start: number) {
        box.selectionStart = start;
      },
      focus: vi.fn(),
    };
    vi.stubGlobal("document", { querySelector: (sel: string) => (sel === "#composer" ? box : null) });
    return box;
  }

  it("⇧ maps to mention and ⌘ / Ctrl to a new tab", async () => {
    const { pickMode } = await import("./palette");
    expect(pickMode({ shiftKey: true })).toBe("mention");
    expect(pickMode({ metaKey: true })).toBe("beside");
    expect(pickMode({ ctrlKey: true })).toBe("beside");
    expect(pickMode({})).toBe("run");
  });

  it("⇧↵ puts a session or a file into the message, the file's version kept beside it", async () => {
    vi.stubGlobal("window", {});
    currentId.value = "frame-open";
    const box = composer("compare with");
    const { PAL, palPick } = await import("./palette");
    const run = vi.fn();
    const rows = [
      { group: "g", label: "Fit run", run, mention: "#Fit run" },
      {
        group: "g",
        label: "fit.csv",
        run,
        mention: "@fit.csv",
        pin: { filename: "fit.csv", version_id: "ver-1", artifact_id: "art-1", root_frame_id: "frame-x" },
      },
    ];
    PAL.items = rows.slice();
    palPick(0, "mention");
    expect(PAL.open).toBe(false);
    PAL.items = rows.slice(); // the palette opened again
    palPick(1, "mention");
    expect(box.value).toBe("compare with #Fit run @fit.csv ");
    expect(composerMentions(box.value).map((m) => m.version_id)).toEqual(["ver-1"]);
    expect(run).not.toHaveBeenCalled();
  });

  it("⇧↵ on a command, or with no session open, just opens the row", async () => {
    vi.stubGlobal("window", {});
    composer("");
    const { PAL, palPick } = await import("./palette");
    const run = vi.fn();
    PAL.items = [{ group: "g", label: "Fit run", run, mention: "#Fit run" }];
    currentId.value = null;
    palPick(0, "mention");
    expect(run).toHaveBeenCalledTimes(1);
    PAL.items = [{ group: "g", label: "Settings", run }];
    currentId.value = "frame-open";
    palPick(0, "mention");
    expect(run).toHaveBeenCalledTimes(2);
  });

  it("⌘↵ opens the row's own address in a new tab", async () => {
    const open = vi.fn();
    vi.stubGlobal("window", { open });
    const { PAL, palPick } = await import("./palette");
    const { artifactHref, sessionHref } = await import("./commands");
    expect(sessionHref("f1", "p1")).toBe("/projects/p1/frames/f1");
    expect(artifactHref("f1", "p1", "art-1", "ver-1")).toBe("/projects/p1/frames/f1?artifact=art-1&version_id=ver-1");
    const run = vi.fn();
    PAL.items = [{ group: "g", label: "Fit run", run, href: sessionHref("f1", "p1") }];
    palPick(0, "beside");
    expect(open).toHaveBeenCalledWith("/projects/p1/frames/f1", "_blank", "noopener");
    expect(run).not.toHaveBeenCalled();
  });
});

describe("the palette's scope", () => {
  it("keeps only this project's hits in 'This project', and every hit otherwise", async () => {
    vi.stubGlobal("window", {});
    skillsCatalog.value = [];
    project.value = "p1";
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => ({
        ok: true,
        text: async () =>
          JSON.stringify({
            sessions: [
              { id: "s1", name: "fit here", project_id: "p1" },
              { id: "s2", name: "fit there", project_id: "p2" },
            ],
            artifacts: [{ id: "a2", filename: "fit.csv", project_id: "p2", root_frame_id: "s2" }],
            datapro: [],
          }),
      })),
    );
    const { PAL, palSearch } = await import("./palette");
    PAL.listEl = null;
    PAL.scope = "project";
    await palSearch("fit");
    expect(PAL.items.map((item) => item.label)).toContain("fit here");
    expect(PAL.items.map((item) => item.label)).not.toContain("fit there");
    expect(PAL.items.map((item) => item.label)).not.toContain("fit.csv");
    PAL.scope = "all";
    await palSearch("fit");
    expect(PAL.items.map((item) => item.label)).toEqual(expect.arrayContaining(["fit here", "fit there", "fit.csv"]));
    const file = PAL.items.find((item) => item.label === "fit.csv")!;
    expect(file.mention).toBe("@fit.csv");
    expect(file.href).toBe("/projects/p2/frames/s2?artifact=a2");
  });

  it("offers the switch only while a project is open, and it toggles the search", async () => {
    const made: Array<Record<string, any>> = [];
    vi.stubGlobal("document", {
      activeElement: null,
      createElement: (tag: string) => {
        const node: Record<string, any> = {
          tagName: tag.toUpperCase(),
          className: "",
          textContent: "",
          style: {},
          attrs: {} as Record<string, string>,
          children: [] as unknown[],
          appendChild(child: unknown) {
            node.children.push(child);
            return child;
          },
          setAttribute(name: string, value: string) {
            node.attrs[name] = value;
          },
          remove: vi.fn(),
          focus: vi.fn(),
          querySelectorAll: () => [],
          addEventListener: vi.fn(),
        };
        made.push(node);
        return node;
      },
      body: { appendChild: vi.fn() },
    });
    vi.stubGlobal("window", {});
    vi.stubGlobal("fetch", vi.fn(() => new Promise(() => undefined)));
    skillsCatalog.value = [];
    const { PAL, closePalette, openPalette } = await import("./palette");
    closePalette();
    project.value = null;
    openPalette();
    expect(made.some((node) => node.className === "palette-scope")).toBe(false);
    closePalette();

    project.value = "p1";
    PAL.scope = "all";
    openPalette();
    const scope = made.filter((node) => node.className === "palette-scope").at(-1)!;
    expect(scope.textContent).toBe(cmdT("scope.label", cmdT("scope.all")));
    expect(scope.attrs["aria-pressed"]).toBe("false");
    scope.onclick();
    expect(PAL.scope).toBe("project");
    expect(scope.textContent).toBe(cmdT("scope.label", cmdT("scope.project")));
    expect(scope.attrs["aria-pressed"]).toBe("true");
    closePalette();
    PAL.scope = "all";
  });
});
