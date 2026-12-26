import { describe, expect, it } from "vitest";

import { renderMd, type MdRenderOptions } from "../features/md/render";
import { fc } from "./fc";

/**
 * Properties of the attributes the Markdown renderer writes
 * (`features/md/render.ts`): what a link target or an image's alt text holds
 * is text, whatever inline construct it is written with.
 */

/** The attribute text a browser reads back from an escaped attribute value. */
const unescapeAttr = (value: string): string =>
  value.replace(/&quot;/g, '"').replace(/&lt;/g, "<").replace(/&gt;/g, ">").replace(/&amp;/g, "&");

/** Every attribute name the renderer writes in a paragraph and its footnotes. */
const ATTRIBUTES = new Set([
  "href",
  "target",
  "rel",
  "class",
  "id",
  "alt",
  "src",
  "data-md-src",
  "data-md-fn",
  "data-display",
  "aria-label",
]);

const lower = (c: string | undefined): boolean => c !== undefined && c >= "a" && c <= "z";
const digit = (c: string | undefined): boolean => c !== undefined && c >= "0" && c <= "9";

/**
 * The tag at `html[at]`, read as one well-formed tag: `<` or `</`, a name of
 * lowercase letters and digits, then attributes, each a space, a name of
 * lowercase letters and dashes and a double-quoted value that holds no quote
 * and no angle bracket, then `>`. Its end and attribute names, or null where
 * the text does not read so. Read by hand, not with a tag-shaped regex, which
 * code scanning takes for an HTML filter; this only checks what the renderer
 * wrote.
 */
function readTag(html: string, at: number): { end: number; names: string[] } | null {
  let i = at + 1;
  if (html[i] === "/") i++;
  if (!lower(html[i])) return null;
  while (lower(html[i]) || digit(html[i])) i++;
  const names: string[] = [];
  while (html[i] === " ") {
    const start = ++i;
    while (lower(html[i]) || html[i] === "-") i++;
    if (i === start || html.slice(i, i + 2) !== '="') return null;
    names.push(html.slice(start, i));
    i += 2;
    while (i < html.length && html[i] !== '"' && html[i] !== "<" && html[i] !== ">") i++;
    if (html[i] !== '"') return null;
    i++;
  }
  return html[i] === ">" ? { end: i + 1, names } : null;
}

/**
 * The attribute names of every tag in `html`. Text is escaped, so a raw `<`
 * can only open a tag; one that does not read as a well-formed tag is an
 * attribute that ended early.
 */
function attributeNames(html: string): string[] {
  const names: string[] = [];
  let at = html.indexOf("<");
  while (at >= 0) {
    const tag = readTag(html, at);
    expect(tag, "a tag that does not parse, at: " + JSON.stringify(html.slice(at, at + 80))).not.toBeNull();
    if (!tag) break;
    names.push(...tag.names);
    at = html.indexOf("<", tag.end);
  }
  return names;
}

const mark = (open: number, index: number): string =>
  String.fromCharCode(open) + index + String.fromCharCode(open + 1);

/** Inline constructs the renderer draws as elements, each as written. */
const code = fc
  .constantFrom("c", "a b", '" onmouseover="alert(1)//', "x'y", "<b>", "f(x)", "a_b_c", "*x*")
  .map((body) => "`" + body + "`");
const math = fc.constantFrom("$x^2$", "$a_i$", "\\(a+b\\)", "$$E=mc^2$$", "\\[z\\]");
const note = fc.constant("[^n]");
const drawn = fc.oneof(code, math, note);

/** The renderer's own placeholder characters, written into the text by hand. */
const forged = fc.constantFrom(
  mark(0xe000, 0),
  mark(0xe002, 0),
  mark(0xe004, 0),
  mark(0xe006, 0),
  mark(0xe000, 7),
  mark(0xe002, 7),
  String.fromCharCode(0xe000),
);
const anyPiece = fc.oneof(drawn, forged, fc.constant('$x" onmouseover=alert(1) "$'));

const filler = fc.stringMatching(/^[A-Za-z0-9._~=-]{0,6}$/);
const linkBase = fc.constantFrom("https://x.org/", "/files/", "#sec-", "mailto:a@b.org?subject=");
const anyBase = fc.oneof(linkBase, fc.constantFrom("ftp://x.org/", "javascript:", "fig-", "./"));
const options = fc.constantFrom<MdRenderOptions>({}, { relativeImages: true }, { resources: "none" }, { math: false });

/** A document around the construct: a formula and a code span the forged markers can name, and the footnote's text. */
const page = (body: string): string => "Given $y$ and `z`, see " + body + " now.\n\n[^n]: the note";

describe("attributes written by the Markdown renderer", () => {
  /**
   * Rule: every tag the renderer writes is well formed and carries only the
   * renderer's own attributes, whatever a link target, an image target or an
   * alt text is written with: a code span, a formula, a footnote reference,
   * or the renderer's own placeholder characters.
   */
  it("keeps every tag well formed around a target or alt text holding an inline construct", async () => {
    await fc.assert(
      fc.property(
        anyBase,
        fc.array(fc.tuple(anyPiece, filler), { minLength: 1, maxLength: 3 }),
        fc.constantFrom("link", "image", "alt"),
        options,
        (base, pieces, form, opts) => {
          const inner = pieces.map(([piece, tail]) => piece + tail).join("");
          const body =
            form === "link"
              ? "[a](" + base + inner + ")"
              : form === "image"
                ? "![a](" + base + inner + ")"
                : "![a " + inner + "](" + (base.startsWith("https") ? base + "i.png" : "fig.png") + ")";
          for (const name of attributeNames(renderMd(page(body), opts))) expect(ATTRIBUTES).toContain(name);
        },
      ),
    );
  });

  /**
   * Rule: a link whose target is written with a code span, a formula or a
   * footnote reference points at that target as written, and the construct
   * is not drawn inside the attribute.
   */
  it("points a link at its target as written when the target holds an inline construct", async () => {
    await fc.assert(
      fc.property(
        linkBase,
        fc.array(fc.tuple(drawn, filler), { minLength: 1, maxLength: 3 }),
        (base, pieces) => {
          const target = base + pieces.map(([piece, tail]) => piece + tail).join("");
          const html = renderMd(page("[a](" + target + ")"));
          const anchors = [...html.matchAll(/<a href="([^"]*)" target="_blank" rel="noopener">a<\/a>/g)].map((m) =>
            unescapeAttr(m[1] || ""),
          );
          expect(anchors).toEqual([target]);
        },
      ),
    );
  });

  it("points a link at its target as written when a formula in the target holds a code span", () => {
    expect(renderMd("[a](https://x.org/$x_`i`$)")).toBe(
      '<p><a href="https://x.org/$x_`i`$" target="_blank" rel="noopener">a</a></p>',
    );
  });

  it("points a link at its target as written when a footnote reference in it holds a formula or a code span", () => {
    // The note's label is the placeholder that stands for the formula or the
    // code span, typed by hand: the one way such a reference finds a note.
    for (const [inner, label] of [["$z$", mark(0xe002, 0)], ["`z`", mark(0xe000, 0)]]) {
      expect(renderMd("[a](https://x.org/[^" + inner + "])\n\n[^" + label + "]: note")).toContain(
        '<p><a href="https://x.org/[^' + inner + ']" target="_blank" rel="noopener">a</a></p>',
      );
    }
  });

  it("writes an image's alt text as written when it holds a formula or a code span", () => {
    expect(renderMd('![growth $x^2$ and `a "b"`](https://x.org/i.png)')).toBe(
      '<p><img alt="growth $x^2$ and `a &quot;b&quot;`" src="https://x.org/i.png"></p>',
    );
  });
});
