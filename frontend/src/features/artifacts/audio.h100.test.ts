import { createRequire } from "node:module";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { resetStoreFields } from "../../stores/signal-field";
import { abortPreviewReads, beginPreviewRead } from "./api";
import { artifactMetadataTarget, artUrl } from "./cache";
import { compatibilityRendererDescriptor } from "./catalog";
import { filesT } from "./copy";
import { rendererLabel, renderArtifactDescriptor } from "./renderers";
import type { ArtifactRow } from "./types";
import { asElement, stubDocument, stubRoot, type StubNode } from "./viewer-dom-stub";

/** H-100: a WAV opened in the viewer is a player, not "No built-in preview". */
describe("audio viewer (H-100)", () => {
  const row: ArtifactRow = { id: "a1", filename: "tone.wav", version_id: "v1", content_type: "audio/x-wav" };
  const descriptor = {
    artifact_id: "a1",
    version_id: "v1",
    matched_by: "extension",
    trusted_html: false,
    renderer: { renderer_id: "audio", label: "Audio" },
  };
  const players = (root: StubNode) => root.querySelectorAll("audio");

  beforeEach(() => {
    resetStoreFields();
    abortPreviewReads();
    vi.stubGlobal("document", stubDocument());
  });
  afterEach(() => {
    abortPreviewReads();
    vi.unstubAllGlobals();
    resetStoreFields();
  });

  it("opens the server's audio renderer in a native player on the same-origin byte URL", () => {
    const root = stubRoot();
    renderArtifactDescriptor(asElement(root), row, descriptor);
    const audio = players(root);
    expect(audio).toHaveLength(1);
    const player = audio[0] as StubNode;
    expect(player.controls).toBe(true);
    expect(player.preload).toBe("metadata");
    expect(player.src).toBe(artUrl(artifactMetadataTarget(row)));
    // Same-origin path, never blob:/data: (the workbench CSP has no media-src).
    expect(player.src.startsWith("/")).toBe(true);
    expect(root.querySelector(".download-artifact")).toBeNull();
    const link = root.querySelectorAll("a").find((a) => a.hasAttribute("download"));
    expect(link?.href).toBe(artUrl(artifactMetadataTarget(row)));
  });

  it("names the viewer in the reader's language", () => {
    expect(rendererLabel("audio", "Audio")).toBe(filesT("viewer.kind.audio"));
    expect(filesT("viewer.kind.audio")).not.toBe("viewer.kind.audio");
  });

  it("says when the browser cannot play the file, once", () => {
    const root = stubRoot();
    renderArtifactDescriptor(asElement(root), row, descriptor);
    const player = players(root)[0] as StubNode;
    player.dispatch("error");
    player.dispatch("error");
    const notes = root.querySelectorAll(".renderer-audio-error");
    expect(notes).toHaveLength(1);
    expect(notes[0]?.textContent).toBe(filesT("viewer.audio.unplayable"));
    expect(notes[0]?.getAttribute("role")).toBe("alert");
  });

  it("stops streaming when the view is closed", () => {
    const root = stubRoot();
    beginPreviewRead(asElement(root));
    renderArtifactDescriptor(asElement(root), row, descriptor);
    const player = players(root)[0] as StubNode;
    expect(player.src).not.toBe("");
    abortPreviewReads(asElement(root));
    expect(player.src).toBe("");
    expect(player.loads).toBe(1);
  });

  it("keeps the server's audio renderer through the shared descriptor gate", () => {
    // The live workbench passes every descriptor through this gate; an id it
    // does not list becomes "download" ("No built-in preview").
    const runtime = createRequire(import.meta.url)("../../../../openai4s/server/webui/scientific_renderers.js") as {
      rendererIdFromDescriptor: (d: unknown, catalog: unknown[]) => string;
    };
    expect(runtime.rendererIdFromDescriptor(descriptor, [{ renderer_id: "audio" }, { renderer_id: "text" }])).toBe("audio");
  });

  it("picks the player when the catalog cannot be read", () => {
    for (const a of [
      { id: "x", filename: "call.mp3" },
      { id: "x", filename: "take.FLAC" },
      { id: "x", filename: "clip", content_type: "audio/ogg" },
    ]) {
      expect(compatibilityRendererDescriptor(a).renderer?.renderer_id, a.filename).toBe("audio");
    }
    expect(compatibilityRendererDescriptor({ id: "x", filename: "notes.txt" }).renderer?.renderer_id).toBe("text");
  });
});
