import { readFileSync } from "node:fs";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { abortPreviewReads, setArtifactsFetch } from "./api";
import { filesT } from "./copy";
import { renderTextArtifact } from "./renderers";
import { lineCount, numberSourceLines } from "./source-lines";
import { asElement, stubDocument, stubRoot, StubNode } from "./viewer-dom-stub";

/** H-101: the text and code viewer numbers its lines and can go to line N. */
describe("numbered source (H-101)", () => {
  const settle = () => new Promise<void>((resolve) => setTimeout(resolve, 0));

  beforeEach(() => {
    abortPreviewReads();
    vi.stubGlobal("document", stubDocument());
  });
  afterEach(() => {
    setArtifactsFetch(null);
    abortPreviewReads();
    vi.unstubAllGlobals();
  });

  async function view(filename: string, text: string): Promise<StubNode> {
    setArtifactsFetch(async () => new Response(text));
    const root = stubRoot();
    renderTextArtifact(asElement(root), { id: "t", filename }, "/api/v1/artifacts/t");
    for (let i = 0; i < 3; i++) await settle();
    return root;
  }
  const gutter = (root: StubNode) => root.querySelector(".renderer-gutter")!;
  const source = (root: StubNode) => root.querySelector("pre")!;

  it("numbers every line of a log beside, not inside, the copied text", async () => {
    const log = Array.from({ length: 600 }, (_, i) => `step ${i + 1} ok`).join("\n") + "\n";
    const root = await view("run.log", log);
    const numbers = gutter(root).textContent.split("\n");
    expect(numbers).toHaveLength(600);
    expect(numbers[0]).toBe("1");
    expect(numbers[599]).toBe("600");
    // What a reader selects and copies is the file, byte for byte.
    expect(source(root).textContent).toBe(log);
    expect(source(root).contains(gutter(root))).toBe(false);
    expect(gutter(root).getAttribute("aria-hidden")).toBe("true");
    expect(gutter(root).parentNode).toBe(source(root).parentNode);
  });

  it("numbers highlighted code too", async () => {
    const script = "import numpy as np\n\ndef f(x):\n    return x * 2\n";
    const root = await view("script.py", script);
    expect(source(root).className).toBe("renderer-source renderer-code");
    expect(source(root).innerHTML).toContain("tok-");
    expect(gutter(root).textContent).toBe("1\n2\n3\n4");
  });

  it("goes to line N, and says when there is no such line", async () => {
    vi.stubGlobal("getComputedStyle", () => ({ lineHeight: "20px", paddingTop: "16px" }));
    const root = await view("notes.txt", "a\nb\nc\nd\n");
    const input = root.querySelector("input") as StubNode & { onkeydown: (e: unknown) => void };
    const go = root.querySelectorAll("button").find((b) => b.textContent === filesT("viewer.text.go"))!;
    const mark = root.querySelector(".renderer-line-mark")!;
    const status = root.querySelector(".renderer-goto-status")!;
    expect(input.getAttribute("aria-label")).toBe(filesT("viewer.text.lineNumber"));

    input.value = "3";
    go.dispatch("click");
    expect(mark.hidden).toBe(false);
    expect(mark.style.top).toBe("56px");
    expect(mark.style.height).toBe("20px");
    expect(mark.scrolledTo).toBe(true);
    expect(status.textContent).toBe(filesT("viewer.text.lineShown", "3"));

    input.value = "9";
    go.dispatch("click");
    expect(mark.hidden).toBe(true);
    expect(status.textContent).toBe(filesT("viewer.text.lineOutOfRange", "9", "4"));

    input.value = "1";
    const prevent = vi.fn();
    input.onkeydown({ key: "Enter", preventDefault: prevent });
    expect(prevent).toHaveBeenCalled();
    expect(mark.style.top).toBe("16px");
  });

  it("renumbers when the complete text replaces the preview", () => {
    const container = stubRoot();
    const pre = new StubNode("pre");
    const update = numberSourceLines(asElement(container), asElement(pre));
    update("one\ntwo");
    expect(container.querySelector(".renderer-gutter")!.textContent).toBe("1\n2");
    update("one\ntwo\nthree\nfour\n");
    expect(container.querySelector(".renderer-gutter")!.textContent).toBe("1\n2\n3\n4");
    expect((container.querySelector("input") as unknown as { max: string }).max).toBe("4");
  });

  it("counts lines the way an editor does", () => {
    expect(lineCount("")).toBe(1);
    expect(lineCount("a")).toBe(1);
    expect(lineCount("a\n")).toBe(1);
    expect(lineCount("a\nb")).toBe(2);
    expect(lineCount("a\n\n")).toBe(2);
  });

  it("gives the gutter and the source one set of line metrics", () => {
    // In the workbench `.viewer-body pre` restyles the source; a gutter with
    // its own metrics drifted a pixel a line (seen in the browser).
    const css = readFileSync(new URL("./source-lines.css", import.meta.url), "utf8");
    const shared = /\.renderer-lines > \.renderer-gutter,\s*\.renderer-lines > pre\.renderer-source \{([^}]*)\}/.exec(css);
    for (const property of ["font-family", "font-size", "line-height", "padding-top", "padding-bottom"]) {
      expect(shared?.[1]).toContain(property);
    }
    const own = /\.renderer-lines > \.renderer-gutter \{([^}]*)\}/.exec(css)?.[1] ?? "";
    expect(own).not.toMatch(/font|line-height|padding-top|padding-bottom|padding:/);
  });

  it("keeps the gutter out of every selection", () => {
    const css = readFileSync(new URL("./source-lines.css", import.meta.url), "utf8");
    const rule = /\.renderer-gutter \{([^}]*)\}/.exec(css);
    expect(rule?.[1]).toContain("user-select: none");
  });
});
