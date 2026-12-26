import { afterAll, afterEach, describe, expect, it, vi } from "vitest";

import { readBasePath, stripBase, withBase } from "../base-path";
import { api as artifactsApi } from "../features/artifacts/api";
import { api as chromeApi } from "../features/chrome/api";
import { api as customizeApi } from "../features/customize/api";
import { api as executionApi } from "../features/execution/api";
import { notebookFetch } from "../features/notebook/cells";
import { searchResultHttpUrl } from "../features/send/step";
import { api as sessionsApi } from "../features/sessions/api";
import { api as timelineApi } from "../features/timeline/api";
import { LANG, langPreference, setLang, syncSystemLanguage, systemLang } from "../i18n/runtime";
import { fc } from "./fc";

/** Properties of the page shell: the base path, request paths, link schemes and the language (`src/`, `i18n/`). */

afterEach(() => {
  vi.unstubAllGlobals();
});

const ORIGIN = "https://workbench.example";
const segment = fc.stringMatching(/^[A-Za-z0-9_~-][A-Za-z0-9._~-]{0,6}$/);
const plainBase = fc.array(segment, { minLength: 1, maxLength: 3 }).map((parts) => "/" + parts.join("/"));

describe("serving under a base path", () => {
  /**
   * Rule: under a base path every app path is requested inside the base on
   * this origin and reads back as the same app path; a look-alike of the
   * base is not stripped; a page can only name a base made of plain path
   * segments, so no meta value can send a request off the origin.
   * Generalises: 0b7230e6f
   */
  it("keeps every request on the origin and inside the base", async () => {
    const appPath = fc
      .tuple(fc.array(fc.stringMatching(/^[A-Za-z0-9._~%:@!$&'()*+,;=-]{0,8}$/), { maxLength: 4 }), fc.constantFrom("", "?q=1", "#top", "?a=b#c"))
      .map(([parts, tail]) => "/" + parts.join("/") + tail)
      .filter((p) => p[1] !== "/" && p[1] !== "\\");
    await fc.assert(
      fc.property(plainBase, appPath, (base, path) => {
        const url = withBase(path, base);
        expect(url.startsWith(base + "/")).toBe(true);
        expect(new URL(url, ORIGIN + "/").origin).toBe(ORIGIN);
        expect(stripBase(url.split(/[?#]/)[0] as string, base)).toBe(path.split(/[?#]/)[0]);
        // `/biology` is not inside `/bio`.
        expect(stripBase(base + "x" + path, base)).toBe(base + "x" + path);
      }),
    );
    const metaContent = fc.oneof(
      plainBase.map((b) => " " + b + "/// "),
      fc.constantFrom("//evil.example", "https://evil.example", "/a/../b", "/./a", "/a//b", "/a%2fb", "/a?x", "/a#x", "\\\\evil", "/\\evil", "/a:b", "javascript:alert(1)", "", "/"),
      fc.string({ unit: "binary", maxLength: 12 }),
    );
    await fc.assert(
      fc.property(metaContent, (content) => {
        const doc = { querySelector: () => ({ getAttribute: () => content }) };
        const base = readBasePath(doc);
        expect(base === "" || /^(?:\/[A-Za-z0-9_~-][A-Za-z0-9._~-]*)+$/.test(base)).toBe(true);
        for (const path of ["/api/v1/frames", "/static/app.js", "/"]) {
          expect(new URL(withBase(path, base), ORIGIN + "/").origin).toBe(ORIGIN);
        }
      }),
    );
  });
});

describe("requests a feature sends", () => {
  /**
   * Rule: every feature's API helper refuses a path that is not one
   * path-absolute segment run (a full URL, `//host`, a relative path, not a
   * string) before any fetch, and sends every other path under the API root
   * on this origin.
   * Generalises: 940dbc886
   */
  it("sends only same-origin paths under the API root", async () => {
    const helpers: Array<[string, (path: string) => Promise<unknown>]> = [
      ["artifacts", (p) => artifactsApi(p)],
      ["chrome", (p) => chromeApi(p)],
      ["customize", (p) => customizeApi(p)],
      ["execution", (p) => executionApi(p)],
      ["notebook", (p) => notebookFetch(p)],
      ["sessions", (p) => sessionsApi(p)],
      ["timeline", (p) => timelineApi(p)],
    ];
    const path = fc.oneof(
      fc.stringMatching(/^\/[a-z0-9_-]{1,8}(?:\/[a-z0-9_%-]{1,8}){0,3}$/),
      fc.constantFrom("//evil.example/x", "https://evil.example/x", "frames", "", "/\\evil", "\\\\evil"),
      fc.string({ maxLength: 10 }),
    );
    await fc.assert(
      fc.asyncProperty(fc.constantFrom(...helpers), path, async ([, call], p) => {
        const sent: string[] = [];
        vi.stubGlobal("fetch", async (url: string) => {
          sent.push(String(url));
          return new Response("{}", { status: 200, headers: { "content-type": "application/json" } });
        });
        let refused = false;
        try {
          await call(p);
        } catch (error) {
          refused = String((error as Error).message) === "invalid api path";
        }
        const allowed = p[0] === "/" && p[1] !== "/";
        expect(refused).toBe(!allowed);
        expect(sent).toEqual(allowed ? ["/api/v1" + p] : []);
        for (const url of sent) expect(new URL(url, ORIGIN + "/").origin).toBe(ORIGIN);
      }),
    );
  });
});

describe("links to search results", () => {
  /**
   * Rule: a search result's URL becomes a link only when it is http or https
   * (any case, spaces around it), and then keeps that scheme; javascript:,
   * data:, protocol-relative and every other URL become no link.
   * Generalises: 06ecacf84, 5498206ae, 6915a86ac
   */
  it("links only http and https", async () => {
    const scheme = fc.constantFrom("http", "https", "HTTPS", "Http", "javascript", "JaVaScRiPt", "data", "vbscript", "file", "ftp", "blob", "");
    const url = fc
      .tuple(fc.constantFrom("", " ", "\t", "\n"), scheme, fc.constantFrom("://", ":", ":/", "//", ":\\\\"), fc.stringMatching(/^[A-Za-z0-9.\-/:?=&#%<>"' ()]{0,20}$/), fc.constantFrom("", " "))
      .map((parts) => parts.join(""));
    await fc.assert(
      fc.property(fc.oneof(url, fc.string({ maxLength: 20 })), (value) => {
        const href = searchResultHttpUrl(value);
        const trimmed = value.trim();
        const web = /^https?:\/\//i.test(trimmed);
        expect(href === "").toBe(!web);
        if (!web) return;
        expect(href).toMatch(/^https?:\/\//);
        expect(href.toLowerCase()).toBe(trimmed.toLowerCase());
        let parsed: URL | null = null;
        try {
          parsed = new URL(href);
        } catch {
          parsed = null;
        }
        if (parsed) expect(["http:", "https:"]).toContain(parsed.protocol);
      }),
    );
  });
});

describe("the page language", () => {
  afterAll(async () => {
    vi.unstubAllGlobals();
    await setLang("en");
  });

  /**
   * Rule: the page opens in the first of the browser's languages it has
   * (English when none), follows the browser while the user has picked
   * nothing, and keeps an explicit pick -- even when storage refuses to save
   * it -- until the user picks "system" again.
   * Generalises: e1dcabfb5, 3447c0b02
   */
  it("follows the browser until the user picks, and keeps the pick", async () => {
    const tag = fc.constantFrom("en", "en-US", "EN_gb", "zh", "zh-CN", "zh_TW", "ZH-hant", "fr", "de-DE", "ja", "eng", "zhx", "");
    const languages = fc.array(tag, { maxLength: 4 });
    const step = fc.oneof(
      fc.constantFrom("en", "zh", "system").map((pick) => ({ pick })),
      languages.map((browser) => ({ browser })),
    );
    await fc.assert(
      fc.asyncProperty(languages, fc.boolean(), fc.array(step, { maxLength: 6 }), async (initial, storageWorks, steps) => {
        const saved = new Map<string, string>();
        const working = {
          getItem: (k: string) => saved.get(k) ?? null,
          setItem: (k: string, v: string) => void saved.set(k, v),
          removeItem: (k: string) => void saved.delete(k),
        };
        const refusing = {
          getItem: () => {
            throw new Error("blocked");
          },
          setItem: () => {
            throw new Error("blocked");
          },
          removeItem: () => {
            throw new Error("blocked");
          },
        };
        let browser = initial;
        vi.stubGlobal("navigator", { get languages() { return browser; }, language: "" });
        // Start from no pick, then let storage work or not for the rest of the run.
        vi.stubGlobal("localStorage", working);
        await setLang("system");
        vi.stubGlobal("localStorage", storageWorks ? working : refusing);

        // The first tag whose primary subtag is one this UI has.
        const firstOf = (list: string[]) => {
          for (const t of list) {
            const primary = (t.split(/[-_]/)[0] as string).toLowerCase();
            if (primary === "zh" || primary === "en") return primary;
          }
          return "en";
        };
        expect(systemLang()).toBe(firstOf(browser));
        let pick: "en" | "zh" | null = null;
        for (const s of steps) {
          if ("pick" in s) {
            await setLang(s.pick);
            pick = s.pick === "system" ? null : s.pick;
          } else {
            browser = s.browser;
            await syncSystemLanguage();
          }
          expect(LANG).toBe(pick ?? firstOf(browser));
          expect(langPreference()).toBe(pick ?? "system");
        }
      }),
    );
  });
});
