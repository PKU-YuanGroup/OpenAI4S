import { afterEach, describe, expect, it } from "vitest";

import { setBasePathForTests } from "../base-path";
import { esc } from "../features/md/esc";
import { renderMd, type MdRenderOptions } from "../features/md/render";
import { fc } from "./fc";

/**
 * Properties of the Markdown renderer (`features/md/render.ts`), the one
 * function every conversation surface, preview card and file viewer draws
 * Markdown through.
 */

afterEach(() => setBasePathForTests(null));

const count = (text: string, part: string): number => text.split(part).length - 1;

/** The attribute text a browser reads back from an escaped attribute value. */
const unescapeAttr = (value: string): string =>
  value.replace(/&quot;/g, '"').replace(/&lt;/g, "<").replace(/&gt;/g, ">").replace(/&amp;/g, "&");

const word = fc.stringMatching(/^[A-Za-z][a-z]{0,7}$/);
const cjkWord = fc.constantFrom("队列", "临床", "标志物", "设", "为变量", "样本");

// ---------------------------------------------------------------------------
// Inline TeX: which `$` opens and closes a formula.

/** Prose dollars the fixes named: prices, price ranges, shell variables, R accessors. */
const proseDollar = fc.oneof(
  fc.tuple(fc.integer({ min: 0, max: 9999 }), fc.boolean()).map(([n, cents]) => "$" + n + (cents ? ".50" : "")),
  fc.tuple(fc.integer({ min: 1, max: 99 }), fc.integer({ min: 100, max: 999 })).map(([a, b]) => `$${a}-$${b}`),
  // Names start with a letter: `$_` and PHP's `$_GET` are left out (a leading
  // `_` is TeX's subscript mark, which `H$_2$O` needs).
  fc.stringMatching(/^[A-Za-z][A-Z0-9_]{0,7}$/).map((name) => "$" + name),
  fc.tuple(fc.stringMatching(/^[A-Z][A-Z]{1,5}$/), fc.stringMatching(/^[A-Z][A-Z]{1,5}$/)).map(
    ([a, b]) => `$${a}/$${b}`,
  ),
  fc.tuple(fc.stringMatching(/^[A-Z]{2,5}$/), fc.stringMatching(/^[a-z]{1,4}$/)).map(
    ([v, dir]) => `PATH=$${v}/${dir}:$PATH`,
  ),
  fc.tuple(fc.stringMatching(/^[a-z]$/), fc.stringMatching(/^[a-z]$/)).map(([a, b]) => `echo $${a}$${b}`),
  // The braced form, alone, in a path, and after an unbraced one.
  fc.stringMatching(/^[A-Za-z_][A-Za-z0-9_]{0,7}$/).map((name) => "${" + name + "}"),
  fc.tuple(fc.stringMatching(/^[A-Z]{2,5}$/), fc.stringMatching(/^[a-z]{1,4}$/)).map(
    ([v, dir]) => "export PATH=${" + v + "}/" + dir + ":${PATH}",
  ),
  fc.tuple(fc.stringMatching(/^[A-Z]{2,5}$/), fc.stringMatching(/^[a-z]{1,4}$/)).map(
    ([v, dir]) => "PATH=$PATH:${" + v + "}/" + dir,
  ),
  fc.tuple(
    fc.constantFrom("df", "res", "fit1", "summary(m)", "x[[1]]", "obj_2"),
    fc.stringMatching(/^[a-z][A-Za-z0-9.]{0,9}$/),
  ).map(([obj, field]) => `${obj}$${field}`),
);

type Piece = { text: string; tex: string | null };

const texBody = fc.constantFrom("\\mu", "^\\circ", "_2", "_{50}", "\\Delta", "x^2", "E = mc^2", "\\alpha + \\beta", "^2");
const texAfter = fc.constantFrom("", "M", "C", "O", "Ct", "th", "-value", ",", ".", " units");

/** A formula a scientist writes: TeX of its own, then perhaps a unit, an element or an ordinal. */
const formula = fc.tuple(texBody, texAfter).map(([tex, after]): Piece => ({ text: "$" + tex + "$" + after, tex }));

/** The same, written straight onto a symbol or number: `H$_2$O`, `37$^\circ$C`, `IC$_{50}$`. */
const attachedFormula = fc
  .tuple(fc.constantFrom("\\mu", "^\\circ", "_2", "_{50}", "\\Delta", "^2"), texAfter, fc.constantFrom("H", "IC", "37", "CO", "R"))
  .map(([tex, after, before]): Piece => ({ text: before + "$" + tex + "$" + after, tex }));

const prosePiece = fc.oneof(
  proseDollar.map((text): Piece => ({ text, tex: null })),
  word.map((text): Piece => ({ text, tex: null })),
  cjkWord.map((text): Piece => ({ text, tex: null })),
);

describe("inline TeX in conversation prose", () => {
  /**
   * Rule: prices, shell variables and R's `$` stay text with every dollar
   * kept and never pair with a formula's `$`, while a formula with TeX of its
   * own renders even when it is written straight onto a symbol or a unit, an
   * element or an ordinal is written straight after it.
   * Generalises: 4dbe4f851, 1557b473c
   */
  it("renders exactly the formulas, and keeps every prose dollar", async () => {
    await fc.assert(
      fc.property(
        // Formulas, also written straight onto a symbol, beside prices, shell
        // variables and R's `$` in one paragraph.
        fc.array(fc.oneof(prosePiece, formula, attachedFormula), { minLength: 1, maxLength: 10 }),
        fc.constantFrom(" ", ", ", "; "),
        (pieces, sep) => {
          const text = pieces.map((p) => p.text).join(sep);
          const html = renderMd(text);
          const found = [...html.matchAll(/<span class="md-math" data-display="0">(.*?)<\/span>/g)].map((m) => m[1]);
          const wanted = pieces.filter((p) => p.tex !== null).map((p) => esc(p.tex));
          expect(found).toEqual(wanted);
          expect(count(html, "md-math")).toBe(wanted.length);
          const proseDollars = pieces.filter((p) => p.tex === null).reduce((n, p) => n + count(p.text, "$"), 0);
          expect(count(html, "$")).toBe(proseDollars);
        },
      ),
    );
  });

  // A price's `$` scans on to the next `$`. When that one is a formula's
  // opener written straight onto a symbol (`H$_2$O`), a non-space precedes it,
  // but the `_`, `^` or `\` after it starts TeX: it never closes the price, so
  // the price stays text and the formula renders.
  it("keeps a price out of an attached formula later in the line ($5 … H$_2$O)", () => {
    const html = renderMd("The $5 kit measures H$_2$O hardness.");
    expect([...html.matchAll(/<span class="md-math" data-display="0">(.*?)<\/span>/g)].map((m) => m[1])).toEqual(["_2"]);
    expect(count(html, "$")).toBe(1);
  });

  // A shell variable in braces is text: its `$` neither opens a formula nor
  // closes one, though `{` is one of the marks `closesMath` takes for TeX.
  it("keeps a braced shell variable as text (${HOME}/bin:${PATH})", () => {
    const text = "export PATH=${HOME}/bin:${PATH}";
    const html = renderMd(text);
    expect(html).not.toContain("md-math");
    expect(count(html, "$")).toBe(2);
  });
});

// ---------------------------------------------------------------------------
// The renderer's own placeholder characters, typed by hand.

/** The private-use characters `mdInline` marks what it takes out of the text with. */
const MARKERS = Array.from({ length: 10 }, (_, i) => String.fromCharCode(0xe000 + i));

/** The same text with private-use characters the renderer has no use for in their place. */
const unmarked = (text: string): string =>
  text.replace(/[\ue000-\ue009]/g, (c) => String.fromCharCode(c.charCodeAt(0) + 0xf0));

/** A placeholder as the renderer writes one, or a marker character alone. */
const typedMarker = fc.oneof(
  fc.tuple(fc.constantFrom(0, 2, 4, 6, 8), fc.nat({ max: 3 })).map(([at, k]) => MARKERS[at] + String(k) + MARKERS[at + 1]),
  fc.constantFrom(...MARKERS),
);

const markedText = fc
  .array(fc.oneof(typedMarker, typedMarker, word, fc.constantFrom("a_b_c", "*i*", " ", "$", "`")), { minLength: 1, maxLength: 6 })
  .map((parts) => parts.join(""));

const markedInline = fc.oneof(
  markedText,
  markedText.map((text) => "`" + text + "`"),
  markedText.map((text) => "$x" + text + "y$"),
  markedText.map((text) => "\\(" + text + "\\)"),
  markedText.map((text) => "**" + text + "**"),
  markedText.map((text) => "[" + text + "](https://x.org/" + text.replace(/\s/g, "") + ")"),
  markedText.map((text) => "![" + text + "](fig" + text.replace(/\s/g, "") + ".png)"),
  fc.constantFrom("[^n]", "[^n\ue002]", "`c`", "$x^2$"),
);

describe("the renderer's placeholder characters", () => {
  /**
   * Rule: they mean nothing in the text. A document that holds them, alone or
   * as a placeholder typed by hand, in prose, code, a formula, a link, an image
   * or a footnote, renders as it does with other private-use characters in
   * their place: nothing is given back that the text did not hold there.
   */
  it("are drawn as the text holds them", async () => {
    await fc.assert(
      fc.property(
        fc.array(markedInline, { minLength: 1, maxLength: 5 }),
        fc.constantFrom("", "# ", "- ", "> ", "| a |\n| - |\n| "),
        fc.constantFrom<MdRenderOptions>({}, { relativeImages: true }, { resources: "none" }, { math: false }),
        (parts, block, options) => {
          const text = block + "`z` and $y$, " + parts.join(" ") + "\n\n[^n]: `k` " + parts[0] + "\n[^n\ue002]: other";
          const draw = (source: string): string => renderMd(source, options).replace(/(md-fn(?:ref)?)-\d+-/g, "$1-");
          expect(unmarked(draw(text))).toBe(draw(unmarked(text)));
        },
      ),
    );
  });

  it("do not multiply: a few hundred characters stay a few hundred", () => {
    const code = "\ue0000\ue001".repeat(60);
    const html = renderMd("`" + "\ue0020\ue003".repeat(60) + "` $x" + code + "$ " + code);
    expect(html.length).toBeLessThan(1000);
  });
});

// ---------------------------------------------------------------------------
// Emphasis inside a word.

const letterWord = fc.oneof(
  fc.constantFrom("队列", "临床", "标志物", "数据", "αβγ", "данные", "δοκιμή", "데이터", "サンプル", "نتائج", "שלום"),
  fc.stringMatching(/^[a-z0-9]{1,6}$/),
  // macOS writes file names decomposed: a letter then its combining accent.
  fc.constantFrom("café", "résumé", "naïve", "Zürich"),
);

describe("underscores inside a word", () => {
  /**
   * Rule: an underscore with a letter or digit of any script on both sides
   * never opens or closes emphasis, and every underscore stays on screen.
   * Generalises: a10df8eb3
   */
  it("never turns intraword underscores into emphasis", async () => {
    await fc.assert(
      fc.property(
        fc.array(letterWord, { minLength: 2, maxLength: 6 }),
        fc.array(fc.constantFrom("_", "__"), { minLength: 5, maxLength: 5 }),
        fc.constantFrom("", ".csv", ".tsv"),
        (words, joins, ext) => {
          let name = words[0] || "";
          for (let i = 1; i < words.length; i++) name += (joins[i - 1] || "_") + words[i];
          const text = "File " + name + ext + " is ready.";
          const html = renderMd(text);
          expect(html).not.toMatch(/<(em|strong)>/);
          expect(count(html, "_")).toBe(count(text, "_"));
        },
      ),
    );
  });
});

// ---------------------------------------------------------------------------
// Nesting.

describe("deeply nested quotes and lists", () => {
  /**
   * Rule: however deep a blockquote or list nests, rendering returns (never a
   * RangeError), stops nesting at 32 levels, and keeps every line's text.
   * Generalises: 8f9e7f157
   */
  it("bounds the nesting and drops no text", async () => {
    await fc.assert(
      fc.property(
        fc.oneof(
          fc.record({ kind: fc.constant("quote" as const), depth: fc.integer({ min: 0, max: 15000 }) }),
          fc.record({ kind: fc.constant("list" as const), depth: fc.integer({ min: 1, max: 1500 }) }),
        ),
        ({ kind, depth }) => {
          if (kind === "quote") {
            const html = renderMd(">".repeat(depth) + " deepest");
            expect(count(html, "<blockquote>")).toBe(Math.min(depth, 32));
            expect(count(html, "deepest")).toBe(1);
            return;
          }
          const lines = Array.from({ length: depth }, (_, i) => " ".repeat(2 * i) + "- item" + i);
          const html = renderMd(lines.join("\n"));
          expect(count(html, "<ul>")).toBeLessThanOrEqual(33);
          expect(count(html, "<ul>")).toBe(Math.min(depth, 33));
          for (let i = 0; i < depth; i += Math.max(1, Math.floor(depth / 50))) {
            expect(html).toContain(">item" + i + "<");
          }
        },
      ),
    );
  });

  // An item indented less than the sibling list before it but more than its
  // parent joins that deeper list, as CommonMark reads it: it and every item
  // after it stay in the tree (they used to vanish).
  it("keeps a list item indented between two levels", () => {
    const html = renderMd("1. step one\n      - detail\n   - other detail\n2. step two");
    expect(html).toBe(
      "<ol><li>step one<ul><li>detail</li><li>other detail</li></ul></li><li>step two</li></ol>",
    );
  });
});

// ---------------------------------------------------------------------------
// Task lists.

const taskItem = fc.record({
  marker: fc.constantFrom("[ ] ", "[x] ", "[X] ", "", "[y] "),
  /** Spaces before the bullet: any, also between two levels already open. */
  indent: fc.nat({ max: 9 }),
  bullet: fc.constantFrom("-", "*", "+", "1.", "2)"),
  text: word,
});

describe("GFM task lists", () => {
  /**
   * Rule: each `[ ]` / `[x]` item becomes exactly one checkbox, ticked as
   * written, every checkbox the renderer draws is disabled, and however the
   * items are indented each one is one list entry (none is dropped).
   * Generalises: 1482b166e
   */
  it("draws one disabled checkbox per task item", async () => {
    await fc.assert(
      fc.property(fc.array(taskItem, { minLength: 1, maxLength: 12 }), fc.boolean(), (items, quoted) => {
        const lines = items.map((item) => " ".repeat(item.indent) + item.bullet + " " + item.marker + item.text);
        const src = lines.map((line) => (quoted ? "> " + line : line)).join("\n");
        const html = renderMd(src);
        const tasks = items.filter((item) => /^\[[ xX]\] $/.test(item.marker));
        expect(count(html, "<li")).toBe(items.length);
        const boxes = html.match(/<input\b[^>]*>/g) || [];
        expect(boxes.length).toBe(tasks.length);
        for (const box of boxes) {
          expect(box).toMatch(/^<input type="checkbox" class="md-task-box" disabled( checked)?>$/);
        }
        expect(boxes.filter((box) => box.includes(" checked")).length).toBe(
          tasks.filter((item) => item.marker !== "[ ] ").length,
        );
      }),
    );
  });
});

// ---------------------------------------------------------------------------
// Footnotes.

// `*`, `_`, `~`, `$`, backticks and backslashes are left out: in an undefined
// reference they are ordinary inline Markdown, not part of a label.
const label = fc.stringMatching(/^[A-Za-z0-9"'<>&.^#!?:;,é中文-]{1,6}$/);

describe("GFM footnotes", () => {
  /**
   * Rule: a reference to a defined note becomes a link whose target id is on
   * the page, ids are unique, notes are numbered by first reference, and a
   * reference to an undefined note stays as written.
   * Generalises: 80dd47fbf
   */
  it("links every defined reference to its note", async () => {
    await fc.assert(
      fc.property(
        fc.uniqueArray(label, { minLength: 1, maxLength: 6, selector: (l) => l.toLowerCase() }),
        fc.array(fc.nat(), { minLength: 1, maxLength: 10 }),
        fc.array(fc.boolean(), { minLength: 6, maxLength: 6 }),
        (labels, refPicks, definedFlags) => {
          const defined = labels.filter((_, i) => definedFlags[i]);
          const refs = refPicks.map((n) => labels[n % labels.length] as string);
          const body = "Lead " + refs.map((l, i) => "w" + i + "[^" + l + "]").join(" ") + " end.";
          const defs = defined.map((l, i) => "[^" + l + "]: note number " + i);
          const html = renderMd([body, "", ...defs].join("\n"));

          const definedKeys = new Set(defined.map((l) => l.toLowerCase()));
          const order: string[] = [];
          const wantNumbers: number[] = [];
          for (const l of refs) {
            const key = l.toLowerCase();
            if (!definedKeys.has(key)) continue;
            if (!order.includes(key)) order.push(key);
            wantNumbers.push(order.indexOf(key) + 1);
          }
          const numbers = [...html.matchAll(/<sup class="md-fnref"><a [^>]*>(\d+)<\/a><\/sup>/g)].map((m) => Number(m[1]));
          expect(numbers).toEqual(wantNumbers);

          const ids = [...html.matchAll(/\sid="([^"]+)"/g)].map((m) => m[1]);
          expect(new Set(ids).size).toBe(ids.length);
          for (const m of html.matchAll(/href="#([^"]+)"/g)) expect(ids).toContain(m[1]);
          expect(count(html, "<li id=")).toBe(order.length);
          for (const l of refs) {
            if (!definedKeys.has(l.toLowerCase())) expect(html).toContain("[^" + esc(l) + "]");
          }
        },
      ),
    );
  });
});

// ---------------------------------------------------------------------------
// Link targets.

// `_`, `*` and `~` included: they are emphasis marks in prose, never in a target.
const segment = fc.stringMatching(/^[A-Za-z0-9.%=+!@,_*~-]{1,10}$/);
const pathTail = fc.stringMatching(/^[A-Za-z0-9.%=+!@,/?&#:_*~-]{0,16}$/);

/** A link target as an answer writes it, with the scheme decided by the generator. */
const href = fc.oneof(
  segment.map((s) => "/api/artifacts/" + s),
  fc.constantFrom("/api/artifacts/.", "/api/artifacts/.."),
  fc.tuple(segment, pathTail).map(([s, tail]) => "/api/artifacts/" + s + "/" + tail),
  fc.tuple(segment, fc.constantFrom("?", "#"), segment).map(([s, sep, q]) => "/api/artifacts/" + s + sep + q),
  pathTail.map((tail) => "/projects/" + tail),
  segment.map((s) => "/api/v1/artifacts/versions/" + s),
  pathTail.map((tail) => "#" + tail),
  fc.tuple(fc.constantFrom("https", "http", "HTTPS"), segment, pathTail).map(([sc, host, tail]) => sc + "://" + host + "/" + tail),
  segment.map((s) => "mailto:" + s + "@example.org"),
  fc.constantFrom(
    "javascript:alert(1)",
    "JaVaScRiPt:alert(1)",
    "data:text/html,<b>x</b>",
    "vbscript:msgbox",
    'https://x.org/"onmouseover="alert',
    "https://x.org/'><svg/onload=alert>",
  ),
);

/** The renderer's scheme whitelist; the prefix alone (`#`, `/`) is not a target. */
const LINK_ALLOWED = /^(?:https?:|mailto:|\/|#)./;

describe("link targets", () => {
  /**
   * Rule: a link keeps the target it was written with, emphasis marks
   * included, except that the one-segment `/api/artifacts/<id>` 0.2.0 stored
   * moves onto the versioned reader and a root-absolute path gains the page's
   * base path; no other scheme than http(s), mailto, a path or a fragment
   * becomes a link, and the output holds only the renderer's own tags.
   * Generalises: 3eeb7af93, 0b7230e6f
   */
  it("draws each link's target as written, rewritten only onto the versioned reader and the base", async () => {
    await fc.assert(
      fc.property(fc.constantFrom("", "/bio", "/a/b-c"), word, href, (base, text, target) => {
        setBasePathForTests(base);
        const html = renderMd("See [" + text + "](" + target + ") now.");
        const anchors = [...html.matchAll(/<a href="([^"]*)" target="_blank" rel="noopener">/g)].map((m) =>
          unescapeAttr(m[1] || ""),
        );
        if (!LINK_ALLOWED.test(target)) {
          expect(anchors).toEqual([]);
        } else {
          const legacy = /^\/api\/artifacts\/([^/?#]+)$/.exec(target);
          const seg = legacy ? legacy[1] : "";
          const want =
            seg && seg !== "." && seg !== ".."
              ? base + "/api/v1/artifacts/" + seg
              : target.startsWith("/") && !target.startsWith("//")
                ? base + target
                : target;
          expect(anchors).toEqual([want]);
        }
        const tags = [...html.matchAll(/<\/?([A-Za-z][\w-]*)/g)].map((m) => (m[1] || "").toLowerCase());
        for (const tag of tags) expect(["p", "a"]).toContain(tag);
        expect(html).not.toMatch(/<[^>]*\son\w+\s*=/i);
      }),
    );
  });

  // Emphasis runs after the link is built, but never on its attributes:
  // `_word_` (or `*word*`) in a target stays as written, so the link points
  // where the text says, and emphasis around a link leaves its
  // `target="_blank"` alone.
  it("keeps an underscore-delimited path segment in a link target (_draft_)", () => {
    const html = renderMd("See [plan](https://example.org/_draft_/v2) now.");
    const target = /<a href="([^"]*)"/.exec(html);
    expect(target && unescapeAttr(target[1] || "")).toBe("https://example.org/_draft_/v2");
    expect(renderMd("_see [plan](https://example.org/v2_) now_")).toBe(
      '<p><em>see <a href="https://example.org/v2_" target="_blank" rel="noopener">plan</a> now</em></p>',
    );
  });
});
