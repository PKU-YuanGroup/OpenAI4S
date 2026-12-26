/**
 * G-114: a finished answer's delivered files are thumbnail cards.
 *
 * Vitest runs in node with no DOM, so this file carries a small one, with a
 * parser just big enough for what `renderMd` emits: the cards are built from
 * the server's own completion Markdown rendered the way a message is.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { setLang } from "../../i18n/runtime";
import { artifacts } from "../../stores/artifacts";
import {
  cardAnswerFiles,
  codeLanguage,
  columnType,
  fileKind,
  isArtifactsHeading,
  resetAnswerFileReads,
  tableShapeText,
  tableSummary,
} from "./answerFiles";
import { embedArtifactFigures } from "./figures";
import { renderStored } from "./list";
import { flushRender, type LiveStream } from "./stream";

// --------------------------------------------------------------------------
// A small DOM
// --------------------------------------------------------------------------

const VOID = new Set(["BR", "IMG", "HR", "INPUT", "META", "LINK"]);

class FakeText {
  parentNode: FakeEl | null = null;
  constructor(public data: string) {}
  get textContent(): string {
    return this.data;
  }
  get nextSibling(): FakeNode | null {
    return sibling(this, 1);
  }
}

type FakeNode = FakeEl | FakeText;

function sibling(node: FakeNode, step: number): FakeNode | null {
  const all = node.parentNode ? node.parentNode.childNodes : [];
  return all[all.indexOf(node) + step] || null;
}

function decode(text: string): string {
  return text
    .replace(/&lt;/g, "<")
    .replace(/&gt;/g, ">")
    .replace(/&quot;/g, '"')
    .replace(/&#39;/g, "'")
    .replace(/&amp;/g, "&");
}

class FakeEl {
  parentNode: FakeEl | null = null;
  childNodes: FakeNode[] = [];
  id = "";
  dataset: Record<string, string> = {};
  style: Record<string, string> = {};
  title = "";
  alt = "";
  src = "";
  loading = "";
  decoding = "";
  onclick: (() => void) | null = null;
  onerror: (() => void) | null = null;
  clicks = 0;
  private tokens = new Set<string>();
  private attrs = new Map<string, string>();
  readonly classList = {
    add: (...names: string[]) => names.forEach((name) => this.tokens.add(name)),
    remove: (...names: string[]) => names.forEach((name) => this.tokens.delete(name)),
    contains: (name: string) => this.tokens.has(name),
    toggle: (name: string, force?: boolean) => {
      const on = force === undefined ? !this.tokens.has(name) : force;
      if (on) this.tokens.add(name);
      else this.tokens.delete(name);
      return on;
    },
  };
  constructor(public tagName: string) {
    this.tagName = tagName.toUpperCase();
  }
  get className(): string {
    return [...this.tokens].join(" ");
  }
  set className(value: string) {
    this.tokens = new Set(String(value).split(/\s+/).filter(Boolean));
  }
  get children(): FakeEl[] {
    return this.childNodes.filter((node): node is FakeEl => node instanceof FakeEl);
  }
  get firstChild(): FakeNode | null {
    return this.childNodes[0] || null;
  }
  get nextSibling(): FakeNode | null {
    return sibling(this, 1);
  }
  get nextElementSibling(): FakeEl | null {
    const all = this.parentNode ? this.parentNode.children : [];
    return all[all.indexOf(this) + 1] || null;
  }
  get textContent(): string {
    return this.childNodes.map((node) => node.textContent).join("");
  }
  set textContent(value: string) {
    this.childNodes.forEach((node) => (node.parentNode = null));
    this.childNodes = [];
    if (value) this.appendChild(new FakeText(String(value)));
  }
  set innerHTML(html: string) {
    this.textContent = "";
    parseInto(this, String(html));
  }
  setAttribute(name: string, value: string): void {
    if (name === "class") this.className = value;
    else this.attrs.set(name, String(value));
  }
  getAttribute(name: string): string | null {
    if (name === "class") return this.className;
    return this.attrs.has(name) ? (this.attrs.get(name) as string) : null;
  }
  removeAttribute(name: string): void {
    this.attrs.delete(name);
  }
  appendChild<T extends FakeNode>(node: T): T {
    if (node.parentNode) node.parentNode.removeChild(node);
    node.parentNode = this;
    this.childNodes.push(node);
    return node;
  }
  insertBefore<T extends FakeNode>(node: T, ref: FakeNode | null): T {
    if (!ref) return this.appendChild(node);
    if (node.parentNode) node.parentNode.removeChild(node);
    node.parentNode = this;
    this.childNodes.splice(this.childNodes.indexOf(ref), 0, node);
    return node;
  }
  removeChild<T extends FakeNode>(node: T): T {
    this.childNodes = this.childNodes.filter((child) => child !== node);
    node.parentNode = null;
    return node;
  }
  remove(): void {
    this.parentNode?.removeChild(this);
  }
  click(): void {
    this.clicks += 1;
  }
  private matches(selector: string): boolean {
    const tag = (selector.match(/^[a-zA-Z][\w-]*/) || [""])[0].toUpperCase();
    const classes = [...selector.matchAll(/\.([\w-]+)/g)].map((m) => m[1] || "");
    const attr = /\[([\w-]+)\^="([^"]*)"\]/.exec(selector);
    if (tag && tag !== this.tagName) return false;
    if (!classes.every((name) => this.tokens.has(name))) return false;
    return !attr || String(this.getAttribute(attr[1] as string) || "").startsWith(attr[2] as string);
  }
  closest(selector: string): FakeEl | null {
    let node: FakeEl | null = this;
    while (node && !node.matches(selector)) node = node.parentNode;
    return node;
  }
  querySelectorAll(selector: string): FakeEl[] {
    const last = selector.trim().split(/\s+/).pop() || "";
    const out: FakeEl[] = [];
    const walk = (node: FakeEl): void => {
      for (const child of node.children) {
        if (child.matches(last)) out.push(child);
        walk(child);
      }
    };
    walk(this);
    return out;
  }
  querySelector(selector: string): FakeEl | null {
    return this.querySelectorAll(selector)[0] || null;
  }
}

/** Tags, attributes and text, as `renderMd` writes them. */
function parseInto(root: FakeEl, html: string): void {
  let at = root;
  const re = /<\/?([a-zA-Z][\w-]*)([^>]*)>|([^<]+)/g;
  for (const m of html.matchAll(re)) {
    if (m[3] != null) {
      at.appendChild(new FakeText(decode(m[3])));
      continue;
    }
    const name = (m[1] as string).toUpperCase();
    if (m[0].startsWith("</")) {
      while (at !== root && at.tagName !== name) at = at.parentNode as FakeEl;
      if (at !== root) at = at.parentNode as FakeEl;
      continue;
    }
    const node = new FakeEl(name);
    for (const a of (m[2] || "").matchAll(/([\w-]+)="([^"]*)"/g)) node.setAttribute(a[1] as string, decode(a[2] as string));
    at.appendChild(node);
    if (!VOID.has(name) && !m[0].endsWith("/>")) at = node;
  }
}

class FakeDoc {
  body = new FakeEl("body");
  createElement(tag: string): FakeEl {
    return new FakeEl(tag);
  }
  createTextNode(data: string): FakeText {
    return new FakeText(data);
  }
  createDocumentFragment(): FakeEl {
    return new FakeEl("#fragment");
  }
  getElementById(): null {
    return null;
  }
  querySelector(): null {
    return null;
  }
  querySelectorAll(): FakeEl[] {
    return [];
  }
}

// --------------------------------------------------------------------------

const V = (id: string): string => `/api/v1/artifacts/versions/${id}`;

/** What `server/completions.py` writes for four files of four kinds. */
const ANSWER = [
  "The fits are done; the slope is 2.1.",
  "",
  "Artifacts:",
  `- [report.md](${V("v-md")}) — The summary report`,
  `- [fig1_survival.png](${V("v-png")}) — Survival curves by arm`,
  `- [fit.py](${V("v-py")}) — The fitting script`,
  `- [wells.csv](${V("v-csv")}) — Per-well fits`,
].join("\n");

const BYTES: Record<string, string> = {
  [V("v-md")]: "# Growth report\n\nThe fit **converged** for [all wells](https://example.org).\n",
  [V("v-py")]: "import numpy as np\n\ndef fit(x):\n    return np.polyfit(x, 1)\n",
  [V("v-csv")]: "well,slope,date,ok\nA1,2.1,2026-01-02,true\nA2,1.9,2026-01-02,false\nA3,NA,2026-01-03,true\n",
};

let doc: FakeDoc;

beforeEach(async () => {
  await setLang("en");
  resetAnswerFileReads();
  doc = new FakeDoc();
  vi.stubGlobal("document", doc);
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string) =>
      BYTES[url] != null
        ? new Response(BYTES[url], { headers: { "content-type": "text/plain; charset=utf-8" } })
        : new Response('{"error":"gone"}', { status: 404, headers: { "content-type": "application/json" } }),
    ),
  );
});

afterEach(async () => {
  // Let every thumbnail read finish while the fake document is still there.
  await settle();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  await setLang("en");
});

/** The answer's Markdown block after a message renders it. */
function renderAnswer(text = ANSWER): FakeEl {
  const host = doc.createElement("div");
  host.id = "messages";
  doc.body.appendChild(host);
  vi.spyOn(doc, "getElementById").mockImplementation(((id: string) => (id === "messages" ? host : null)) as never);
  vi.spyOn(doc, "querySelector").mockImplementation(((sel: string) => (sel === "#messages" ? host : null)) as never);
  const row = renderStored({ role: "assistant", content: text, message_id: "m-1" }) as unknown as FakeEl;
  return row.querySelector(".md") as FakeEl;
}

const settle = async (): Promise<void> => {
  for (let i = 0; i < 20; i += 1) await new Promise((resolve) => setTimeout(resolve, 0));
};

function cards(md: FakeEl): FakeEl[] {
  return md.querySelectorAll("li.af-card");
}

describe("the pieces of a file card (G-114)", () => {
  it("recognises the server's heading in both languages", () => {
    expect(isArtifactsHeading("Artifacts:")).toBe(true);
    expect(isArtifactsHeading("产物：")).toBe(true);
    expect(isArtifactsHeading("Other files (3):")).toBe(false);
    expect(isArtifactsHeading("Artifacts: see below")).toBe(false);
  });

  it("tells the kind of thumbnail from the name", () => {
    expect(["a.png", "b.md", "c.py", "d.R", "e.csv", "f.tsv", "g.txt", "h.pdf"].map(fileKind)).toEqual([
      "image",
      "markdown",
      "code",
      "code",
      "table",
      "table",
      "file",
      "file",
    ]);
    expect(codeLanguage("fit.py")).toBe("python");
    expect(codeLanguage("model.R")).toBe("r");
  });

  it("reads a column's type from every value present", () => {
    expect(columnType(["1", "2.5", "-3e4", "NA", ""])).toBe("number");
    expect(columnType(["2026-01-02", "2026-01-03 10:00"])).toBe("date");
    expect(columnType(["true", "FALSE", "yes"])).toBe("boolean");
    expect(columnType(["A1", "2"])).toBe("text");
    expect(columnType(["", "NA"])).toBe("empty");
  });

  it("counts a whole table exactly and a prefix as a lower bound, without its cut row", () => {
    const whole = tableSummary(BYTES[V("v-csv")] as string, "wells.csv", false);
    expect(whole).toEqual({
      rows: 3,
      atLeast: false,
      columns: [
        { name: "well", type: "text" },
        { name: "slope", type: "number" },
        { name: "date", type: "date" },
        { name: "ok", type: "boolean" },
      ],
    });
    expect(tableShapeText(whole!)).toBe("3 rows × 4 columns");
    const prefix = tableSummary("a\tb\n1\tx\n2\ty\n3\t", "t.tsv", true);
    expect(prefix?.rows).toBe(2);
    expect(prefix?.atLeast).toBe(true);
    expect(tableShapeText(prefix!)).toBe("at least 2 rows × 2 columns");
  });

  it("counts the rows of a table that writes inch marks in its cells", () => {
    const table = tableSummary('id,name,OD\n1,12" pipe,8.6\n2,elbow,6.6\n3,5" tee,5.5\n4,cap,4.5\n', "fittings_small.csv", false);
    expect(tableShapeText(table!)).toBe("4 rows × 3 columns");
    expect(table?.columns.map((column) => column.type)).toEqual(["number", "text", "number"]);
  });

  it("gives a column no type where a prefix holds no whole row", () => {
    const contigs = "contig,length,sequence\nc1,300000," + "ACGT".repeat(20);
    expect(tableSummary(contigs, "contigs.csv", true)).toEqual({
      rows: 0,
      atLeast: true,
      columns: [{ name: "contig" }, { name: "length" }, { name: "sequence" }],
    });
    expect(tableSummary("contig,length\n", "contigs.csv", false)?.columns[0]).toEqual({ name: "contig", type: "empty" });
  });

  it("counts no line of the cell a prefix was cut in as a row", () => {
    const prefix = tableSummary('id,note\n1,plain\n2,"first line\nsecond line\nthird li', "notes.csv", true);
    expect(prefix).toMatchObject({ rows: 1, atLeast: true });
  });

  it("words the shape in the UI language", async () => {
    await setLang("zh");
    expect(tableShapeText({ rows: 1204, atLeast: false, columns: [{ name: "a", type: "text" }] })).toBe("1,204 行 × 1 列");
  });
});

describe("a finished answer's files (G-114)", () => {
  it("turns the Artifacts list into one card per file, keeping each link, its words and the stored text", async () => {
    const md = renderAnswer();
    const list = md.querySelector("ul") as FakeEl;
    expect(list.classList.contains("answer-files")).toBe(true);
    expect(list.getAttribute("role")).toBe("list");
    const made = cards(md);
    expect(made.map((card) => card.className)).toEqual([
      "af-card af-markdown",
      "af-card af-image",
      "af-card af-code",
      "af-card af-table",
    ]);
    // The links are the same links, still in the answer's Markdown block.
    const links = md.querySelectorAll('a[href^="/api/v1/artifacts/"]');
    expect(links.map((a) => [a.getAttribute("href"), a.textContent])).toEqual([
      [V("v-md"), "report.md"],
      [V("v-png"), "fig1_survival.png"],
      [V("v-py"), "fit.py"],
      [V("v-csv"), "wells.csv"],
    ]);
    expect(links.every((a) => a.closest(".md") === md)).toBe(true);
    expect(made.map((card) => card.querySelector(".af-desc")?.textContent)).toEqual([
      "The summary report",
      "Survival curves by arm",
      "The fitting script",
      "Per-well fits",
    ]);
    // The figure is its card's picture, not a full-width image under a link.
    expect(md.querySelectorAll("img.msg-fig")).toHaveLength(0);
    const img = made[1]?.querySelector("img.af-img") as FakeEl;
    expect(img.src).toBe(V("v-png"));
    expect(img.loading).toBe("lazy");
    // The picture repeats the name; the link is what a keyboard reaches.
    expect(made.every((card) => card.querySelector(".af-thumb")?.getAttribute("aria-hidden") === "true")).toBe(true);
    // Copy and the rating key read the stored row, not the cards.
    const row = md.parentNode as unknown as { _messageText?: string };
    expect(row._messageText).toBe(ANSWER);

    await settle();
    // A rendered excerpt of the report, with no link of its own to follow.
    const report = made[0]?.querySelector(".af-md") as FakeEl;
    expect(report.querySelector("h1")?.textContent).toBe("Growth report");
    expect(report.querySelectorAll("a").every((a) => a.getAttribute("href") === null)).toBe(true);
    // A tinted excerpt of the script.
    const code = made[2]?.querySelector("pre.af-code") as FakeEl;
    expect(code.textContent).toContain("def fit(x):");
    expect(code.querySelectorAll("span").length).toBeGreaterThan(0);
    // The table's shape and its columns' types.
    const table = made[3]?.querySelector(".af-table") as FakeEl;
    expect(table.querySelector(".af-shape")?.textContent).toBe("3 rows × 4 columns");
    expect(table.querySelectorAll(".af-col").map((col) => col.textContent)).toEqual([
      "welltext",
      "slopenumber",
      "datedate",
    ]);
    expect(table.querySelector(".af-more")?.textContent).toBe("+1 more");
    // The script reads light on dark, as the conversation's code blocks do.
    expect(made[2]?.querySelector(".af-thumb")?.classList.contains("af-dark")).toBe(true);
  });

  it("draws no type beside a column of which no whole row was read", async () => {
    BYTES[V("v-long")] = "contig,length\nc1," + "4".repeat(300_000);
    const md = renderAnswer(`Artifacts:\n- [contigs.csv](${V("v-long")})`);
    await settle();
    const table = cards(md)[0]?.querySelector(".af-table") as FakeEl;
    expect(table.querySelector(".af-shape")?.textContent).toBe("at least 0 rows × 2 columns");
    expect(table.querySelectorAll(".af-col").map((col) => col.textContent)).toEqual(["contig", "length"]);
  });

  it("opens the file from its picture as its link does", () => {
    const md = renderAnswer();
    const card = cards(md)[3] as FakeEl;
    (card.querySelector(".af-thumb") as FakeEl).onclick?.();
    expect((card.querySelector("a.af-name") as FakeEl).clicks).toBe(1);
  });

  it("puts the server's kind groups in one grid, in their order, each card naming its group", () => {
    const md = renderAnswer(
      [
        "Artifacts:",
        "- Reports",
        `  - [report.md](${V("v-md")}) — The summary report`,
        "- Figures",
        `  - [fig1.png](${V("v-png")}) — Curves`,
        `  - [fig2.png](${V("v-png2")})`,
      ].join("\n"),
    );
    const outer = md.querySelector("ul") as FakeEl;
    expect(outer.classList.contains("answer-files")).toBe(true);
    expect(md.querySelectorAll("ul")).toHaveLength(1);
    expect(outer.children).toEqual(cards(md));
    expect(cards(md).map((card) => card.querySelector(".af-kind")?.textContent + " / " + card.querySelector("a.af-name")?.textContent)).toEqual([
      "Reports / report.md",
      "Figures / fig1.png",
      "Figures / fig2.png",
    ]);
    // A file with no description has none.
    expect(cards(md)[2]?.querySelector(".af-desc")).toBeNull();
  });

  it("leaves the folded other files a list, and a list it does not recognise as it was", () => {
    const md = renderAnswer(
      [
        "Artifacts:",
        `- [report.md](${V("v-md")}) — The summary report`,
        "",
        "Other files (2):",
        `- [a.csv](${V("v-a")})`,
        `- [b.csv](${V("v-b")})`,
        "",
        "A list of my own:",
        `- [notes.md](${V("v-n")})`,
      ].join("\n"),
    );
    expect(cards(md)).toHaveLength(1);
    const folded = md.querySelector("details.answer-other-files") as FakeEl;
    expect(folded.querySelectorAll("li.af-card")).toHaveLength(0);
    expect(folded.querySelectorAll("li")).toHaveLength(2);

    const unavailable = renderAnswer(
      ["Artifacts:", `- report.md (this turn's snapshot is unavailable; [current file](/api/v1/artifacts/a-1))`].join("\n"),
    );
    expect(cards(unavailable)).toHaveLength(0);
    expect((unavailable.querySelector("ul") as FakeEl).className).toBe("");
  });

  it("shows the file's kind and extension when its bytes cannot be read", async () => {
    const md = renderAnswer(["Artifacts:", `- [gone.md](${V("v-gone")}) — Removed`, `- [paper.pdf](${V("v-pdf")})`].join("\n"));
    await settle();
    const [gone, pdf] = cards(md) as [FakeEl, FakeEl];
    expect(gone.querySelector(".af-thumb")?.classList.contains("af-plain")).toBe(true);
    expect(gone.querySelector(".af-ext")?.textContent).toBe("MD");
    // A kind with no picture is never read.
    expect(pdf.querySelector(".af-ext")?.textContent).toBe("PDF");
    expect((fetch as unknown as ReturnType<typeof vi.fn>).mock.calls.map((call) => call[0])).toEqual([V("v-gone")]);
  });

  it("is the same in the live answer as in a reopened one", () => {
    const reopened = renderAnswer();
    const live = doc.createElement("div");
    live.className = "md";
    const st = { md: live, text: ANSWER, _raf: null, _dirty: true } as unknown as LiveStream;
    flushRender(st, true);
    const shape = (md: FakeEl): string[] =>
      cards(md).map((card) => card.className + " :: " + card.querySelector("a.af-name")?.textContent);
    expect(shape(live)).toEqual(shape(reopened));
    // Painting the same block again adds nothing.
    expect(cardAnswerFiles(live as unknown as ParentNode)).toBe(0);
    embedArtifactFigures(live);
    expect(cards(live)).toHaveLength(4);
  });
});

describe("a delivered Word file's card (H-104)", () => {
  const SUMMARY_URL = "/api/v1/artifacts/a-doc/word-preview?version_id=v-doc";

  afterEach(() => {
    artifacts.value = [];
    delete BYTES[SUMMARY_URL];
  });

  it("shows the text the server read from the document, set as text", async () => {
    expect(fileKind("brief.docx")).toBe("word");
    artifacts.value = [{ id: "a-doc", filename: "brief.docx", version_id: "v-doc" }];
    BYTES[SUMMARY_URL] = JSON.stringify({
      word_count: 6,
      excerpt: "Quarterly brief\n<b>Results</b> improved.",
      truncated: false,
    });
    const md = renderAnswer(["Artifacts:", `- [brief.docx](${V("v-doc")}) — The brief`].join("\n"));
    const card = cards(md)[0] as FakeEl;
    expect(card.className).toBe("af-card af-word");
    await settle();
    const box = card.querySelector(".af-word") as FakeEl;
    expect(box.querySelectorAll("p").map((p) => p.textContent)).toEqual(["Quarterly brief", "<b>Results</b> improved."]);
    expect(box.querySelectorAll("b")).toHaveLength(0);
    // The zip's own bytes are never read for a picture.
    expect((fetch as unknown as ReturnType<typeof vi.fn>).mock.calls.map((call) => call[0])).toEqual([SUMMARY_URL]);
  });

  it("falls back to the file's kind and extension when there is no excerpt", async () => {
    const md = renderAnswer(["Artifacts:", `- [brief.docx](${V("v-doc")})`].join("\n"));
    await settle();
    const card = cards(md)[0] as FakeEl;
    expect(card.querySelector(".af-thumb")?.classList.contains("af-plain")).toBe(true);
    expect(card.querySelector(".af-ext")?.textContent).toBe("DOCX");
    // The session knows no such file: nothing is asked for.
    expect((fetch as unknown as ReturnType<typeof vi.fn>).mock.calls).toHaveLength(0);
  });
});

describe("an answer that delivered hundreds of files (R1-UIA-20)", () => {
  /** What `server/completions.py` writes for a Cell that wrote `n` tables. */
  const MANY = (n: number): string =>
    ["Wrote the tables.", "", "Artifacts:", ...Array.from({ length: n }, (_, i) => `- [table_${i}.csv](${V(`v-${i}`)})`)].join("\n");
  const names = (md: FakeEl): string[] => cards(md).map((card) => card.querySelector("a.af-name")?.textContent || "");
  const moreButton = (md: FakeEl): FakeEl | null => md.querySelector("button.af-more-files");
  const press = (button: FakeEl | null): void => (button?.onclick as () => void)();
  const reads = (): number => (fetch as unknown as ReturnType<typeof vi.fn>).mock.calls.length;

  afterEach(() => {
    artifacts.value = [];
  });

  it("shows the first 12 cards and one '+N more' that adds 48 in place, reading only what it shows", async () => {
    const md = renderAnswer(MANY(300));
    expect(names(md)).toEqual(Array.from({ length: 12 }, (_, i) => `table_${i}.csv`));
    const button = moreButton(md) as FakeEl;
    expect(button.textContent).toBe("+288 more");
    // The control is the grid's last item, so the list stays a list.
    const grid = md.querySelector("ul.answer-files") as FakeEl;
    expect(grid.children.at(-1)?.className).toBe("af-more-item");
    await settle();
    expect(reads()).toBe(12);

    press(button);
    expect(names(md)).toHaveLength(60);
    expect(names(md)[59]).toBe("table_59.csv");
    expect(button.textContent).toBe("+240 more");
    expect(grid.children.at(-1)?.className).toBe("af-more-item");
    await settle();
    expect(reads()).toBe(60);

    for (let i = 0; i < 5; i += 1) press(button);
    expect(names(md)).toEqual(Array.from({ length: 300 }, (_, i) => `table_${i}.csv`));
    expect(moreButton(md)).toBeNull();
  });

  it("folds nothing at 13 files, and never leaves one file behind '+1 more'", () => {
    expect(names(renderAnswer(MANY(13)))).toHaveLength(13);
    const md = renderAnswer(MANY(61));
    expect(moreButton(md)?.textContent).toBe("+49 more");
    press(moreButton(md));
    expect(names(md)).toHaveLength(61);
    expect(moreButton(md)).toBeNull();
  });

  it("keeps a starred or cited file out of the fold, also when the file list arrives after the answer", () => {
    artifacts.value = [
      { id: "a-200", filename: "table_200.csv", version_id: "v-200", cited: true },
      { id: "a-201", filename: "table_201.csv", version_id: "v-201", priority: 1 },
    ];
    const live = renderAnswer(MANY(300));
    expect(names(live).slice(12)).toEqual(["table_200.csv", "table_201.csv"]);
    expect(moreButton(live)?.textContent).toBe("+286 more");

    // Reopened: the messages are drawn first, the session's files after.
    artifacts.value = [];
    const reopened = renderAnswer(MANY(300));
    expect(names(reopened)).toHaveLength(12);
    artifacts.value = [
      { id: "a-200", filename: "table_200.csv", version_id: "v-200", cited: true },
      { id: "a-201", filename: "table_201.csv", version_id: "v-201", priority: 1 },
    ];
    expect(names(reopened)).toEqual(names(live));
    expect(moreButton(reopened)?.textContent).toBe("+286 more");
  });

  it("words the control in the page's language", async () => {
    await setLang("zh");
    expect(moreButton(renderAnswer(MANY(300)))?.textContent).toBe("+288 更多");
  });
});
