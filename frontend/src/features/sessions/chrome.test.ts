import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
const showNotice = vi.hoisted(() => vi.fn());
vi.mock("../chrome/dialog", () => ({ showNotice }));
import { LANG, setLang, t } from "../../i18n";
import { currentId } from "../../stores/session";
import { running } from "../../stores/stream";
import { forgetStopLine, recentStopLine, rememberStopLine } from "../compute/monitor";
import { hint as composerHint } from "../chrome/dom";
import { approvalCopy, approvalPendingFor, questionPendingFor } from "../messages/approval";
import {
  dropHint,
  errorPrefix,
  hideDisconnectBanner,
  hint,
  hintLine,
  hintMeanwhile,
  hintRefusal,
  hintThroughReread,
  keepLastingHint,
  reportFailure,
  showDisconnectBanner,
  watchCoveredHint,
} from "./chrome";
import { actionFailedCopy } from "./copy";

describe("hint error prefix", () => {
  it("uses the zh/en literals without a new i18n key", () => {
    expect(errorPrefix("zh")).toBe("错误：");
    expect(errorPrefix("en")).toBe("Error: ");
  });
});

describe("watchActivateKeys", () => {
  afterEach(() => vi.unstubAllGlobals());

  class FakeEl {
    tabIndex = -1;
    dataset: Record<string, string> = {};
    attrs: Record<string, string> = {};
    constructor(readonly tagName: string, readonly classes: string[] = [], readonly children: FakeEl[] = []) {}
    getAttribute(name: string) { return this.attrs[name] ?? null; }
    setAttribute(name: string, value: string) { this.attrs[name] = value; }
    addEventListener() {}
    matches(selector: string) {
      return selector.split(",").some((part) => this.classes.includes(part.trim().replace(/^\./, "")));
    }
    querySelectorAll(selector: string): FakeEl[] {
      return this.children.flatMap((child) => [...(child.matches(selector) ? [child] : []), ...child.querySelectorAll(selector)]);
    }
  }

  it("watches the hosts later lanes fill rather than the whole body, and keys their tiles", async () => {
    vi.resetModules();
    const observed: unknown[] = [];
    let deliver: (records: Array<{ addedNodes: FakeEl[] }>) => void = () => undefined;
    class FakeObserver {
      constructor(callback: (records: Array<{ addedNodes: FakeEl[] }>) => void) { deliver = callback; }
      observe(target: unknown) { observed.push(target); }
    }
    class FakeDocument {
      body = new FakeEl("BODY");
      hosts: Record<string, FakeEl> = {
        "#dock-tabs": new FakeEl("DIV"), "#dock-files": new FakeEl("DIV"), "#messages": new FakeEl("DIV"),
      };
      querySelector(selector: string) { return this.hosts[selector] ?? null; }
      querySelectorAll() { return []; }
    }
    vi.stubGlobal("MutationObserver", FakeObserver);
    vi.stubGlobal("HTMLElement", FakeEl);
    vi.stubGlobal("Document", FakeDocument);
    const doc = new FakeDocument();
    const { watchActivateKeys: watch } = await import("./chrome");
    watch(doc as unknown as ParentNode);
    const named = (target: unknown) =>
      target === doc.body ? "body" : Object.keys(doc.hosts).find((key) => doc.hosts[key] === target) ?? "other";
    expect(observed.map(named)).toEqual(["#dock-tabs", "#dock-files", "#messages"]);

    // An artifact strip lands in the transcript; its "more" row grows later.
    const tile = new FakeEl("DIV", ["tile"]);
    const row = new FakeEl("DIV", ["gen-tiles"], [tile]);
    deliver([{ addedNodes: [new FakeEl("DIV", ["generated"], [row])] }]);
    expect(tile.tabIndex).toBe(0);
    expect(tile.attrs.role).toBe("button");
    expect(observed.at(-1) === row).toBe(true);
  });
});

describe("reportFailure", () => {
  afterEach(() => vi.unstubAllGlobals());

  type HintNode = {
    className: string;
    textContent: string;
    innerHTML: string;
    title: string;
    type: string;
    style: Record<string, string>;
    attrs: Record<string, string>;
    children: HintNode[];
    onclick: (() => void) | null;
    setAttribute: (name: string, value: string) => void;
    appendChild: (node: HintNode) => HintNode;
  };
  const hintNode = (): HintNode => {
    const node: HintNode = {
      className: "",
      textContent: "",
      title: "",
      type: "",
      style: {},
      attrs: {},
      children: [],
      onclick: null,
      setAttribute: (name, value) => void (node.attrs[name] = value),
      appendChild: (child) => (node.children.push(child), child),
      get innerHTML() {
        return "";
      },
      set innerHTML(_value: string) {
        node.children = [];
      },
    };
    return node;
  };

  it("shows the failure, with the error's own text, as an error hint", () => {
    const hintHost = hintNode();
    vi.stubGlobal("document", {
      querySelector: (sel: string) => (sel === "#composer-hint" ? hintHost : null),
      createElement: () => hintNode(),
    });
    reportFailure(new Error("module refused"));
    expect(hintHost.children[0]!.textContent).toBe(errorPrefix(LANG) + actionFailedCopy("module refused"));
  });

  // SYNC-29: two persistent red lines took a third of a 720x450 window.
  it("an error hint can be put away; its × adds no text to the hint", () => {
    const hintHost = hintNode();
    vi.stubGlobal("document", {
      querySelector: (sel: string) => (sel === "#composer-hint" ? hintHost : null),
      createElement: () => hintNode(),
    });
    reportFailure(new Error("module refused"));
    const close = hintHost.children.find((child) => child.className === "hint-dismiss")!;
    expect(close.attrs["aria-label"]).toBeTruthy();
    expect(close.textContent).toBe("");
    close.onclick!();
    expect(hintHost.children).toEqual([]);
  });
});

class El {
  attrs: Record<string, string> = {};
  childNodes: El[] = [];
  className = "";
  textContent = "";
  style: Record<string, string> = {};
  onclick: ((event: { target: El }) => void) | null = null;
  get firstChild(): El | null { return this.childNodes[0] ?? null; }
  setAttribute(name: string, value: string): void { this.attrs[name] = value; }
  appendChild(node: El): El { this.childNodes.push(node); return node; }
  replaceChildren(...nodes: El[]): void { this.childNodes = nodes; }
  cloneNode(): El { return Object.assign(new El(), { className: this.className, textContent: this.textContent }); }
  closest(selector: string): El | null { return selector === "." + this.className ? this : null; }
  set innerHTML(_value: string) { this.childNodes = []; }
}

/** A page with a status line, and what it says: a line at work is a spinner and a text. */
function statusLine(line = new El()): () => string {
  const text = (node: El): string => node.childNodes.map(text).join("") || node.textContent;
  vi.stubGlobal("document", {
    querySelector: (selector: string) => (selector === "#composer-hint" ? line : null),
    querySelectorAll: () => [],
    createElement: () => new El(),
    createTextNode: (words: string) => Object.assign(new El(), { textContent: words }),
  });
  return () => text(line).trim();
}

/** The open session, as a test has it. */
function openSession(state: { runs?: boolean; approval?: boolean; question?: boolean } = {}): void {
  currentId.value = "f-1";
  running.value = !!state.runs;
  approvalPendingFor.value = state.approval ? "f-1" : null;
  questionPendingFor.value = state.question ? "f-1" : null;
}
function noSession(): void {
  openSession();
  currentId.value = null;
  forgetStopLine();
  vi.unstubAllGlobals();
}

describe("the status line and how a kernel stop ended", () => {
  afterEach(noSession);

  it("repeats the status line at the foot of the side panel, and its × puts both away", () => {
    const hosts: Record<string, El> = { "#composer-hint": new El(), "#dock-hint": new El() };
    const line = hosts["#composer-hint"]!;
    const copy = hosts["#dock-hint"]!;
    let changed = (): void => undefined;
    vi.stubGlobal("MutationObserver", class {
      constructor(callback: () => void) { changed = callback; }
      observe(target: unknown) { expect(target).toBe(line); }
    });
    vi.stubGlobal("document", { querySelector: (selector: string) => hosts[selector] ?? null, createElement: () => new El() });
    watchCoveredHint();

    hint("Kernel stopped; 2 queued items were cancelled.");
    changed();
    expect(copy.childNodes.map((node) => node.textContent)).toEqual(["Kernel stopped; 2 queued items were cancelled."]);
    expect(copy.childNodes[0]).not.toBe(line.childNodes[0]); // a node has one parent: moving it would empty the line

    hint("Stop not confirmed.", true);
    changed();
    expect(copy.childNodes.map((node) => node.textContent)).toEqual([errorPrefix(LANG) + "Stop not confirmed.", ""]);
    rememberStopLine("f-1", () => "Stop not confirmed.", true);
    copy.onclick!({ target: copy.childNodes[0]! });
    expect(line.childNodes).toHaveLength(2);
    expect(recentStopLine().say()).toBe("Stop not confirmed.");
    copy.onclick!({ target: copy.childNodes[1]! });
    changed();
    expect([line.childNodes, copy.childNodes]).toEqual([[], []]);
    expect(recentStopLine().say()).toBe(""); // put away: what still comes of that stop does not bring it back
  });

  it.each<[string, { frame?: string; error?: boolean; runs?: boolean }, boolean]>([
    ["nothing runs", {}, true],
    ["it was not confirmed", { error: true }, true],
    ["this page still counts a turn as running: its end, or the new turn, has the line", { runs: true }, false],
    ["it was not confirmed, and the turn that runs may be the one to stop", { error: true, runs: true }, true],
    ["it was another session's, and a turn runs in this one", { frame: "f-2", runs: true }, true],
  ])("says how a stop ended again once the socket is back: %s", (_what, { frame = "f-1", error = false, runs = false }, again) => {
    const shown = statusLine();
    const lost = () => {
      hint("Uploaded a.csv.");
      showDisconnectBanner();
      expect(shown()).toMatch(/^(Disconnected|连接已断开)/);
      hideDisconnectBanner();
      return shown();
    };
    const state = runs ? t("toast.running") : "";
    openSession({ runs });
    rememberStopLine(frame, () => "The kernel stopped.", error);
    expect(lost()).toBe(again ? (error ? errorPrefix(LANG) : "") + "The kernel stopped." : state);
    forgetStopLine();
    expect(lost()).toBe(state);
  });
});

describe("what the open session itself has to say", () => {
  const line = new El();
  let shown: () => string;
  beforeEach(() => {
    line.innerHTML = "";
    shown = statusLine(line);
  });
  afterEach(noSession);

  // It said nothing, over an open approval card for one.
  it.each<[string, Parameters<typeof openSession>[0], () => string]>([
    ["it waits for an approval", { approval: true, runs: true }, () => approvalCopy("waiting")],
    ["it waits for an answer", { question: true, runs: true }, () => approvalCopy("question.waiting")],
    ["a Cell run by hand waits for an approval", { approval: true }, () => approvalCopy("waiting")],
    ["it runs", { runs: true }, () => t("toast.running")],
    ["nothing", {}, () => ""],
  ])("is said again when a refusal is taken away or put away, and when a mode is switched off: %s", (_what, state, words) => {
    openSession(state);
    const refused = () => hintThroughReread(() => "The branch is in use.", true, "branch");
    refused();
    dropHint("branch");
    expect(shown()).toBe(words());
    refused();
    line.childNodes[1]!.onclick!({ target: line });
    expect(shown()).toBe(words());
    hint("Plan mode is on.");
    hint("");
    expect(shown()).toBe(words());
  });

  it("is not written again as it stands, which a screen reader would read out once more", () => {
    openSession({ runs: true });
    hint("");
    const node = hintLine();
    hint("");
    expect(hintLine()).toBe(node);
  });
});

describe("a line that the re-read after a branch switch leaves in place", () => {
  let line: El;
  const shown = () => line.childNodes.map((node) => node.textContent).join("");

  beforeEach(() => {
    line = new El();
    vi.stubGlobal("document", { querySelector: (selector: string) => (selector === "#composer-hint" ? line : null), createElement: () => new El() });
  });
  afterEach(() => vi.unstubAllGlobals());

  it("stands as it was at the end of the read, without being read out a second time", () => {
    hintThroughReread(() => "The restart was refused.", true, "kernel");
    const node = line.firstChild;
    expect(keepLastingHint()).toBe(true);
    expect(keepLastingHint()).toBe(true);
    expect(shown()).toBe(errorPrefix(LANG) + "The restart was refused.");
    expect(line.firstChild).toBe(node);
  });

  it("is said again in other words, when these have changed with the language", () => {
    let words = "Switched to branch “Second”.";
    hintThroughReread(() => words, false, "branch");
    words = "已切换到分支「Second」。";
    expect(keepLastingHint()).toBe(true);
    expect(shown()).toBe(words);
    expect(keepLastingHint()).toBe(true);
  });

  it("is not kept once something else was said, the reader put it away, or its time is over", () => {
    hintThroughReread(() => "Switched to branch “Second”.", false, "branch");
    hint("Uploaded a.csv.");
    expect(keepLastingHint()).toBe(false);
    expect(shown()).toBe("Uploaded a.csv."); // the caller decides about that line

    hintThroughReread(() => "The restart was refused.", true, "kernel");
    line.childNodes[1]!.onclick!({ target: line });
    expect(keepLastingHint()).toBe(false);
    expect(shown()).toBe("");

    let words = "Switched to branch “Second”.";
    hintThroughReread(() => words, false, "branch");
    words = "";
    expect(keepLastingHint()).toBe(false);
    expect(shown()).toBe(""); // at once: it is not the caller who has to take it away
  });

  it("goes when the next action of its kind starts, and stands when another one does", () => {
    hintThroughReread(() => "Switched to branch “Second”.", false, "branch");
    dropHint("deletion");
    expect(shown()).toBe("Switched to branch “Second”.");
    dropHint("branch");
    expect(shown()).toBe("");
    // Not the line that somebody else wrote over it.
    hintThroughReread(() => "Switched to branch “Second”.", false, "branch");
    hint("Uploaded a.csv.");
    dropHint("branch");
    expect(shown()).toBe("Uploaded a.csv.");
  });

  it("is what the Timeline and the Notebook write, which reach the status line through the page's globals", async () => {
    const installed: Record<string, unknown> = {};
    (await import("./boot")).installSessionExports(installed);
    for (const name of ["hintThroughReread", "hintRefusal", "dropHint", "keepLastingHint"]) vi.stubGlobal(name, installed[name]);
    const timeline = await import("../timeline/api");
    const kept = (await import("./chrome")).keepLastingHint;
    timeline.hintThroughReread(() => "Switched to branch “Second”.", "branch");
    expect([shown(), kept()]).toEqual(["Switched to branch “Second”.", true]);
    timeline.hintRefusal(() => "The restart was refused.", "kernel");
    expect([shown(), kept()]).toEqual([errorPrefix(LANG) + "The restart was refused.", true]);
    timeline.keepLastingHint();
    timeline.dropHint("branch");
    expect(kept()).toBe(true);
    timeline.dropHint("kernel");
    expect([shown(), kept()]).toEqual(["", false]);
  }, 30_000);
});

describe("what is said while something is under way", () => {
  const line = new El();
  let shown: () => string;
  beforeEach(() => {
    line.innerHTML = "";
    shown = statusLine(line);
    openSession({ runs: true });
  });
  afterEach(noSession);

  it("gives back a line that lasts when it ends, as that is now", () => {
    let words = "Switched to branch “Second”.";
    hintThroughReread(() => words, false, "branch");
    const answered = hintMeanwhile(() => "Creating a branch…");
    expect(shown()).toBe("Creating a branch…");
    words = "已切换到分支「Second」。";
    keepLastingHint(); // what that line tells of has changed: not the news now
    expect(shown()).toBe("Creating a branch…");
    answered();
    expect(shown()).toBe(words);
    // Not when that is over as well: the session that the line is of was deleted.
    hintMeanwhile(() => "Deleting…")(true);
    expect(shown()).toBe(t("toast.running"));
  });

  it("gives back an error too, and no other line: that one has had its time", () => {
    hint("The message was not sent.", true);
    hintMeanwhile(() => "Deleting…")();
    expect(shown()).toBe(errorPrefix(LANG) + "The message was not sent.");
    hint("The session package was saved.");
    hintMeanwhile(() => "Deleting…")();
    expect(shown()).toBe(t("toast.running"));
  });

  it("gives back no error in the language that the page had before", async () => {
    const before = LANG;
    hint("The message was not sent.", true);
    const answered = hintMeanwhile(() => "Deleting…");
    await setLang(before === "en" ? "zh" : "en");
    try {
      answered();
      expect(shown()).toBe(t("toast.running"));
    } finally {
      await setLang(before);
    }
  });

  it("does not take away what was said since, nor bring back what that replaced", () => {
    hintThroughReread(() => "Switched to branch “Second”.", false, "branch");
    const answered = hintMeanwhile(() => "Creating a branch…");
    hint("The turn failed.", true);
    answered();
    expect(shown()).toBe(errorPrefix(LANG) + "The turn failed.");
    hint("");
    expect(shown()).toBe(t("toast.running"));
  });

  it.each([
    ["the first of two ends first", [0, 1]],
    ["the second ends first", [1, 0]],
  ])("leaves neither of two behind when %s", (_what, order) => {
    hintThroughReread(() => "The restart was refused.", true, "kernel");
    const answered = [hintMeanwhile(() => "Creating a branch…"), hintMeanwhile(() => "Deleting…")];
    answered[order[0]!]!();
    expect(shown()).toBe(order[0] ? "Creating a branch…" : "Deleting…");
    answered[order[1]!]!();
    expect(shown()).toBe(errorPrefix(LANG) + "The restart was refused.");
  });

  it("says the later of two again, and gives back no line whose time was over meanwhile", () => {
    const [created, deleted] = [hintMeanwhile(() => "Creating a branch…"), hintMeanwhile(() => "Deleting…")];
    hintThroughReread(() => "Switched to branch “Second”.", false, "branch");
    hint(""); // a turn ends
    expect(shown()).toBe("Deleting…");
    deleted();
    expect(shown()).toBe("Creating a branch…");
    created();
    expect(shown()).toBe(t("toast.running"));
  });

  // The end of a turn, or of a read, emptied the line although a deletion went on for seconds.
  it("stands until it ends, in the language of the page, whatever else is said and is over meanwhile", () => {
    let words = "Deleting “A1”…";
    const answered = hintMeanwhile(() => words);
    running.value = false;
    hint("");
    expect(shown()).toBe(words);
    words = "正在删除「A1」…";
    if (!keepLastingHint()) hint(""); // as the end of a read does
    expect(shown()).toBe(words);
    hint("Uploaded a.csv.");
    hint("");
    expect(shown()).toBe(words);
    answered();
    expect(shown()).toBe("");
  });

  it("belongs to its session, and so does the line under it", () => {
    hintThroughReread(() => "Switched to branch “Second”.", false, "branch");
    const lost = hintMeanwhile(() => "Disconnected…");
    const created = hintMeanwhile(() => (currentId.value === "f-1" ? "Creating a branch…" : ""));
    currentId.value = "f-2";
    hint(""); // as the opening of a session does
    expect(shown()).toBe("Disconnected…");
    lost();
    expect(shown()).toBe(t("toast.running"));
    currentId.value = "f-1";
    hint("");
    expect(shown()).toBe("Creating a branch…");
    created();
  });
});

describe("a lost connection", () => {
  const line = new El();
  let shown: () => string;
  beforeEach(() => {
    line.innerHTML = "";
    shown = statusLine(line);
  });
  afterEach(noSession);

  // The line was empty afterwards, over an open approval card and beside a panel that named the files.
  it("gives back what the line said, and leaves what was said meanwhile, also when a retry fails", () => {
    openSession({ approval: true, runs: true });
    hint("");
    showDisconnectBanner();
    hideDisconnectBanner();
    expect(shown()).toBe(approvalCopy("waiting"));
    hintThroughReread(() => "Switched to branch “Second”; gone.csv was deleted.", false, "branch");
    showDisconnectBanner();
    showDisconnectBanner();
    hideDisconnectBanner();
    expect(shown()).toBe("Switched to branch “Second”; gone.csv was deleted.");
    showDisconnectBanner();
    hint("The message was not sent.", true);
    showDisconnectBanner();
    hideDisconnectBanner();
    expect(shown()).toBe(errorPrefix(LANG) + "The message was not sent.");
  });

  it.each([
    ["the page", hint],
    ["an upload or the microphone", composerHint],
  ])("is announced by the banner alone, and the next line, from %s, is announced again", (_who, say) => {
    showDisconnectBanner();
    expect([shown() !== "", line.attrs["aria-live"]]).toEqual([true, "off"]);
    say("The message was not sent.", true);
    expect(line.attrs["aria-live"]).toBe("polite");
    hideDisconnectBanner();
  });
});

it("breaks a long file name on the status line, which made the page of a phone wider than its window", () => {
  const css = readFileSync(
    join(dirname(fileURLToPath(import.meta.url)), "../../../../openai4s/server/webui/style.css"),
    "utf8",
  );
  const rules = [...css.matchAll(/([^{}]+)\{([^{}]*)\}/g)].filter((rule) => rule[1]!.trim() === ".composer-hint");
  expect(rules.map((rule) => rule[2]).join(";")).toContain("overflow-wrap:anywhere");
});

describe("why something was refused", () => {
  const line = new El();
  const hidden = { workspace: false, sidebar: true };

  beforeEach(() => {
    showNotice.mockClear();
    line.innerHTML = "";
    const holds = (name: string, yes: () => boolean) => ({ classList: { contains: (cls: string) => cls === name && yes() } });
    const workspace = holds("hidden", () => hidden.workspace);
    vi.stubGlobal("document", {
      body: holds("sidebar-collapsed", () => hidden.sidebar),
      querySelector: (selector: string) => (selector === "#composer-hint" ? line : selector === "#workspace" ? workspace : null),
      createElement: () => new El(),
    });
  });
  afterEach(() => vi.unstubAllGlobals());

  it.each([
    ["on the status line of a wide window", { narrow: false, sidebar: false, start: false }, "line"],
    ["on the status line of a narrow window whose sidebar is closed", { narrow: true, sidebar: true, start: false }, "line"],
    ["in a notice while the open sidebar lies over a narrow window", { narrow: true, sidebar: false, start: false }, "notice"],
    ["in a notice on the start page, which hides the status line", { narrow: false, sidebar: false, start: true }, "notice"],
  ])("stands %s", (_where, { narrow, sidebar, start }, where) => {
    Object.assign(hidden, { workspace: start, sidebar });
    vi.stubGlobal("window", { matchMedia: () => ({ matches: narrow }) });
    hintRefusal(() => "Delete failed.", "deletion");
    if (where === "notice") {
      expect(showNotice.mock.calls).toEqual([["Delete failed."]]);
      expect(line.childNodes).toEqual([]);
    } else {
      expect(showNotice).not.toHaveBeenCalled();
      expect(line.firstChild!.textContent).toBe(errorPrefix(LANG) + "Delete failed.");
      expect(keepLastingHint()).toBe(true);
    }
  });
});

describe("context menu keyboard (SYNC-9, SYNC-10)", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.useRealTimers();
  });

  class Node {
    children: Node[] = [];
    parent: Node | null = null;
    attrs: Record<string, string> = {};
    className = "";
    textContent = "";
    innerHTML = "";
    type = "";
    disabled = false;
    style: Record<string, string> = {};
    classList = { add: (name: string) => (this.className += " " + name) };
    onclick: ((e: { stopPropagation: () => void }) => void) | null = null;
    offsetHeight = 100;
    offsetWidth = 100;
    isConnected = true;
    constructor(readonly tagName: string, readonly doc: FakeDoc) {}
    setAttribute(name: string, value: string) { this.attrs[name] = value; }
    appendChild(child: Node) { child.parent = this; this.children.push(child); return child; }
    remove() {
      if (this.parent) this.parent.children = this.parent.children.filter((c) => c !== this);
      this.parent = null;
      this.isConnected = false;
    }
    walk(): Node[] { return this.children.flatMap((c) => [c, ...c.walk()]); }
    contains(node: unknown) { return node === this || this.walk().includes(node as Node); }
    querySelector(sel: string) { return sel === "button" ? this.walk().find((n) => n.tagName === "button") ?? null : null; }
    querySelectorAll(sel: string) { return sel === '[role="menuitem"]' ? this.walk().filter((n) => n.attrs.role === "menuitem") : []; }
    focus() { this.doc.activeElement = this; }
    getBoundingClientRect() { return { top: 10, bottom: 30, left: 10 }; }
  }
  class FakeDoc {
    activeElement: unknown = null;
    listeners: Record<string, Array<(e: unknown) => void>> = {};
    body = new Node("body", this);
    createElement = (tag: string) => new Node(tag, this);
    addEventListener(type: string, fn: (e: unknown) => void) { (this.listeners[type] ||= []).push(fn); }
    removeEventListener(type: string, fn: (e: unknown) => void) {
      this.listeners[type] = (this.listeners[type] || []).filter((f) => f !== fn);
    }
    key(key: string) {
      const event = { key, defaultPrevented: false, preventDefault() { event.defaultPrevented = true; } };
      for (const fn of [...(this.listeners.keydown || [])]) fn(event);
      return event;
    }
  }

  async function open() {
    vi.useFakeTimers();
    const doc = new FakeDoc();
    vi.stubGlobal("document", doc);
    vi.stubGlobal("window", { innerHeight: 800, innerWidth: 1200 });
    vi.stubGlobal("HTMLElement", Node);
    const anchor = new Node("button", doc);
    doc.body.appendChild(anchor);
    anchor.focus();
    const chosen: string[] = [];
    const { openMenu } = await import("./chrome");
    const pick = (label: string) => () =>
      void chosen.push(label + " with focus on " + (doc.activeElement === anchor ? "anchor" : "other"));
    openMenu(anchor as unknown as Element, [
      { label: "Rename", onClick: pick("Rename") },
      { label: "Export", onClick: pick("Export") },
      { sep: true },
      { label: "Delete", onClick: pick("Delete") },
    ]);
    vi.runAllTimers();
    const menu = doc.body.children.find((n) => n.attrs.role === "menu")!;
    const items = menu.children.filter((n) => n.attrs.role === "menuitem");
    const label = () => (doc.activeElement as Node | null)?.children.map((c) => c.textContent).join("") ?? "";
    return { doc, anchor, menu, items, label, chosen };
  }

  it("arrow keys, Home and End move between the items and wrap", async () => {
    const { doc, label } = await open();
    expect(label()).toBe("Rename");
    expect(doc.key("ArrowDown").defaultPrevented).toBe(true);
    expect(label()).toBe("Export");
    doc.key("ArrowDown");
    expect(label()).toBe("Delete");
    doc.key("ArrowDown");
    expect(label()).toBe("Rename");
    doc.key("ArrowUp");
    expect(label()).toBe("Delete");
    doc.key("Home");
    expect(label()).toBe("Rename");
    doc.key("End");
    expect(label()).toBe("Delete");
  });

  it("Escape closes the menu and gives focus back to the button that opened it", async () => {
    const { doc, anchor, menu } = await open();
    doc.key("ArrowDown");
    doc.key("Escape");
    expect(menu.isConnected).toBe(false);
    expect(doc.activeElement).toBe(anchor);
  });

  it("a chosen item runs with focus back on the opener, so a dialog it opens returns there", async () => {
    const { items, chosen, menu } = await open();
    items[1]!.onclick!({ stopPropagation() {} });
    expect(menu.isConnected).toBe(false);
    expect(chosen).toEqual(["Export with focus on anchor"]);
  });

  it("arrow keys do nothing once focus has left the menu", async () => {
    const { doc, anchor } = await open();
    anchor.focus();
    expect(doc.key("ArrowDown").defaultPrevented).toBe(false);
    expect(doc.activeElement).toBe(anchor);
  });
});

// SYNC-29: at phone width the sidebar opened as an overlay that a tap outside
// closed but Escape did not.
describe("mobile sidebar overlay", () => {
  afterEach(() => vi.unstubAllGlobals());

  function mount(blocker: string | null = null) {
    const classes = (initial = "") => {
      const set = new Set(initial.split(" ").filter(Boolean));
      return {
        toggle: (name: string, on?: boolean) => ((on ?? !set.has(name)) ? set.add(name) : set.delete(name), set.has(name)),
        contains: (name: string) => set.has(name),
      };
    };
    const keydown: Array<(e: { key: string; defaultPrevented: boolean }) => void> = [];
    const reopen = { classList: classes(), focus: vi.fn() };
    const body = { classList: classes(), appendChild: vi.fn() };
    let scrim: { id: string; className: string; classList: ReturnType<typeof classes>; onclick: unknown } | null = null;
    vi.stubGlobal("window", { matchMedia: () => ({ matches: true }) });
    vi.stubGlobal("document", {
      body,
      getElementById: (id: string) => (id === "mobile-scrim" ? scrim : null),
      querySelector: (sel: string) => (sel === "#sidebar-reopen" ? reopen : blocker && sel.includes(blocker) ? {} : null),
      createElement: () => {
        const node = { id: "", onclick: null as unknown, classList: classes(), set className(v: string) { node.classList = classes(v); } };
        scrim = node as unknown as typeof scrim;
        return node;
      },
      addEventListener: (type: string, fn: (e: { key: string; defaultPrevented: boolean }) => void) => {
        if (type === "keydown") keydown.push(fn);
      },
    });
    const press = (key: string) => keydown.forEach((fn) => fn({ key, defaultPrevented: false }));
    return { body, reopen, press };
  }

  it("Escape closes the open overlay and puts focus on the button that reopens it", async () => {
    vi.resetModules();
    const { setSidebar } = await import("./dom");
    const { body, reopen, press } = mount();
    setSidebar(false);
    expect(body.classList.contains("sidebar-collapsed")).toBe(false);
    press("Escape");
    expect(body.classList.contains("sidebar-collapsed")).toBe(true);
    expect(reopen.focus).toHaveBeenCalledTimes(1);
  });

  it("leaves Escape to a menu open above the overlay", async () => {
    vi.resetModules();
    const { setSidebar } = await import("./dom");
    const { body, press } = mount(".ctx-menu");
    setSidebar(false);
    press("Escape");
    expect(body.classList.contains("sidebar-collapsed")).toBe(false);
  });
});
