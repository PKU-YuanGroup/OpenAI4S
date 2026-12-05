import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

// The cards' thumbnails are not under test; a real one reads after the stubbed
// document is gone.
vi.mock("./thumbs", () => ({
  tileThumbBig: () => new Node(),
  pruneThumbReads: () => undefined,
  tileThumb: () => new Node(),
}));

import { artifacts as artifactsSignal, artifactsFrameGeneration, artifactsFrameId, filesScope } from "../../stores/artifacts";
import { _openGen, currentId, project } from "../../stores/session";
import { resetStoreFields } from "../../stores/signal-field";
import { setArtifactsFetch } from "./api";
import { browseFiles, filesGridArtifacts, filesPanelCount, sessionStripFiles, sortArtifactsForFiles } from "./files-index";
import { jsonResponse } from "./http-stub";
import { filesKind, resetFilesIndexState } from "./state";
import { renderFilesGrid } from "./ui";
import type { ArtifactRow } from "./types";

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

/**
 * R1-UIB-4: the Files panel's count tooltip (H-27) said "1 files: 1 results"
 * and "1 files: 0 results, 1 working" whenever a kind filter left one file.
 */
describe("the Files panel count reads as English for one file (R1-UIB-4)", () => {
  it("uses the singular for one file, one result and one input", () => {
    expect(filesPanelCount([row(0)]).title).toBe("1 file: 1 result");
    expect(filesPanelCount([row(0, { filename: "scripts/step.py", role: "process" })]).title).toBe(
      "1 file: 0 results, 1 working",
    );
    expect(filesPanelCount([row(0), row(1), row(2, { is_user_upload: true })]).title).toBe(
      "3 files: 2 results, 1 input",
    );
    expect(filesPanelCount([row(0), row(1, { is_user_upload: true }), row(2, { is_user_upload: true })]).title).toBe(
      "3 files: 1 result, 2 inputs",
    );
  });
});

/**
 * R1-UIB-5: the panel shows a session's files 50 cards at a time, and its
 * count was the cards shown: "50" beside "This session's files · 1000".
 */
describe("the Files panel counts a session's files, not the cards shown so far (R1-UIB-5)", () => {
  let list: Node;
  let count: Node;

  beforeEach(() => {
    resetStoreFields();
    list = new Node();
    count = new Node();
    vi.stubGlobal("document", {
      createElement: () => new Node(),
      getElementById: (id: string) => (id === "results-list" ? list : id === "results-count" ? count : null),
    });
  });
  afterEach(() => {
    vi.unstubAllGlobals();
    resetStoreFields();
  });

  function openSession(rows: ArtifactRow[]): void {
    currentId.value = "f1";
    artifactsFrameId.value = "f1";
    artifactsFrameGeneration.value = _openGen.value;
    artifactsSignal.value = rows;
    filesScope.value = "frame";
  }

  it("agrees with the session's file area past the first page", async () => {
    openSession([
      ...Array.from({ length: 117 }, (_v, i) => row(i)),
      ...Array.from({ length: 3 }, (_v, i) => row(500 + i, { filename: "scripts/s" + i + ".py", role: "process" })),
      // Hidden and deleted files are left out of both, as before.
      row(900, { priority: -1 }),
      row(901, { exists: false }),
    ]);
    await browseFiles({ reset: true });
    renderFilesGrid();
    expect(filesGridArtifacts()).toHaveLength(50);
    const strip = sessionStripFiles();
    expect(strip.shown.length + strip.working.length).toBe(120);
    expect(count.textContent).toBe("120");
    expect(count.title).toBe("120 files: 117 results, 3 working");
  });

  it("counts what a filter matches, every page of it", async () => {
    openSession([
      ...Array.from({ length: 70 }, (_v, i) => row(i)),
      ...Array.from({ length: 5 }, (_v, i) => row(300 + i, { filename: "notes/n" + i + ".md", content_type: "text/markdown" })),
    ]);
    filesKind.value = "table";
    await browseFiles({ reset: true });
    renderFilesGrid();
    expect(filesGridArtifacts()).toHaveLength(50);
    expect(count.textContent).toBe("70");
  });
});

/**
 * R1-UIB-11: "Newest first" sorted by `created_at`, when a file was first
 * made, so a file rewritten a minute ago stayed below one made after its
 * first draft. The session listing now says when each current version was
 * saved (`version_created_at`), and the order follows it.
 */
describe("Newest first follows the current version, not the first one (R1-UIB-11)", () => {
  const at = (second: number): string => new Date(Date.UTC(2026, 10, 1, 0, 0, second)).toISOString();
  // A made first, B second, then A rewritten.
  const a = row(1, { filename: "order_a.csv", created_at: at(1), version_created_at: at(9), version_count: 2 });
  const b = row(2, { filename: "order_b.csv", created_at: at(5), version_created_at: at(5) });
  // A project-index row has no version time: its first-made time stands in.
  const c = row(3, { filename: "order_c.csv", created_at: at(7) });
  const names = (rows: ArtifactRow[]): string[] => rows.map((r) => String(r.filename));

  it("puts the file whose current version is newest first, and last for oldest first", () => {
    expect(names(sortArtifactsForFiles([b, c, a], "newest"))).toEqual(["order_a.csv", "order_c.csv", "order_b.csv"]);
    expect(names(sortArtifactsForFiles([a, c, b], "oldest"))).toEqual(["order_b.csv", "order_c.csv", "order_a.csv"]);
  });

  it("keeps starred and deleted files where they were", () => {
    const starred = row(4, { filename: "star.csv", created_at: at(0), version_created_at: at(0), priority: 1 });
    const gone = row(5, { filename: "gone.csv", created_at: at(59), version_created_at: at(59), exists: false });
    expect(names(sortArtifactsForFiles([gone, b, a, starred], "newest"))).toEqual([
      "star.csv",
      "order_a.csv",
      "order_b.csv",
      "gone.csv",
    ]);
  });
});

/**
 * R1-UIB-12: in project scope the count was the cards loaded: "50" beside
 * "Load more" in a project of 1,036 files. The index now says how many rows
 * the filter matches (`total`), and the count is that.
 */
describe("the project Files count is every matching file, not the cards loaded (R1-UIB-12)", () => {
  let list: Node;
  let count: Node;
  const pages: Record<string, unknown>[] = [];

  beforeEach(() => {
    resetStoreFields();
    resetFilesIndexState();
    list = new Node();
    count = new Node();
    vi.stubGlobal("document", {
      createElement: () => new Node(),
      getElementById: (id: string) => (id === "results-list" ? list : id === "results-count" ? count : null),
    });
    pages.length = 0;
    setArtifactsFetch(async () => jsonResponse(pages.shift() ?? { artifacts: [], next_cursor: null, has_more: false }));
    project.value = "p1";
    filesScope.value = "project";
  });
  afterEach(() => {
    setArtifactsFetch(null);
    vi.unstubAllGlobals();
    resetFilesIndexState();
    resetStoreFields();
  });

  const page = (from: number, n: number, more: boolean, total?: number): Record<string, unknown> => ({
    artifacts: Array.from({ length: n }, (_v, i) => row(from + i)),
    next_cursor: more ? "c" + (from + n) : null,
    has_more: more,
    ...(total === undefined ? {} : { total }),
  });

  it("counts every match and says how many are loaded", async () => {
    pages.push(page(0, 50, true, 1036), page(50, 50, true, 1036));
    await browseFiles({ reset: true });
    renderFilesGrid();
    expect(count.textContent).toBe("1036");
    expect(count.title).toBe("1,036 files; 50 loaded so far");
    await browseFiles({ loadMore: true });
    renderFilesGrid();
    expect(count.textContent).toBe("1036");
    expect(count.title).toBe("1,036 files; 100 loaded so far");
  });

  /**
   * R1-UIB-22: the server counts on the first page only (the count is an
   * unpaged read); a later page carries no `total`. The count after "Load
   * more" is still the first page's, and a refresh, which walks again from
   * the first page, takes that page's new count.
   */
  it("keeps the first page's count when a later page carries none (R1-UIB-22)", async () => {
    pages.push(page(0, 50, true, 1036), page(50, 50, true), page(100, 50, true));
    await browseFiles({ reset: true });
    await browseFiles({ loadMore: true });
    renderFilesGrid();
    expect([count.textContent, count.title]).toEqual(["1036", "1,036 files; 100 loaded so far"]);
    await browseFiles({ loadMore: true });
    renderFilesGrid();
    expect([count.textContent, count.title]).toEqual(["1036", "1,036 files; 150 loaded so far"]);
    pages.push(page(0, 50, true, 1040), page(50, 50, true), page(100, 50, true));
    await browseFiles({ refresh: true });
    renderFilesGrid();
    expect([count.textContent, count.title]).toEqual(["1040", "1,040 files; 150 loaded so far"]);
  });

  it("keeps the parts once everything is loaded, and the loaded count when the server does not say", async () => {
    pages.push(page(0, 7, false, 7));
    await browseFiles({ reset: true });
    renderFilesGrid();
    expect([count.textContent, count.title]).toEqual(["7", "7 files: 7 results"]);
    // An older server: no `total`, so the count is what is loaded, as before.
    pages.push(page(0, 50, true));
    await browseFiles({ reset: true });
    renderFilesGrid();
    expect([count.textContent, count.title]).toEqual(["50", "50 files: 50 results"]);
  });
});
