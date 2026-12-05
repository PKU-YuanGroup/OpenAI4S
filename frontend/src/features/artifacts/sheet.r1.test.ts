import { afterEach, describe, expect, it, vi } from "vitest";
import { renderStructuredText } from "./renderers";
import { SHEET_CELL_DEPTH, sheetCellText } from "./sheet";

/**
 * R1-UIB-10: a table cell was `String(value)`. For a nested array that
 * recursed once per level through `Array.prototype.join`, so a 5000-deep JSON
 * array overflowed the stack inside the viewer and the whole file said "The
 * read failed"; an object cell only ever said "[object Object]".
 */

class Node {
  children: Node[] = [];
  textContent = "";
  className = "";
  hidden = false;
  value = "";
  type = "";
  placeholder = "";
  attrs: Record<string, string> = {};
  dataset: Record<string, string> = {};
  classList = { toggle: () => true };
  onclick: (() => void) | null = null;
  oninput: (() => void) | null = null;
  parent: Node | null = null;
  constructor(public tag: string) {}
  set innerHTML(_value: string) {
    throw new Error("cells are text");
  }
  appendChild(child: Node): Node {
    child.parent = this;
    this.children.push(child);
    return child;
  }
  setAttribute(key: string, value: string): void {
    this.attrs[key] = value;
  }
  remove(): void {
    if (this.parent) this.parent.children = this.parent.children.filter((node) => node !== this);
    this.parent = null;
  }
}

const all = (node: Node, tag: string): Node[] => [
  ...(node.tag === tag ? [node] : []),
  ...node.children.flatMap((child) => all(child, tag)),
];

function view(name: string, text: string): Node {
  vi.stubGlobal("document", {
    createElement: (tag: string) => new Node(tag),
    createTextNode: (value: string) => Object.assign(new Node("#text"), { textContent: value }),
  });
  const host = new Node("div");
  renderStructuredText(host as unknown as HTMLElement, { id: "a", filename: name, content_type: "application/json" }, text);
  return host;
}

const cells = (host: Node): string[] => all(host, "td").map((td) => td.textContent);
const deepArray = (levels: number): string => "[".repeat(levels) + "1" + "]".repeat(levels);
const deepObject = (levels: number): string => '{"a":'.repeat(levels) + "1" + "}".repeat(levels);
const open = (s: string): string => s.repeat(SHEET_CELL_DEPTH);

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("a deeply nested JSON value renders in the table (R1-UIB-10)", () => {
  it("a 5000-deep array is a table whose cell is cut short and says how deep it goes", () => {
    // `[[[…1…]]]` reads as an array of arrays: one row, column "0", 4,998 levels deep.
    const host = view("arrays_deep.json", deepArray(5000));
    expect(all(host, "th").map((th) => th.textContent)).toEqual(["0"]);
    expect(cells(host)).toEqual([open("[") + "[…]" + open("]") + " (nested 4,998 levels)"]);
  });

  it("a 5000-deep object in a cell is written as JSON to the same depth", () => {
    const host = view("cell_obj5k.json", '[{"id":1,"v":' + deepObject(5000) + '},{"id":2,"v":{"x":[1,"two",null]}}]');
    expect(cells(host)).toEqual([
      "1",
      open('{"a":') + "{…}" + open("}") + " (nested 5,000 levels)",
      "2",
      '{"x":[1,"two",null]}',
    ]);
  });

  it("sorting and filtering the deep column do not throw either", async () => {
    const host = view("cell_arr5k.json", '[{"id":1,"v":' + deepArray(5000) + '},{"id":2,"v":[1,2]}]');
    all(host, "th")[1]!.onclick?.();
    // The repaint drew both rows under a header that says it sorts.
    expect(all(host, "th")[1]!.attrs["aria-sort"]).toBe("ascending");
    expect(cells(host).sort()).toEqual(
      ["1", "2", "[1,2]", open("[") + "[…]" + open("]") + " (nested 5,000 levels)"].sort(),
    );
    const filter = all(host, "input")[0]!;
    filter.value = "1,2";
    filter.oninput?.();
    await vi.waitFor(() => expect(cells(host)).toEqual(["2", "[1,2]"]));
  });

  it("a 5000-deep object at the top level is its source", () => {
    const text = deepObject(5000);
    const host = view("deep_obj5k.json", text);
    expect(all(host, "pre")[0]?.textContent).toBe(text);
  });

  it("never recurses with the value's depth", () => {
    // Built without JSON.parse, past what any parser would accept.
    let value: unknown = 1;
    for (let i = 0; i < 200_000; i++) value = [value];
    expect(sheetCellText(value)).toBe(open("[") + "[…]" + open("]") + " (nested 200,000 levels)");
  });

  it("writes scalars as before and shallow structures as compact JSON", () => {
    expect(sheetCellText(0)).toBe("0");
    expect(sheetCellText(false)).toBe("false");
    expect(sheetCellText(null)).toBe("");
    expect(sheetCellText(undefined)).toBe("");
    expect(sheetCellText("<b>x</b>")).toBe("<b>x</b>");
    expect(sheetCellText([1, "a", null, { b: true }])).toBe('[1,"a",null,{"b":true}]');
    expect(sheetCellText({})).toBe("{}");
    // Exactly as deep as the cell writes: no note.
    expect(sheetCellText(JSON.parse(deepArray(SHEET_CELL_DEPTH)))).toBe(deepArray(SHEET_CELL_DEPTH));
  });
});
