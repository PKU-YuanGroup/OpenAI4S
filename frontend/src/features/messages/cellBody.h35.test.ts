/**
 * H-35: an opened cell card's code block has a header (language · environment
 * · Copy) and line numbers, and the output is a block of its own instead of
 * following a "----- output -----" rule.
 */
import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { setLang } from "../../i18n/runtime";
import { renderStoredCell } from "./cellCard";
import { messages, onEvent, setupTranscript, teardownTranscript, toolChunk } from "./fakeDom.testkit";

const CODE = "import pandas as pd\ndf = pd.read_csv('plate.csv')\nprint(df.shape)";

const card = (): HTMLElement => messages().querySelector(".activity") as HTMLElement;
const text = (selector: string): string | null => card().querySelector(selector)?.textContent ?? null;

beforeEach(async () => {
  await setupTranscript();
  vi.stubGlobal("fetch", vi.fn(async () => new Response("{}", { status: 404 })));
});

afterEach(async () => {
  teardownTranscript();
  await setLang("en");
});

describe("a cell card's code and output blocks (H-35)", () => {
  it("names the language and environment, numbers the code and gives the output its own block", () => {
    onEvent(toolChunk("⚙Load the plate\n", { cell_index: 1, producing_cell_id: "c-1", language: "python", kernel_id: "python — struct" }));
    // The divider split across two chunks still splits the blocks.
    onEvent(toolChunk(CODE + "\n----- out", { producing_cell_id: "c-1" }));
    onEvent(toolChunk("put -----\n(96, 4)\n", { producing_cell_id: "c-1" }));
    expect(text(".a-code .a-lang")).toBe("Python");
    expect(text(".a-code .oc-env-v")).toBe("struct");
    expect(text("pre.a-src")).toBe(CODE);
    expect(text(".a-gutter")).toBe("1\n2\n3");
    expect(card().querySelector(".a-gutter")?.getAttribute("aria-hidden")).toBe("true");
    expect(text("pre.a-out")).toBe("(96, 4)\n");
    expect((card().querySelector(".a-output") as HTMLElement).hidden).toBe(false);
    expect(card().textContent).not.toContain("----- output -----");
  });

  it("copies the code alone, without numbers or output", async () => {
    const writeText = vi.fn(async () => undefined);
    vi.stubGlobal("navigator", { clipboard: { writeText } });
    onEvent(toolChunk("⚙Load the plate\n", { cell_index: 1, producing_cell_id: "c-1", language: "python", kernel_id: "python" }));
    onEvent(toolChunk(CODE + "\n----- output -----\n(96, 4)\n", { producing_cell_id: "c-1" }));
    const button = card().querySelector(".a-copy") as HTMLElement & { onclick: () => Promise<void> };
    expect(button.textContent).toBe("Copy");
    expect(button.getAttribute("aria-label")).toBe("Copy the code");
    await button.onclick();
    expect(writeText).toHaveBeenCalledWith(CODE);
    expect(button.textContent).toBe("Copied");
    expect(text(".a-code .oc-env-v")).toBe("default");
  });

  it("reads the same on a reopened turn, in the UI language", async () => {
    await setLang("zh");
    renderStoredCell(
      {
        producing_cell_id: "c-2",
        cell_index: 2,
        origin: "agent",
        title: "Check",
        language: "r",
        kernel_id: "r — bioc",
        source: "x <- 1\nprint(x)",
        stdout: "[1] 1\n",
        status: "ok",
        started_at: 1_000,
        finished_at: 2_000,
      },
      messages(),
    );
    (card().querySelector(".a-head") as HTMLElement & { onclick: () => void }).onclick();
    expect(text(".a-code .a-lang")).toBe("R");
    expect(text(".a-code .oc-env-k")).toBe("环境");
    expect(text(".a-code .oc-env-v")).toBe("bioc");
    expect(text(".a-copy")).toBe("复制");
    expect(text(".a-out-head")).toBe("输出");
    expect(text("pre.a-src")).toBe("x <- 1\nprint(x)");
    expect(text(".a-gutter")).toBe("1\n2");
    expect(text("pre.a-out")).toBe("[1] 1\n");
  });

  it("gives a sub-agent's card no code block: its stream is all output", () => {
    onEvent(toolChunk("◆ Reviewer\n", {}));
    onEvent(toolChunk("checked 3 claims\n", {}));
    expect(card().querySelector(".a-code")).toBeNull();
    expect(text("pre.a-out")).toBe("checked 3 claims\n");
  });

  it("draws the code in the dark code window's own colours, so it reads", () => {
    // `.os-code` is the dark window (style.css): text in the page's ink
    // colours is dark on dark. The code, its numbers and Copy use its tokens.
    const css = readFileSync(join(dirname(fileURLToPath(import.meta.url)), "messages.css"), "utf8").replace(/\s+/g, " ");
    const rule = (selector: string): string => {
      const at = css.lastIndexOf(selector + " {");
      return at < 0 ? "" : css.slice(at, css.indexOf("}", at));
    };
    expect(rule(".activity .a-code .a-lines > pre.a-src")).toContain("color: var(--on-dark)");
    expect(rule(".activity .a-code .a-lines")).toContain("background: var(--dark-soft)");
    expect(rule(".activity .a-code .a-lines > .a-gutter")).toContain("color: var(--on-dark-soft)");
    expect(rule(".activity .a-code .a-copy")).toContain("color: var(--on-dark-soft)");
    for (const selector of [".activity .a-code .a-lines > pre.a-src", ".activity .a-code .a-lines > .a-gutter", ".activity .a-code .a-copy"]) {
      expect(rule(selector), selector).not.toMatch(/var\(--text-\d00\)/);
    }
  });
});
