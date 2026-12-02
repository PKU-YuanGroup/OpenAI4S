import { describe, expect, it } from "vitest";
import { artifactKind } from "./files-index";

/**
 * H-28: the requested PowerPoint was "other", `figure.pdf` and an empty
 * `empty.txt` were reports. The workbench uses the server's content decision
 * (`kind` on the session listing) and the same name table.
 */
describe("H-28 file kinds", () => {
  it("a PowerPoint is a report", () => {
    expect(artifactKind({ filename: "deck.pptx" })).toBe("report");
    expect(artifactKind({ filename: "deck.bin", content_type: "application/vnd.ms-powerpoint" })).toBe("report");
  });

  it("an empty file is not a report", () => {
    expect(artifactKind({ filename: "empty.txt", size_bytes: 0 })).toBe("other");
    expect(artifactKind({ filename: "notes.txt", size_bytes: 12 })).toBe("report");
  });

  it("the server's content decision wins over the name, an unknown one does not", () => {
    expect(artifactKind({ filename: "figure.pdf", kind: "image" })).toBe("image");
    expect(artifactKind({ filename: "figure.pdf", kind: "chart" })).toBe("report");
  });
});
