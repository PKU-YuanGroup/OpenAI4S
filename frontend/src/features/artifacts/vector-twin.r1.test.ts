import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { LANG, setLang } from "../../i18n/runtime";
import { setArtifactsFetch } from "./api";
import type { ArtifactRow } from "./types";
import {
  appendVectorTwinLink,
  resetVectorTwinCache,
  vectorTwinOmittedNote,
  vectorTwinOmittedText,
  type VectorTwinOmitted,
} from "./vector-twin";
import { asElement, stubDocument, stubRoot, type StubNode } from "./viewer-dom-stub";

/**
 * R1-UIB-20: a figure too dense for a PDF copy has none, and since R1-ART-27
 * the versions list says why (`vector_twin_omitted`). Nothing read it: the
 * viewer header and the version history showed a dense figure exactly like a
 * file that never had a twin, with no PDF link and no reason.
 */

const DENSE = { reason: "marks", count: 20000, limit: 10000 };
const FIGURE = {
  id: "a1",
  filename: "scatter.png",
  content_type: "image/png",
  latest_version_id: "v1",
} as ArtifactRow;

function listing(row: Record<string, unknown>): void {
  setArtifactsFetch(async () => new Response(JSON.stringify({ versions: [{ version_id: "v1", is_latest: true, ...row }] })));
}

function header(): { acts: StubNode; close: StubNode } {
  const acts = stubRoot();
  const close = acts.appendChild((document.createElement("button") as unknown) as StubNode);
  return { acts, close };
}

describe("a figure kept without its PDF twin says so, and why (R1-UIB-20)", () => {
  const before = LANG;
  /** setLang repaints the document, which the stub cannot: switch, then stub again. */
  const lang = async (next: string): Promise<void> => {
    vi.unstubAllGlobals();
    await setLang(next);
    vi.stubGlobal("document", stubDocument());
  };

  beforeEach(() => {
    resetVectorTwinCache();
    vi.stubGlobal("document", stubDocument());
  });
  afterEach(async () => {
    setArtifactsFetch(null);
    vi.unstubAllGlobals();
    resetVectorTwinCache();
    await setLang(before);
  });

  it("words the server's two reasons with the server's own numbers, in the page language", async () => {
    await lang("en");
    expect(vectorTwinOmittedText(DENSE)).toEqual({
      label: "No PDF: 20,000 marks",
      title:
        "No PDF version was kept: the figure draws 20,000 separate marks (points, markers, cells or shapes), more than the 10,000 a PDF copy is made for.",
    });
    expect(vectorTwinOmittedText({ reason: "points", count: 250000, limit: 200000 })).toEqual({
      label: "No PDF: 250,000 line points",
      title: "No PDF version was kept: the figure's lines have 250,000 points, more than the 200,000 a PDF copy is made for.",
    });
    await lang("zh");
    expect(vectorTwinOmittedText(DENSE)?.label).toBe("无 PDF：20,000 个标记");
    expect(vectorTwinOmittedText(DENSE)?.title).toBe(
      "未保留 PDF 矢量版：此图单独绘制了 20,000 个标记（散点、标记符、网格单元或图形），超过生成 PDF 副本的上限 10,000 个。",
    );
    expect(vectorTwinOmittedText({ reason: "points", count: 250000, limit: 200000 })?.label).toBe("无 PDF：250,000 个折线点");
  });

  it("invents no reason the server did not give", () => {
    const unworded: VectorTwinOmitted[] = [
      null,
      undefined,
      {},
      { reason: "size", count: 20000, limit: 10000 },
      { reason: "marks", count: "20000", limit: 10000 },
      { reason: "marks", count: 20000 },
      { reason: "points", count: -1, limit: 200000 },
      { reason: "points", count: 1.5, limit: 200000 },
    ];
    for (const omitted of unworded) {
      expect(vectorTwinOmittedText(omitted)).toBeNull();
      expect(vectorTwinOmittedNote(omitted, "ver-meta", true)).toBeNull();
    }
  });

  it("the version history row shows the whole sentence", async () => {
    await lang("en");
    const note = vectorTwinOmittedNote(DENSE, "ver-meta", true) as unknown as StubNode;
    expect(note.className).toBe("ver-meta vector-twin-omitted");
    expect(note.textContent).toBe(vectorTwinOmittedText(DENSE)?.title);
  });

  it("the viewer header says it where the PDF link would be, once", async () => {
    await lang("en");
    listing({ vector_twin: null, vector_twin_omitted: DENSE });
    const { acts, close } = header();
    await appendVectorTwinLink(asElement(acts), FIGURE, asElement(close));
    await appendVectorTwinLink(asElement(acts), FIGURE, asElement(close));
    expect(acts.children).toHaveLength(2);
    const [note] = acts.children;
    expect(note!.className).toBe("vh-note vector-twin-omitted");
    expect(note!.textContent).toBe("No PDF: 20,000 marks");
    expect(note!.title).toMatch(/more than the 10,000 a PDF copy is made for/);
    expect(acts.children[1]).toBe(close);
  });

  it("a figure with its twin keeps the PDF link, and one with neither shows nothing", async () => {
    listing({ vector_twin: { format: "pdf", size_bytes: 5074 } });
    let { acts, close } = header();
    await appendVectorTwinLink(asElement(acts), FIGURE, asElement(close));
    expect(acts.children[0]!.dataset.action).toBe("download-vector-twin");
    resetVectorTwinCache();
    listing({ vector_twin: null });
    ({ acts, close } = header());
    await appendVectorTwinLink(asElement(acts), FIGURE, asElement(close));
    expect(acts.children).toEqual([close]);
  });
});
