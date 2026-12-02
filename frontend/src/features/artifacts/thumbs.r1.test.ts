import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { LANG, setLang } from "../../i18n/runtime";
import { resetStoreFields } from "../../stores/signal-field";
import { setArtifactsFetch } from "./api";
import { pdfSiblingImage, pruneThumbReads, tileThumb } from "./thumbs";
import type { ArtifactRow } from "./types";

/**
 * R1-UIB-3: a Markdown card filtered pictures out of the excerpt with one
 * regex pass, then rendered it in the default mode, which turns any
 * `![alt](https://…)` left over into an <img>. Taking one picture out could
 * join the text around it into another one.
 */

class Node {
  children: Node[] = [];
  className = "";
  textContent = "";
  title = "";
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
const settle = async (rounds = 6) => {
  for (let i = 0; i < rounds; i++) await new Promise<void>((resolve) => setTimeout(resolve, 0));
};

describe("a Markdown card loads nothing (R1-UIB-3)", () => {
  let body: string;

  beforeEach(() => {
    resetStoreFields();
    vi.stubGlobal("document", { createElement: () => new Node() });
    setArtifactsFetch(async () => new Response(body));
  });
  afterEach(() => {
    pruneThumbReads();
    setArtifactsFetch(null);
    vi.unstubAllGlobals();
    resetStoreFields();
  });

  it("renders no picture, even one the picture filter's own removal put together", async () => {
    body = [
      "# Notes",
      "",
      // Removing `![](z)` leaves `![pic](https://…)`.
      "!![](z)[pic](https://example.invalid/md-thumb.png)",
      "",
      "See [the site](https://example.invalid/page) and $x^2$.",
      "",
    ].join("\n");
    const tile = tileThumb({ id: "m", filename: "notes.md", content_type: "text/markdown", version_id: "v1" });
    await settle();
    const box = walk(tile as unknown as Node).find((node) => node.className === "md-thumb");
    expect(box).toBeTruthy();
    expect(box!.html).toContain("<h1");
    expect(box!.html).not.toContain("<img");
    expect(box!.html).not.toContain("src=");
    // A link is its text; nothing in the card takes a click.
    expect(box!.html).not.toContain("<a");
    expect(box!.html).toContain("the site");
    // Math still renders as on every other surface (H-36).
    expect(box!.html).toContain("md-math");
  });
});

/**
 * R1-UIB-8: a data card whose shape cannot be read (a JSON value that is not
 * a table, an empty CSV, a failed read) was labelled with the fixed English
 * word "data", in the Chinese UI too.
 */
describe("a data card without a shape speaks the page language (R1-UIB-8)", () => {
  let status: number;
  let body: string;
  const before = LANG;

  beforeEach(() => {
    resetStoreFields();
    status = 200;
    setArtifactsFetch(async () => new Response(body, { status }));
  });
  afterEach(async () => {
    pruneThumbReads();
    setArtifactsFetch(null);
    vi.unstubAllGlobals();
    resetStoreFields();
    await setLang(before);
  });

  const label = async (name: string, version: string): Promise<string[]> => {
    const tile = tileThumb({ id: version, filename: name, content_type: "application/json", version_id: version });
    await settle();
    const col = walk(tile as unknown as Node).find((node) => node.className === "col");
    expect(col).toBeTruthy();
    return col!.children.map((node) => node.textContent).filter(Boolean);
  };

  it.each([
    ["zh", "a JSON value that is not a table", 200, "{\"a\": {\"b\": 1}}", "数据"],
    ["zh", "a failed read", 500, "", "数据"],
    ["en", "a JSON value that is not a table", 200, "{\"a\": {\"b\": 1}}", "data"],
  ] as const)("%s: %s", async (lang, _what, code, text, expected) => {
    // The language first: switching repaints the real document.
    await setLang(lang);
    vi.stubGlobal("document", { createElement: () => new Node() });
    status = code;
    body = text;
    expect(await label("lies.json", `v-${lang}-${code}`)).toEqual([expected]);
  });
});

describe("a PDF card's same-named image (R1-UIB-19)", () => {
  // In the browser: a Cell saved gone.png and gone.pdf, the next Cell deleted
  // gone.png; the session's file area left gone.png out, but gone.pdf's card
  // still showed its (green) picture.
  const row = (id: string, filename: string, extra: Partial<ArtifactRow> = {}): ArtifactRow => ({
    id,
    filename,
    root_frame_id: "f-1",
    version_id: "v-" + id,
    ...extra,
  });
  const pdf = row("a-pdf", "gone.pdf", { exists: true });

  it("is not an image the agent deleted, even where another listing does not say so", () => {
    const deleted = row("a-png", "gone.png", { exists: false });
    // The session listing marks it; the project index row of the same file has no `exists`.
    const indexed = row("a-png", "gone.png");
    expect(pdfSiblingImage(pdf, [deleted])).toBeNull();
    expect(pdfSiblingImage(pdf, [deleted, indexed])).toBeNull();
    expect(pdfSiblingImage(pdf, [indexed, deleted])).toBeNull();
  });

  it("is still an image that is there, or of unknown state", () => {
    const there = row("a-png", "gone.png", { exists: true });
    expect(pdfSiblingImage(pdf, [there])).toBe(there);
    const unknown = row("a-png", "gone.png");
    expect(pdfSiblingImage(pdf, [unknown])).toBe(unknown);
    // Another deleted file does not hide this one.
    expect(pdfSiblingImage(pdf, [row("a-x", "other.png", { exists: false }), there])).toBe(there);
  });
});
