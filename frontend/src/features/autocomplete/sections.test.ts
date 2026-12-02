/**
 * G-49: the `@` picker in sections -- open in the panel, this conversation,
 * other project files, the project folder -- with each file's size and the
 * session that made it, and ← → choosing a version of the highlighted file.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { setLang } from "../../i18n/runtime";
import { resetStoreFields } from "../../stores/signal-field";
import { ac, stepMentionVersion } from "./composer";
import { artifactToAcItem, bySection, fileSize, type AcItem } from "./rank";

const context = {
  openArtifactId: "a-open",
  sessionName: (id: string) => (id === "f-other" ? "RNA-seq QC" : ""),
  fromSession: (name: string) => `from “${name}”`,
  inSession: (id: string) => id === "a-mine",
};

beforeEach(async () => {
  resetStoreFields();
  await setLang("en");
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("@ picker sections (G-49)", () => {
  it("names the size and the producing session, and sorts rows into sections", () => {
    const other = artifactToAcItem(
      { artifact_id: "a-other", filename: "counts.csv", version_id: "v-1", root_frame_id: "f-other", size_bytes: 2048, content_type: "text/csv" },
      "f-here",
      "from another session",
      context,
    );
    expect(other.section).toBe("project");
    expect(other.sub).toBe("from “RNA-seq QC” · 2.0 KB · text/csv");
    const mine = artifactToAcItem({ artifact_id: "a-mine", filename: "fit.png", version_id: "v-2" }, "f-here", "", context);
    expect(mine.section).toBe("session");
    const open = artifactToAcItem({ artifact_id: "a-open", filename: "open.md", version_id: "v-3" }, "f-here", "", context);
    expect(open.section).toBe("open");
    const folder: AcItem = { label: "data/raw.csv", insert: "project:data/raw.csv", sub: "", section: "folder" };
    expect(bySection([folder, other, mine, open]).map((item) => item.label)).toEqual([
      "open.md",
      "fit.png",
      "counts.csv",
      "data/raw.csv",
    ]);
    expect(fileSize(850)).toBe("850 B");
    expect(fileSize(1_258_291)).toBe("1.2 MB");
    expect(fileSize(undefined)).toBe("");
  });

  it("← → move the highlighted file's pin to an older or newer version", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => ({
        ok: true,
        status: 200,
        text: async () =>
          JSON.stringify({
            versions: [
              { version_id: "v-3", ordinal: 3 },
              { version_id: "v-1", ordinal: 1 },
              { version_id: "v-2", ordinal: 2 },
            ],
          }),
      })),
    );
    const item = artifactToAcItem(
      { artifact_id: "a-fit", filename: "fit.png", version_id: "v-3", size_bytes: 10 },
      "f-here",
      "",
      context,
    );
    ac.items = [item];
    ac.idx = 0;
    expect(await stepMentionVersion(item, -1)).toBe(true);
    expect(item.mention?.version_id).toBe("v-2");
    expect(item.sub).toBe("version 2 of 3 · 10 B");
    expect(await stepMentionVersion(item, -1)).toBe(true);
    expect(item.mention?.version_id).toBe("v-1");
    // Already the oldest: nothing changes.
    expect(await stepMentionVersion(item, -1)).toBe(false);
    expect(await stepMentionVersion(item, 1)).toBe(true);
    expect(item.mention?.version_id).toBe("v-2");
    // The text still names the file only.
    expect(item.insert).toBe("fit.png");
  });
});
