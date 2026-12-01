/**
 * G-46: the menu beside Send. "Plan first" sends this one draft in plan mode
 * (plan mode itself stays off), and "Ask a side question" is offered with
 * the reason it cannot run when it cannot. Send itself is unchanged.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const wsMock = vi.hoisted(() => ({ sub: vi.fn(), unsub: vi.fn() }));
const loadMock = vi.hoisted(() => ({ loadSessions: vi.fn(async () => {}) }));
vi.mock("../ws/connect", () => wsMock);
vi.mock("../sessions/load", () => loadMock);

import { setLang } from "../../i18n/runtime";
import { currentId, project } from "../../stores/session";
import { resetStoreFields } from "../../stores/signal-field";
import { planMode } from "../../stores/stream";
import { credentialMissing } from "../customize/models";
import { closeTurnTicket } from "./ticket";
import { send } from "./send";
import { sendMenuItems } from "./sendMenu";

type FakeEl = Record<string, unknown> & { value: string; children: unknown[] };

function fakeEl(): FakeEl {
  const node: FakeEl = {
    classList: { add: () => {}, remove: () => {}, toggle: () => {}, contains: () => false },
    value: "",
    children: [],
    dataset: {},
    style: {},
    innerHTML: "",
    textContent: "",
    appendChild(child: unknown) {
      node.children.push(child);
      return child;
    },
    remove() {},
    focus() {},
    setAttribute() {},
    removeAttribute() {},
    querySelector: () => null,
    querySelectorAll: () => [],
    addEventListener() {},
    scrollTo() {},
  };
  return node;
}

const nodes: Record<string, FakeEl> = {};
let posted: Array<Record<string, unknown>> = [];

beforeEach(async () => {
  await setLang("en");
  resetStoreFields();
  closeTurnTicket();
  for (const id of ["composer", "messages", "composer-hint", "cancel-btn", "send-btn", "workspace"]) {
    nodes[id] = fakeEl();
  }
  vi.stubGlobal("document", {
    querySelector: (sel: string) => nodes[sel.replace(/^#/, "")] ?? null,
    querySelectorAll: () => [],
    getElementById: (id: string) => nodes[id] ?? null,
    createElement: () => fakeEl(),
    createElementNS: () => fakeEl(),
    createTextNode: (text: string) => ({ text }),
    documentElement: fakeEl(),
    body: fakeEl(),
  });
  vi.stubGlobal("window", {});
  posted = [];
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    const path = String(url).replace("/api/v1", "");
    if (path === "/frames/frame_1/message") posted.push(JSON.parse(String(init?.body || "{}")));
    return Promise.resolve({
      ok: true,
      status: 200,
      text: () => Promise.resolve(JSON.stringify({ request_id: "req-1", execution_id: "exec-1" })),
    });
  });
  currentId.value = "frame_1";
  project.value = "proj_1";
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("the Send menu (G-46)", () => {
  it("plans one message without switching plan mode on", async () => {
    expect(planMode.value).toBe(false);
    await send("compare the two cohorts", { plan: true });
    expect(posted).toHaveLength(1);
    expect(posted[0]!.plan).toBe(true);
    expect(planMode.value).toBe(false);
    // Send itself is unchanged: an ordinary send is not a plan.
    await send("and plot it");
    expect(posted[1]!.plan).toBe(false);
  });

  it("offers Plan first for the draft, and refuses an empty one", () => {
    const sendPlan = vi.fn();
    nodes.composer!.value = "  draft the analysis ";
    const [plan] = sendMenuItems(sendPlan);
    expect(plan!.label).toBe("Plan first");
    plan!.onClick!();
    expect(sendPlan).toHaveBeenCalledWith("  draft the analysis ");
    nodes.composer!.value = "  ";
    plan!.onClick!();
    expect(sendPlan).toHaveBeenCalledTimes(1);
    const said = (nodes["composer-hint"]!.children as FakeEl[]).map((c) => c.textContent).join("");
    expect(said).toContain("Type a message first");
  });

  it("offers the side question, saying why when it cannot run", () => {
    const [, side] = sendMenuItems(() => undefined);
    expect(side!.label).toBe("Ask a side question");
    expect(side!.desc).toContain("without interrupting the agent");
    credentialMissing.value = true;
    const [, blocked] = sendMenuItems(() => undefined);
    expect(blocked!.desc).toBe("No model is configured, so a side question cannot be answered");
  });
});
