import { readFileSync } from "node:fs";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { resetStoreFields } from "../../stores/signal-field";
import { abortPreviewReads, setArtifactsFetch } from "./api";
import { filesT } from "./copy";
import { isJsonArtifact, JSON_CHILD_PAGE, jsonTree } from "./json-view";
import { renderArtifactDescriptor, renderStructuredText } from "./renderers";
import type { ArtifactRow } from "./types";
import { asElement, stubDocument, stubRoot, StubNode } from "./viewer-dom-stub";

/** H-102: a JSON file's table no longer hides the rest of the document. */
describe("JSON table with the raw document (H-102)", () => {
  const settle = () => new Promise<void>((resolve) => setTimeout(resolve, 0));
  const doc = {
    experiment: { name: "pilot", operator: "A. Chen", date: "2026-11-01", notes: null },
    rows: Array.from({ length: 5 }, (_, i) => ({ well: `A${i + 1}`, od: 0.1 * i, a: 1, b: 2, c: 3, ok: true })),
  };
  const text = JSON.stringify(doc, null, 2);
  const row: ArtifactRow = { id: "j1", filename: "data.json", version_id: "v1", content_type: "application/json" };
  const descriptor = (id: string, label: string) => ({
    artifact_id: "j1",
    version_id: "v1",
    matched_by: "extension",
    trusted_html: false,
    renderer: { renderer_id: id, label },
  });

  beforeEach(() => {
    resetStoreFields();
    abortPreviewReads();
    vi.stubGlobal("document", stubDocument());
  });
  afterEach(() => {
    setArtifactsFetch(null);
    abortPreviewReads();
    vi.unstubAllGlobals();
    resetStoreFields();
  });

  async function open(a: ArtifactRow, body: string): Promise<StubNode> {
    setArtifactsFetch(async () => new Response(body));
    const root = stubRoot();
    renderArtifactDescriptor(asElement(root), a, descriptor("text", "Text"));
    for (let i = 0; i < 3; i++) await settle();
    return root;
  }
  const tabs = (root: StubNode) => root.querySelectorAll(".json-tab");
  const keys = (node: StubNode) => node.querySelectorAll(".json-key").map((k) => k.textContent);

  it("keeps the table and adds a Raw JSON tab with the whole document", async () => {
    const root = await open(row, text);
    const [tableTab, rawTab] = tabs(root);
    expect(tableTab?.textContent).toBe(filesT("viewer.json.table"));
    expect(rawTab?.textContent).toBe(filesT("viewer.json.raw"));
    expect(tableTab?.getAttribute("aria-selected")).toBe("true");
    const [tablePane, rawPane] = root.querySelectorAll(".json-pane") as [StubNode, StubNode];
    expect(tablePane.querySelectorAll("table")).toHaveLength(1);
    expect(tablePane.hidden).toBe(false);
    expect(rawPane.hidden).toBe(true);
    // Nothing is built for the raw tab until it is opened.
    expect(rawPane.children).toHaveLength(0);

    rawTab!.dispatch("click");
    expect(rawPane.hidden).toBe(false);
    expect(tablePane.hidden).toBe(true);
    expect(rawTab?.getAttribute("aria-selected")).toBe("true");
    // The object beside `rows`, which the viewer used to drop, is there.
    expect(keys(rawPane)).toEqual(["experiment", "rows"]);
    const [experiment, rows] = rawPane.querySelectorAll(".json-node").slice(1) as [StubNode, StubNode];
    expect(rows.querySelector(".json-count")?.textContent).toBe(filesT("viewer.json.items", "5"));
    expect(experiment.querySelector(".json-count")?.textContent).toBe(filesT("viewer.json.keys", "4"));

    // Collapsed nodes build their children when first expanded.
    expect(experiment.open).toBe(false);
    expect(keys(experiment)).toEqual(["experiment"]);
    experiment.open = true;
    (experiment as unknown as { ontoggle: () => void }).ontoggle();
    expect(keys(experiment)).toEqual(["experiment", "name", "operator", "date", "notes"]);
    const values = experiment.querySelectorAll(".json-value").map((v) => [v.className, v.textContent]);
    expect(values).toContainEqual(["json-value json-string", '"A. Chen"']);
    expect(values).toContainEqual(["json-value json-null", "null"]);

    tableTab!.dispatch("click");
    expect(tablePane.hidden).toBe(false);
    expect(rawPane.hidden).toBe(true);
  });

  it("labels the viewer JSON, not Text", async () => {
    const json = await open(row, text);
    expect(json.querySelector(".renderer-name")?.textContent).toBe(filesT("viewer.kind.json"));
    const plain = await open({ id: "t1", filename: "notes.txt", version_id: "v2" }, "hello");
    expect(plain.querySelector(".renderer-name")?.textContent).toBe(filesT("viewer.kind.text"));
    expect(filesT("viewer.kind.json")).toBe("JSON");
    expect(isJsonArtifact({ filename: "x", content_type: "application/geo+json" })).toBe(true);
    expect(isJsonArtifact({ filename: "DATA.JSON" })).toBe(true);
    expect(isJsonArtifact({ filename: "data.csv", content_type: "text/csv" })).toBe(false);
  });

  it("shows a long array a page at a time", () => {
    const tree = jsonTree(Array.from({ length: 450 }, (_, i) => i)) as unknown as StubNode;
    const children = tree.querySelector(".json-children")!;
    const more = tree.querySelector(".json-more")!;
    expect(children.children).toHaveLength(JSON_CHILD_PAGE);
    expect(more.hidden).toBe(false);
    expect(more.textContent).toBe(filesT("viewer.json.more", "250"));
    more.dispatch("click");
    more.dispatch("click");
    expect(children.children).toHaveLength(450);
    expect(more.hidden).toBe(true);
  });

  it("really hides a used-up show-more button", () => {
    // `.outline-btn` sets a display value that beats the UA `[hidden]` rule,
    // so "Show more (0 left)" stayed on screen (seen in the browser).
    const css = readFileSync(new URL("./json-view.css", import.meta.url), "utf8");
    expect(css).toMatch(/\.json-more\[hidden\] \{\s*display: none;/);
  });

  it("puts keys and values in as text, never markup", () => {
    const tree = jsonTree({ "<img src=x onerror=alert(1)>": "<b>bold</b>", empty: {}, list: [] }) as unknown as StubNode;
    expect([tree, ...tree.descendants()].every((n) => n.innerHTML === "")).toBe(true);
    expect(keys(tree)).toEqual(["<img src=x onerror=alert(1)>", "empty", "list"]);
    const values = tree.querySelectorAll(".json-value").map((v) => v.textContent);
    expect(values).toEqual(['"<b>bold</b>"', "{}", "[]"]);
  });

  it("draws the table's columns as the records write them, whole numbers included", () => {
    const columns = (text: string) => {
      const root = stubRoot();
      renderStructuredText(asElement(root), { id: "c", filename: "t.json" }, text);
      return root.querySelectorAll("th").map((th) => th.textContent);
    };
    expect(columns('[{"gene":"TP53","24":3.9,"0":1},{"gene":"MYC","note":"x","0":7}]')).toEqual(["gene", "24", "0", "note"]);
    // Names count in the records of the table alone: not in another list, a value or a text.
    expect(
      columns('{"dose":[{"0":1,"24":2,"gene":3}],"rows":[{"gene":{"24":1,"0":2},"note":"24","0":"\\"24\\": 1, {","24":[{"0":1}]}],"more":[{"7":1}]}'),
    ).toEqual(["gene", "note", "0", "24"]);
    // Of a list that is written twice, the last one is the table.
    const [first, second] = ['"rows":[{"gene":"TP53","7":1,"0":2}]', '"rows":[{"0":2,"gene":"TP53"}]'];
    expect(columns(`{${first},${second}}`)).toEqual(["0", "gene"]);
    expect(columns(`{${second},${first}}`)).toEqual(["gene", "7", "0"]);
  });

  it("draws only the table when the text is not a JSON document", () => {
    const root = stubRoot();
    renderStructuredText(asElement(root), { id: "c", filename: "export", content_type: "application/json" }, "gene,0\nTP53,2\n");
    expect(root.querySelectorAll("table")).toHaveLength(1);
    expect(root.querySelectorAll("th").map((th) => th.textContent)).toEqual(["gene", "0"]);
    expect(tabs(root)).toHaveLength(0);
  });
});
