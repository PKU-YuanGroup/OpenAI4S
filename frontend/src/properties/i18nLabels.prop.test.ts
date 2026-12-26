import { afterEach, beforeAll, describe, expect, it, vi } from "vitest";

import { renderMd } from "../features/md";
import { refreshThemeToggle } from "../features/theme/theme";
import { applyStaticI18n, setLang, tOptional } from "../i18n/runtime";
import { fc } from "./fc";

/**
 * Properties of how labels are translated (`i18n/runtime.ts`,
 * `features/theme/theme.ts`): a label whose translation is not there --
 * an unknown key, or a locale chunk that has not arrived -- keeps the
 * readable text it has and never shows its dictionary key.
 */

beforeAll(async () => {
  await setLang("en");
});
afterEach(() => vi.unstubAllGlobals());

/** Keys the English dictionary has, and keys no dictionary has (a chunk not loaded yet). */
const KNOWN = [
  "dash.col.projects",
  "palette.action.search",
  "ws.nav.new",
  "theme.toggle",
];
const MISSING = ["dash.col.notYet", "palette.action.zzz", "x.y"];

type Attr =
  | "data-i18n"
  | "data-i18n-title"
  | "data-i18n-aria"
  | "data-i18n-ph"
  | "data-i18n-val";
/** Where each attribute's translation is written. */
const SLOT: Record<
  Attr,
  "textContent" | "title" | "aria-label" | "placeholder" | "value"
> = {
  "data-i18n": "textContent",
  "data-i18n-title": "title",
  "data-i18n-aria": "aria-label",
  "data-i18n-ph": "placeholder",
  "data-i18n-val": "value",
};

class Node {
  textContent: string;
  title: string;
  placeholder: string;
  value: string;
  attrs: Record<string, string>;
  constructor(
    readonly attr: Attr,
    readonly key: string,
    fallback: string,
  ) {
    this.textContent = this.title = this.placeholder = this.value = fallback;
    this.attrs = { [attr]: key, "aria-label": fallback };
  }
  getAttribute(name: string): string | null {
    return this.attrs[name] ?? null;
  }
  setAttribute(name: string, value: string): void {
    this.attrs[name] = value;
  }
  shown(): string {
    const slot = SLOT[this.attr];
    return slot === "aria-label"
      ? (this.attrs["aria-label"] ?? "")
      : this[slot];
  }
}

describe("translated labels", () => {
  /**
   * Rule: applying the static labels gives every node its translation when
   * there is one and leaves its readable fallback when there is none --
   * never the key -- however many times it runs.
   * Generalises: 46a2b375a
   */
  it("translate what they can and keep their fallback otherwise", async () => {
    const node = fc
      .tuple(
        fc.constantFrom<Attr>(...(Object.keys(SLOT) as Attr[])),
        fc.constantFrom(...KNOWN, ...MISSING),
        fc.constantFrom("Projects", "Search", "New", "新建"),
      )
      .map(([attr, key, fallback]) => new Node(attr, key, fallback));
    await fc.assert(
      fc.property(
        fc.array(node, { maxLength: 10 }),
        fc.integer({ min: 1, max: 3 }),
        (nodes, runs) => {
          const fallbacks = nodes.map((n) => n.shown());
          const root = {
            querySelectorAll: (selector: string) =>
              nodes.filter((n) => selector === `[${n.attr}]`),
          };
          for (let i = 0; i < runs; i++) applyStaticI18n(root as never);
          nodes.forEach((n, i) => {
            const translated = tOptional(n.key);
            expect(n.shown()).toBe(translated ?? fallbacks[i]);
            expect(n.shown()).not.toBe(n.key);
          });
        },
      ),
    );
  });

  /**
   * Rule: the theme toggle's tooltip and accessible name are the translation
   * once it is there and the markup's own text before -- never the key
   * "theme.toggle".
   * Generalises: 549651dbe
   */
  it("keep the theme toggle readable before its translation arrives", async () => {
    await fc.assert(
      fc.property(
        fc.boolean(),
        fc.constantFrom("Theme", "主题", ""),
        (loaded, fallback) => {
          const buttons = ["#dash-theme", "#ws-theme"].map(() => {
            const attrs: Record<string, string> = { "aria-label": fallback };
            return {
              dataset: {} as Record<string, string>,
              innerHTML: "",
              title: fallback,
              setAttribute: (name: string, value: string) =>
                void (attrs[name] = value),
              attrs,
            };
          });
          vi.stubGlobal("localStorage", {
            getItem: () => "light",
            setItem: () => undefined,
          });
          vi.stubGlobal("document", {
            querySelector: (sel: string) =>
              buttons[sel === "#dash-theme" ? 0 : 1] ?? null,
          });
          vi.stubGlobal("window", {
            // Before the chunk arrives t() answers an unknown key with the key.
            t: (key: string) => (loaded ? (tOptional(key) ?? key) : key),
            tOptional: (key: string) => (loaded ? tOptional(key) : null),
          });
          refreshThemeToggle();
          const expected = loaded
            ? (tOptional("theme.toggle") ?? fallback)
            : fallback;
          for (const b of buttons) {
            expect(b.title).toBe(expected);
            expect(b.attrs["aria-label"]).toBe(expected);
            expect(b.title).not.toBe("theme.toggle");
          }
        },
      ),
    );
  });

  /**
   * Rule: every code block in rendered Markdown -- any language, any code,
   * among any prose -- labels its Copy button with the dictionary's words,
   * never with their keys.
   * Generalises: 20879c05d
   */
  it("label every code block's Copy button in words", async () => {
    const block = fc
      .tuple(
        fc.constantFrom("", "python", "r", "bash", "json", "text"),
        fc.array(
          fc.constantFrom("x = 1", "print(x)", "<b>", "a & b", "# note", ""),
          { maxLength: 4 },
        ),
      )
      .map(([lang, lines]) => "```" + lang + "\n" + lines.join("\n") + "\n```");
    const prose = fc.constantFrom(
      "Here is the fit:",
      "- a list item",
      "**bold**",
      "",
    );
    const copyWord = tOptional("msgAction.copy");
    expect(copyWord).not.toBeNull();
    await fc.assert(
      fc.property(
        fc.array(fc.oneof(block, prose), { minLength: 1, maxLength: 5 }),
        (parts) => {
          const html = renderMd(parts.join("\n\n"));
          expect(html).not.toContain("msgAction.copy");
          expect(html).not.toContain("code.copy.title");
          if (html.includes('class="cb-copy"'))
            expect(html).toContain(String(copyWord));
        },
      ),
    );
  });
});
