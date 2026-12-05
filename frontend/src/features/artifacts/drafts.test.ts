import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { artifacts as artifactsSignal } from "../../stores/artifacts";
import { resetStoreFields } from "../../stores/signal-field";
import { filesT } from "./copy";
import { draftBadge, draftInfo, draftLabel } from "./drafts";
import type { ArtifactRow } from "./types";

/**
 * H-38: a figure redrawn three times showed three similar cards with no draft
 * marks, and which one was the deliverable had to be guessed from the name.
 * Each step's saved version says which draft it is and whether it is final.
 *
 * `FakeBadge` is the few DOM pieces a badge uses; the suite runs without a DOM.
 */
class FakeBadge {
  className = "";
  textContent = "";
  hidden = false;
  dataset: Record<string, string> = {};
}
let painted: FakeBadge[] = [];

function listing(head: string, count: number, extra: Partial<ArtifactRow> = {}): ArtifactRow {
  return {
    id: "fig",
    artifact_id: "fig",
    filename: "qPCR_main_figure.png",
    version_id: head,
    version_count: count,
    version_number: count,
    role: "deliverable",
    ...extra,
  };
}

describe("H-38 draft labels", () => {
  beforeEach(() => {
    resetStoreFields();
    painted = [];
    vi.stubGlobal("document", {
      createElement: () => {
        const node = new FakeBadge();
        painted.push(node);
        return node;
      },
      querySelectorAll: (selector: string) =>
        selector === ".art-draft" ? painted.filter((n) => n.className.split(" ").includes("art-draft")) : [],
    });
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("numbers each draft and calls only the current version final", () => {
    artifactsSignal.value = [listing("v3", 3)];
    expect(draftInfo({ artifact_id: "fig", version_id: "v1", version_number: 1 })).toEqual({
      number: 1,
      total: 3,
      final: false,
    });
    expect(draftInfo({ artifact_id: "fig", version_id: "v3", version_number: 3 })).toEqual({
      number: 3,
      total: 3,
      final: true,
    });
    expect(draftLabel({ artifact_id: "fig", version_id: "v2", version_number: 2 })).toBe(
      filesT("files.draft.of", 2, 3),
    );
    expect(draftLabel({ artifact_id: "fig", version_id: "v3", version_number: 3 })).toBe(
      filesT("files.draft.final", 3, 3),
    );
  });

  it("says nothing for a file with one version or one it does not list", () => {
    artifactsSignal.value = [listing("v1", 1)];
    expect(draftLabel({ artifact_id: "fig", version_id: "v1", version_number: 1 })).toBe("");
    expect(draftLabel({ artifact_id: "other", version_id: "v9", version_number: 2 })).toBe("");
  });

  it("never calls a working file or a deleted file final", () => {
    artifactsSignal.value = [listing("v2", 2, { role: "process" })];
    expect(draftInfo({ artifact_id: "fig", version_id: "v2", version_number: 2 })?.final).toBe(false);
    artifactsSignal.value = [listing("v2", 2, { exists: false })];
    expect(draftInfo({ artifact_id: "fig", version_id: "v2", version_number: 2 })?.final).toBe(false);
  });

  it("an older step without a recorded number is an earlier draft", () => {
    artifactsSignal.value = [listing("v2", 2)];
    expect(draftLabel({ artifact_id: "fig", version_id: "v1" })).toBe(filesT("files.draft.earlier", 2));
  });

  it("a badge painted while it was final is relabelled once a later draft exists", () => {
    artifactsSignal.value = [listing("v2", 2)];
    const badge = draftBadge({ artifact_id: "fig", version_id: "v2", version_number: 2 });
    expect(badge.textContent).toBe(filesT("files.draft.final", 2, 2));
    expect(badge.hidden).toBe(false);

    artifactsSignal.value = [listing("v3", 3)];
    expect(badge.textContent).toBe(filesT("files.draft.of", 2, 3));
  });
});
