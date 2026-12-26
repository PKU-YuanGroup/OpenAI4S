import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
// Cancelling asks in the workbench's own dialog; a test answers through `dialog`.
const dialog = vi.hoisted(() => ({
  asked: [] as string[],
  answer: (): boolean | Promise<boolean> => true,
}));
vi.mock("../chrome/dialog", () => ({
  askConfirm: async (text: string) => {
    dialog.asked.push(text);
    return dialog.answer();
  },
  askText: async () => null,
}));
import { resetStoreFields } from "../../stores/signal-field";
import { activeTab } from "../../stores/ui";
import { setLang } from "../../i18n/runtime";
import { computeRecordsT, timelineT, workbenchWord } from "./copy";
import {
  loadComputeTasks,
  loadWorkbenchState,
  relabelActionTimeline,
  renderActionTimeline,
  renderComputeTasksPanel,
  resetComputeTaskEndsForTests,
  resetComputeTasks,
} from "./island";
import { localDateTime } from "../chrome/dom";
import { errorPrefix } from "../sessions/chrome";
import { isChildFrame } from "../sessions/frameKind";
import { S } from "./s";
import type { ComputeTaskFilter, ComputeTasks, ComputeTasksView } from "./types";

// C2 / PLAN §6: the remote-task panel is its own read of the C1 listing.
//
// These are behaviour tests over an HTTP stand-in: the read state lands in
// `S.computeTasks` exactly as appendix B.1 / §6 item 1 describe it, and the
// panel renders the states (loading, unknown, unavailable, successful empty,
// list) with the session/filter/paging rules. No source-string assertions.

class FakeEl {
  tag: string;
  className = "";
  text = "";
  id = "";
  title = "";
  type = "";
  disabled = false;
  dataset: Record<string, string> = {};
  style: Record<string, string> = {};
  attrs = new Map<string, string>();
  children: FakeEl[] = [];
  parentNode: FakeEl | null = null;
  onclick: (() => void) | null = null;
  classList = {
    contains: (name: string) => this.className.split(" ").includes(name),
    add: (...names: string[]) => {
      const list = this.className.split(" ").filter(Boolean);
      names.forEach((name) => {
        if (!list.includes(name)) list.push(name);
      });
      this.className = list.join(" ");
    },
    remove: (...names: string[]) => {
      this.className = this.className
        .split(" ")
        .filter((name) => name && !names.includes(name))
        .join(" ");
    },
    toggle: (name: string, force?: boolean) => {
      const on = force ?? !this.classList.contains(name);
      if (on) this.classList.add(name);
      else this.classList.remove(name);
      return on;
    },
  };
  constructor(tag: string) {
    this.tag = tag;
  }
  get firstChild(): FakeEl | null {
    return this.children[0] || null;
  }
  set innerHTML(_value: string) {
    this.children = [];
  }
  set textContent(value: string) {
    this.text = String(value);
  }
  get textContent(): string {
    return [this.text, ...this.children.map((child) => child.textContent)].join("");
  }
  appendChild(child: FakeEl): FakeEl {
    child.parentNode = this;
    this.children.push(child);
    return child;
  }
  insertBefore(child: FakeEl, before: FakeEl | null): FakeEl {
    child.parentNode = this;
    const at = before ? this.children.indexOf(before) : -1;
    if (at < 0) this.children.push(child);
    else this.children.splice(at, 0, child);
    return child;
  }
  remove(): void {
    if (this.parentNode) {
      this.parentNode.children = this.parentNode.children.filter((node) => node !== this);
    }
    this.parentNode = null;
  }
  setAttribute(name: string, value: string): void {
    this.attrs.set(name, String(value));
  }
  getAttribute(name: string): string | null {
    return this.attrs.has(name) ? this.attrs.get(name)! : null;
  }
  removeAttribute(name: string): void {
    this.attrs.delete(name);
  }
  contains(): boolean {
    return true;
  }
  replaceChildren(): void {
    this.children = [];
  }
  addEventListener(): void {}
  querySelector(): null {
    return null;
  }
  querySelectorAll(): FakeEl[] {
    return [];
  }
  getBoundingClientRect(): { height: number } {
    return { height: 0 };
  }
}

/** #dock-timeline, for the tests that look at the panel inside the Timeline. */
let timelineRoot: FakeEl | null = null;
/** #composer-hint, for the tests that look at what stands on the status line. */
let statusLine: FakeEl | null = null;
let frames: (() => void)[] = [];

/** Run the repaints that are due, as the browser's next frame would. */
function runFrames(): void {
  const due = frames;
  frames = [];
  due.forEach((run) => run());
}

function installDom(): void {
  timelineRoot = null;
  statusLine = null;
  vi.stubGlobal("document", {
    createElement: (tag: string) => new FakeEl(tag),
    addEventListener: () => undefined,
    removeEventListener: () => undefined,
    getElementById: (id: string) => (id === "composer-hint" ? statusLine : null),
    querySelector: (selector: string) => (selector === "#dock-timeline" ? timelineRoot : null),
    querySelectorAll: () => [],
    activeElement: null,
    body: new FakeEl("div"),
  });
  vi.stubGlobal("requestAnimationFrame", (run: () => void) => frames.push(run));
  vi.stubGlobal("cancelAnimationFrame", () => undefined);
}

function textOf(node: unknown): string {
  return node instanceof FakeEl ? node.textContent : "";
}

function findAction(node: FakeEl, action: string): FakeEl | null {
  if (node.dataset.action === action) return node;
  for (const child of node.children) {
    const found = findAction(child, action);
    if (found) return found;
  }
  return null;
}

type Reply = { status?: number; body: unknown };

function stubFetch(handler: (path: string) => Reply): string[] {
  const calls: string[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string) => {
      const path = String(url).replace(/^.*\/api\/v1/, "");
      calls.push(path);
      const reply = handler(path);
      const status = reply.status ?? 200;
      return {
        ok: status >= 200 && status < 300,
        status,
        text: async () => JSON.stringify(reply.body),
      };
    }),
  );
  return calls;
}

function deferredReply(): { promise: Promise<unknown>; release: (body: unknown) => void } {
  let release!: (body: unknown) => void;
  const promise = new Promise((resolve) => {
    release = (body) =>
      resolve({ ok: true, status: 200, text: async () => JSON.stringify(body) });
  });
  return { promise, release };
}

function task(jobId: string, overrides: Record<string, unknown> = {}) {
  return {
    job_id: jobId,
    provider: "byoc-test",
    status: "running",
    live: true,
    terminal: false,
    updated_at: Date.now() - 300_000,
    outputs: { file_count: 0, total_bytes: 0 },
    ...overrides,
  };
}

function page(tasks: unknown[], overrides: Record<string, unknown> = {}) {
  return {
    tasks,
    live_count: tasks.filter((row) => (row as { live?: boolean }).live).length,
    polled: false,
    total_live_count: tasks.filter((row) => (row as { live?: boolean }).live).length,
    has_more: false,
    next_cursor: null,
    ...overrides,
  };
}

const flush = () => new Promise<void>((resolve) => setTimeout(resolve, 0));

beforeEach(() => {
  resetStoreFields();
  installDom();
  resetComputeTasks();
  resetComputeTaskEndsForTests();
  S.currentId = "f";
  activeTab.value = "timeline";
});

afterEach(() => {
  // A repaint left queued would keep the next test from queueing its own.
  activeTab.value = "notebook";
  runFrames();
  vi.unstubAllGlobals();
});

describe("compute task read states", () => {
  it("turns a 503 into 'records unavailable' with a retry, never 'no tasks'", async () => {
    stubFetch(() => ({
      status: 503,
      body: {
        error: "compute records are temporarily unavailable",
        code: "compute_record_unavailable",
      },
    }));
    await loadComputeTasks("f");

    const view = S.computeTasks as ComputeTasksView;
    expect(view.status).toBe("error");
    expect("stale" in view).toBe(false);
    const panel = renderComputeTasksPanel();
    const text = textOf(panel);
    expect(text).toContain(computeRecordsT("compute.recordsUnavailable"));
    expect(text).not.toContain(computeRecordsT("compute.recordsNone"));
    expect(findAction(panel as unknown as FakeEl, "compute-retry")).not.toBeNull();
  });

  it("keeps the last successful page as stale for the same session and filter", async () => {
    stubFetch(() => ({ body: page([task("job-a")], { total_live_count: 1 }) }));
    await loadComputeTasks("f");
    expect((S.computeTasks as ComputeTasksView).status).toBe("ok");

    stubFetch(() => ({ status: 503, body: { error: "unavailable" } }));
    await loadComputeTasks("f");
    const view = S.computeTasks as ComputeTasksView;
    expect(view.status).toBe("error");
    expect(view.status === "error" && view.stale?.data.tasks[0]?.job_id).toBe("job-a");

    const panel = renderComputeTasksPanel();
    const text = textOf(panel);
    expect(text).toContain("job-a");
    expect(text).toContain(computeRecordsT("compute.recordsStale", ""));
    expect(text).not.toContain(computeRecordsT("compute.recordsNone"));
    expect(findAction(panel as unknown as FakeEl, "compute-retry")).not.toBeNull();
  });

  it("does not show session A's tasks when session B's read fails", async () => {
    stubFetch(() => ({ body: page([task("job-a")], { total_live_count: 1 }) }));
    await loadComputeTasks("f");
    expect(textOf(renderComputeTasksPanel())).toContain("job-a");

    S.currentId = "g";
    stubFetch(() => ({ status: 503, body: { error: "unavailable" } }));
    await loadComputeTasks("g");

    const view = S.computeTasks as ComputeTasksView;
    expect(view.fid).toBe("g");
    const text = textOf(renderComputeTasksPanel());
    expect(text).not.toContain("job-a");
    expect(text).toContain(computeRecordsT("compute.recordsUnavailable"));
  });

  it("shows 'no remote tasks' only for a successful empty page", async () => {
    stubFetch(() => ({ body: page([], { total_live_count: 0 }) }));
    await loadComputeTasks("f");
    const text = textOf(renderComputeTasksPanel());
    expect(text).toContain(computeRecordsT("compute.recordsNone"));
    expect(text).not.toContain(computeRecordsT("compute.recordsUnavailable"));
  });

  it("says 'in flight on this page' when an old service omits total_live_count", async () => {
    stubFetch(() => ({
      body: {
        tasks: [task("job-a")],
        live_count: 1,
        polled: false,
        has_more: false,
        next_cursor: null,
      },
    }));
    await loadComputeTasks("f");
    const view = S.computeTasks as ComputeTasksView;
    expect(view.status === "ok" ? view.data.total_live_count : null).toBeUndefined();
    const text = textOf(renderComputeTasksPanel());
    expect(text).toContain(computeRecordsT("compute.recordsPageLive", 1));
    expect(text).not.toContain(computeRecordsT("compute.recordsTotalLive", 1));
  });

  it("appends the next page by cursor and de-duplicates by job_id", async () => {
    const calls = stubFetch((path) =>
      path.includes("cursor=c1")
        ? {
            body: page([task("job-b", { live: false }), task("job-c")], {
              total_live_count: 2,
              has_more: false,
              next_cursor: null,
            }),
          }
        : {
            body: page([task("job-a"), task("job-b")], {
              total_live_count: 2,
              has_more: true,
              next_cursor: "c1",
            }),
          },
    );
    await loadComputeTasks("f");
    const panel = renderComputeTasksPanel();
    expect(findAction(panel as unknown as FakeEl, "compute-load-more")).not.toBeNull();
    findAction(panel as unknown as FakeEl, "compute-load-more")!.onclick!();
    await flush();
    await flush();

    const view = S.computeTasks as ComputeTasksView;
    expect(view.status).toBe("ok");
    if (view.status === "ok") {
      expect(view.data.tasks.map((row) => row.job_id)).toEqual(["job-a", "job-b", "job-c"]);
      expect(view.nextCursor).toBeNull();
    }
    expect(calls.some((path) => path.includes("cursor=c1"))).toBe(true);
    // Paging is a read: no POST.
    expect(
      vi.mocked(fetch).mock.calls.every(([, init]) => !(init as RequestInit)?.method),
    ).toBe(true);
  });

  it("filters to in-flight tasks with state=live and starts from the first page", async () => {
    const calls = stubFetch((path) =>
      path.includes("state=live")
        ? { body: page([task("job-live")], { total_live_count: 1 }) }
        : {
            body: page([task("job-live"), task("job-done", { live: false })], {
              total_live_count: 1,
            }),
          },
    );
    await loadComputeTasks("f");
    const all = renderComputeTasksPanel();
    expect(textOf(all)).toContain("job-done");
    findAction(all as unknown as FakeEl, "compute-filter-live")!.onclick!();
    await flush();
    await flush();

    expect(calls.some((path) => path.includes("state=live"))).toBe(true);
    const view = S.computeTasks as ComputeTasksView;
    expect(view.state).toBe("live");
    const filtered = renderComputeTasksPanel();
    expect(textOf(filtered)).toContain("job-live");
    expect(textOf(filtered)).not.toContain("job-done");
  });

  it("shows loading before the first answer and unknown after a reset", async () => {
    const gate = deferredReply();
    vi.stubGlobal("fetch", vi.fn(() => gate.promise));
    const reading = loadComputeTasks("f");
    expect(textOf(renderComputeTasksPanel())).toContain(
      computeRecordsT("compute.recordsLoading"),
    );
    gate.release(page([], { total_live_count: 0 }));
    await reading;
    resetComputeTasks();
    expect(textOf(renderComputeTasksPanel())).toContain(
      computeRecordsT("compute.recordsUnknown"),
    );
  });

  it("drops a late answer after the session changed", async () => {
    const gate = deferredReply();
    vi.stubGlobal("fetch", vi.fn(() => gate.promise));
    const readingA = loadComputeTasks("f");
    S.currentId = "g";
    stubFetch(() => ({ body: page([task("job-b")], { total_live_count: 1 }) }));
    await loadComputeTasks("g");
    gate.release(page([task("job-a")], { total_live_count: 1 }));
    await readingA;

    const view = S.computeTasks as ComputeTasksView;
    expect(view.fid).toBe("g");
    const text = textOf(renderComputeTasksPanel());
    expect(text).toContain("job-b");
    expect(text).not.toContain("job-a");
  });

  it("labels a row with the record's own update time, not a fresh check", async () => {
    stubFetch(() => ({ body: page([task("job-a")], { total_live_count: 1 }) }));
    await loadComputeTasks("f");
    const text = textOf(renderComputeTasksPanel());
    expect(text).toContain(computeRecordsT("compute.recordsUpdated", "5m"));
    expect(text).not.toContain("just now");
  });

  it("keeps the last good page across repeated failures, stamped with its own read time", async () => {
    stubFetch(() => ({ body: page([task("job-a")], { total_live_count: 1 }) }));
    const before = Date.now();
    await loadComputeTasks("f");
    const readAt = (S.computeTasks as ComputeTasksView & { at?: number }).at!;
    expect(readAt).toBeGreaterThanOrEqual(before);

    stubFetch(() => ({ status: 503, body: { error: "unavailable" } }));
    await loadComputeTasks("f");
    await loadComputeTasks("f");
    const view = S.computeTasks as ComputeTasksView;
    expect(view.status).toBe("error");
    if (view.status === "error") {
      expect(view.stale?.data.tasks[0]?.job_id).toBe("job-a");
      expect(view.stale?.at).toBe(readAt);
    }
    expect(textOf(renderComputeTasksPanel())).toContain("job-a");
  });

  it("a workbench refresh keeps the rows a load-more already appended", async () => {
    let refreshed = false;
    stubFetch((path) =>
      path.includes("cursor=c1")
        ? { body: page([task("job-old")], { has_more: true, next_cursor: "c2" }) }
        : {
            body: page(refreshed ? [task("job-new"), task("job-a")] : [task("job-a")], {
              has_more: true,
              next_cursor: "c1",
            }),
          },
    );
    await loadComputeTasks("f");
    findAction(renderComputeTasksPanel() as unknown as FakeEl, "compute-load-more")!.onclick!();
    await flush();
    await flush();
    refreshed = true;
    await loadComputeTasks("f");

    const view = S.computeTasks as ComputeTasksView;
    expect(view.status).toBe("ok");
    if (view.status === "ok") {
      expect(view.data.tasks.map((row) => row.job_id)).toEqual(["job-new", "job-a", "job-old"]);
      // Continue after the deepest row shown, not from page two again.
      expect(view.data.next_cursor).toBe("c2");
    }
  });

  it("a failed load-more keeps the shown page as a successful read and offers it again", async () => {
    stubFetch((path) =>
      path.includes("cursor=c1")
        ? { status: 502, body: { error: "bad gateway" } }
        : { body: page([task("job-a")], { has_more: true, next_cursor: "c1" }) },
    );
    await loadComputeTasks("f");
    findAction(renderComputeTasksPanel() as unknown as FakeEl, "compute-load-more")!.onclick!();
    await flush();
    await flush();

    expect((S.computeTasks as ComputeTasksView).status).toBe("ok");
    const panel = renderComputeTasksPanel();
    const text = textOf(panel);
    expect(text).toContain("job-a");
    expect(text).toContain(computeRecordsT("compute.recordsLoadMoreFailed"));
    expect(text).not.toContain(computeRecordsT("compute.recordsUnavailable"));
    expect(findAction(panel as unknown as FakeEl, "compute-load-more")).not.toBeNull();
  });

  it("drops an in-flight answer after the session-reset hook", async () => {
    const gate = deferredReply();
    vi.stubGlobal("fetch", vi.fn(() => gate.promise));
    const reading = loadComputeTasks("f");
    resetComputeTasks();
    gate.release(page([task("job-a")], { total_live_count: 1 }));
    await reading;
    expect(S.computeTasks).toBeNull();
  });
});

// ---------------------------------------------------------------------------
// Refresh and cancel: the row follows the answer.
//
// The service below answers as the C1 route and the two explicit actions do.
// An answer is fixed when its request arrives and can then be held back, which
// is how a late one is made. The panel is read from the Timeline as it was
// repainted, so a change that forgets to repaint fails here too.
// ---------------------------------------------------------------------------

type Job = ReturnType<typeof task> & { reason?: string; termination_reason?: string };
type Verb = "refresh" | "cancel";
type Call = { method: string; path: string; body: unknown };

const LISTING = /^\/frames\/([^/?]+)\/compute\/tasks(?:\?(.*))?$/;
const ACTION = /^\/frames\/([^/?]+)\/compute\/tasks\/([^/?]+)\/(refresh|cancel)$/;
const ENDED = ["succeeded", "failed", "timed_out", "cancelled"];
/** What the service writes on a job whose cancel was not confirmed. */
const CANCEL_NOTE = "cancel could not be confirmed; the job may still be running and billing";
/** And on a job in a sandbox that nobody can ask, with what the page says of it. */
const SANDBOX_STOPPED =
  "the sandbox of this job was stopped, as a container is when Docker or the computer is restarted, so nothing runs " +
  "in it, but what the job left is still there; start it again (`docker start`) and poll the job, or cancel the job, " +
  "which destroys it with everything in it: sbx-1";
const STOPPED = {
  en: "This job's sandbox was stopped, as a container is when Docker or the computer is restarted. Nothing runs in it, but what the job left is still there. Start it again (docker start sbx-1) and refresh, or cancel the job: that destroys the sandbox with everything in it.",
  zh: "这个任务所在的沙箱已经停了，Docker 或电脑重启后，容器就会这样。里面没有程序在运行，但任务留下的文件还在。请重新启动它（docker start sbx-1），然后刷新；也可以取消任务，那会销毁沙箱和里面的所有文件。",
};
const SANDBOX_UNKNOWN =
  "the provider does not know the sandbox of this job; either it was removed, or it was created with other " +
  "credentials or on another Docker than the provider uses now, and then it may still be running and billing: sbx-1";
const UNKNOWN = {
  en: "The provider does not know this job's sandbox. Either it was removed, or it was created with other credentials or on another Docker than the provider uses now. Then it may still be running and billing. (sbx-1)",
  zh: "提供方不认识这个任务所在的沙箱。它可能已被删除；也可能是用别的凭据、或在另一个 Docker 上创建的，那样它可能仍在运行并计费。（sbx-1）",
};
/** What a cancel writes on a job once it has destroyed a sandbox that had been stopped. */
const ANOTHER_REQUEST =
  "another request is still at work on this job or its sandbox, so this one ended nothing; try again in a few minutes";
const GIVEN_UP =
  "its sandbox had been stopped, and a cancel destroyed it before the results of this job had been collected, so its " +
  "outcome is not known and its files are lost";

function jobs(ids: string[]): Job[] {
  return ids.map((id) => task(id, { updated_at: 1_000 }) as Job);
}

/** Answers still held back; released after each test so none stays in flight. */
let heldBack: (() => void)[] = [];

function fakeService(sessions: Record<string, Job[]>, limit = 2) {
  const calls: Call[] = [];
  const holds: { matches: (call: Call) => boolean; gate: Promise<void> }[] = [];
  const service = {
    calls,
    /** Change one job's record; every write moves its `updated_at` on. */
    write(jobId: string, change: Partial<Job>): Job {
      const job = Object.values(sessions).flat().find((row) => row.job_id === jobId)!;
      Object.assign(job, change, { updated_at: job.updated_at + 1_000 });
      job.live = !ENDED.includes(job.status);
      job.terminal = !job.live;
      return { ...job };
    },
    /** Newest first, `limit` rows; the cursor names the last row's position. */
    list(fid: string, state: string, cursor: string): Reply {
      const all = sessions[fid] || [];
      const from = cursor ? Number(cursor.slice(1)) + 1 : 0;
      const matching = all
        .map((job, position) => ({ job, position }))
        .filter(({ job, position }) => position >= from && (state !== "live" || job.live));
      const rows = matching.slice(0, limit);
      const more = matching.length > limit;
      return {
        body: {
          tasks: rows.map(({ job }) => ({ ...job })),
          live_count: rows.filter(({ job }) => job.live).length,
          polled: false,
          total_live_count: all.filter((job) => job.live).length,
          has_more: more,
          next_cursor: more ? "c" + rows[rows.length - 1]!.position : null,
        },
      };
    },
    /** What the two actions answer; an Error is a request that never came back. */
    act(_verb: Verb, _jobId: string): Reply | Error {
      return { status: 404, body: { error: "no such job", code: "not_found" } };
    },
    /** Hold back the answer of the next request that matches. */
    hold(matches: (call: Call) => boolean): () => void {
      let release!: () => void;
      const gate = new Promise<void>((resolve) => {
        release = resolve;
      });
      holds.push({ matches, gate });
      heldBack.push(release);
      return release;
    },
    posts: () => calls.filter((call) => call.method === "POST").map((call) => call.path),
    listings: () =>
      calls.filter((call) => call.method === "GET" && LISTING.test(call.path)).map((call) => call.path),
  };
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      const call: Call = {
        path: String(url).replace(/^.*\/api\/v1/, ""),
        method: init?.method || "GET",
        body: init?.body ? JSON.parse(String(init.body)) : undefined,
      };
      calls.push(call);
      const listing = call.method === "GET" ? LISTING.exec(call.path) : null;
      const action = call.method === "POST" ? ACTION.exec(call.path) : null;
      const query = new URLSearchParams(listing?.[2] || "");
      const reply: Reply | Error = listing
        ? service.list(listing[1]!, query.get("state") || "all", query.get("cursor") || "")
        : action
          ? service.act(action[3] as Verb, action[2]!)
          : { status: 404, body: { error: "missing" } };
      // The bytes are written now; a later change to the record is not in them.
      const bytes =
        reply instanceof Error
          ? ""
          : typeof reply.body === "string"
            ? reply.body
            : JSON.stringify(reply.body);
      const held = holds.findIndex((hold) => hold.matches(call));
      if (held >= 0) await holds.splice(held, 1)[0]!.gate;
      if (reply instanceof Error) throw reply;
      const status = reply.status ?? 200;
      return { ok: status >= 200 && status < 300, status, text: async () => bytes };
    }),
  );
  return service;
}

type Service = ReturnType<typeof fakeService>;
const isPost = (call: Call) => call.method === "POST";
const isListing = (call: Call) => call.method === "GET" && LISTING.test(call.path);

const refreshed = (service: Service, jobId: string, change: Partial<Job>): Reply => ({
  body: { ...service.write(jobId, change), polled: true },
});
/** A refresh that the job's host did not answer: the record, and nothing newer. */
const unanswered = (service: Service, jobId: string, change: Partial<Job> = {}): Reply => ({
  body: { ...service.write(jobId, change), polled: false },
});
const cancelled = (service: Service, jobId: string): Reply => ({
  body: {
    outcome: "cancel_confirmed",
    task: service.write(jobId, { status: "cancelled", termination_reason: "user_cancelled" }),
  },
});
const unconfirmed = (service: Service, jobId: string, reason?: string): Reply => ({
  status: 202,
  body: {
    outcome: "cancel_indeterminate",
    ...(reason ? { reason } : {}),
    hint: CANCEL_NOTE,
    task: service.write(jobId, { reason: CANCEL_NOTE }),
  },
});
/** A cancel that ended nothing, and left a note on the job that says why, or could not. */
const heldOff = (service: Service, note: string, hint = note): Reply => ({
  status: 202,
  body: {
    outcome: "cancel_indeterminate",
    reason: "receipt_unconfirmed",
    hint,
    task: service.write("job-1", { reason: note }),
  },
});
const alreadyEnded = (service: Service, jobId: string, status = "succeeded"): Reply => ({
  status: 409,
  body: {
    outcome: "already_terminal",
    error: "the job already reached a terminal state",
    code: "already_terminal",
    status: 409,
    task: service.write(jobId, { status }),
  },
});
const refused = (status: number, code: string, error: string): Reply => ({
  status,
  body: { error, code },
});

function every(node: FakeEl, matches: (node: FakeEl) => boolean): FakeEl[] {
  return [...(matches(node) ? [node] : []), ...node.children.flatMap((child) => every(child, matches))];
}

/** The remote-task panel on screen, after the repaints that were asked for. */
function panelNow(): FakeEl {
  runFrames();
  const [panel] = every(timelineRoot!, (node) => node.classList.contains("compute-panel"));
  if (!panel) throw new Error("the remote-task panel is not on screen");
  return panel;
}

function rowOf(jobId: string): FakeEl | undefined {
  return every(panelNow(), (node) => node.classList.contains("compute-task")).find((row) =>
    every(row, (node) => node.classList.contains("compute-task-id")).some((id) => id.text === jobId),
  );
}

function buttonOf(verb: Verb, jobId: string, within = panelNow()): FakeEl | undefined {
  return every(within, (node) => node.dataset.focusKey === `compute-${verb}:${jobId}`)[0];
}

/** Every row on screen: the job, the state it shows, then refresh and cancel. */
function shown(): string[] {
  return every(panelNow(), (node) => node.classList.contains("compute-task")).map((row) => {
    const id = every(row, (node) => node.classList.contains("compute-task-id"))[0]!.text;
    const state = /status-(\S+)/.exec(row.className)![1];
    const buttons = (["refresh", "cancel"] as const).map((verb) => {
      const button = buttonOf(verb, id, row);
      return button ? (button.disabled ? "off" : "on") : "-";
    });
    return [id, state, ...buttons].join(" ");
  });
}

/** The data behind the panel: the pages read last, also when a later read failed. */
function heldData(): ComputeTasks {
  const view = S.computeTasks as ComputeTasksView;
  return view.status === "ok" ? view.data : view.stale!.data;
}

function click(node: FakeEl | null | undefined): void {
  if (!node) throw new Error("no such control on screen");
  if (node.disabled) return; // a browser sends no click to a disabled button
  node.onclick!();
}

const settle = async () => {
  for (let turn = 0; turn < 8; turn += 1) await flush();
};

/** Switch the UI language as the app does: new words, then a repaint. */
async function speak(lang: "en" | "zh"): Promise<void> {
  await setLang(lang);
  relabelActionTimeline();
}

let hints: { text: string; warning: boolean }[] = [];

/** Load the first page under a filter and, when asked, the pages after it. */
async function open(filter: ComputeTaskFilter, pages = 1): Promise<void> {
  await loadComputeTasks(S.currentId);
  if (filter === "live") click(findAction(panelNow(), "compute-filter-live"));
  await settle();
  for (let page = 1; page < pages; page += 1) {
    click(findAction(panelNow(), "compute-load-more"));
    await settle();
  }
}

describe("a refresh or a cancel updates the row it was for", () => {
  const ORIGINAL = ["job-1", "job-2", "job-3", "job-4", "job-5", "job-6"];

  beforeEach(async () => {
    hints = [];
    dialog.asked = [];
    dialog.answer = () => true;
    statusLine = new FakeEl("div");
    vi.stubGlobal("hint", (text: string, warning?: boolean) => {
      // The real one says "Error" before a warning.
      statusLine!.textContent = text && warning ? errorPrefix() + text : text;
      hints.push({ text, warning: !!warning });
    });
    timelineRoot = new FakeEl("div");
    await setLang("en");
    renderActionTimeline();
  });
  afterEach(async () => {
    heldBack.splice(0).forEach((release) => release());
    await settle();
    await setLang("en");
  });

  const OUTCOMES: {
    name: string;
    verb: Verb;
    act: (service: Service, jobId: string) => Reply;
    /** The end state the answer proves, or "" when it proves none. */
    ended: string;
  }[] = [
    {
      name: "a refresh that finds it finished",
      verb: "refresh",
      act: (service, jobId) => refreshed(service, jobId, { status: "succeeded" }),
      ended: "succeeded",
    },
    { name: "a confirmed cancel", verb: "cancel", act: cancelled, ended: "cancelled" },
    {
      name: "a cancel the remote did not confirm",
      verb: "cancel",
      act: (service, jobId) => unconfirmed(service, jobId, "remote_unreachable"),
      ended: "",
    },
    {
      name: "a cancel of a job that had finished by itself",
      verb: "cancel",
      act: (service, jobId) => alreadyEnded(service, jobId),
      ended: "succeeded",
    },
  ];

  for (const filter of ["all", "live"] as const) {
    for (const outcome of OUTCOMES) {
      it(`${outcome.name}, for a job on page two of "${filter}"`, async () => {
        const service = fakeService({ f: jobs(ORIGINAL) });
        await open(filter, 2);
        const above = ["job-1 running on on", "job-2 running on on"];
        const below = "job-4 running on on";
        expect(shown()).toEqual([...above, "job-3 running on on", below]);
        const listings = service.listings().length;
        service.act = (_verb, jobId) => outcome.act(service, jobId);
        // Held so that the row is seen before the list has been read again.
        const release = service.hold(isListing);

        click(buttonOf(outcome.verb, "job-3"));
        await settle();

        const target =
          outcome.ended === ""
            ? ["job-3 running on off"]
            : filter === "live"
              ? []
              : [`job-3 ${outcome.ended} - -`];
        const expected = [...above, ...target, below];
        expect(shown()).toEqual(expected);
        // The rows on screen are counted again; the session's total is the
        // service's own number and waits for its next answer.
        const running = outcome.ended ? 3 : 4;
        expect(heldData().live_count).toBe(running);
        expect(heldData().total_live_count).toBe(6);
        expect(textOf(panelNow())).toContain(computeRecordsT("compute.recordsTotalLive", 6));
        expect(heldData().next_cursor).toBe("c3");

        release();
        await settle();

        // Once more, now that the first page has been read again.
        const rows = expected.map((row) => row.replace("on off", "on on"));
        expect(shown()).toEqual(rows);
        expect(heldData().live_count).toBe(running);
        expect(heldData().total_live_count).toBe(outcome.ended ? 5 : 6);
        expect(textOf(panelNow())).toContain(
          computeRecordsT("compute.recordsTotalLive", outcome.ended ? 5 : 6),
        );
        // One request for the action, one read of the list, nothing resent.
        expect(service.posts()).toHaveLength(1);
        expect(service.listings()).toHaveLength(listings + 1);

        // Paging goes on after the last row shown.
        expect(heldData().next_cursor).toBe("c3");
        click(findAction(panelNow(), "compute-load-more"));
        await settle();
        expect(service.listings().at(-1)).toContain("cursor=c3");
        expect(shown()).toEqual([...rows, "job-5 running on on", "job-6 running on on"]);
        expect(findAction(panelNow(), "compute-load-more")).toBeNull();
      });
    }
  }

  it("counts the rows again at once where the service gives no session total", async () => {
    const service = fakeService({ f: jobs(["job-1", "job-2"]) });
    const list = service.list;
    service.list = (fid, state, cursor) => {
      const { total_live_count: _absent, ...body } = list(fid, state, cursor).body as Record<string, unknown>;
      return { body };
    };
    await open("all");
    expect(textOf(panelNow())).toContain("2 in flight on this page");
    service.act = (_verb, jobId) => cancelled(service, jobId);
    service.hold(isListing);
    click(buttonOf("cancel", "job-1"));
    await settle();
    expect(textOf(panelNow())).toContain("1 in flight on this page");
  });

  it("keeps a job whose remote cannot be reached, and says it may be billing", async () => {
    const service = fakeService({ f: jobs(ORIGINAL) });
    await open("live", 2);
    service.act = (_verb, jobId) => refreshed(service, jobId, { status: "unknown" });
    click(buttonOf("refresh", "job-3"));
    await settle();
    expect(shown()).toContain("job-3 unknown on on");
    expect(textOf(rowOf("job-3"))).toContain("may still be running and billing");
    expect(textOf(rowOf("job-1"))).not.toContain("may still be running and billing");
    await speak("zh");
    expect(textOf(rowOf("job-3"))).toContain("可能仍在运行并计费");
    expect(textOf(rowOf("job-1"))).not.toContain("可能仍在运行并计费");
  });

  // -------------------------------------------------------------------------
  // Answers that arrive late
  // -------------------------------------------------------------------------

  /** Hold the read that comes before every list reread, so an old one lands first. */
  async function slowReread(service: Service, fid: string): Promise<() => void> {
    S.currentId = fid;
    const release = service.hold((call) => call.path === "/frames/" + fid);
    void isChildFrame(fid);
    await flush();
    return release;
  }

  for (const filter of ["all", "live"] as const) {
    for (const pages of [1, 2]) {
      it(`a first page asked for before the cancel cannot bring it back in "${filter}", ${pages} loaded`, async () => {
        const fid = `early-${filter}-${pages}`;
        const service = fakeService({ [fid]: jobs(["job-1", "job-2", "job-3"].slice(0, pages + 1)) });
        const reread = await slowReread(service, fid);
        await open(filter, pages);
        // The page on its way also says something new about job-1, which shows
        // that it was used and not dropped.
        service.write("job-1", { status: "unknown" });
        const lateList = service.hold(isListing);
        const old = loadComputeTasks(fid);
        service.act = (_verb, jobId) => cancelled(service, jobId);
        click(buttonOf("cancel", "job-2"));
        await settle();
        lateList();
        await old;
        const expected = [
          "job-1 unknown on on",
          ...(filter === "all" ? ["job-2 cancelled - -"] : []),
          ...(pages === 2 ? ["job-3 running on on"] : []),
        ];
        expect(shown()).toEqual(expected);
        expect(heldData().live_count).toBe(pages);
        reread();
        await settle();
        expect(shown()).toEqual(expected);
        expect(heldData().total_live_count).toBe(pages);
      });
    }

    it(`a next page asked for before the cancel cannot bring it back in "${filter}"`, async () => {
      const fid = "later-" + filter;
      const service = fakeService({ [fid]: jobs(["job-1", "job-2", "job-3"]) });
      const list = service.list;
      // A page may repeat a row that the page before it already holds.
      service.list = (of, state, cursor) => {
        const reply = list(of, state, cursor) as { body: { tasks: Job[] } };
        const repeated = list(of, "all", "") as { body: { tasks: Job[] } };
        if (cursor) reply.body.tasks.unshift(repeated.body.tasks[1]!);
        return reply;
      };
      const reread = await slowReread(service, fid);
      await open(filter);
      const latePage = service.hold(isListing);
      click(findAction(panelNow(), "compute-load-more"));
      await flush();
      service.act = (_verb, jobId) => cancelled(service, jobId);
      click(buttonOf("cancel", "job-2"));
      await settle();
      latePage();
      await settle();
      const expected = [
        "job-1 running on on",
        ...(filter === "all" ? ["job-2 cancelled - -"] : []),
        // From the late page, which was therefore used and not dropped.
        "job-3 running on on",
      ];
      expect(shown()).toEqual(expected);
      reread();
      await settle();
      expect(shown()).toEqual(expected);
    });
  }

  it("a page asked for before a refresh answered does not undo what it found", async () => {
    const service = fakeService({ undo: jobs(["job-1", "job-2", "job-3"]) });
    const reread = await slowReread(service, "undo");
    await open("all", 2);
    const lateList = service.hold(isListing);
    const old = loadComputeTasks("undo");
    service.act = (_verb, jobId) => refreshed(service, jobId, { status: "unknown" });
    click(buttonOf("refresh", "job-2"));
    await settle();
    lateList();
    await old;
    expect(shown()).toEqual(["job-1 running on on", "job-2 unknown off on", "job-3 running on on"]);
    reread();
    await settle();
    expect(shown()[1]).toBe("job-2 unknown on on");
  });

  // One page of "In flight" is read as a whole, so a job that ended is not in
  // it any more; with two pages its row is kept, and left out when drawn.
  const LISTS: { filter: ComputeTaskFilter; pages: number; jobId: string }[] = [
    { filter: "all", pages: 2, jobId: "job-3" },
    { filter: "live", pages: 2, jobId: "job-3" },
    { filter: "live", pages: 1, jobId: "job-2" },
  ];
  /** The row as it must stand once the job has ended: gone under "In flight". */
  const rowsOf = (jobId: string) => shown().filter((row) => row.startsWith(jobId + " "));

  for (const { filter, pages, jobId } of LISTS) {
    const where = `${pages} loaded of "${filter}"`;
    for (const late of [
      { name: "answers 'running'", reply: (service: Service) => refreshed(service, jobId, { status: "running" }) },
      { name: "fails", reply: () => refused(502, "refresh_failed", "remote compute refresh failed") },
      { name: "never answers", reply: () => new TypeError("Failed to fetch") },
    ]) {
      it(`a refresh that ${late.name} after the cancel was confirmed is too late to matter, ${where}`, async () => {
        const service = fakeService({ f: jobs(ORIGINAL) });
        await open(filter, pages);
        service.act = (verb, id) => (verb === "refresh" ? late.reply(service) : cancelled(service, id));
        const lateRefresh = service.hold(isPost);
        click(buttonOf("refresh", jobId));
        await flush();
        click(buttonOf("cancel", jobId));
        await settle();
        const ended = filter === "all" ? [`${jobId} cancelled - -`] : [];
        expect(rowsOf(jobId)).toEqual(ended);
        lateRefresh();
        await settle();
        expect(rowsOf(jobId)).toEqual(ended);
        expect(heldData().live_count).toBe(filter === "live" && pages === 1 ? 2 : 3);
        expect(hints).toEqual([{ text: computeRecordsT("compute.cancelled", jobId), warning: false }]);
      });
    }

    for (const late of [
      { name: "an unconfirmed cancel", reply: (service: Service) => unconfirmed(service, jobId, "remote_unreachable") },
      { name: "a 503", reply: () => refused(503, "compute_record_unavailable", "unavailable") },
      { name: "a lost connection", reply: () => new TypeError("Failed to fetch") },
    ]) {
      it(`${late.name} does not question an end that a refresh has shown meanwhile, ${where}`, async () => {
        const service = fakeService({ f: jobs(ORIGINAL) });
        await open(filter, pages);
        // Its bytes are written now, while the job is still running.
        service.act = () => late.reply(service);
        const answered = service.hold(isPost);
        click(buttonOf("cancel", jobId));
        await settle();
        service.act = (_verb, id) => refreshed(service, id, { status: "succeeded" });
        click(buttonOf("refresh", jobId));
        await settle();
        const row = filter === "all" ? [`${jobId} succeeded - -`] : [];
        expect(rowsOf(jobId)).toEqual(row);
        answered();
        await settle();
        expect(rowsOf(jobId)).toEqual(row);
        const ended = { text: `Job ${jobId} has ended: completed.`, warning: false };
        expect(hints).toEqual([ended, ended]);
      });
    }
  }

  it("an answer older than the list read while it was on its way does not replace the row", async () => {
    const service = fakeService({ f: jobs(ORIGINAL) });
    await open("all");
    service.act = (_verb, jobId) => refreshed(service, jobId, {});
    const lateRefresh = service.hold(isPost);
    click(buttonOf("refresh", "job-1"));
    await flush();
    service.write("job-1", { status: "unknown" });
    await loadComputeTasks("f");
    expect(shown()[0]).toBe("job-1 unknown off on");
    const next = service.hold(isListing);
    lateRefresh();
    await settle();
    expect(shown()[0]).toBe("job-1 unknown off on");
    next();
    await settle();
    expect(shown()[0]).toBe("job-1 unknown on on");
  });

  it("a list read later wins even when the service's clock was set back", async () => {
    const service = fakeService({ f: jobs(ORIGINAL) });
    await open("all");
    const list = service.list;
    service.list = (fid, state, cursor) => {
      const reply = list(fid, state, cursor) as { body: { tasks: Job[] } };
      reply.body.tasks[0] = { ...reply.body.tasks[0]!, status: "unknown", updated_at: 10 };
      return reply;
    };
    await loadComputeTasks("f");
    expect(shown()[0]).toBe("job-1 unknown on on");
  });

  // -------------------------------------------------------------------------
  // What is said, by outcome and language
  // -------------------------------------------------------------------------

  const SAID: {
    name: string;
    verb: Verb;
    reply: (service: Service) => Reply | Error;
    warning: boolean;
    en: string;
    zh: string;
  }[] = [
    {
      name: "200, cancelled",
      verb: "cancel",
      reply: (service) => cancelled(service, "job-1"),
      warning: false,
      en: "The remote confirmed that job job-1 is no longer running. It is recorded as cancelled.",
      zh: "远端已确认远程任务 job-1 不再运行，记录为已取消。",
    },
    {
      name: "202, the remote is unreachable",
      verb: "cancel",
      reply: (service) => unconfirmed(service, "job-1", "remote_unreachable"),
      warning: true,
      en: "The remote could not be reached, so the cancellation of job job-1 was not confirmed. The job may still be running and billing. Refresh it later, or stop it on the remote itself.",
      zh: "联系不上远端，远程任务 job-1 的取消未获确认，任务可能仍在运行并计费。请稍后刷新，或直接在远端停止它。",
    },
    {
      name: "202, the provider cannot cancel",
      verb: "cancel",
      reply: (service) => unconfirmed(service, "job-1", "provider_cancel_unsupported"),
      warning: true,
      en: "The compute provider does not support cancelling job job-1 from here. The job may still be running and billing. Stop it in the provider's own console.",
      zh: "运行远程任务 job-1 的计算服务不支持从这里取消，任务可能仍在运行并计费。请到该计算服务自己的控制台停止它。",
    },
    {
      name: "202, the remote did not say that it stopped",
      verb: "cancel",
      reply: (service) => unconfirmed(service, "job-1", "receipt_unconfirmed"),
      warning: true,
      en: "The remote did not confirm that job job-1 has stopped. The job may still be running and billing. Refresh it later, or stop it on the remote itself.",
      zh: "远端没有确认远程任务 job-1 已停止，任务可能仍在运行并计费。请稍后刷新，或直接在远端停止它。",
    },
    ...["a_reason_added_later", undefined].map((reason) => ({
      name: `202, reason ${reason}`,
      verb: "cancel" as const,
      reply: (service: Service) => unconfirmed(service, "job-1", reason),
      warning: true,
      en: "The cancellation of job job-1 was not confirmed. The job may still be running and billing. Refresh it later, or stop it on the remote itself.",
      zh: "远程任务 job-1 的取消未获确认，任务可能仍在运行并计费。请稍后刷新，或直接在远端停止它。",
    })),
    {
      // The job can end while the kill is failing: the answer is 202, and the
      // record in it already says how the job ended.
      name: "202, but the job ended meanwhile",
      verb: "cancel",
      reply: (service) => ({
        status: 202,
        body: {
          outcome: "cancel_indeterminate",
          reason: "receipt_unconfirmed",
          task: service.write("job-1", { status: "succeeded" }),
        },
      }),
      warning: false,
      en: "Job job-1 has ended: completed.",
      zh: "远程任务 job-1 已结束：已完成。",
    },
    ...(["succeeded", "cancelled"] as const).map((status) => ({
      // The row has no buttons any more, so this is the only place that says it.
      name: `202, ${status} before, and its sandbox may still bill`,
      verb: "cancel" as const,
      reply: (service: Service) => ({
        status: 202,
        body: {
          outcome: "cancel_indeterminate",
          reason: "sandbox_unconfirmed",
          hint: "its sandbox may still be billing",
          task: service.write("job-1", { status }),
        },
      }),
      warning: true,
      en: `Job job-1 had already ended (${status === "succeeded" ? "completed" : "cancelled"}), but it was not confirmed that its sandbox is gone. The sandbox may still be billing. Look for it in the provider's own console, and stop it there if it is still running.`,
      zh: `远程任务 job-1 此前已结束（${status === "succeeded" ? "已完成" : "已取消"}），但没有确认它的沙箱已经销毁，沙箱可能仍在计费。请到该计算服务自己的控制台查看，如果它还在运行，就在那里停止它。`,
    })),
    {
      // Somebody who stops it in the console, as they are told above, loses those files.
      name: "202, over before, and its sandbox was kept for the files of another job",
      verb: "cancel",
      reply: (service) => ({
        status: 202,
        body: {
          outcome: "cancel_indeterminate",
          reason: "sandbox_unconfirmed",
          hint:
            "the sandbox may still be billing: it was kept, because another job in it has finished and its files could " +
            "not be collected; refresh that one to try again, or cancel it to give its files up: job-2",
          task: service.write("job-1", { status: "succeeded" }),
        },
      }),
      warning: true,
      en: "Job job-1 had already ended (completed). Its sandbox was kept and may still be billing, because another job in it has finished and its files could not be fetched. Refresh that job to try again, or cancel it to give its files up. (job-2) After that, look for the sandbox in the provider's own console, and stop it there if it is still running.",
      zh: "远程任务 job-1 此前已结束（已完成）。它的沙箱没有销毁，可能仍在计费，因为同一沙箱里的另一个任务已经跑完，但文件没能收回。刷新那个任务可以重试；取消那个任务，就会放弃它的文件。（job-2）之后请到该计算服务自己的控制台查看，如果沙箱还在运行，就在那里停止它。",
    },
    {
      name: "202, over before, and another request is at work on its sandbox",
      verb: "cancel",
      reply: (service) => ({
        status: 202,
        body: {
          outcome: "cancel_indeterminate",
          reason: "sandbox_unconfirmed",
          hint:
            "the sandbox may still be billing: it was not destroyed, because another request is still at work on it; " +
            "read the list of jobs again in a few minutes",
          task: service.write("job-1", { status: "succeeded" }),
        },
      }),
      warning: true,
      en: "Job job-1 had already ended (completed). Its sandbox was not destroyed and may still be billing, because another request is still at work on it. Look at this list again in a few minutes. After that, look for the sandbox in the provider's own console, and stop it there if it is still running.",
      zh: "远程任务 job-1 此前已结束（已完成）。它的沙箱没有销毁，可能仍在计费，因为另一个请求还在处理它。请几分钟后再看这个列表。之后请到该计算服务自己的控制台查看，如果沙箱还在运行，就在那里停止它。",
    },
    {
      name: "202, over on record only, for nobody could ask about its sandbox",
      verb: "cancel",
      reply: (service) => ({
        status: 202,
        body: {
          outcome: "cancel_indeterminate",
          reason: "sandbox_unconfirmed",
          hint: "its sandbox may still be billing",
          task: service.write("job-1", { status: "failed", reason: SANDBOX_UNKNOWN }),
        },
      }),
      warning: true,
      en: "Job job-1 is now over on record only. The provider does not know this job's sandbox. Either it was removed, or it was created with other credentials or on another Docker than the provider uses now. Then it may still be running and billing. (sbx-1)",
      zh: "远程任务 job-1 只在记录上了结了。提供方不认识这个任务所在的沙箱。它可能已被删除；也可能是用别的凭据、或在另一个 Docker 上创建的，那样它可能仍在运行并计费。（sbx-1）",
    },
    {
      name: "202, the job is over and its files did not come",
      verb: "cancel",
      reply: (service) => ({
        status: 202,
        body: {
          outcome: "cancel_indeterminate",
          reason: "remote_unreachable",
          hint: "harvest pending: scp: connection reset",
          task: service.write("job-1", { reason: "harvest pending: scp: connection reset" }),
        },
      }),
      warning: true,
      en: "Job job-1 has ended on the remote, but its files could not be fetched, so nothing was cancelled. Refresh it to try again, or cancel it again to give the files up. (scp: connection reset)",
      zh: "远程任务 job-1 在远端已经结束，但文件没能收回，所以没有取消。刷新会重试；再取消一次则放弃这些文件。（scp: connection reset）",
    },
    {
      name: "202, its files are in a sandbox that was stopped",
      verb: "cancel",
      reply: (service) => heldOff(service, "harvest pending: " + SANDBOX_STOPPED),
      warning: true,
      en: `Job job-1 has ended on the remote, but its files could not be fetched, so nothing was cancelled. Refresh it to try again, or cancel it again to give the files up. (${STOPPED.en})`,
      zh: `远程任务 job-1 在远端已经结束，但文件没能收回，所以没有取消。刷新会重试；再取消一次则放弃这些文件。（${STOPPED.zh}）`,
    },
    {
      name: "202, its sandbox was stopped, and that was news",
      verb: "cancel",
      reply: (service) => heldOff(service, SANDBOX_STOPPED),
      warning: true,
      en: `Job job-1 was not cancelled. ${STOPPED.en}`,
      zh: `远程任务 job-1 没有被取消。${STOPPED.zh}`,
    },
    {
      name: "202, the provider does not know its sandbox, and that was news",
      verb: "cancel",
      reply: (service) => heldOff(service, SANDBOX_UNKNOWN),
      warning: true,
      en: `Job job-1 was not cancelled. ${UNKNOWN.en} Cancel the job again to end every job of that sandbox on record.`,
      zh: `远程任务 job-1 没有被取消。${UNKNOWN.zh}再次取消这个任务，会在记录上了结那个沙箱里的所有任务。`,
    },
    // The record goes on saying what to do. To cancel the job is part of that, and has just failed.
    ...[SANDBOX_STOPPED, SANDBOX_UNKNOWN, "harvest pending: stream reset"].map((note) => ({
      name: `202, and the provider did not destroy the sandbox of a job on record as "${note.slice(0, 40)}"`,
      verb: "cancel" as const,
      reply: (service: Service) =>
        heldOff(
          service,
          note,
          "the provider did not confirm that the sandbox of this job was destroyed, so it may still be there; cancel " +
            "the job again later, or remove the sandbox with the provider's own tools",
        ),
      warning: true,
      en: "Job job-1 was not cancelled. The provider did not confirm that its sandbox was destroyed, so the sandbox may still be there. Cancel the job again later, or remove the sandbox with the provider's own tools.",
      zh: "远程任务 job-1 没有被取消。提供方没有确认沙箱已经销毁，所以沙箱可能还在。请稍后再取消一次，或者用提供方自己的工具删除它。",
    })),
    {
      name: "202, while another request was at work on a sandbox that was stopped",
      verb: "cancel",
      reply: (service) => heldOff(service, SANDBOX_STOPPED, ANOTHER_REQUEST),
      warning: true,
      en: "Job job-1 was not cancelled. Another request is still at work on this job or its sandbox, so this one ended nothing. Try again in a few minutes.",
      zh: "远程任务 job-1 没有被取消。另一个请求还在处理这个任务或它的沙箱，所以这一次没有结束任何任务。请几分钟后再试。",
    },
    {
      name: "202, held back for the files of another job",
      verb: "cancel",
      reply: (service) =>
        heldOff(
          service,
          "nothing was cancelled, because another job in the same sandbox had finished and its files could not be " +
            "collected; refresh that one to try again, or cancel once more to give its files up: job-2",
        ),
      warning: true,
      en: "Job job-1 was not cancelled. Another job in the same sandbox has finished, but its files could not be fetched, so a cancel ended nothing. Refresh that job to try again, or cancel this one once more to give its files up. (job-2)",
      zh: "远程任务 job-1 没有被取消。同一沙箱里的另一个任务已经跑完，但它的文件没能收回，所以取消没有结束任何任务。刷新那个任务可以重试；再取消一次这个任务，就会放弃它的文件。（job-2）",
    },
    {
      name: "202, while another request was at work",
      verb: "cancel",
      reply: (service) => heldOff(service, ANOTHER_REQUEST),
      warning: true,
      en: "Job job-1 was not cancelled. Another request is still at work on this job or its sandbox, so this one ended nothing. Try again in a few minutes.",
      zh: "远程任务 job-1 没有被取消。另一个请求还在处理这个任务或它的沙箱，所以这一次没有结束任何任务。请几分钟后再试。",
    },
    {
      // It had not ended before: this cancel has destroyed what was left of it.
      name: "409, given up with the sandbox that had been stopped",
      verb: "cancel",
      reply: (service) => ({
        status: 409,
        body: {
          outcome: "already_terminal",
          error: "the job already reached a terminal state",
          code: "already_terminal",
          task: service.write("job-1", { status: "failed", reason: GIVEN_UP, termination_reason: "no_exit_code" }),
        },
      }),
      warning: false,
      en: "Job job-1 was given up. Its sandbox had been stopped, and a cancel destroyed it before this job's results were collected. How the job ended is not known, and its files are lost.",
      zh: "远程任务 job-1 已放弃。它的沙箱此前已经停了，取消又把沙箱销毁，而这个任务的结果还没有收回：结局未知，文件已经丢失。",
    },
    {
      name: "409, completed",
      verb: "cancel",
      reply: (service) => alreadyEnded(service, "job-1", "succeeded"),
      warning: false,
      en: "Job job-1 had already ended (completed), so it was not cancelled.",
      zh: "远程任务 job-1 此前已结束（已完成），所以没有被取消。",
    },
    {
      name: "409, failed",
      verb: "cancel",
      reply: (service) => alreadyEnded(service, "job-1", "failed"),
      warning: false,
      en: "Job job-1 had already ended (failed), so it was not cancelled.",
      zh: "远程任务 job-1 此前已结束（失败），所以没有被取消。",
    },
    {
      name: "409, timed out",
      verb: "cancel",
      reply: (service) => alreadyEnded(service, "job-1", "timed_out"),
      warning: false,
      en: "Job job-1 had already ended (timed out), so it was not cancelled.",
      zh: "远程任务 job-1 此前已结束（已超时），所以没有被取消。",
    },
    {
      name: "409, cancelled before",
      verb: "cancel",
      reply: (service) => alreadyEnded(service, "job-1", "cancelled"),
      warning: false,
      en: "Job job-1 had already been cancelled earlier.",
      zh: "远程任务 job-1 此前已经取消。",
    },
    ...(["cancel", "refresh"] as const).flatMap((verb) => [
      {
        name: `404 for a ${verb}`,
        verb,
        reply: () => refused(404, "not_found", "no such job job-1"),
        warning: true,
        en: "No usable record of job job-1 was found. That does not mean the job has stopped. Check it on the remote itself.",
        zh: "找不到远程任务 job-1 的可用记录，这不代表任务已经停止。请直接在远端查看。",
      },
      {
        name: `503 for a ${verb}`,
        verb,
        reply: () =>
          refused(503, "compute_record_unavailable", "compute task records are temporarily unavailable"),
        warning: true,
        en: "Job job-1 cannot be checked right now. It may still be running and billing. Try again later.",
        zh: "暂时无法核实远程任务 job-1，任务可能仍在运行并计费。请稍后再试。",
      },
    ]),
    {
      name: "a refresh that finds it finished",
      verb: "refresh",
      reply: (service) => refreshed(service, "job-1", { status: "failed" }),
      warning: false,
      en: "Job job-1 has ended: failed.",
      zh: "远程任务 job-1 已结束：失败。",
    },
    {
      name: "a cancel that no answer came to",
      verb: "cancel",
      reply: () => new TypeError("Failed to fetch"),
      warning: true,
      en: "The cancellation of job job-1 was not confirmed. The job may still be running and billing. Refresh it later, or stop it on the remote itself.",
      zh: "远程任务 job-1 的取消未获确认，任务可能仍在运行并计费。请稍后刷新，或直接在远端停止它。",
    },
    {
      name: "a refresh that no answer came to",
      verb: "refresh",
      reply: () => new TypeError("Failed to fetch"),
      warning: true,
      en: "The state of job job-1 was not confirmed. The job may still be running and billing. Refresh it again later.",
      zh: "远程任务 job-1 的状态未获确认，任务可能仍在运行并计费。请稍后再次刷新。",
    },
  ];

  for (const said of SAID) {
    for (const lang of ["en", "zh"] as const) {
      it(`says it in ${lang}: ${said.name}`, async () => {
        const service = fakeService({ f: jobs(ORIGINAL) });
        await setLang(lang);
        await open("all");
        service.act = () => said.reply(service);
        click(buttonOf(said.verb, "job-1"));
        await settle();
        expect(hints).toEqual([{ text: said[lang], warning: said.warning }]);
        expect(service.posts()).toHaveLength(1);
      });
    }
  }

  it("does not say that nothing was cancelled when the sandbox ended another job", async () => {
    const service = fakeService({ f: jobs(["job-1", "job-2"]) }, 20);
    // The job had finished and was collected. Then its sandbox was destroyed, and
    // the other job with it.
    service.act = () => {
      service.write("job-2", { status: "cancelled", termination_reason: "sandbox_destroyed" });
      return alreadyEnded(service, "job-1", "succeeded");
    };
    await open("all");
    click(buttonOf("cancel", "job-1"));
    await settle();
    await loadComputeTasks("f");
    const said = () => [hints.at(-1)!.text, textOf(rowOf("job-2"))];
    expect(said()[0]).toBe("Job job-1 had already ended (completed), so it was not cancelled.");
    expect(said()[1]).toContain("a cancel was requested for another job in it");
    expect(said().join(" ")).not.toMatch(/nothing was cancelled|another job in it was cancelled/);
    await speak("zh");
    expect(said()[1]).toContain("可能是有人要求取消同一沙箱里的另一个任务");
    expect(said().join(" ")).not.toMatch(/没有取消任何任务|可能是取消了/);
  });

  it.each([
    {
      name: "the sandbox was stopped",
      reason: SANDBOX_STOPPED,
      asks: [
        "Cancel this remote job? Its sandbox was stopped, and what its jobs left is still in there. Cancelling destroys the sandbox with everything in it and ends every job in it. To keep their files, first start the sandbox again (docker start) and refresh this job.",
        "要取消这个远程任务吗？它的沙箱已经停了，里面各个任务留下的文件还在。取消会销毁沙箱和其中的所有文件，并结束其中的所有任务。想保留文件，请先重新启动沙箱（docker start），再刷新这个任务。",
      ],
    },
    {
      name: "the provider does not know the sandbox",
      reason: SANDBOX_UNKNOWN,
      asks: [
        "Cancel this remote job? When it was last asked, the provider did not know its sandbox. If that is still so, cancelling cannot stop anything there and only ends every job of that sandbox on record, and if the sandbox still exists, it may go on running and billing. If the provider knows it again, cancelling destroys it with every job in it.",
        "要取消这个远程任务吗？上次询问时，提供方不认识它的沙箱。如果现在还是这样，取消停不了里面的任何东西，只会在记录上了结这个沙箱里的所有任务；沙箱要是还在，可能继续运行并计费。如果提供方又认得它了，取消会销毁沙箱，并结束其中的所有任务。",
      ],
    },
  ])("asks something else before a cancel once the row says that $name", async ({ reason, asks }) => {
    const service = fakeService({ f: jobs(ORIGINAL) });
    service.write("job-1", { provider: "byoc:nvidia", reason });
    // The same of a job that waits for its files.
    service.write("job-2", { provider: "byoc:nvidia", reason: "harvest pending: " + reason });
    dialog.answer = () => false;
    await open("all");
    for (const id of ["job-1", "job-2"]) {
      click(buttonOf("cancel", id));
      await settle();
    }
    await speak("zh");
    click(buttonOf("cancel", "job-1"));
    await settle();
    expect(dialog.asked).toEqual([asks[0], asks[0], asks[1]]);
    expect(service.posts()).toEqual([]);
  });

  it.each([
    {
      provider: "ssh:lab",
      asks: [
        "Cancel this remote job? If the remote does not confirm, it may still be running and billing.",
        "要取消这个远程任务吗？如果远端没有确认，任务可能仍在运行并计费。",
      ],
    },
    {
      // The provider's jobs share a sandbox, and the page does not know which others are in it.
      provider: "byoc:modal",
      asks: [
        "Cancel this remote job? This destroys its sandbox, so any other job in there ends too. Jobs that have already finished are collected first. If the remote does not confirm, the sandbox may still be running and billing.",
        "要取消这个远程任务吗？取消会销毁它所在的沙箱，里面的其他任务也会随之结束；已经跑完的任务会先收回结果。如果远端没有确认，沙箱可能仍在运行并计费。",
      ],
    },
  ])("asks in the UI language before cancelling a job on $provider", async ({ provider, asks }) => {
    const service = fakeService({ f: jobs(ORIGINAL) });
    service.write("job-1", { provider });
    dialog.answer = () => false;
    await open("all");
    click(buttonOf("cancel", "job-1"));
    await settle();
    await speak("zh");
    click(buttonOf("cancel", "job-1"));
    await settle();
    expect(dialog.asked).toEqual(asks);
    expect(buttonOf("cancel", "job-1")!.title).toBe("取消远程任务");
  });

  it("shows each state, and what the service itself writes on a row, in the UI language", async () => {
    const rows = jobs(["job-1", "job-2", "job-3", "job-4", "job-5", "job-6", "job-7", "job-8", "job-9"]);
    const states = [
      "queued",
      "staging",
      "submitted",
      "running",
      "succeeded",
      "failed",
      "timed_out",
      "cancelled",
      "paused",
    ];
    const service = fakeService({ f: rows }, 20);
    states.forEach((status, at) => service.write(rows[at]!.job_id, { status }));
    service.write("job-4", { reason: CANCEL_NOTE });
    service.write("job-6", { reason: "exit code 137" });
    service.write("job-8", { termination_reason: "user_cancelled" });
    service.write("job-9", { termination_reason: "constructor" });
    await open("all");
    const words = () =>
      every(panelNow(), (node) => node.classList.contains("timeline-status")).map((word) => word.text);
    expect(words()).toEqual([
      "queued",
      "preparing",
      "submitted",
      "running",
      "completed",
      "failed",
      "timed out",
      "cancelled",
      "paused",
    ]);
    expect(textOf(rowOf("job-4"))).toContain("may still be running and billing");
    expect(textOf(rowOf("job-8"))).toContain("Cancelled on request.");
    await speak("zh");
    expect(words()).toEqual([
      "排队中",
      "准备中",
      "已提交",
      "运行中",
      "已完成",
      "失败",
      "已超时",
      "已取消",
      // A state this page has no word for is shown as the service sent it.
      "paused",
    ]);
    expect(textOf(rowOf("job-4"))).toContain("取消未获确认，任务可能仍在运行并计费");
    expect(textOf(rowOf("job-4"))).not.toContain("billing");
    expect(textOf(rowOf("job-8"))).toContain("已按请求取消。");
    expect(textOf(rowOf("job-8"))).not.toContain("user_cancelled");
    // A provider's text, and a code this page has no words for, are shown as sent.
    expect(textOf(rowOf("job-6"))).toContain("exit code 137");
    expect(textOf(rowOf("job-9"))).toContain("constructor");
    service.write("job-8", { termination_reason: "handle_closed" });
    await loadComputeTasks("f");
    expect(textOf(rowOf("job-8"))).toContain("会话释放远程计算资源时一并取消。");
    await speak("en");
    expect(textOf(rowOf("job-8"))).toContain("Cancelled when the session released its remote compute.");
    // Nobody cancelled this one: it ended with the sandbox it shared.
    service.write("job-8", { termination_reason: "sandbox_destroyed" });
    await loadComputeTasks("f");
    expect(textOf(rowOf("job-8"))).toContain("a cancel was requested for another job in it");
    await speak("zh");
    expect(textOf(rowOf("job-8"))).toContain("要求取消同一沙箱里的另一个任务");
  });

  it("a released job says that it was released, not what was written on it before", async () => {
    const service = fakeService({ f: jobs(["job-1", "job-2", "job-3"]) }, 20);
    // A record keeps what its submit ran into, and an old one any other note.
    service.write("job-1", { reason: CANCEL_NOTE });
    service.write("job-1", { status: "cancelled", termination_reason: "handle_closed" });
    // A failure writes both, and there the reason is the one to read.
    service.write("job-2", { status: "failed", reason: "exit code 137", termination_reason: "outputs_unverified" });
    service.write("job-3", {
      status: "cancelled",
      reason: "the provider did not answer",
      termination_reason: "sandbox_destroyed",
    });
    await open("all");
    expect(textOf(rowOf("job-1"))).toContain("Cancelled when the session released its remote compute.");
    expect(textOf(rowOf("job-1"))).not.toContain("may still be running");
    expect(textOf(rowOf("job-2"))).toContain("exit code 137");
    expect(textOf(rowOf("job-3"))).toContain("Ended when its sandbox was destroyed");
    expect(textOf(rowOf("job-3"))).not.toContain("did not answer");
  });

  it("a released job also says what the stop itself has written on it", async () => {
    // Without the first, it reads as if the job had certainly not ended before.
    const service = fakeService({ f: jobs(["job-1", "job-2"]) }, 20);
    service.write("job-1", {
      status: "cancelled",
      reason:
        "the provider did not answer whether this job had already ended when its sandbox was destroyed; if it had, " +
        "its exit code and its files are lost",
      termination_reason: "sandbox_destroyed",
    });
    service.write("job-2", {
      status: "cancelled",
      reason:
        "uploading its files used up the lifetime of the sandbox that was created for this job, so the job was not " +
        "started and that sandbox has been destroyed; submit it again with a longer lifetime (provider_params " +
        "timeout): sbx-1",
      termination_reason: "handle_closed",
    });
    await open("all");
    expect(textOf(rowOf("job-1"))).toContain("Whether this job had already ended is not known");
    expect(textOf(rowOf("job-2"))).toContain("Submit the job again with a longer lifetime");
    await speak("zh");
    expect(textOf(rowOf("job-1"))).toContain("不知道这个任务当时是否已经结束");
    expect(textOf(rowOf("job-2"))).toContain("重新提交");
  });

  it("says when a job was stopped for want of time in its sandbox, and what else went wrong", async () => {
    const why =
      "its sandbox was near the end of its lifetime (provider_params timeout), so the job was stopped " +
      "while its files could still be collected; the command did not fail";
    const service = fakeService({ f: jobs(["job-1", "job-2", "job-3", "job-4"]) }, 20);
    const stopped = (reason: string) => ({
      status: "timed_out",
      reason,
      termination_reason: "sandbox_deadline",
    });
    service.write("job-1", stopped(why));
    service.write("job-2", stopped(`${why}; declared outputs never arrived: model.pt`));
    service.write(
      "job-3",
      stopped(`${why}; its files could not be collected, they go with its sandbox: stream reset`),
    );
    // Its own limit needs no words beside the state.
    service.write("job-4", { status: "timed_out" });
    await open("all");
    const notes = () =>
      ["job-1", "job-2", "job-3", "job-4"].map((id) =>
        every(rowOf(id)!, (node) => node.classList.contains("compute-task-message")).map(
          (note) => note.text,
        ),
      );
    const inEnglish =
      "Its sandbox was near the end of its lifetime, so the job was stopped while its files could still be collected. The command did not fail.";
    expect(notes()).toEqual([
      [inEnglish],
      [`${inEnglish} Also: Files that were declared as outputs did not arrive: model.pt`],
      [`${inEnglish} Also: Its files could not be collected and go with its sandbox. (stream reset)`],
      [],
    ]);
    await speak("zh");
    const inChinese = "沙箱快到期了，任务被提前停止，以便收回文件。命令本身没有出错。";
    expect(notes()).toEqual([
      [inChinese],
      [`${inChinese}另外：声明为输出的文件没有收到：model.pt`],
      [`${inChinese}另外：文件没能收回，会随沙箱一起销毁。（stream reset）`],
      [],
    ]);
  });

  it("words what the service writes on a job that was already over when it was stopped", async () => {
    const gone =
      "the job had already ended and left no exit code (it was killed, or its host restarted), " +
      "so its outcome is not known; its files were not collected, ";
    const left = "they are still in its directory on the host";
    const lost = "they go with its sandbox";
    const service = fakeService({ f: jobs(["job-1", "job-2", "job-3", "job-4", "job-5", "job-6"]) }, 20);
    service.write("job-1", { reason: "harvest pending: scp: {0} connection reset" });
    const ended = (reason: string, termination_reason: string) => ({ status: "failed", reason, termination_reason });
    service.write("job-2", ended(gone + left, "no_exit_code"));
    service.write("job-3", ended(gone + lost, "no_exit_code"));
    const uncollected = "its files could not be collected, ";
    service.write("job-4", ended(`${uncollected}${left}: scp: connection reset`, "outputs_unverified"));
    service.write("job-5", ended(`${uncollected}${lost}: stream reset`, "outputs_unverified"));
    // One that nobody could stop: a refresh leaves this note as it is.
    service.write("job-6", { reason: "close could not confirm: ssh: no route to host" });
    await open("all");
    const notes = () =>
      ["job-1", "job-2", "job-3", "job-4", "job-5", "job-6"].map(
        (id) => every(rowOf(id)!, (node) => node.classList.contains("compute-task-message"))[0]!.text,
      );
    expect(notes()).toEqual([
      "The job has ended on the remote, but its files are not here yet. Refreshing tries again. Cancelling tries once more and then gives them up. (scp: {0} connection reset)",
      "The job was already gone and had left no exit code: it was killed, or its host restarted. How it ended is not known. Its files were not collected; they are still in its directory on the host.",
      "The job was already gone and had left no exit code: it was killed, or its host restarted. How it ended is not known. Its files were not collected and go with its sandbox.",
      "Its files could not be collected; they are still in its directory on the host. (scp: connection reset)",
      "Its files could not be collected and go with its sandbox. (stream reset)",
      "The stop was not confirmed; the job may still be running and billing. (ssh: no route to host)",
    ]);
    await speak("zh");
    // Only the error itself is still the remote's own words.
    expect(notes()).toEqual([
      "任务在远端已经结束，但文件还没有收回。刷新会重试；取消会再试一次，仍收不回就放弃这些文件。（scp: {0} connection reset）",
      "任务的进程此前就已经不在了，也没有留下退出码：可能被终止，或主机重启过，结局未知。文件没有收回，仍在那台主机的任务目录里。",
      "任务的进程此前就已经不在了，也没有留下退出码：可能被终止，或主机重启过，结局未知。文件没有收回，会随沙箱一起销毁。",
      "文件没能收回，仍在那台主机的任务目录里。（scp: connection reset）",
      "文件没能收回，会随沙箱一起销毁。（stream reset）",
      "停止未获确认，任务可能仍在运行并计费。（ssh: no route to host）",
    ]);
  });

  it("words why the files of a job cannot be trusted, or are not here", async () => {
    const reasons = [
      "its files could not be collected, and what it had left was not found any more: scp: connection reset",
      "its files could not be collected: harvest archive rejected: harvest exceeds the 100-file limit",
      "declared outputs never arrived: model.pt, log.txt",
      "declared outputs are not among the files that were collected, look for them on the host in: " +
        "lab:~/.openai4s-jobs/job-4 (model.pt)",
      "harvested but unreadable, so unverifiable: hpc/job-5/model.pt",
      "ssh submit rejected",
      "ssh submit produced no job acknowledgement",
    ];
    const ids = reasons.map((_, i) => `job-${i + 1}`);
    const service = fakeService({ f: jobs(ids) }, 20);
    reasons.forEach((reason, i) => service.write(ids[i]!, { status: "failed", reason }));
    await open("all");
    const notes = () =>
      ids.map((id) => every(rowOf(id)!, (node) => node.classList.contains("compute-task-message"))[0]!.text);
    expect(notes()).toEqual([
      "Its files could not be collected, and what the job had left was not found any more. (scp: connection reset)",
      "Its files could not be collected. (harvest archive rejected: harvest exceeds the 100-file limit)",
      "Files that were declared as outputs did not arrive: model.pt, log.txt",
      "Files that were declared as outputs are not among those that were collected. Look for them on the host in lab:~/.openai4s-jobs/job-4 (model.pt)",
      "Files that were collected cannot be read, so they could not be verified: hpc/job-5/model.pt",
      "The host refused this job, so it was not started.",
      "The host did not confirm that this job was started. It may be running and billing.",
    ]);
    await speak("zh");
    expect(notes()).toEqual([
      "文件没能收回，任务留下的东西后来也找不到了。（scp: connection reset）",
      "文件没能收回。（harvest archive rejected: harvest exceeds the 100-file limit）",
      "声明为输出的文件没有收到：model.pt, log.txt",
      "声明为输出的文件不在收回的文件里，请到那台主机上找：lab:~/.openai4s-jobs/job-4 (model.pt)",
      "收回的文件无法读取，因此没能核实：hpc/job-5/model.pt",
      "主机拒绝了这个任务，所以它没有启动。",
      "主机没有确认这个任务已经启动，它可能正在运行并计费。",
    ]);
  });

  it("words what became of a job whose submit broke off, and where it may be", async () => {
    const reasons = [
      "the host did not confirm that this job was started, so it may be running there: the submit got no answer within " +
        "60 seconds",
      "the host did not confirm that this job was started, so it may be running there: the connection was lost during " +
        "the submit",
      "nothing on the host shows that this job was ever started, but its submit may still arrive there; cancel it, " +
        "which keeps it from starting, before you submit it again",
      "close could not confirm: the job is still being submitted, so there is nothing to stop yet; stop it again in a " +
        "minute",
      "the ssh name of its host led to another machine than the one on which this job was started, so it may still be " +
        "running there; make the name lead to that machine, in ~/.ssh/config, and poll or cancel the job again; if " +
        "that machine is gone for good, delete this file on the host first: ~/.openai4s-jobs/.state/job-5/machine (login1)",
    ];
    const over = [
      "its host was not reached or did not answer, so this job was not started; on the computer that runs OpenAI4S, " +
        "check in a terminal that this command prints ok without asking for a password, then submit the job again: " +
        "ssh lab echo ok",
      "its host answered but could not run the submit, so this job was not started; the login shell of the account " +
        "there has to be sh, bash, dash, ksh or zsh, and has to run the command that ssh gives it",
      "neither a process nor the directory of this job was found on the host, so its exit code and its files are gone " +
        "and its outcome is not known; if its ssh name leads to another machine now, the job may still be running on " +
        "the old one",
      "its files could not be collected: its directory on the host was deleted",
      "its files could not be collected, they are still in its directory on the host: the host gave no usable answer; " +
        "on the computer that runs OpenAI4S, this command shows why: ssh lab echo ok",
    ];
    const ids = [...reasons, ...over].map((_, i) => `job-${i + 1}`);
    const service = fakeService({ f: jobs(ids) }, 20);
    reasons.forEach((reason, i) => service.write(ids[i]!, { status: "unknown", reason }));
    over.forEach((reason, i) => service.write(ids[reasons.length + i]!, { status: "failed", reason }));
    await open("all");
    // Above it, a job in an unknown state says that it may still be running and billing.
    const notes = () =>
      ids.map((id) => every(rowOf(id)!, (node) => node.classList.contains("compute-task-message")).at(-1)!.text);
    expect(notes()).toEqual([
      "The host did not confirm that this job was started. Refresh to look for it there. (the submit got no answer within 60 seconds)",
      "The host did not confirm that this job was started. Refresh to look for it there. (the connection was lost during the submit)",
      "Nothing on the host shows that this job was ever started, but its submit may still arrive there. Cancel it before you submit it again: that keeps it from starting.",
      "The stop was not confirmed; the job may still be running and billing. (the job is still being submitted, so there is nothing to stop yet; try again in a minute)",
      "The ssh name of the host led to another machine than the one this job was started on, where it may still be running and billing. Make the name lead to that machine, in ~/.ssh/config, then refresh or cancel the job again. If that machine is gone for good, first delete this file on the host: ~/.openai4s-jobs/.state/job-5/machine (login1)",
      'This job was not started: its host was not reached or did not answer. On the computer that runs OpenAI4S, run "ssh lab echo ok" in a terminal: it should print ok without asking for a password. Then submit the job again.',
      "This job was not started: its host answered but could not run the submit. The login shell of the account there has to be sh, bash, dash, ksh or zsh, and has to run the command that ssh gives it.",
      "Neither a process nor the directory of this job was found on the host. How it ended is not known, and its exit code and files are gone. If its ssh name leads to another machine now, the job may still be running on the old one.",
      "Its files could not be collected. (its directory on the host was deleted)",
      'Its files could not be collected; they are still in its directory on the host. (the host gave no usable answer; to see why, run "ssh lab echo ok" in a terminal on the computer that runs OpenAI4S)',
    ]);
    await speak("zh");
    expect(notes()).toEqual([
      "主机没有确认这个任务已经启动。刷新会去那里查找它。（提交后 60 秒内没有得到回答）",
      "主机没有确认这个任务已经启动。刷新会去那里查找它。（提交途中连接断开）",
      "主机上没有任何迹象表明这个任务启动过，但它的提交可能稍后才到达。重新提交之前请先取消它，这样它就不会再启动。",
      "停止未获确认，任务可能仍在运行并计费。（任务还在提交，暂时没有可以停止的进程，请一分钟后再试）",
      "这次 ssh 主机名连到的不是启动这个任务的那台机器，任务可能仍在那台机器上运行并计费。请在 ~/.ssh/config 里让这个名字连到那台机器，再刷新或取消。如果那台机器已经永久停用，请先在主机上删除这个文件：~/.openai4s-jobs/.state/job-5/machine (login1)",
      "这个任务没有启动：主机连接不上，或没有回答。请在运行 OpenAI4S 的电脑上打开终端执行「ssh lab echo ok」，它应当不问密码就打印 ok，然后重新提交。",
      "这个任务没有启动：它的主机有回应，但没能执行提交。那台主机上，账号的登录 shell 必须是 sh、bash、dash、ksh 或 zsh，并且要能执行 ssh 传去的命令。",
      "在主机上既没有找到这个任务的进程，也没有找到它的目录：结局未知，退出码和文件已经丢失。如果这个 ssh 主机名现在连到了另一台机器，任务可能仍在原来那台上运行。",
      "文件没能收回。（它在主机上的目录已被删除）",
      "文件没能收回，仍在那台主机的任务目录里。（主机没有给出可用的回答，要知道原因，请在运行 OpenAI4S 的电脑上打开终端执行「ssh lab echo ok」）",
    ]);
  });

  it("words what became of a job whose sandbox was stopped or is not known", async () => {
    const reasons = [
      GIVEN_UP,
      "its files could not be collected, they go with its sandbox: it had been stopped, and has been destroyed since",
      "its files could not be collected, they go with its sandbox: its sandbox could not be asked for them any more",
      "its files could not be collected, they are in its sandbox, which the provider does not know and which may " +
        "still be running and billing: sbx-1",
      ANOTHER_REQUEST,
    ];
    const ids = reasons.map((_, i) => `job-${i + 1}`);
    const service = fakeService({ f: jobs(ids) }, 20);
    reasons.forEach((reason, i) => service.write(ids[i]!, { status: i < 4 ? "failed" : "running", reason }));
    await open("all");
    const notes = () =>
      ids.map((id) => every(rowOf(id)!, (node) => node.classList.contains("compute-task-message"))[0]!.text);
    expect(notes()).toEqual([
      "Its sandbox had been stopped, and a cancel destroyed it before this job's results were collected. How the job ended is not known, and its files are lost.",
      "Its files could not be collected and go with its sandbox. (it had been stopped, and was destroyed later)",
      "Its files could not be collected and go with its sandbox. (its sandbox could not be asked for them any more)",
      "Its files could not be collected. They are in its sandbox, which the provider does not know and which may still be running and billing. (sbx-1)",
      "Another request is still at work on this job or its sandbox, so this one ended nothing. Try again in a few minutes.",
    ]);
    await speak("zh");
    expect(notes()).toEqual([
      "它的沙箱此前已经停了，取消又把沙箱销毁，而这个任务的结果还没有收回：结局未知，文件已经丢失。",
      "文件没能收回，会随沙箱一起销毁。（沙箱先是停了，后来又被销毁）",
      "文件没能收回，会随沙箱一起销毁。（已经无法再向它的沙箱取这些文件）",
      "文件没能收回：它们在沙箱里，而提供方不认识这个沙箱，它可能仍在运行并计费。（sbx-1）",
      "另一个请求还在处理这个任务或它的沙箱，所以这一次没有结束任何任务。请几分钟后再试。",
    ]);
  });

  it("does not say above a note that the job may be running when the note knows better", async () => {
    const reasons = [
      // Nobody knows whether these two run.
      "the host did not confirm that this job was started, so it may be running there: the submit got no answer within " +
        "60 seconds",
      SANDBOX_UNKNOWN,
      // Nothing of these three does.
      "uploading its files used up the lifetime of the sandbox that was created for this job, so the job was not " +
        "started; the provider did not confirm that the sandbox was destroyed, so it may still be billing; a cancel " +
        "tries that again, and then the job needs a longer lifetime (provider_params timeout): sbx-3",
      SANDBOX_STOPPED,
      "harvest pending: scp: connection reset",
    ];
    const ids = reasons.map((_, i) => `job-${i + 1}`);
    const service = fakeService({ f: jobs(ids) }, 20);
    reasons.forEach((reason, i) => service.write(ids[i]!, { status: "unknown", reason }));
    await open("all");
    const warned = () =>
      ids.map((id) => textOf(rowOf(id)).includes(computeRecordsT("compute.mayStillBill")));
    expect(warned()).toEqual([true, true, false, false, false]);
    await speak("zh");
    expect(warned()).toEqual([true, true, false, false, false]);
    for (const id of ids)
      expect(every(rowOf(id)!, (node) => node.classList.contains("compute-task-message")).at(-1)!.text).not.toMatch(/[a-z]{4,} [a-z]{4,} [a-z]{4,}/);
  });

  it("words why a job has no results when another one was in its sandbox", async () => {
    const service = fakeService({ f: jobs(["job-1", "job-2"]) }, 20);
    service.write("job-1", {
      status: "failed",
      reason: "a later job in the same sandbox cleared this one's exit code and files, so its outcome is not known: job-2",
      termination_reason: "no_exit_code",
    });
    service.write("job-2", {
      status: "running",
      reason:
        "the exit code and files in its sandbox may be those of another job, because it is not known which of them " +
        "got in there last, so nothing was collected; a cancel destroys that sandbox and ends every job in it",
    });
    await open("all");
    const notes = () =>
      ["job-1", "job-2"].map(
        (id) => every(rowOf(id)!, (node) => node.classList.contains("compute-task-message"))[0]!.text,
      );
    expect(notes()).toEqual([
      "Job job-2 came later, used the same sandbox and cleared this job's exit code and files there. How this job ended is not known.",
      "The exit code and files in its sandbox may be another job's: it is not known which of them got in there last. Nothing was collected. Cancelling destroys the sandbox and ends every job in it.",
    ]);
    await speak("zh");
    expect(notes()).toEqual([
      "后来的任务 job-2 用了同一个沙箱，清掉了这个任务的退出码和文件，这个任务的结局未知。",
      "沙箱里的退出码和文件可能属于另一个任务，因为无法确定最后送进去的是哪一个，所以没有收回。取消会销毁这个沙箱，并结束其中的所有任务。",
    ]);
  });

  it("a refresh that finds no process says what is known, and what to do, on a row that is still running", async () => {
    const service = fakeService({ f: jobs(["job-1", "job-2"]) });
    const found: Record<string, string> = {
      "job-1":
        "none of the processes recorded for this job was found on the host, and no exit code that can be read (it may " +
        "have been killed, or its host restarted), so its outcome is not known; its record says running until a cancel " +
        "is confirmed; before submitting it again, look at what it left on the host in: ~/.openai4s-jobs/job-1",
      "job-2":
        "the sandbox reports this job as over, but no exit code can be read, so its outcome is not known and its " +
        "files were not collected; the sandbox may still be billing; its record says running until a cancel is " +
        "confirmed, and a cancel destroys the sandbox with everything in it, other jobs included",
    };
    service.act = (_verb, jobId) => refreshed(service, jobId, { reason: found[jobId] });
    await open("live");
    const messages = (id: string) =>
      every(rowOf(id)!, (node) => node.classList.contains("compute-task-message")).map((node) => node.text);
    expect(messages("job-1")).toEqual([]);
    for (const id of ["job-1", "job-2"]) {
      click(buttonOf("refresh", id));
      await settle();
    }
    // Nothing was judged: the row is there, and both of its buttons still work.
    expect(shown()).toEqual(["job-1 running on on", "job-2 running on on"]);
    expect(messages("job-1")).toEqual([
      "None of the processes recorded for this job was found on the host, and no exit code can be read: it may have been killed, or the host restarted. How it ended is not known. Anything it left is on the host in ~/.openai4s-jobs/job-1; look there before you submit it again. The job stays listed as running until a cancel is confirmed.",
    ]);
    expect(messages("job-2")).toEqual([
      "The sandbox reports that this job is over, but no exit code can be read. How it ended is not known, and its files were not collected. The sandbox may still be billing. The job stays listed as running until a cancel is confirmed. A cancel destroys the sandbox: the files of this job are lost, and any other job in it ends too.",
    ]);
    await speak("zh");
    expect(messages("job-1")).toEqual([
      "记录中属于这个任务的进程，在那台主机上一个也没有找到，退出码也读不到：它可能被终止了，或主机重启过，结局未知。它留下的文件在那台主机的 ~/.openai4s-jobs/job-1 里，重新提交前先去看看。取消得到确认之前，它会一直显示为运行中。",
    ]);
    expect(messages("job-2")).toEqual([
      "沙箱报告这个任务已经结束，但读不到退出码：结局未知，文件也没有收回。沙箱可能仍在计费。取消得到确认之前，它会一直显示为运行中。取消会销毁沙箱：这个任务的文件会丢失，沙箱里的其他任务也会结束。",
    ]);
  });

  // What the service writes on a job whose host did not answer the last poll.
  const NOT_ASKED =
    "the host gave no usable answer when this job was last polled, so its state here is an older one and the job " +
    "may have ended since; on the computer that runs OpenAI4S, check in a terminal that this command prints ok " +
    "without asking for a password, then poll the job again: ssh lab echo ok";
  const NO_ANSWER = {
    en: {
      line: "Job job-1 could not be checked this time: its host gave no usable answer. The state shown here is still the earlier one. Make sure that ssh to the host works, then refresh again.",
      note: 'When this job was last checked, its host gave no usable answer, so the state shown here is an older one: the job may still be running and billing, or it may have ended. On the computer that runs OpenAI4S, run "ssh lab echo ok" in a terminal: it should print ok without asking for a password. Then refresh.',
    },
    zh: {
      line: "这次没有问到远程任务 job-1 的情况：主机没有给出可用的回答，这里显示的仍是之前的状态。请先确认能用 ssh 登录那台主机，再刷新。",
      note: "上次查询时，主机没有给出可用的回答，所以这里显示的是更早的状态：任务可能仍在运行并计费，也可能已经结束。请在运行 OpenAI4S 的电脑上打开终端执行「ssh lab echo ok」，它应当不问密码就打印 ok，然后再刷新。",
    },
  };
  const messagesOf = (id: string) =>
    every(rowOf(id)!, (node) => node.classList.contains("compute-task-message")).map((node) => node.text);

  for (const lang of ["en", "zh"] as const) {
    it(`a refresh that the host did not answer says so and leaves the state alone, in ${lang}`, async () => {
      const service = fakeService({ f: jobs(["job-1", "job-2"]) });
      await open("live");
      await speak(lang);
      service.act = (_verb, jobId) => unanswered(service, jobId, { reason: NOT_ASKED });
      for (const times of [1, 2]) {
        click(buttonOf("refresh", "job-1"));
        await settle();
        expect(hints).toEqual(Array(times).fill({ text: NO_ANSWER[lang].line, warning: true }));
        expect(shown()).toEqual(["job-1 running on on", "job-2 running on on"]);
        expect(messagesOf("job-1")).toEqual([NO_ANSWER[lang].note]);
      }
      // As soon as the host answers, neither is true any more.
      service.act = (_verb, jobId) => refreshed(service, jobId, { reason: "" });
      click(buttonOf("refresh", "job-1"));
      await settle();
      expect(statusLine!.textContent).toBe("");
      expect(messagesOf("job-1")).toEqual([]);
      expect(shown()).toEqual(["job-1 running on on", "job-2 running on on"]);
    });
  }

  it("says that the host did not answer also where the row keeps another note", async () => {
    const service = fakeService({ f: jobs(["job-1", "job-2"]) });
    service.write("job-1", { reason: "harvest pending: scp: connection reset" });
    await open("live");
    const before = messagesOf("job-1");
    expect(before[0]).toContain("The job has ended on the remote");
    service.act = (_verb, jobId) => unanswered(service, jobId);
    click(buttonOf("refresh", "job-1"));
    await settle();
    expect(hints).toEqual([{ text: NO_ANSWER.en.line, warning: true }]);
    expect(messagesOf("job-1")).toEqual(before);
  });

  it("reports how a job ended although nobody had to ask its host again", async () => {
    // The answer for a job that is over comes from its record, which is final.
    const service = fakeService({ f: jobs(["job-1", "job-2"]) });
    await open("live");
    service.act = (_verb, jobId) => unanswered(service, jobId, { status: "succeeded" });
    click(buttonOf("refresh", "job-1"));
    await settle();
    expect(hints).toEqual([{ text: "Job job-1 has ended: completed.", warning: false }]);
  });

  it("adds the service's own words to a refusal it has no sentence for, without credentials", async () => {
    const service = fakeService({ f: jobs(ORIGINAL) });
    await open("all");
    service.act = () => refused(502, "refresh_failed", "remote compute refresh failed for Bearer abc123def");
    click(buttonOf("refresh", "job-1"));
    await settle();
    expect(hints).toHaveLength(1);
    expect(hints[0]!.text).toContain("The state of job job-1 was not confirmed.");
    expect(hints[0]!.text).toContain("remote compute refresh failed for Bearer [redacted]");
    expect(hints[0]!.text).not.toContain("abc123def");
  });

  for (const refusal of [
    refused(404, "not_found", "no such job job-3"),
    refused(503, "compute_record_unavailable", "compute task records are temporarily unavailable"),
    refused(504, "", "upstream timed out"),
  ]) {
    for (const verb of ["refresh", "cancel"] as const) {
      it(`${refusal.status} for a ${verb} leaves the row and reads the list again once`, async () => {
        const service = fakeService({ f: jobs(ORIGINAL) });
        await open("live", 2);
        const before = shown();
        const listings = service.listings().length;
        service.act = () => refusal;
        click(buttonOf(verb, "job-3"));
        await settle();
        expect(shown()).toEqual(before);
        expect(service.listings()).toHaveLength(listings + 1);
        expect(service.posts()).toHaveLength(1);
        expect(hints[0]!.warning).toBe(true);
        expect(hints[0]!.text).not.toMatch(/was cancelled|has ended|already/);
      });
    }
  }

  it("a failed action does not throw away a workbench read that is still running", async () => {
    const service = fakeService({ f: jobs(ORIGINAL) });
    await open("all");
    const release = service.hold((call) => call.path.startsWith("/frames/f/action-timeline"));
    const reading = loadWorkbenchState("f", true);
    await settle();
    click(buttonOf("refresh", "job-1"));
    await settle();
    expect(hints).toHaveLength(1);
    release();
    await reading;
    expect(S._workbenchLoading).toBeNull();
  });

  // -------------------------------------------------------------------------
  // A warning that the list answers
  // -------------------------------------------------------------------------

  const NOT_CONFIRMED = "The cancellation of job job-1 was not confirmed. The job may still be running and billing. Refresh it later, or stop it on the remote itself.";
  /** The service does it and writes it down; only the answer is lost. */
  const lostAnswer = (service: Service) => (verb: Verb, jobId: string) => {
    if (verb === "cancel") cancelled(service, jobId);
    else service.write(jobId, { status: "succeeded" });
    return new TypeError("Failed to fetch");
  };

  /** A list of every job in flight that is without this one proves no end: it may be another branch's. */
  const NOT_LISTED =
    "Whether job job-1 has ended was not confirmed. It is no longer listed under In flight, so look it up under All in its session and branch. Unless it shows as ended there, it may still be running and billing.";

  const SETTLED: { filter: ComputeTaskFilter; verb: Verb; said: { text: string; warning: boolean } }[] = [
    { filter: "all", verb: "cancel", said: { text: "Job job-1 has ended: cancelled.", warning: false } },
    { filter: "all", verb: "refresh", said: { text: "Job job-1 has ended: completed.", warning: false } },
    { filter: "live", verb: "cancel", said: { text: NOT_LISTED, warning: true } },
    { filter: "live", verb: "refresh", said: { text: NOT_LISTED, warning: true } },
  ];
  for (const { filter, verb, said } of SETTLED) {
    it(`a ${verb} whose answer was lost says what "${filter}" shows of the job by then`, async () => {
      const service = fakeService({ f: jobs(["job-1", "job-2"]) });
      await open(filter);
      service.act = lostAnswer(service);
      const listed = service.hold(isListing);
      click(buttonOf(verb, "job-1"));
      await settle();
      // Said at once: the list may take long to come, or not come at all.
      expect(hints).toHaveLength(1);
      expect(hints[0]!.warning).toBe(true);
      listed();
      await settle();
      expect(rowsOf("job-1")).toEqual(filter === "live" ? [] : [expect.stringMatching(/ - -$/)]);
      expect(hints.slice(1)).toEqual([said]);
      expect(service.posts()).toHaveLength(1);
      // Said once, however often the list is read after that.
      await loadComputeTasks("f");
      expect(hints).toHaveLength(2);
      if (filter === "all") return;
      // "All" is where the sentence sends the user, and there it is known.
      click(findAction(panelNow(), "compute-filter-all"));
      await settle();
      expect(hints.slice(2)).toEqual([
        { text: `Job job-1 has ended: ${verb === "cancel" ? "cancelled" : "completed"}.`, warning: false },
      ]);
    });
  }

  it("keeps the warning until a list has been read, and then follows that list", async () => {
    const service = fakeService({ f: jobs(["job-1", "job-2"]) });
    await open("live");
    const list = service.list;
    service.list = () => refused(503, "compute_record_unavailable", "unavailable");
    service.act = lostAnswer(service);
    click(buttonOf("cancel", "job-1"));
    await settle();
    expect(hints).toEqual([{ text: NOT_CONFIRMED, warning: true }]);
    // The rows of the last good read are still there. They say nothing about now.
    service.act = () => new TypeError("Failed to fetch");
    click(buttonOf("refresh", "job-1"));
    await settle();
    expect(hints.slice(1)).toEqual([{ text: computeRecordsT("compute.refreshUnconfirmed", "job-1"), warning: true }]);
    service.list = list;
    await speak("zh");
    click(findAction(panelNow(), "compute-retry"));
    await settle();
    expect(hints.slice(2)).toEqual([
      {
        text: "远程任务 job-1 是否已结束，未获确认。「进行中」列表里已经没有它，请到它所属会话和分支的「全部」列表中查看；如果那里没有显示它已结束，任务可能仍在运行并计费。",
        warning: true,
      },
    ]);
  });

  it("keeps the warning while more jobs are in flight than the page holds", async () => {
    const service = fakeService({ f: jobs(ORIGINAL) });
    await open("live");
    // Newer jobs push the row off the first page; it is still running.
    const list = service.list;
    service.list = (fid, state, cursor) => {
      const reply = list(fid, state, cursor) as { body: { tasks: Job[] } };
      reply.body.tasks = jobs(["job-8", "job-9"]);
      return reply;
    };
    service.act = () => new TypeError("Failed to fetch");
    click(buttonOf("cancel", "job-1"));
    await settle();
    expect(shown()).toEqual(["job-8 running on on", "job-9 running on on"]);
    expect(hints).toEqual([{ text: NOT_CONFIRMED, warning: true }]);
  });

  it("does not take a job for ended because a list of every job leaves it out", async () => {
    const rows = jobs(["job-1", "job-2"]);
    const service = fakeService({ f: rows });
    await open("all");
    service.act = () => {
      rows.shift(); // the record is gone, which says nothing about the job
      return new TypeError("Failed to fetch");
    };
    click(buttonOf("cancel", "job-1"));
    await settle();
    expect(shown()).toEqual(["job-2 running on on"]);
    expect(hints).toEqual([{ text: NOT_CONFIRMED, warning: true }]);
  });

  it("does not judge a job by the list of another session", async () => {
    const service = fakeService({ f: jobs(["job-1"]), g: jobs(["job-7"]) });
    await open("live");
    service.act = () => new TypeError("Failed to fetch");
    click(buttonOf("cancel", "job-1"));
    await settle();
    // Attaching a file on the home page opens a new session without a reset.
    S.currentId = "g";
    await open("live");
    expect(shown()).toEqual(["job-7 running on on"]);
    expect(hints.map((said) => said.text)).toEqual([NOT_CONFIRMED, "In the session you left: " + NOT_CONFIRMED]);
    expect(hints.every((said) => said.warning)).toBe(true);
  });

  for (const filter of ["all", "live"] as const) {
    it(`says the same of a job in another session as "${filter}" did in its own`, async () => {
      const service = fakeService({ f: jobs(["job-1", "job-2"]), g: jobs(["job-7"]) });
      await open(filter);
      service.act = lostAnswer(service);
      click(buttonOf("cancel", "job-1"));
      await settle();
      expect(hints).toHaveLength(2);
      const { text, warning } = hints[1]!;
      expect(warning).toBe(filter === "live");
      S.currentId = "g";
      await open(filter);
      expect(shown()).toEqual(["job-7 running on on"]);
      expect(hints.slice(2)).toEqual([{ text: "In the session you left: " + text, warning }]);
    });
  }

  // The service lists the jobs of the branch that is open, and only those. No
  // list says whose jobs it has, and the branch can be changed in another window.
  for (const { name, late } of [
    { name: "sent before the change", late: true },
    { name: "sent from the old rows after it", late: false },
  ]) {
    it(`does not take a job for ended because another branch is open: a cancel ${name}`, async () => {
      const own = jobs(["job-1", "job-2"]);
      const sessions = { f: own };
      const service = fakeService(sessions);
      await open("live");
      service.act = () => new TypeError("Failed to fetch");
      const change = () => (sessions.f = jobs(["job-9"]));
      const release = service.hold(isPost);
      if (!late) change();
      click(buttonOf("cancel", "job-1"));
      await settle();
      if (late) {
        change();
        resetComputeTasks();
        await open("live");
      }
      release();
      await settle();
      expect(shown()).toEqual(["job-9 running on on"]);
      expect(statusLine!.textContent).toBe(errorPrefix() + NOT_LISTED);
      // Its own branch is open again, and there it still runs.
      sessions.f = own;
      await loadComputeTasks("f");
      expect(shown()).toEqual(["job-1 running on on", "job-2 running on on"]);
      expect(statusLine!.textContent).toBe(errorPrefix() + NOT_CONFIRMED);
      expect(hints.every((said) => said.warning)).toBe(true);
    });
  }

  it("believes a list that shows a job in flight again", async () => {
    const own = jobs(["job-1"]);
    const sessions = { f: own };
    const service = fakeService(sessions);
    await open("live");
    service.act = (_verb, jobId) => unconfirmed(service, jobId, "remote_unreachable");
    const said = { text: computeRecordsT("compute.unconfirmed.remote_unreachable", "job-1"), warning: true };
    for (let time = 1; time <= 2; time += 1) {
      click(buttonOf("cancel", "job-1"));
      await settle();
      expect(hints.at(-1)).toEqual(said);
      sessions.f = [];
      await loadComputeTasks("f");
      expect(hints.at(-1)).toEqual({ text: NOT_LISTED, warning: true });
      sessions.f = own;
      await loadComputeTasks("f");
      expect(shown()).toEqual(["job-1 running on on"]);
      expect(hints.at(-1)).toEqual(said);
    }
  });

  it("says only while the list has every job in flight that one is not listed", async () => {
    const rows = jobs(["job-1"]);
    const service = fakeService({ f: rows });
    await open("live");
    service.act = () => new TypeError("Failed to fetch");
    const [own] = rows.splice(0, 1);
    click(buttonOf("cancel", "job-1"));
    await settle();
    expect(statusLine!.textContent).toBe(errorPrefix() + NOT_LISTED);
    // Back, but on a later page than the one that is read.
    rows.push(...jobs(["job-8", "job-9"]), own!);
    await loadComputeTasks("f");
    expect(shown()).toEqual(["job-8 running on on", "job-9 running on on"]);
    expect(statusLine!.textContent).toBe(errorPrefix() + NOT_CONFIRMED);
  });

  it("does not say that a job is not listed while the list has more pages", async () => {
    const service = fakeService({ f: jobs(ORIGINAL.slice(0, 5)) });
    await open("all", 3);
    service.act = () => new TypeError("Failed to fetch");
    click(buttonOf("cancel", "job-5"));
    await settle();
    const said = errorPrefix() + NOT_CONFIRMED.replace("job-1", "job-5");
    expect(statusLine!.textContent).toBe(said);
    click(findAction(panelNow(), "compute-filter-live"));
    await settle();
    click(findAction(panelNow(), "compute-load-more"));
    await settle();
    // It ended, but its old row still counts, in place of the job that no loaded page has.
    service.write("job-1", { status: "succeeded" });
    await loadComputeTasks("f");
    expect(shown().map((row) => row.split(" ")[0])).toEqual(["job-2", "job-3", "job-1", "job-4"]);
    expect([heldData().live_count, heldData().total_live_count]).toEqual([4, 4]);
    expect(statusLine!.textContent).toBe(said);
    click(findAction(panelNow(), "compute-load-more"));
    await settle();
    expect(shown().at(-1)).toBe("job-5 running on on");
    expect(statusLine!.textContent).toBe(said);
  });

  it.each<[string, (listed: number) => number | undefined]>([
    ["does not say how many jobs are in flight", () => undefined],
    ["counts more jobs in flight than it lists", (listed) => listed + 1],
    ["counts fewer jobs in flight than it lists", (listed) => listed - 1],
  ])("does not say that a job is not listed when the service %s", async (_name, count) => {
    const rows = jobs(["job-1", "job-2", "job-3"]);
    const service = fakeService({ f: rows }, 3);
    const list = service.list;
    service.list = (fid, state, cursor) => {
      const body = list(fid, state, cursor).body as Record<string, unknown>;
      return { body: { ...body, total_live_count: count(body.total_live_count as number) } };
    };
    await open("live");
    service.act = () => {
      rows.shift();
      return new TypeError("Failed to fetch");
    };
    click(buttonOf("cancel", "job-1"));
    await settle();
    expect(shown()).toEqual(["job-2 running on on", "job-3 running on on"]);
    expect(hints).toEqual([{ text: NOT_CONFIRMED, warning: true }]);
  });

  for (const verb of ["refresh", "cancel"] as const) {
    it(`does not say where a job's end is listed when the service has no record to ${verb}`, async () => {
      const rows = jobs(["job-1", "job-2"]);
      const service = fakeService({ f: rows });
      await open("live");
      service.act = () => {
        rows.shift();
        return refused(404, "not_found", "no such job job-1");
      };
      click(buttonOf(verb, "job-1"));
      await settle();
      expect(shown()).toEqual(["job-2 running on on"]);
      expect(hints).toEqual([{ text: computeRecordsT("compute.noRecord", "job-1"), warning: true }]);
    });

    // The end is known from a later request, and the reader has moved on by the
    // time the first one fails.
    for (const place of ["session", "branch"] as const) {
      it(`does not doubt a job's end that was shown when an older ${verb} fails in another ${place}`, async () => {
        const sessions = { f: jobs(["job-1", "job-2"]), g: jobs(["job-7"]) };
        const service = fakeService(sessions);
        await open("all");
        service.act = (sent, jobId) =>
          sent === verb ? new TypeError("Failed to fetch") : lostAnswer(service)(sent, jobId);
        const late = service.hold(isPost);
        click(buttonOf(verb, "job-1"));
        await settle();
        click(buttonOf(verb === "refresh" ? "cancel" : "refresh", "job-1"));
        await settle();
        expect(hints.map((said) => said.warning)).toEqual([true, false]);
        resetComputeTasks();
        if (place === "session") S.currentId = "g";
        else sessions.f = jobs(["job-9"]);
        await open("all");
        late();
        await settle();
        expect(hints.map((said) => said.warning).slice(1)).not.toContain(true);
      });
    }
  }

  it("does not doubt a job's end that was seen between two visits to another session", async () => {
    const service = fakeService({ f: jobs(["job-1", "job-2"]), g: jobs(["job-7"]) });
    const visit = async (fid: string) => {
      resetComputeTasks();
      S.currentId = fid;
      await open("all");
    };
    await open("all");
    service.act = lostAnswer(service);
    const late = service.hold(isPost);
    click(buttonOf("cancel", "job-1"));
    await settle();
    await visit("g");
    await visit("f");
    expect(shown()[0]).toBe("job-1 cancelled - -");
    await visit("g");
    late();
    await settle();
    expect(hints).toEqual([{ text: "In the session you left: Job job-1 has ended: cancelled.", warning: false }]);
  });

  it("still says where to look when \"All\" has the job on a later page", async () => {
    const service = fakeService({ f: jobs(["job-1", "job-2", "job-3"]) });
    for (const jobId of ["job-1", "job-2"]) service.write(jobId, { status: "succeeded" });
    await open("live");
    service.act = lostAnswer(service);
    click(buttonOf("cancel", "job-3"));
    await settle();
    const said = errorPrefix() + NOT_LISTED.replace("job-1", "job-3");
    expect(statusLine!.textContent).toBe(said);
    click(findAction(panelNow(), "compute-filter-all"));
    await settle();
    expect(shown()).toEqual(["job-1 succeeded - -", "job-2 succeeded - -"]);
    expect(statusLine!.textContent).toBe(said);
    click(findAction(panelNow(), "compute-load-more"));
    await settle();
    expect(statusLine!.textContent).toBe("Job job-3 has ended: cancelled.");
  });

  it("keeps its warning about a cancel when a refresh sent before it is answered", async () => {
    const service = fakeService({ f: jobs(["job-1", "job-2"]) });
    await open("all");
    service.act = (verb, jobId) =>
      verb === "refresh" ? refreshed(service, jobId, {}) : new TypeError("Failed to fetch");
    const late = service.hold(isPost);
    click(buttonOf("refresh", "job-1"));
    await settle();
    click(buttonOf("cancel", "job-1"));
    await settle();
    late();
    await settle();
    expect(statusLine!.textContent).toBe(errorPrefix() + NOT_CONFIRMED);
    // The next refresh was sent knowing of it.
    click(buttonOf("refresh", "job-1"));
    await settle();
    expect(statusLine!.textContent).toBe("");
  });

  it("takes back its warning also when it was put in another language after the refresh was sent", async () => {
    const service = fakeService({ f: jobs(["job-1", "job-2"]) });
    await open("all");
    service.act = (verb, jobId) =>
      verb === "refresh" ? refreshed(service, jobId, {}) : new TypeError("Failed to fetch");
    click(buttonOf("cancel", "job-1"));
    await settle();
    const late = service.hold(isPost);
    click(buttonOf("refresh", "job-1"));
    await settle();
    await setLang("zh");
    await open("all");
    expect(statusLine!.textContent).toContain("job-1 的取消未获确认");
    late();
    await settle();
    expect(statusLine!.textContent).toBe("");
  });

  it("takes back its warning about a job when the next refresh of it is answered", async () => {
    const service = fakeService({ f: jobs(["job-1", "job-2"]) });
    await open("all");
    service.act = () => new TypeError("Failed to fetch");
    click(buttonOf("refresh", "job-1"));
    await settle();
    expect(statusLine!.textContent).toContain("job-1 was not confirmed");
    service.act = (_verb, jobId) => refreshed(service, jobId, {});
    click(buttonOf("refresh", "job-2"));
    await settle();
    expect(statusLine!.textContent).toContain("job-1 was not confirmed");
    click(buttonOf("refresh", "job-1"));
    await settle();
    expect(statusLine!.textContent).toBe("");
    expect(shown()).toEqual(["job-1 running on on", "job-2 running on on"]);
  });

  it("leaves the status line alone when something else stands there by then", async () => {
    const service = fakeService({ f: jobs(["job-1", "job-2"]) });
    await open("all");
    service.act = () => new TypeError("Failed to fetch");
    click(buttonOf("refresh", "job-1"));
    await settle();
    statusLine!.textContent = "Message not sent";
    service.act = (_verb, jobId) => refreshed(service, jobId, {});
    click(buttonOf("refresh", "job-1"));
    await settle();
    expect(statusLine!.textContent).toBe("Message not sent");
  });

  for (const filter of ["all", "live"] as const) {
    it(`says how a job ended when a list was read before the refresh was answered, under "${filter}"`, async () => {
      const service = fakeService({ f: jobs(["job-1", "job-2"]) });
      await open(filter);
      service.act = (_verb, jobId) => refreshed(service, jobId, { status: "failed" });
      const late = service.hold(isPost);
      click(buttonOf("refresh", "job-1"));
      await settle();
      await loadComputeTasks("f");
      expect(rowsOf("job-1")).toEqual(filter === "live" ? [] : ["job-1 failed - -"]);
      expect(hints).toEqual([]);
      late();
      await settle();
      expect(hints).toEqual([{ text: "Job job-1 has ended: failed.", warning: false }]);
    });
  }

  it("does not write over what another part of the page has said since", async () => {
    const service = fakeService({ f: jobs(["job-1", "job-2"]) });
    await open("all");
    service.act = lostAnswer(service);
    const listed = service.hold(isListing);
    click(buttonOf("cancel", "job-1"));
    await settle();
    statusLine!.textContent = "Message not sent";
    listed();
    await settle();
    expect(shown()[0]).toBe("job-1 cancelled - -");
    expect(statusLine!.textContent).toBe("Message not sent");
    expect(hints).toEqual([{ text: NOT_CONFIRMED, warning: true }]);
  });

  // -------------------------------------------------------------------------
  // Answers that cannot be used
  // -------------------------------------------------------------------------

  const UNUSABLE: { name: string; verb: Verb; reply: (service: Service) => Reply | Error }[] = [
    {
      name: "a cancel answer about another job",
      verb: "cancel",
      reply: (service) => cancelled(service, "job-4"),
    },
    {
      name: "a refresh answer about another job",
      verb: "refresh",
      reply: (service) => refreshed(service, "job-4", { status: "succeeded" }),
    },
    {
      name: "a refusal about another job",
      verb: "cancel",
      reply: (service) => alreadyEnded(service, "job-4"),
    },
    {
      name: "a cancel answer in a state this page does not know",
      verb: "cancel",
      reply: () => ({ body: { outcome: "cancel_confirmed", task: task("job-3", { status: "stopped" }) } }),
    },
    {
      name: "a refresh answer in a state this page does not know",
      verb: "refresh",
      reply: () => ({ body: task("job-3", { status: "done", live: false }) }),
    },
    {
      name: "a refresh answer without a state",
      verb: "refresh",
      reply: () => ({ body: task("job-3", { status: undefined, live: false, terminal: true }) }),
    },
    {
      name: "a confirmed cancel whose job is still running",
      verb: "cancel",
      reply: () => ({ body: { outcome: "cancel_confirmed", task: task("job-3") } }),
    },
    {
      name: "a finished job reported without its record",
      verb: "cancel",
      reply: () => ({ status: 409, body: { outcome: "already_terminal", status: 409 } }),
    },
    { name: "a cancel answer that is not JSON", verb: "cancel", reply: () => ({ body: "<html>" }) },
    { name: "an empty refresh answer", verb: "refresh", reply: () => ({ body: "" }) },
    {
      name: "a cancel whose answer never came",
      verb: "cancel",
      reply: () => new TypeError("Failed to fetch"),
    },
    {
      name: "a refresh whose answer never came",
      verb: "refresh",
      reply: () => new TypeError("Failed to fetch"),
    },
  ];

  for (const unusable of UNUSABLE) {
    it(`${unusable.name} changes no row and claims nothing`, async () => {
      const service = fakeService({ f: jobs(ORIGINAL) });
      await open("all", 2);
      const before = shown();
      const listings = service.listings().length;
      service.act = () => unusable.reply(service);
      const release = service.hold(isListing);
      click(buttonOf(unusable.verb, "job-3"));
      await settle();
      expect(shown().map((row) => row.replace("off", "on"))).toEqual(before);
      expect(hints).toHaveLength(1);
      expect(hints[0]!.warning).toBe(true);
      expect(hints[0]!.text).toContain("job-3 was not confirmed. The job may still be running and billing.");
      expect(hints[0]!.text).not.toMatch(/was cancelled|has ended|already|Failed to fetch/);
      release();
      await settle();
      expect(shown()).toEqual(before);
      // The list is read again once; the action itself is never repeated.
      expect(service.listings()).toHaveLength(listings + 1);
      expect(service.posts()).toHaveLength(1);
      expect(hints).toHaveLength(1);
    });
  }

  // -------------------------------------------------------------------------
  // Another session, another filter
  // -------------------------------------------------------------------------

  /** The job reported as cancelled, whatever this session's own record says about it. */
  const elsewhere = (jobId: string): Reply => ({
    body: { outcome: "cancel_confirmed", task: task(jobId, { status: "cancelled", live: false }) },
  });
  const VIEW_CHANGED =
    "The answer for job job-1 came back after you left its list, so the result is not confirmed here. The list under All in its session and branch shows the job.";

  it("an answer that comes back in another session leaves that session alone", async () => {
    const service = fakeService({ f: jobs(ORIGINAL), g: jobs(["job-7", "job-1"]) });
    await open("all", 2);
    service.act = (_verb, jobId) => elsewhere(jobId);
    const late = service.hold(isPost);
    click(buttonOf("cancel", "job-1"));
    await settle();
    resetComputeTasks();
    S.currentId = "g";
    await open("all");
    const listings = service.listings().length;
    const before = S.computeTasks;
    late();
    await settle();
    expect(S.computeTasks).toBe(before);
    expect(shown()).toEqual(["job-7 running on on", "job-1 running on on"]);
    expect(service.listings()).toHaveLength(listings);
    expect(hints).toEqual([{ text: VIEW_CHANGED, warning: false }]);
  });

  for (const lang of ["en", "zh"] as const) {
    it(`an unconfirmed cancel is still reported in another session, in ${lang}`, async () => {
      const service = fakeService({ f: jobs(ORIGINAL), g: [] });
      await setLang(lang);
      await open("all");
      service.act = (_verb, jobId) => unconfirmed(service, jobId, "receipt_unconfirmed");
      const late = service.hold(isPost);
      click(buttonOf("cancel", "job-1"));
      await settle();
      resetComputeTasks();
      S.currentId = "g";
      await open("all");
      late();
      await settle();
      expect(shown()).toEqual([]);
      expect(hints).toEqual([
        {
          text:
            lang === "en"
              ? "In the session you left: The remote did not confirm that job job-1 has stopped. The job may still be running and billing. Refresh it later, or stop it on the remote itself."
              : "在你离开的会话中：远端没有确认远程任务 job-1 已停止，任务可能仍在运行并计费。请稍后刷新，或直接在远端停止它。",
          warning: true,
        },
      ]);
    });
  }

  it("a sandbox that may still bill is reported in another session too", async () => {
    // "The result is not confirmed here" would hide it, and the row there has no buttons.
    const service = fakeService({ f: jobs(ORIGINAL), g: [] });
    await open("all");
    service.act = (_verb, jobId) => ({
      status: 202,
      body: {
        outcome: "cancel_indeterminate",
        reason: "sandbox_unconfirmed",
        task: service.write(jobId, { status: "succeeded" }),
      },
    });
    const late = service.hold(isPost);
    click(buttonOf("cancel", "job-1"));
    await settle();
    resetComputeTasks();
    S.currentId = "g";
    await open("all");
    late();
    await settle();
    expect(hints).toHaveLength(1);
    expect(hints[0]!.warning).toBe(true);
    expect(hints[0]!.text).toMatch(/^In the session you left: Job job-1 had already ended \(completed\), but/);
  });

  it("the same session opened again is a new view for an answer that was on its way", async () => {
    const service = fakeService({ f: jobs(ORIGINAL) });
    await open("all");
    // Reverting a branch reads this session's record again from nothing.
    service.act = (_verb, jobId) => elsewhere(jobId);
    const late = service.hold(isPost);
    click(buttonOf("cancel", "job-1"));
    await settle();
    resetComputeTasks();
    await open("all");
    const next = service.hold(isListing);
    late();
    await settle();
    expect(shown()[0]).toBe("job-1 running on off");
    expect(hints).toEqual([{ text: VIEW_CHANGED, warning: false }]);
    next();
    await settle();
    expect(shown()[0]).toBe("job-1 running on on");
  });

  it("the same list read again on the way is still the same view", async () => {
    const service = fakeService({ f: jobs(ORIGINAL) });
    await open("live", 2);
    const late = service.hold(isPost);
    service.act = (_verb, jobId) => cancelled(service, jobId);
    click(buttonOf("cancel", "job-1"));
    await settle();
    // Every finished cell reads the workbench again.
    await loadWorkbenchState("f", true);
    service.hold(isListing);
    late();
    await settle();
    expect(shown()).toEqual(["job-2 running on on", "job-3 running on on", "job-4 running on on"]);
    expect(hints).toEqual([{ text: computeRecordsT("compute.cancelled", "job-1"), warning: false }]);
  });

  it("a cancel confirmed after its session was read again updates the row", async () => {
    const service = fakeService({ f: jobs(ORIGINAL) });
    await open("all");
    let answer!: (yes: boolean) => void;
    dialog.answer = () =>
      new Promise<boolean>((resolve) => {
        answer = resolve;
      });
    click(buttonOf("cancel", "job-1"));
    await settle();
    resetComputeTasks();
    await open("all");
    // The cancel is sent only now, so its answer is the newest there is.
    service.act = (_verb, jobId) => cancelled(service, jobId);
    service.hold(isListing);
    answer(true);
    await settle();
    expect(shown()[0]).toBe("job-1 cancelled - -");
    expect(hints).toEqual([{ text: computeRecordsT("compute.cancelled", "job-1"), warning: false }]);
  });

  it("an answer that comes back under another filter is left to the list", async () => {
    const service = fakeService({ f: jobs(ORIGINAL) });
    await open("all");
    service.act = (_verb, jobId) => cancelled(service, jobId);
    const late = service.hold(isPost);
    click(buttonOf("cancel", "job-1"));
    await settle();
    // The filter changes, and its first page is still being read when the
    // answer arrives: the reread that follows must be of this filter.
    const first = service.hold(isListing);
    click(findAction(panelNow(), "compute-filter-live"));
    await flush();
    late();
    await settle();
    first();
    await settle();
    expect((S.computeTasks as ComputeTasksView).state).toBe("live");
    expect(shown()).toEqual(["job-2 running on on", "job-3 running on on"]);
    expect(service.listings().at(-1)).toContain("state=live");
    expect(hints).toEqual([{ text: VIEW_CHANGED, warning: false }]);
    expect(service.posts()).toHaveLength(1);
  });

  for (const read of ["before", "after"] as const) {
    it(`an answer that comes back ${read === "before" ? "after" : "before"} another list has shown the end says how the job ended`, async () => {
      const service = fakeService({ f: jobs(["job-1", "job-2"]) });
      await open("live");
      service.act = (_verb, jobId) => cancelled(service, jobId);
      const late = service.hold(isPost);
      click(buttonOf("cancel", "job-1"));
      await settle();
      const listed = service.hold(isListing);
      click(findAction(panelNow(), "compute-filter-all"));
      await flush();
      (read === "before" ? [listed, late] : [late, listed]).forEach((release) => release());
      await settle();
      expect(shown()[0]).toBe("job-1 cancelled - -");
      expect(hints.at(-1)).toEqual({ text: computeRecordsT("compute.cancelled", "job-1"), warning: false });
      expect(service.posts()).toHaveLength(1);
    });
  }

  it("a failure is told in the language chosen while the request was on its way", async () => {
    const service = fakeService({ f: jobs(ORIGINAL) });
    await open("all");
    service.act = () => new TypeError("Failed to fetch");
    for (const verb of ["refresh", "cancel"] as const) {
      await speak("en");
      const late = service.hold(isPost);
      click(buttonOf(verb, "job-1"));
      await settle();
      await speak("zh");
      late();
      await settle();
    }
    expect(hints.map((said) => said.text)).toEqual([
      "远程任务 job-1 的状态未获确认，任务可能仍在运行并计费。请稍后再次刷新。",
      "远程任务 job-1 的取消未获确认，任务可能仍在运行并计费。请稍后刷新，或直接在远端停止它。",
    ]);
  });

  it("a record missing in the session that was left is not said to be missing in this one", async () => {
    const service = fakeService({ f: jobs(ORIGINAL), g: [] });
    await open("all");
    service.act = () => refused(404, "not_found", "no such job job-1");
    const late = service.hold(isPost);
    click(buttonOf("cancel", "job-1"));
    await settle();
    resetComputeTasks();
    S.currentId = "g";
    await open("all");
    late();
    await settle();
    expect(hints).toEqual([
      {
        text: "In the session you left: No usable record of job job-1 was found. That does not mean the job has stopped. Check it on the remote itself.",
        warning: true,
      },
    ]);
  });

  it("the filter chosen last stays pressed while its first page is read, and can be left again", async () => {
    const service = fakeService({ f: jobs(ORIGINAL) });
    await open("all");
    const pressed = () =>
      (["all", "live"] as const).filter(
        (filter) => findAction(panelNow(), "compute-filter-" + filter)!.getAttribute("aria-pressed") === "true",
      );
    const live = service.hold(isListing);
    click(findAction(panelNow(), "compute-filter-live"));
    await flush();
    expect(pressed()).toEqual(["live"]);
    const all = service.hold(isListing);
    click(findAction(panelNow(), "compute-filter-all"));
    await flush();
    expect(pressed()).toEqual(["all"]);
    all();
    await settle();
    live();
    await settle();
    expect(pressed()).toEqual(["all"]);
    expect((S.computeTasks as ComputeTasksView).state).toBe("all");
    expect(shown()).toHaveLength(2);
  });

  // -------------------------------------------------------------------------
  // A list that cannot be read
  // -------------------------------------------------------------------------

  const BROKEN: { name: string; reply: Reply }[] = [
    { name: "503", reply: refused(503, "compute_record_unavailable", "unavailable") },
    { name: "a list that is null", reply: { body: { tasks: null, live_count: 0, has_more: false } } },
    { name: "a list that is an object", reply: { body: { tasks: {}, live_count: 0, has_more: false } } },
    { name: "no list at all", reply: { body: { live_count: 0, polled: false } } },
    { name: "an answer that is not JSON", reply: { body: "<html>" } },
  ];

  for (const broken of BROKEN) {
    it(`keeps the updated rows, marked as read earlier, after ${broken.name}`, async () => {
      const service = fakeService({ f: jobs(ORIGINAL) });
      await open("all", 2);
      // Read a while ago, so that the time shown cannot be the failure's.
      const readAt = new Date(2026, 0, 2, 3, 4, 5).getTime();
      S.computeTasks = { ...(S.computeTasks as object), at: readAt };
      service.act = (_verb, jobId) => cancelled(service, jobId);
      const list = service.list;
      service.list = () => broken.reply;
      click(buttonOf("cancel", "job-3"));
      await settle();

      expect((S.computeTasks as ComputeTasksView).status).toBe("error");
      const rows = ["job-1 running on on", "job-2 running on on", "job-3 cancelled - -", "job-4 running on on"];
      expect(shown()).toEqual(rows);
      const text = textOf(panelNow());
      expect(text).toContain(computeRecordsT("compute.recordsUnavailable"));
      expect(text).toContain(computeRecordsT("compute.recordsStale", localDateTime(readAt)));
      expect(text).not.toContain(computeRecordsT("compute.recordsNone"));

      // An action on a row shown from the earlier read updates that row too.
      service.act = (_verb, jobId) => alreadyEnded(service, jobId, "failed");
      click(buttonOf("cancel", "job-4"));
      await settle();
      expect(shown()).toEqual([...rows.slice(0, 3), "job-4 failed - -"]);

      // The next good read continues from the pages that were loaded.
      service.list = list;
      click(findAction(panelNow(), "compute-retry"));
      await settle();
      expect((S.computeTasks as ComputeTasksView).status).toBe("ok");
      expect(shown()).toEqual([...rows.slice(0, 3), "job-4 failed - -"]);
      expect(heldData().next_cursor).toBe("c3");
      expect(heldData().total_live_count).toBe(4);
    });

    it(`does not read ${broken.name} as "no tasks"`, async () => {
      const service = fakeService({ f: [] });
      service.list = () => broken.reply;
      await loadComputeTasks("f");
      const view = S.computeTasks as ComputeTasksView;
      expect(view.status).toBe("error");
      expect("stale" in view).toBe(false);
      const text = textOf(panelNow());
      expect(text).toContain(computeRecordsT("compute.recordsUnavailable"));
      expect(text).not.toContain(computeRecordsT("compute.recordsNone"));
      expect(findAction(panelNow(), "compute-retry")).not.toBeNull();
    });
  }

  it("a next page that is not a list keeps the page shown and offers it again", async () => {
    const service = fakeService({ f: jobs(ORIGINAL) });
    await open("all");
    const list = service.list;
    service.list = (fid, state, cursor) => (cursor ? { body: { tasks: "x" } } : list(fid, state, cursor));
    click(findAction(panelNow(), "compute-load-more"));
    await settle();
    expect((S.computeTasks as ComputeTasksView).status).toBe("ok");
    expect(shown()).toHaveLength(2);
    expect(textOf(panelNow())).toContain(computeRecordsT("compute.recordsLoadMoreFailed"));
    service.list = list;
    click(findAction(panelNow(), "compute-load-more"));
    await settle();
    expect(shown()).toHaveLength(4);
  });

  it("still reads a list wrapped in a payload", async () => {
    const service = fakeService({ f: jobs(["job-1"]) });
    const list = service.list;
    service.list = (fid, state, cursor) => ({ body: { payload: list(fid, state, cursor).body } });
    await loadComputeTasks("f");
    expect(shown()).toEqual(["job-1 running on on"]);
  });

  // -------------------------------------------------------------------------
  // Pages
  // -------------------------------------------------------------------------

  it("two pages become one when the first page says it is the whole list", async () => {
    const rows = jobs(ORIGINAL);
    const service = fakeService({ f: rows });
    await open("all", 2);
    expect(shown()).toHaveLength(4);
    rows.splice(1); // the other jobs are gone from this session's record
    await loadComputeTasks("f");
    expect(shown()).toEqual(["job-1 running on on"]);
    expect(heldData().next_cursor).toBeNull();
    expect(findAction(panelNow(), "compute-load-more")).toBeNull();
    // It is one page now, so the next first page replaces it.
    rows.unshift(...jobs(["job-8", "job-9"]));
    await loadComputeTasks("f");
    expect(shown()).toEqual(["job-8 running on on", "job-9 running on on"]);
    expect(heldData().next_cursor).toBe("c1");
    expect(service.posts()).toEqual([]);
  });

  const KEEPS_PAGES: { name: string; change: (body: Record<string, unknown>) => void }[] = [
    {
      name: "says there is more",
      change: () => undefined,
    },
    {
      name: "comes from a service without paging fields",
      change: (body) => {
        delete body.has_more;
        delete body.next_cursor;
        delete body.total_live_count;
      },
    },
    {
      name: "says there is no more and still names a next page",
      change: (body) => {
        body.has_more = false;
      },
    },
  ];
  for (const first of KEEPS_PAGES) {
    it(`keeps the pages below when the first page ${first.name}`, async () => {
      const service = fakeService({ f: jobs(ORIGINAL) });
      await open("all", 2);
      const list = service.list;
      service.list = (fid, state, cursor) => {
        const reply = list(fid, state, cursor);
        if (!cursor) first.change(reply.body as Record<string, unknown>);
        return reply;
      };
      await loadComputeTasks("f");
      expect(shown()).toHaveLength(4);
      expect(heldData().next_cursor).toBe("c3");
      expect(heldData().total_live_count).toBe(6);
      click(findAction(panelNow(), "compute-load-more"));
      await settle();
      expect(service.listings().at(-1)).toContain("cursor=c3");
      expect(shown()).toHaveLength(6);
    });
  }

  it("says that nothing is in flight, not that there are no tasks, once the last one has ended", async () => {
    const service = fakeService({ f: jobs(["job-1"]) });
    await open("live");
    service.act = (_verb, jobId) => cancelled(service, jobId);
    click(buttonOf("cancel", "job-1"));
    await settle();
    expect(shown()).toEqual([]);
    expect(textOf(panelNow())).toContain("No remote compute tasks in flight in this session.");
    expect(textOf(panelNow())).not.toContain(computeRecordsT("compute.recordsNone"));
    await speak("zh");
    expect(textOf(panelNow())).toContain("本会话没有进行中的远程任务。");
  });

  it("does not say that nothing is in flight beside a count that says otherwise", async () => {
    const service = fakeService({ f: jobs(["job-1"]) });
    await open("live");
    const list = service.list;
    service.act = (_verb, jobId) => cancelled(service, jobId);
    service.list = () => refused(503, "compute_record_unavailable", "unavailable");
    click(buttonOf("cancel", "job-1"));
    await settle();
    // The total is the service's own number, from before the cancel.
    expect(shown()).toEqual([]);
    expect(textOf(panelNow())).toContain("1 in flight in this session");
    expect(textOf(panelNow())).not.toContain(computeRecordsT("compute.recordsNoneLive"));
    service.list = list;
    click(findAction(panelNow(), "compute-retry"));
    await settle();
    expect(textOf(panelNow())).toContain("0 in flight in this session");
    expect(textOf(panelNow())).toContain(computeRecordsT("compute.recordsNoneLive"));
  });

  // -------------------------------------------------------------------------
  // One confirmation, one request
  // -------------------------------------------------------------------------

  it("a double click asks once and sends one cancel", async () => {
    const service = fakeService({ f: jobs(ORIGINAL) });
    await open("all");
    service.act = (_verb, jobId) => unconfirmed(service, jobId);
    const answers: ((yes: boolean) => void)[] = [];
    dialog.answer = () => new Promise<boolean>((resolve) => answers.push(resolve));
    const button = buttonOf("cancel", "job-1")!;
    click(button);
    click(button);
    await settle();
    expect(dialog.asked).toHaveLength(1);
    // Every dialog that was opened is confirmed, one after the other.
    for (const yes of answers) {
      yes(true);
      await settle();
    }
    expect(service.posts()).toHaveLength(1);
    expect(service.calls.filter(isPost)[0]!.body).toEqual({ confirm: true });
    // A later click is a new question, and declining it sends nothing.
    dialog.answer = () => false;
    click(buttonOf("cancel", "job-1"));
    await settle();
    expect(dialog.asked).toHaveLength(2);
    expect(service.posts()).toHaveLength(1);
  });

  it("a second click on a refresh that is on its way sends nothing", async () => {
    const service = fakeService({ f: jobs(ORIGINAL) });
    await open("all");
    service.act = (_verb, jobId) => refreshed(service, jobId, {});
    const answered = service.hold(isPost);
    const button = buttonOf("refresh", "job-1")!;
    click(button);
    click(button);
    await loadComputeTasks("f");
    expect(shown().slice(0, 2)).toEqual(["job-1 running off on", "job-2 running on on"]);
    click(buttonOf("refresh", "job-1"));
    await settle();
    expect(service.posts()).toHaveLength(1);
    answered();
    await settle();
    expect(shown()[0]).toBe("job-1 running on on");
    expect(hints).toEqual([]);
  });

  it("gives the button back when the action is over, also while the list cannot be read", async () => {
    const service = fakeService({ f: jobs(ORIGINAL) });
    await open("all");
    service.list = () => refused(503, "compute_record_unavailable", "unavailable");
    await loadComputeTasks("f");
    expect(shown()[0]).toBe("job-1 running on on");
    // Over before the next repaint: the same button is still there.
    click(buttonOf("refresh", "job-1"));
    await settle();
    expect(shown()[0]).toBe("job-1 running on on");
    // Repainted on the way: another button has taken its place.
    const answered = service.hold(isPost);
    click(buttonOf("refresh", "job-1"));
    const reading = service.hold(isListing);
    void loadComputeTasks("f");
    await settle();
    expect(shown()[0]).toBe("job-1 running off on");
    reading();
    await settle();
    expect(shown()[0]).toBe("job-1 running off on");
    answered();
    await settle();
    expect(shown()[0]).toBe("job-1 running on on");
  });

  it("a repaint does not give a job on its way a working button", async () => {
    const service = fakeService({ f: jobs(ORIGINAL) });
    await open("all");
    service.act = (_verb, jobId) => unconfirmed(service, jobId);
    let answer!: (yes: boolean) => void;
    dialog.answer = () =>
      new Promise<boolean>((resolve) => {
        answer = resolve;
      });
    const asked = buttonOf("cancel", "job-1")!;
    click(asked);
    await settle();
    // Another read of the list replaces every row, and so every button,
    // while the question is open.
    await loadComputeTasks("f");
    const redrawn = buttonOf("cancel", "job-1")!;
    expect(redrawn).not.toBe(asked);
    click(redrawn);
    await settle();
    expect(dialog.asked).toHaveLength(1);
    const answered = service.hold(isPost);
    answer(true);
    await settle();
    // Not repainted yet, so this button still looks like it works.
    expect(redrawn.disabled).toBe(false);
    click(redrawn);
    await settle();
    expect(dialog.asked).toHaveLength(1);
    expect(shown().slice(0, 2)).toEqual(["job-1 running on off", "job-2 running on on"]);
    // And once more while the request is on its way.
    await loadComputeTasks("f");
    expect(shown().slice(0, 2)).toEqual(["job-1 running on off", "job-2 running on on"]);
    click(buttonOf("cancel", "job-1"));
    await settle();
    expect(dialog.asked).toHaveLength(1);
    expect(service.posts()).toHaveLength(1);
    answered();
    await settle();
    expect(shown()[0]).toBe("job-1 running on on");
  });
});

// SYNC-21: the context layers ("System Prompt", "Tool Schemas" …), their
// "active" / "empty", the recovery card's status and "Turn" read as English
// in the Chinese UI.
describe("Timeline words in the UI language", () => {
  beforeEach(() => vi.unstubAllGlobals());
  afterEach(async () => {
    await setLang("en");
  });

  it("names server enums it knows, and shows an unknown one as sent", async () => {
    await setLang("zh");
    expect(workbenchWord("wb.layer.", "system_prompt")).toBe("系统提示词");
    expect(workbenchWord("wb.layer.", "wire_state")).toBe("协议状态");
    expect(workbenchWord("wb.status.", "empty")).toBe("空");
    expect(workbenchWord("wb.recovery.", "active")).toBe("可用");
    expect(workbenchWord("wb.recovery.", "something_new")).toBe("something_new");
    expect(timelineT("timeline.turn.collapse", "t-1", 4, "1.7 s")).toBe("收起回合 t-1，4 条当前可见记录，总耗时 1.7 s");
    await setLang("en");
    expect(workbenchWord("wb.layer.", "tool_schemas")).toBe("Tool schemas");
    expect(workbenchWord("wb.recovery.", "active")).toBe("active");
  });
});
