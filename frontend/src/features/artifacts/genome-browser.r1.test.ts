import { createRequire } from "node:module";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { abortPreviewReads, beginPreviewRead, setArtifactsFetch } from "./api";
import { genomeBrowserPlan, setIgvLoader, type IgvApi } from "./genome-browser";
import { renderGenomeTrack } from "./renderers";
import { asElement, stubDocument, stubRoot, type StubNode } from "./viewer-dom-stub";

const runtime = createRequire(import.meta.url)("../../../../openai4s/server/webui/scientific_renderers.js") as {
  parseGenome: (text: string, filename?: string) => Parameters<typeof genomeBrowserPlan>[1];
};

const VCF = [
  "##fileformat=VCFv4.2",
  "##contig=<ID=chr1,length=5000>",
  "#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO",
  "chr1\t100\trs1\tA\tG\t50\tPASS\tDP=10",
  "",
].join("\n");

/** A constructable stylesheet as far as the viewer uses one. */
class FakeSheet {
  text = "";
  replaceSync(text: string): void {
    this.text = text;
  }
}

/** The declarations a sheet gives one selector, as `{ property: value }`. */
function declarations(css: string, selector: string): Record<string, string> {
  const out: Record<string, string> = {};
  for (const rule of css.matchAll(/([^{}]+)\{([^}]*)\}/g)) {
    const selectors = (rule[1] ?? "").split(",").map((s) => s.trim());
    if (!selectors.includes(selector)) continue;
    for (const decl of (rule[2] ?? "").split(";")) {
      const [name, ...value] = decl.split(":");
      if (name && value.length) out[name.trim()] = value.join(":").trim();
    }
  }
  return out;
}

describe("igv inside the viewer, in either theme (R1-UIB)", () => {
  const igvOwnSheet = new FakeSheet();
  let hosts: StubNode[];
  const fakeIgv = (): IgvApi => ({
    // Like igv: the browser lives in an open shadow root on the host, with
    // igv's own stylesheet adopted there.
    createBrowser: async (div) => {
      const host = div as unknown as StubNode & { shadowRoot: { adoptedStyleSheets: unknown[] } };
      host.shadowRoot = { adoptedStyleSheets: [igvOwnSheet] };
      hosts.push(host);
      return { on: () => undefined } as never;
    },
    removeBrowser: () => undefined,
  });
  const settle = async (): Promise<void> => {
    for (let i = 0; i < 8; i++) await new Promise((resolve) => setTimeout(resolve, 0));
  };

  beforeEach(() => {
    hosts = [];
    abortPreviewReads();
    vi.stubGlobal("document", stubDocument());
    vi.stubGlobal("OpenAI4SScientificRenderers", runtime);
    vi.stubGlobal("CSSStyleSheet", FakeSheet);
    setIgvLoader(async () => fakeIgv());
  });
  afterEach(() => {
    setIgvLoader(null);
    setArtifactsFetch(null);
    abortPreviewReads();
    vi.unstubAllGlobals();
  });

  async function openedSheets(): Promise<FakeSheet[]> {
    setArtifactsFetch(async () => new Response(VCF));
    const root = stubRoot();
    beginPreviewRead(asElement(root));
    renderGenomeTrack(asElement(root), { id: "g", filename: "calls.vcf" }, "/api/v1/artifacts/g");
    await settle();
    expect(hosts).toHaveLength(1);
    const host = hosts[0] as unknown as { shadowRoot: { adoptedStyleSheets: FakeSheet[] } };
    return host.shadowRoot.adoptedStyleSheets;
  }

  it("keeps igv's text and inputs in the light scheme its white canvas needs (R1-UIB-1)", async () => {
    const sheets = await openedSheets();
    // igv's own sheet stays first; the viewer's comes after it, so it wins.
    expect(sheets[0]).toBe(igvOwnSheet);
    expect(sheets).toHaveLength(2);
    const root = declarations((sheets[1] as FakeSheet).text, ".igv-container");
    expect(root["color-scheme"]).toBe("light");
    expect(root.color).toBe("#141413");
  });

  it("keeps igv's error dialog inside the viewer rather than over the conversation (R1-UIB-2)", async () => {
    const sheets = await openedSheets();
    const dialog = declarations((sheets[sheets.length - 1] as FakeSheet).text, ".igv-ui-alert-dialog-container");
    // igv fixes it to the window (`position: fixed`, 400 px, centred on the page).
    expect(dialog.position).toBe("absolute");
    expect(dialog["max-width"]).toBe("calc(100% - 16px)");
    expect(dialog["box-sizing"]).toBe("border-box");
    // Above igv's popups (z-index 2048), which now share its box.
    expect(Number(dialog["z-index"])).toBeGreaterThan(2048);
  });

  it("wraps igv's toolbar so its zoom buttons stay inside the dock (R1-UIB-6)", async () => {
    const sheets = await openedSheets();
    const css = (sheets[sheets.length - 1] as FakeSheet).text;
    // igv's own toolbar: one 32 px row, `flex-wrap: nowrap`.
    const bar = declarations(css, ".igv-navbar");
    expect(bar["flex-wrap"]).toBe("wrap");
    expect(bar.height).toBe("auto");
    // The buttons keep to the right when they wrap onto their own row.
    expect(declarations(css, ".igv-navbar-right-container")["margin-left"]).toBe("auto");
  });

  it("wraps the toolbar's left half so the locus box's search button stays inside on a phone (R1-UIB-16)", async () => {
    const sheets = await openedSheets();
    const css = (sheets[sheets.length - 1] as FakeSheet).text;
    // igv's own rules for these, with the same selectors: rows of 32 px and
    // 22 px that never wrap, a 240 px locus box. Only an equally specific
    // later rule overrides them.
    const left = ".igv-navbar .igv-navbar-left-container";
    const locus = left + " .igv-navbar-genomic-location";
    const group = locus + " .igv-locus-size-group";
    for (const row of [left, locus]) {
      expect(declarations(css, row)).toMatchObject({ "flex-wrap": "wrap", height: "auto", "max-width": "100%" });
    }
    expect(declarations(css, group)["max-width"]).toBe("100%");
    // The locus box shrinks below igv's 240 px rather than run past the edge…
    expect(declarations(css, group + " .igv-search-container")).toMatchObject({ flex: "0 1 auto", "min-width": "0" });
    expect(declarations(css, group + " .igv-search-container input.igv-search-input")["min-width"]).toBe("0");
    // …while the search button and the window size keep their size and line.
    expect(declarations(css, group + " .igv-search-container .igv-search-icon-container").flex).toBe("none");
    expect(declarations(css, group + " .igv-windowsize-panel-container")).toMatchObject({ flex: "none", "white-space": "nowrap" });
  });
});
