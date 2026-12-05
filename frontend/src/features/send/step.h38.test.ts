/**
 * H-38: a figure redrawn over several Cells showed one similar thumbnail per
 * step, and which one was the deliverable had to be guessed. The thumbnail
 * under a step's head says which draft that step saved and whether it is the
 * final one, and an earlier step stops saying "final" once a later draft is
 * listed.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { setLang } from "../../i18n/runtime";
import { artifacts as artifactsSignal } from "../../stores/artifacts";
import { filesT } from "../artifacts/copy";
import type { ArtifactRow } from "../artifacts/types";
import { messages, onEvent, setupTranscript, teardownTranscript } from "../messages/fakeDom.testkit";

function listing(head: string, count: number, extra: Partial<ArtifactRow> = {}): ArtifactRow {
  return {
    id: "fig",
    artifact_id: "fig",
    filename: "dose_response.png",
    version_id: head,
    version_count: count,
    version_number: count,
    role: "deliverable",
    ...extra,
  };
}

/** One "Saving …" step that stored draft `number` of the figure, as the live stream sends it. */
function saveDraft(step: string, number: number): void {
  onEvent({ type: "step", root_frame_id: "f-1", step_id: step, kind: "artifact", title: "Plot the fit", status: "running" });
  onEvent({
    type: "step_update",
    root_frame_id: "f-1",
    step_id: step,
    status: "done",
    summary: "1 artifact",
    output: {
      artifacts: [
        {
          artifact_id: "fig",
          version_id: "v" + number,
          version_number: number,
          filename: "dose_response.png",
          content_type: "image/png",
        },
      ],
    },
  });
}

/** The draft line under each step's thumbnail, in page order; "" for a hidden one. */
function draftLines(): string[] {
  return (Array.from(messages().querySelectorAll(".s-thumbs .s-fig-draft")) as HTMLElement[]).map((node) =>
    node.hidden ? "" : node.textContent || "",
  );
}

beforeEach(async () => {
  await setupTranscript();
  vi.stubGlobal("fetch", vi.fn(async () => new Response("{}", { status: 404 })));
});

afterEach(async () => {
  teardownTranscript();
  await setLang("en");
});

describe("the draft mark under a step's figure (H-38)", () => {
  it("says which draft each step saved, and only the current one is final", () => {
    artifactsSignal.value = [listing("v1", 1)];
    saveDraft("s-1", 1);
    // One version: nothing to tell apart, so no line and the caption is untouched.
    expect(draftLines()).toEqual([""]);
    expect(
      (Array.from(messages().querySelectorAll(".s-thumbs .s-fig-cap")) as HTMLElement[]).map((n) => n.textContent),
    ).toEqual(["dose_response.png"]);

    artifactsSignal.value = [listing("v2", 2)];
    saveDraft("s-2", 2);
    expect(draftLines()).toEqual([filesT("files.draft.of", 1, 2), filesT("files.draft.final", 2, 2)]);
    expect(draftLines()).toEqual(["Draft 1 of 2", "Final · draft 2 of 2"]);
  });

  it("stops calling a step final once a later draft is listed", () => {
    artifactsSignal.value = [listing("v2", 2)];
    saveDraft("s-1", 1);
    saveDraft("s-2", 2);
    expect(draftLines()).toEqual(["Draft 1 of 2", "Final · draft 2 of 2"]);

    // A third draft lands (saved by a later turn): the cards already on the
    // page are re-labelled from the listing, without being rebuilt.
    const before = messages().querySelectorAll(".s-thumbs .s-fig-draft")[1];
    artifactsSignal.value = [listing("v3", 3)];
    expect(draftLines()).toEqual(["Draft 1 of 3", "Draft 2 of 3"]);
    expect(messages().querySelectorAll(".s-thumbs .s-fig-draft")[1]).toBe(before);
  });

  it("never calls a working file or a deleted one final", () => {
    artifactsSignal.value = [listing("v2", 2, { role: "process" })];
    saveDraft("s-1", 2);
    expect(draftLines()).toEqual(["Draft 2 of 2"]);

    artifactsSignal.value = [listing("v2", 2, { exists: false })];
    expect(draftLines()).toEqual(["Draft 2 of 2"]);
  });

  it("follows the interface language", async () => {
    artifactsSignal.value = [listing("v2", 2)];
    saveDraft("s-1", 2);
    await setLang("zh");
    artifactsSignal.value = [listing("v2", 2)];
    expect(draftLines()).toEqual(["终稿（第 2 稿，共 2 稿）"]);
  });
});
