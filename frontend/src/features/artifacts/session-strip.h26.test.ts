import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

// Thumbnails read bytes asynchronously; the strip's order is what is tested.
vi.mock("./thumbs", () => ({
  tileThumb: () => ({ children: [], className: "thumb", textContent: "" }),
  tileThumbBig: () => ({ children: [], className: "a-thumb", textContent: "" }),
  pruneThumbReads: () => undefined,
}));

import { artifacts as artifactsSignal } from "../../stores/artifacts";
import { resetStoreFields } from "../../stores/signal-field";
import { filesT } from "./copy";
import { sessionStripFiles } from "./files-index";
import { renderConversationArtifacts } from "./ui";
import type { ArtifactRow } from "./types";

/**
 * H-26 / H-27: "This session's files · 7" showed five tiles and "+2 more",
 * and the final figure was folded away; the count left the working files
 * out, so no number on screen matched what the Cell wrote. Every result is
 * shown, cited files and the newest figures and reports first; only working
 * files fold, behind "Working files · N"; the heading counts both.
 */
const at = (minute: number) => new Date(Date.UTC(2026, 11, 2, 9, minute)).toISOString();
const rows: ArtifactRow[] = [
  { id: "t1", filename: "table_1.csv", created_at: at(50) },
  { id: "t2", filename: "table_2.csv", created_at: at(49) },
  { id: "t3", filename: "table_3.csv", created_at: at(48) },
  { id: "t4", filename: "table_4.csv", created_at: at(47) },
  { id: "draft", filename: "draft.png", created_at: at(46) },
  { id: "main", filename: "qPCR_main_figure.png", created_at: at(10), cited: true },
  { id: "rep", filename: "report.md", created_at: at(20) },
  { id: "py", filename: "analysis.py", created_at: at(30), role: "process" },
  { id: "log", filename: "run.log", created_at: at(31), role: "process" },
  { id: "gone", filename: "old.png", created_at: at(60), exists: false },
  { id: "up", filename: "input.csv", created_at: at(5), is_user_upload: true },
];

class Node {
  children: Node[] = [];
  textContent = "";
  className = "";
  id = "";
  src = "";
  title = "";
  open = false;
  onclick?: () => unknown;
  ontoggle?: () => unknown;
  appendChild(child: Node) {
    this.children.push(child);
    return child;
  }
  insertBefore(child: Node) {
    this.children.push(child);
    return child;
  }
  querySelector() {
    return null;
  }
  remove() {
    this.removed = true;
  }
  removed = false;
}
const walk = (node: Node): Node[] => [node, ...node.children.flatMap(walk)];

describe("H-26 / H-27 the session's file area", () => {
  beforeEach(() => {
    resetStoreFields();
    artifactsSignal.value = rows;
  });
  afterEach(() => {
    vi.unstubAllGlobals();
    resetStoreFields();
  });

  it("orders cited files, then figures and reports, then the rest; working files apart", () => {
    const { shown, working } = sessionStripFiles();
    expect(shown.map((a) => a.id)).toEqual(["main", "draft", "rep", "t1", "t2", "t3", "t4"]);
    expect(working.map((a) => a.id)).toEqual(["log", "py"]);
  });

  it("shows every result, folds only the working files, and counts both", () => {
    const host = new Node();
    vi.stubGlobal("document", {
      querySelectorAll: () => [],
      querySelector: () => null,
      getElementById: (id: string) => (id === "messages" ? host : null),
      createElement: () => new Node(),
    });
    renderConversationArtifacts();
    const strip = walk(host).find((n) => n.className === "generated")!;
    expect(strip.children[0]!.textContent).toBe(filesT("art.session.files") + " · 9");
    strip.open = true;
    strip.ontoggle?.();
    const names = () => walk(strip).filter((n) => n.className === "tfn").map((n) => n.textContent);
    expect(names()).toEqual([
      "qPCR_main_figure.png",
      "draft.png",
      "report.md",
      "table_1.csv",
      "table_2.csv",
      "table_3.csv",
      "table_4.csv",
    ]);
    const fold = walk(strip).find((n) => n.className.includes("tile-working"))!;
    expect(fold.children[0]!.textContent).toBe(filesT("art.session.working", 2));
    fold.onclick?.();
    expect(names().slice(-2)).toEqual(["run.log", "analysis.py"]);
  });
});
