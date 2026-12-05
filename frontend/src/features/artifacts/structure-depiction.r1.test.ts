import { createRequire } from "node:module";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { artifactWorkbench } from "../../stores/notebook";
import { abortPreviewReads, beginPreviewRead, setArtifactsFetch } from "./api";
import { renderChemistry2D } from "./renderers";
import { setStructureDepicter, structureInputs, type Depict } from "./structure-depiction";
import { viewerT } from "./viewer-copy";
import { asElement, stubDocument, stubRoot, type StubNode } from "./viewer-dom-stub";

const runtime = createRequire(import.meta.url)("../../../../openai4s/server/webui/scientific_renderers.js") as {
  smilesLines: (text: string) => Array<{ smiles: string; name: string }>;
};

/**
 * R1-UIB-17: Ketcher draws one structure at a time and has no way to stop a
 * drawing. Each engine here is that: a queue, where a `SLOW…` structure
 * never finishes and everything after it on the same engine waits. Before
 * the fix the viewer started the next drawing on the same busy engine once
 * the slow one had run out of time, so benzene and ethanol ran out of time
 * too (in the browser: three slow structures, then benzene and ethanol
 * marked "could not be drawn").
 */
type Engine = { drawn: string[]; retired: boolean };

describe("a drawing that runs out of time (R1-UIB-17)", () => {
  let engines: Engine[];

  function serialEngine(): Depict {
    const engine: Engine = { drawn: [], retired: false };
    engines.push(engine);
    let busy: Promise<unknown> = Promise.resolve();
    const depict = (data: string): Promise<Blob> => {
      const run = busy.then(() => {
        if (engine.retired || data.startsWith("SLOW")) return new Promise<Blob>(() => undefined);
        if (data.startsWith("BAD")) throw new Error("engine refused");
        engine.drawn.push(data);
        return new Blob([`<svg xmlns="http://www.w3.org/2000/svg"><title>${data}</title></svg>`], { type: "image/svg+xml" });
      });
      busy = run.catch(() => undefined);
      return run;
    };
    return Object.assign(depict, {
      retire: () => {
        engine.retired = true;
      },
    });
  }

  beforeEach(() => {
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
    engines = [];
    abortPreviewReads();
    artifactWorkbench.value = false;
    vi.stubGlobal("document", stubDocument());
    vi.stubGlobal("OpenAI4SScientificRenderers", runtime);
    setStructureDepicter(async () => serialEngine());
  });
  afterEach(() => {
    setStructureDepicter(null);
    setArtifactsFetch(null);
    abortPreviewReads();
    vi.unstubAllGlobals();
    vi.useRealTimers();
  });

  async function view(text: string): Promise<StubNode> {
    setArtifactsFetch(async () => new Response(text));
    const root = stubRoot();
    beginPreviewRead(asElement(root));
    renderChemistry2D(asElement(root), { id: "c", filename: "set.smi" }, "/api/v1/artifacts/c");
    await vi.advanceTimersByTimeAsync(0);
    return root;
  }

  const figures = (root: StubNode): Array<[string | undefined, "drawn" | "failed"]> =>
    root
      .querySelectorAll(".structure-depiction")
      .map((f) => [f.querySelector(".structure-caption")?.textContent, f.querySelector(".structure-image") ? "drawn" : "failed"]);

  it("retires the busy engine, so the structures after it draw on a fresh one", async () => {
    const root = await view("SLOW1 slow-1\nSLOW2 slow-2\nc1ccccc1 benzene\nCCO ethanol\n");
    expect(figures(root)).toEqual([]);

    // Each slow structure gets its 20 s, then the next one starts.
    await vi.advanceTimersByTimeAsync(20_000);
    expect(figures(root)).toEqual([["slow-1", "failed"]]);
    await vi.advanceTimersByTimeAsync(20_000);
    expect(figures(root)).toEqual([
      ["slow-1", "failed"],
      ["slow-2", "failed"],
      ["benzene", "drawn"],
      ["ethanol", "drawn"],
    ]);
    expect(root.querySelector(".structure-failed")?.textContent).toBe(viewerT("viewer.structure.failed"));
    expect(root.querySelector(".structure-status")).toBeNull();
    // One engine per slow structure retired, the last one drew the rest.
    expect(engines.map((e) => e.retired)).toEqual([true, true, false]);
    expect(engines[2]?.drawn).toEqual(["c1ccccc1", "CCO"]);

    // Nothing more happens later: no late failure of a drawn structure.
    await vi.advanceTimersByTimeAsync(60_000);
    expect(figures(root).map((f) => f[1])).toEqual(["failed", "failed", "drawn", "drawn"]);
  });

  it("keeps the engine for a structure it refused at once, and for the next file", async () => {
    const root = await view("BAD1 refused\nc1ccccc1 benzene\n");
    expect(figures(root)).toEqual([
      ["refused", "failed"],
      ["benzene", "drawn"],
    ]);
    const again = await view("CCO ethanol\n");
    expect(figures(again)).toEqual([["ethanol", "drawn"]]);
    expect(engines).toHaveLength(1);
    expect(engines[0]?.drawn).toEqual(["c1ccccc1", "CCO"]);
  });
});

describe("a SMILES longer than the list shows (R1-UIB-18)", () => {
  // In the browser, chains of 2100 and 2500 carbons were both drawn 69,294 px
  // wide, the width of 2000: the list cuts a SMILES at 2000 characters and the
  // drawing was made from the cut text.
  const chain = (n: number): string => "C".repeat(n);

  it("draws the whole SMILES of each line, under that line's name", () => {
    const text = ["# a comment", "", `${chain(2100)} chain-2100`, "  c1ccccc1  benzene", `${chain(2500)}\tchain-2500`, chain(2001)].join("\r\n");
    const { items, total } = structureInputs(text, "chains.smi", runtime.smilesLines);
    expect(total).toBe(4);
    expect(items.map((item) => [item.label, item.data.length])).toEqual([
      ["chain-2100", 2100],
      ["benzene", 8],
      ["chain-2500", 2500],
      ["molecule_4", 2001],
    ]);
    // The list itself still shows the cut text.
    expect(runtime.smilesLines(text)[0]?.smiles).toHaveLength(2000);
  });

  it("never takes a whole SMILES from another line", () => {
    // A list that does not line up with the text (here: its lines reversed)
    // keeps its own cut text rather than borrow a neighbour's.
    const text = `${chain(2100)} long\nCCO short\n`;
    const reversed = (source: string): Array<{ smiles: string; name: string }> => runtime.smilesLines(source).reverse();
    expect(structureInputs(text, "x.smi", reversed).items.map((item) => [item.label, item.data.length])).toEqual([
      ["short", 3],
      ["long", 2000],
    ]);
  });
});
