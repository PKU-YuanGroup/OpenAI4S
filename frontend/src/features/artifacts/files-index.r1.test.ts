import { describe, expect, it } from "vitest";
import { filesPanelCount } from "./files-index";
import type { ArtifactRow } from "./types";

/**
 * R1-UIB-4: the Files panel's count tooltip (H-27) said "1 files: 1 results"
 * and "1 files: 0 results, 1 working" whenever a kind filter left one file.
 */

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
