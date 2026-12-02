import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

// The cards' thumbnails are not under test; a real one reads after the stubbed
// document is gone.
vi.mock("./thumbs", () => ({
  tileThumbBig: () => new Node(),
  pruneThumbReads: () => undefined,
  tileThumb: () => new Node(),
}));

import { artifacts as artifactsSignal, artifactsFrameGeneration, artifactsFrameId, filesScope } from "../../stores/artifacts";
import { _openGen, currentId } from "../../stores/session";
import { resetStoreFields } from "../../stores/signal-field";
import { filesT } from "./copy";
import { browseFiles, filesPanelCount, sessionStripFiles } from "./files-index";
import { renderFilesGrid } from "./ui";
import type { ArtifactRow } from "./types";

/**
 * H-27 (left to this lane): the session's file area and the answer give one
 * total with its parts ("This session's files · 33", "33 files in all: …"),
 * while the Files panel's count left the working files out and said 29. The
 * panel now counts every file it lists, and its tooltip gives the parts.
 */

class Node {
  children: Node[] = [];
  className = "";
  textContent = "";
  title = "";
  dataset: Record<string, string> = {};
  open = false;
  ontoggle: unknown = null;
  onclick: unknown = null;
  onkeydown: unknown = null;
  set innerHTML(_value: string) {
    this.children = [];
  }
  appendChild(child: Node): Node {
    this.children.push(child);
    return child;
  }
  setAttribute(): void {}
}

function row(i: number, extra: Partial<ArtifactRow> = {}): ArtifactRow {
  return {
    id: "a" + i,
    filename: "out/file_" + i + ".csv",
    content_type: "text/csv",
    version_id: "v" + i,
    size_bytes: 10,
    root_frame_id: "f1",
    created_at: new Date(Date.UTC(2026, 10, 1, 0, 0, i)).toISOString(),
    ...extra,
  };
}

describe("H-27 the Files panel count agrees with the session strip", () => {
  beforeEach(() => resetStoreFields());
  afterEach(() => {
    vi.unstubAllGlobals();
    resetStoreFields();
  });

  it("counts results and working files, and names the parts", () => {
    const rows = [
      ...Array.from({ length: 29 }, (_v, i) => row(i)),
      ...Array.from({ length: 4 }, (_v, i) => row(100 + i, { filename: "scripts/step_" + i + ".py", role: "process" })),
    ];
    const counted = filesPanelCount(rows);
    expect(counted.total).toBe(33);
    expect(counted.title).toBe(
      filesT("files.count.total", 33, [filesT("files.count.results", 29), filesT("files.count.working", 4)].join(filesT("files.count.join"))),
    );
    const withInput = filesPanelCount([...rows, row(200, { is_user_upload: true })]);
    expect(withInput.total).toBe(34);
    expect(withInput.title).toContain(filesT("files.count.inputs", 1));
  });

  it("the panel shows the same number as 'This session's files'", async () => {
    const rows = [
      ...Array.from({ length: 29 }, (_v, i) => row(i)),
      ...Array.from({ length: 4 }, (_v, i) => row(100 + i, { filename: "scripts/step_" + i + ".py", role: "process" })),
    ];
    currentId.value = "f1";
    artifactsFrameId.value = "f1";
    artifactsFrameGeneration.value = _openGen.value;
    artifactsSignal.value = rows;
    filesScope.value = "frame";
    const list = new Node();
    const count = new Node();
    vi.stubGlobal("document", {
      createElement: () => new Node(),
      getElementById: (id: string) => (id === "results-list" ? list : id === "results-count" ? count : null),
    });
    await browseFiles({ reset: true });
    renderFilesGrid();
    const strip = sessionStripFiles();
    expect(strip.shown.length + strip.working.length).toBe(33);
    expect(count.textContent).toBe("33");
    expect(count.title).toContain(filesT("files.count.working", 4));
  });
});
