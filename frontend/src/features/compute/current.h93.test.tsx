/**
 * H-93: inside a session the kernel monitor puts that session first under a
 * "This session" mark and folds every other session into one row -- how many
 * sessions, kernels and how much memory -- that expands to the full list. On
 * the home page (no session open) the list stays flat, grouped by project.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("preact/hooks", () => ({
  useRef: (initial: unknown) => ({ current: initial }),
  useEffect: () => undefined,
}));

import { setLang } from "../../i18n/runtime";
import { currentId } from "../../stores/session";
import { ComputePanel, MonitorBody } from "./ComputePanel";
import { computeT } from "./copy";
import { parseMonitor, resetKernelMonitor, splitCurrentSession, groupKernels, kernelMonitor } from "./monitor";

type VNode = { type?: unknown; props?: Record<string, unknown> & { children?: unknown } };

function textOf(node: unknown): string {
  if (node == null || typeof node === "boolean") return "";
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(textOf).join("");
  const vnode = node as VNode;
  if (typeof vnode.type === "function") return textOf((vnode.type as (p: unknown) => unknown)(vnode.props || {}));
  return textOf(vnode.props?.children);
}

/** Every rendered host element, in document order. */
function elements(node: unknown, out: VNode[] = []): VNode[] {
  if (Array.isArray(node)) {
    for (const child of node) elements(child, out);
    return out;
  }
  if (!node || typeof node !== "object") return out;
  const vnode = node as VNode;
  if (typeof vnode.type === "function") return elements((vnode.type as (p: unknown) => unknown)(vnode.props || {}), out);
  out.push(vnode);
  return elements(vnode.props?.children, out);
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
    last_cell: null,
    can_stop: true,
    rss_bytes: 100 * MIB,
    cpu_percent: 5,
    process_count: 1,
    growing: false,
    history: [],
    ...over,
  };
}

function view(kernels: unknown[]) {
  return parseMonitor({
    sampled_at: 1,
    sampler: "ps",
    host: { cpu_count: 8, memory_total_bytes: 16 * 1024 * MIB, disk: { total_bytes: null, free_bytes: null } },
    kernels,
    totals: { kernels: kernels.length, rss_bytes: 0 },
  })!;
}

const FOUR = [
  row({ key: "a-py", frame_id: "f-other", session_title: "QC", project_id: "p-1" }),
  row({ key: "cur-py", frame_id: "f-cur", session_title: "Open one", project_id: "p-1" }),
  row({ key: "cur-r", frame_id: "f-cur", session_title: "Open one", project_id: "p-1", language: "r" }),
  row({ key: "b-py", frame_id: "f-far", session_title: "Far away", project_id: "p-2", project_name: "Other", rss_bytes: 300 * MIB }),
  row({ key: "b-r", frame_id: "f-far", session_title: "Far away", project_id: "p-2", project_name: "Other", language: "r", rss_bytes: null }),
];

beforeEach(async () => {
  resetKernelMonitor();
  await setLang("en");
});

afterEach(() => {
  currentId.value = null;
});

describe("the open session first, the others folded (H-93)", () => {
  it("splits the open session out and sums the rest", () => {
    const { current, others } = splitCurrentSession(groupKernels(view(FOUR).kernels), "f-cur");
    expect(current?.frame_id).toBe("f-cur");
    expect(current?.kernels.map((k) => k.key)).toEqual(["cur-py", "cur-r"]);
    expect(others.sessions).toBe(2);
    expect(others.kernels).toBe(3);
    expect(others.rss_bytes).toBe(400 * MIB);
    expect(others.groups.map((g) => [g.project_id, g.sessions.map((s) => s.frame_id)])).toEqual([
      ["p-1", ["f-other"]],
      ["p-2", ["f-far"]],
    ]);
  });

  it("marks the open session, puts it first, and folds the others into one row", () => {
    const tree = MonitorBody({ view: view(FOUR), error: "", current: "f-cur" });
    const all = elements(tree);
    const sessions = all.filter((n) => String(n.props?.class || "").startsWith("cm-session") && n.type === "section");
    expect(sessions[0]!.props!["data-frame-id"]).toBe("f-cur");
    expect(String(sessions[0]!.props!.class)).toContain("current");
    expect(textOf(sessions[0])).toContain("This session");
    const folded = all.find((n) => n.type === "details" && n.props?.class === "cm-others");
    expect(folded).toBeTruthy();
    expect(folded!.props!.open).toBeUndefined();
    const summary = elements(folded).find((n) => n.type === "summary");
    expect(textOf(summary)).toBe("Other sessions: 2 sessions · 3 kernels · 400.0 MB");
    // The folded list holds the other sessions, and only them.
    const inside = elements(folded).filter((n) => n.type === "section").map((n) => n.props!["data-frame-id"]);
    expect(inside).toEqual(["f-other", "f-far"]);
  });

  it("says so when the open session runs no kernel, and still folds the others", () => {
    const text = textOf(MonitorBody({ view: view(FOUR), error: "", current: "f-idle" }));
    expect(text).toContain("This session");
    expect(text).toContain(computeT("compute.currentNone"));
    // One kernel's memory could not be read: the sum is of the four that could.
    expect(text).toContain("Other sessions: 3 sessions · 5 kernels · 600.0 MB");
  });

  it("has no folded row when the open session is the only one, and singular counts", () => {
    const only = view([row({ frame_id: "f-cur" })]);
    const all = elements(MonitorBody({ view: only, error: "", current: "f-cur" }));
    expect(all.some((n) => n.type === "details" && n.props?.class === "cm-others")).toBe(false);
    const two = view([row({ frame_id: "f-cur" }), row({ key: "x", frame_id: "f-x" })]);
    expect(textOf(MonitorBody({ view: two, error: "", current: "f-cur" }))).toContain(
      "Other sessions: 1 session · 1 kernel · 100.0 MB",
    );
  });

  it("keeps the flat project list on the home page", () => {
    const all = elements(MonitorBody({ view: view(FOUR), error: "" }));
    expect(all.some((n) => n.type === "details" && n.props?.class === "cm-others")).toBe(false);
    expect(all.filter((n) => n.type === "section").map((n) => n.props!["data-frame-id"])).toEqual([
      "f-other",
      "f-cur",
      "f-far",
    ]);
    expect(textOf(all)).not.toContain("This session");
  });

  it("follows the session open in the workbench, in Chinese too", async () => {
    kernelMonitor.value = view(FOUR);
    currentId.value = "f-cur";
    await setLang("zh");
    const text = textOf(ComputePanel());
    expect(text).toContain("当前会话");
    expect(text).toContain("其他会话：2 个会话 · 3 个内核 · 400.0 MB");
  });
});
