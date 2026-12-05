import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { artifacts as artifactsSignal } from "../../stores/artifacts";
import { resetStoreFields } from "../../stores/signal-field";
import { setArtifactsFetch } from "./api";
import { resetFilesIndexState } from "./state";
import { pdfSiblingImage, pruneThumbReads, tileThumb } from "./thumbs";
import type { ArtifactRow } from "./types";

/**
 * H-90: a PDF card was a generic icon, so the PDF versions of several figures
 * side by side could not be told apart. A PDF figure a Cell saved now shows
 * the first-page PNG kept at capture; a PDF saved beside a same-named image
 * shows that image; any other PDF keeps the icon and reads nothing.
 */

class Node {
  children: Node[] = [];
  className = "";
  textContent = "";
  title = "";
  src = "";
  alt = "";
  html = "";
  isConnected = true;
  get innerHTML(): string {
    return this.html;
  }
  set innerHTML(value: string) {
    this.children = [];
    this.html = value;
  }
  appendChild(child: Node): Node {
    this.children.push(child);
    return child;
  }
}

const walk = (node: Node): Node[] => [node, ...node.children.flatMap(walk)];
const sources = (tile: HTMLElement) =>
  walk(tile as unknown as Node)
    .map((node) => node.src)
    .filter(Boolean);

const pdf = (extra: Partial<ArtifactRow> = {}): ArtifactRow => ({
  id: "a-pdf",
  filename: "figures/volcano.pdf",
  content_type: "application/pdf",
  version_id: "v-pdf1",
  root_frame_id: "f1",
  ...extra,
});

describe("H-90 a PDF card shows its first page", () => {
  let fetched: string[];
  let created: string[];

  beforeEach(() => {
    resetStoreFields();
    resetFilesIndexState();
    fetched = [];
    created = [];
    vi.stubGlobal("document", { createElement: () => new Node() });
    vi.stubGlobal("URL", {
      createObjectURL: (blob: Blob) => {
        created.push(blob.type);
        return "blob:page";
      },
      revokeObjectURL: () => undefined,
    });
    setArtifactsFetch(async (url) => {
      fetched.push(url);
      return new Response(new Uint8Array([0x89, 0x50, 0x4e, 0x47]));
    });
  });
  afterEach(() => {
    pruneThumbReads();
    setArtifactsFetch(null);
    vi.unstubAllGlobals();
    resetStoreFields();
  });

  it("reads the version's page preview and shows it as an image", async () => {
    const tile = tileThumb(pdf({ page_preview: true }));
    await vi.waitFor(() => expect(created).toEqual(["image/png"]));
    expect(fetched).toEqual(["/api/v1/artifacts/versions/v-pdf1/page-preview"]);
    expect(sources(tile)).toEqual(["blob:page"]);
    (tile as unknown as Node).isConnected = false;
  });

  it("shows a same-named image saved beside the PDF", async () => {
    artifactsSignal.value = [
      pdf(),
      { id: "a-png", filename: "figures/volcano.png", content_type: "image/png", version_id: "v-png1", root_frame_id: "f1" },
    ];
    const tile = tileThumb(pdf());
    await vi.waitFor(() => expect(created).toEqual(["image/png"]));
    expect(fetched).toEqual(["/api/v1/artifacts/a-png"]);
    expect(sources(tile)).toEqual(["blob:page"]);
    (tile as unknown as Node).isConnected = false;
  });

  it("keeps the icon and reads nothing for any other PDF", async () => {
    const tile = tileThumb(pdf());
    await new Promise<void>((resolve) => setTimeout(resolve, 0));
    expect(fetched).toEqual([]);
    expect(sources(tile)).toEqual([]);
    expect(walk(tile as unknown as Node).some((node) => node.className === "big")).toBe(true);
  });

  it("matches a sibling by its whole path in the same session only", () => {
    const rows: ArtifactRow[] = [
      { id: "1", filename: "volcano.png", root_frame_id: "f1" },
      { id: "2", filename: "figures/volcano.png", root_frame_id: "f2" },
      { id: "3", filename: "figures/volcano_old.png", root_frame_id: "f1" },
      { id: "4", filename: "figures/volcano.csv", root_frame_id: "f1" },
    ];
    expect(pdfSiblingImage(pdf(), rows)).toBeNull();
    const match = { id: "5", filename: "figures/volcano.JPG", root_frame_id: "f1" };
    expect(pdfSiblingImage(pdf(), [...rows, match])).toBe(match);
    expect(pdfSiblingImage({ ...pdf(), filename: "notes.txt" }, [match])).toBeNull();
  });
});
