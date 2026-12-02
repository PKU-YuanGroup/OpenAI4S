import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { artifacts as artifactsSignal } from "../../stores/artifacts";
import { resetStoreFields } from "../../stores/signal-field";
import { activeTab, openTabs } from "../../stores/ui";
import { filesT } from "./copy";
import { dockTabLabel, renderDockTabs } from "./ui";
import type { ArtifactRow } from "./types";

/**
 * H-95: every opened file added a dock tab titled "probe_out/… · Pinned
 * version", cut off before the file's own name. The tab is the file name;
 * the path is the tooltip; a pinned version is a small icon.
 */

class Node {
  children: Node[] = [];
  className = "";
  textContent = "";
  title = "";
  html = "";
  dataset: Record<string, string> = {};
  classList = { add: (name: string) => void (this.className += " " + name) };
  onclick: unknown = null;
  get innerHTML(): string {
    return this.html;
  }
  set innerHTML(value: string) {
    this.children = [];
    this.html = value;
  }
  appendChild(child: Node): Node {
    this.children.push(child);
    return child;
  }
  setAttribute(): void {}
  addEventListener(): void {}
}

describe("H-95 dock tab titles", () => {
  beforeEach(() => resetStoreFields());
  afterEach(() => {
    vi.unstubAllGlobals();
    resetStoreFields();
  });

  it("names the file, not its folder, and keeps the path for the tooltip", () => {
    const row: ArtifactRow = { id: "a1", filename: "probe_out/figures/volcano_plot.png", version_id: "v-1" };
    const named = dockTabLabel(row);
    expect(named.label).toBe("volcano_plot.png");
    expect(named.title).toBe("probe_out/figures/volcano_plot.png");
    expect(named.version).toBeNull();
  });

  it("marks a pinned version with an icon, not a ' · Pinned version' suffix", () => {
    const pinned: ArtifactRow = {
      id: "a1",
      filename: "probe_out/volcano_plot.png",
      version_id: "v-7331c85411a5",
      _exactVersion: true,
    };
    artifactsSignal.value = [{ id: "a1", filename: "probe_out/volcano_plot.png", version_id: "v-7331c85411a5" }];
    const named = dockTabLabel(pinned);
    expect(named.label).toBe("volcano_plot.png");
    expect(named.label).not.toContain(filesT("viewer.version.pinned"));
    expect(named.version).toBe("pinned");
    expect(named.title).toContain("probe_out/volcano_plot.png");
    expect(named.title).toContain(filesT("viewer.version.pinned"));
    expect(named.title).toContain("v-7331c85411a5");

    const bar = new Node();
    vi.stubGlobal("document", {
      getElementById: (id: string) => (id === "dock-tabs" ? bar : null),
      createElement: () => new Node(),
    });
    openTabs.value = [pinned];
    activeTab.value = "notebook";
    renderDockTabs();
    const tab = bar.children.find((node) =>
      node.children.some((child) => child.className === "t-name" && child.textContent === "volcano_plot.png"),
    );
    expect(tab).toBeTruthy();
    expect(tab!.title.split("\n")[0]).toBe(named.title);
    const mark = tab!.children.find((child) => child.className === "t-ver t-ver-pinned");
    expect(mark?.title).toBe(filesT("viewer.version.pinned"));
    expect(mark?.html).toContain("<svg");
  });
});
