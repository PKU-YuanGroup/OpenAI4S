import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { LANG, setLang } from "../../i18n/runtime";
import { resetStoreFields } from "../../stores/signal-field";
import { setArtifactsFetch } from "./api";
import { pruneThumbReads, tileThumb } from "./thumbs";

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
