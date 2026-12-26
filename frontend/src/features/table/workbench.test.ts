import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  LEGACY_TABLE_PREVIEW_CHARACTERS,
  setArtifactsFetch,
  translate,
} from "../artifacts/api";
import { filesT } from "../artifacts/copy";
import { jsonResponse } from "../artifacts/http-stub";
import { planTableViewer, tableCatalogPosture } from "./catalog";
import { clampHistogram, MAX_TABLE_PROFILE_BINS, readApproximate } from "./histogram";
import {
  PROFILE_FORBIDDEN,
  tableExportPath,
  tableExportSearch,
  tableProfilePath,
  tableProfileSearch,
} from "./query";
import type { TableProfile, TableProfileColumn } from "./types";
import { renderTableArtifact } from "./workbench";
import { renderTableZones } from "./zones";

class FakeClassList {
  readonly tokens = new Set<string>();
  constructor(initial?: string) {
    if (initial) for (const t of initial.split(/\s+/).filter(Boolean)) this.tokens.add(t);
  }
  add(...names: string[]): void {
    for (const n of names) this.tokens.add(n);
  }
  contains(name: string): boolean {
    return this.tokens.has(name);
  }
  get value(): string {
    return [...this.tokens].join(" ");
  }
}

class FakeEl {
  tagName: string;
  classList: FakeClassList;
  children: FakeEl[] = [];
  parent: FakeEl | null = null;
  dataset: Record<string, string> = {};
  style: Record<string, string> = {};
  attrs: Record<string, string> = {};
  _text = "";
  _html = "";
  ownerDocument: FakeDoc;
  isConnected = true;
  disabled = false;
  placeholder = "";
  value = "";
  href = "";
  title = "";
  onclick: ((ev?: unknown) => void) | null = null;
  onchange: ((ev?: unknown) => void) | null = null;

  constructor(tag: string, doc: FakeDoc) {
    this.tagName = tag.toUpperCase();
    this.ownerDocument = doc;
    this.classList = new FakeClassList();
  }

  get className(): string {
    return this.classList.value;
  }
  set className(value: string) {
    this.classList = new FakeClassList(value);
  }

  get textContent(): string {
    if (this.children.length) return this.children.map((c) => c.textContent).join("");
    return this._text;
  }
  set textContent(value: string) {
    this.children = [];
    this._text = value == null ? "" : String(value);
  }

  get innerHTML(): string {
    return this._html || this.textContent;
  }
  set innerHTML(value: string) {
    this._html = value;
    this.children = [];
    // To a fixed point: one pass leaves `<<b>script>` as `<script>`, so a
    // test asserting on `.textContent` would read markup this double claims
    // to have stripped. Nothing here is a sanitiser -- it only has to not
    // lie about what it removed.
    let text = value,
      previous: string;
    do {
      previous = text;
      text = text.replace(/<[^>]+>/g, "");
    } while (text !== previous);
    this._text = text;
  }

  appendChild(child: FakeEl): FakeEl {
    child.parent = this;
    this.children.push(child);
    return child;
  }

  setAttribute(name: string, value: string): void {
    this.attrs[name] = String(value);
    if (name === "href") this.href = String(value);
    if (name.startsWith("data-")) this.dataset[name.slice(5).replace(/-([a-z])/g, (_, c) => c.toUpperCase())] = String(value);
  }
  getAttribute(name: string): string | null {
    if (name === "href") return this.href || this.attrs.href || null;
    const value = this.attrs[name];
    return value != null ? value : null;
  }

  querySelector(sel: string): FakeEl | null {
    return this.querySelectorAll(sel)[0] || null;
  }
  querySelectorAll(sel: string): FakeEl[] {
    const out: FakeEl[] = [];
    const walk = (node: FakeEl): void => {
      for (const child of node.children) {
        if (matchSel(child, sel)) out.push(child);
        walk(child);
      }
    };
    walk(this);
    return out;
  }
}

function matchSel(node: FakeEl, sel: string): boolean {
  const parts = sel.split(".");
  const tag = parts[0];
  const classes = parts.slice(1).filter(Boolean);
  if (tag && node.tagName !== tag.toUpperCase()) return false;
  return classes.every((cls) => node.classList.contains(cls));
}

class FakeDoc {
  body: FakeEl;
  constructor() {
    this.body = new FakeEl("body", this);
  }
  createElement(tag: string): FakeEl {
    return new FakeEl(tag, this);
  }
  createTextNode(text: string): FakeEl {
    const node = new FakeEl("#text", this);
    node.textContent = text;
    return node;
  }
}

function installDom(): FakeEl {
  const doc = new FakeDoc();
  vi.stubGlobal("document", doc);
  const host = doc.createElement("div");
  doc.body.appendChild(host);
  return host;
}

function numericBins(count: number, lo = 0, hi = 50): TableProfileColumn["histogram"] {
  if (count <= 1) return [{ start: lo, end: hi, count: 1 }];
  const width = (hi - lo) / count;
  const bins = [];
  for (let i = 0; i < count; i++) {
    bins.push({ start: lo + i * width, end: lo + (i + 1) * width, count: 1 });
  }
  return bins;
}

function profileFixture(partial: Partial<TableProfile> = {}): TableProfile {
  return {
    artifact_id: "art-1",
    version_id: "v1",
    checksum: "abc",
    filtered_rows: 51,
    approximate: false,
    schema_version: 1,
    columns: [
      {
        name: "n",
        type: "integer",
        missing: 0,
        unique: 51,
        min: 0,
        max: 50,
        mean: 25,
        histogram: numericBins(50, 0, 50),
      },
      {
        name: "label",
        type: "text",
        missing: 1,
        unique: 3,
        min: null,
        max: null,
        mean: null,
        histogram: [
          { value: "a", count: 10 },
          { value: "b", count: 5 },
        ],
      },
    ],
    filters: {},
    ...partial,
  };
}

const WORKBENCH_CAPS = ["view", "sort", "filter", "profile", "export"];

async function flush(): Promise<void> {
  for (let i = 0; i < 16; i++) await Promise.resolve();
}

describe("B-07 profile/export query contract", () => {
  it("profile requires version_id and never sends sort/dir/offset/limit", () => {
    expect(tableProfileSearch({ versionId: "", filters: { name: "a" } })).toBeNull();
    const search = tableProfileSearch({ versionId: "v1", filters: { name: "Al", n: "7" } });
    expect(search).not.toBeNull();
    expect(search!.get("version_id")).toBe("v1");
    expect(search!.get("q_name")).toBe("Al");
    expect(search!.get("q_n")).toBe("7");
    for (const name of PROFILE_FORBIDDEN) expect(search!.has(name)).toBe(false);
    const path = tableProfilePath("art-1", search!);
    expect(path.startsWith("/artifacts/art-1/table/profile?")).toBe(true);
    expect(path).toContain("version_id=v1");
    expect(path).not.toMatch(/[?&](sort|dir|offset|limit)=/);
  });

  it("export requires version_id, keeps sort/dir/q_, refuses offset/limit", () => {
    expect(tableExportSearch({ versionId: "", filters: {} })).toBeNull();
    const search = tableExportSearch({
      versionId: "v1",
      sort: "n",
      dir: "desc",
      filters: { name: "Al" },
    });
    expect(search!.get("version_id")).toBe("v1");
    expect(search!.get("sort")).toBe("n");
    expect(search!.get("dir")).toBe("desc");
    expect(search!.get("q_name")).toBe("Al");
    expect(search!.get("spreadsheet_safe")).toBe("1");
    expect(search!.has("offset")).toBe(false);
    expect(search!.has("limit")).toBe(false);
    const path = tableExportPath("art-1", search!);
    expect(path).toContain("/table/export.csv?");
    expect(path).toContain("version_id=v1");
    expect(path).not.toMatch(/[?&](offset|limit)=/);

    const rawSearch = tableExportSearch({
      versionId: "v1",
      filters: {},
      spreadsheetSafe: false,
    });
    expect(rawSearch!.has("spreadsheet_safe")).toBe(false);
  });
});

describe("histogram bounds + approximate pass-through", () => {
  it("clamps bins at 50 and keeps first-start / last-end", () => {
    const fifty = numericBins(50, 0, 50);
    const kept = clampHistogram(fifty);
    expect(kept.bins).toHaveLength(MAX_TABLE_PROFILE_BINS);
    expect(kept.clipped).toBe(false);
    expect(kept.bins[0]).toMatchObject({ start: 0 });
    expect(kept.bins[kept.bins.length - 1]).toMatchObject({ end: 50 });

    const overflow = numericBins(51, 0, 51);
    const clipped = clampHistogram(overflow);
    expect(clipped.bins.length).toBe(MAX_TABLE_PROFILE_BINS);
    expect(clipped.clipped).toBe(true);
    expect(clipped.bins[0]).toMatchObject({ start: 0 });
  });

  it("treats only true/'true' as approximate", () => {
    expect(readApproximate({ approximate: true })).toBe(true);
    expect(readApproximate({ approximate: "true" })).toBe(true);
    expect(readApproximate({ approximate: false })).toBe(false);
    expect(readApproximate({ approximate: "false" })).toBe(false);
    expect(readApproximate({ approximate: 1 })).toBe(false);
    expect(readApproximate({})).toBe(false);
  });
});

describe("three-zone rendering", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    setArtifactsFetch(null);
  });

  it("renders Schema, Distribution, Export; approximate is explicit; histogram stays ≤50", () => {
    const host = installDom();
    const posture = tableCatalogPosture({ capabilities: WORKBENCH_CAPS }, { workbenchOn: true });
    const plan = planTableViewer(posture);
    const profile = profileFixture({
      approximate: true,
      columns: [
        {
          name: "n",
          type: "integer",
          missing: 0,
          unique: 2,
          min: 0,
          max: 50,
          mean: 25,
          histogram: numericBins(51, 0, 51),
        },
        {
          name: "label",
          type: "text",
          missing: 0,
          unique: 2,
          min: null,
          max: null,
          mean: null,
          histogram: [{ value: "a", count: 3 }],
        },
      ],
    });
    renderTableZones(host as unknown as HTMLElement, profile, posture, {
      plan,
      exportHref: "/api/v1/artifacts/art-1/table/export.csv?version_id=v1&q_name=Al",
      versionId: "v1",
    });

    expect(host.querySelector(".wb-table-schema")).toBeTruthy();
    expect(host.querySelector(".wb-table-distribution")).toBeTruthy();
    expect(host.querySelector(".wb-table-export-zone")).toBeTruthy();

    const banner = host.querySelector(".wb-table-approx");
    expect(banner).toBeTruthy();
    expect(banner!.dataset.approximate).toBe("true");
    expect(banner!.textContent).toMatch(/近似|Approximate/i);
    expect(host.querySelector(".wb-table-zones")!.dataset.approximate).toBe("true");
    const unique = host.querySelector(".wb-table-unique-approx");
    expect(unique).toBeTruthy();
    expect(unique!.textContent).toMatch(/近似|approx/i);
    expect(unique!.textContent).not.toBe("2");

    const nCard = host.querySelectorAll(".wb-table-dist-col")[0];
    expect(nCard).toBeTruthy();
    expect(nCard!.dataset.column).toBe("n");
    const bars = nCard!.querySelectorAll(".wb-hist-bar");
    expect(bars.length).toBeGreaterThan(0);
    expect(bars.length).toBeLessThanOrEqual(MAX_TABLE_PROFILE_BINS);
    const chart = nCard!.querySelector(".wb-hist");
    expect(chart!.dataset.clipped).toBe("true");
    expect(Number(chart!.dataset.bins)).toBeLessThanOrEqual(MAX_TABLE_PROFILE_BINS);
    expect(bars[0]!.dataset.start).toBe("0");

    const link = host.querySelector("a.wb-table-export-link");
    expect(link).toBeTruthy();
    expect(link!.getAttribute("href")).toContain("/table/export.csv");
    expect(link!.getAttribute("href")).toContain("version_id=v1");
    expect(host.querySelector(".wb-table-parquet")).toBeNull();
  });

  it("does not show 近似 when approximate is false, and keeps histogram min/max bounds", () => {
    const host = installDom();
    const posture = tableCatalogPosture({ capabilities: WORKBENCH_CAPS }, { workbenchOn: true });
    renderTableZones(host as unknown as HTMLElement, profileFixture({ approximate: false }), posture, {
      plan: planTableViewer(posture),
      exportHref: "/api/v1/artifacts/art-1/table/export.csv?version_id=v1",
      versionId: "v1",
    });
    expect(host.querySelector(".wb-table-approx")).toBeNull();
    expect(host.querySelector(".wb-table-zones")!.dataset.approximate).toBe("false");
    expect(host.querySelector(".wb-table-unique-approx")).toBeNull();
    const unique = host.querySelector(".wb-table-unique");
    expect(unique!.textContent).toBe("51");
    const chart = host.querySelector(".wb-hist");
    expect(chart!.dataset.start).toBe("0");
    expect(chart!.dataset.end).toBe("50");
    expect(chart!.dataset.clipped).toBeUndefined();
    expect(Number(chart!.dataset.bins)).toBe(50);
  });

  it("claims parquet only when the catalog advertised it", () => {
    const host = installDom();
    const posture = tableCatalogPosture(
      { capabilities: [...WORKBENCH_CAPS, "parquet"] },
      { workbenchOn: true },
    );
    renderTableZones(host as unknown as HTMLElement, profileFixture(), posture, {
      plan: planTableViewer(posture),
      exportHref: "/api/v1/artifacts/art-1/table/export.csv?version_id=v1",
      versionId: "v1",
    });
    expect(host.querySelector(".wb-table-parquet")).toBeTruthy();
  });
});

describe("flag=0 fallback + workbench profile fetch", () => {
  beforeEach(() => {
    installDom();
  });
  afterEach(() => {
    vi.unstubAllGlobals();
    setArtifactsFetch(null);
  });

  it("flag=0 uses the legacy sheet and never hits /table/profile or export.csv", async () => {
    const calls: string[] = [];
    setArtifactsFetch(async (url) => {
      calls.push(String(url));
      return jsonResponse("name,n\na,1\nb,2");
    });
    const host = document.body.children[0] as unknown as FakeEl;
    renderTableArtifact(
      host as unknown as HTMLElement,
      { id: "art-1", filename: "t.csv", version_id: "v1" },
      "/files/t.csv",
      { workbenchOn: false, capabilities: [...WORKBENCH_CAPS, "parquet"] },
    );
    await flush();
    expect(calls.some((u) => u.includes("/table/profile"))).toBe(false);
    expect(calls.some((u) => u.includes("export.csv"))).toBe(false);
    expect(calls.some((u) => u.includes("/table?"))).toBe(false);
    expect(host.querySelector(".wb-table-schema")).toBeNull();
    expect(host.querySelector(".wb-table-approx")).toBeNull();
    expect(host.querySelector("table.sheet")).toBeTruthy();
  });

  it("draws every row of a table that writes inch marks in its cells", async () => {
    setArtifactsFetch(async () => jsonResponse('id,name,OD\n1,12" pipe,8.6\n2,elbow,6.6\n3,5" tee,5.5\n4,cap,4.5\n'));
    const host = document.body.children[0] as unknown as FakeEl;
    renderTableArtifact(
      host as unknown as HTMLElement,
      { id: "art-1", filename: "fittings_small.csv", version_id: "v1" },
      "/files/fittings_small.csv",
      { workbenchOn: false, capabilities: [] },
    );
    await flush();
    expect(host.querySelector(".renderer-note")!.textContent).toBe("4 rows × 3 columns");
    const cells = host.querySelector("table.sheet")!.querySelectorAll("tr").map((tr) => tr.querySelectorAll("td").map((td) => td.textContent));
    expect(cells.filter((row) => row.length)).toEqual([
      ["1", '12" pipe', "8.6"],
      ["2", "elbow", "6.6"],
      ["3", '5" tee', "5.5"],
      ["4", "cap", "4.5"],
    ]);
  });

  it("workbench fetches profile with version_id only and streams export via href", async () => {
    const calls: string[] = [];
    setArtifactsFetch(async (url) => {
      const u = String(url);
      calls.push(u);
      if (u.includes("/table/profile")) {
        expect(u).toContain("version_id=v1");
        expect(u).not.toMatch(/[?&](sort|dir|offset|limit)=/);
        return jsonResponse(profileFixture({ approximate: true }));
      }
      if (u.includes("/table?")) {
        return jsonResponse({
          artifact_id: "art-1",
          version_id: "v1",
          columns: ["n", "label"],
          rows: [[1, "a"]],
          total_rows: 51,
          offset: 0,
          limit: 50,
        });
      }
      throw new Error("unexpected fetch " + u);
    });
    const host = document.body.children[0] as unknown as FakeEl;
    renderTableArtifact(
      host as unknown as HTMLElement,
      { id: "art-1", filename: "t.csv", version_id: "v1" },
      "/files/t.csv",
      { workbenchOn: true, capabilities: WORKBENCH_CAPS },
    );
    await flush();
    expect(calls.some((u) => u.includes("/table/profile"))).toBe(true);
    expect(calls.some((u) => u.includes("export.csv"))).toBe(false);
    expect(host.querySelector(".wb-table-schema")).toBeTruthy();
    expect(host.querySelector(".wb-table-distribution")).toBeTruthy();
    const link = host.querySelector("a.wb-table-export-link");
    expect(link!.getAttribute("href")).toContain("/table/export.csv");
    expect(link!.getAttribute("href")).toContain("spreadsheet_safe=1");
    expect(link!.getAttribute("href")).toContain("version_id=v1");
    expect(host.querySelector(".wb-table-approx")).toBeTruthy();
  });
});

describe("workbench paging (AUDIT A65)", () => {
  beforeEach(() => {
    installDom();
  });
  afterEach(() => {
    vi.unstubAllGlobals();
    setArtifactsFetch(null);
  });

  function pageOf(total: number, offset: number) {
    const count = Math.max(0, Math.min(50, total - offset));
    return {
      artifact_id: "art-1", version_id: "v1", columns: ["n"],
      rows: Array.from({ length: count }, (_, i) => [offset + i]),
      total_rows: total, offset, limit: 50,
    };
  }

  function mount(serve: (offset: number) => Promise<unknown>, profile = async () => jsonResponse(profileFixture())) {
    const offsets: number[] = [];
    const profiles: string[] = [];
    setArtifactsFetch(async (url) => {
      const u = String(url);
      if (u.includes("/table/profile")) {
        profiles.push(u);
        return profile();
      }
      const offset = Number(new URL(u, "http://x").searchParams.get("offset"));
      offsets.push(offset);
      return jsonResponse(await serve(offset));
    });
    const host = document.body.children[0] as unknown as FakeEl;
    renderTableArtifact(host as unknown as HTMLElement, { id: "art-1", filename: "t.csv", version_id: "v1" }, "/files/t.csv", {
      workbenchOn: true, capabilities: WORKBENCH_CAPS,
    });
    const buttons = host.querySelectorAll("button");
    const meta = host.querySelector("div.wb-table-meta")!;
    return { host, offsets, profiles, prev: buttons[0]!, next: buttons[1]!, meta };
  }

  it("disables paging while a page loads and steps from the page on screen", async () => {
    let release!: () => void;
    const held = new Promise<void>((resolve) => { release = resolve; });
    const { offsets, prev, next, meta } = mount(async (offset) => {
      if (offset > 0) await held;
      return pageOf(60, offset);
    });
    await flush();
    expect(meta.textContent).toBe(translate("wb.table.meta", 60, 1, 50));
    expect([prev.disabled, next.disabled]).toEqual([true, false]);
    next.onclick?.();
    expect([prev.disabled, next.disabled]).toEqual([true, true]);
    // A second click that still got through asks for the same page, not rows 101+.
    next.onclick?.();
    release();
    await flush();
    expect(offsets).toEqual([0, 50, 50]);
    expect(meta.textContent).toBe(translate("wb.table.meta", 60, 51, 60));
    expect([prev.disabled, next.disabled]).toEqual([false, true]);
  });

  it("captions an empty table without a 1–0 range", async () => {
    const { meta, prev, next } = mount(async (offset) => pageOf(0, offset));
    await flush();
    expect(meta.textContent).toBe(translate("wb.table.meta", 0, 0, 0));
    expect([prev.disabled, next.disabled]).toEqual([true, true]);
  });

  it("reads the profile once per filter, not once per page or sort (AUDIT P13)", async () => {
    let refuse = false;
    const { host, profiles, prev, next } = mount(async (offset) => pageOf(120, offset), async () =>
      refuse ? jsonResponse({ error: "busy" }, 503) : jsonResponse(profileFixture()));
    await flush();
    next.onclick?.();
    await flush();
    prev.onclick?.();
    await flush();
    host.querySelector("th")!.onclick?.();
    await flush();
    expect(profiles).toHaveLength(1);
    const filter = host.querySelector("input.wb-filter")!;
    filter.value = "n:7";
    refuse = true;
    filter.onchange?.();
    await flush();
    expect(profiles).toHaveLength(2);
    expect(profiles[1]).toContain("q_n=7");
    // A refused read is retried by the next page, not replayed.
    refuse = false;
    next.onclick?.();
    await flush();
    expect(profiles).toHaveLength(3);
    expect(host.querySelector(".wb-table-schema")).toBeTruthy();
  });
});


describe("legacy table completeness and failure recovery (A2)", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    setArtifactsFetch(null);
  });

  it.each([
    ["below", LEGACY_TABLE_PREVIEW_CHARACTERS - 1, false],
    ["at", LEGACY_TABLE_PREVIEW_CHARACTERS, false],
    ["above", LEGACY_TABLE_PREVIEW_CHARACTERS + 1, true],
  ])("marks a source fallback %s the 300k display limit only when truncated", async (_label, length, truncated) => {
    const host = installDom();
    // A single long line is not a table, so the legacy path falls back to source.
    setArtifactsFetch(async () => new Response("x".repeat(Number(length))));
    renderTableArtifact(
      host as unknown as HTMLElement,
      { id: "art-1", filename: "t.csv", version_id: "v1" },
      "/api/v1/artifacts/versions/v1",
      { workbenchOn: false, capabilities: WORKBENCH_CAPS },
    );
    await vi.waitFor(() => expect(host.querySelector("pre")).toBeTruthy(), { timeout: 3000 });
    const notice = host.querySelector(".renderer-completeness");
    if (!truncated) {
      // A complete prefix renders exactly as before: no truncation notice.
      expect(notice).toBeNull();
      expect(host.querySelector("pre")?.textContent.length).toBe(Number(length));
      return;
    }
    await vi.waitFor(() => expect(host.querySelector(".renderer-completeness")).toBeTruthy(), { timeout: 3000 });
    expect(host.querySelector(".renderer-completeness")!.dataset.state).toBe("partial");
    expect(host.querySelector(".renderer-completeness")!.attrs.role).toBe("status");
    expect(host.querySelector(".renderer-completeness")!.textContent).toBe(
      filesT("viewer.preview.partial", LEGACY_TABLE_PREVIEW_CHARACTERS.toLocaleString()),
    );
    expect(host.querySelector("a")?.href).toBe("/api/v1/artifacts/versions/v1");
    expect(host.querySelector("pre")?.textContent.length).toBe(LEGACY_TABLE_PREVIEW_CHARACTERS);
  });

  it("shows a classified failure with retry instead of a blank success", async () => {
    const host = installDom();
    let attempts = 0;
    setArtifactsFetch(async () => {
      attempts += 1;
      if (attempts === 1) return new Response("boom", { status: 500 });
      return new Response("a,b\n1,2");
    });
    renderTableArtifact(
      host as unknown as HTMLElement,
      { id: "art-1", filename: "t.csv", version_id: "v1" },
      "/api/v1/artifacts/versions/v1",
      { workbenchOn: false, capabilities: WORKBENCH_CAPS },
    );
    await vi.waitFor(() => expect(host.querySelector(".renderer-fallback")).toBeTruthy(), { timeout: 3000 });
    expect(host.querySelector(".renderer-fallback")!.textContent).toContain(
      filesT("viewer.read.failedStatus", 500),
    );
    const retry = host.querySelectorAll("button").find((node) => node.textContent === filesT("viewer.read.retry"));
    expect(retry).toBeDefined();
    retry!.onclick?.();
    await vi.waitFor(() => expect(host.querySelector("table.sheet")).toBeTruthy(), { timeout: 3000 });
    expect(attempts).toBe(2);
  });
});
