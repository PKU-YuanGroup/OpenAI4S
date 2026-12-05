import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const cards = vi.hoisted(() => ({ byId: new Map<string, unknown>() }));
vi.mock("../messages/cellCard", () => ({ cellCardOnScreen: (id: unknown) => cards.byId.get(String(id)) || null }));

import { artifacts } from "../../stores/artifacts";
import { cells } from "../../stores/notebook";
import { currentId } from "../../stores/session";
import { resetStoreFields } from "../../stores/signal-field";
import { setArtifactsFetch } from "./api";
import { jsonResponse } from "./http-stub";
import { openLinkedArtifact, resetArtifactLinkBinding } from "./links";
import {
  answerLinkFor,
  locateInConversation,
  producerInNotebook,
  producingCellOf,
  revealInTranscript,
  shownVersionId,
} from "./locate";

/** Enough of an element for the transcript walk: siblings, parents, classes, attributes. */
class Node {
  id = "";
  tagName: string;
  className = "";
  attrs: Record<string, string> = {};
  parentElement: Node | null = null;
  previousElementSibling: Node | null = null;
  open = false;
  scrolled: unknown[] = [];
  clicks = 0;
  onclick: (() => void) | null = null;
  constructor(tag = "DIV", cls = "") {
    this.tagName = tag;
    this.className = cls;
  }
  get classList() {
    const self = this;
    const list = () => self.className.split(/\s+/).filter(Boolean);
    return {
      contains: (name: string) => list().includes(name),
      add: (name: string) => { if (!list().includes(name)) self.className = [...list(), name].join(" "); },
      remove: (name: string) => { self.className = list().filter((n) => n !== name).join(" "); },
    };
  }
  getAttribute(name: string) { return name in this.attrs ? this.attrs[name]! : null; }
  setAttribute(name: string, value: string) { this.attrs[name] = value; }
  scrollIntoView(options: unknown) { this.scrolled.push(options); }
  click() { this.clicks += 1; this.onclick?.(); }
  closest() { return null; }
}

function anchorsHost(hrefs: string[]) {
  const anchors = hrefs.map((href) => {
    const a = new Node("A");
    a.attrs.href = href;
    return a;
  });
  const host = { querySelectorAll: (selector: string) => (selector === ".md a[href]" ? anchors : []) as unknown as Element[] };
  return { anchors, host };
}

const REPORT = { id: "a-report", filename: "report.md", version_id: "v-2" };

function fetchVersions(versions: unknown[]) {
  const urls: string[] = [];
  setArtifactsFetch(async (url) => {
    urls.push(url);
    return jsonResponse({ versions });
  });
  return urls;
}

beforeEach(() => {
  resetStoreFields();
  cards.byId.clear();
  vi.useFakeTimers();
});

afterEach(() => {
  setArtifactsFetch(null);
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe("G-110 which step produced the shown version", () => {
  it("is the pinned version's producer, else the latest one's", () => {
    const versions = [
      { version_id: "v-1", producing_cell_id: "cell-a", is_latest: false },
      { version_id: "v-2", producing_cell_id: "cell-b", is_latest: true },
      { version_id: "v-3", producing_cell_id: null, is_latest: false },
    ];
    expect(producingCellOf(versions, "v-1")).toBe("cell-a");
    expect(producingCellOf(versions, null)).toBe("cell-b");
    // A native tool's write has no Cell: nothing to locate by Cell.
    expect(producingCellOf(versions, "v-3")).toBeNull();
    expect(producingCellOf(versions, "v-unknown")).toBeNull();
    expect(shownVersionId({ version_id: "v-1", _exactVersion: true })).toBe("v-1");
    expect(shownVersionId({ latest_version_id: "v-2" })).toBe("v-2");
  });

  it("reads the producer from the Notebook's recorded output versions first", () => {
    const entries = [
      { producing_cell_id: "cell-a", output_artifacts: [{ artifact_id: "a-report", version_id: "v-1" }] },
      { cell_id: "cell-b", output_artifacts: [{ artifact_id: "a-report", version_id: "v-2" }] },
      null,
    ];
    expect(producerInNotebook(entries, REPORT)).toBe("cell-b");
    expect(producerInNotebook(entries, { ...REPORT, version_id: "v-1", _exactVersion: true })).toBe("cell-a");
    expect(producerInNotebook(entries, { id: "a-report" })).toBeNull();
  });

  it("finds the latest answer linking the file by its head or exact version", () => {
    const { anchors, host } = anchorsHost([
      "/api/v1/artifacts/a-report",
      "/api/v1/artifacts/other",
      "/api/v1/artifacts/versions/v-2",
      "https://example.org/a-report",
    ]);
    expect(answerLinkFor(host, REPORT)).toBe(anchors[2]);
    expect(answerLinkFor(host, { ...REPORT, version_id: "v-9", _exactVersion: true })).toBe(anchors[0]);
    expect(answerLinkFor(host, { id: "missing" })).toBeNull();
  });
});

describe("G-110 revealing a transcript node", () => {
  it("opens the step group that hides the card, scrolls it to the middle and flashes it", () => {
    const head = new Node("BUTTON", "step-group-head");
    head.attrs["aria-controls"] = "sg-m-1 sg-m-2";
    head.attrs["aria-expanded"] = "false";
    const other = new Node("DIV", "activity sg-member sg-hidden");
    other.id = "sg-m-1";
    other.previousElementSibling = head;
    const card = new Node("DIV", "activity sg-member sg-hidden");
    card.id = "sg-m-2";
    card.previousElementSibling = other;
    const fold = new Node("DETAILS");
    card.parentElement = fold;
    revealInTranscript(card as unknown as HTMLElement);
    expect(head.clicks).toBe(1);
    expect(fold.open).toBe(true);
    expect(card.scrolled).toEqual([expect.objectContaining({ block: "center" })]);
    expect(card.classList.contains("locate-flash")).toBe(true);
    vi.advanceTimersByTime(2000);
    expect(card.classList.contains("locate-flash")).toBe(false);
  });

  it("does not toggle a group that is already open", () => {
    const head = new Node("BUTTON", "step-group-head");
    head.attrs["aria-controls"] = "sg-m-7";
    head.attrs["aria-expanded"] = "true";
    const card = new Node("DIV", "activity sg-member sg-hidden");
    card.id = "sg-m-7";
    card.previousElementSibling = head;
    revealInTranscript(card as unknown as HTMLElement);
    expect(head.clicks).toBe(0);
  });
});

describe("G-110 Show in conversation", () => {
  it("scrolls to the card of the Cell that produced the shown version", async () => {
    currentId.value = "f-1";
    const card = new Node("DIV", "activity");
    cards.byId.set("cell-b", card);
    const urls = fetchVersions([{ version_id: "v-2", producing_cell_id: "cell-b", is_latest: true }]);
    const result = await locateInConversation({ ...REPORT, root_frame_id: "f-1" });
    expect(result).toBe("cell");
    expect(urls[0]).toContain("/artifacts/a-report/versions");
    expect(card.scrolled).toHaveLength(1);
  });

  it("falls back to the answer that links a file no Cell wrote", async () => {
    currentId.value = "f-1";
    const { anchors, host } = anchorsHost(["/api/v1/artifacts/a-report"]);
    vi.stubGlobal("document", { getElementById: (id: string) => (id === "messages" ? host : null) });
    fetchVersions([{ version_id: "v-2", producing_cell_id: null, is_latest: true }]);
    expect(await locateInConversation({ ...REPORT, root_frame_id: "f-1" })).toBe("answer");
    expect(anchors[0]!.scrolled).toHaveLength(1);
  });

  it("says so when neither the step nor an answer is in the loaded conversation", async () => {
    currentId.value = "f-1";
    const hint = vi.fn();
    vi.stubGlobal("hint", hint);
    vi.stubGlobal("document", { getElementById: () => ({ querySelectorAll: () => [] }) });
    fetchVersions([{ version_id: "v-2", producing_cell_id: "cell-gone", is_latest: true }]);
    expect(await locateInConversation({ ...REPORT, root_frame_id: "f-1" })).toBe("missing");
    expect(hint).toHaveBeenCalledWith(expect.stringContaining("report.md"));
  });

  it("opens the file's own session first when another one is current", async () => {
    currentId.value = "f-other";
    const card = new Node("DIV", "activity");
    cards.byId.set("cell-b", card);
    const openConversation = vi.fn(async (fid: string) => { currentId.value = fid; });
    vi.stubGlobal("openConversation", openConversation);
    fetchVersions([{ version_id: "v-2", producing_cell_id: "cell-b", is_latest: true }]);
    expect(await locateInConversation({ ...REPORT, root_frame_id: "f-1", project_id: "p-1" })).toBe("cell");
    expect(openConversation).toHaveBeenCalledWith("f-1", "p-1");
    expect(card.scrolled).toHaveLength(1);
  });
});

describe("G-110 a file name clicked in an answer", () => {
  it("opens the file and scrolls the transcript to the step that produced it", async () => {
    resetArtifactLinkBinding();
    vi.useRealTimers();
    currentId.value = "f-1";
    artifacts.value = [{ id: "a-report", filename: "report.md", version_id: "v-2" }];
    const card = new Node("DIV", "activity");
    cards.byId.set("cell-b", card);
    // The open session's Notebook records which Cell wrote which version.
    cells.value = [{ producing_cell_id: "cell-b", output_artifacts: [{ artifact_id: "a-report", version_id: "v-2" }] }];
    const reads = fetchVersions([]);
    const anchor = { getAttribute: (name: string) => (name === "href" ? "/api/v1/artifacts/a-report" : null), textContent: "report.md", closest: () => null };
    const click = {
      altKey: false, button: 0, ctrlKey: false, defaultPrevented: false, metaKey: false, shiftKey: false,
      preventDefault: vi.fn(),
      target: { closest: (selector: string) => (selector === ".md a[href]" ? anchor : null) },
    } as unknown as MouseEvent;
    expect(openLinkedArtifact(click)).toBe(true);
    await vi.waitFor(() => expect(card.scrolled).toHaveLength(1));
    // A link click makes no extra read to find the step.
    expect(reads).toEqual([]);
  });
});

describe("G-110 a file a manual Notebook cell wrote", () => {
  it("is found in the Notebook when the conversation never showed its cell", async () => {
    vi.useRealTimers();
    currentId.value = "f-1";
    cells.value = [{ producing_cell_id: "cell-manual", origin: "user_repl", output_artifacts: [{ artifact_id: "a-report", version_id: "v-2" }] }];
    const nbCell = new Node("DIV", "notebook-cell");
    nbCell.attrs["data-producing-cell"] = "cell-manual";
    const notebook = { querySelectorAll: () => [nbCell], classList: { toggle: () => undefined } };
    const messages = { querySelectorAll: () => [] };
    vi.stubGlobal("document", {
      getElementById: (id: string) => (id === "dock-notebook" ? notebook : id === "messages" ? messages : null),
    });
    expect(await locateInConversation({ ...REPORT, root_frame_id: "f-1" })).toBe("notebook");
    expect(nbCell.scrolled).toHaveLength(1);
    expect(nbCell.classList.contains("flash")).toBe(true);
  });
});
