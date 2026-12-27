/**
 * A deletion that would leave remote jobs running is asked about once more: how many
 * there are and where, that they go on and bill, and how to stop them. Only a yes
 * sends the request that leaves them, for a session, a branch and a project alike.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const askConfirm = vi.fn(async (_text: string, _opts?: Record<string, unknown>) => false);
vi.mock("../chrome/dialog", () => ({
  askConfirm: (text: string, opts?: Record<string, unknown>) => askConfirm(text, opts),
  askText: vi.fn(),
  showNotice: vi.fn(),
}));
vi.mock("./chrome", () => ({ hint: vi.fn(), openMenu: vi.fn(), ensureActivateKeys: vi.fn(), reportFailure: vi.fn() }));
vi.mock("./conversation", () => ({ openConversation: vi.fn(), resumeWatch: vi.fn() }));
vi.mock("./dashboard", () => ({ showDashboard: vi.fn(), showWorkspace: vi.fn() }));

import { setLang } from "../../i18n";
import { currentId, editingProject, project, sessions } from "../../stores/session";
import { resetStoreFields } from "../../stores/signal-field";
import { deleteSession } from "./actions";
import { deleteSessionBranch } from "./branches";
import { hint } from "./chrome";
import { leaveDeletedSession } from "./deleted";
import { deleteProject } from "./projects";

const LEAVE = "?leave_remote_jobs=1";
const main = { frame_id: "f", frame_name: "Docking", branch_id: "f", branch_name: null, live_jobs: 2, providers: ["ssh:lab"] };
const longer = { ...main, branch_id: "br-1", branch_name: "longer", live_jobs: 1, providers: ["byoc:nvidia", "ssh:lab"] };

/** What the server answers a deletion, by whether it leaves the jobs. */
let answers: { first: object | null; leaving: object | null };
let sent: string[] = [];
let reads: string[] = [];
let whileDeleting: () => void = () => undefined;

const running = (live: number, places: object[]) => ({
  code: "remote_jobs_running",
  error: "nothing was deleted",
  live_jobs: live,
  places,
});
const busy = { code: "session_busy", error: "the session is busy" };

beforeEach(async () => {
  resetStoreFields();
  await setLang("en");
  askConfirm.mockReset().mockResolvedValue(false);
  vi.mocked(hint).mockReset();
  sent = [];
  reads = [];
  whileDeleting = () => undefined;
  answers = { first: running(3, [main, longer]), leaving: null };
  vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
    const path = String(url).replace(/^.*\/api\/v1/, "");
    if (init?.method !== "DELETE") {
      reads.push(path);
      return new Response(JSON.stringify({ frames: [], projects: [], folders: [], has_more: false }));
    }
    sent.push(path);
    whileDeleting();
    const refusal = path.endsWith(LEAVE) ? answers.leaving : answers.first;
    return new Response(JSON.stringify(refusal || { ok: true }), { status: refusal ? 409 : 200 });
  });
  currentId.value = "f";
  project.value = "p";
  editingProject.value = "p";
  sessions.value = [{ id: "f", project_id: "p" }];
});

afterEach(() => vi.unstubAllGlobals());

const ways = [
  { kind: "session", path: "/frames/f", press: () => deleteSession("f"), asked: 0 },
  { kind: "project", path: "/projects/p", press: () => deleteProject("p"), asked: 0 },
  // The question that comes first is this function's own; for the others it is asked where they are called.
  { kind: "branch", path: "/frames/f/branches/br-1", press: () => deleteSessionBranch("f", "br-1", "longer"), asked: 1 },
];

describe.each(ways)("deleting a $kind in which remote jobs may run", ({ kind, path, press, asked }) => {
  const answer = (leave: boolean) => {
    for (let n = 0; n < asked; n += 1) askConfirm.mockResolvedValueOnce(true);
    askConfirm.mockResolvedValueOnce(leave);
  };

  it("asks once more, and keeps everything as it is on a no", async () => {
    answer(false);
    await press();

    expect(askConfirm).toHaveBeenCalledTimes(asked + 1);
    expect(askConfirm.mock.calls[asked]![1]).toEqual({
      title: "3 remote jobs may still be running",
      danger: true,
      okLabel: "Delete anyway",
      cancelLabel: `Keep ${kind}`,
    });
    expect(sent).toEqual([path]);
    // Nothing was deleted, so nothing moves and nothing is reported.
    expect(reads).toEqual([]);
    expect(hint).not.toHaveBeenCalled();
    expect([currentId.value, project.value, editingProject.value]).toEqual(["f", "p", "p"]);
  });

  it("leaves the jobs on a yes", async () => {
    answer(true);
    await press();

    expect(sent).toEqual([path, path + LEAVE]);
    if (kind === "session") expect(sessions.value).toEqual([]);
    if (kind === "project") expect([project.value, editingProject.value]).toEqual([null, null]);
    if (kind === "branch") expect(hint).toHaveBeenCalledExactlyOnceWith("Deleted branch “longer”.");
    else expect(hint).not.toHaveBeenCalled();
  });

  it("asks nothing when no job may run there", async () => {
    answers.first = null;
    answer(false);
    await press();

    expect(sent).toEqual([path]);
    expect(askConfirm).toHaveBeenCalledTimes(asked);
  });

  it("tells of any other refusal, also of one after the yes", async () => {
    answers.first = busy;
    answer(true);
    await press();
    expect(sent).toEqual([path]);
    expect(askConfirm).toHaveBeenCalledTimes(asked);
    expect(hint).toHaveBeenCalledTimes(1);

    askConfirm.mockReset();
    answers = { first: running(1, [main]), leaving: busy };
    answer(true);
    await press();
    expect(sent.slice(1)).toEqual([path, path + LEAVE]);
    expect(askConfirm).toHaveBeenCalledTimes(asked + 1);
    expect(hint).toHaveBeenCalledTimes(2);
    expect(vi.mocked(hint).mock.calls.every(([, isError]) => isError)).toBe(true);
  });

  it("asks as well when the record of the jobs could not be read", async () => {
    answers.first = { code: "compute_record_unavailable", error: "try again" };
    answer(true);
    await press();

    const [text, opts] = askConfirm.mock.calls[asked]!;
    expect(opts!.title).toBe("Remote jobs may still be running: their record could not be read");
    expect(text).toMatch(/^Deleting the .* does not stop a remote job/);
    expect(text).not.toContain("•");
    expect(sent).toEqual([path, path + LEAVE]);
  });
});

describe("what the second question says", () => {
  const PANEL = { en: "Action Timeline → Technical details → Remote compute", zh: "行动时间线 → 技术细节 → 远程计算任务" };

  async function question(lang: "en" | "zh", press: () => Promise<unknown>): Promise<string[]> {
    await setLang(lang);
    await press();
    const [text, opts] = askConfirm.mock.calls.at(-1)!;
    return [String(opts!.title), ...text.split("\n").filter(Boolean), String(opts!.cancelLabel), String(opts!.okLabel)];
  }

  it("names the branches of a session", async () => {
    expect(await question("en", () => deleteSession("f"))).toEqual([
      "3 remote jobs may still be running",
      "Deleting the session does not stop a remote job: it goes on running, and a rented sandbox goes on billing. After the deletion the app no longer lists the job, and you can no longer cancel it or collect its files here.",
      "• Main line: 2 (ssh:lab)",
      "• Branch “longer”: 1 (byoc:nvidia, ssh:lab)",
      `To stop a job, keep the session, open the branch it is on, and cancel it under ${PANEL.en}.`,
      "Keep session",
      "Delete anyway",
    ]);
    expect(await question("zh", () => deleteSession("f"))).toEqual([
      "还有 3 个远程任务可能在运行",
      "删除会话不会停止远程任务：任务会继续运行，租用的沙箱会继续计费。删除之后，应用里不再列出这些任务，也无法再取消它们或收回文件。",
      "• 主线：2 个（ssh:lab）",
      "• 分支「longer」：1 个（byoc:nvidia、ssh:lab）",
      `要停止某个任务，请先保留会话，打开它所在的分支，在「${PANEL.zh}」里取消它。`,
      "保留会话",
      "仍然删除",
    ]);
  });

  it("names the sessions of a project, and says how many are not listed", async () => {
    const unnamed = { ...main, frame_id: "g", frame_name: null, branch_id: "g", live_jobs: 1 };
    // As long as a first message that never got a title, over more than one line.
    const long = { ...main, frame_name: "Fold it\n" + "and then again ".repeat(9), live_jobs: 1 };
    answers.first = running(9, [long, longer, unnamed]);

    expect((await question("en", () => deleteProject("p"))).slice(2, 7)).toEqual([
      "• Session “Fold it and then again and then again an…”: 1 (ssh:lab)",
      "• Session “Docking”, branch “longer”: 1 (byoc:nvidia, ssh:lab)",
      "• Session “Untitled session”: 1 (ssh:lab)",
      "• Not listed here: 6",
      `To stop a job, keep the project, open the session and the branch it is on, and cancel it under ${PANEL.en}.`,
    ]);
    expect((await question("zh", () => deleteProject("p"))).slice(3)).toEqual([
      "• 会话「Docking」的分支「longer」：1 个（byoc:nvidia、ssh:lab）",
      "• 会话「未命名会话」：1 个（ssh:lab）",
      "• 这里没有列出的：6 个",
      `要停止某个任务，请先保留项目，打开它所在的会话和分支，在「${PANEL.zh}」里取消它。`,
      "保留项目",
      "仍然删除",
    ]);
  });

  it("speaks of one job, and of the branch that is to go", async () => {
    answers.first = running(1, [{ ...longer, branch_id: "br-0123456789abcdef", branch_name: null, providers: ["ssh:lab"] }]);
    const press = () => {
      askConfirm.mockResolvedValueOnce(true);
      return deleteSessionBranch("f", "br-0123456789abcdef", "br-01234…");
    };
    const en = await question("en", press);
    expect([en[0], ...en.slice(2)]).toEqual([
      "1 remote job may still be running",
      "• Branch “br-01234…”: 1 (ssh:lab)",
      `To stop a job, keep the branch, switch to it, and cancel the job under ${PANEL.en}.`,
      "Keep branch",
      "Delete anyway",
    ]);
    const zh = await question("zh", press);
    expect([zh[0], ...zh.slice(2)]).toEqual([
      "还有 1 个远程任务可能在运行",
      "• 分支「br-01234…」：1 个（ssh:lab）",
      `要停止某个任务，请先保留分支，切换到这个分支，在「${PANEL.zh}」里取消它。`,
      "保留分支",
      "仍然删除",
    ]);
  });
});

describe("another window deletes the session as well", () => {
  let open: ReturnType<typeof vi.fn>;

  beforeEach(() => {
    open = vi.fn(async () => undefined);
    vi.stubGlobal("openConversation", open);
  });

  it("is news while the question is open, and after a no", async () => {
    askConfirm.mockImplementationOnce(async () => {
      await leaveDeletedSession("f", "p");
      return false;
    });
    await deleteSession("f");
    expect(open).toHaveBeenCalledTimes(1);

    await leaveDeletedSession("f", "p");
    expect(open).toHaveBeenCalledTimes(2);
  });

  it("is this window's own while a deletion is on its way", async () => {
    askConfirm.mockResolvedValueOnce(true);
    whileDeleting = () => {
      if (sent.length === 2) void leaveDeletedSession("f", "p");
    };
    await deleteSession("f");
    expect(sent).toHaveLength(2);
    expect(open).not.toHaveBeenCalled();
    expect(hint).not.toHaveBeenCalled();
  });
});
