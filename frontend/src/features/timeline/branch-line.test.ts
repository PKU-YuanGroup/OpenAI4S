/**
 * What the status line and the branch panel say after a branch action, as the
 * page does it: the panel's own buttons, the server's events and answers, and
 * the real re-read of the conversation that follows. Only the server is a
 * stand-in, and the DOM.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
const dialogs = vi.hoisted(() => ({ notices: [] as string[] }));
vi.mock("../chrome/dialog", () => ({
  askConfirm: async () => true,
  askText: async () => "Fit",
  showNotice: async (text: string) => void dialogs.notices.push(text),
}));

import { t as coreT } from "../../i18n";
import { setLang } from "../../i18n/runtime";
import { project, sessions } from "../../stores/session";
import { resetStoreFields } from "../../stores/signal-field";
import { _seqSeen, ws } from "../../stores/stream";
import { activeTab } from "../../stores/ui";
import { loadArtifacts } from "../artifacts/load";
import { forkFromCell } from "../execution/branch";
import { branchT } from "../execution/copy";
import { historyT } from "../messages/copy";
import { FakeDoc, type FakeEl } from "../messages/fakeDom.testkit";
import { bindTranscriptLanguage, openConversation } from "../messages/open";
import * as line from "../sessions/chrome";
import { exportSessionPackage } from "../sessions/package";
import { handleIncomingMessage } from "../ws/connect";
import { clearWsDebouncers, registerBuiltinHandlers } from "../ws/handlers";
import { onEvent, resetWsHandlers } from "../ws/registry";
import { actionErrorText, timelineT as t } from "./copy";
import { installTimeline, loadWorkbenchState, renderActionTimeline } from "./index";
import { followBranch } from "./ws";

const ALT = "br-alt";
const QUESTION = "Which dose fits best?";
type Answer = { status?: number; body: unknown };

/** The session as the server has it: the branch that is open, its head, and its files. */
let branch = "f-1";
let head = "cp-main";
/** The checkpoints of the open branch before that one, since it was opened. */
let before: string[] = [];
let files: string[] = [];
let reverts = 0;
/** Files that a branch lost: every change of the branch names them, as the server does. */
let lost: string[] = [];
/** Whether the checkpoint has a copy of the plans, annotations and memories: an older one has none. */
let kept = true;
const NO_COPY = "legacy_checkpoint_without_domain_state_snapshot";
/** How often the conversation was read. */
let reads = 0;
/** What a test answers itself, by the end of the path. */
let answers: Record<string, () => Answer | Promise<Answer>> = {};

const ok = (body: unknown): Answer => ({ body });
const cancelled: Answer = { status: 409, body: { error: "cancelled", code: "execution_cancelled" } };
const why = () => actionErrorText({ code: "execution_cancelled" });
const artifacts = () => ({ applied: true, missing: lost, missing_count: lost.length });
const state = () => ({ applied: kept, reason: kept ? null : NO_COPY });

function projection(): unknown {
  const on = { enabled: true };
  // The checkpoint of a revert says that this can be undone, while it is the head of the branch.
  const automatic = (at: string) =>
    ({ checkpoint_id: at, internal: true, metadata: at.startsWith("cp-revert") ? { undo_checkpoint_id: "cp-before" } : {} });
  const row = (id: string, name: string, at: string) => ({
    branch_id: id, name, head_checkpoint_id: at, activatable: true,
    checkpoints: [
      ...[at, ...(id === branch ? before : [])].map(automatic),
      { checkpoint_id: "cp-old-" + id, reason: "manual" },
    ],
  });
  return {
    root_frame_id: "f-1",
    branch_id: branch,
    capabilities: {
      activate: on, checkpoint: on, revert_preview: on, revert: on,
      fork: { ...on, fork_from_message: on },
    },
    branches: [row("f-1", "", branch === "f-1" ? head : "cp-main"), row(ALT, "Fit", branch === ALT ? head : "cp-alt")],
  };
}

/** Another checkpoint for the open branch: every window is told before the answer goes out. */
function reverted(): Answer {
  before = [head, ...before];
  head = "cp-revert-" + (reverts += 1);
  const at = { frame_id: "f-1", branch_id: branch, checkpoint_id: head };
  onEvent({ type: "branch_projection_restored", ...at });
  onEvent({ type: "branch_reverted", ...at, root_frame_id: "f-1", ok: true });
  const own = { applied: kept };
  const session_state = { partial: !kept, ...(kept ? {} : { reason: NO_COPY }), plans: own, review: own, memory: own };
  return ok({ ok: true, checkpoint: { branch_id: branch, checkpoint_id: head }, projection: { artifacts: artifacts(), session_state } });
}
/** `kernel` and `issues`: what came of its variables. */
function switched(id: string, kernel = "active", issues: { issues?: unknown[] } = {}): Answer {
  const status = kernel === "active" && !kept ? "partial" : kernel;
  branch = id;
  before = [];
  head = id === ALT ? "cp-alt" : "cp-main";
  onEvent({ type: "branch_activation_state", frame_id: "f-1", branch_id: id, checkpoint_id: head, status });
  const namespace = { applied: kernel === "active", status: kernel, issues: [], ...issues };
  const dimensions = { artifacts: artifacts(), plans: state(), memories: state(), namespace };
  return ok({ ok: status === "active", status, current_branch_id: id, checkpoint_id: head, dimensions });
}
/** A Cell ran on the open branch: the last revert cannot be undone any more. */
function ran(): void {
  before = [head, ...before];
  head = "cp-cell";
}

function serve(path: string, method: string): Answer | Promise<Answer> {
  const own = Object.keys(answers).find((end) => path.endsWith(end));
  if (own) return answers[own]!();
  if (method === "POST") {
    if (path.endsWith("/activate")) return switched(path.split("/").at(-2)!);
    if (path.endsWith("/revert-preview"))
      return ok({ preview: { branch_id: branch, target_checkpoint_id: "cp-old-" + branch, can_apply: true } });
    if (path.endsWith("/branches/revert") || path.endsWith("/revert/undo")) return reverted();
    if (path.endsWith("/branches/fork")) return ok({ branch_id: ALT, name: "Fit" });
    return ok({ ok: true });
  }
  if (path.endsWith("/branches?outline=1")) return ok(projection());
  if (path.endsWith("/artifacts")) return ok(files.map((name) => ({ id: name, filename: name })));
  if (path.includes("/messages?")) {
    reads += 1;
    return ok({
      messages: [{ role: "user", content: QUESTION, seq: 1, message_id: "m-1", fork_checkpoint_id: "cp-q" }],
      has_earlier: false,
    });
  }
  if (path.endsWith("/steps")) return ok({ steps: [] });
  if (path.endsWith("/approvals")) return ok({ approvals: [] });
  if (path.endsWith("/status")) return ok({ running: false, status: "completed" });
  return ok({});
}

let doc: FakeDoc;
let narrow = false;
let unbind = () => {};
const settle = () => vi.advanceTimersByTimeAsync(600);
const status = () => doc.querySelector("#composer-hint")!;
const shown = () => status().textContent;
const panel = () => doc.querySelector("#dock-timeline .branch-panel")!;
const panelSays = (name: string) => panel().querySelector("." + name)?.textContent || "";
const click = (node: FakeEl) => void (node.onclick as () => unknown)();
const button = (label: string) => panel().querySelectorAll("button").find((node) => node.textContent === label);
async function press(label: string): Promise<void> {
  const found = button(label);
  expect(found?.disabled, label).toBe(false);
  click(found!);
  await settle();
}
async function revert(): Promise<void> {
  await press(t("branch.preview"));
  await press(t("branch.revert"));
}
const deleted = (...names: string[]) => branchT("branch.deletedFiles", names.join(", "));

async function openTimeline(fid: string): Promise<void> {
  void openConversation(fid, "p");
  await settle();
  activeTab.value = "timeline";
  renderActionTimeline();
}

/** Whether a screen reader is told when this text changes (the nearest live region decides). */
function announced(node: FakeEl | null): boolean {
  for (let at = node; at; at = at.parentNode) {
    const live = at.getAttribute("aria-live");
    if (live) return live !== "off";
    if (["status", "alert"].includes(at.getAttribute("role") || "")) return true;
  }
  return false;
}

beforeEach(async () => {
  vi.useFakeTimers();
  await setLang("en");
  resetStoreFields();
  resetWsHandlers();
  branch = "f-1";
  head = "cp-main";
  before = [];
  files = [];
  lost = [];
  kept = true;
  answers = {};
  narrow = false;
  dialogs.notices = [];
  doc = new FakeDoc();
  for (const id of ["messages", "composer-hint", "dock-timeline"]) {
    const node = doc.createElement("div");
    node.id = id;
    doc.body.appendChild(node);
  }
  doc.querySelector("#dock-timeline")!.setAttribute("aria-live", "polite"); // Shell.tsx
  vi.stubGlobal("document", doc);
  vi.stubGlobal("window", Object.assign(globalThis, { matchMedia: () => ({ matches: narrow }) }));
  vi.stubGlobal("fetch", async (url: string, init?: { method?: string }) => {
    const { status: code = 200, body } = await serve(String(url).replace(/^.*\/api\/v1/, ""), init?.method || "GET");
    return { ok: code < 400, status: code, text: async () => JSON.stringify(body), json: async () => body };
  });
  // What sessions/boot.ts and the other lanes put on the window.
  for (const [name, value] of Object.entries({ ...line, openConversation, loadArtifacts })) vi.stubGlobal(name, value);
  registerBuiltinHandlers();
  installTimeline();
  unbind = bindTranscriptLanguage();
  sessions.value = ["f-1", "f-2"].map((id) => ({ id, name: "Assay", project_id: "p" }));
  project.value = "p";
  await openTimeline("f-1");
});

afterEach(async () => {
  await settle();
  unbind();
  clearWsDebouncers();
  resetWsHandlers();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe("a line about a branch goes when it is no longer so", () => {
  async function undo(): Promise<void> {
    await revert();
    await press(t("branch.undo"));
    expect(shown()).toBe(t("branch.undone")); // also after the re-read that the undo itself brings on
  }

  it("does not say that the last revert was undone once the next one is made", async () => {
    await undo();
    await revert();
    expect(shown()).toBe("");
  });

  it.each([
    ["reverts it", () => void reverted()],
    ["switches to another one", () => void switched(ALT)],
  ])("goes when another window %s", async (_what, elsewhere) => {
    await undo();
    elsewhere();
    expect(shown()).toBe(""); // at once, not with the re-read
    await settle();
    expect(shown()).toBe("");
  });

  it("is not said when another window was faster than the re-read after the undo", async () => {
    await revert();
    answers["/revert/undo"] = () => {
      const own = reverted();
      reverted();
      return own;
    };
    await press(t("branch.undo"));
    expect(shown()).toBe("");
  });

  it("stays when the event of this window's own undo comes after the answer", async () => {
    await revert();
    let late: string[] = [];
    answers["/revert/undo"] = () => {
      resetWsHandlers();
      const own = reverted();
      registerBuiltinHandlers();
      installTimeline();
      late = ["branch_projection_restored", "branch_reverted"];
      return own;
    };
    await press(t("branch.undo"));
    expect(shown()).toBe(t("branch.undone"));
    late.forEach((type) => onEvent({ type, frame_id: "f-1", root_frame_id: "f-1", branch_id: branch, checkpoint_id: head, ok: true }));
    await settle();
    expect(shown()).toBe(t("branch.undone"));
  });

  it("is said of a branch that was open before as well, when the answer is faster than the event", async () => {
    await press(t("branch.activate"));
    switched("f-1"); // another window goes back
    await settle();
    answers["/activate"] = () => {
      resetWsHandlers();
      const own = switched(ALT);
      registerBuiltinHandlers();
      installTimeline();
      return own;
    };
    await press(t("branch.activate"));
    expect(shown()).toBe(branchT("branch.switched", "Fit"));
  });
});

describe("why a branch action failed goes when the next one is started", () => {
  const refusal = () => line.errorPrefix() + t("branch.actionFailed", why());
  const actions: Array<[string, string, () => string, (() => Promise<void>)?]> = [
    ["a checkpoint", "/branches/checkpoints", () => t("branch.checkpoint")],
    ["a preview", "/revert-preview", () => t("branch.preview")],
    ["a revert", "/branches/revert", () => t("branch.revert"), () => press(t("branch.preview"))],
    ["an undo", "/revert/undo", () => t("branch.undo"), revert],
    ["a fork", "/branches/fork", () => t("branch.fork")],
    ["a switch", "/activate", () => t("branch.activate")],
  ];

  it.each(actions)("%s", async (_what, path, label, before) => {
    await before?.();
    answers[path] = () => cancelled;
    await press(label());
    expect(shown()).toBe(refusal());
    // The second try: the reason is gone while it is under way, not only when it has worked.
    let answer: (value: Answer) => void = () => {};
    answers[path] = () => new Promise((resolve) => (answer = resolve));
    await press(label());
    expect(shown()).toBe("");
    delete answers[path];
    answer(await serve("/frames/f-1/branches" + (path === "/activate" ? "/" + ALT : "") + path, "POST"));
    await settle();
    expect(shown()).not.toContain(why());
  });

  /** Asked for in the conversation or in the Notebook, beside the open panel. */
  it.each([
    ["a branch from a question", () => click(doc.querySelector("#messages .msg-fork-btn")!), () => historyT("history.forkMessage.busy")],
    ["a branch from a Cell", () => void forkFromCell("f-1", "c-1"), () => ""],
  ])("%s, in the panel as well", async (_what, fork, meanwhile) => {
    const both = () => [shown().trim(), panelSays("timeline-error")];
    answers["/branches/fork"] = () => cancelled;
    fork();
    await settle();
    expect(both()).toEqual([refusal(), t("branch.actionFailed", why())]);
    let answer: (value: Answer) => void = () => {};
    answers["/branches/fork"] = () => new Promise((resolve) => (answer = resolve));
    fork();
    await settle();
    expect(both()).toEqual([meanwhile(), ""]);
    await openTimeline("f-2"); // where no branch is made
    expect(both()).toEqual(["", ""]);
    await openTimeline("f-1");
    expect(both()).toEqual([meanwhile(), ""]);
    answer(ok({ branch_id: ALT, name: "Fit" }));
    await settle();
  });

  it("and so does why a recovery action failed", async () => {
    const actions = [{ id: "retry", enabled: true }];
    answers["/recovery/actions"] = () => ok({ root_frame_id: "f-1", branch_id: "f-1", state: "failed", actions });
    await loadWorkbenchState("f-1", true);
    await settle();
    const card = () => doc.querySelector("#dock-timeline .kind-recovery")!;
    const retry = async () => {
      click(card().querySelectorAll("button").find((node) => node.textContent === t("recovery.action.retry"))!);
      await settle();
      return [shown(), card().querySelector(".timeline-error")?.textContent || ""];
    };
    const failed = t("recovery.action.failed", why());
    answers["/recovery/actions/retry"] = () => cancelled;
    expect(await retry()).toEqual([line.errorPrefix() + failed, failed]);
    let answer: (value: Answer) => void = () => {};
    answers["/recovery/actions/retry"] = () => new Promise((resolve) => (answer = resolve));
    expect(await retry()).toEqual(["", ""]);
    answer(ok({ ok: true }));
    await settle();
  });

  it("but not a line that somebody else wrote since", async () => {
    answers["/branches/checkpoints"] = () => cancelled;
    await press(t("branch.checkpoint"));
    line.hint("Running…", false, true);
    await press(t("branch.checkpoint"));
    expect(shown()).toContain(why());
    line.hint("Running…", false, true);
    delete answers["/branches/checkpoints"];
    await press(t("branch.checkpoint"));
    expect(shown()).toContain("Running…");
  });

  it("nor why a deletion failed, which is another matter", async () => {
    line.hintRefusal(() => "Delete failed", "deletion");
    await press(t("branch.checkpoint"));
    expect(shown()).toContain("Delete failed");
  });
});

describe("files that were deleted", () => {
  const back = (name: string) => onEvent({ type: "artifact_created", root_frame_id: "f-1", artifact: { id: name, filename: name } });
  beforeEach(() => {
    lost = ["a.csv", "b.csv"];
  });

  it("are named alike by the line and the panel after a switch, until they are back", async () => {
    files = ["a.csv", "b.csv", "kept.csv"]; // what this window had listed before
    await loadArtifacts("f-1");
    files = ["kept.csv"];
    await press(t("branch.activate"));
    const to = branchT("branch.switched", "Fit");
    expect([shown(), panelSays("branch-files-gone")]).toEqual([to + " " + deleted("a.csv", "b.csv"), deleted("a.csv", "b.csv")]);
    back("a.csv");
    await settle();
    expect([shown(), panelSays("branch-files-gone")]).toEqual([to + " " + deleted("b.csv"), deleted("b.csv")]);
    back("b.csv");
    await settle();
    expect([shown(), panelSays("branch-files-gone")]).toEqual([to, ""]);
  });

  it("are named by both after a revert and after its undo as well", async () => {
    await revert();
    expect([shown(), panelSays("branch-files-gone")]).toEqual([deleted("a.csv", "b.csv"), deleted("a.csv", "b.csv")]);
    lost = ["b.csv"];
    await press(t("branch.undo"));
    expect([shown(), panelSays("branch-files-gone")]).toEqual([t("branch.undone") + ". " + deleted("b.csv"), deleted("b.csv")]);
    back("b.csv");
    await settle();
    expect([shown(), panelSays("branch-files-gone")]).toEqual([t("branch.undone"), ""]);
  });

  it.each([
    ["has reverted the branch", () => reverted()],
    // A branch that nobody changed has the same checkpoint again.
    ["has gone from the branch and back to it", () => [switched("f-1"), switched(ALT)]],
  ])("are no longer named by either once another window %s", async (_what, elsewhere) => {
    await press(t("branch.activate"));
    expect(panelSays("branch-files-gone")).toBe(deleted("a.csv", "b.csv"));
    lost = [];
    elsewhere();
    await settle();
    expect([shown(), panelSays("branch-files-gone")]).toEqual(["", ""]);
  });

  // Nobody tells this window again. The page stayed on the branch that was open before.
  describe("while this window had no connection", () => {
    const sent: unknown[] = [];
    const lostWhile = async (elsewhere: () => void) => {
      resetWsHandlers();
      elsewhere();
      registerBuiltinHandlers();
      installTimeline();
      reads = 0;
      ws.value = { readyState: 1, send: (text: string) => void sent.push(JSON.parse(text)) };
      sent.length = 0;
      _seqSeen.value["f-1"] = 7;
      await followBranch();
    };
    const both = () => [shown(), panelSays("branch-files-gone")];

    it.each([
      ["was switched", () => void switched("f-1")],
      ["was reverted", () => void reverted()],
      ["was reverted, and a Cell has run there since", () => (reverted(), ran())],
    ])("the branch %s: they are named no longer, and the session is read again", async (_what, elsewhere) => {
      await press(t("branch.activate"));
      expect(both()[1]).toBe(deleted("a.csv", "b.csv"));
      await lostWhile(elsewhere);
      handleIncomingMessage(JSON.stringify({ type: "cell_output", root_frame_id: "f-1", seq: 8 })); // was still on its way
      await settle();
      expect(both()).toEqual(["", ""]);
      expect(reads).toBe(1);
      // What was shown of a turn that runs there is gone as well: it is asked for from its start.
      expect(sent).toEqual([expect.objectContaining({ type: "view_session", root_frame_id: "f-1", since_seq: 0 })]);
    });

    it("and another session is open before the page knows of it: what is said there stays", async () => {
      answers["/frames/f-1/branches?outline=1"] = async () => {
        const there = ok(projection());
        await openTimeline("f-2");
        lost = [];
        await press(t("branch.activate"));
        return there;
      };
      await lostWhile(() => void reverted());
      await settle();
      expect(shown()).toBe(branchT("branch.switched", "Fit"));
    });

    it("and this window has just switched the branch itself: what it says of that stays", async () => {
      let read = (_answer: Answer): void => undefined;
      answers["/frames/f-1/branches?outline=1"] = async () => {
        delete answers["/frames/f-1/branches?outline=1"];
        answers["/feedback"] = () => new Promise((resolve) => { read = resolve; });
        await press(t("branch.activate")); // and the session is still being read again
        return ok(projection());
      };
      await lostWhile(() => {});
      read(ok({}));
      await settle();
      expect(both()).toEqual([branchT("branch.switched", "Fit") + " " + deleted("a.csv", "b.csv"), deleted("a.csv", "b.csv")]);
    });

    it.each([
      ["nobody did anything", () => {}],
      ["a Cell has run there", ran],
      ["the server cannot say", () => { answers["/branches?outline=1"] = () => ({ status: 500, body: {} }); }],
    ])("%s: all stays as it was", async (_what, elsewhere) => {
      await revert();
      const was = both();
      expect(was).toEqual([deleted("a.csv", "b.csv"), deleted("a.csv", "b.csv")]);
      await lostWhile(elsewhere);
      await settle();
      expect(both()).toEqual(was);
      expect([reads, sent]).toEqual([0, []]);
    });
  });

  it("are not named by either when another window was faster than the answer", async () => {
    answers["/branches/revert"] = () => {
      const own = reverted();
      lost = [];
      reverted();
      return own;
    };
    await revert();
    expect([shown(), panelSays("branch-files-gone")]).toEqual(["", ""]);
  });

  it("are not named again when they were back and are deleted once more", async () => {
    await press(t("branch.activate"));
    files = ["a.csv", "b.csv"];
    await loadArtifacts("f-1");
    files = [];
    await loadArtifacts("f-1");
    await settle();
    expect([shown(), panelSays("branch-files-gone")]).toEqual([branchT("branch.switched", "Fit"), ""]);
  });

  it("are no longer named by either after a visit to another session, where nothing is told of this one", async () => {
    await press(t("branch.activate"));
    await openTimeline("f-2");
    await openTimeline("f-1");
    expect([shown(), panelSays("branch-files-gone")]).toEqual(["", ""]);
  });
});

// The plans, annotations and memories stay as they are then. That is no matter of the kernel.
describe("what an older checkpoint has no copy of", () => {
  const stays = () => branchT("branch.stateGap");
  const to = () => branchT("branch.switched", "Fit");
  const both = () => [shown(), panelSays("branch-state-gap")];
  beforeEach(() => {
    kept = false;
  });

  it("is said of a switch, by the line and the panel, and no variable is said to be gone", async () => {
    await press(t("branch.activate"));
    expect(both()).toEqual([to() + " " + stays(), stays()]);
    expect(announced(panel().querySelector(".branch-state-gap"))).toBe(false); // the line is
    expect(panelSays("branch-kernel-gap")).toBe("");
    expect(button(branchT("branch.restoreKernel"))).toBeUndefined();
  });

  it("is said beside the variables that did not come back either", async () => {
    answers["/activate"] = () => switched(ALT, "partial", { issues: [{ type: "missing_symbols", names: ["df"] }] });
    await press(t("branch.activate"));
    expect(both()).toEqual([branchT("branch.switchedGap", "Fit", "df") + " " + stays(), stays()]);
    expect(panelSays("branch-kernel-gap")).toContain(branchT("branch.kernelGap", "df"));
  });

  it.each([
    ["not of its undo, which goes back to a newer one", true, () => [t("branch.undone"), ""]],
    ["of its undo too, when that goes back to such a one", false, () => [t("branch.undone") + ". " + stays(), stays()]],
  ])("is said of a revert, and %s", async (_what, newer, says) => {
    await revert();
    expect(both()).toEqual([stays(), stays()]);
    kept = newer;
    await press(t("branch.undo"));
    expect(both()).toEqual(says());
  });

  it("is not said when another window was faster than the answer", async () => {
    answers["/branches/revert"] = () => {
      const own = reverted();
      reverted();
      return own;
    };
    await revert();
    expect(both()).toEqual(["", ""]);
  });

  it("goes from both at once when another window opens a branch, not with the re-read", async () => {
    await press(t("branch.activate"));
    reads = 0;
    switched("f-1");
    await vi.advanceTimersByTimeAsync(20); // the next frame
    expect([...both(), reads]).toEqual(["", "", 0]);
  });

  it("is still so when the deleted files are back, which are another matter", async () => {
    lost = ["a.csv"];
    await press(t("branch.activate"));
    expect(both()).toEqual([[to(), stays(), deleted("a.csv")].join(" "), stays()]);
    files = ["a.csv"];
    await loadArtifacts("f-1");
    await settle();
    expect(both()).toEqual([to() + " " + stays(), stays()]);
    expect(panelSays("branch-files-gone")).toBe("");
  });

  it.each([
    ["another window has gone from the branch and back to it", async () => void [switched("f-1"), switched(ALT)]],
    ["another session was open", async () => (await openTimeline("f-2"), await openTimeline("f-1"))],
  ])("is said no longer once %s", async (_what, elsewhere) => {
    await press(t("branch.activate"));
    await elsewhere();
    await settle();
    expect(both()).toEqual(["", ""]);
  });

  // Reviews are not named: those that are shown are always the open branch's.
  it("follows the language", async () => {
    await press(t("branch.activate"));
    expect(stays()).toMatch(/^Plans, annotations and memories stay as they were/);
    await setLang("zh");
    await settle();
    expect(both()).toEqual([to() + stays(), stays()]);
    expect(stays()).toMatch(/^计划、标注和记忆保持原样/);
  });
});

describe("the words follow the language as a whole", () => {
  it("in the line and in the panel, after a refusal", async () => {
    answers["/activate"] = () => ({ status: 409, body: { error: "changed", code: "branch_changed" } });
    await press(t("branch.activate"));
    await setLang("zh");
    await settle();
    const says = t("branch.actionFailed", actionErrorText({ code: "branch_changed" }));
    expect(says).toMatch(/^分支操作失败：.*另一个分支/);
    expect([shown(), panelSays("timeline-error")]).toEqual([line.errorPrefix("zh") + says, says]);
  });

  it("in why an export was refused, which goes by itself in either", async () => {
    answers["/session/export"] = () => ({ status: 409, body: { error: "changed", code: "branch_changed" } });
    await exportSessionPackage("f-1", "Assay");
    await setLang("zh");
    await settle();
    const says = coreT("toast.exportFailed", actionErrorText({ code: "branch_changed" }));
    expect(says).toMatch(/^导出失败：.*另一个分支/);
    expect(shown()).toBe(line.errorPrefix("zh") + says);
    await vi.advanceTimersByTimeAsync(8000);
    expect(shown()).toBe("");
  });

  it("in why the kernel was not restored", async () => {
    answers["/activate"] = () => switched(ALT, "partial", { issues: [{ type: "missing_symbols", names: ["df"] }] });
    await press(t("branch.activate"));
    answers["/recovery/actions/restore"] = () => cancelled;
    await press(branchT("branch.restoreKernel"));
    await setLang("zh");
    await settle();
    const says = branchT("branch.restoreFailed", why());
    expect(says).not.toMatch(/[A-Za-z]{3}/);
    expect([shown(), panelSays("branch-kernel-gap")]).toEqual([line.errorPrefix("zh") + says, says + branchT("branch.restoreKernel")]);
  });

  it("and in the name of the main line", async () => {
    await press(t("branch.activate"));
    await press(t("branch.activate"));
    expect(shown()).toBe(branchT("branch.switched", branchT("branch.main")));
    await setLang("zh");
    await settle();
    expect(shown()).toBe(branchT("branch.switched", branchT("branch.main")));
  });
});

describe("a sentence that the line and the panel both show", () => {
  it("is announced once: by the line", async () => {
    lost = ["a.csv"];
    await press(t("branch.activate"));
    expect(announced(status())).toBe(true);
    expect(panelSays("branch-files-gone")).toBe(deleted("a.csv"));
    expect(announced(panel().querySelector(".branch-files-gone"))).toBe(false);

    answers["/activate"] = () => cancelled;
    await press(t("branch.activate"));
    expect(shown()).toContain(why());
    expect(panelSays("timeline-error")).toContain(why());
    expect(announced(panel().querySelector(".timeline-error"))).toBe(false);
  });

  it("and so is what a switch left the kernel without", async () => {
    answers["/activate"] = () => switched(ALT, "partial", { issues: [{ type: "missing_symbols", names: ["df"] }, { type: "non_replayable", files: ["in.csv"] }] });
    await press(t("branch.activate"));
    expect(shown()).toBe(branchT("branch.switchedGap", "Fit", "df"));
    const [gap, changed] = panel().querySelector(".branch-kernel-gap")!.querySelectorAll("span");
    expect(gap!.textContent).toBe(branchT("branch.kernelGap", "df"));
    expect(announced(gap!)).toBe(false);
    // Only the panel says this one, so there it is announced.
    expect(changed!.textContent).toBe(branchT("branch.kernelGapChanged", "in.csv"));
    expect(announced(changed!)).toBe(true);
  });
});

describe("while the kernel is restored after a switch", () => {
  it("the panel says so, and the button is off", async () => {
    answers["/activate"] = () => switched(ALT, "partial", { issues: [{ type: "missing_symbols", names: ["df"] }] });
    await press(t("branch.activate"));
    let answer: (value: Answer) => void = () => {};
    answers["/recovery/actions/restore"] = () => new Promise((resolve) => (answer = resolve));
    await press(branchT("branch.restoreKernel"));
    expect(!!button(branchT("branch.restoreKernel"))).toBe(false);
    expect(button(branchT("branch.restoring"))?.disabled).toBe(true);
    expect(shown()).toBe(""); // not what the switch said
    answer({ status: 409, body: { ok: false, status: "partial", results: [{ issues: [{ type: "missing_symbols", names: ["model"] }] }] } });
    await settle();
    expect(button(branchT("branch.restoreKernel"))?.disabled).toBe(false);
    expect(panelSays("branch-kernel-gap")).toContain(branchT("branch.kernelGap", "model"));
    // The line says what came of it, as long as this branch is where it was.
    expect(shown()).toBe(branchT("branch.kernelGap", "model"));
    reverted();
    expect(shown()).toBe("");
  });
});

describe("a branch from a question that could not be opened", () => {
  const forkButton = () => doc.querySelector("#messages .msg-fork-btn")!;
  const notOpened = () => historyT("history.forkMessage.notOpened", "Fit", why());
  beforeEach(() => {
    answers["/activate"] = () => cancelled;
  });

  it("is told once, on the line", async () => {
    click(forkButton());
    await settle();
    expect(shown()).toBe(line.errorPrefix() + notOpened());
    expect(dialogs.notices).toEqual([]);
    expect(panelSays("timeline-error")).toBe(t("branch.actionFailed", why()));
  });

  it("is told in one notice where the line is out of sight, and nothing goes on spinning", async () => {
    narrow = true; // the sidebar is open
    click(forkButton());
    await settle();
    expect(dialogs.notices).toEqual([notOpened()]);
    expect(shown()).toBe("");
    expect(forkButton().textContent).toBe(historyT("history.forkMessage.label"));
  });

  it("is told in one language after a change of it", async () => {
    click(forkButton());
    await settle();
    await setLang("zh");
    await settle();
    expect(notOpened()).toMatch(/^无法切换到刚从此问题创建的分支.*这次操作/);
    expect(shown()).toBe(line.errorPrefix("zh") + notOpened());
  });
});
