import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { dockArtifact } from "../../stores/artifacts";
import { _lineageReq, cells } from "../../stores/notebook";
import { currentId } from "../../stores/session";
import { resetStoreFields } from "../../stores/signal-field";
import { provMode, provSub } from "../../stores/ui";
import type { ArtifactRow } from "../artifacts/types";
import { cellNode } from "../notebook/Notebook";
import { setExecutionFetch } from "./api";
import { provenanceT } from "./copy";
import { renderProvenanceInto } from "./provenance";

vi.mock("../artifacts/ui", () => ({ addOpenTab: vi.fn(), setActiveTab: vi.fn() }));
vi.mock("../notebook/Notebook", () => ({
  renderNotebook: vi.fn(),
  cellNode: vi.fn((cell: { source?: string }) => {
    const node = new Node();
    node.className = "notebook-cell";
    node.textContent = String(cell.source || "");
    return node;
  }),
}));
vi.mock("../sessions/messages", () => ({ fetchRecentMessages: vi.fn() }));

/**
 * H-96: opened from the file library or from another session, the Execution
 * Log tab said "This artifact belongs to another session…" and the reader had
 * to go back to that session. It now reads the log of the artifact's source
 * session (its root frame) and shows it read-only, with "Open in the original
 * session"; a session the reader may not see (team mode: 404) is said to be
 * unavailable, not shown as an empty log.
 */

class Node {
  children: Node[] = [];
  className = "";
  textContent = "";
  onclick: (() => void) | null = null;
  attributes: Record<string, string> = {};
  parentElement: Node | null = null;
  tagName = "DIV";
  classList = { add: vi.fn(), remove: vi.fn() };
  set innerHTML(_html: string) {
    this.children = [];
    this.textContent = "";
  }
  setAttribute(key: string, value: string) {
    this.attributes[key] = value;
  }
  getAttribute(key: string) {
    return this.attributes[key] ?? null;
  }
  appendChild(child: Node) {
    child.parentElement = this;
    this.children.push(child);
    return child;
  }
  addEventListener() {}
  querySelectorAll() {
    return this.children;
  }
}
const walk = (node: Node): Node[] => [node, ...node.children.flatMap(walk)];
const text = (node: Node): string => walk(node).map((n) => n.textContent).join(" ");
const settle = async () => {
  for (let i = 0; i < 4; i++) await new Promise((resolve) => setTimeout(resolve, 0));
};
const response = (value: unknown, status = 200) => new Response(JSON.stringify(value), { status });

function view(art: ArtifactRow): Node {
  dockArtifact.value = art;
  provMode.value = true;
  provSub.value = "exec";
  const root = new Node();
  renderProvenanceInto(root as unknown as HTMLElement, art);
  return root;
}

let visit = 0;
const fromB: ArtifactRow = { id: "fig", filename: "figure.png", version_id: "v1", root_frame_id: "session-B", project_id: "p1" };

describe("H-96 execution log of an artifact from another session", () => {
  let urls: string[];
  let methods: string[];

  beforeEach(() => {
    resetStoreFields();
    vi.clearAllMocks();
    urls = [];
    methods = [];
    currentId.value = "session-A";
    // Each test is a new visit, as `showProvenance` makes one.
    _lineageReq.value = ++visit;
    cells.value = [{ source: "print('this is session A')", cell_index: 1 }];
    vi.stubGlobal("document", { createElement: () => new Node(), getElementById: () => null });
  });
  afterEach(() => {
    setExecutionFetch(null);
    vi.unstubAllGlobals();
    resetStoreFields();
  });

  it("reads the source session's log and shows its cells read-only", async () => {
    setExecutionFetch(async (url, init) => {
      urls.push(url);
      methods.push(init?.method || "GET");
      return response({ entries: [{ source: "plt.savefig('figure.png')", cell_index: 3 }], kernels: ["python"] });
    });
    const root = view(fromB);
    await settle();
    // Only a read of B's log: nothing opens B, subscribes to it or marks it seen.
    expect(urls).toEqual(["/api/v1/frames/session-B/execution-log"]);
    expect(methods).toEqual(["GET"]);
    expect(text(root)).not.toContain("belongs to another session");
    expect(text(root)).toContain(provenanceT("execSource"));
    expect(text(root)).toContain("plt.savefig('figure.png')");
    // The open session's own Notebook is neither shown here nor replaced.
    expect(text(root)).not.toContain("this is session A");
    expect(cells.value).toEqual([{ source: "print('this is session A')", cell_index: 1 }]);
    expect(vi.mocked(cellNode)).toHaveBeenCalledTimes(1);
  });

  it("offers to open the original session", async () => {
    setExecutionFetch(async () => response({ entries: [], kernels: [] }));
    const openConversation = vi.fn();
    vi.stubGlobal("openConversation", openConversation);
    const root = view(fromB);
    await settle();
    const button = walk(root).find((node) => node.className.includes("prov-source-open"));
    expect(button?.textContent).toBe(provenanceT("openSource"));
    expect(openConversation).not.toHaveBeenCalled();
    button!.onclick!();
    expect(openConversation).toHaveBeenCalledWith("session-B", "p1");
  });

  it("says a session the reader may not see is unavailable (team mode 404)", async () => {
    setExecutionFetch(async () => response({ error: "session not found" }, 404));
    const root = view(fromB);
    await settle();
    expect(text(root)).toContain(provenanceT("sourceUnavailable"));
    expect(vi.mocked(cellNode)).not.toHaveBeenCalled();
  });
});
