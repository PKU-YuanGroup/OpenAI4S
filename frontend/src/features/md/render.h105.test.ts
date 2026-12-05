import { afterEach, describe, expect, it, vi } from "vitest";
import { bindFootnoteLinks, resetFootnoteBinding } from "./footnotes";
import { renderMd } from "./render";

const ids = (html: string): string[] => Array.from(html.matchAll(/\sid="([^"]+)"/g), (m) => m[1] || "");

/** What a reader sees of rendered markup: what lies outside its tags. */
function outsideTags(html: string): string {
  let text = "";
  let at = 0;
  for (let open = html.indexOf("<"); open !== -1; open = html.indexOf("<", at)) {
    const close = html.indexOf(">", open);
    if (close === -1) break;
    text += html.slice(at, open);
    at = close + 1;
  }
  return text + html.slice(at);
}

/** H-105: `[^1]` and `[^1]: …` render as a reference and a note, not as source. */
describe("GFM footnotes (H-105)", () => {
  it("turns a reference into a numbered link and lists the note at the end", () => {
    const html = renderMd("The rate rose[^1].\n\n[^1]: Measured at 37 °C.");
    expect(html).not.toContain("[^1]");
    const ref = /<a class="md-fn-link" href="#(md-fn-\d+-1)" data-md-fn="\1" id="(md-fnref-\d+-1)">1<\/a>/.exec(html);
    expect(ref).not.toBeNull();
    expect(html).toMatch(/^<p>The rate rose<sup class="md-fnref"><a class="md-fn-link"[^>]*>1<\/a><\/sup>\.<\/p>/);
    // The note carries the id the reference points at, and links back to it.
    expect(html).toContain('<li id="' + ref![1] + '">Measured at 37 °C.');
    expect(html).toContain(
      '<a class="md-fn-link md-fn-back" href="#' + ref![2] + '" data-md-fn="' + ref![2] + '" aria-label="',
    );
    expect(html).toMatch(/<section class="md-footnotes" aria-label="[^"]+"><ol><li /);
    expect(html).toMatch(/">↩<\/a><\/li><\/ol><\/section>$/);
  });

  it("numbers notes by first reference, reuses a number, and matches labels case-insensitively", () => {
    const html = renderMd(
      ["A[^beta] then B[^Alpha] and A again[^BETA].", "", "[^alpha]: first defined", "[^beta]: second defined"].join(
        "\n",
      ),
    );
    const numbers = Array.from(html.matchAll(/<sup class="md-fnref"><a[^>]*>(\d+)<\/a><\/sup>/g), (m) => m[1]);
    expect(numbers).toEqual(["1", "2", "1"]);
    const notes = html.slice(html.indexOf("<section"));
    expect(notes.indexOf("second defined")).toBeLessThan(notes.indexOf("first defined"));
    // One element per id: the second reference to note 1 carries no id.
    const all = ids(html);
    expect(new Set(all).size).toBe(all.length);
  });

  it("leaves an undefined reference as text and drops an unreferenced note", () => {
    const html = renderMd("See[^missing] here.\n\n[^unused]: never cited");
    expect(html).toBe("<p>See[^missing] here.</p>");
  });

  it("never reads a definition inside a code fence, and keeps code spans literal", () => {
    const html = renderMd(["```", "[^1]: not a note", "```", "", "Use `[^1]` literally."].join("\n"));
    expect(outsideTags(html)).toContain("[^1]: not a note");
    expect(html).toContain("<code>[^1]</code>");
    expect(html).not.toContain("md-footnotes");
  });

  it("keeps the paragraphs around a definition apart and folds its continuation lines", () => {
    const html = renderMd(["Before[^n].", "[^n]: first line", "    second line", "", "After."].join("\n"));
    expect(html).toContain("<p>Before<sup");
    expect(html).toContain("<p>After.</p>");
    expect(html).toMatch(/<li id="md-fn-\d+-1">first line second line/);
  });

  it("escapes the note's text and renders its inline markup", () => {
    const html = renderMd('x[^1]\n\n[^1]: <img src=x onerror="alert(1)"> **bold**');
    expect(html).not.toMatch(/<img\b/);
    expect(html).toContain("&lt;img");
    expect(html).toContain("<strong>bold</strong>");
  });

  it("gives every render its own ids, so two answers never collide", () => {
    const a = ids(renderMd("x[^1]\n\n[^1]: a"));
    const b = ids(renderMd("x[^1]\n\n[^1]: a"));
    expect(a.length).toBeGreaterThan(0);
    expect(a.some((id) => b.includes(id))).toBe(false);
  });

  it("produces no anchor in the notebook-only mode", () => {
    const html = renderMd("x[^1]\n\n[^1]: note", { resources: "none" });
    expect(html).not.toContain("<a");
    expect(html).toContain('<sup class="md-fnref">1</sup>');
    expect(html).toMatch(/<li id="md-fn-\d+-1">note<\/li>/);
  });

  it("leaves a document without footnotes byte for byte as before", () => {
    expect(renderMd("plain *text*\n\n- a\n- b")).toBe("<p>plain <em>text</em></p><ul><li>a</li><li>b</li></ul>");
  });
});

describe("footnote links (H-105)", () => {
  afterEach(() => {
    resetFootnoteBinding();
    vi.unstubAllGlobals();
  });

  type Handler = (event: unknown) => void;
  const bind = (): Handler => {
    let handler: Handler | null = null;
    bindFootnoteLinks({ addEventListener: (_type: string, fn: Handler) => (handler = fn) } as never);
    return (event) => handler?.(event);
  };

  it("scrolls to the note instead of navigating to the fragment", () => {
    const note = {
      attrs: {} as Record<string, string>,
      scrolled: false,
      focused: false,
      hasAttribute(name: string) {
        return name in this.attrs;
      },
      setAttribute(name: string, value: string) {
        this.attrs[name] = value;
      },
      scrollIntoView() {
        this.scrolled = true;
      },
      focus() {
        this.focused = true;
      },
    };
    vi.stubGlobal("document", { getElementById: (id: string) => (id === "md-fn-9-1" ? note : null) });
    const link = { getAttribute: (name: string) => (name === "data-md-fn" ? "md-fn-9-1" : null) };
    const click = bind();
    const event = {
      target: { closest: (sel: string) => (sel === "a.md-fn-link[href]" ? link : null) },
      preventDefault: vi.fn(),
    };
    click(event);
    expect(event.preventDefault).toHaveBeenCalled();
    expect(note.scrolled).toBe(true);
    expect(note.focused).toBe(true);
    expect(note.attrs.tabindex).toBe("-1");
  });

  it("leaves other clicks, and a footnote whose target is gone, to the browser", () => {
    vi.stubGlobal("document", { getElementById: () => null });
    const click = bind();
    const other = { target: { closest: () => null }, preventDefault: vi.fn() };
    click(other);
    expect(other.preventDefault).not.toHaveBeenCalled();
    const link = { getAttribute: () => "md-fn-1-1" };
    const missing = { target: { closest: () => link }, preventDefault: vi.fn() };
    click(missing);
    expect(missing.preventDefault).not.toHaveBeenCalled();
  });
});
