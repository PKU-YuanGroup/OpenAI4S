/**
 * G-55: a Notebook cell shows its own title (the model's description) in its
 * code head, unless the code already opens with it as a comment.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cellNode } from "./Notebook";

class Node {
  children: Node[] = [];
  className = "";
  textContent = "";
  title = "";
  attributes: Record<string, string> = {};
  open = false;
  set innerHTML(_html: string) {
    this.children = [];
  }
  setAttribute(key: string, value: string) {
    this.attributes[key] = value;
  }
  getAttribute(key: string) {
    return this.attributes[key] ?? null;
  }
  appendChild(child: Node) {
    this.children.push(child);
    return child;
  }
  addEventListener() {}
  querySelector() {
    return null;
  }
}

function walk(node: Node): Node[] {
  return [node, ...node.children.flatMap(walk)];
}

function titleOf(cell: Parameters<typeof cellNode>[0]): string | null {
  const root = cellNode(cell) as unknown as Node;
  const span = walk(root).find((node) => node.className === "oc-title");
  return span ? span.textContent : null;
}

beforeEach(() => {
  vi.stubGlobal("document", { createElement: () => new Node(), createTextNode: () => new Node() });
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("a Notebook cell's title (G-55)", () => {
  it("shows the model's description in the code head", () => {
    expect(
      titleOf({ producing_cell_id: "c-1", cell_index: 1, source: "import pandas as pd", title: "Load the three plates" }),
    ).toBe("Load the three plates");
  });

  it("shows nothing for a generated title, no title, or a title the code opens with", () => {
    expect(titleOf({ producing_cell_id: "c-2", cell_index: 2, source: "x = 1", title: "Running analysis · cell 2" })).toBeNull();
    expect(titleOf({ producing_cell_id: "c-3", cell_index: 3, source: "x = 1" })).toBeNull();
    expect(titleOf({ producing_cell_id: "c-4", cell_index: 4, source: "# Load\nx = 1", title: "Load" })).toBeNull();
  });
});
