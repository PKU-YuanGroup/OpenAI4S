import { createRequire } from "node:module";
import { afterEach, beforeAll, describe, expect, it, vi } from "vitest";

import { artifactTabKey } from "../features/artifacts/cache";
import { countText } from "../features/artifacts/copy";
import { artifactDeepLinkSearch, parseArtifactDeepLink, resolveArtifactVersion } from "../features/artifacts/deeplink";
import { filesPanelCount, sortArtifactsForFiles } from "../features/artifacts/files-index";
import { escapeHtml, popupHtml } from "../features/artifacts/genome-browser";
import { siblingPath } from "../features/artifacts/markdown-assets";
import { versionAtAnswer } from "../features/artifacts/links";
import { genomeCountText } from "../features/artifacts/renderers";
import { compareSheetCells, renderSheet, sheetCellText, sheetHiddenText, sheetShapeText } from "../features/artifacts/sheet";
import { sdfRecords, structureInputs } from "../features/artifacts/structure-depiction";
import { moveTab, moveTabTo } from "../features/artifacts/tab-order";
import { previewRecords, type TablePreviewPayload } from "../features/artifacts/table-preview";
import { decodeArtifactBytes } from "../features/artifacts/text-encoding";
import { thumbShapeLabel } from "../features/artifacts/thumbs";
import type { ArtifactRow, ArtifactVersionRow } from "../features/artifacts/types";
import { dockTabHints, dockTabLabel } from "../features/artifacts/ui";
import { type StubNode, stubDocument, stubRoot } from "../features/artifacts/viewer-dom-stub";
import { computeCount } from "../features/compute/copy";
import { parseTable } from "../features/csv/csv";
import { renderTableInto } from "../features/notebook/chrome";
import { setLang } from "../i18n/runtime";
import { _tbl } from "../stores/artifacts";
import { fc } from "./fc";

/** Properties of the artifact viewers, the Files panel and the dock (`features/artifacts`). */

type SmilesLines = (text: string) => Array<{ smiles: string; name: string }>;
const renderers = createRequire(import.meta.url)("../../../openai4s/server/webui/scientific_renderers.js") as {
  smilesLines: SmilesLines;
};

// The plural sentences live in the generated dictionaries; load the English one.
beforeAll(async () => {
  await setLang("en");
});

afterEach(() => {
  vi.unstubAllGlobals();
});

// ---------------------------------------------------------------------------
// Text encodings.

function utf16(text: string, littleEndian: boolean): Uint8Array {
  const out = new Uint8Array(2 + text.length * 2);
  out.set(littleEndian ? [0xff, 0xfe] : [0xfe, 0xff]);
  for (let i = 0; i < text.length; i++) {
    const unit = text.charCodeAt(i);
    out[2 + 2 * i] = littleEndian ? unit & 0xff : unit >> 8;
    out[3 + 2 * i] = littleEndian ? unit >> 8 : unit & 0xff;
  }
  return out;
}

const isUtf8 = (bytes: Uint8Array): boolean => {
  try {
    new TextDecoder("utf-8", { fatal: true }).decode(bytes);
    return true;
  } catch {
    return false;
  }
};

/** Text as a file holds it: any scalar values, mixed line endings, CJK, RTL, NUL. */
const fileText = fc
  .array(
    fc.oneof(
      fc.string({ unit: "binary", maxLength: 12 }),
      fc.constantFrom("\r\n", "\n", "\r", "\u0000", "基因表达", "مرحبا", "😀", "é", "é", " "),
    ),
    { maxLength: 12 },
  )
  .map((parts) => parts.join(""))
  // A leading U+FEFF is a byte-order mark, which decoding drops by design.
  .filter((text) => text.charCodeAt(0) !== 0xfeff);

describe("decoding an artifact's bytes", () => {
  /**
   * Rule: a file written in UTF-8 (with or without a BOM), UTF-16 with a BOM,
   * or GB18030 Chinese that is not also valid UTF-8 decodes to its own text
   * and names that encoding; a prefix cut anywhere after the BOM decodes to a
   * prefix of that text with no replacement character at the cut.
   * Generalises: 77ac34517
   */
  it("decodes every file to its text, and every cut to a clean prefix", async () => {
    const hanzi = fc.tuple(fc.integer({ min: 0xb0, max: 0xd6 }), fc.integer({ min: 0xa1, max: 0xfe }));
    const ascii = fc.integer({ min: 0x20, max: 0x7e }).map((b) => [b]);
    const gbBytes = fc
      .array(fc.oneof(hanzi, hanzi, ascii), { minLength: 1, maxLength: 40 })
      .map((chunks) => Uint8Array.from(chunks.flat()))
      .filter((bytes) => !isUtf8(bytes) && bytes.some((b) => b >= 0x80));

    const encoded = fc.oneof(
      fileText.map((text) => ({ text, encoding: "utf-8", bytes: new TextEncoder().encode(text), bom: 0 })),
      fileText.map((text) => ({
        text,
        encoding: "utf-8",
        bytes: Uint8Array.from([0xef, 0xbb, 0xbf, ...new TextEncoder().encode(text)]),
        bom: 3,
      })),
      fileText.map((text) => ({ text, encoding: "utf-16le", bytes: utf16(text, true), bom: 2 })),
      fileText.map((text) => ({ text, encoding: "utf-16be", bytes: utf16(text, false), bom: 2 })),
      gbBytes.map((bytes) => ({ text: new TextDecoder("gb18030").decode(bytes), encoding: "gb18030", bytes, bom: 0 })),
    );

    await fc.assert(
      fc.property(encoded, fc.double({ min: 0, max: 1, noNaN: true }), ({ text, encoding, bytes, bom }, at) => {
        expect(decodeArtifactBytes(bytes)).toEqual({ text, encoding });
        if (encoding === "gb18030") return;
        const cut = bom + Math.floor(at * (bytes.length - bom));
        const prefix = decodeArtifactBytes(bytes.slice(0, cut), true);
        expect(prefix.encoding).toBe(encoding);
        // A U+FFFD at the cut would not be in the text there.
        expect(text.startsWith(prefix.text)).toBe(true);
      }),
    );
  });
});

// ---------------------------------------------------------------------------
// Table cells.

/** How many levels of arrays and objects `value` nests, counted without recursion. */
function levels(value: unknown): number {
  let deepest = 0;
  const stack: Array<[unknown, number]> = [[value, 1]];
  while (stack.length) {
    const [item, depth] = stack.pop() as [unknown, number];
    if (item === null || typeof item !== "object") continue;
    deepest = Math.max(deepest, depth);
    for (const child of Object.values(item as object)) stack.push([child, depth + 1]);
  }
  return deepest;
}

/** A value nested up to 8000 levels, built without recursion: arrays, objects or both. */
const deepValue = fc
  .tuple(
    fc.integer({ min: 1, max: 8000 }),
    fc.constantFrom("array", "object", "mixed"),
    fc.oneof(fc.integer(), fc.string({ maxLength: 4 }), fc.boolean(), fc.constant(null), fc.constant([1, "a"]), fc.constant({})),
  )
  .map(([depth, shape, leaf]) => {
    let value: unknown = leaf;
    for (let i = 0; i < depth; i++) {
      const asArray = shape === "array" || (shape === "mixed" && i % 2 === 0);
      value = asArray ? [value] : { k: value };
    }
    return value;
  });

describe("a table cell's text", () => {
  /**
   * Rule: any JSON value a table cell holds is written as compact JSON, cut
   * to "…" past six levels with how deep it goes, and never throws however
   * deep it nests.
   * Generalises: 09bb1ba8d
   */
  it("writes nested values as compact JSON and bounds the deep ones", async () => {
    await fc.assert(
      fc.property(fc.oneof(fc.jsonValue({ maxDepth: 5 }), deepValue), (value) => {
        const text = sheetCellText(value);
        if (value === null) return void expect(text).toBe("");
        if (typeof value !== "object") return void expect(text).toBe(String(value));
        const depth = levels(value);
        if (depth <= 6) return void expect(text).toBe(JSON.stringify(value));
        expect(text).toContain("…");
        expect(text.endsWith("(nested " + countText(depth) + " levels)")).toBe(true);
        expect(text.length).toBeLessThan(200);
      }),
    );
  });
});

/** Cells as a table column holds them: numbers in every spelling, text, blanks. */
const cell = fc.oneof(
  fc.integer().map(String),
  fc.double({ noNaN: false }).map(String),
  fc.constantFrom("", " ", "\t", "NaN", "Infinity", "-0", "1e3", ".5", "0x1A", "  12 ", "a10", "a9", "A9", "é", "é", "数据", "\ud800"),
  fc.string({ maxLength: 6 }),
);

describe("drawing a table", () => {
  /**
   * Rule: a table is drawn as its file has it: the columns from left to right
   * whatever their names are, and every cell below its own name, whether the
   * browser read the file or the server its first rows.
   */
  it("keeps the columns in the order of the file", async () => {
    vi.stubGlobal("document", stubDocument());
    // An object lists the names up to 4294967294 that are whole numbers before all others.
    const name = fc.oneof(
      fc.nat({ max: 12 }).map(String),
      fc.constantFrom("gene", "", "T24", "-1", "01", "1.5", "2024", "4294967294", "4294967295", "constructor", "__proto__"),
    );
    const table = fc
      .uniqueArray(name, { minLength: 1, maxLength: 8 })
      .filter((names) => names.some(Boolean))
      .chain((names) => {
        const row = fc.array(fc.stringMatching(/^[a-z0-9.]{1,4}$/), { minLength: names.length, maxLength: names.length });
        return fc.array(row, { minLength: 1, maxLength: 4 }).map((rows) => ({ names, rows }));
      });
    await fc.assert(
      fc.property(table, ({ names, rows }) => {
        const text = [names, ...rows].map((row) => row.join(",")).join("\n");
        const head = { columns: names, rows, row_numbers: null } as unknown as TablePreviewPayload;
        for (const records of [parseTable(text, { filename: "t.csv" })!, previewRecords(head)]) {
          const root = stubRoot();
          renderSheet(root as unknown as HTMLElement, records);
          expect(root.querySelectorAll("tr").map((tr) => tr.children.map((c) => c.textContent))).toEqual([names, ...rows]);
        }
      }),
    );
  });
});

describe("sorting a table column", () => {
  /**
   * Rule: the column comparator is a total order in both directions: equal
   * to itself, antisymmetric, transitive, numbers by value, and blank cells
   * last whichever way the column is sorted.
   * Generalises: e442085bc
   */
  it("is a total order with blanks last", async () => {
    const sign = (n: number) => (n > 0 ? 1 : n < 0 ? -1 : 0);
    const blank = (s: string) => s.trim() === "";
    await fc.assert(
      fc.property(cell, cell, cell, fc.constantFrom(1 as const, -1 as const), (a, b, c, dir) => {
        expect(sign(compareSheetCells(a, a, dir))).toBe(0);
        expect(sign(compareSheetCells(a, b, dir)) + sign(compareSheetCells(b, a, dir))).toBe(0);
        if (compareSheetCells(a, b, dir) <= 0 && compareSheetCells(b, c, dir) <= 0) {
          expect(compareSheetCells(a, c, dir)).toBeLessThanOrEqual(0);
        }
        if (blank(a) && !blank(b)) expect(compareSheetCells(a, b, dir)).toBeGreaterThan(0);
        const na = Number(a);
        const nb = Number(b);
        if (!blank(a) && !blank(b) && Number.isFinite(na) && Number.isFinite(nb)) {
          expect(sign(compareSheetCells(a, b, dir))).toBe(sign((na - nb) * dir));
        }
      }),
    );
  });
});

// ---------------------------------------------------------------------------
// The Files panel.

const isoOrJunk = fc.oneof(
  fc.date({ min: new Date("2020-01-01T00:00:00Z"), max: new Date("2030-01-01T00:00:00Z"), noInvalidDate: true }).map((d) =>
    d.toISOString(),
  ),
  fc.constantFrom(null, undefined, "", "not a date"),
);

const fileRow = fc.record({
  filename: fc.oneof(fc.stringMatching(/^[a-z0-9_]{1,6}\.(csv|png|md|py)$/), fc.constantFrom("Report 2.md", "report 10.md", "数据.csv")),
  priority: fc.constantFrom(-1, 0, 0, 1),
  exists: fc.constantFrom(undefined, true, false),
  created_at: isoOrJunk,
  version_created_at: isoOrJunk,
  role: fc.constantFrom(undefined, "deliverable" as const, "process" as const),
  is_user_upload: fc.boolean(),
});

const fileRows = fc
  .array(fileRow, { maxLength: 20 })
  .map((rows) => rows.map((row, i): ArtifactRow => ({ ...row, id: "a" + String(i).padStart(3, "0") })));

describe("ordering the Files panel", () => {
  /**
   * Rule: existing files come before deleted ones, starred before the rest,
   * then by name in natural order or by when each file's current version was
   * saved, newest or oldest first, the same whatever order the rows arrived in.
   * Generalises: 9ad61e4f2, 550128dca
   */
  it("orders by the chosen key and nothing else", async () => {
    const collator = new Intl.Collator(undefined, { numeric: true, sensitivity: "base" });
    const time = (value: unknown) => Date.parse(String(value || ""));
    const changed = (a: ArtifactRow) => {
      const v = time(a.version_created_at);
      if (Number.isFinite(v)) return v;
      const c = time(a.created_at);
      return Number.isFinite(c) ? c : 0;
    };
    await fc.assert(
      fc.property(fileRows, fc.constantFrom("newest" as const, "oldest" as const, "name" as const), fc.nat(), (rows, sort, seed) => {
        const sorted = sortArtifactsForFiles(rows, sort);
        expect(sorted.map((r) => r.id).sort()).toEqual(rows.map((r) => r.id).sort());
        const shuffled = rows.slice().sort((x, y) => ((x.id.charCodeAt(3) * 31 + seed) % 7) - ((y.id.charCodeAt(3) * 31 + seed) % 7));
        expect(sortArtifactsForFiles(shuffled, sort).map((r) => r.id)).toEqual(sorted.map((r) => r.id));
        for (let i = 1; i < sorted.length; i++) {
          const x = sorted[i - 1] as ArtifactRow;
          const y = sorted[i] as ArtifactRow;
          const gone = Number(x.exists === false) - Number(y.exists === false);
          expect(gone).toBeLessThanOrEqual(0);
          if (gone) continue;
          expect(x.priority || 0).toBeGreaterThanOrEqual(y.priority || 0);
          if ((x.priority || 0) !== (y.priority || 0)) continue;
          if (sort === "name") expect(collator.compare(String(x.filename), String(y.filename))).toBeLessThanOrEqual(0);
          else if (sort === "newest") expect(changed(x)).toBeGreaterThanOrEqual(changed(y));
          else expect(changed(x)).toBeLessThanOrEqual(changed(y));
        }
      }),
    );
  });
});

// ---------------------------------------------------------------------------
// Counts in sentences.

const PLURAL = /(?<![\d.,])1 (rows|columns|features|chromosomes|files|results|inputs|kernels|cells|sessions|records)\b/;
const SINGULAR_FOR_MANY = /(?<![\d.,])(?!1 )\d[\d,]* (row|column|feature|chromosome|file|result|input|kernel|cell|session|record)\b(?!s)/;
const amount = fc.oneof(fc.constantFrom(0, 1, 1, 2), fc.integer({ min: 0, max: 50_000_000 }));

describe("counts in English sentences", () => {
  /**
   * Rule: a count of one takes the singular noun and every other count the
   * plural, in each sentence that counts rows, columns, features, files,
   * results, inputs, kernels or cells, and each count is written with digit
   * grouping.
   * Generalises: c3070a0f6, e982d7e1f, f7391a872
   */
  it("agrees the noun with the number", async () => {
    await fc.assert(
      fc.property(amount, amount, fc.array(fc.constantFrom("result", "process", "input"), { maxLength: 4 }), (a, b, kinds) => {
        const rows = kinds.map(
          (kind, i): ArtifactRow => ({
            id: "f" + i,
            role: kind === "process" ? "process" : "deliverable",
            is_user_upload: kind === "input",
          }),
        );
        const texts = [
          thumbShapeLabel(a, b),
          genomeCountText(a, b),
          sheetShapeText({ rows: a, columns: b }, a, b),
          sheetHiddenText({ rows: a + 10, columns: b + 10 }, 10, 10),
          filesPanelCount(rows).title,
          computeCount("compute.totals", a, "1.0 MB"),
          computeCount("compute.cells", b),
        ];
        for (const text of texts) {
          expect(text).not.toMatch(PLURAL);
          expect(text).not.toMatch(SINGULAR_FOR_MANY);
        }
        expect(genomeCountText(a, b)).toContain(countText(a));
      }),
    );
  });

  // The live Notebook's inline table note says what the Files viewer says
  // (R1-UIB-7 reported it and left it): one hidden row or column in the
  // singular, the noun agreeing with each count, in either language.
  it("names one hidden row in the singular in the live Notebook table (… 1 row not shown)", async () => {
    vi.stubGlobal("document", stubDocument());
    const texts = (node: StubNode): string[] => [node.textContent || "", ...node.children.flatMap(texts)];
    /** The note under a table with this many rows and columns past the 50 × 24 it draws. */
    const note = (hiddenRows: number, hiddenColumns: number): string => {
      const holder = stubRoot();
      const header = Array.from({ length: 24 + hiddenColumns }, (_, i) => "c" + i);
      _tbl.value = { "/t.csv": [header, ...Array.from({ length: 50 + hiddenRows }, (_, i) => header.map(() => "r" + i))] };
      try {
        renderTableInto(holder as unknown as HTMLElement, "t.csv", "/t.csv");
      } finally {
        _tbl.value = Object.create(null) as Record<string, unknown>;
      }
      return texts(holder).find((text) => text.startsWith("…")) || "";
    };
    expect(note(1, 0)).toBe("… 1 row not shown");
    expect(note(1, 1)).toBe("… 1 row and 1 column not shown");
    expect(note(0, 0)).toBe("");
    for (const rows of [0, 1, 2]) {
      for (const columns of [0, 1, 2]) {
        expect(note(rows, columns)).not.toMatch(PLURAL);
        expect(note(rows, columns)).not.toMatch(SINGULAR_FOR_MANY);
      }
    }
    // A language change repaints the page, which the stub document cannot.
    vi.unstubAllGlobals();
    await setLang("zh");
    try {
      vi.stubGlobal("document", stubDocument());
      expect(note(1, 0)).toBe("… 1 行未显示");
    } finally {
      vi.unstubAllGlobals();
      await setLang("en");
    }
  });
});

// ---------------------------------------------------------------------------
// Deep links to a version.

const idText = fc
  .string({ unit: "binary", minLength: 1, maxLength: 12 })
  .filter((s) => s.trim() === s && s.length > 0);
const maybe = <T>(arb: fc.Arbitrary<T>) => fc.option(arb, { nil: undefined });

const versionRow = fc.record({
  version_id: fc.stringMatching(/^v-[a-f0-9]{4}$/),
  filename: fc.option(fc.stringMatching(/^[a-z]{1,5}\/[a-z]{1,5}\.csv$/), { nil: null }),
  size_bytes: fc.option(fc.nat(), { nil: null }),
  content_type: maybe(fc.constantFrom("text/csv", "image/png", null)),
  checksum: maybe(fc.stringMatching(/^[a-f0-9]{8}$/)),
  producing_cell_id: maybe(fc.option(fc.stringMatching(/^c-[0-9]{3}$/), { nil: null })),
  created_at: maybe(fc.constantFrom("2026-01-01T00:00:00Z", "2026-06-01T00:00:00Z")),
  is_latest: fc.boolean(),
});

describe("a deep link to an artifact version", () => {
  /**
   * Rule: a link built for a version reads back as that artifact and version,
   * and resolving it shows that version's own name, size, type, checksum,
   * producing cell and time -- never the head's -- while a version that is
   * gone resolves as stale, never as the latest.
   * Generalises: 14947d25c, 04bdebbc0
   */
  it("resolves to the exact version's own metadata", async () => {
    await fc.assert(
      fc.asyncProperty(
        idText,
        fc.uniqueArray(versionRow, { minLength: 1, maxLength: 5, selector: (v) => v.version_id }),
        fc.oneof(fc.nat().map((n) => ({ pick: n })), fc.constant({ pick: null }), fc.constant({ pick: "gone" as const })),
        async (artifactId, versions, { pick }) => {
          const head: ArtifactRow = {
            id: artifactId,
            version_id: "v-head",
            filename: "head/name.csv",
            size_bytes: 999,
            content_type: "text/plain",
            checksum: "headsum",
            producing_cell_id: "c-head",
            created_at: "2020-01-01T00:00:00Z",
          };
          const wanted =
            pick === null ? null : pick === "gone" ? "v-gone" : (versions[pick % versions.length] as ArtifactVersionRow).version_id;
          const link = parseArtifactDeepLink(artifactDeepLinkSearch(artifactId, wanted));
          expect(link).toEqual({ artifactId, versionId: wanted });
          const result = await resolveArtifactVersion(
            link!,
            async () => versions as ArtifactVersionRow[],
            async () => ({ ...head }),
          );
          if (wanted === null) return void expect(result.status).toBe("latest");
          if (wanted === "v-gone") return void expect(result.status).toBe("stale");
          expect(result.status).toBe("exact");
          if (result.status !== "exact") return;
          const exact = versions.find((v) => v.version_id === wanted) as ArtifactVersionRow;
          expect(result.artifact._exactVersion).toBe(true);
          for (const key of ["version_id", "filename", "size_bytes", "content_type", "checksum", "producing_cell_id", "created_at"] as const) {
            expect(result.artifact[key]).toBe(exact[key]);
          }
        },
      ),
    );
  });
});

// ---------------------------------------------------------------------------
// Dock tabs.

const folder = fc.constantFrom("run_a", "run_b", "x", "a", "results", "数据", "same");
const tabPath = fc
  .tuple(fc.array(folder, { maxLength: 3 }), fc.constantFrom("results.csv", "fig.png", "report.md", "x"))
  .map(([dirs, name]) => [...dirs, name].join("/"));

describe("labels of open file tabs", () => {
  /**
   * Rule: a tab is titled by its file name, and tabs of different files that
   * share that name are told apart by the shortest end of their folder path,
   * so no two open files read the same.
   * Generalises: 70887456e, 99cf969e4
   */
  it("gives every open file a distinct label", async () => {
    await fc.assert(
      fc.property(fc.uniqueArray(tabPath, { minLength: 1, maxLength: 8 }), (paths) => {
        const tabs = paths.map((filename, i): ArtifactRow => ({ id: "t" + i, filename }));
        const hints = dockTabHints(tabs);
        const shown = tabs.map((tab, i) => {
          const { label } = dockTabLabel(tab);
          expect(label).toBe(String(tab.filename).split("/").pop());
          const folders = String(tab.filename).split("/").slice(0, -1).join("/");
          expect(folders.endsWith(hints[i] || "")).toBe(true);
          const others = paths.filter((p) => p !== tab.filename && p.split("/").pop() === label);
          if (!others.length) expect(hints[i]).toBe("");
          // Shortest: one folder fewer would read the same as another tab's.
          const hint = (hints[i] || "").split("/");
          if (hint.length > 1) {
            const shorter = hint.slice(1).join("/");
            const folderEnd = (p: string) => p.split("/").slice(0, -1).slice(-hint.length + 1).join("/");
            expect(others.some((p) => folderEnd(p) === shorter)).toBe(true);
          }
          return label + "\u0000" + hints[i];
        });
        expect(new Set(shown).size).toBe(shown.length);
      }),
    );
  });
});

describe("reordering open file tabs", () => {
  /**
   * Rule: moving a tab by keyboard or by drag puts that tab where it was
   * sent (clamped to the strip), keeps every other tab in its order, loses
   * and adds none, and reports no change when nothing would move.
   * Generalises: 1a26f9573
   */
  it("moves one tab and keeps the others in order", async () => {
    const tabsArb = fc
      .uniqueArray(fc.stringMatching(/^[a-f0-9]{3}$/), { minLength: 1, maxLength: 7 })
      .chain((ids) =>
        fc.tuple(
          fc.constant(ids.map((id, i): ArtifactRow => (i % 3 === 2 ? { id, version_id: "v" + i, _exactVersion: true } : { id }))),
          fc.nat(ids.length - 1),
          fc.nat(ids.length - 1),
          fc.integer({ min: -9, max: 9 }),
          fc.boolean(),
        ),
      );
    const key = artifactTabKey;
    await fc.assert(
      fc.property(tabsArb, ([tabs, from, to, delta, after]) => {
        const moved = tabs[from] as ArtifactRow;
        const others = tabs.filter((tab) => tab !== moved);
        const byKey = moveTab(tabs, key(moved), delta);
        const target = Math.max(0, Math.min(tabs.length - 1, from + delta));
        if (target === from) expect(byKey).toBeNull();
        else {
          expect(byKey!.indexOf(moved)).toBe(target);
          expect(byKey!.filter((tab) => tab !== moved)).toEqual(others);
        }
        const anchor = tabs[to] as ArtifactRow;
        const byDrag = moveTabTo(tabs, key(moved), key(anchor), after);
        if (anchor === moved) return void expect(byDrag).toBeNull();
        const expected = others.slice();
        expected.splice(expected.indexOf(anchor) + (after ? 1 : 0), 0, moved);
        if (expected.every((tab, i) => tab === tabs[i])) expect(byDrag).toBeNull();
        else expect(byDrag).toEqual(expected);
      }),
    );
  });
});

describe("the version an answer described", () => {
  /**
   * Rule: when a file has moved on since an answer, the version the answer
   * described is the newest one saved at or before the answer's time, and
   * the count of newer versions is how many were saved after it; with no
   * newer version, or none from before the answer, nothing is said.
   * Generalises: 3e1d7ddc1
   */
  it("names the newest version not written after the answer", async () => {
    const stamp = fc.record({
      version_id: fc.option(fc.stringMatching(/^v[0-9]{1,3}$/), { nil: undefined }),
      created_at: fc.oneof(fc.integer({ min: 0, max: 1000 }), fc.constant(-1)),
    });
    await fc.assert(
      fc.property(fc.uniqueArray(stamp, { maxLength: 8, selector: (s) => s.created_at }), fc.integer({ min: -10, max: 1010 }), (stamps, answered) => {
        const base = Date.UTC(2026, 0, 1);
        const versions = stamps.map((s) => ({ version_id: s.version_id, created_at: s.created_at < 0 ? "not a date" : new Date(base + s.created_at * 1000).toISOString() }));
        const answeredAt = base + answered * 1000;
        const known = stamps.filter((s) => s.version_id && s.created_at >= 0);
        const before = known.filter((s) => base + s.created_at * 1000 <= answeredAt).sort((x, y) => y.created_at - x.created_at);
        const newer = known.length - before.length;
        const found = versionAtAnswer(versions, answeredAt);
        if (!newer || !before.length) return void expect(found).toBeNull();
        expect(found).toEqual({ versionId: (before[0] as { version_id: string }).version_id, newer });
      }),
    );
  });
});

// ---------------------------------------------------------------------------
// The genome browser's popups.

/** What a genome file's INFO or attribute value can quote: text with `<`, `&`, quotes, no `>`. */
const popupText = fc.stringMatching(/^[A-Za-z0-9 <&;"'=.:/_-]{0,16}$/);

describe("genome browser feature popups", () => {
  /**
   * Rule: igv's popup markup reads as its text -- a line break as a space, a
   * `<` with no `>` after it kept -- and the rebuilt popup carries no markup
   * but its own rows.
   * Generalises: 2f7d9dec2
   */
  it("reads igv's markup as text and draws only its own rows", async () => {
    await fc.assert(
      fc.property(
        popupText,
        fc.array(popupText, { minLength: 1, maxLength: 4 }),
        fc.constantFrom("<br>", "<br/>", "<BR >", "<br\n/>"),
        (name, lines, br) => {
          // Entities are decoded once; keep `&` out of the comparison's way.
          fc.pre(!lines.some((line) => line.includes("&")) && !name.includes("&"));
          const html = popupHtml(null, [{ name, value: lines.join(br) }]);
          expect(html).toBe("<div><strong>" + escapeHtml(name) + "</strong> " + escapeHtml(lines.join(" ")) + "</div>");
        },
      ),
    );
    await fc.assert(
      fc.property(fc.array(fc.oneof(fc.string(), fc.record({ name: fc.string(), value: fc.string() }), fc.record({ html: fc.string() }))), (data) => {
        const html = popupHtml(null, data);
        if (html === false) return;
        for (const tag of html.match(/<\/?[A-Za-z][^>]*>/g) || []) {
          expect(["<div>", "</div>", "<strong>", "</strong>", "<hr>"]).toContain(tag);
        }
      }),
    );
  });
});

// ---------------------------------------------------------------------------
// Chemical structures.

const smiles = fc.stringMatching(/^[CNOSPFcno][CNOSPFcnoc1-9()=#@+\-[\]]{0,40}$/);

describe("structures drawn from SMILES and SD files", () => {
  /**
   * Rule: each SMILES line is drawn whole, however long, in file order (at
   * most 24), and each SD record's molblock runs from its title line, empty
   * or not, through its `M  END`.
   * Generalises: cd130adcc, 95b637bc6
   */
  it("draws every structure whole and in order", async () => {
    await fc.assert(
      fc.property(
        fc.array(
          fc.record({
            body: smiles,
            // The list cuts at 2000 characters: lengths on both sides of it.
            length: fc.oneof(fc.integer({ min: 1, max: 80 }), fc.integer({ min: 1990, max: 4000 })),
            name: fc.option(fc.stringMatching(/^[a-z]{1,8}$/), { nil: null }),
          }),
          { minLength: 1, maxLength: 30 },
        ),
        fc.constantFrom("\n", "\r\n"),
        (lines, eol) => {
          const full = lines.map((line) => line.body.repeat(Math.ceil(line.length / line.body.length)).slice(0, line.length));
          const text = ["# header comment", ...lines.map((line, i) => full[i] + (line.name ? " " + line.name : "")), ""].join(eol);
          const { items, total } = structureInputs(text, "mols.smi", renderers.smilesLines);
          expect(total).toBe(lines.length);
          expect(items.map((item) => item.data)).toEqual(full.slice(0, 24));
        },
      ),
    );
    await fc.assert(
      fc.property(
        fc.array(
          fc.record({
            // RDKit leaves an unnamed molecule's title line empty.
            title: fc.oneof(fc.constant(""), fc.stringMatching(/^[A-Za-z][A-Za-z0-9 ]{0,8}$/)),
            atoms: fc.integer({ min: 1, max: 4 }),
            data: fc.boolean(),
          }),
          { minLength: 1, maxLength: 6 },
        ),
        (records) => {
          const block = (r: { title: string; atoms: number }) =>
            [
              r.title,
              "     RDKit          2D",
              "",
              String(r.atoms).padStart(3) + "  0  0  0  0  0  0  0  0  0999 V2000",
              ...Array.from({ length: r.atoms }, () => "    0.0000    0.0000    0.0000 C   0  0  0  0  0  0  0  0  0  0  0  0"),
              "M  END",
            ].join("\n") + "\n";
          const text = records.map((r) => block(r) + (r.data ? ">  <ID>\nX1\n\n" : "") + "$$$$\n").join("");
          const parsed = sdfRecords(text);
          expect(parsed.map((r) => r.title)).toEqual(records.map((r) => r.title.trim()));
          expect(parsed.map((r) => r.molblock)).toEqual(records.map(block));
        },
      ),
    );
  });

  // RDKit writes an unnamed molecule's title line empty. In the first
  // record nothing precedes that line, and it is kept: the molblock has its
  // three header lines, and the program line ("RDKit 2D") is not the label.
  it("keeps an empty title line on the first SD record", () => {
    const block = "\n     RDKit          2D\n\n  1  0  0  0  0  0  0  0  0  0999 V2000\n    0.0000    0.0000    0.0000 C   0  0  0  0  0  0  0  0  0  0  0  0\nM  END\n";
    const [first] = sdfRecords(block + "$$$$\n");
    expect(first).toEqual({ title: "", molblock: block });
  });
});

// ---------------------------------------------------------------------------
// Pictures a Markdown report links.

const pathPart = fc.oneof(fc.stringMatching(/^[a-z0-9_]{1,6}$/), fc.constantFrom(".", "..", "", "图", "a b", "%2e%2e"));

describe("relative pictures in a Markdown report", () => {
  /**
   * Rule: a picture's path, read from the report's folder, resolves to a
   * clean workspace path (no empty, `.` or `..` part) or to nothing when it
   * climbs above the workspace root; a plain name is the report's sibling.
   * Generalises: 0941eea65
   */
  it("never resolves above the workspace root", async () => {
    await fc.assert(
      fc.property(
        fc.array(fc.stringMatching(/^[a-z0-9_]{1,6}$/), { maxLength: 3 }),
        fc.array(pathPart, { minLength: 1, maxLength: 6 }),
        fc.constantFrom("/", "\\"),
        fc.constantFrom("", "?v=2", "#top"),
        (reportDirs, parts, sep, suffix) => {
          const report = [...reportDirs, "report.md"].join("/");
          const resolved = siblingPath(report, parts.join(sep) + suffix);
          if (resolved === null) return;
          expect(resolved.startsWith("/")).toBe(false);
          for (const part of resolved.split("/")) expect(["", ".", ".."]).not.toContain(part);
          if (parts.every((p) => /^[a-z0-9_]+$/.test(p))) {
            expect(resolved).toBe([...reportDirs, ...parts].join("/"));
          }
          let depth = reportDirs.length;
          for (const p of parts.map((x) => (x === "%2e%2e" ? ".." : x))) {
            if (p === "..") depth -= 1;
            else if (p && p !== ".") depth += 1;
            expect(depth).toBeGreaterThanOrEqual(0);
          }
        },
      ),
    );
  });
});
