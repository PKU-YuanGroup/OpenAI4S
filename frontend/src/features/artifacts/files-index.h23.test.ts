import { beforeEach, describe, expect, it } from "vitest";
import { artifacts as artifactsSignal, artifactsFrameGeneration, artifactsFrameId, filesScope } from "../../stores/artifacts";
import { _openGen, currentId } from "../../stores/session";
import { resetStoreFields } from "../../stores/signal-field";
import { setArtifactsFetch } from "./api";
import { browseFiles, filesGridArtifacts, isDeletedFile, sortArtifactsForFiles, visibleArtifacts } from "./files-index";
import { filesShowHidden, resetFilesIndexState } from "./state";
import type { ArtifactRow } from "./types";

/**
 * H-23: the agent deleted two intermediate figures and "This session's
 * files · 7" still listed them, ahead of the final figure. The session
 * listing says `exists: false` for such a file; the session's file area
 * leaves it out, and the Files panel lists it last, with the hidden files.
 */
function row(partial: Partial<ArtifactRow> & { id: string }): ArtifactRow {
  return {
    filename: `${partial.id}.png`,
    content_type: "image/png",
    is_user_upload: false,
    priority: 0,
    role: "deliverable",
    ...partial,
  };
}

const rows = [
  row({ id: "draft-1", created_at: "2026-12-02T10:00:03.000Z", exists: false }),
  row({ id: "final", created_at: "2026-12-02T10:00:01.000Z", exists: true }),
  row({ id: "draft-2", created_at: "2026-12-02T10:00:02.000Z", exists: false }),
  row({ id: "table", filename: "table.csv", created_at: "2026-12-02T10:00:00.000Z" }),
];

describe("H-23 deleted files", () => {
  beforeEach(() => {
    resetStoreFields();
    resetFilesIndexState();
    setArtifactsFetch(null);
  });

  it("only an explicit false is a deleted file", () => {
    expect(isDeletedFile(row({ id: "a", exists: false }))).toBe(true);
    expect(isDeletedFile(row({ id: "b", exists: true }))).toBe(false);
    expect(isDeletedFile(row({ id: "c" }))).toBe(false);
  });

  it("leaves deleted files out of the session's file area", () => {
    artifactsSignal.value = rows;
    expect(visibleArtifacts().map((a) => a.id)).toEqual(["final", "table"]);
  });

  it("sorts deleted files below every file that exists", () => {
    expect(sortArtifactsForFiles(rows).map((a) => a.id)).toEqual(["final", "table", "draft-1", "draft-2"]);
  });

  it("shows deleted files in the Files panel only with the hidden ones, last", async () => {
    filesScope.value = "frame";
    currentId.value = "f1";
    artifactsFrameId.value = "f1";
    artifactsFrameGeneration.value = _openGen.value;
    artifactsSignal.value = rows;
    await browseFiles({ reset: true });
    expect(filesGridArtifacts().map((a) => a.id)).toEqual(["final", "table"]);
    filesShowHidden.value = true;
    await browseFiles({ reset: true });
    expect(filesGridArtifacts().map((a) => a.id)).toEqual(["final", "table", "draft-1", "draft-2"]);
  });
});
