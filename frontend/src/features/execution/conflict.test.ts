import { effect } from "@preact/signals";
import { afterEach, describe, expect, it, vi } from "vitest";
// VIEW-2: the switch's confirm is the workbench's own dialog; a test answers it.
const dialogMock = vi.hoisted(() => ({ asked: [] as string[], answer: true }));
vi.mock("../chrome/dialog", () => ({
  askConfirm: async (text: string) => {
    dialogMock.asked.push(text);
    return dialogMock.answer;
  },
  askText: async () => null,
  showNotice: async () => undefined,
}));
import { LANG, setLang } from "../../i18n/runtime";
import { currentId } from "../../stores/session";
import { branchState, workbenchErrors } from "../../stores/timeline";
import { queueRefusalText } from "../chrome/queue-refusal";
import { historyT } from "../messages/copy";
import { actionErrorText, timelineT } from "../timeline/copy";
import { setExecutionFetch } from "./api";
import {
  applyForkPresentation,
  branchDisplayName,
  changedFilesText,
  checkpointLabel,
  deletedFilesText,
  forkFromCell,
  forkFromCheckpoint,
  forkFromMessage,
  kernelGapText,
  kernelOutcome,
  missingNames,
  postRecoveryAction,
  questionBranchName,
  recoveryActionWords,
  restoreBranchKernel,
  setMessageForkRefresh,
  stateGapText,
  switchedText,
} from "./branch";
import { branchT } from "./copy";
import {
  FORK_NO_CHECKPOINT_MESSAGE,
  forkErrorDisplay,
  forkOnce,
  httpStatusOf,
  isForkNoCheckpoint,
  presentForkError,
  shouldRetryFork,
} from "./conflict";

function conflict409(message = FORK_NO_CHECKPOINT_MESSAGE): {
  status: number;
  code: string;
  message: string;
  error: string;
} {
  return { status: 409, code: "conflict", message, error: message };
}

/** Why the last branch action failed, as the branch panel would say it now. */
const panelReason = () => (workbenchErrors.value.branchAction as () => string)();

describe("fork 409 presentation (CursorCheckpointUnavailable)", () => {
  it("presents the server sentence for fork-without-checkpoint and never retries", () => {
    const presented = presentForkError(conflict409());
    expect(presented.kind).toBe("conflict");
    expect(presented.noCheckpoint).toBe(true);
    expect(presented.httpStatus).toBe(409);
    expect(presented.code).toBe("conflict");
    expect(presented.retry).toBe(false);
    expect(presented.masked).toBe(false);
    expect(shouldRetryFork(presented)).toBe(false);
    expect(forkErrorDisplay(presented)).toBe(FORK_NO_CHECKPOINT_MESSAGE);
    expect(forkErrorDisplay(presented)).not.toMatch(/try again/i);
    expect(forkErrorDisplay(presented)).not.toBe("");
  });

  it("recognises the 409 from notebookFetch, which only keeps the message", () => {
    const presented = presentForkError(new Error(FORK_NO_CHECKPOINT_MESSAGE));
    expect(presented.kind).toBe("conflict");
    expect(presented.noCheckpoint).toBe(true);
    expect(presented.retry).toBe(false);
    expect(forkErrorDisplay(presented)).toContain("no exact cursor checkpoint");
    expect(isForkNoCheckpoint(new Error(FORK_NO_CHECKPOINT_MESSAGE))).toBe(true);
  });

  it("does not treat a recovery domain status string as HTTP 409", () => {
    expect(httpStatusOf({ status: "failed", message: "partial restore" })).toBeNull();
    const presented = presentForkError({ status: "failed", message: "partial restore" });
    expect(presented.kind).toBe("error");
    expect(presented.noCheckpoint).toBe(false);
    expect(presented.retry).toBe(false);
  });

  it("other HTTP 409s are still conflicts: no retry, message not rewritten", () => {
    const presented = presentForkError({
      status: 409,
      code: "conflict",
      message: "session deletion is already in progress",
      error: "session deletion is already in progress",
    });
    expect(presented.kind).toBe("conflict");
    expect(presented.noCheckpoint).toBe(false);
    expect(presented.retry).toBe(false);
    expect(forkErrorDisplay(presented)).toBe("session deletion is already in progress");
  });

  it("forkOnce invokes the POST exactly once on 409", async () => {
    const post = vi.fn(async () => {
      throw conflict409();
    });
    const attempt = await forkOnce(post);
    expect(post).toHaveBeenCalledTimes(1);
    expect(attempt.ok).toBe(false);
    if (attempt.ok) throw new Error("expected failure");
    expect(attempt.attempts).toBe(1);
    expect(attempt.presentation.noCheckpoint).toBe(true);
    expect(attempt.presentation.retry).toBe(false);
    expect(shouldRetryFork(attempt.presentation)).toBe(false);
  });

  it("forkOnce does not retry a non-409 either", async () => {
    const post = vi.fn(async () => {
      throw { status: 404, message: "session not found", error: "session not found" };
    });
    const attempt = await forkOnce(post);
    expect(post).toHaveBeenCalledTimes(1);
    expect(attempt.ok).toBe(false);
    if (attempt.ok) throw new Error("expected failure");
    expect(attempt.presentation.kind).toBe("error");
    expect(attempt.presentation.retry).toBe(false);
  });

  it("does not map a 409 into a successful fork", async () => {
    const attempt = await forkOnce(async () => {
      throw conflict409();
    });
    expect(attempt.ok).toBe(false);
    expect("result" in attempt).toBe(false);
  });

  it("keeps a successful POST as ok without inventing a conflict", async () => {
    const attempt = await forkOnce(async () => ({ branch_id: "b1" }));
    expect(attempt).toEqual({ ok: true, result: { branch_id: "b1" }, attempts: 1 });
  });
});

describe("forkFromMessage", () => {
  const hints: string[] = [];

  afterEach(() => {
    hints.length = 0;
    vi.unstubAllGlobals();
    setExecutionFetch(null);
    setMessageForkRefresh(null);
    currentId.value = null;
    workbenchErrors.value = Object.create(null);
  });

  function jsonResponse(body: unknown, status: number): Response {
    return new Response(JSON.stringify(body), { status });
  }

  it("posts exactly {from_message_id} once, then refreshes and names the branch", async () => {
    currentId.value = "frame/1";
    const refresh = vi.fn();
    setMessageForkRefresh(refresh);
    const posts: Array<{ url: string; body: unknown }> = [];
    vi.stubGlobal("hintThroughReread", (say: () => string) => {
      hints.push(say());
    });
    setExecutionFetch(async (url, init) => {
      posts.push({ url: String(url), body: JSON.parse(String(init?.body || "{}")) });
      return jsonResponse({ branch_id: "br-1", name: "from question" }, 200);
    });
    const result = await forkFromMessage("frame/1", "msg-9");
    expect(posts).toEqual([{
      url: "/api/v1/frames/frame%2F1/branches/fork",
      body: { from_message_id: "msg-9" },
    }]);
    expect(result).toEqual({ ok: true, branch_id: "br-1", name: "from question" });
    expect(hints).toEqual([historyT("history.forkMessage.created", "from question")]);
    expect(refresh).toHaveBeenCalledTimes(1);
  });

  it("presents a 409 once and does not fork again or fall back to another source", async () => {
    currentId.value = "frame-1";
    const refresh = vi.fn();
    setMessageForkRefresh(refresh);
    const posts: unknown[] = [];
    setExecutionFetch(async (_url, init) => {
      posts.push(JSON.parse(String(init?.body || "{}")));
      return jsonResponse({ error: FORK_NO_CHECKPOINT_MESSAGE, code: "conflict" }, 409);
    });
    const result = await forkFromMessage("frame-1", "msg-9");
    expect(posts).toEqual([{ from_message_id: "msg-9" }]);
    expect(result).toMatchObject({
      ok: false,
      presentation: {
        kind: "conflict",
        noCheckpoint: true,
        httpStatus: 409,
        retry: false,
        message: FORK_NO_CHECKPOINT_MESSAGE,
      },
    });
    expect(panelReason()).toBe(FORK_NO_CHECKPOINT_MESSAGE);
    expect(refresh).not.toHaveBeenCalled();
  });

  it("uses the history fallback when the failure has no sentence", async () => {
    currentId.value = "frame-1";
    setExecutionFetch(async () => {
      throw new Error("");
    });
    const result = await forkFromMessage("frame-1", "msg-9");
    expect(result).toMatchObject({
      ok: false,
      presentation: { message: historyT("history.forkMessage.failed"), retry: false },
    });
    expect(panelReason()).toBe(historyT("history.forkMessage.failed"));
  });

  it("a second call while the first is in flight does not post", async () => {
    currentId.value = "frame-1";
    const refresh = vi.fn();
    setMessageForkRefresh(refresh);
    const posts: unknown[] = [];
    let release: (response: Response) => void = () => undefined;
    setExecutionFetch((_url, init) => {
      posts.push(JSON.parse(String(init?.body || "{}")));
      return new Promise<Response>((resolve) => {
        release = resolve;
      });
    });
    const first = forkFromMessage("frame-1", "msg-9");
    const second = forkFromMessage("frame-1", "msg-9");
    expect(posts).toEqual([{ from_message_id: "msg-9" }]);
    expect(await second).toBeNull();
    release(jsonResponse({ branch_id: "br-2" }, 200));
    expect(await first).toMatchObject({ ok: true, branch_id: "br-2", name: "br-2" });
    expect(posts).toHaveLength(1);
    expect(refresh).toHaveBeenCalledTimes(1);
  });

  it("returns the created branch but does not hint or refresh after the user leaves", async () => {
    currentId.value = "frame-1";
    const refresh = vi.fn();
    setMessageForkRefresh(refresh);
    const held = { recoveryAction: "keep" };
    workbenchErrors.value = held;
    vi.stubGlobal("hintThroughReread", (say: () => string) => {
      hints.push(say());
    });
    let release: (response: Response) => void = () => undefined;
    setExecutionFetch(() => new Promise<Response>((resolve) => {
      release = resolve;
    }));
    const pending = forkFromMessage("frame-1", "msg-9");
    currentId.value = "frame-2";
    release(jsonResponse({ branch_id: "br-1", name: "from question" }, 200));
    await expect(pending).resolves.toEqual({ ok: true, branch_id: "br-1", name: "from question" });
    expect(hints).toEqual([]);
    expect(refresh).not.toHaveBeenCalled();
    expect(workbenchErrors.value).toBe(held);
    setExecutionFetch(async () => jsonResponse({ branch_id: "br-3", name: "again" }, 200));
    currentId.value = "frame-1";
    await expect(forkFromMessage("frame-1", "msg-9")).resolves.toMatchObject({
      ok: true,
      branch_id: "br-3",
    });
  });

  it("returns a 409 but does not present it after the user leaves", async () => {
    currentId.value = "frame-1";
    const refresh = vi.fn();
    setMessageForkRefresh(refresh);
    const held = { recoveryAction: "keep" };
    workbenchErrors.value = held;
    vi.stubGlobal("hintThroughReread", (say: () => string) => {
      hints.push(say());
    });
    let release: (response: Response) => void = () => undefined;
    setExecutionFetch(() => new Promise<Response>((resolve) => {
      release = resolve;
    }));
    const pending = forkFromMessage("frame-1", "msg-9");
    currentId.value = "other";
    release(jsonResponse({ error: FORK_NO_CHECKPOINT_MESSAGE, code: "conflict" }, 409));
    await expect(pending).resolves.toMatchObject({
      ok: false,
      presentation: { noCheckpoint: true, message: FORK_NO_CHECKPOINT_MESSAGE },
    });
    expect(hints).toEqual([]);
    expect(refresh).not.toHaveBeenCalled();
    expect(workbenchErrors.value).toBe(held);
    currentId.value = "frame-1";
    setExecutionFetch(async () => jsonResponse({ branch_id: "br-4" }, 200));
    await expect(forkFromMessage("frame-1", "msg-9")).resolves.toMatchObject({ ok: true });
  });

  it("still returns the created branch when the injected refresh throws", async () => {
    currentId.value = "frame-1";
    let calls = 0;
    setMessageForkRefresh(() => {
      calls += 1;
      throw new Error("refresh down");
    });
    vi.stubGlobal("hintThroughReread", (say: () => string) => {
      hints.push(say());
    });
    setExecutionFetch(async () => jsonResponse({ branch_id: "br-5", name: "kept" }, 200));
    await expect(forkFromMessage("frame-1", "msg-9")).resolves.toEqual({
      ok: true,
      branch_id: "br-5",
      name: "kept",
    });
    expect(calls).toBe(1);
    expect(hints).toEqual([historyT("history.forkMessage.created", "kept")]);
  });
});

// VIEW-2 (owner decision 35): "Branch from this question" only added a
// branch named with the whole question; the view stayed on the main line,
// switching took a sidebar click and a confirm, and the composer was empty.
describe("forking from a question opens the branch", () => {
  const QUESTION = "RNA-seq 质控与差异表达分析：样本表在 sample_sheet.tsv，计数表在 counts.csv";
  const hints: string[] = [];
  let composer: { value: string; events: string[]; focused: number; dispatchEvent: (e: Event) => boolean; focus: () => void };

  function setup(activated: boolean | Promise<boolean> = true) {
    currentId.value = "frame-1";
    branchState.value = { capabilities: { activate: true, fork_from_message: true } };
    dialogMock.asked.length = 0;
    dialogMock.answer = true;
    composer = {
      value: "",
      events: [],
      focused: 0,
      dispatchEvent(event: Event) {
        this.events.push(event.type);
        return true;
      },
      focus() {
        this.focused += 1;
      },
    };
    vi.stubGlobal("document", { getElementById: (id: string) => (id === "composer" ? composer : null) });
    vi.stubGlobal("hintThroughReread", (say: () => string) => {
      hints.push(say());
    });
    const activate = vi.fn(async (_branch: string, _options: { refused: (why: () => string) => void }) => activated);
    vi.stubGlobal("activateSessionBranch", activate);
    const posts: unknown[] = [];
    setExecutionFetch(async (_url, init) => {
      posts.push(JSON.parse(String(init?.body || "{}")));
      return new Response(JSON.stringify({ branch_id: "br-q", name: questionBranchName(QUESTION) }), { status: 200 });
    });
    return { activate, posts };
  }

  afterEach(() => {
    hints.length = 0;
    vi.unstubAllGlobals();
    setExecutionFetch(null);
    setMessageForkRefresh(null);
    currentId.value = null;
    branchState.value = null;
    workbenchErrors.value = Object.create(null);
  });

  it("names the branch with the question's first 20 characters", () => {
    expect(questionBranchName(QUESTION)).toBe("RNA-seq 质控与差异表达分析：样本…");
    expect(Array.from(questionBranchName(QUESTION)).length).toBe(21);
    expect(questionBranchName("  short\n question ")).toBe("short question");
  });

  it("asks the switch's confirm first, then creates, switches to it and prefills the question", async () => {
    const { activate, posts } = setup();
    const creating = vi.fn();
    const result = await forkFromMessage("frame-1", "msg-9", { question: QUESTION, onCreating: creating });
    const name = questionBranchName(QUESTION);
    expect(dialogMock.asked).toEqual([branchT("branch.activateConfirm", name)]);
    expect(creating).toHaveBeenCalledTimes(1);
    // VIEW-2b: the question is asked again from the composer, so the branch
    // must end just before it, not already hold it.
    expect(posts).toEqual([{ from_message_id: "msg-9", name, before_source: true }]);
    expect(activate).toHaveBeenCalledWith("br-q", { confirmed: true, name, refused: expect.any(Function) });
    expect(result).toEqual({ ok: true, branch_id: "br-q", name, activated: true });
    expect(composer.value).toBe(QUESTION);
    expect(composer.events).toEqual(["input"]);
    expect(composer.focused).toBe(1);
    // The switch says so itself; no "created a branch" line on top of it.
    expect(hints).toEqual([]);
  });

  it("a cancel in the confirm creates nothing", async () => {
    const { activate, posts } = setup();
    dialogMock.answer = false;
    const creating = vi.fn();
    const result = await forkFromMessage("frame-1", "msg-9", { question: QUESTION, onCreating: creating });
    expect(result).toBeNull();
    expect(dialogMock.asked).toHaveLength(1);
    expect(creating).not.toHaveBeenCalled();
    expect(posts).toEqual([]);
    expect(activate).not.toHaveBeenCalled();
    expect(composer.value).toBe("");
    // And the next click asks again.
    dialogMock.answer = true;
    await forkFromMessage("frame-1", "msg-9", { question: QUESTION });
    expect(posts).toHaveLength(1);
  });

  it("keeps a draft already in the composer, after the question", async () => {
    setup();
    composer.value = "half-typed note";
    await forkFromMessage("frame-1", "msg-9", { question: QUESTION });
    expect(composer.value).toBe(QUESTION + "\n\nhalf-typed note");
  });

  it("a refused switch leaves the created branch and says it exists", async () => {
    const { activate, posts } = setup(false);
    const result = await forkFromMessage("frame-1", "msg-9", { question: QUESTION });
    expect(posts).toHaveLength(1);
    expect(activate).toHaveBeenCalledTimes(1);
    expect(result).toEqual({ ok: true, branch_id: "br-q", name: questionBranchName(QUESTION) });
    expect(hints).toEqual([historyT("history.forkMessage.created", questionBranchName(QUESTION))]);
    expect(composer.value).toBe("");
  });

  it("says why the switch to the created branch was refused, instead of only that it exists", async () => {
    const { activate } = setup(false);
    vi.stubGlobal("hintRefusal", (say: () => string) => hints.push("refused: " + say()));
    // Left there by an earlier action: not the reason for this one.
    workbenchErrors.value = { branchAction: () => "an older refusal" };
    await forkFromMessage("frame-1", "msg-9", { question: QUESTION });
    const name = questionBranchName(QUESTION);
    expect(hints.splice(0)).toEqual([historyT("history.forkMessage.created", name)]);

    // `activateSessionBranch` hands its reason over instead of saying it as well.
    activate.mockImplementation(async (_branch, options) => {
      options.refused(() => "a turn is running");
      return false;
    });
    await forkFromMessage("frame-1", "msg-9", { question: QUESTION });
    expect(hints).toEqual(["refused: " + historyT("history.forkMessage.notOpened", name, "a turn is running")]);
  });

  it("where the session cannot switch branches, creates the branch without asking", async () => {
    const { activate, posts } = setup();
    branchState.value = { capabilities: { activate: false, fork_from_message: true } };
    const result = await forkFromMessage("frame-1", "msg-9", { question: QUESTION });
    expect(dialogMock.asked).toEqual([]);
    // Nothing is put back in the composer here, so the branch keeps the question.
    expect(posts).toEqual([{ from_message_id: "msg-9", name: questionBranchName(QUESTION) }]);
    expect(activate).not.toHaveBeenCalled();
    expect(result).toMatchObject({ ok: true, branch_id: "br-q" });
    expect(composer.value).toBe("");
  });

  it("a fork that fails is not switched to", async () => {
    const { activate } = setup();
    setExecutionFetch(async () =>
      new Response(JSON.stringify({ error: FORK_NO_CHECKPOINT_MESSAGE, code: "conflict" }), { status: 409 }),
    );
    const result = await forkFromMessage("frame-1", "msg-9", { question: QUESTION });
    expect(result).toMatchObject({ ok: false, presentation: { noCheckpoint: true } });
    expect(activate).not.toHaveBeenCalled();
    expect(composer.value).toBe("");
  });
});

describe("applyForkPresentation", () => {
  it("publishes a new workbenchErrors object, so a subscriber sees the banner", () => {
    workbenchErrors.value = { recoveryAction: "earlier" };
    const seen: Array<Record<string, unknown>> = [];
    const stop = effect(() => {
      seen.push(workbenchErrors.value);
    });
    applyForkPresentation(presentForkError(conflict409()));
    stop();
    expect(seen).toHaveLength(2);
    expect(seen[1]).toEqual({ recoveryAction: "earlier", branchAction: expect.any(Function) });
    expect(panelReason()).toBe(FORK_NO_CHECKPOINT_MESSAGE);
  });
});

// M-73: what a branch switch or a Restore left the kernel with, read from the
// server's report rather than shown as "error: … inspect Recovery".
describe("kernel outcome after a branch switch", () => {
  afterEach(() => {
    setExecutionFetch(null);
  });

  it("names the variables an activation did not bring back", () => {
    const outcome = kernelOutcome({
      status: "partial",
      dimensions: { namespace: { issues: [{ type: "non_replayable" }, { type: "missing_symbols", names: ["df", "fit"] }] } },
      recovery: { results: [{ issues: [{ type: "missing_symbols", names: ["fit", "cox"] }] }] },
    });
    expect(outcome).toEqual({ status: "partial", missing: ["df", "fit", "cox"], message: "" });
    expect(switchedText("Q2", outcome)).toBe(branchT("branch.switchedGap", "Q2", missingNames(outcome)));
    expect(switchedText("Q2", kernelOutcome({ status: "active" }))).toBe(branchT("branch.switched", "Q2"));
    expect(branchDisplayName({ branch_id: "br-0123456789abcdef" })).toBe("br-01234…");
    expect(branchDisplayName({ branch_id: "br-1", name: "Q2" })).toBe("Q2");
  });

  it("names the file that a cell had read and that was changed since", () => {
    const outcome = kernelOutcome({
      status: "partial",
      dimensions: {
        namespace: {
          issues: [
            { type: "non_replayable", files: ["a.csv", "b.csv"] },
            { type: "non_replayable", files: ["a.csv"] },
            { type: "missing_symbols", names: ["total"] },
          ],
        },
      },
    });
    expect(outcome).toEqual({ status: "partial", missing: ["total"], message: "", changedFiles: ["a.csv", "b.csv"] });
    expect(changedFilesText(outcome)).toBe(branchT("branch.kernelGapChanged", "a.csv, b.csv"));
    expect(changedFilesText(kernelOutcome({ status: "active" }))).toBe("");
  });

  const NO_COPY = "legacy_checkpoint_without_domain_state_snapshot";
  /** As the server answers: what came of the variables, and of the plans and memories. */
  const switchedTo = (kernel: string, kept: boolean) => {
    const item = { applied: kept, reason: kept ? null : NO_COPY };
    return {
      status: kernel === "active" && !kept ? "partial" : kernel,
      dimensions: {
        plans: item,
        memories: item,
        namespace: { applied: kernel === "active", status: kernel, issues: [] },
      },
    };
  };

  it.each([
    ["everything came back", "active", true, "branch.switched", ""],
    ["an older checkpoint has no copy of the plans and memories", "active", false, "branch.switched", "branch.stateGap"],
    ["variables are missing", "partial", true, "branch.switchedGapAll", ""],
    ["both", "failed", false, "branch.switchedGapAll", "branch.stateGap"],
  ])("speaks of variables only when they did not come back: %s", (_what, kernel, kept, says, gap) => {
    const answer = switchedTo(kernel, kept);
    expect(switchedText("Q2", kernelOutcome(answer))).toBe(branchT(says, "Q2"));
    expect(stateGapText(answer)).toBe(gap && branchT(gap));
  });

  it("reads the same from a revert, and says nothing where a server does not", () => {
    const session_state = { partial: true, reason: NO_COPY, plans: { applied: false }, memory: { applied: false } };
    expect(stateGapText({ ok: true, projection: { session_state } })).toBe(branchT("branch.stateGap"));
    expect(stateGapText({ ok: true, projection: { session_state: { partial: false, plans: { applied: true } } } })).toBe("");
    expect(stateGapText({ ok: true, status: "active", already_active: true })).toBe("");
    expect(stateGapText(undefined)).toBe("");
    // The server before this one said so of plans that were restored.
    const plans = { applied: false, reason: "checkpoint stores plan identities only; plan bodies are not versioned" };
    expect(stateGapText({ status: "partial", dimensions: { plans, namespace: { status: "active" } } })).toBe("");
  });

  it("names the files that were deleted since the branch was left, or says how many", () => {
    const answer = (artifacts: unknown) => deletedFilesText({ status: "active", dimensions: { artifacts } }, 8);
    expect(answer({ missing: ["mine.txt", "plots/fit.png"], missing_count: 2 })).toBe(
      branchT("branch.deletedFiles", "mine.txt, plots/fit.png"),
    );
    // A checkpoint of an older version does not tell the names.
    expect(answer({ missing: [], missing_count: 3 })).toBe(branchT("branch.deletedFilesCount", 3));
    expect(answer({ missing: [], missing_count: 0 })).toBe("");
    // A daemon that does not know the field.
    expect(answer({ applied: true, version_count: 4 })).toBe("");
    expect(deletedFilesText(undefined, 8)).toBe("");
  });

  it("says how many files were deleted when a sentence does not name them all", async () => {
    const many = Array.from({ length: 30 }, (_, index) => `f${index}.txt`);
    const answer = (missing: string[], most: number) =>
      deletedFilesText({ dimensions: { artifacts: { missing, missing_count: missing.length } } }, most);
    const before = LANG;
    try {
      await setLang("en");
      expect(answer(many, 3)).toBe(
        "30 artifacts were deleted, so this branch no longer lists them: f0.txt, f1.txt, f2.txt and 27 more.",
      );
      expect(answer(many, 8)).toContain("f7.txt and 22 more.");
      // As many as fit are simply named.
      expect(answer(many.slice(0, 3), 3)).toBe(branchT("branch.deletedFiles", "f0.txt, f1.txt, f2.txt"));
      await setLang("zh");
      expect(answer(many, 3)).toBe("有 30 个产物已被删除，这个分支里也不再列出：f0.txt、f1.txt、f2.txt 等。");
    } finally {
      await setLang(before);
    }
  });

  it("leaves out a deleted file that the session has again, and says nothing when it has them all", () => {
    const answer = { dimensions: { artifacts: { missing: ["again.csv", "gone.csv", "plots/again.png"], missing_count: 3 } } };
    expect(deletedFilesText(answer, 8, ["again.csv", "input.csv", "plots/again.png"])).toBe(
      branchT("branch.deletedFiles", "gone.csv"),
    );
    expect(deletedFilesText(answer, 8, ["gone.csv", "again.csv", "plots/again.png"])).toBe("");
    // A file of the same name in another folder is another file.
    expect(deletedFilesText(answer, 1, ["again.csv", "again.png"])).toBe(branchT("branch.deletedFilesMore", 2, "gone.csv", 1));
  });

  it("reads a partial Restore answered with 409 as an outcome, and a refusal as a failure", async () => {
    const posts: Array<{ url: string; body: unknown }> = [];
    let reply: Response = new Response("{}");
    setExecutionFetch(async (url, init) => {
      posts.push({ url: String(url), body: JSON.parse(String(init?.body || "{}")) });
      return reply;
    });
    reply = new Response(
      JSON.stringify({ ok: false, status: "partial", results: [{ issues: [{ type: "missing_symbols", names: ["x1"] }] }] }),
      { status: 409 },
    );
    const partial = await restoreBranchKernel("frame-1", "br-1");
    expect(posts).toEqual([
      { url: "/api/v1/frames/frame-1/recovery/actions/restore", body: { branch_id: "br-1", confirm: false } },
    ]);
    expect(partial).toEqual({ status: "partial", missing: ["x1"], message: "" });
    expect(kernelGapText(partial)).toBe(branchT("branch.kernelGap", "x1"));

    reply = new Response(JSON.stringify({ error: "recovery already running" }), { status: 409 });
    const refused = await restoreBranchKernel("frame-1", "br-1");
    expect(refused).toEqual({ status: "failed", missing: [], message: "recovery already running" });
    expect(kernelGapText(refused)).toBe(branchT("branch.restoreFailed", "recovery already running"));
  });
});

// M-64: internal recovery reasons and checkpoint ids, said in words.
describe("recovery and checkpoint words", () => {
  it("groups the server's reasons by what the reader can do", () => {
    const why = (reason: string) => recoveryActionWords({ id: "restore", enabled: false, reason });
    expect(why("checkpoint has an invalid python bootstrap manifest")).toBe(branchT("recovery.why.checkpoint"));
    expect(why("checkpoint workspace tree is missing or corrupt")).toBe(branchT("recovery.why.checkpoint"));
    expect(why("no checkpoint exists")).toBe(branchT("recovery.why.noCheckpoint"));
    expect(why("kernel is already active")).toBe(branchT("recovery.why.active"));
    expect(why("recovery already running")).toBe(branchT("recovery.why.busy"));
    expect(why("latest recovery is not partial or failed")).toBe(branchT("recovery.why.notRetryable"));
    expect(why("workspace revert must be restored or reconciled first")).toBe(branchT("recovery.why.revertFirst"));
    expect(why("something new")).toBe(branchT("recovery.why.other"));
    expect(recoveryActionWords({ id: "restart_fresh", enabled: true })).toBe(branchT("recovery.what.restart_fresh"));
  });

  it("labels a checkpoint by when and why it was taken", () => {
    const at = new Date(2026, 10, 20, 10, 32, 5).getTime();
    expect(checkpointLabel({ checkpoint_id: "cp-1", reason: "cursor_message", created_at: at })).toMatch(
      /10:32:05/,
    );
    expect(checkpointLabel({ checkpoint_id: "cp-1", reason: "cursor_message", created_at: at })).not.toContain("cp-1");
    expect(checkpointLabel({ reason: "cursor_cell", created_at: at })).toBe(
      branchT("branch.cp.cell", new Date(at).toLocaleTimeString("en-US", { hour12: false })),
    );
    expect(checkpointLabel({ reason: "before cleanup" })).toBe("before cleanup");
    // Taken by a switch, not "branch_left · …".
    for (const [reason, key] of [
      ["branch_left", "branch.cp.left"],
      ["branch_opened", "branch.cp.opened"],
      ["manual", "branch.cp.manual"],
    ] as const)
      expect(checkpointLabel({ reason, created_at: at })).toBe(
        branchT(key, new Date(at).toLocaleTimeString("en-US", { hour12: false })),
      );
    // VIEW-2b: the boundary a question branch starts from, not "cursor_message_before · …".
    expect(checkpointLabel({ reason: "cursor_message_before", created_at: at })).toBe(
      branchT("branch.cp.beforeMessage", new Date(at).toLocaleTimeString("en-US", { hour12: false })),
    );
  });
});

describe("a fork refused for want of a checkpoint says why (R1-UIA-12)", () => {
  const hints: Array<[string, unknown]> = [];
  afterEach(async () => {
    hints.length = 0;
    vi.unstubAllGlobals();
    setExecutionFetch(null);
    currentId.value = null;
    workbenchErrors.value = Object.create(null);
    await setLang("en");
  });
  function refuse(status: number, body: Record<string, unknown>): void {
    vi.stubGlobal("hintThroughReread", (say: () => string, error: boolean) => hints.push([say(), error]));
    vi.stubGlobal("hintRefusal", (say: () => string) => hints.push([say(), true]));
    vi.stubGlobal("document", { querySelectorAll: () => [], documentElement: { lang: "", setAttribute: () => {} } });
    setExecutionFetch(async () => new Response(JSON.stringify(body), { status }));
  }

  it("the 409 explains, in the UI language, with no 'failed'; the stored state keeps the server's sentence", async () => {
    // The body the daemon answers a fork from a cell with no cursor checkpoint.
    refuse(409, { error: FORK_NO_CHECKPOINT_MESSAGE, code: "conflict", status: 409, request_id: "r1" });
    await setLang("zh");
    currentId.value = "frame-1";
    await forkFromCell("frame-1", "c-7");
    expect(hints).toEqual([[branchT("branch.noCheckpoint"), false]]);
    expect(hints[0]![0]).not.toMatch(/失败|failed|cursor/);
    expect(panelReason()).toBe(FORK_NO_CHECKPOINT_MESSAGE);
    hints.length = 0;
    await setLang("en");
    await forkFromCell("frame-1", "c-7");
    expect(hints[0]![0]).toBe(branchT("branch.noCheckpoint"));
    expect(hints[0]![0]).not.toMatch(/failed|cursor/i);
  });

  it("any other refusal still says the action failed, in one language", async () => {
    refuse(404, { error: "checkpoint not found", code: "not_found", status: 404 });
    await setLang("zh");
    currentId.value = "frame-1";
    await forkFromCell("frame-1", "c-7");
    // It read "Branch 操作失败：…" (the generated dictionary's half-English string),
    // then "分支操作失败：checkpoint not found" until R1-UIA-21 worded the 404.
    expect(hints).toEqual([[timelineT("branch.actionFailed", timelineT("actionError.not_found")), true]]);
  });
});

describe("a fork from a cell or a message is refused in the page's language (R1-UIA-21)", () => {
  const hints: Array<[string, unknown]> = [];
  const lasting: string[] = [];
  afterEach(async () => {
    hints.length = 0;
    vi.unstubAllGlobals();
    setExecutionFetch(null);
    currentId.value = null;
    workbenchErrors.value = Object.create(null);
    await setLang("en");
  });
  function refuse(status: number, body: Record<string, unknown>): void {
    vi.stubGlobal("hintThroughReread", (say: () => string, error: boolean) => hints.push([say(), error]));
    vi.stubGlobal("hintRefusal", (say: () => string) => {
      lasting.push(say());
      hints.push([say(), true]);
    });
    vi.stubGlobal("document", { querySelectorAll: () => [], documentElement: { lang: "", setAttribute: () => {} } });
    setExecutionFetch(async () => new Response(JSON.stringify(body), { status }));
  }
  const REFUSALS: Array<[number, Record<string, unknown>, string]> = [
    [404, { error: "checkpoint not found", code: "not_found", status: 404 }, "actionError.not_found"],
    [404, { error: "branch not found", code: "branch_not_found", status: 404 }, "actionError.branch_not_found"],
    [404, { error: "not a session root", code: "not_a_session_root", status: 404 }, "actionError.not_a_session_root"],
    [500, { error: "Internal server error", code: "internal_error", status: 500 }, "actionError.internal"],
    [502, { error: "Bad Gateway" }, "actionError.internal"],
  ];

  it("words a 404 or 5xx by its code, from a Notebook cell and from a message, as the Timeline does", async () => {
    await setLang("zh");
    currentId.value = "frame-1";
    for (const [status, body, key] of REFUSALS) {
      for (const fork of [() => forkFromCell("frame-1", "c-7"), () => forkFromMessage("frame-1", "msg-9")]) {
        hints.length = 0;
        refuse(status, body);
        await fork();
        expect(hints).toEqual([[timelineT("branch.actionFailed", timelineT(key)), true]]);
        expect(panelReason()).toBe(timelineT(key));
        // The same words the Timeline's own controls give the same refusal.
        expect(panelReason()).toBe(actionErrorText({ ...body, status, message: body.error }));
        expect(hints[0]![0]).not.toMatch(/[A-Za-z]{3}/);
      }
    }
  });

  it("keeps the server's sentence for a 409 and a 400", async () => {
    await setLang("zh");
    currentId.value = "frame-1";
    refuse(409, { error: FORK_NO_CHECKPOINT_MESSAGE, code: "conflict", status: 409 });
    await forkFromCell("frame-1", "c-7");
    expect(hints).toEqual([[branchT("branch.noCheckpoint"), false]]);
    expect(panelReason()).toBe(FORK_NO_CHECKPOINT_MESSAGE);
    hints.length = 0;
    refuse(409, { error: "session deletion is already in progress", code: "conflict", status: 409 });
    await forkFromMessage("frame-1", "msg-9");
    expect(hints).toEqual([[timelineT("branch.actionFailed", "session deletion is already in progress"), true]]);
    hints.length = 0;
    refuse(400, { error: "from_cell_id must be a string", code: "bad_request", status: 400 });
    await forkFromCell("frame-1", "c-7");
    expect(hints).toEqual([[timelineT("branch.actionFailed", "from_cell_id must be a string"), true]]);
    expect(forkErrorDisplay(presentForkError({ status: 400, code: "not_a_session_root", message: "a model is chosen for a session root" }))).toBe(
      "a model is chosen for a session root",
    );
  });

  it("words the two 409s of a fork that never got its turn", async () => {
    await setLang("zh");
    currentId.value = "frame-1";
    for (const code of ["execution_cancelled", "branch_changed"]) {
      for (const fork of [() => forkFromCell("frame-1", "c-7"), () => forkFromMessage("frame-1", "msg-9")]) {
        hints.length = lasting.length = 0;
        refuse(409, { error: "the server's sentence", code, status: 409, request_id: "r1" });
        await fork();
        expect(hints).toEqual([[timelineT("branch.actionFailed", queueRefusalText({ code })), true]]);
        // After a switch this window reads the session again, which clears any other line.
        expect(lasting).toEqual([hints[0]![0]]);
        expect(hints[0]![0]).not.toMatch(/[A-Za-z]{3}/);
      }
    }
  });

  it("is not told in a session that was opened while the fork waited for its turn", async () => {
    for (const fork of [
      () => forkFromCell("frame-1", "c-7"),
      () => forkFromMessage("frame-1", "msg-9"),
      () => forkFromCheckpoint("frame-1", "cp-1"),
    ]) {
      const refused = { error: "the server's sentence", code: "branch_changed", status: 409 };
      refuse(409, refused);
      setExecutionFetch(async () => {
        currentId.value = "frame-2";
        return new Response(JSON.stringify(refused), { status: 409 });
      });
      currentId.value = "frame-1";
      await fork();
      expect([hints, workbenchErrors.value.branchAction]).toEqual([[], undefined]);
    }
  });

  it("words them for a recovery action too, whose other refusals keep the server's sentence", async () => {
    await setLang("zh");
    refuse(409, { error: "the session switched", code: "branch_changed", status: 409 });
    expect(await postRecoveryAction("frame-1", "retry", "br-1", false)).toEqual({
      ok: false,
      message: queueRefusalText({ code: "branch_changed" }),
    });
    refuse(409, { error: "no failed recovery to retry", code: "conflict", status: 409 });
    expect(await postRecoveryAction("frame-1", "retry", "br-1", false)).toEqual({
      ok: false,
      message: "no failed recovery to retry",
    });
  });
});
