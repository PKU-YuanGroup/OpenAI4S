/**
 * What the page shows while a session is deleted, after a refusal, and when
 * another window deletes the one that is open, with the real list, status line
 * and views: only the server, the dialogs and the DOM are stand-ins.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const dialogs = vi.hoisted(() => ({ leave: false as boolean | Promise<boolean>, notices: [] as string[] }));
vi.mock("../chrome/dialog", () => ({
  askConfirm: vi.fn(async () => dialogs.leave),
  askText: vi.fn(),
  showNotice: async (text: string) => void dialogs.notices.push(text),
}));
vi.mock("./conversation", () => ({ openConversation: vi.fn(), resumeWatch: vi.fn() }));
vi.mock("./dashboard", () => ({ showDashboard: vi.fn(), showWorkspace: vi.fn() }));

import { setLang, t } from "../../i18n";
import { cells } from "../../stores/notebook";
import { _foldersFor, currentId, folders, project } from "../../stores/session";
import { resetStoreFields } from "../../stores/signal-field";
import { running } from "../../stores/stream";
import { _menu } from "../../stores/ui";
import { askConfirm } from "../chrome/dialog";
import { _resetDrafts, bootDrafts } from "../chrome/drafts";
import { teamUser } from "../chrome/team-identity";
import { approvalCopy, approvalPendingFor } from "../messages/approval";
import { FakeDoc, type FakeEl } from "../messages/fakeDom.testkit";
import { bindTranscriptLanguage, leaveIfGone, openConversation } from "../messages/open";
import { clearWsDebouncers, registerBuiltinHandlers } from "../ws/handlers";
import { onEvent, resetWsHandlers } from "../ws/registry";
import { commitTitle, deleteSession } from "./actions";
import { dropHint, hint, hintThroughReread } from "./chrome";
import { openConversation as openNext } from "./conversation";
import { forgetOwnDeletion, sessionDeletedElsewhereText } from "./deleted";
import { loadSessions, renderSessions } from "./load";
import { flash } from "./package";
import { pinnedRows } from "./pins";

type Row = { id: string; project_id: string; name: string; folder_id?: string };

/** The sessions as the server has them, and the deletions that it has not answered. */
let rows: Row[];
let open: Record<string, (httpStatus: number, body?: object) => void>;
/** The answer to the question for the project "p": `{}` when it is not there. */
let projectRead: () => object | Promise<object>;
/** What the page has asked the server to change, and for the project. */
let asked: string[];
let doc: FakeDoc;
let narrow: boolean;

const says = { en: "Deleting…", zh: "正在删除…" };
const refused = { error: "internal error" };
const jobs = { code: "remote_jobs_running", error: "nothing was deleted", live_jobs: 1, places: [] };
const seconds = (n: number) => vi.advanceTimersByTimeAsync(n * 1000);
const line = () => doc.querySelector("#composer-hint")!.textContent;
const row = (id: string): FakeEl | undefined =>
  doc.querySelectorAll("#session-list .session").find((node) => node.dataset.frameId === id);
/** What a row shows of a deletion: by its look, to a screen reader, and in words. */
const shows = (id: string) => ({
  busy: !!row(id)?.classList.contains("deleting"),
  aria: row(id)?.getAttribute("aria-busy") ?? null,
  words: row(id)?.querySelectorAll(".s-badge.deleting").map((node) => node.textContent).join("|") ?? null,
});
const deleting = (words: string) => ({ busy: true, aria: "true", words });
const usual = { busy: false, aria: null, words: "" };
const inList = () => doc.querySelectorAll("#session-list .session").map((node) => node.dataset.frameId);

function answer(id: string, httpStatus = 200, body: object = { ok: true }): Promise<unknown> {
  if (httpStatus === 200) rows = rows.filter((one) => one.id !== id);
  open[id]!(httpStatus, body);
  return vi.advanceTimersByTimeAsync(0);
}

beforeEach(async () => {
  vi.useFakeTimers();
  resetStoreFields();
  await setLang("en");
  vi.mocked(askConfirm).mockClear();
  dialogs.leave = false;
  dialogs.notices = [];
  narrow = false;
  doc = new FakeDoc();
  for (const id of ["session-list", "composer-hint", "messages", "workspace", "conv-title", "composer", "send-btn"]) {
    const node = doc.createElement("div");
    node.id = id;
    doc.body.appendChild(node);
  }
  vi.stubGlobal("document", doc);
  vi.stubGlobal("window", Object.assign(globalThis, { matchMedia: () => ({ matches: narrow }) }));
  open = {};
  rows = ["a", "b", "c"].map((id) => ({ id, project_id: "p", name: "Session " + id }));
  projectRead = () => ({ project_id: "p", name: "Research" });
  asked = [];
  vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
    const reply = (httpStatus: number, body: object) =>
      httpStatus ? new Response(JSON.stringify(body), { status: httpStatus }) : Promise.reject(new TypeError("Failed to fetch"));
    if ((init?.method || "GET") !== "GET" || /\/projects\//.test(String(url))) asked.push(`${init?.method || "GET"} ${url}`);
    if (/\/projects\/p$/.test(String(url))) return reply(200, await projectRead());
    const one = /\/frames\/([^/?]+)$/.exec(String(url))?.[1];
    if (one && init?.method !== "DELETE") {
      const found = rows.find((row) => row.id === one);
      return found ? reply(200, found) : reply(404, { error: "session not found", code: "not_found" });
    }
    if (init?.method !== "DELETE") return reply(200, { frames: rows, folders: folders.value, has_more: false });
    const id = /\/frames\/([^?]*)/.exec(String(url))![1]!;
    return new Promise<Response>((resolve) => {
      open[id] = (httpStatus, body = {}) => resolve(reply(httpStatus, body));
    });
  });
  currentId.value = "a";
  project.value = "p";
  pinnedRows.value = [];
  await loadSessions();
});

afterEach(async () => {
  // A deletion that is still out would hold up the same one in the next test.
  for (const id of Object.keys(open)) await answer(id);
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe("a session that is being deleted", () => {
  it.each(["en", "zh"] as const)("says so on its row from the start until the answer (%s)", async (lang) => {
    await setLang(lang);
    void deleteSession("b");
    expect(shows("b")).toEqual(deleting(says[lang]));
    expect([shows("a"), shows("c")]).toEqual([usual, usual]);
    // Another session's event draws the whole list again.
    renderSessions();
    await seconds(60);
    expect(shows("b")).toEqual(deleting(says[lang]));
    await answer("b");
    expect(inList()).toEqual(["a", "c"]);
  });

  it.each([
    ["at the top, where it is pinned", () => { pinnedRows.value = [rows[1]!]; }],
    ["in a folder of its project", () => { rows[1]!.folder_id = "d"; }],
    ["in the list of all projects", () => { project.value = null; }],
  ])("says so %s", async (_where, scope) => {
    folders.value = [{ folder_id: "d", name: "Trials" }];
    _foldersFor.value = "p";
    scope();
    await loadSessions();
    void deleteSession("b");
    expect(shows("b")).toEqual(deleting(says.en));
    await answer("b", 500, refused);
    expect(shows("b")).toEqual(usual);
  });

  it("is one of several, and each row goes by its own answer", async () => {
    void deleteSession("b");
    void deleteSession("c");
    await seconds(5);
    expect([shows("b"), shows("c")]).toEqual([deleting(says.en), deleting(says.en)]);
    await answer("b");
    expect(inList()).toEqual(["a", "c"]);
    expect(shows("c")).toEqual(deleting(says.en));
    await answer("c", 500, refused);
    expect(shows("c")).toEqual(usual);
  });

  it.each([["", []], [", also where it is pinned", [1]]])("goes from the list with the answer, not with the next reading of the list%s", async (_where, pins) => {
    pinnedRows.value = pins.map((at) => rows[at]!);
    renderSessions();
    expect(inList().sort()).toEqual(["a", "b", "c"]);
    const answered = globalThis.fetch;
    void deleteSession("b");
    vi.stubGlobal("fetch", (url: string, init?: RequestInit) =>
      init?.method === "DELETE" ? answered(url, init) : new Promise(() => undefined));
    await answer("b");
    expect(inList()).toEqual(["a", "c"]);
  });

  it("is not being deleted while the question about its remote jobs is open", async () => {
    let decide = (_leave: boolean): void => undefined;
    dialogs.leave = new Promise((resolve) => { decide = resolve; });
    void deleteSession("b");
    await answer("b", 409, jobs);
    expect(askConfirm).toHaveBeenCalledTimes(1);
    expect(shows("b")).toEqual(usual);
    decide(true);
    await seconds(0);
    expect(shows("b")).toEqual(deleting(says.en));
    await answer("b");
    expect(inList()).toEqual(["a", "c"]);
  });
});

describe("the status line of the open session", () => {
  it.each([
    ["that it waits for an approval", "Waiting for your approval…", false],
    ["that it runs", "Running…", false],
    ["why its turn failed", "This turn failed. Please try again.", true],
  ])("goes on saying %s while another session is deleted", async (_what, text, failed) => {
    hint(text, failed, !failed);
    const before = line();
    void deleteSession("b");
    await seconds(12);
    expect(line()).toBe(before);
    await answer("b");
    expect(line()).toBe(before);
  });

  it.each([
    ["en", " Deleting the session “Session a”…"],
    ["zh", " 正在删除会话「Session a」…"],
  ] as const)("says that the open one is being deleted when that takes a while, and then what it said before (%s)", async (lang, text) => {
    await setLang(lang);
    approvalPendingFor.value = "a";
    hint("");
    void deleteSession("a");
    await seconds(0.9);
    expect(line()).toBe(approvalCopy("waiting"));
    await seconds(0.2);
    expect(line()).toBe(text);
    await answer("a", 409, jobs); // the person keeps the session
    expect(line()).toBe(approvalCopy("waiting"));
    expect(dialogs.notices).toEqual([]);
    approvalPendingFor.value = null;
  });

  // The end of its turn, or of a read of it, left the line empty for the rest of the deletion.
  it("goes on saying so until the answer, in the language of the page, also after a visit elsewhere", async () => {
    running.value = true;
    void deleteSession("a");
    await seconds(2);
    running.value = false;
    hint("");
    expect(line()).toBe(" Deleting the session “Session a”…");
    await setLang("zh");
    hint("");
    expect(line()).toBe(" 正在删除会话「Session a」…");
    currentId.value = "b";
    hint("");
    expect(line()).toBe("");
    currentId.value = "a";
    hint("");
    expect(line()).toBe(" 正在删除会话「Session a」…");
    await answer("a", 409, jobs);
    expect(line()).toBe("");
  });

  // It came back when the deletion was refused, and then stood for good.
  it.each([["the package was saved", false], ["it was refused", true]])("has nothing to say of an export whose time was over meanwhile: %s", async (text, failed) => {
    flash(text, failed);
    expect(line()).toBe((failed ? "Error: " : "") + text);
    void deleteSession("a");
    await seconds(9);
    expect(line()).toBe(" Deleting the session “Session a”…");
    await answer("a", 409, jobs);
    expect(line()).toBe("");
  });

  it("shows each of two equal answers to an export for its own time", async () => {
    flash(() => "it was refused", true);
    await seconds(6);
    dropHint("export"); // the second try starts
    flash(() => "it was refused", true);
    await seconds(7);
    expect(line()).toBe("Error: it was refused");
    await seconds(1);
    expect(line()).toBe("");
  });

  it("names the open one also when another window deletes it too, and its row is gone by then", async () => {
    void deleteSession("a");
    rows = rows.filter((one) => one.id !== "a");
    await loadSessions();
    expect(inList()).toEqual(["b", "c"]);
    await seconds(2);
    expect(line()).toBe(" Deleting the session “Session a”…");
  });

  it.each([
    ["says again what an earlier action said when the session is kept", 409, jobs, "Switched to branch “Main line”."],
    ["has nothing left to say of the open one when it is gone", 200, {}, ""],
  ])("%s", async (_what, httpStatus, body, after) => {
    hintThroughReread(() => "Switched to branch “Main line”.", false, "branch");
    void deleteSession("a");
    await seconds(2);
    expect(line()).toBe(" Deleting the session “Session a”…");
    await answer("a", httpStatus, body);
    expect(line()).toBe(after);
  });

  it("leaves a line that was written meanwhile", async () => {
    void deleteSession("a");
    await seconds(2);
    hint("Uploaded a.csv.");
    await answer("a", 409, jobs);
    expect(line()).toBe("Uploaded a.csv.");
  });

  it("speaks of no other session that was opened meanwhile", async () => {
    void deleteSession("a");
    currentId.value = "b";
    hint("Running…", false, true);
    await seconds(2);
    expect(line()).toBe(" Running…");
    await answer("a");
    expect(line()).toBe(" Running…");
  });
});

describe("why a session could not be deleted", () => {
  const reason = () => t("toast.deleteFailed", refused.error);

  it("goes when the deletion is sent again, and stays away once it has worked", async () => {
    void deleteSession("a");
    await answer("a", 500, refused);
    expect(line()).toBe("Error: " + reason());
    void deleteSession("a");
    expect(line()).toBe("");
    await answer("a");
    expect(inList()).toEqual(["b", "c"]);
    expect(line()).toBe("");
  });

  it("goes for the deletion of another session too, but not in place of a line that came since", async () => {
    void deleteSession("a");
    await answer("a", 500, refused);
    void deleteSession("c");
    expect(line()).toBe("");
    void deleteSession("a");
    await answer("a", 500, refused);
    expect(line()).toBe("Error: " + reason());
    hint("Uploaded a.csv.");
    void deleteSession("a");
    await answer("a", 409, jobs);
    expect(line()).toBe("Uploaded a.csv.");
  });

  // It took the place of "Waiting for your approval…" on the line of the open one.
  it.each([
    ["another session", "b", false],
    ["the open one, under the sidebar of a narrow window", "a", true],
  ])("is a notice for %s, and the line stays as it was", async (_what, id, sidebar) => {
    narrow = sidebar;
    hint("Uploaded a.csv.");
    void deleteSession(id);
    await answer(id, 500, refused);
    expect(dialogs.notices).toEqual([reason()]);
    expect(line()).toBe("Uploaded a.csv.");
  });
});

// "Delete failed: Failed to fetch" was said of a session that was gone, and the page stayed in it.
describe("a deletion that worked, though its answer was lost", () => {
  const lost = async (id: string) => {
    void deleteSession(id);
    await seconds(2);
    onEvent({ type: "session_status", frame_id: id, project_id: "p", status: "deleted" });
    rows = rows.filter((one) => one.id !== id);
    await answer(id, 0);
  };
  beforeEach(() => {
    resetWsHandlers();
    registerBuiltinHandlers();
    vi.mocked(openNext).mockClear();
  });
  afterEach(() => {
    clearWsDebouncers();
    resetWsHandlers();
  });

  it("is reported as no failure", async () => {
    await lost("b");
    expect([dialogs.notices, line(), inList()]).toEqual([[], "", ["a", "c"]]);
    expect(openNext).not.toHaveBeenCalled();
  });

  it("leaves the session when it was the open one", async () => {
    await lost("a");
    expect([dialogs.notices, line(), inList()]).toEqual([[], "", ["b", "c"]]);
    expect(openNext).toHaveBeenCalledExactlyOnceWith("b", "p");
  });

  it("is a failure when nothing says that it is gone", async () => {
    void deleteSession("b");
    await answer("b", 0);
    expect(dialogs.notices).toEqual([t("toast.deleteFailed", "Failed to fetch")]);
    expect(inList()).toEqual(["a", "b", "c"]);
  });
});

describe("the open session when another window deletes it", () => {
  const composer = () => doc.querySelector("#composer")!;
  const title = () => doc.querySelector("#conv-title")!;
  const sendIsOff = () => [composer().disabled, doc.querySelector("#send-btn")!.disabled];
  const view = () => doc.querySelector(".missing-session");
  const waysBack = () => view()!.querySelectorAll("button")
    .filter((node) => node.style.visibility !== "hidden").map((node) => node.textContent);
  const deletedElsewhere = () => {
    rows = rows.filter((one) => one.id !== "a");
    onEvent({ type: "session_status", frame_id: "a", project_id: "p", status: "deleted" });
    return seconds(0);
  };

  beforeEach(async () => {
    vi.stubGlobal("openConversation", openConversation);
    resetWsHandlers();
    registerBuiltinHandlers();
    forgetOwnDeletion("a"); // the tests above deleted it from this window
    await openConversation("a", "p");
    expect([view(), ...sendIsOff()]).toEqual([null, false, false]);
    asked = [];
  });
  afterEach(() => {
    clearWsDebouncers();
    resetWsHandlers();
  });

  it("is left at once, with the reason, and the way to its project is there once that is known", async () => {
    let read = (_body: object): void => undefined;
    projectRead = () => new Promise((resolve) => { read = resolve; });
    await deletedElsewhere();
    expect(sendIsOff()).toEqual([true, true]);
    expect(waysBack()).toEqual(["Back to Home"]);
    expect(line()).toBe("Error: " + sessionDeletedElsewhereText());
    expect(inList()).toEqual(["b", "c"]);
    read({ project_id: "p", name: "Research" });
    await seconds(0);
    expect(waysBack()).toEqual(["Back to the project", "Back to Home"]);
    expect(line()).toBe("Error: " + sessionDeletedElsewhereText());
  });

  it("offers no project that was deleted with it", async () => {
    projectRead = () => ({});
    await deletedElsewhere();
    await seconds(5);
    expect(waysBack()).toEqual(["Back to Home"]);
  });

  it("is not the open session any more, so nothing on the page acts on it", async () => {
    await deletedElsewhere();
    expect(currentId.value).toBeNull();
    title().value = "A new name";
    await commitTitle();
    expect(title().value).toBe("Session not found");
    expect(asked).toEqual(["GET /api/v1/projects/p"]);
    await openConversation("b", "p");
    expect([view(), title().value, ...sendIsOff()]).toEqual([null, "Session b", false, false]);
  });

  it("takes its Notebook, its turn and an open menu with it", async () => {
    const drawn: unknown[] = [];
    vi.stubGlobal("renderNotebook", () => void drawn.push([currentId.value, cells.value]));
    cells.value = [{ id: "cell-1" }];
    running.value = true;
    _menu.value = doc.body.appendChild(doc.createElement("div"));
    await deletedElsewhere();
    expect(drawn.at(-1)).toEqual([null, []]);
    expect([running.value, _menu.value]).toEqual([false, null]);
  });

  it("leaves what was typed for it in the message box, until another session is opened", async () => {
    bootDrafts();
    try {
      composer().value = "half a question";
      await deletedElsewhere();
      expect(composer().value).toBe("half a question");
      await openConversation("b", "p");
      expect(composer().value).toBe("");
    } finally {
      _resetDrafts();
    }
  });

  it("goes on saying so in the language of the page", async () => {
    const stop = bindTranscriptLanguage();
    try {
      await deletedElsewhere();
      asked = [];
      await setLang("zh");
      expect([title().value, view()!.querySelector(".es-title")!.textContent]).toEqual(["会话不存在", "会话不存在"]);
      await seconds(0);
      expect(waysBack()).toEqual(["返回项目", "返回首页"]);
      expect(line()).toBe("错误：" + sessionDeletedElsewhereText());
      expect(sendIsOff()).toEqual([true, true]);
      expect(asked).toEqual([]);
      // Only while it is there.
      await openConversation("b", "p");
      await setLang("en");
      expect([view(), title().value, line()]).toEqual([null, "Session b", ""]);
      currentId.value = null; // the start page, or the last session was deleted here
      await setLang("zh");
      expect([view(), title().value]).toEqual([null, "Session b"]);
    } finally {
      stop();
    }
  });

  it("is left after a loss of the connection as well, when nobody tells it again", async () => {
    await leaveIfGone();
    expect([currentId.value, view()]).toEqual(["a", null]);
    rows = rows.filter((one) => one.id !== "a");
    await leaveIfGone();
    await seconds(0);
    expect([currentId.value, waysBack()]).toEqual([null, ["Back to the project", "Back to Home"]]);
    expect(line()).toBe("Error: " + sessionDeletedElsewhereText());
    expect(inList()).toEqual(["b", "c"]);
  });

  it("is only not found any more for a member of a team, whom its owner may keep it from", async () => {
    teamUser.value = { username: "bob", role: "member" };
    try {
      rows = rows.filter((one) => one.id !== "a");
      await leaveIfGone();
      expect([currentId.value, title().value, line()]).toEqual([null, "Session not found", ""]);
    } finally {
      teamUser.value = null;
    }
  });

  it("stays when the server cannot be asked, or another one was opened meanwhile", async () => {
    rows = rows.filter((one) => one.id !== "a");
    const server = fetch;
    vi.stubGlobal("fetch", async () => { throw new TypeError("Failed to fetch"); });
    await leaveIfGone();
    expect([currentId.value, view()]).toEqual(["a", null]);
    vi.stubGlobal("fetch", server);
    const asking = leaveIfGone();
    await openConversation("b", "p");
    await asking;
    expect([currentId.value, view()]).toEqual(["b", null]);
  });
});
