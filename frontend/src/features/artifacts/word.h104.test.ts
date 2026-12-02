import { createRequire } from "node:module";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { artifacts } from "../../stores/artifacts";
import { resetStoreFields } from "../../stores/signal-field";
import { abortPreviewReads, setArtifactsFetch } from "./api";
import { compatibilityRendererDescriptor } from "./catalog";
import { filesT } from "./copy";
import { rendererLabel, renderArtifactDescriptor } from "./renderers";
import type { ArtifactRow } from "./types";
import { viewerT } from "./viewer-copy";
import { asElement, stubDocument, stubRoot, type StubNode } from "./viewer-dom-stub";
import { readWordExcerpt, wordRowForLink } from "./word-summary";

const SUMMARY = {
  kind: "word",
  format: "docx",
  word_count: 1234,
  paragraphs: 40,
  tables: 2,
  images: null,
  images_omitted: null,
  excerpt: "Quarterly brief\nResults improved.",
  truncated: false,
};

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
}

const settle = async (): Promise<void> => {
  for (let i = 0; i < 10; i += 1) await new Promise((resolve) => setTimeout(resolve, 0));
};

/** H-104: a `.docx` opens as a read-only document, not "No built-in preview". */
describe("Word preview (H-104)", () => {
  const row: ArtifactRow = { id: "a1", filename: "brief.docx", version_id: "v1" };
  const descriptor = {
    artifact_id: "a1",
    version_id: "v1",
    matched_by: "extension",
    trusted_html: false,
    renderer: { renderer_id: "word", label: "Word document" },
  };
  let calls: string[];

  beforeEach(() => {
    resetStoreFields();
    abortPreviewReads();
    vi.stubGlobal("document", stubDocument());
    calls = [];
  });
  afterEach(() => {
    abortPreviewReads();
    setArtifactsFetch(null);
    vi.unstubAllGlobals();
    resetStoreFields();
  });

  it("frames the server's converted document with the empty sandbox and puts the word count in the header", async () => {
    setArtifactsFetch(async (url) => {
      calls.push(url);
      return json(SUMMARY);
    });
    const root = stubRoot();
    renderArtifactDescriptor(asElement(root), row, descriptor);
    expect(root.querySelector(".word-status")?.textContent).toBe(viewerT("viewer.word.loading"));
    await settle();
    // F4: the paint is frozen on the version it opened, for both reads.
    expect(calls).toEqual(["/api/v1/artifacts/a1/word-preview?version_id=v1"]);
    const frames = root.querySelectorAll("iframe");
    expect(frames).toHaveLength(1);
    const frame = frames[0] as StubNode;
    // No script, no same-origin: the document is shown, never run.
    expect(frame.getAttribute("sandbox")).toBe("");
    expect(frame.src).toBe("/api/v1/artifacts/a1/word-preview/document?version_id=v1");
    const meta = root.querySelector(".renderer-meta") as StubNode;
    expect(meta.querySelector(".word-count")?.textContent).toBe(viewerT("viewer.word.count", (1234).toLocaleString()));
    expect(root.querySelector(".word-status")).toBeNull();
    expect(root.querySelector(".renderer-fallback")).toBeNull();
  });

  it("asks for the pinned version for a pinned tab, and says what the preview leaves out", async () => {
    setArtifactsFetch(async (url) => {
      calls.push(url);
      return json({ ...SUMMARY, truncated: true, images_omitted: 2 });
    });
    const root = stubRoot();
    renderArtifactDescriptor(asElement(root), { ...row, version_id: "v0", _exactVersion: true }, descriptor);
    await settle();
    expect(calls).toEqual(["/api/v1/artifacts/a1/word-preview?version_id=v0"]);
    expect((root.querySelector("iframe") as StubNode).src).toBe("/api/v1/artifacts/a1/word-preview/document?version_id=v0");
    const notes = root.querySelectorAll(".word-note").map((n) => n.textContent);
    expect(notes).toEqual([viewerT("viewer.word.truncated"), viewerT("viewer.word.imagesOmitted", 2)]);
    // A cut preview keeps the way to the whole file.
    expect(root.querySelectorAll("a").some((a) => a.hasAttribute("download"))).toBe(true);
  });

  it("says why a file cannot be previewed and keeps the download", async () => {
    setArtifactsFetch(async () => json({ error: "legacy .doc", code: "unsupported_format" }, 415));
    const root = stubRoot();
    renderArtifactDescriptor(asElement(root), row, descriptor);
    await settle();
    expect(root.querySelectorAll("iframe")).toHaveLength(0);
    const text = root.querySelector(".renderer-fallback-text") as StubNode;
    expect(text.textContent).toBe(viewerT("viewer.word.unsupported"));
    expect(text.getAttribute("role")).toBe("alert");
    expect(root.querySelectorAll("a").some((a) => a.hasAttribute("download"))).toBe(true);
  });

  it("names the viewer in the reader's language", () => {
    expect(rendererLabel("word", "Word document")).toBe(filesT("viewer.kind.word"));
    expect(filesT("viewer.kind.word")).not.toBe("viewer.kind.word");
  });

  it("keeps the server's word renderer through the shared descriptor gate", () => {
    const runtime = createRequire(import.meta.url)("../../../../openai4s/server/webui/scientific_renderers.js") as {
      rendererIdFromDescriptor: (d: unknown, catalog: unknown[]) => string;
    };
    expect(runtime.rendererIdFromDescriptor(descriptor, [{ renderer_id: "word" }, { renderer_id: "text" }])).toBe("word");
  });

  it("picks the Word viewer when the catalog cannot be read, and leaves a legacy .doc alone", () => {
    const type = "application/vnd.openxmlformats-officedocument.wordprocessingml.document";
    expect(compatibilityRendererDescriptor({ id: "x", filename: "Brief.DOCX" }).renderer?.renderer_id).toBe("word");
    expect(compatibilityRendererDescriptor({ id: "x", filename: "brief", content_type: type }).renderer?.renderer_id).toBe("word");
    expect(compatibilityRendererDescriptor({ id: "x", filename: "old.doc" }).renderer?.renderer_id).toBe("download");
  });
});

describe("a delivered Word file's excerpt (H-104)", () => {
  afterEach(() => {
    setArtifactsFetch(null);
    resetStoreFields();
  });

  it("finds whose version an answer links, and asks for that exact version", async () => {
    artifacts.value = [
      { id: "a1", filename: "brief.docx", version_id: "v2" },
      { id: "a2", filename: "other.docx", latest_version_id: "v9" },
    ];
    // The head version is its own row's.
    expect(wordRowForLink("/api/v1/artifacts/versions/v9", "other.docx")).toMatchObject({ id: "a2", version_id: "v9", _exactVersion: true });
    // An older version of the one file with that name is still that file, pinned.
    expect(wordRowForLink("/api/v1/artifacts/versions/v1", "brief.docx")).toMatchObject({ id: "a1", version_id: "v1", _exactVersion: true });
    // A name it cannot place is not guessed.
    expect(wordRowForLink("/api/v1/artifacts/versions/v7", "missing.docx")).toBeNull();
    expect(wordRowForLink("/api/v1/artifacts/a2", "other.docx")).toMatchObject({ id: "a2" });
    expect(wordRowForLink("https://example.org/brief.docx", "brief.docx")).toBeNull();

    const calls: string[] = [];
    setArtifactsFetch(async (url) => {
      calls.push(url);
      return json(SUMMARY);
    });
    expect(await readWordExcerpt("/api/v1/artifacts/versions/v1", "brief.docx")).toBe(SUMMARY.excerpt);
    expect(calls).toEqual(["/api/v1/artifacts/a1/word-preview?version_id=v1"]);
    expect(await readWordExcerpt("/api/v1/artifacts/versions/v7", "missing.docx")).toBeNull();
    expect(calls).toHaveLength(1);
  });
});
