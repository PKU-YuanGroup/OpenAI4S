import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { abortPreviewReads, beginPreviewRead, setArtifactsFetch } from "./api";
import {
  declaredContigs,
  escapeHtml,
  genomeBrowserPlan,
  igvTrack,
  popupHtml,
  setIgvLoader,
  type IgvApi,
} from "./genome-browser";
import { renderGenomeTrack } from "./renderers";
import { viewerT } from "./viewer-copy";
import { asElement, stubDocument, stubRoot, type StubNode } from "./viewer-dom-stub";

// The real parser, as the viewer uses it.
const runtime = createRequire(import.meta.url)("../../../../openai4s/server/webui/scientific_renderers.js") as {
  parseGenome: (text: string, filename?: string) => Parameters<typeof genomeBrowserPlan>[1];
};

const VCF = [
  "##fileformat=VCFv4.2",
  "##contig=<ID=chr1,length=248956422>",
  "##contig=<ID=chr2,length=242193529,assembly=GRCh38>",
  "#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO",
  "chr2\t1000\trs1\tA\tG\t50\tPASS\tDP=10",
  "chr2\t1500\t.\tACT\tA\t40\tPASS\tDP=12",
  "chrM\t300\t.\tC\tT\t30\tPASS\t.",
  "",
].join("\n");

describe("what the genome browser is given (H-97)", () => {
  it("maps each recognised format to igv's track type", () => {
    expect(igvTrack("VCF", "calls.vcf")).toEqual({ type: "variant", format: "vcf" });
    expect(igvTrack("GFF", "genes.gff3")).toEqual({ type: "annotation", format: "gff3" });
    expect(igvTrack("GFF", "genes.gff")).toEqual({ type: "annotation", format: "gff" });
    expect(igvTrack("GTF", "genes.gtf")).toEqual({ type: "annotation", format: "gtf" });
    expect(igvTrack("BED", "peaks.bed")).toEqual({ type: "annotation", format: "bed" });
    expect(igvTrack("bedGraph", "cov.bedgraph")).toEqual({ type: "wig", format: "bedgraph" });
    expect(igvTrack("FASTA", "x.fa")).toBeNull();
  });

  it("reads contig lengths the header declares, and stops at the data", () => {
    expect([...declaredContigs(VCF)]).toEqual([
      ["chr1", 248956422],
      ["chr2", 242193529],
    ]);
    const gff = "##gff-version 3\n##sequence-region ctg7 1 5000\nctg7\tsrc\tgene\t10\t900\t.\t+\t.\tID=g1\n##sequence-region late 1 9\n";
    expect([...declaredContigs(gff)]).toEqual([["ctg7", 5000]]);
  });

  it("builds the reference from the file: declared contigs in order, then the rest up to their furthest interval", () => {
    const plan = genomeBrowserPlan(VCF, runtime.parseGenome(VCF, "calls.vcf"), "calls.vcf");
    expect(plan?.track).toEqual({ type: "variant", format: "vcf" });
    expect(plan?.contigs).toEqual([
      { name: "chr1", length: 248956422 },
      { name: "chr2", length: 242193529 },
      { name: "chrM", length: 300 },
    ]);
    // The first stretch that holds features (1000-1502, 1-based) with a 5% margin.
    expect(plan?.locus).toBe("chr2:975-1527");
    const bed = "chrA\t100\t110\tpeak1\nchrB\t5\t6\tpeak2\n";
    const bedPlan = genomeBrowserPlan(bed, runtime.parseGenome(bed, "p.bed"), "p.bed");
    expect(bedPlan?.contigs).toEqual([
      { name: "chrA", length: 110 },
      { name: "chrB", length: 6 },
    ]);
    // At least 20 bp of margin, never past the contig's end.
    expect(bedPlan?.locus).toBe("chrA:81-110");
  });

  it("does not open the browser on a contig name igv would write as markup", () => {
    const bed = "chr1<img>\t1\t50\tx\n";
    expect(genomeBrowserPlan(bed, runtime.parseGenome(bed, "p.bed"), "p.bed")).toBeNull();
  });

  it("rebuilds a feature popup as escaped text", () => {
    const html = popupHtml(null, [
      { name: "INFO", value: '<img src=x onerror="alert(1)">' },
      "<hr>",
      { html: "<hr/>" },
      { html: "<b>gene</b> <script>x()</script>" },
      "<i>loose</i>",
    ]);
    expect(html).not.toContain("<img");
    expect(html).not.toContain("<script");
    expect(html).not.toContain("<b>");
    expect(html).toContain("<strong>INFO</strong>");
    expect(html.toString().split("<hr>")).toHaveLength(3);
    expect(html).toContain("gene x()");
    expect(popupHtml(null, [])).toBe(false);
  });

  it("decodes igv's entities once, so no tag the file spells becomes one", () => {
    const html = popupHtml(null, [
      { name: "A", value: "&lt;script&gt;x()&lt;/script&gt; &amp;lt;b&amp;gt;" },
      { name: "B", value: "<scr<script>ipt>y()" },
      { name: "C", value: "1 < 2 <script" },
      { name: "D", value: "one<br/>two&nbsp;three &QUOT;q&quot;" },
    ]);
    expect(html).not.toContain("<script");
    expect(html).toContain("<strong>A</strong> &lt;script&gt;x()&lt;/script&gt; &amp;lt;b&amp;gt;</div>");
    expect(html).toContain("<strong>B</strong> ipt&gt;y()</div>");
    expect(html).toContain("<strong>C</strong> 1 &lt; 2 &lt;script</div>");
    expect(html).toContain("<strong>D</strong> one two three &quot;q&quot;</div>");
  });

  it("reads igv's markup as the chain of replacements before it did", () => {
    // [igv markup, its text], captured once from textOf() when it was that
    // chain; a stray `<` before igv's `<br>` and an entity a tag splits are
    // among them.
    const { cases } = JSON.parse(
      readFileSync(new URL("./genome-browser.textof.json", import.meta.url), "utf8"),
    ) as { cases: Array<[string, string]> };
    expect(cases.length).toBeGreaterThan(500);
    const differing = cases
      .map(([html, text]) => ({ html, text, popup: popupHtml(null, [{ name: "K", value: html }]) }))
      .filter(({ text, popup }) => popup !== `<div><strong>K</strong> ${escapeHtml(text)}</div>`);
    expect(differing).toEqual([]);
  });

  it("reads a long run of unclosed tags in linear time", () => {
    // The chain of replacements this replaced took quadratic time here (2.5 s
    // for 80 000), on a value igv quotes from the file.
    const started = performance.now();
    const html = popupHtml(null, [{ name: "INFO", value: "<".repeat(200_000) }]);
    expect(performance.now() - started).toBeLessThan(1000);
    expect(html).toBe(`<div><strong>INFO</strong> ${"&lt;".repeat(200_000)}</div>`);
  });
});

describe("the genome browser in the viewer (H-97)", () => {
  type Created = { config: Record<string, unknown>; host: StubNode; handlers: Record<string, unknown>; removed: number };
  let created: Created[];
  const fakeIgv = (): IgvApi => ({
    createBrowser: async (div, config) => {
      const entry: Created = { config, host: div as unknown as StubNode, handlers: {}, removed: 0 };
      created.push(entry);
      const browser = { on: (event: string, handler: unknown) => (entry.handlers[event] = handler), entry };
      return browser as never;
    },
    removeBrowser: (browser) => {
      (browser as unknown as { entry: Created }).entry.removed += 1;
    },
  });
  const settle = async (): Promise<void> => {
    for (let i = 0; i < 8; i++) await new Promise((resolve) => setTimeout(resolve, 0));
  };

  beforeEach(() => {
    created = [];
    abortPreviewReads();
    vi.stubGlobal("document", stubDocument());
    vi.stubGlobal("OpenAI4SScientificRenderers", runtime);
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
    beginPreviewRead(asElement(root));
    renderGenomeTrack(asElement(root), { id: "g", filename }, "/api/v1/artifacts/g");
    await settle();
    return root;
  }

  it("opens the file in igv, with nothing from the internet, and the interval list as a tab", async () => {
    setIgvLoader(async () => fakeIgv());
    const root = await view("a&b.vcf", VCF);
    const tabs = root.querySelectorAll(".genome-browser-tab");
    expect(tabs.map((t) => t.textContent)).toEqual([viewerT("viewer.igv.tab.browser"), viewerT("viewer.igv.tab.intervals")]);
    expect(tabs[0]?.getAttribute("aria-selected")).toBe("true");
    expect(created).toHaveLength(1);
    const { config, handlers } = created[0] as Created;
    expect(config.loadDefaultGenomes).toBe(false);
    expect(config.search).toBe(false);
    expect(config.locus).toBe("chr2:975-1527");
    const reference = config.reference as { format: string; fastaURL: File };
    expect(reference.format).toBe("chromsizes");
    expect(reference.fastaURL).toBeInstanceOf(File);
    expect(await reference.fastaURL.text()).toBe("chr1\t248956422\nchr2\t242193529\nchrM\t300\n");
    const [track] = config.tracks as Array<{ type: string; format: string; name: string; url: File; indexed: boolean }>;
    expect(track?.type).toBe("variant");
    expect(track?.format).toBe("vcf");
    expect(track?.indexed).toBe(false);
    // igv writes the track name as markup.
    expect(track?.name).toBe("a&amp;b.vcf");
    // The bytes the viewer already read, never a URL igv would fetch.
    expect(track?.url).toBeInstanceOf(File);
    expect(await track?.url.text()).toBe(VCF);
    expect(handlers.trackclick).toBe(popupHtml);
    expect(root.querySelector(".genome-browser-status")).toBeNull();
    expect(root.querySelector(".genome-browser-reference")?.textContent).toBe(viewerT("viewer.igv.reference", "3"));

    // The list (the viewer before H-97) is the other tab.
    const panes = root.querySelectorAll(".genome-browser-pane");
    expect(panes[1]?.hidden).toBe(true);
    expect(panes[1]?.querySelectorAll(".genome-row")).toHaveLength(2);
    tabs[1]?.dispatch("click");
    expect(panes[0]?.hidden).toBe(true);
    expect(panes[1]?.hidden).toBe(false);

    // Closing the view removes the browser.
    abortPreviewReads(asElement(root));
    expect(created[0]?.removed).toBe(1);
  });

  it("shows the interval list when igv cannot load", async () => {
    setIgvLoader(async () => {
      throw new Error("chunk failed");
    });
    const root = await view("calls.vcf", VCF);
    expect(root.querySelectorAll(".genome-browser-tab")).toHaveLength(0);
    expect(root.querySelector(".genome-browser-note")?.textContent).toBe(viewerT("viewer.igv.unavailable"));
    const panes = root.querySelectorAll(".genome-browser-pane");
    expect(panes).toHaveLength(1);
    expect(panes[0]?.hidden).toBe(false);
    expect(panes[0]?.querySelectorAll(".genome-row")).toHaveLength(2);
  });

  it("keeps a file whose contig names carry markup out of igv", async () => {
    setIgvLoader(async () => fakeIgv());
    const root = await view("p.bed", "chr1<b>\t1\t50\tx\n");
    expect(created).toHaveLength(0);
    expect(root.querySelector(".genome-browser-note")?.textContent).toBe(viewerT("viewer.igv.unavailable"));
    expect(root.querySelectorAll(".genome-row")).toHaveLength(1);
  });
});
