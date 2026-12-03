/**
 * The dashboard's session lists (Running, Recent) and the example CTA shown
 * when there are no sessions yet.
 */
import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

type FakeEl = {
  tag: string;
  cls: string | null;
  text: string;
  textContent: string;
  children: FakeEl[];
  removed: boolean;
  disabled: boolean;
  title?: string;
  attrs: Record<string, string>;
  onclick: (() => void) | null;
  classList: { contains: (c: string) => boolean; add: (c: string) => void; remove: (c: string) => void };
  appendChild: (child: FakeEl) => FakeEl;
  setAttribute: (name: string, value: string) => void;
  remove: () => void;
  innerHTML: string;
};

function fakeEl(tag = "div", cls: string | null = null, text = ""): FakeEl {
  const classes = new Set<string>();
  const node = {
    tag,
    cls,
    text,
    textContent: text,
    children: [] as FakeEl[],
    removed: false,
    disabled: false,
    attrs: {} as Record<string, string>,
    onclick: null,
    classList: {
      contains: (c: string) => classes.has(c),
      add: (c: string) => {
        classes.add(c);
      },
      remove: (c: string) => {
        classes.delete(c);
      },
    },
    appendChild(child: FakeEl) {
      node.children.push(child);
      return child;
    },
    setAttribute(name: string, value: string) {
      node.attrs[name] = value;
    },
    remove() {
      node.removed = true;
    },
    get innerHTML() {
      return "";
    },
    set innerHTML(_value: string) {
      node.children.length = 0;
    },
  } as FakeEl;
  return node;
}

const dom: Record<string, FakeEl | null> = {};

vi.mock("./api", () => ({ api: vi.fn(), apiErrorText: (e: unknown) => String(e) }));
vi.mock("./chrome", () => ({ ensureActivateKeys: () => {} }));
vi.mock("./dom", () => ({
  $: (sel: string) => (sel in dom ? dom[sel] : null),
  el: (tag: string, cls: string | null, text?: string) => fakeEl(tag, cls, text || ""),
  ago: () => "just now",
  navURL: () => {},
  syncMobileChrome: () => {},
}));

import { t } from "../../i18n";
import { api } from "./api";
import { sessionCopy } from "./copy";
import {
  DASH_READ_TIMEOUT_MS,
  loadDashboard,
  onDashPoll,
  refreshDashRunning,
  renderDashRecent,
  renderDashRunning,
  resetDashboardReads,
  resetExampleRun,
  runCardSubtitle,
  startDashPoll,
  stopDashPoll,
} from "./dashboard";
import { attentionCards } from "../attention/state";
import type { AttentionCardModel } from "../attention/types";
import { approvalCopy } from "../messages/approval";
import { beginNavigation } from "./navigation";
import { dashCopy, displayProjectName } from "./copy";
import { LANG, setLang } from "../../i18n/runtime";
import { runCardActivity } from "./run-activity";

/** Every text painted under `node`. */
function texts(node: FakeEl | null | undefined): string[] {
  const out: string[] = [];
  const walk = (n: FakeEl) => {
    if (n.text) out.push(n.text);
    n.children.forEach(walk);
  };
  if (node) walk(node);
  return out;
}

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((yes) => { resolve = yes; });
  return { promise, resolve };
}

/** Intervals started through `window.setInterval` and not yet cleared. */
const intervals = new Set<number>();

beforeEach(() => {
  vi.mocked(api).mockReset();
  for (const key of Object.keys(dom)) delete dom[key];
  dom["#dash-sessions"] = fakeEl();
  // The dashboard is on screen: a read answering for a hidden one is dropped.
  dom["#dashboard"] = fakeEl();
  intervals.clear();
  let next = 1;
  vi.stubGlobal("window", {
    setInterval: () => {
      const id = next++;
      intervals.add(id);
      return id;
    },
  });
  vi.stubGlobal("clearInterval", (id: number) => {
    intervals.delete(id);
  });
});

afterEach(() => {
  stopDashPoll();
  resetDashboardReads();
  resetExampleRun();
  attentionCards.value = [];
  vi.unstubAllGlobals();
});

describe("the example CTA's poll", () => {
  it("runs once however many repaints raced its first status read", async () => {
    const replies = [deferred<unknown>(), deferred<unknown>()];
    let call = 0;
    vi.mocked(api).mockImplementation(() => replies[call++]!.promise as never);
    renderDashRecent([]);
    renderDashRecent([]);
    for (const reply of replies) reply.resolve({ running: true });
    await vi.waitFor(() => expect(call).toBe(2));
    await Promise.resolve();
    await Promise.resolve();
    expect(intervals.size).toBe(1);
  });

  it("does not start after the dashboard was left", async () => {
    const reply = deferred<unknown>();
    vi.mocked(api).mockReturnValue(reply.promise as never);
    renderDashRecent([]);
    stopDashPoll(); // what showWorkspace does
    reply.resolve({ running: true });
    await Promise.resolve();
    await Promise.resolve();
    expect(intervals.size).toBe(0);
  });
});

describe("the dashboard poll", () => {
  it("drives the Running card and every rider from one interval", async () => {
    const ticks: Array<() => void> = [];
    vi.stubGlobal("setInterval", (tick: () => void) => {
      ticks.push(tick);
      return ticks.length;
    });
    vi.stubGlobal("document", { hidden: false, addEventListener: vi.fn() });
    dom["#dashboard"] = fakeEl();
    vi.mocked(api).mockResolvedValue({ frames: [] } as never);
    const rider = vi.fn();
    const leave = onDashPoll(rider);
    try {
      startDashPoll();
      expect(rider).toHaveBeenCalledTimes(1); // it reads now, not a tick from now
      expect(ticks).toHaveLength(1);
      ticks[0]!();
      expect(rider).toHaveBeenCalledTimes(2);
      // The tick reads the running list on its own (P1-1), not the history page.
      await vi.waitFor(() =>
        expect(api).toHaveBeenCalledWith(
          "/frames?running=1&limit=50",
          expect.objectContaining({ signal: expect.anything() }),
        ),
      );
      expect(vi.mocked(api).mock.calls.map(([path]) => path)).not.toContain("/frames?limit=50");
    } finally {
      leave();
    }
  });
});

describe("a /frames read that fails on the dashboard", () => {
  let framesFail = false;
  beforeEach(() => {
    framesFail = false;
    dom["#dash-projects"] = fakeEl();
    vi.stubGlobal("document", { hidden: false, createDocumentFragment: () => fakeEl("fragment") });
    vi.mocked(api).mockImplementation(async (path: string) => {
      if (path.startsWith("/frames")) {
        if (framesFail) throw new Error("daemon restarting");
        return { frames: [{ id: "f1", name: "Titration run", message_count: 2 }] };
      }
      if (path.startsWith("/projects")) return { projects: [] };
      throw new Error(`unexpected request: ${path}`);
    });
  });

  it("says the list could not be read instead of showing no sessions and the example", async () => {
    framesFail = true;
    await loadDashboard();
    const shown = texts(dom["#dash-sessions"]);
    expect(shown).toEqual([sessionCopy("sessionsError"), sessionCopy("retry")]);
    expect(shown).not.toContain(t("dash.sessions.empty"));
    expect(vi.mocked(api).mock.calls.map(([path]) => path)).not.toContain("/example/session");
  });

  it("keeps the sessions it last read, and Retry reads them again", async () => {
    await loadDashboard();
    expect(texts(dom["#dash-sessions"])).toContain("Titration run");

    framesFail = true;
    await loadDashboard();
    const shown = texts(dom["#dash-sessions"]);
    expect(shown).toContain("Titration run");
    expect(shown).toContain(sessionCopy("sessionsError"));

    framesFail = false;
    const retry = dom["#dash-sessions"]!.children.find((node) => node.text === sessionCopy("retry"));
    retry!.onclick!();
    await vi.waitFor(() => expect(texts(dom["#dash-sessions"])).not.toContain(sessionCopy("sessionsError")));
    expect(texts(dom["#dash-sessions"])).toContain("Titration run");
  });
});

// NAV-4: a session waiting for approval showed under "Needs attention" (twice,
// with its running row), again as a Running card, and again under Recent.
describe("one place per session on the home page", () => {
  const FRAMES = [
    { id: "f-run", name: "Running fit", running: true, message_count: 2, updated_at: "2026-11-18T08:00:00Z" },
    { id: "f-wait", name: "Waiting fit", running: true, message_count: 2, updated_at: "2026-11-18T08:01:00Z" },
    { id: "f-done", name: "Finished fit", running: false, message_count: 2, updated_at: "2026-11-18T07:00:00Z" },
  ];

  beforeEach(() => {
    dom["#dash-running"] = fakeEl();
    dom["#dash-running-count"] = fakeEl();
    attentionCards.value = [{ frameId: "f-wait", sourceKind: "approval" } as AttentionCardModel];
  });

  it("lists a waiting session only under Needs attention and a running one only under Running", () => {
    renderDashRunning(FRAMES);
    renderDashRecent(FRAMES);
    const running = texts(dom["#dash-running"]);
    const recent = texts(dom["#dash-sessions"]);
    expect(running).toContain("Running fit");
    expect(running).not.toContain("Waiting fit");
    expect(recent).toEqual(expect.arrayContaining(["Finished fit"]));
    expect(recent).not.toContain("Running fit");
    expect(recent).not.toContain("Waiting fit");
  });

  it("says the sessions are above instead of 'no sessions yet' when all of them are", () => {
    vi.mocked(api).mockResolvedValue({} as never);
    renderDashRecent(FRAMES.slice(0, 2));
    const recent = texts(dom["#dash-sessions"]);
    expect(recent).toEqual([dashCopy("dash.sessions.allAbove")]);
    expect(api).not.toHaveBeenCalled();
  });

  it("marks how a recent session ended: failed is said in words (UI-1)", () => {
    attentionCards.value = [];
    renderDashRecent([
      { id: "f-ok", name: "Finished fit", status: "done", message_count: 2, updated_at: "2026-11-18T07:00:00Z" },
      { id: "f-bad", name: "Broken fit", status: "failed", message_count: 2, updated_at: "2026-11-18T06:00:00Z" },
      { id: "f-new", name: "Paused fit", status: "paused", message_count: 2, updated_at: "2026-11-18T05:00:00Z" },
      { id: "f-stop", name: "Stopped fit", status: "cancelled", message_count: 2, updated_at: "2026-11-18T04:00:00Z" },
    ]);
    type Node = { cls: string; title?: string; textContent: string; children?: Node[] };
    const rows = dom["#dash-sessions"]!.children as unknown as Array<{ children: Node[] }>;
    const dot = (index: number) => rows[index]!.children[0]!;
    expect(dot(0).cls).toBe("d-dot done");
    expect(dot(0).title).toBe(dashCopy("dash.status.done"));
    expect(dot(1).cls).toBe("d-dot failed");
    expect(dot(2).cls).toBe("d-dot");
    // The tag is an icon plus its words (SYNC-28), so read the words under it.
    const text = (node: Node): string => node.textContent + (node.children || []).map(text).join("");
    const labels = (index: number) => rows[index]!.children.map(text);
    expect(labels(1)).toContain(dashCopy("dash.status.failed"));
    expect(labels(0)).not.toContain(dashCopy("dash.status.failed"));
    // SYNC-28: a stopped turn says so too; a paused or finished one does not.
    expect(labels(3)).toContain(dashCopy("dash.status.cancelled"));
    expect(labels(2)).not.toContain(dashCopy("dash.status.cancelled"));
  });

  it("says a turn the app's restart ended was interrupted, not that it failed (R2-21)", () => {
    attentionCards.value = [];
    renderDashRecent([
      { id: "f-cut", name: "Cut fit", status: "failed", status_reason: "daemon_restart", message_count: 2, updated_at: "2026-11-18T07:00:00Z" },
      { id: "f-bad", name: "Broken fit", status: "failed", message_count: 2, updated_at: "2026-11-18T06:00:00Z" },
    ]);
    type Node = { cls: string; title?: string; textContent: string; children?: Node[] };
    const rows = dom["#dash-sessions"]!.children as unknown as Array<{ children: Node[] }>;
    const text = (node: Node): string => node.textContent + (node.children || []).map(text).join("");
    const tag = (index: number) => rows[index]!.children.find((node) => node.cls.startsWith("d-status"))!;
    expect(tag(0).cls).toBe("d-status interrupted");
    expect(text(tag(0))).toBe(dashCopy("dash.status.interrupted"));
    expect(tag(0).title).toBe(dashCopy("dash.status.interrupted.tip"));
    expect(rows[0]!.children[0]!.cls).toBe("d-dot");
    // A turn that really failed is as it was.
    expect(tag(1).cls).toBe("d-status failed");
    expect(rows[1]!.children[0]!.cls).toBe("d-dot failed");
  });

  it("does not repeat the session's name under a Running card's title", () => {
    const project = { project_id: "p1", name: "qPCR project" };
    expect(runCardSubtitle({ name: "ΔΔCt analysis", task_summary: "ΔΔCt analysis of the plate" }, project)).toBe(
      "qPCR project",
    );
    expect(runCardSubtitle({ name: "ΔΔCt analysis", task_summary: "Fit a standard curve" }, project)).toBe(
      "qPCR project · Fit a standard curve",
    );
    expect(runCardSubtitle({ task_summary: "Fit a standard curve" }, null)).toBe("");
  });
});

// I18N-1: the seeded project read "Example project" with an "Example" tag in
// a Chinese UI. Shown in the UI language while it keeps the seeded name.
describe("the seeded example project's name", () => {
  it("is said in the UI language until the user renames it", async () => {
    const original = LANG;
    try {
      await setLang("zh");
      expect(displayProjectName({ project_id: "proj_example", name: "Example project" })).toBe("示例项目");
      expect(displayProjectName({ project_id: "proj_example", name: "我的示例" })).toBe("我的示例");
      expect(displayProjectName({ project_id: "p-2", name: "Example project" })).toBe("Example project");
      expect(dashCopy("dash.example.tag")).toBe("示例");
    } finally {
      await setLang(original);
    }
  });
});

// NAV-4: after "Run the example analysis" the card vanished as soon as the
// session existed, and nothing said when it finished or that cells failed.
describe("the example run's notice", () => {
  // CHAT-1: a fetch that failed inside a cell that carried on left "all 6
  // cells ran without an error" on the card.
  it.each([
    [{ cells: 6, failed: 2 }, () => dashCopy("dash.example.doneFailed", 2, 6)],
    [{ cells: 6, failed: 0, failed_steps: 1 }, () => dashCopy("dash.example.doneStepFailed", 6, 1)],
    [{ cells: 6, failed: 0, failed_steps: 0 }, () => dashCopy("dash.example.done", 6)],
  ])("follows the run and says how it ended: %j", async (result, expected) => {
    const ticks: Array<() => void> = [];
    vi.stubGlobal("window", {
      setInterval: (tick: () => void) => {
        ticks.push(tick);
        intervals.add(ticks.length);
        return ticks.length;
      },
    });
    vi.stubGlobal("document", { hidden: false, createDocumentFragment: () => fakeEl("fragment") });
    let status: Record<string, unknown> = { running: false, seeded: false, error: null };
    vi.mocked(api).mockImplementation(async (path: string, init?: { method?: string }) => {
      if (path === "/example/session" && init?.method === "POST") {
        status = { running: true, seeded: false, started: true, frame_id: null };
        return status;
      }
      if (path === "/example/session") return status;
      if (path.startsWith("/frames")) return { frames: [] };
      if (path.startsWith("/projects")) return { projects: [] };
      throw new Error(`unexpected request: ${path}`);
    });

    renderDashRecent([]);
    await vi.waitFor(() => expect(api).toHaveBeenCalledWith("/example/session"));
    const cta = dom["#dash-sessions"]!.children.find((node) => node.cls === "dash-example")!;
    const button = cta.children.find((node) => node.tag === "button")!;
    expect(button.cls).toBe("solid-btn");
    button.onclick!();
    await vi.waitFor(() =>
      expect(texts(dom["#dash-sessions"])).toContain(dashCopy("dash.example.runningNote")),
    );
    expect(ticks).toHaveLength(1);

    status = {
      running: false,
      seeded: true,
      frame_id: "f-example",
      project_id: "proj_example",
      error: null,
      result,
    };
    ticks[0]!();
    await vi.waitFor(() => expect(texts(dom["#dash-sessions"])).toContain(expected()));
    expect(texts(dom["#dash-sessions"])).toContain(dashCopy("dash.example.open"));
    expect(intervals.size).toBe(0);
  });
});

// P1-1: Running came out of `/frames?limit=50`, the 50 newest-created
// sessions, so 50 later sessions pushed an older running one off the home
// page, its count and its project's badge. Running is now its own read.
describe("the Running list is its own read", () => {
  type Row = Record<string, unknown>;
  const PAGE = (frames: Row[], more = "") => ({
    frames,
    has_more: !!more,
    next_cursor: more || null,
  });
  /** The history page: 50 newer sessions, none of them running. */
  const HISTORY = Array.from({ length: 50 }, (_, i) => ({
    id: `h${i}`,
    name: `History ${i}`,
    message_count: 2,
    updated_at: `2026-11-18T08:${String(i).padStart(2, "0")}:00Z`,
  }));
  const OLD = { id: "f-old", name: "Old long fit", running: true, message_count: 4, updated_at: "2026-11-01T08:00:00Z" };

  let history: () => unknown;
  let running: (path: string) => unknown;

  function byClass(node: FakeEl | null | undefined, cls: string): FakeEl[] {
    const out: FakeEl[] = [];
    const walk = (n: FakeEl) => {
      if (n.cls === cls) out.push(n);
      n.children.forEach(walk);
    };
    if (node) walk(node);
    return out;
  }
  const runningTitles = () => byClass(dom["#dash-running"], "run-title").map((n) => n.text);
  const recentNames = () => byClass(dom["#dash-sessions"], "d-name").map((n) => n.text);
  const badges = () =>
    byClass(dom["#dash-projects"], "d-run").map((n) => n.children.map((c) => c.text).join(""));
  const paths = () => vi.mocked(api).mock.calls.map(([path]) => String(path));
  const runningReads = () => paths().filter((p) => p.startsWith("/frames?running=1"));
  const historyReads = () => paths().filter((p) => p === "/frames?limit=50");

  beforeEach(() => {
    dom["#dash-running"] = fakeEl();
    dom["#dash-running-count"] = fakeEl();
    dom["#dash-projects"] = fakeEl();
    vi.stubGlobal("document", { hidden: false, createDocumentFragment: () => fakeEl("fragment") });
    history = () => PAGE(HISTORY);
    running = () => PAGE([OLD]);
    vi.mocked(api).mockImplementation((async (path: string) => {
      if (path.startsWith("/frames?running=1")) return running(path);
      if (path === "/frames?limit=50") return history();
      if (path.startsWith("/projects")) return { projects: [] };
      if (path === "/example/session") return { running: false, seeded: true, error: null };
      throw new Error(`unexpected request: ${path}`);
    }) as never);
  });

  it("lists a running session the history page does not hold, once, and counts it", async () => {
    await loadDashboard();
    expect(runningReads()).toEqual(["/frames?running=1&limit=50"]);
    expect(runningTitles()).toEqual(["Old long fit"]);
    expect(recentNames()).not.toContain("Old long fit");
    expect(dom["#dash-running-count"]!.textContent).toBe(t("dash.running.count", 1));
    expect(dom["#dash-running"]!.classList.contains("hidden")).toBe(false);
  });

  it("trusts the running list over a history row's own flag", async () => {
    // The history snapshot still says h49 runs; the running read says it ended.
    history = () => PAGE(HISTORY.map((row, i) => (i === 49 ? { ...row, running: true } : row)));
    await loadDashboard();
    expect(runningTitles()).toEqual(["Old long fit"]);
    expect(recentNames()).toContain("History 49");
    // ...and Recent paints it as ended, not with a Running badge.
    expect(texts(dom["#dash-sessions"])).not.toContain(t("dash.badge.running"));
  });

  it("polls only the running list, and the history again only when what runs changed", async () => {
    await loadDashboard();
    vi.mocked(api).mockClear();
    await refreshDashRunning();
    expect(paths()).toEqual(["/frames?running=1&limit=50"]);

    // The old session's turn ended: it leaves Running and the history is read again.
    running = () => PAGE([]);
    vi.mocked(api).mockClear();
    await refreshDashRunning();
    expect(runningReads()).toHaveLength(1);
    expect(historyReads()).toHaveLength(1);
    expect(runningTitles()).toEqual([]);
    expect(dom["#dash-running"]!.classList.contains("hidden")).toBe(true);
    expect(dom["#dash-running-count"]!.classList.contains("hidden")).toBe(true);
  });

  it("lists a session waiting for a decision only under Needs attention", async () => {
    running = () => PAGE([OLD, { id: "f-wait", name: "Waiting fit", running: true, awaiting_approval: true }]);
    history = () => PAGE([...HISTORY.slice(0, 5), { id: "f-wait", name: "Waiting fit", running: true, message_count: 2 }]);
    attentionCards.value = [{ frameId: "f-wait", sourceKind: "approval" } as AttentionCardModel];
    await loadDashboard();
    expect(runningTitles()).toEqual(["Old long fit"]);
    expect(recentNames()).not.toContain("Waiting fit");
    expect(dom["#dash-running-count"]!.textContent).toBe(t("dash.running.count", 1));
  });

  it("says under a Running card's title what the session is doing now (H-87)", async () => {
    running = () =>
      PAGE([{ ...OLD, current_step: { kind: "step", title: "Searching the web" } }, { ...OLD, id: "f-idle", name: "Idle" }]);
    await loadDashboard();
    const lines = byClass(dom["#dash-running"], "run-step").map((n) => n.text);
    expect([...lines].sort()).toEqual(["Searching the web", runCardActivity({ running: true })].sort());
    // The fixed "active now" is gone from every card.
    expect(byClass(dom["#dash-running"], "run-when")).toEqual([]);
    expect(texts(dom["#dash-running"])).not.toContain(t("dash.running.activeNow"));
  });

  it("says a running session waits for approval when no attention card covers it", async () => {
    // The attention stream reads only the newest sessions; this one is older.
    running = () => PAGE([{ ...OLD, awaiting_approval: true }]);
    await loadDashboard();
    const card = texts(dom["#dash-running"]);
    expect(card).toContain(approvalCopy("badge"));
    expect(card).not.toContain(t("dash.badge.running"));
    expect(byClass(dom["#dash-running"], "run-card")[0]!.title).toBe(approvalCopy("badgeTip"));
  });

  it("draws that approval badge as a call to act, not the running spinner", async () => {
    running = () => PAGE([{ ...OLD, awaiting_approval: true }]);
    await loadDashboard();
    const [badge] = byClass(dom["#dash-running"], "run-badge approval");
    expect(badge!.children.map((n) => n.cls)).toContain("run-dot");
    // No rule matched `.run-badge.approval`: the card kept the running
    // colours and the spinning dot, so only the word said it waits for you.
    const css = readFileSync(
      join(dirname(fileURLToPath(import.meta.url)), "../../../../openai4s/server/webui/style.css"),
      "utf8",
    ).replace(/\/\*[\s\S]*?\*\//g, "");
    const rule = (selector: string) =>
      [...css.matchAll(/([^{}]+)\{([^{}]*)\}/g)]
        .filter((m) => m[1]!.split(",").some((s) => s.trim() === selector))
        .flatMap((m) => m[2]!.split(";").map((d) => d.trim()));
    expect(rule(".run-card .run-badge.approval")).toContain("color:var(--warn-text)");
    const dot = rule(".run-card .run-badge.approval .run-dot");
    expect(dot).toContain("animation:none");
    expect(dot).toContain("background:var(--warn)");
  });

  it("keeps the last confirmed list with a notice and Retry when a refresh fails", async () => {
    await loadDashboard();
    running = () => {
      throw new Error("daemon restarting");
    };
    await refreshDashRunning();
    expect(runningTitles()).toEqual(["Old long fit"]);
    expect(texts(dom["#dash-running"])).toContain(dashCopy("dash.running.stale", "just now"));
    expect(dom["#dash-running-count"]!.textContent).toBe(t("dash.running.count", 1));
    // Painted again on every failed tick: a status, so it is not re-announced as an alert.
    expect(byClass(dom["#dash-running"], "dash-empty")[0]!.attrs.role).toBe("status");

    running = () => PAGE([OLD]);
    const retry = byClass(dom["#dash-running"], "outline-btn small")[0]!;
    expect(retry.text).toBe(sessionCopy("retry"));
    retry.onclick!();
    await vi.waitFor(() =>
      expect(texts(dom["#dash-running"])).not.toContain(dashCopy("dash.running.stale", "just now")),
    );
    expect(runningTitles()).toEqual(["Old long fit"]);
  });

  it("says the running list could not be read on a failed first load, not that nothing runs", async () => {
    running = () => {
      throw new Error("daemon restarting");
    };
    await loadDashboard();
    expect(dom["#dash-running"]!.classList.contains("hidden")).toBe(false);
    expect(texts(dom["#dash-running"])).toEqual([dashCopy("dash.running.error"), sessionCopy("retry")]);
    // The history still answered: Recent is painted from it.
    expect(recentNames()).toContain("History 49");
  });

  it("hides Running only after a read that answered with no running session", async () => {
    running = () => PAGE([]);
    await loadDashboard();
    expect(dom["#dash-running"]!.classList.contains("hidden")).toBe(true);
    expect(texts(dom["#dash-running"])).toEqual([]);
  });

  // The first running read failed, so what runs came from the history rows'
  // own flag. The next read that answered listed nothing, and "never read"
  // and "read, nothing runs" had the same key: X kept its project badge and
  // was in neither Running nor Recent until the page was reloaded.
  it.each([
    ["the next poll", () => void refreshDashRunning()],
    ["Retry", () => byClass(dom["#dash-running"], "outline-btn small")[0]!.onclick!()],
  ])("ends the history-flag fallback at the first running read that answers, even an empty one (%s)", async (_label, reread) => {
    const harness = vi.mocked(api).getMockImplementation()!;
    vi.mocked(api).mockImplementation(((path: string, init?: RequestInit) =>
      path.startsWith("/projects")
        ? Promise.resolve({ projects: [{ project_id: "p1", name: "alpha lab" }], total: 1 })
        : harness(path, init)) as never);
    const X = { id: "f-x", project_id: "p1", name: "X fit", running: true, message_count: 2, updated_at: "2026-11-18T08:00:00Z" };
    const Y = { id: "f-y", project_id: "p1", name: "Y fit", message_count: 2, updated_at: "2026-11-18T07:00:00Z" };
    history = () => PAGE([X, Y]);
    running = () => {
      throw new Error("daemon busy");
    };
    await loadDashboard();
    expect(runningTitles()).toEqual(["X fit"]);
    expect(texts(dom["#dash-running"])).toContain(dashCopy("dash.running.error"));
    expect(badges()).toEqual(["1"]);
    expect(recentNames()).toEqual(["Y fit"]);

    // X's turn ended; the read that answers lists nothing running.
    running = () => PAGE([]);
    const fresh = deferred<unknown>();
    history = () => fresh.promise;
    vi.mocked(api).mockClear();
    reread();
    // Running, its count, the badge and Recent follow it before the history read lands...
    await vi.waitFor(() => expect(historyReads()).toHaveLength(1));
    expect(runningTitles()).toEqual([]);
    expect(dom["#dash-running"]!.classList.contains("hidden")).toBe(true);
    expect(dom["#dash-running-count"]!.classList.contains("hidden")).toBe(true);
    expect(badges()).toEqual([]);
    expect(recentNames()).toEqual(["X fit", "Y fit"]);
    // ...and the history read again repaints X as its turn left it.
    fresh.resolve(PAGE([{ ...X, running: false, status: "done" }, Y]));
    await vi.waitFor(() => expect(byClass(dom["#dash-sessions"], "d-dot done")).toHaveLength(1));
    expect(recentNames()).toEqual(["X fit", "Y fit"]);
    expect(badges()).toEqual([]);
  });

  it("shows only running rows from a daemon that ignores running=1", async () => {
    // An older daemon answers the running read with its history page.
    running = () => PAGE([...HISTORY.slice(0, 3), OLD]);
    await loadDashboard();
    expect(runningTitles()).toEqual(["Old long fit"]);
    expect(dom["#dash-running-count"]!.textContent).toBe(t("dash.running.count", 1));
  });

  it("refuses a reply without its rows rather than reading it as empty", async () => {
    running = () => ({ error: "not a page" });
    await loadDashboard();
    expect(texts(dom["#dash-running"])).toContain(dashCopy("dash.running.error"));
  });

  it("walks a running list longer than one page, and says N+ past four pages", async () => {
    const rows = (page: number) =>
      Array.from({ length: 50 }, (_, i) => ({ id: `r${page}-${i}`, name: `Run ${page}-${i}`, running: true }));
    running = (path) => {
      const page = Number(/cursor=c(\d)/.exec(path)?.[1] || 0);
      return PAGE(rows(page), `c${page + 1}`);
    };
    await loadDashboard();
    expect(runningReads()).toEqual([
      "/frames?running=1&limit=50",
      "/frames?running=1&limit=50&cursor=c1",
      "/frames?running=1&limit=50&cursor=c2",
      "/frames?running=1&limit=50&cursor=c3",
    ]);
    expect(runningTitles()).toHaveLength(200);
    expect(dom["#dash-running-count"]!.textContent).toBe(dashCopy("dash.running.countMore", 200));

    // Two pages, the second the last: every row, and an exact count.
    running = (path) => (path.includes("cursor=") ? PAGE(rows(1).slice(0, 10)) : PAGE(rows(0), "c1"));
    await loadDashboard();
    expect(runningTitles()).toHaveLength(60);
    expect(dom["#dash-running-count"]!.textContent).toBe(t("dash.running.count", 60));
  });

  it("lets the newest of two overlapping loads win, whichever answers first", async () => {
    const replies = [deferred<unknown>(), deferred<unknown>()];
    let call = 0;
    running = () => replies[call++]!.promise;
    const older = loadDashboard();
    const newer = loadDashboard();
    await vi.waitFor(() => expect(call).toBe(2));
    replies[1]!.resolve(PAGE([{ id: "f-new", name: "Newer read", running: true }]));
    await newer;
    replies[0]!.resolve(PAGE([OLD]));
    await older;
    expect(runningTitles()).toEqual(["Newer read"]);
    // The older reply was not kept for a later repaint either.
    renderDashRunning([]);
    expect(runningTitles()).toEqual(["Newer read"]);
  });

  it.each([
    ["the view changed", () => void beginNavigation()],
    ["the dashboard was left", () => dom["#dashboard"]!.classList.add("hidden")],
  ])("drops a reply that arrives after %s", async (_label, leave) => {
    await loadDashboard();
    const late = deferred<unknown>();
    running = () => late.promise;
    const poll = refreshDashRunning();
    await vi.waitFor(() => expect(runningReads()).toHaveLength(2));
    leave();
    late.resolve(PAGE([{ id: "f-late", name: "Late reply", running: true }]));
    await poll;
    expect(runningTitles()).toEqual(["Old long fit"]);
    // Nothing of the late reply was kept for a later repaint either.
    renderDashRunning([]);
    expect(runningTitles()).toEqual(["Old long fit"]);
  });

  it("fails a read at its deadline, and polls nothing while one is in flight", async () => {
    vi.useFakeTimers();
    try {
      await loadDashboard();
      running = () => new Promise(() => {}); // a daemon that never answers
      const poll = refreshDashRunning();
      await vi.advanceTimersByTimeAsync(4000);
      void refreshDashRunning(); // the next tick, while that read is in flight
      expect(runningReads()).toHaveLength(2);
      await vi.advanceTimersByTimeAsync(DASH_READ_TIMEOUT_MS);
      // The deadline failed the read: the last confirmed list, said to be stale.
      expect(texts(dom["#dash-running"])).toContain(dashCopy("dash.running.stale", "just now"));
      expect(runningTitles()).toEqual(["Old long fit"]);
      await poll;
      // Settled, the next tick reads again.
      running = () => PAGE([OLD]);
      await refreshDashRunning();
      expect(runningReads()).toHaveLength(3);
      expect(texts(dom["#dash-running"])).not.toContain(dashCopy("dash.running.stale", "just now"));
    } finally {
      vi.useRealTimers();
    }
  });
});

// G-35: the header says how many sessions wait on the person, beside "N running".
describe("the header's waiting count", () => {
  beforeEach(() => {
    dom["#dash-running"] = fakeEl();
    dom["#dash-running-count"] = fakeEl();
    dom["#dash-waiting-count"] = fakeEl();
  });

  it("counts the attention cards' sessions and a running one waiting for approval, once each", () => {
    attentionCards.value = [
      { frameId: "f-wait", sourceKind: "approval" } as AttentionCardModel,
      { frameId: "f-wait", sourceKind: "recovery" } as AttentionCardModel,
    ];
    renderDashRunning([
      { id: "f-wait", name: "Waiting fit", running: true, awaiting_approval: true },
      { id: "f-old", name: "Older fit", running: true, awaiting_approval: true },
      { id: "f-run", name: "Running fit", running: true },
    ]);
    const node = dom["#dash-waiting-count"]!;
    expect(node.textContent).toBe(dashCopy("dash.count.waiting", 2));
    expect(node.classList.contains("hidden")).toBe(false);
  });

  it("does not count a session whose card only says how its turn ended (H-88)", () => {
    attentionCards.value = [
      { frameId: "f-wait", sourceKind: "approval" } as AttentionCardModel,
      { frameId: "f-failed", sourceKind: "failed" } as AttentionCardModel,
    ];
    renderDashRunning([{ id: "f-run", name: "Running fit", running: true }]);
    expect(dom["#dash-waiting-count"]!.textContent).toBe(dashCopy("dash.count.waiting", 1));
  });

  it("does not count a finished session not opened yet (H-89)", () => {
    attentionCards.value = [{ frameId: "f-done", sourceKind: "finished" } as AttentionCardModel];
    renderDashRunning([{ id: "f-run", name: "Running fit", running: true }]);
    expect(dom["#dash-waiting-count"]!.classList.contains("hidden")).toBe(true);
  });

  it("is hidden when nothing waits", () => {
    renderDashRunning([{ id: "f-run", name: "Running fit", running: true }]);
    expect(dom["#dash-waiting-count"]!.classList.contains("hidden")).toBe(true);
  });
});
