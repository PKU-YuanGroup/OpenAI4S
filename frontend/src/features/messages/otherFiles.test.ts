import { afterEach, describe, expect, it, vi } from "vitest";

import { renderMd } from "../md/render";
import { foldOtherFiles, isOtherFilesHeading } from "./otherFiles";

type Fake = {
  tagName: string;
  textContent: string | null;
  className: string;
  children: Fake[];
  nextElementSibling: Fake | null;
  parentNode: Fake | null;
  appendChild(node: Fake): Fake;
  insertBefore(node: Fake, ref: Fake): Fake;
  remove(): void;
};

function node(tag: string, text = ""): Fake {
  const self: Fake = {
    tagName: tag.toUpperCase(),
    textContent: text,
    className: "",
    children: [],
    nextElementSibling: null,
    parentNode: null,
    appendChild(child) {
      child.parentNode?.children.splice(child.parentNode.children.indexOf(child), 1);
      child.parentNode = self;
      self.children.push(child);
      return child;
    },
    insertBefore(child, ref) {
      child.parentNode = self;
      self.children.splice(self.children.indexOf(ref), 0, child);
      return child;
    },
    remove() {
      self.parentNode?.children.splice(self.parentNode.children.indexOf(self), 1);
      self.parentNode = null;
    },
  };
  return self;
}

afterEach(() => vi.unstubAllGlobals());

describe("G-106 the answer folds the files it does not lead with", () => {
  it("recognises the server's heading in both languages", () => {
    expect(isOtherFilesHeading("Other files (10):")).toBe(true);
    expect(isOtherFilesHeading("其他文件（10 个）：")).toBe(true);
    expect(isOtherFilesHeading("Artifacts:")).toBe(false);
    expect(isOtherFilesHeading("Other files (10): see below")).toBe(false);
  });

  it("renders the heading as a paragraph directly followed by the list", () => {
    const html = renderMd("Artifacts:\n- [r.md](/a)\n\nOther files (2):\n- [a.csv](/b)\n- [b.csv](/c)");
    expect(html).toMatch(/<p>Other files \(2\):<\/p>\s*<ul>/);
  });

  it("wraps the heading and its list in a closed details", () => {
    vi.stubGlobal("document", { createElement: (tag: string) => node(tag) });
    const md = node("div");
    const head = md.appendChild(node("p", "Other files (2):"));
    const list = md.appendChild(node("ul", "a.csv b.csv"));
    head.nextElementSibling = list;
    const lead = node("p", "Artifacts:");
    md.children.unshift(lead);
    lead.parentNode = md;

    expect(foldOtherFiles({ querySelectorAll: () => [lead, head] })).toBe(1);
    const details = md.children[1]!;
    expect(details.tagName).toBe("DETAILS");
    expect(details.className).toBe("answer-other-files");
    expect(details.children[0]!.tagName).toBe("SUMMARY");
    expect(details.children[0]!.textContent).toBe("Other files (2)");
    expect(details.children[1]).toBe(list);
    expect(md.children).not.toContain(head);
  });
});
