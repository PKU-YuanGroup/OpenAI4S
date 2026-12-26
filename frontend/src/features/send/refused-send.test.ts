/**
 * A send the server refuses before admission. `POST /frames/{id}/message`
 * answers 409 `model_profile_needs_key` / `model_revision_unavailable` /
 * `model_revision_ambiguous` synchronously, and nothing is stored for it -- no
 * user row, no job. send() had already cleared the composer, restored the draft
 * only for environment-readiness errors, and let turnDone("failed") paint
 * "This turn failed. Please try again." over the server's actionable message in
 * the same tick. The text was gone and the reason with it.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const wsMock = vi.hoisted(() => ({ sub: vi.fn(), unsub: vi.fn() }));
const loadMock = vi.hoisted(() => ({ loadSessions: vi.fn(async () => {}) }));
vi.mock("../ws/connect", () => wsMock);
vi.mock("../sessions/load", () => loadMock);
// M-45: the rebind question is the workbench's own dialog; each test answers it.
const dialogMock = vi.hoisted(() => ({ answer: (_text: string): boolean => false }));
vi.mock("../chrome/dialog", () => ({
  askConfirm: async (text: string) => dialogMock.answer(text),
  askText: async () => null,
  showNotice: async () => undefined,
}));

import { setLang, t } from "../../i18n/runtime";
import { _openGen, currentId, project } from "../../stores/session";
import { resetStoreFields } from "../../stores/signal-field";
import { running } from "../../stores/stream";
import { clearMentions, composerMentions, rememberMention } from "../autocomplete/mentions";
import { UPLOAD_STATE, type UploadBatch, type UploadResult } from "../chrome/upload";
import { _resetAttachments, addAttachment, composerAttachments, settleAttachment } from "../chrome/attachments";
import { draftFor, saveDraft } from "../chrome/drafts";
import { chooseComposerModel, modelT, resetSessionModelState, sessionModelPin } from "../customize/models";
import { rebindConfirmText, rebindDoneText, send } from "./send";
import { closeTurnTicket } from "./ticket";

type FakeEl = Record<string, unknown> & {
  classList: { add: (name: string) => void; remove: () => void; toggle: () => void; contains: () => boolean };
  /** Every class name `classList.add` was called with (contains() stays inert). */
  added: string[];
  value: string;
  children: unknown[];
  textContent: string;
  removed: boolean;
};

function fakeEl(): FakeEl {
  const added: string[] = [];
  const node: FakeEl = {
    classList: {
      add: (name: string) => void added.push(name),
      remove: () => {},
      toggle: () => {},
      contains: () => false,
    },
    added,
    value: "",
    children: [],
    dataset: {},
    style: {},
    innerHTML: "",
    textContent: "",
    removed: false,
    appendChild(child: unknown) {
      node.children.push(child);
      return child;
    },
    insertBefore(child: unknown) {
      node.children.push(child);
      return child;
    },
    remove() {
      node.removed = true;
    },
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

const NEEDS_KEY =
  "model profile 'claude-nokey' has no API key: add one in Settings -> Models, " +
  "set OPENAI4S_CLAUDE_API_KEY for the daemon, or activate another profile";

function refusal(code: string, error: string) {
  return { status: 409, body: { error, code, status: 409, request_id: "r1" } };
}

describe("send(): a message the server refuses before admission", () => {
  const nodes: Record<string, FakeEl> = {};
  const openCust = vi.fn();
  let routes: Record<string, { status: number; body: unknown }> = {};

  function lastHint(): string {
    // An error line ends with its dismiss icon (SYNC-29); the text is the span before it.
    const spans = (nodes["composer-hint"]!.children as FakeEl[]).filter((n) => n.className !== "hint-dismiss");
    const last = spans[spans.length - 1];
    return last ? String(last.textContent) : "";
  }

  function userBubble(): FakeEl | undefined {
    return (nodes.messages!.children as FakeEl[])[0];
  }

  beforeEach(() => {
    resetStoreFields();
    resetSessionModelState();
    UPLOAD_STATE.pending.clear();
    UPLOAD_STATE.failures.clear();
    UPLOAD_STATE.creations.clear();
    openCust.mockReset();
    routes = {};
    for (const id of ["composer", "messages", "composer-hint", "cancel-btn", "send-btn", "workspace"]) {
      nodes[id] = fakeEl();
    }
    nodes.composer!.value = "hello";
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
    vi.stubGlobal("openCust", openCust);
    vi.stubGlobal("fetch", (url: string) => {
      const path = String(url).replace("/api/v1", "");
      const route = routes[path] ?? { status: 200, body: {} };
      return Promise.resolve({
        ok: route.status < 400,
        status: route.status,
        text: () => Promise.resolve(JSON.stringify(route.body)),
      });
    });
    currentId.value = "frame_1";
    project.value = "proj_1";
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    dialogMock.answer = () => false;
  });

  it("a send stopped by an upload the busy session never took says why in the page's language", async () => {
    try {
      await setLang("zh");
      const error = Object.assign(new Error("session workspace is busy with another execution"), {
        status: 409, code: "trusted_capture_busy", requestId: "r1",
      });
      UPLOAD_STATE.failures.add({
        frameId: "frame_1", projectId: "proj_1",
        results: [{ ok: false, frameId: "frame_1", filename: "late.csv", error }],
      });
      await send("hello");
      expect(lastHint()).toBe("错误：上传失败：会话正忙，请等当前任务或后台任务结束后再试");
      expect(nodes.composer!.value).toBe("hello");
    } finally {
      await setLang("system");
    }
  });

  it.each(["before sending", "during preflight"])("keeps the draft when a model choice starts %s", async (timing) => {
    const originalFetch = globalThis.fetch;
    let finishChoice: (value: Response) => void = () => {};
    const fetch = vi.fn((url: string, init?: RequestInit) =>
      url.endsWith("/model-binding")
        ? new Promise<Response>((resolve) => { finishChoice = resolve; })
        : originalFetch(url, init),
    );
    vi.stubGlobal("fetch", fetch);
    let sending: Promise<void> | undefined;
    let finishUpload: (value: UploadResult[]) => void = () => {};
    const upload: UploadBatch = {
      frameAtSelection: "frame_1", targetFrameId: "frame_1", projectId: "proj_1",
      targetSource: null, targetPromise: null,
      promise: new Promise((resolve) => { finishUpload = resolve; }),
    };
    if (timing === "during preflight") {
      UPLOAD_STATE.pending.add(upload);
      sending = send("hello");
      await vi.waitFor(() => expect(lastHint()).toBe(t("upload.pendingSend")));
    }
    const choice = chooseComposerModel("mp-beta");
    await vi.waitFor(() => expect(fetch.mock.calls.some(([url]) => url.endsWith("/model-binding"))).toBe(true));

    if (sending) {
      UPLOAD_STATE.pending.delete(upload);
      finishUpload([]);
      await sending;
    } else {
      await send("hello");
    }

    const sentMessages = () => fetch.mock.calls.filter(([url]) => url.endsWith("/message"));
    expect(sentMessages()).toHaveLength(0);
    expect(nodes.composer!.value).toBe("hello");
    expect(nodes.messages!.children).toHaveLength(0);
    expect(running.value).toBe(false);
    expect(lastHint()).toBe(modelT("model.session.pending"));

    finishChoice(new Response(JSON.stringify({ binding: { model_profile_id: "mp-beta", model_profile_revision: 1 } })));
    await choice;
    await send("hello");
    expect(sentMessages()).toHaveLength(1);
  });

  it("keeps the text and shows the server's reason for model_profile_needs_key", async () => {
    routes["/frames/frame_1/message"] = refusal("model_profile_needs_key", NEEDS_KEY);
    await send("hello");

    expect(nodes.composer!.value).toBe("hello");
    expect(lastHint()).toContain("no API key");
    expect(lastHint()).not.toContain(t("turn.failed"));
    expect(running.value).toBe(false);
    // Nothing was stored for it, so the optimistic bubble does not stay either.
    expect(userBubble()?.removed).toBe(true);
    expect(openCust).toHaveBeenCalledWith("models");
  });

  it("a refused draft goes back with its @ pins, so the retry sends the same versions", async () => {
    clearMentions();
    rememberMention({ filename: "cohort.csv", version_id: "v-9f5c06efc35e", artifact_id: "a", root_frame_id: "" });
    nodes.composer!.value = "@cohort.csv rows?";
    routes["/frames/frame_1/message"] = refusal("model_profile_needs_key", NEEDS_KEY);
    await send(nodes.composer!.value);

    expect(nodes.composer!.value).toBe("@cohort.csv rows?");
    expect(composerMentions(nodes.composer!.value).map((m) => m.version_id)).toEqual(["v-9f5c06efc35e"]);
    clearMentions();
  });

  it("M-10/SYNC-24: an accepted message takes the files and the draft its composer showed; a refused one puts the files back", async () => {
    _resetAttachments();
    const attached = addAttachment({ name: "cohort.csv", size: 10 }, "frame_1", "proj_1");
    settleAttachment(attached, { ok: true, frameId: "frame_1", artifactId: "a-1", created: true });
    routes["/frames/frame_1/message"] = refusal("model_profile_needs_key", NEEDS_KEY);
    await send("hello");
    expect(composerAttachments()).toEqual([attached]);

    routes["/frames/frame_1/message"] = { status: 202, body: { request_id: "r2" } };
    closeTurnTicket();
    running.value = false;
    saveDraft("frame_1", "hello");
    await send("hello");
    expect(composerAttachments()).toEqual([]);
    // SYNC-24: the sent text is no longer the session's draft.
    expect(draftFor("frame_1")).toBe("");
  });

  it("M-10: the files go with the message and stay under its bubble", async () => {
    _resetAttachments();
    const attached = addAttachment({ name: "cohort.csv", size: 10 }, "frame_1", "proj_1");
    settleAttachment(attached, { ok: true, frameId: "frame_1", artifactId: "a-1", created: true });
    const failed = addAttachment({ name: "broken.csv", size: 1 }, "frame_1", "proj_1");
    settleAttachment(failed, { ok: false, frameId: "frame_1" });
    const posted: Array<Record<string, unknown>> = [];
    const answer = globalThis.fetch;
    vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
      if (String(url).endsWith("/message")) posted.push(JSON.parse(String(init?.body)));
      return answer(url, init);
    });
    routes["/frames/frame_1/message"] = { status: 202, body: { request_id: "r2" } };
    await send("hello");

    // Only the file that is in the session, as `{artifact_id, name}`.
    expect(posted.map((body) => body.attachments)).toEqual([[{ artifact_id: "a-1", name: "cohort.csv" }]]);
    const row = (userBubble()!.children as FakeEl[]).find((child) => child.className === "msg-refs");
    const chips = (row?.children || []) as FakeEl[];
    expect(chips.map((chip) => (chip.dataset as Record<string, string>).artifactId)).toEqual(["a-1"]);
  });

  it("keeps the text when the rebind prompt for model_revision_unavailable is dismissed", async () => {
    routes["/frames/frame_1/message"] = refusal(
      "model_revision_unavailable",
      "this session is pinned to a model configuration that is no longer usable; rebind it to continue",
    );
    dialogMock.answer = () => false;
    await send("hello");

    expect(nodes.composer!.value).toBe("hello");
    expect(lastHint()).toContain("rebind it to continue");
    expect(running.value).toBe(false);
    expect(openCust).not.toHaveBeenCalled();
  });

  it("asks about a moved profile without claiming the pinned configuration no longer exists", async () => {
    // The confirm text is dictionary prose; pin the language so a non-English
    // dev box does not paint these assertions in another dictionary.
    await setLang("en");
    // gateway._unusable_pin_error for a credential scope mismatch (SEC-2): the
    // profile still exists, it now names a different provider or endpoint.
    routes["/frames/frame_1/message"] = refusal(
      "model_revision_unavailable",
      "this session is pinned to an earlier configuration of its model profile, and the profile now names a " +
        "different provider or endpoint; its credential is not sent to the old one. Rebind the session to continue",
    );
    const asked: string[] = [];
    dialogMock.answer = (text: string) => {
      asked.push(text);
      return false;
    };
    await send("hello");

    expect(asked).toHaveLength(1);
    expect(asked[0]).not.toBe(t("model.rebind.confirm"));
    expect(asked[0]).not.toMatch(/no longer exists/);
    expect(asked[0]).toMatch(/provider or endpoint/);
    expect(nodes.composer!.value).toBe("hello");
    await setLang("system");
  });

  it("keeps the text after a confirmed rebind, and says what the rebind actually did", async () => {
    routes["/frames/frame_1/message"] = refusal("model_revision_ambiguous", "more than one model profile matches");
    routes["/frames/frame_1/model-binding"] = {
      status: 200,
      body: { ok: true, binding: { model_profile_id: "", model_profile_revision: 0, bound: false } },
    };
    dialogMock.answer = () => true;
    await send("hello");

    expect(nodes.composer!.value).toBe("hello");
    expect(lastHint()).toBe(rebindDoneText({ binding: { bound: false } }));
    expect(lastHint()).not.toBe(t("model.rebind.done"));
    expect(running.value).toBe(false);
  });

  it("a confirmed rebind moves the composer selector to the session's new pin", async () => {
    routes["/frames/frame_1/message"] = refusal("model_revision_unavailable", "no longer usable; rebind it");
    routes["/frames/frame_1/model-binding"] = {
      status: 200,
      body: { ok: true, binding: { model_profile_id: "mp-b", model_profile_revision: 3, bound: true } },
    };
    dialogMock.answer = () => true;
    const bodies: unknown[] = [];
    const routed = globalThis.fetch;
    vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
      if (String(url).endsWith("/model-binding")) bodies.push(init?.body);
      return routed(url, init);
    });
    await send("hello");

    expect(sessionModelPin.value).toEqual({ frameId: "frame_1", profileId: "mp-b", revision: 3 });
    // The prompt re-binds to the ACTIVE configuration, as it says: no target.
    expect(bodies).toEqual([undefined]);
  });

  it("shows the rebind's own refusal and opens Models for model_profile_needs_active", async () => {
    routes["/frames/frame_1/message"] = refusal("model_revision_unavailable", "no longer usable; rebind it");
    routes["/frames/frame_1/model-binding"] = refusal(
      "model_profile_needs_active",
      "no model profile is active and more than one matches 'gpt-4o'; activate the one this session continues under in Settings -> Models, then send again",
    );
    dialogMock.answer = () => true;
    await send("hello");

    expect(nodes.composer!.value).toBe("hello");
    expect(lastHint()).toContain("no model profile is active");
    expect(openCust).toHaveBeenCalledWith("models");
  });

  it("does not put the text back over something typed while the request was out", async () => {
    let answer: (value: unknown) => void = () => {};
    vi.stubGlobal(
      "fetch",
      () =>
        new Promise((resolve) => {
          answer = resolve;
        }),
    );
    const done = send("hello");
    for (let i = 0; i < 10; i++) await Promise.resolve();
    nodes.composer!.value = "a new draft";
    answer({
      ok: false,
      status: 409,
      text: () => Promise.resolve(JSON.stringify(refusal("model_profile_needs_key", NEEDS_KEY).body)),
    });
    await done;
    expect(nodes.composer!.value).toBe("a new draft");
    // The refused text could not go back into the composer, so the bubble is
    // the only place left that holds it: it stays, marked as not sent.
    expect(userBubble()?.removed).toBe(false);
    expect(userBubble()?.added).toContain("cancelled");
    expect((userBubble()?.children[0] as FakeEl | undefined)?.textContent).toBe("hello");
  });

  it("keeps the refused bubble when text typed during the pre-dispatch wait stayed in the composer", async () => {
    // A /skill token makes send() await the skills catalogue before dispatch.
    // Text typed in that window is not the captured draft, so the composer is
    // not cleared, and the refusal cannot put "hello /plot" back over it.
    let catalogue: (value: unknown) => void = () => {};
    vi.stubGlobal("fetch", (url: string) => {
      const path = String(url).replace("/api/v1", "");
      if (path.startsWith("/skills")) {
        return new Promise((resolve) => {
          catalogue = resolve;
        });
      }
      return Promise.resolve({
        ok: false,
        status: 409,
        text: () => Promise.resolve(JSON.stringify(refusal("model_profile_needs_key", NEEDS_KEY).body)),
      });
    });
    nodes.composer!.value = "hello /plot";
    const done = send("hello /plot");
    for (let i = 0; i < 10; i++) await Promise.resolve();
    nodes.composer!.value = "hello /plot and more";
    catalogue({ ok: true, status: 200, text: () => Promise.resolve(JSON.stringify({ skills: [] })) });
    await done;
    expect(nodes.composer!.value).toBe("hello /plot and more");
    expect(userBubble()?.removed).toBe(false);
    expect(userBubble()?.added).toContain("cancelled");
  });

  it("keeps the bubble for an environment-readiness refusal the composer cannot take back", async () => {
    let answer: (value: unknown) => void = () => {};
    vi.stubGlobal("fetch", (url: string) => {
      const path = String(url).replace("/api/v1", "");
      if (path === "/frames/frame_1/message") {
        return new Promise((resolve) => {
          answer = resolve;
        });
      }
      return Promise.resolve({ ok: true, status: 200, text: () => Promise.resolve("{}") });
    });
    const done = send("hello");
    for (let i = 0; i < 10; i++) await Promise.resolve();
    nodes.composer!.value = "a new draft";
    answer({
      ok: false,
      status: 409,
      text: () =>
        Promise.resolve(
          JSON.stringify({ error: "environment not ready", code: "environment_not_ready", status: 409 }),
        ),
    });
    await done;
    expect(nodes.composer!.value).toBe("a new draft");
    expect(userBubble()?.removed).toBe(false);
    expect(userBubble()?.added).toContain("cancelled");
  });

  it.each([
    ["a missing key", refusal("model_profile_needs_key", NEEDS_KEY).body],
    ["an unusable pin", refusal("model_revision_unavailable", "no longer usable; rebind it").body],
    ["an unready environment", { error: "environment not ready", code: "environment_not_ready", status: 409 }],
  ])("a refusal (%s) that lands after the user opened another session stays out of it", async (_why, body) => {
    let answer: (value: unknown) => void = () => {};
    const paths: string[] = [];
    const asked: string[] = [];
    dialogMock.answer = (text: string) => {
      asked.push(text);
      return true;
    };
    vi.stubGlobal("fetch", (url: string) => {
      const path = String(url).replace("/api/v1", "");
      paths.push(path);
      if (path === "/frames/frame_1/message") {
        return new Promise((resolve) => {
          answer = resolve;
        });
      }
      return Promise.resolve({ ok: true, status: 200, text: () => Promise.resolve("{}") });
    });
    const done = send("hello");
    for (let i = 0; i < 10; i++) await Promise.resolve();
    // Session B is on screen now (openConversation's reset: the turn ticket
    // closed, nothing running, a new generation); its composer -- the same
    // element -- is empty.
    currentId.value = "frame_2";
    closeTurnTicket();
    running.value = false;
    _openGen.value += 1;
    nodes.composer!.value = "";
    nodes["composer-hint"]!.children.length = 0;
    answer({ ok: false, status: 409, text: () => Promise.resolve(JSON.stringify(body)) });
    await done;

    expect(nodes.composer!.value).toBe("");
    expect(lastHint()).toBe("");
    expect(openCust).not.toHaveBeenCalled();
    expect(asked).toEqual([]);
    expect(paths).not.toContain("/frames/frame_1/model-binding");
    expect(running.value).toBe(false);
  });

  it("still takes the bubble away when the environment refusal's text went back", async () => {
    routes["/frames/frame_1/message"] = {
      status: 409,
      body: { error: "environment not ready", code: "environment_not_ready", status: 409 },
    };
    await send("hello");
    expect(nodes.composer!.value).toBe("hello");
    expect(userBubble()?.removed).toBe(true);
  });
});

describe("rebindConfirmText", () => {
  const unavailable = (error: string) => ({ code: "model_revision_unavailable", message: error });

  it("says 'no longer exists' only when the server said it", async () => {
    await setLang("en");
    expect(
      rebindConfirmText(unavailable("this session is pinned to a model configuration that no longer exists; choose one to continue")),
    ).toMatch(/no longer exists/);
    for (const message of [
      "this session is pinned to a model configuration that is no longer usable; rebind it to continue",
      "this session's pinned model configuration could not be read; rebind it to continue",
      "this session is pinned to a model profile whose credential is not available; add its API key in Settings -> Models or rebind the session to continue",
      "this session is pinned to an earlier configuration of its model profile, and the profile now names a different provider or endpoint; its credential is not sent to the old one. Rebind the session to continue",
      "",
    ]) {
      expect(rebindConfirmText(unavailable(message))).not.toMatch(/no longer exists/);
    }
    await setLang("system");
  });

  it("names the actual reason for a moved profile, a missing key and an ambiguous match", async () => {
    await setLang("en");
    const moved = rebindConfirmText(unavailable("... the profile now names a different provider or endpoint; ..."));
    const keyless = rebindConfirmText(unavailable("... whose credential is not available; add its API key ..."));
    const ambiguous = rebindConfirmText({ code: "model_revision_ambiguous", message: "more than one model profile matches 'gpt-4o'" });
    expect(new Set([moved, keyless, ambiguous, rebindConfirmText(unavailable(""))]).size).toBe(4);
    expect(keyless).toMatch(/API key/);
    expect(ambiguous).toMatch(/more than one/i);
    await setLang("system");
  });
});

describe("rebindDoneText", () => {
  it("claims a re-bind only when one happened", () => {
    expect(rebindDoneText({ ok: true, binding: { bound: true, model_profile_id: "mp-1" } })).toBe(
      t("model.rebind.done"),
    );
    // An older daemon's answer without a binding keeps the old sentence.
    expect(rebindDoneText({ ok: true })).toBe(t("model.rebind.done"));
    const unbound = rebindDoneText({ binding: { bound: false } });
    const backfilled = rebindDoneText({ binding: { bound: true, backfilled: true } });
    expect(unbound).not.toBe(t("model.rebind.done"));
    expect(backfilled).not.toBe(t("model.rebind.done"));
    expect(unbound).not.toBe(backfilled);
  });
});
