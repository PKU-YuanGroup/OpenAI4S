import { createRequire } from "node:module";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { abortPreviewReads, setArtifactsFetch } from "./api";
import { filesT } from "./copy";
import { setIgvLoader } from "./genome-browser";
import { genomeCoordinates } from "./genome-coords";
import { renderGenomeTrack } from "./renderers";
import { viewerT } from "./viewer-copy";
import { asElement, stubDocument, stubRoot, type StubNode } from "./viewer-dom-stub";

/**
 * H-98: the interval viewer shows the file's own coordinates. VCF POS and
 * GFF start are 1-based and closed; BED is 0-based and half-open. The track
 * header, the feature list and each feature's tooltip agree, and the list's
 * header names the system.
 */
describe("genome interval coordinates (H-98)", () => {
  // The real parser: it is the one that normalises to 0-based, half-open.
  const runtime = createRequire(import.meta.url)("../../../../openai4s/server/webui/scientific_renderers.js");
  const settle = () => new Promise<void>((resolve) => setTimeout(resolve, 0));
  let igvAsked = 0;

  beforeEach(() => {
    abortPreviewReads();
    vi.stubGlobal("document", stubDocument());
    vi.stubGlobal("OpenAI4SScientificRenderers", runtime);
    // The genome browser (H-97) cannot open here, and says so at once. Left
    // to the real loader, the igv.js chunk is fetched and fails to evaluate
    // on this stub document; when that lands after the globals are unstubbed
    // (a busy run), the fallback throws an unhandled "document is not defined".
    igvAsked = 0;
    setIgvLoader(() => {
      igvAsked += 1;
      return Promise.reject(new Error("igv.js is not loaded in this test"));
    });
  });
  afterEach(() => {
    setIgvLoader(null);
    setArtifactsFetch(null);
    abortPreviewReads();
    vi.unstubAllGlobals();
  });

  async function view(filename: string, text: string): Promise<StubNode> {
    setArtifactsFetch(async () => new Response(text));
    const root = stubRoot();
    renderGenomeTrack(asElement(root), { id: "g", filename }, "/api/v1/artifacts/g");
    for (let i = 0; i < 4; i++) await settle();
    return root;
  }

  const listed = (root: StubNode) =>
    root
      .querySelectorAll(".genome-descriptor")
      .filter((row) => !row.classList.contains("genome-descriptor-head"))
      .map((row) => row.querySelector("code")?.textContent);
  const tooltips = (root: StubNode) => root.querySelectorAll("title").map((t) => t.textContent);
  const trackRange = (root: StubNode) => root.querySelector(".genome-head")?.children[1]?.textContent;
  const header = (root: StubNode) => root.querySelector(".genome-descriptor-head")?.textContent || "";

  it("shows a VCF POS as written, in the list, the tooltip and the track header", async () => {
    const root = await view(
      "calls.vcf",
      "##fileformat=VCFv4.2\n#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\nchr1\t12345\trs1\tA\tG\t50\tPASS\t.\nchr1\t20000\t.\tACT\tA\t40\tPASS\t.\n",
    );
    expect(listed(root)).toEqual(["chr1:12345", "chr1:20000-20002"]);
    expect(tooltips(root)).toEqual(["rs1 · chr1:12345 · variant", "ACT>A · chr1:20000-20002 · variant"]);
    expect(trackRange(root)).toBe(`${(12345).toLocaleString()}–${(20002).toLocaleString()} · 2`);
    const oneBased = filesT("viewer.genome.coords.oneBased");
    expect(root.querySelector(".bio-summary")?.textContent).toContain(oneBased);
    expect(header(root)).toContain(filesT("viewer.genome.col.position", oneBased));
    // The list is what is left when the browser cannot open; this test's
    // loader answered, so the real chunk was never requested.
    expect(igvAsked).toBe(1);
    expect(root.querySelector(".genome-browser-note")?.textContent).toBe(viewerT("viewer.igv.unavailable"));
    expect(root.querySelector(".genome-browser-tabs")).toBeFalsy();
  });

  it("shows a GFF3 start and end as written", async () => {
    const root = await view("genes.gff3", "##gff-version 3\nchr2\tsrc\tgene\t1000\t9000\t.\t+\t.\tID=g1;Name=ABC1\n");
    expect(listed(root)).toEqual(["chr2:1000-9000"]);
    expect(tooltips(root)).toEqual(["g1 · chr2:1000-9000 · gene"]);
    expect(trackRange(root)).toBe(`${(1000).toLocaleString()}–${(9000).toLocaleString()} · 1`);
  });

  it("keeps BED's 0-based, half-open numbers and says so", async () => {
    const root = await view("peaks.bed", "chr3\t999\t9000\tpeak1\n");
    expect(listed(root)).toEqual(["chr3:999-9000"]);
    expect(tooltips(root)).toEqual(["peak1 · chr3:999-9000 · feature"]);
    expect(trackRange(root)).toBe(`${(999).toLocaleString()}–${(9000).toLocaleString()} · 1`);
    const zeroBased = filesT("viewer.genome.coords.zeroBased");
    expect(root.querySelector(".bio-summary")?.textContent).toContain(zeroBased);
    expect(header(root)).toContain(filesT("viewer.genome.col.position", zeroBased));
  });

  it("maps each format to its coordinate system", () => {
    expect(genomeCoordinates("VCF").base).toBe(1);
    expect(genomeCoordinates("GFF").base).toBe(1);
    expect(genomeCoordinates("GTF").base).toBe(1);
    expect(genomeCoordinates("BED").base).toBe(0);
    expect(genomeCoordinates("bedGraph").base).toBe(0);
    expect(genomeCoordinates("GFF").interval(999, 9000)).toBe("1000-9000");
    expect(genomeCoordinates("BED").interval(999, 9000)).toBe("999-9000");
    expect(genomeCoordinates("VCF").interval(12344, 12345)).toBe("12345");
    expect(genomeCoordinates("BED").interval(12344, 12345)).toBe("12344-12345");
  });
});
