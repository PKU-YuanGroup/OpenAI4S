/**
 * H-80: while `ask_user` waits, the session waits on the person.
 *
 * With a question card open every surface still said "running": the sidebar
 * row and the home page wrote Running, the tab title had the ⏳ mark, the
 * status line counted "Waiting for the tool 2 min 46 s", and the composer
 * said a message would queue behind a running turn. The approval card's
 * waiting state already did this right; a question card now drives the same
 * surfaces in its own words.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { setLang, t } from "../../i18n/runtime";
import { currentId, sessions } from "../../stores/session";
import { resetStoreFields } from "../../stores/signal-field";
import { running } from "../../stores/stream";
import { documentTitle } from "../sessions/doc-title";
import { sessionStateLabel } from "../sessions/picker";
import { patchSessionFromFrameUpdate } from "../ws/handlers";
import type { WsMessage } from "../ws/types";
import {
  approvalCopy,
  approvalPendingFor,
  pendingQuestionCard,
  questionPendingFor,
  resetApprovalState,
  syncPendingApproval,
} from "./approval";
import { turnPhase } from "./turnStatus";

class Node {
  className = "";
  textContent = "";
  title = "";
  placeholder = "";
  dataset: Record<string, string> = {};
  children: Node[] = [];
  isConnected = true;
  classList = {
    add: (...names: string[]) => names.forEach((n) => this.toggleClass(n, true)),
    remove: (...names: string[]) => names.forEach((n) => this.toggleClass(n, false)),
    contains: (name: string) => this.className.split(/\s+/).includes(name),
    toggle: (name: string, on?: boolean) => this.toggleClass(name, on ?? !this.classList.contains(name)),
  };
  private toggleClass(name: string, on: boolean): boolean {
    const set = new Set(this.className.split(/\s+/).filter(Boolean));
    if (on) set.add(name);
    else set.delete(name);
    this.className = [...set].join(" ");
    return on;
  }
  getBoundingClientRect() {
    return { top: 0, bottom: 400, height: 400 };
  }
  querySelector(sel: string): Node | null {
    return this.querySelectorAll(sel)[0] ?? null;
  }
  querySelectorAll(sel: string): Node[] {
    const want = sel.replace(/^\./, "");
    const out: Node[] = [];
    const walk = (node: Node) =>
      node.children.forEach((child) => {
        if (child.classList.contains(want)) out.push(child);
        walk(child);
      });
    walk(this);
    return out;
  }
  insertBefore(child: Node): Node {
    this.children.push(child);
    return child;
  }
  appendChild(child: Node): Node {
    this.children.push(child);
    return child;
  }
}

let host: Node;
let list: Node;
let composer: Node;
let hints: string[];
let doc: { title: string };

beforeEach(async () => {
  resetStoreFields();
  resetApprovalState();
  await setLang("zh");
  host = new Node();
  list = new Node();
  const row = new Node();
  row.className = "session running";
  row.dataset.frameId = "f-1";
  const badge = new Node();
  badge.className = "s-badge run";
  badge.textContent = t("dash.badge.running");
  row.children.push(badge);
  list.children.push(row);
  composer = new Node();
  composer.className = "queueing";
  composer.placeholder = t("composer.placeholderQueue");
  hints = [];
  doc = { title: "OpenAI4S" };
  vi.stubGlobal("requestAnimationFrame", (cb: () => void) => {
    cb();
    return 1;
  });
  vi.stubGlobal("cancelAnimationFrame", () => undefined);
  vi.stubGlobal("hint", (text: string) => hints.push(text));
  vi.stubGlobal("document", {
    get title() {
      return doc.title;
    },
    set title(value: string) {
      doc.title = value;
    },
    querySelector: (sel: string) =>
      sel === "#messages" ? host : sel === "#session-list" ? list : sel === "#composer" ? composer : null,
    getElementById: (id: string) => (id === "messages" ? host : null),
    createElement: () => new Node(),
  });
  currentId.value = "f-1";
  running.value = true;
});

afterEach(() => {
  vi.unstubAllGlobals();
});

function openQuestion(): Node {
  const wrap = new Node();
  wrap.className = "q-wrap";
  host.children.push(wrap);
  return wrap;
}

describe("an open question card (H-80)", () => {
  it("puts every surface in the waiting state, then back to running", () => {
    const wrap = openQuestion();
    syncPendingApproval();
    expect(pendingQuestionCard()).not.toBeNull();
    expect(questionPendingFor.value).toBe("f-1");
    expect(approvalPendingFor.value).toBeNull();
    // Tab title, status line, sidebar badge, composer placeholder.
    expect(doc.title).toBe("（待回答）OpenAI4S");
    expect(turnPhase()?.phase).toBe("question");
    expect(hints.at(-1)).toBe(approvalCopy("question.waiting"));
    const row = list.children[0]!;
    expect(row.children[0]!.textContent).toBe("待回答");
    expect(row.classList.contains("awaiting")).toBe(true);
    expect(composer.placeholder).toBe(approvalCopy("question.placeholder"));

    // Answered: the card settles and the turn runs again.
    wrap.classList.add("settled");
    syncPendingApproval();
    expect(questionPendingFor.value).toBeNull();
    expect(doc.title).toBe("OpenAI4S");
    expect(turnPhase()?.phase).not.toBe("question");
    expect(hints.at(-1)).toBe(""); // to what the session has to say (sessions/chrome.test.ts)
    expect(row.children[0]!.textContent).toBe(t("dash.badge.running"));
    expect(row.classList.contains("awaiting")).toBe(false);
    expect(composer.placeholder).toBe(t("composer.placeholderQueue"));
  });

  it("titles a background tab and labels a session row from the server's flag", () => {
    expect(
      documentTitle({ open: true, name: "FDR", project: "", running: true, awaiting: false, asking: true }),
    ).toBe("（待回答）FDR — OpenAI4S");
    expect(sessionStateLabel({ id: "f-2", running: true, awaiting_answer: true })).toBe("待回答");

    sessions.value = [{ id: "f-2", running: true }] as never;
    patchSessionFromFrameUpdate({ type: "session_status", frame_id: "f-2", status: "question", awaiting_answer: true } as WsMessage);
    const row = (sessions.value as Array<Record<string, unknown>>)[0]!;
    expect(row.awaiting_answer).toBe(true);
    patchSessionFromFrameUpdate({ type: "session_status", frame_id: "f-2", status: "completed" } as WsMessage);
    expect(row.awaiting_answer).toBe(false);
  });
});
