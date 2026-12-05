/**
 * R1-UIC-8: "Back to parent session" opened the parent wherever its open left
 * the transcript (its end), with the delegation card folded inside the
 * finished turn's process. It now lands on the card that started this child:
 * the turn's process is opened, the card scrolled to the middle and flashed,
 * and the transcript stops following its end, as "Show in conversation" does.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

type Fake = {
  tagName: string;
  id: string;
  className: string;
  attrs: Record<string, string>;
  children: Fake[];
  parentElement: Fake | null;
  scrolled: unknown[];
  clicks: number;
  onclick: ((event?: unknown) => unknown) | null;
  classList: { contains(n: string): boolean; add(n: string): void; remove(n: string): void };
  getAttribute(n: string): string | null;
  setAttribute(n: string, v: string): void;
  appendChild(kid: Fake): Fake;
  scrollIntoView(options: unknown): void;
  click(): void;
};

function fake(tag = "DIV", cls = ""): Fake {
  const node: Fake = {
    tagName: tag.toUpperCase(),
    id: "",
    className: cls,
    attrs: {},
    children: [],
    parentElement: null,
    scrolled: [],
    clicks: 0,
    onclick: null,
    classList: {
      contains: (n) => node.className.split(/\s+/).includes(n),
      add: (n) => {
        if (!node.classList.contains(n)) node.className = (node.className + " " + n).trim();
      },
      remove: (n) => {
        node.className = node.className.split(/\s+/).filter((c) => c && c !== n).join(" ");
      },
    },
    getAttribute: (n) => (n in node.attrs ? node.attrs[n]! : null),
    setAttribute: (n, v) => {
      node.attrs[n] = v;
    },
    appendChild: (kid) => {
      node.children.push(kid);
      kid.parentElement = node;
      return kid;
    },
    scrollIntoView: (options) => {
      node.scrolled.push(options);
    },
    click: () => {
      node.clicks += 1;
      node.onclick?.();
    },
  };
  return node;
}

const screen = vi.hoisted(() => ({ onScreen: new Set<unknown>(), made: [] as unknown[] }));

vi.mock("./dom", () => ({
  $: (selector: string) => (selector === "#messages" ? { contains: (node: unknown) => screen.onScreen.has(node) } : null),
  el: (tag: string, cls?: string | null) => {
    const node = fake(tag, cls || "");
    screen.made.push(node);
    return node;
  },
  enableComposer: vi.fn(),
  setTitle: () => {},
  framePath: (fid: string) => "/frames/" + fid,
}));
vi.mock("./icon", () => ({ iconEl: () => fake("span") }));
vi.mock("../artifacts/ui", () => ({ applyArtifactDeepLink: vi.fn(async () => {}), dockOpen: vi.fn() }));

import { currentId } from "../../stores/session";
import { resetStoreFields } from "../../stores/signal-field";
import { stepEls } from "../../stores/stream";
import { _messagesFollow } from "../../stores/ui";
import { binds } from "./binds";
import { backToParent, buildSubagentPage, delegationCardFor, type SubagentPage } from "./subagent";

/** A finished turn: its process row (closed) and the delegation card folded under it. */
function foldedTurn(): { turn: Fake; head: Fake; card: Fake } {
  const turn = fake("DIV", "msg assistant");
  const head = fake("BUTTON", "turn-process-head");
  head.setAttribute("aria-expanded", "false");
  head.onclick = () => {
    head.setAttribute("aria-expanded", "true");
    card.classList.remove("tp-hidden");
  };
  const card = fake("DIV", "step step-delegate tp-member tp-hidden");
  turn.appendChild(head);
  turn.appendChild(card);
  return { turn, head, card };
}

const PAGE: SubagentPage = {
  frame_id: "f-kid",
  project_id: "p-1",
  title: "kid",
  parent: { frame_id: "f-root", title: "Root", is_session: true },
};

let opened: string[] = [];

function parentWith(handles: Record<string, { card: Fake; step: Record<string, unknown> }>): void {
  binds.openConversation = async (fid: string) => {
    opened.push(fid);
    currentId.value = fid;
    stepEls.value = handles;
    for (const handle of Object.values(handles)) screen.onScreen.add(handle.card);
    return undefined as never;
  };
}

beforeEach(() => {
  resetStoreFields();
  screen.onScreen.clear();
  screen.made = [];
  opened = [];
  currentId.value = "f-kid";
  _messagesFollow.value = true;
});

afterEach(() => {
  binds.openConversation = () => {};
});

describe("Back to parent session (R1-UIC-8)", () => {
  it("the button lands on the delegation card that started this child", async () => {
    const other = fake("DIV", "step step-delegate");
    const code = fake("DIV", "step step-code");
    const { head, card } = foldedTurn();
    parentWith({
      "s-1": { card: code, step: { kind: "code" } },
      "s-2": { card: other, step: { kind: "delegate", output: { task_status: "completed", frame_id: "f-sibling" } } },
      "s-3": { card, step: { kind: "delegate", status: "done", output: { task_status: "completed", frame_id: "f-kid" } } },
    });
    buildSubagentPage(PAGE);
    const back = (screen.made as Fake[]).find((node) => node.classList.contains("subagent-back"))!;
    back.onclick!();
    await vi.waitFor(() => expect(card.classList.contains("locate-flash")).toBe(true));
    expect(opened).toEqual(["f-root"]);
    // The finished turn's process was opened by its own row, then the card shown.
    expect(head.clicks).toBe(1);
    expect(card.classList.contains("tp-hidden")).toBe(false);
    expect(card.scrolled).toEqual([expect.objectContaining({ block: "center" })]);
    expect(other.scrolled).toEqual([]);
    // The transcript no longer follows its end, which would take the view back down.
    expect(_messagesFollow.value).toBe(false);
  });

  it("finds a fan-out's child, and not a card that left the screen", () => {
    const card = fake("DIV", "step step-delegate");
    const step = {
      kind: "delegate",
      output: { children: [{ child_id: "c-1", frame_id: "f-a" }, { child_id: "c-2", frame_id: "f-kid" }] },
    };
    stepEls.value = { "s-9": { card, step } };
    expect(delegationCardFor("f-kid")).toBeNull();
    screen.onScreen.add(card);
    expect(delegationCardFor("f-kid")).toBe(card);
    expect(delegationCardFor("f-a")).toBe(card);
    expect(delegationCardFor("f-none")).toBeNull();
  });

  it("does nothing more when the open ended elsewhere, or there is no parent", async () => {
    const { card } = foldedTurn();
    binds.openConversation = async (fid: string) => {
      opened.push(fid);
      currentId.value = "f-somewhere-else";
      stepEls.value = { "s-3": { card, step: { kind: "delegate", output: { task_status: "completed", frame_id: "f-kid" } } } };
      screen.onScreen.add(card);
      return undefined as never;
    };
    expect(await backToParent(PAGE)).toBe(false);
    expect(card.scrolled).toEqual([]);
    expect(_messagesFollow.value).toBe(true);
    expect(await backToParent({ ...PAGE, parent: {} })).toBe(false);
    expect(opened).toEqual(["f-root"]);
  });
});
