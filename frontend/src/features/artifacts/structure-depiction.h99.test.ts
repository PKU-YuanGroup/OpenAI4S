import { createRequire } from "node:module";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { artifactWorkbench } from "../../stores/notebook";
import { abortPreviewReads, beginPreviewRead, setArtifactsFetch } from "./api";
import { filesT } from "./copy";
import { renderChemistry2D } from "./renderers";
import { MAX_DEPICTIONS, sdfRecords, setStructureDepicter, structureInputs } from "./structure-depiction";
import { viewerT } from "./viewer-copy";
import { asElement, stubDocument, stubRoot, type StubNode } from "./viewer-dom-stub";

// The real parsers, as the viewer uses them.
const runtime = createRequire(import.meta.url)("../../../../openai4s/server/webui/scientific_renderers.js") as {
  smilesLines: (text: string) => Array<{ smiles: string; name: string }>;
};

const SMI = "CC(=O)Oc1ccccc1C(=O)O aspirin\nCN1C=NC2=C1C(=O)N(C(=O)N2C)C caffeine\nc1ccccc1\n";

const molblock = (title: string, atoms: string[], bonds: string[]): string =>
  [
    title,
    "  sketch",
    "",
    `${String(atoms.length).padStart(3)}${String(bonds.length).padStart(3)}  0  0  0  0  0  0  0  0999 V2000`,
    ...atoms.map(
      (atom, i) => `${(i * 1.299).toFixed(4).padStart(10)}${(i % 2 ? 0.75 : 0).toFixed(4).padStart(10)}    0.0000 ${atom.padEnd(3)} 0  0  0  0  0  0  0  0  0  0  0  0`,
    ),
    ...bonds,
    "M  END",
  ].join("\n");

const SDF = [
  molblock("ethanol", ["C", "C", "O"], ["  1  2  1  0", "  2  3  1  0"]),
  "> <MW>",
  "46.07",
  "",
  "$$$$",
  molblock("", ["C", "O"], ["  1  2  1  0"]),
  "$$$$",
  "",
].join("\n");

describe("what is drawn (H-99)", () => {
  it("splits an SD file into records, each molblock through M  END", () => {
    const records = sdfRecords(SDF);
    expect(records.map((r) => r.title)).toEqual(["ethanol", ""]);
    expect(records[0]?.molblock.endsWith("M  END\n")).toBe(true);
    // The data items after M  END are not structure.
    expect(records[0]?.molblock).not.toContain("46.07");
    expect(sdfRecords(SDF.replace(/\n/g, "\r\n"))).toHaveLength(2);
  });

  it("draws one structure per SMILES line and per SD record, up to the cap", () => {
    const smi = structureInputs(SMI, "ligands.smi", runtime.smilesLines);
    expect(smi.total).toBe(3);
    // An unnamed line gets the name the SMILES list shows for it.
    expect(smi.items.map((item) => item.label)).toEqual(["aspirin", "caffeine", "molecule_3"]);
    expect(smi.items[2]?.data).toBe("c1ccccc1");
    expect(smi.items[1]?.data).toBe("CN1C=NC2=C1C(=O)N(C(=O)N2C)C");

    const sdf = structureInputs(SDF, "set.sdf", runtime.smilesLines);
    expect(sdf.items.map((item) => item.label)).toEqual(["ethanol", viewerT("viewer.structure.record", 2)]);

    const many = Array.from({ length: MAX_DEPICTIONS + 6 }, (_, i) => `${"C".repeat(i + 1)} c${i}`).join("\n");
    const capped = structureInputs(many, "chain.smi", runtime.smilesLines);
    expect(capped.total).toBe(MAX_DEPICTIONS + 6);
    expect(capped.items).toHaveLength(MAX_DEPICTIONS);

    // Not a structure list: a single molfile keeps its own drawing.
    expect(structureInputs(SDF, "one.mol", runtime.smilesLines).items).toHaveLength(0);
  });
});

describe("the structure drawings in the viewer (H-99)", () => {
  let drawn: string[];
  const settle = async (): Promise<void> => {
    for (let i = 0; i < 12; i++) await new Promise((resolve) => setTimeout(resolve, 0));
  };

  beforeEach(() => {
    drawn = [];
    abortPreviewReads();
    artifactWorkbench.value = false;
    vi.stubGlobal("document", stubDocument());
    vi.stubGlobal("OpenAI4SScientificRenderers", runtime);
    setStructureDepicter(async () => async (data) => {
      drawn.push(data);
      if (data === "c1ccccc1") throw new Error("engine refused");
      return new Blob([`<svg xmlns="http://www.w3.org/2000/svg"><title>${data.length}</title></svg>`], {
        type: "image/svg+xml",
      });
    });
  });
  afterEach(() => {
    setStructureDepicter(null);
    setArtifactsFetch(null);
    abortPreviewReads();
    artifactWorkbench.value = false;
    vi.unstubAllGlobals();
  });

  async function view(filename: string, text: string): Promise<StubNode> {
    setArtifactsFetch(async () => new Response(text));
    const root = stubRoot();
    beginPreviewRead(asElement(root));
    renderChemistry2D(asElement(root), { id: "c", filename }, "/api/v1/artifacts/c");
    await settle();
    return root;
  }

  it("draws every SMILES line, read-only, with the editor still behind the flag", async () => {
    const root = await view("ligands.smi", SMI);
    expect(drawn).toEqual(["CC(=O)Oc1ccccc1C(=O)O", "CN1C=NC2=C1C(=O)N(C(=O)N2C)C", "c1ccccc1"]);
    const figures = root.querySelectorAll(".structure-depiction");
    expect(figures.map((f) => f.querySelector(".structure-caption")?.textContent)).toEqual([
      "aspirin",
      "caffeine",
      "molecule_3",
    ]);
    const images = root.querySelectorAll(".structure-image");
    expect(images).toHaveLength(2);
    expect(images.map((img) => (img as unknown as { alt: string }).alt)).toEqual(["aspirin", "caffeine"]);
    expect(images.every((img) => img.src.startsWith("blob:"))).toBe(true);
    // One structure the engine could not draw says so in its own cell.
    expect(figures[2]?.querySelector(".structure-failed")?.textContent).toBe(viewerT("viewer.structure.failed"));
    expect(root.querySelector(".structure-status")).toBeNull();
    // The note no longer says SMILES cannot be drawn; the list stays.
    expect(root.querySelector(".renderer-note")?.textContent).toBe(viewerT("viewer.structure.smilesDrawn"));
    expect(root.querySelectorAll(".smiles-row")).toHaveLength(3);
    // No editor: the daemon has the workbench off.
    expect(root.querySelector(".chem-open-ketcher")).toBeNull();
    expect(root.querySelector(".wb-ketcher-bar")).toBeNull();

    // With the workbench on, the note still offers the editor.
    artifactWorkbench.value = true;
    const on = await view("ligands.smi", SMI);
    expect(on.querySelectorAll(".structure-image")).toHaveLength(2);
    expect(on.querySelector(".chem-open-ketcher")?.textContent).toBe(filesT("viewer.chem.openKetcher"));
  });

  it("draws every SD record in place of the first record's own drawing", async () => {
    const root = await view("set.sdf", SDF);
    expect(drawn).toHaveLength(2);
    expect(drawn[0]).toContain("ethanol");
    expect(drawn[1]?.endsWith("M  END\n")).toBe(true);
    expect(root.querySelectorAll(".structure-image")).toHaveLength(2);
    expect(root.querySelectorAll(".structure-caption").map((c) => c.textContent)).toEqual([
      "ethanol",
      viewerT("viewer.structure.record", 2),
    ]);
    // The built-in drawing of record 1 is replaced, not shown twice.
    expect(root.querySelector(".bio-summary")).toBeNull();
    expect(root.querySelector("svg")).toBeNull();
    expect(root.querySelector(".chem-source")).not.toBeNull();
  });

  it("keeps the previous view when the drawing engine cannot load", async () => {
    setStructureDepicter(async () => {
      throw new Error("ketcher did not start");
    });
    const smi = await view("ligands.smi", SMI);
    expect(smi.querySelector(".structure-grid")).toBeNull();
    expect(smi.querySelector(".structure-status")).toBeNull();
    expect(smi.querySelector(".renderer-note")?.textContent).toBe(filesT("viewer.chem.smilesNoDrawing"));
    expect(smi.querySelectorAll(".smiles-row")).toHaveLength(3);

    const sdf = await view("set.sdf", SDF);
    expect(sdf.querySelector(".structure-grid")).toBeNull();
    expect(sdf.querySelector(".bio-summary")?.textContent).toContain("ethanol");
    expect(sdf.querySelector("svg")).not.toBeNull();
  });
});
