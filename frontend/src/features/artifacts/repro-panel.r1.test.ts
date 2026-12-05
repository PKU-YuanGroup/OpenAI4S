import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { LANG, setLang } from "../../i18n/runtime";
import { _lineageFor, lineage } from "../../stores/notebook";
import { setArtifactsFetch } from "./api";
import { artifactMetadataCacheKey } from "./cache";
import { mountReproduction, resetReproPanel } from "./repro-panel";
import type { ArtifactRow } from "./types";
import { asElement, stubDocument, stubRoot, type StubNode } from "./viewer-dom-stub";

/**
 * R1-UIB-21: the Code tab headed the code it shows "The cell that produced
 * this version (the code that actually ran)" above a background job's script
 * (a job is no Cell) and above the Cell that only called `host.delegate(...)`
 * for a file a sub-agent wrote. The lineage rows below are the shapes the
 * daemon returned for those two files.
 */

const A = { id: "a-1", version_id: "v-1", filename: "out.csv" } as ArtifactRow;

const JOB = {
  interactions: [{ kind: "cell", cell_index: 2, kernel_id: "python — background", exit_status: "ok", language: "python" }],
  producer: { producing_cell_id: "exec-95d1cb6ea136", frame_id: "f-turn", frame_kind: "turn", cell_recorded: true },
};
const DELEGATED = {
  interactions: [{ kind: "cell", cell_index: 1, kernel_id: "python", exit_status: "ok", language: "python" }],
  producer: { producing_cell_id: "c-20beef7e766e", frame_id: "f-kid", frame_kind: "delegate", cell_recorded: true },
};
const ORDINARY = {
  interactions: [{ kind: "cell", cell_index: 4, kernel_id: "python", exit_status: "ok", language: "python" }],
  producer: { producing_cell_id: "c-4", frame_id: "f-turn", frame_kind: "turn", cell_recorded: true },
};

function heading(read: unknown, readFor: string = artifactMetadataCacheKey(A)): string {
  lineage.value = read;
  _lineageFor.value = readFor;
  const body = stubRoot();
  mountReproduction(asElement(body), A);
  const label = body.children.find((n: StubNode) => n.className === "repro-raw-label");
  return label ? label.textContent : "(no label)";
}

describe("the Code tab's heading names what ran (R1-UIB-21)", () => {
  const before = LANG;
  const lang = async (next: string): Promise<void> => {
    vi.unstubAllGlobals();
    await setLang(next);
    vi.stubGlobal("document", stubDocument());
  };

  beforeEach(() => {
    resetReproPanel();
    vi.stubGlobal("document", stubDocument());
    // The card's own read never answers here: only the heading is under test.
    setArtifactsFetch(() => new Promise<Response>(() => undefined));
  });
  afterEach(async () => {
    setArtifactsFetch(null);
    vi.unstubAllGlobals();
    lineage.value = null;
    _lineageFor.value = null;
    resetReproPanel();
    await setLang(before);
  });

  it("a background job's script is headed as that job's, not a cell's", async () => {
    await lang("en");
    expect(heading(JOB)).toBe(
      "The script of background job exec-95d1cb6ea136 (completed), which produced this version (the code that actually ran)",
    );
    await lang("zh");
    expect(heading(JOB)).toBe("后台任务 exec-95d1cb6ea136（已完成）运行的脚本，这个版本由它生成（实际运行的代码）");
  });

  it("a sub-agent's file: the cell shown only delegated the work", async () => {
    await lang("en");
    expect(heading(DELEGATED)).toBe(
      "The code of cell 1, which delegated this work to a sub-agent: the sub-agent wrote this file, not this code",
    );
    await lang("zh");
    expect(heading(DELEGATED)).toBe(
      "单元 1 的代码：它把这项工作委派给了子智能体，这个文件由子智能体写出，而不是由这段代码写出",
    );
  });

  it("an ordinary cell, or a lineage read for another file, keeps today's heading", async () => {
    await lang("en");
    const plain = "The cell that produced this version (the code that actually ran)";
    expect(heading(ORDINARY)).toBe(plain);
    expect(heading(JOB, "some-other-version")).toBe(plain);
    expect(heading({ ...DELEGATED, producer: { ...DELEGATED.producer, frame_id: "" } })).toBe(plain);
    await lang("zh");
    expect(heading(ORDINARY)).toBe("生成这个版本的单元（实际运行的代码）");
  });
});
