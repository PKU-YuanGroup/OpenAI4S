import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("preact/hooks", () => ({
  useRef: (initial: unknown) => ({ current: initial }),
  useEffect: () => undefined,
}));

// What the panel's Stop asks and says: the dialog's text, and the line under the composer.
const ui = vi.hoisted(() => ({
  answer: (): boolean | Promise<boolean> => false,
  dialogs: [] as string[],
  hints: [] as Array<[string, boolean]>,
}));
vi.mock("../chrome/dialog", () => ({
  askConfirm: async (text: string) => {
    ui.dialogs.push(text);
    return ui.answer();
  },
  askText: async () => null,
  showNotice: async () => undefined,
}));
vi.mock("../sessions/chrome", async (original) => ({
  ...(await original<typeof import("../sessions/chrome")>()),
  hint: (text?: string | null, err?: boolean) => void ui.hints.push([text || "", err === true]),
}));

// The dock mounts the panel with Preact; the wiring test only needs to see it asked.
const mountCompute = vi.hoisted(() => vi.fn());
vi.mock("./index", async (original) => ({
  ...(await original<typeof import("./index")>()),
  mountCompute,
}));

import { LANG, setLang, t } from "../../i18n/runtime";
import { currentId } from "../../stores/session";
import { queueRefusalText } from "../chrome/queue-refusal";
import { handleKernelStatus } from "../notebook/kernel";
import { turnDone } from "../send/turn";
import { KernelCard, MonitorBody, SessionBlock } from "./ComputePanel";
import { openKernelMonitor } from "./index";
import { ComputeSummary, summaryText } from "./Summary";
import { computeCount, computeT } from "./copy";
import {
  formatBytes,
  groupKernels,
  kernelMonitor,
  kernelMonitorError,
  parseMonitor,
  readStopReceipt,
  refreshKernelMonitor,
  resetKernelMonitor,
  sparklinePoints,
  stopSessionKernels,
  stoppingSessions,
} from "./monitor";

type VNode = { type?: unknown; props?: Record<string, unknown> & { children?: unknown } };

function textOf(node: unknown): string {
  if (node == null || typeof node === "boolean") return "";
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(textOf).join("");
  const vnode = node as VNode;
  if (typeof vnode.type === "function") return textOf((vnode.type as (p: unknown) => unknown)(vnode.props || {}));
  return textOf(vnode.props?.children);
}

function find(node: unknown, test: (n: VNode) => boolean): VNode | null {
  if (Array.isArray(node)) {
    for (const child of node) {
      const hit = find(child, test);
      if (hit) return hit;
    }
    return null;
  }
  if (!node || typeof node !== "object") return null;
  const vnode = node as VNode;
  if (typeof vnode.type === "function") return find((vnode.type as (p: unknown) => unknown)(vnode.props || {}), test);
  if (test(vnode)) return vnode;
  return find(vnode.props?.children, test);
}

const MIB = 1024 * 1024;

function row(over: Record<string, unknown> = {}) {
  return {
    key: "gen-1",
    frame_id: "f-1",
    session_title: "Clustering run",
    project_id: "p-1",
    project_name: "Atlas",
    language: "python",
    generation_id: "gen-1",
    state: "idle",
    turn_running: false,
    idle_s: 125,
    cells_run: 12,
    last_cell: { cell_index: 12, title: "Fit k-means", code: "model = fit(x)", status: "ok", at: 1 },
    can_stop: true,
    rss_bytes: 412 * MIB,
    cpu_percent: 85.4,
    process_count: 1,
    growing: false,
    history: [
      { t: 1, rss: 400 * MIB, cpu: null },
      { t: 2, rss: 412 * MIB, cpu: 85.4 },
    ],
    ...over,
  };
}

function view(kernels: unknown[]) {
  return {
    sampled_at: 1,
    sampler: "ps",
    host: { cpu_count: 18, memory_total_bytes: 48 * 1024 * MIB, disk: { total_bytes: 500 * 1024 * MIB, free_bytes: 120 * 1024 * MIB } },
    kernels,
    totals: { kernels: kernels.length, rss_bytes: 0 },
  };
}

beforeEach(() => {
  resetKernelMonitor();
});

describe("G-72 kernel monitor data", () => {
  it("reads the route defensively and recomputes the totals", () => {
    const parsed = parseMonitor(view([row(), { key: "" }, row({ key: "gen-2", rss_bytes: 100 * MIB, history: "x" })]))!;
    expect(parsed.kernels.map((k) => k.key)).toEqual(["gen-1", "gen-2"]);
    expect(parsed.kernels[1]!.history).toEqual([]);
    expect(parsed.totals).toEqual({ kernels: 2, rss_bytes: 512 * MIB });
    expect(parseMonitor({ error: "x" })).toBeNull();
  });

  it("groups kernels by project, then session", () => {
    const parsed = parseMonitor(
      view([
        row(),
        row({ key: "gen-r", language: "r" }),
        row({ key: "gen-3", frame_id: "f-2", session_title: "QC" }),
        row({ key: "gen-4", frame_id: "f-9", project_id: "p-2", project_name: "Other" }),
      ]),
    )!;
    const groups = groupKernels(parsed.kernels);
    expect(groups.map((g) => g.project_id)).toEqual(["p-1", "p-2"]);
    expect(groups[0]!.sessions.map((s) => [s.frame_id, s.kernels.length])).toEqual([
      ["f-1", 2],
      ["f-2", 1],
    ]);
  });

  it("formats sizes and draws a sparkline only from two points", () => {
    expect(formatBytes(null)).toBe("—");
    expect(formatBytes(412 * MIB)).toBe("412.0 MB");
    expect(formatBytes(1.5 * 1024 * MIB)).toBe("1.5 GB");
    expect(sparklinePoints([5], 10, 10)).toBe("");
    expect(sparklinePoints([0, 10], 10, 10)).toBe("0.0,10.0 10.0,0.0");
  });

  it("keeps the last answer when a read fails, and says why", async () => {
    await refreshKernelMonitor(async () => view([row()]));
    expect(kernelMonitor.value?.kernels).toHaveLength(1);
    await refreshKernelMonitor(async () => {
      throw new Error("HTTP 500");
    });
    expect(kernelMonitor.value?.kernels).toHaveLength(1);
    expect(kernelMonitorError.value).toBe("HTTP 500");
  });

  it("stops a session once at a time and reports a refusal", async () => {
    let release: (receipt: unknown) => void = () => undefined;
    const post = vi.fn(() => new Promise<unknown>((resolve) => (release = resolve)));
    const first = stopSessionKernels("f-1", post);
    expect(stoppingSessions.value.has("f-1")).toBe(true);
    expect(await stopSessionKernels("f-1", post)).toEqual({ kind: "busy" });
    release(stopReceipt());
    expect(await first).toEqual({ kind: "stopped", cancelled: 2 });
    expect(stoppingSessions.value.has("f-1")).toBe(false);
    expect(post).toHaveBeenCalledTimes(1);
    // As `api` reports the server's 403: the status is what makes it a refusal.
    const refused = await stopSessionKernels("f-1", async () => {
      throw Object.assign(new Error("only the session owner or an admin may control its kernel"), { status: 403 });
    });
    expect(refused).toEqual({ kind: "refused", error: "only the session owner or an admin may control its kernel" });
    expect(stoppingSessions.value.has("f-1")).toBe(false);
  });

  it("an answer with no body does not confirm a stop", async () => {
    const post = vi.fn(async () => undefined);
    expect(await stopSessionKernels("f-1", post)).toEqual({ kind: "unconfirmed" });
    expect(post).toHaveBeenCalledTimes(1);
  });

  const httpError = (status: number) => Object.assign(new Error("no"), { status });
  it.each<[string, Error, unknown]>([
    ["a 400", httpError(400), { kind: "refused", error: "no" }],
    ["a 409", httpError(409), { kind: "refused", error: "no" }],
    ["a 499", httpError(499), { kind: "refused", error: "no" }],
    ["a 500", httpError(500), { kind: "unconfirmed" }],
    ["a 504", httpError(504), { kind: "unconfirmed" }],
    ["a timeout", new DOMException("The operation timed out.", "TimeoutError"), { kind: "unconfirmed" }],
    ["an answer that was cut off", new SyntaxError("Unexpected end of JSON input"), { kind: "unconfirmed" }],
  ])("tells a refusal from a lost answer (%s)", async (_name, error, outcome) => {
    const post = vi.fn(async () => {
      throw error;
    });
    expect(await stopSessionKernels("f-1", post)).toEqual(outcome);
    expect(post).toHaveBeenCalledTimes(1);
    expect(stoppingSessions.value.has("f-1")).toBe(false);
  });
});

/** The daemon's answer to a stop with two executions queued behind the running one. */
function stopReceipt(over: Record<string, unknown> = {}) {
  return { ok: true, state: "stopped", frame_id: "f-1", cancelled_queued: ["exec-a", "exec-b"], ...over };
}

describe("what a stop's answer proves", () => {
  it.each([
    ["two queued items", stopReceipt(), { kind: "stopped", cancelled: 2 }],
    ["one queued item", stopReceipt({ cancelled_queued: ["exec-a"] }), { kind: "stopped", cancelled: 1 }],
    ["an empty queue", stopReceipt({ cancelled_queued: [] }), { kind: "stopped", cancelled: 0 }],
    ["no list", stopReceipt({ cancelled_queued: undefined }), { kind: "stopped_uncounted" }],
    ["a null list", stopReceipt({ cancelled_queued: null }), { kind: "stopped_uncounted" }],
    ["a number for the list", stopReceipt({ cancelled_queued: 2 }), { kind: "stopped_uncounted" }],
    ["a string for the list", stopReceipt({ cancelled_queued: "exec-a" }), { kind: "stopped_uncounted" }],
    ["an id that is not a string", stopReceipt({ cancelled_queued: ["exec-a", 7] }), { kind: "stopped_uncounted" }],
    ["an empty id", stopReceipt({ cancelled_queued: ["exec-a", ""] }), { kind: "stopped_uncounted" }],
    ["a repeated id", stopReceipt({ cancelled_queued: ["exec-a", "exec-a"] }), { kind: "stopped_uncounted" }],
    ["no resident kernel", stopReceipt({ state: "none", cancelled_queued: [] }), { kind: "none" }],
    ["another session", stopReceipt({ frame_id: "f-2" }), { kind: "unconfirmed" }],
    ["another session with no kernel", stopReceipt({ frame_id: "f-2", state: "none" }), { kind: "unconfirmed" }],
    ["no session", stopReceipt({ frame_id: undefined }), { kind: "unconfirmed" }],
    ["ok: false", stopReceipt({ ok: false }), { kind: "unconfirmed" }],
    ["ok that is not true", stopReceipt({ ok: "true" }), { kind: "unconfirmed" }],
    ["no state", stopReceipt({ state: undefined }), { kind: "unconfirmed" }],
    ["a state it does not know", stopReceipt({ state: "stopping" }), { kind: "unconfirmed" }],
    ["an array", [stopReceipt()], { kind: "unconfirmed" }],
    ["a page of HTML", "<html>Bad gateway</html>", { kind: "unconfirmed" }],
    ["an empty answer", null, { kind: "unconfirmed" }],
    ["nothing", undefined, { kind: "unconfirmed" }],
  ])("%s", (_name, body, outcome) => {
    expect(readStopReceipt(body, "f-1")).toEqual(outcome);
  });
});

describe("the panel's Stop", () => {
  const stops: unknown[] = [];
  let reads = 0;
  let answer: () => Response | Promise<Response>;
  let before = LANG;

  const json = (body: unknown, status = 200) => () => new Response(JSON.stringify(body), { status });
  const settle = () => new Promise((resolve) => setTimeout(resolve, 5));
  const session = (over: Record<string, unknown> = {}) =>
    groupKernels(parseMonitor(view([row(over)]))!.kernels)[0]!.sessions[0]!;
  const stopButton = (over: Record<string, unknown> = {}) =>
    find(SessionBlock({ session: session(over) }), (n) => n.props?.["data-action"] === "stop-session-kernels")!;
  const clickStop = (over: Record<string, unknown> = {}) => (stopButton(over).props!.onClick as () => void)();

  beforeEach(async () => {
    before = LANG;
    await setLang("zh");
    ui.answer = () => true;
    ui.dialogs.length = 0;
    ui.hints.length = 0;
    stops.length = 0;
    reads = 0;
    answer = json(stopReceipt());
    vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
      if (String(url).endsWith("/kernels/monitor/stop")) {
        stops.push(JSON.parse(String(init?.body)));
        return answer();
      }
      expect(String(url)).toMatch(/\/kernels\/monitor$/);
      reads += 1;
      return new Response(JSON.stringify(view([])));
    });
  });

  afterEach(async () => {
    vi.unstubAllGlobals();
    await setLang(before);
  });

  it("says before it is confirmed what stops, what is cancelled and what is kept", async () => {
    ui.answer = () => false;
    for (const [lang, name, facts] of [
      ["zh", "「Clustering run」", ["停止正在执行的智能体回合或单元", "取消排队中的消息和单元", "重新启动内核后也不会再执行", "清空内存中的变量", "会话、Notebook 和文件都保留"]],
      ["en", "“Clustering run”", ["stops the agent turn or cell that is running", "cancels queued messages and cells", "will not run after a restart", "clears the variables in memory", "session, Notebook and files are kept"]],
    ] as const) {
      await setLang(lang);
      ui.dialogs.length = 0;
      clickStop();
      await settle();
      expect(ui.dialogs).toHaveLength(1);
      for (const fact of [name, ...facts]) expect(ui.dialogs[0]).toContain(fact);
      // The queue can change while the dialog is open: no count is promised.
      expect(ui.dialogs[0]).not.toMatch(/\d/);
    }
    // `turn_running` is also true for the user's own cell, so the text does not depend on it.
    clickStop({ turn_running: true });
    await settle();
    expect(ui.dialogs[1]).toBe(ui.dialogs[0]);
  });

  const zhUnconfirmed = "「Clustering run」的停止结果未确认，请先查看内核状态，再决定是否重新停止。";
  const enUnconfirmed = "Stop not confirmed for “Clustering run”. Check its kernels' status before you stop them again.";
  const zhUncounted = "已停止「Clustering run」的内核，取消的排队项数未知。";
  const enUncounted = "Stopped the kernels of “Clustering run”; how many queued items were cancelled is not known.";
  it.each<[string, () => Response | Promise<Response>, string, string, boolean]>([
    [
      "two queued items",
      json(stopReceipt()),
      "已停止「Clustering run」的内核，取消了 2 项排队中的工作。",
      "Stopped the kernels of “Clustering run”; 2 queued items were cancelled.",
      false,
    ],
    [
      "one queued item",
      json(stopReceipt({ cancelled_queued: ["exec-a"] })),
      "已停止「Clustering run」的内核，取消了 1 项排队中的工作。",
      "Stopped the kernels of “Clustering run”; 1 queued item was cancelled.",
      false,
    ],
    [
      "an empty queue",
      json(stopReceipt({ cancelled_queued: [] })),
      "已停止「Clustering run」的内核，取消了 0 项排队中的工作。",
      "Stopped the kernels of “Clustering run”; 0 queued items were cancelled.",
      false,
    ],
    ["no count", json(stopReceipt({ cancelled_queued: undefined })), zhUncounted, enUncounted, false],
    ["a count that is not a list", json(stopReceipt({ cancelled_queued: 2 })), zhUncounted, enUncounted, false],
    ["a repeated id", json(stopReceipt({ cancelled_queued: ["exec-a", "exec-a"] })), zhUncounted, enUncounted, false],
    ["an empty id", json(stopReceipt({ cancelled_queued: ["exec-a", ""] })), zhUncounted, enUncounted, false],
    [
      "no resident kernel",
      json(stopReceipt({ state: "none", cancelled_queued: [] })),
      "「Clustering run」没有运行中的内核。",
      "“Clustering run” has no kernel running.",
      false,
    ],
    ["another session's receipt", json(stopReceipt({ frame_id: "f-2" })), zhUnconfirmed, enUnconfirmed, true],
    ["no state", json(stopReceipt({ state: undefined })), zhUnconfirmed, enUnconfirmed, true],
    ["an empty body", () => new Response("", { status: 200 }), zhUnconfirmed, enUnconfirmed, true],
    ["a proxy's page", () => new Response("<html>sign in</html>", { status: 200 }), zhUnconfirmed, enUnconfirmed, true],
    ["a 503", json({ error: "upstream unavailable", status: 503 }, 503), zhUnconfirmed, enUnconfirmed, true],
    ["a lost connection", () => Promise.reject(new TypeError("Failed to fetch")), zhUnconfirmed, enUnconfirmed, true],
    [
      "a 403",
      json({ error: "only the session owner may stop it", status: 403, request_id: "r-1" }, 403),
      "无法停止内核：only the session owner may stop it [r-1]",
      "Could not stop the kernels: only the session owner may stop it [r-1]",
      true,
    ],
    ["a 404", json({ error: "not found", status: 404 }, 404), "无法停止内核：not found", "Could not stop the kernels: not found", true],
  ])("reports %s, once, and reads the kernels again", async (_name, reply, zh, en, isError) => {
    answer = reply;
    for (const [lang, line] of [["zh", zh], ["en", en]] as const) {
      await setLang(lang);
      ui.hints.length = 0;
      stops.length = 0;
      reads = 0;
      clickStop();
      await vi.waitFor(() => expect(reads).toBe(1));
      await settle();
      expect(ui.hints).toEqual([[line, isError]]);
      // Nothing is sent again: a second stop could cancel work queued since.
      expect(stops).toEqual([{ frame_id: "f-1" }]);
      expect(reads).toBe(1);
      expect(stoppingSessions.value.has("f-1")).toBe(false);
    }
  });

  it.each(["zh", "en"] as const)("sends nothing when the dialog is cancelled, and can be asked again (%s)", async (lang) => {
    await setLang(lang);
    ui.answer = () => false;
    clickStop();
    await settle();
    expect(stops).toEqual([]);
    expect(ui.hints).toEqual([]);
    ui.answer = () => true;
    clickStop();
    await vi.waitFor(() => expect(ui.hints).toHaveLength(1));
    expect(ui.dialogs).toHaveLength(2);
    expect(stops).toHaveLength(1);
  });

  it.each([
    ["zh", "正在停止…", "已停止「Clustering run」的内核，取消了 2 项排队中的工作。"],
    ["en", "Stopping…", "Stopped the kernels of “Clustering run”; 2 queued items were cancelled."],
  ] as const)("asks once and sends once however often Stop is clicked (%s)", async (lang, stopping, line) => {
    await setLang(lang);
    let confirm: (yes: boolean) => void = () => undefined;
    ui.answer = () => new Promise((resolve) => (confirm = resolve));
    let reply: (response: Response) => void = () => undefined;
    answer = () => new Promise((resolve) => (reply = resolve));
    clickStop();
    clickStop();
    await settle();
    expect(ui.dialogs).toHaveLength(1);
    expect(stops).toHaveLength(0);
    confirm(true);
    await vi.waitFor(() => expect(stops).toHaveLength(1));
    // In flight: the button is off, and a click that still reaches it does nothing.
    expect(stopButton().props!.disabled).toBe(true);
    expect(textOf(stopButton())).toBe(stopping);
    ui.answer = () => true;
    clickStop();
    await settle();
    expect(ui.dialogs).toHaveLength(1);
    expect(stops).toHaveLength(1);
    reply(json(stopReceipt())());
    await vi.waitFor(() => expect(ui.hints).toHaveLength(1));
    expect(ui.hints).toEqual([[line, false]]);
    expect(stops).toHaveLength(1);
    expect(stopButton().props!.disabled).toBe(false);
  });

  it("keeps the count when the socket's own 'kernel stopped' arrives after the answer", async () => {
    // The event is for the open session and writes to the same line.
    const said: string[] = [];
    vi.stubGlobal("hint", (text: string) => void said.push(text));
    const open = currentId.value;
    currentId.value = "f-1";
    try {
      clickStop();
      await vi.waitFor(() => expect(ui.hints).toHaveLength(1));
      handleKernelStatus({ type: "kernel_status", status: "stopped", frame_id: "f-1" });
      expect(said).toEqual(["已停止「Clustering run」的内核，取消了 2 项排队中的工作。"]);
    } finally {
      currentId.value = open;
    }
  });

  it.each<[string, () => Response | Promise<Response>, string, string, boolean]>([
    ["a receipt", json(stopReceipt()), "已停止「Clustering run」的内核，取消了 2 项排队中的工作。",
      "Stopped the kernels of “Clustering run”; 2 queued items were cancelled.", false],
    ["a lost connection", () => Promise.reject(new TypeError("Failed to fetch")), zhUnconfirmed,
      "Stop not confirmed for “Clustering run”. Check its kernels' status before you stop them again.", true],
  ])("leaves the same line when the stopped turn ends after it (%s)", async (_name, reply, line, inEnglish, isError) => {
    answer = reply;
    const open = currentId.value;
    currentId.value = "f-1";
    try {
      clickStop();
      await vi.waitFor(() => expect(ui.hints).toHaveLength(1));
      turnDone("cancelled", { type: "frame_update", status: "cancelled" });
      expect(ui.hints).toEqual([[line, isError], [line, isError]]);
      await setLang("en");
      turnDone("cancelled", { type: "frame_update", status: "cancelled" });
      expect(ui.hints[2]).toEqual([inEnglish, isError]);
    } finally {
      currentId.value = open;
    }
  });

  it.each(["zh", "en"] as const)("leaves the reason why a request was cancelled, when a stop in another window ends the turn it waited for (%s)", async (lang) => {
    await setLang(lang);
    const said: string[] = [];
    vi.stubGlobal("hint", (text: string) => void said.push(text));
    const line = { textContent: `Restart: ${queueRefusalText({ code: "execution_cancelled" })}` };
    vi.stubGlobal("document", {
      querySelector: (selector: string) => (selector === "#composer-hint" ? line : null),
      getElementById: () => null,
    });
    const open = currentId.value;
    currentId.value = "f-1";
    // The end of the turn and "kernel stopped", in either order.
    const rest = () => {
      turnDone("cancelled", { type: "frame_update", status: "cancelled" });
      handleKernelStatus({ type: "kernel_status", status: "stopped", frame_id: "f-1" });
      turnDone("cancelled", { type: "frame_update", status: "cancelled" });
    };
    try {
      rest();
      expect([ui.hints, said]).toEqual([[], []]);
      // The end of a later turn has the line as before, and says why when that turn failed.
      turnDone("completed", { type: "frame_update", status: "completed" });
      turnDone("failed", { type: "frame_update", status: "failed" });
      expect(ui.hints).toEqual([[t("kernel.stopped"), false], [expect.stringMatching(/./), true]]);
      ui.hints.length = 0;
      line.textContent = "Uploaded a.csv.";
      rest();
      const stopped = t("kernel.stopped");
      expect([ui.hints, said]).toEqual([[[stopped, false], [stopped, false]], [stopped]]);
    } finally {
      currentId.value = open;
    }
  });

  it("names a session without a title in the language of the moment, in the question and each time the line is said", async () => {
    const open = currentId.value;
    currentId.value = "f-1";
    let confirm: (yes: boolean) => void = () => undefined;
    ui.answer = () => new Promise((resolve) => (confirm = resolve));
    try {
      clickStop({ session_title: null });
      expect(ui.dialogs[0]).toContain("「未命名会话」");
      await setLang("en");
      confirm(true);
      await vi.waitFor(() => expect(ui.hints).toHaveLength(1));
      await setLang("zh");
      turnDone("cancelled", { type: "frame_update", status: "cancelled" });
      expect(ui.hints.map(([text]) => text)).toEqual([
        "Stopped the kernels of “Untitled session”; 2 queued items were cancelled.",
        "已停止「未命名会话」的内核，取消了 2 项排队中的工作。",
      ]);
    } finally {
      currentId.value = open;
    }
  });

  it("does not say it again when a kernel had started before the answer came", async () => {
    answer = () => {
      handleKernelStatus({ type: "kernel_status", status: "stopped", frame_id: "f-1" });
      handleKernelStatus({ type: "kernel_status", status: "started", frame_id: "f-1" });
      return json(stopReceipt())();
    };
    const open = currentId.value;
    currentId.value = "f-1";
    try {
      clickStop();
      await vi.waitFor(() => expect(ui.hints).toHaveLength(1));
      turnDone("completed", { type: "frame_update", status: "completed" });
      expect(ui.hints[1]).toEqual(["", false]);
    } finally {
      currentId.value = open;
    }
  });

  it("names a session that has no title", async () => {
    clickStop({ session_title: null });
    await vi.waitFor(() => expect(ui.hints).toHaveLength(1));
    expect(ui.dialogs[0]).toContain("「未命名会话」");
    expect(ui.hints[0]![0]).toContain("「未命名会话」");
  });
});

describe("G-72 kernel monitor panel", () => {
  it("shows memory, CPU, idle time, cells and the last cell", () => {
    const parsed = parseMonitor(view([row()]))!;
    const text = textOf(KernelCard({ row: parsed.kernels[0]! }));
    expect(text).toContain(computeT("compute.memory", "412.0 MB"));
    expect(text).toContain(computeT("compute.cpu", "85%"));
    expect(text).toContain(computeT("compute.idleFor", computeT("compute.minutes", 2)));
    expect(text).toContain(computeT("compute.cells", 12));
    expect(text).toContain(computeT("compute.lastCell", "Fit k-means"));
    expect(text).toContain("model = fit(x)");
    expect(text).not.toContain(computeT("compute.growing"));
  });

  it("badges growing memory and a busy kernel", () => {
    const parsed = parseMonitor(view([row({ growing: true, state: "busy", last_cell: null })]))!;
    const text = textOf(KernelCard({ row: parsed.kernels[0]! }));
    expect(text).toContain(computeT("compute.growing"));
    expect(text).toContain(computeT("compute.busy"));
    expect(text).not.toContain(computeT("compute.idleFor", ""));
    expect(text).toContain(computeT("compute.noCells"));
  });

  it("offers Stop per session, disabled for someone who may not", () => {
    const parsed = parseMonitor(view([row(), row({ key: "k2", frame_id: "f-2", can_stop: false })]))!;
    const [mine, theirs] = groupKernels(parsed.kernels)[0]!.sessions;
    const stop = (s: typeof mine) =>
      find(SessionBlock({ session: s! }), (n) => n.props?.["data-action"] === "stop-session-kernels")!;
    expect(stop(mine).props!.disabled).toBe(false);
    expect(stop(theirs).props!.disabled).toBe(true);
    expect(stop(theirs).props!.title).toBe(computeT("compute.ownerOnly"));
  });

  it("opens in the dock through the published setActiveTab", () => {
    const setActiveTab = vi.fn();
    expect(openKernelMonitor({ setActiveTab })).toBe(true);
    expect(setActiveTab).toHaveBeenCalledWith("compute");
    expect(openKernelMonitor({})).toBe(false);
  });

  it("joins the dock strip once shown, and shows its own pane", async () => {
    class Node {
      children: Node[] = [];
      className = "";
      textContent = "";
      title = "";
      dataset: Record<string, string> = {};
      hidden = new Set<string>();
      classList = {
        add: (name: string) => {
          this.className += " " + name;
        },
        toggle: (name: string, on: boolean) => {
          if (on) this.hidden.add(name);
          else this.hidden.delete(name);
        },
      };
      onclick: (() => void) | null = null;
      set innerHTML(_value: string) {
        this.children = [];
      }
      appendChild(child: Node) {
        this.children.push(child);
        return child;
      }
    }
    const bar = new Node();
    const panes: Record<string, Node> = {};
    vi.stubGlobal("document", {
      getElementById: (id: string) => {
        if (id === "dock-tabs") return bar;
        if (id.startsWith("dock-")) return (panes[id] ||= new Node());
        return null;
      },
      createElement: () => new Node(),
    });
    try {
      const { renderDockTabs, setActiveTab } = await import("../artifacts/ui");
      const tabs = () => bar.children.map((tab) => tab.dataset.dockTab || "");
      renderDockTabs();
      expect(tabs()).not.toContain("compute");
      setActiveTab("compute");
      expect(tabs()).toContain("compute");
      expect(mountCompute).toHaveBeenCalled();
      expect(panes["dock-compute"]!.hidden.has("hidden")).toBe(false);
      expect(panes["dock-notebook"]!.hidden.has("hidden")).toBe(true);
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("G-73: the sidebar line counts kernels and memory and opens the monitor", () => {
    expect(summaryText(null)).toBeNull();
    expect(summaryText(parseMonitor(view([]))!)).toBe(computeT("compute.summaryNone"));
    const two = parseMonitor(view([row(), row({ key: "k2", rss_bytes: 100 * MIB })]))!;
    expect(summaryText(two)).toBe(computeT("compute.summary", 2, "512.0 MB"));

    kernelMonitor.value = parseMonitor(view([row({ growing: true })]));
    const setActiveTab = vi.fn();
    vi.stubGlobal("setActiveTab", setActiveTab);
    try {
      const button = ComputeSummary() as VNode;
      expect(button.props!.id).toBe("compute-summary");
      expect(String(button.props!.class)).toContain("growing");
      expect(textOf(button)).toContain(computeT("compute.summary", 1, "412.0 MB"));
      (button.props!.onClick as () => void)();
      expect(setActiveTab).toHaveBeenCalledWith("compute");
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("names the machine, the totals and an empty monitor", () => {
    const busy = parseMonitor(view([row()]))!;
    const text = textOf(MonitorBody({ view: busy, error: "" }));
    expect(text).toContain(computeT("compute.host", 18, "48.0 GB"));
    expect(text).toContain(computeCount("compute.totals", 1, "412.0 MB"));
    expect(text).toContain(computeT("compute.project", "Atlas"));
    const empty = parseMonitor(view([]))!;
    expect(textOf(MonitorBody({ view: empty, error: "" }))).toContain(computeT("compute.empty"));
  });

  it("H-61: one kernel and one cell are singular, two are plural", async () => {
    await setLang("en");
    const one = parseMonitor(view([row({ cells_run: 1 })]))!;
    expect(textOf(MonitorBody({ view: one, error: "" }))).toContain("1 kernel · 412.0 MB");
    expect(textOf(MonitorBody({ view: one, error: "" }))).not.toContain("1 kernels");
    expect(textOf(KernelCard({ row: one.kernels[0]! }))).toContain("1 cell");
    expect(textOf(KernelCard({ row: one.kernels[0]! }))).not.toContain("1 cells");
    const two = parseMonitor(view([row(), row({ key: "gen-2", cells_run: 2 })]))!;
    expect(textOf(MonitorBody({ view: two, error: "" }))).toContain("2 kernels · 824.0 MB");
    expect(textOf(KernelCard({ row: two.kernels[1]! }))).toContain("2 cells");
  });
});
