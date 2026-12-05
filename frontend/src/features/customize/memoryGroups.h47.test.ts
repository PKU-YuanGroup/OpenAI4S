import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { setLang } from "../../i18n/runtime";
import { projects } from "../../stores/session";
import {
  decideMemories,
  memoriesByCategory,
  memoryDecisionText,
  memoryGroupLabel,
  memoryGroups,
  memoryMoveBody,
  memoryMoveCategories,
  memoryMoveTargets,
  moveMemory,
  pickMemoryGroup,
} from "./memoryGroups";

// H-47: Settings → Memory listed every memory under its category, each one
// tagged Global; what a project had remembered could only be found by search.

const saved = [
  { memory_id: "m1", project_id: "global", block: "preference", content: "Label figures in English" },
  { memory_id: "m2", project_id: "proj_b", block: "fact", content: "Plates are 384-well" },
  { memory_id: "m3", project_id: "proj_c", block: "project", content: "Aim: map fin regeneration" },
  { memory_id: "m4", project_id: "proj_c", block: "fact", content: "Sample count is 48" },
];
const queue = {
  pending: [
    { memory_id: "p1", project_id: "proj_b", block: "fact", content: "Uses DESeq2", status: "pending" },
    { memory_id: "p2", project_id: "global", block: "user", content: "Works on zebrafish", status: "pending" },
  ],
  held: [{ memory_id: "h1", project_id: "global", block: "user", content: "Is a postdoc", status: "held" }],
};

beforeEach(() => {
  projects.value = [
    { project_id: "proj_c", name: "Alpha fins" },
    { project_id: "proj_b", name: "Beta plates" },
    { project_id: "proj_d", name: "Delta (empty)" },
  ] as never;
});
afterEach(async () => {
  projects.value = [];
  await setLang("en");
});

describe("the Memory page's groups (H-47)", () => {
  it("lists About you, then the current project, then the others by name, each with its counts", () => {
    const groups = memoryGroups(saved, queue, "proj_b");
    expect(groups).toEqual([
      { id: "global", saved: 1, review: 2 },
      { id: "proj_b", saved: 1, review: 1 },
      { id: "proj_c", saved: 2, review: 0 },
    ]);
    expect(groups.map((g) => memoryGroupLabel(g.id))).toEqual(["About you", "Beta plates", "Alpha fins"]);
    // A project with nothing in it is not a group, unless it is the current one.
    expect(memoryGroups(saved, queue, "proj_d").map((g) => g.id)).toEqual(["global", "proj_d", "proj_c", "proj_b"]);
    // About you is always there, even with nothing saved.
    expect(memoryGroups([], { pending: [], held: [] }, null)).toEqual([{ id: "global", saved: 0, review: 0 }]);
  });

  it("counts what the search left, without dropping a group", () => {
    const groups = memoryGroups(saved, queue, null, [saved[3]!]);
    expect(groups.map((g) => [g.id, g.saved])).toEqual([
      ["global", 0],
      ["proj_c", 1],
      ["proj_b", 0],
    ]);
  });

  it("opens on what waits for review, then the current project, then whatever has entries", () => {
    const groups = memoryGroups(saved, queue, "proj_c");
    expect(pickMemoryGroup(groups, null, "proj_c")).toBe("global");
    expect(pickMemoryGroup(groups, "proj_b", "proj_c")).toBe("proj_b");
    expect(pickMemoryGroup(groups, "proj_gone", "proj_c")).toBe("global");
    const quiet = memoryGroups(saved, { pending: [], held: [] }, "proj_c");
    expect(pickMemoryGroup(quiet, null, "proj_c")).toBe("proj_c");
    expect(pickMemoryGroup(quiet, null, "proj_d")).toBe("global");
    expect(pickMemoryGroup(memoryGroups([saved[1]!], { pending: [], held: [] }, null), null, null)).toBe("proj_b");
  });

  it("puts a group's entries under their categories in the add menu's order", () => {
    const rows = [
      { block: "fact" },
      { block: "zeta" },
      { block: "user" },
      { block: "alpha" },
      { block: "fact" },
      {},
    ];
    expect(memoriesByCategory(rows).map((c) => [c.block, c.rows.length])).toEqual([
      ["user", 1],
      ["fact", 2],
      ["general", 1],
      ["alpha", 1],
      ["zeta", 1],
    ]);
  });
});

describe("moving an entry (H-47)", () => {
  it("sends only what changes, and nothing when nothing does", () => {
    const row = saved[1]!;
    expect(memoryMoveBody(row, "proj_b", "fact")).toBeNull();
    expect(memoryMoveBody(row, "global", "fact")).toEqual({ to: "global" });
    expect(memoryMoveBody(row, "proj_b", "project")).toEqual({ block: "project" });
    expect(memoryMoveBody(row, "proj_c", "project")).toEqual({ to: "proj_c", block: "project" });
  });

  it("offers About you (not to a team member), every project, and where the entry is now", () => {
    expect(memoryMoveTargets("proj_b", false)).toEqual(["global", "proj_c", "proj_b", "proj_d"]);
    expect(memoryMoveTargets("proj_b", true)).toEqual(["proj_c", "proj_b", "proj_d"]);
    expect(memoryMoveTargets("proj_old", true)).toEqual(["proj_old", "proj_c", "proj_b", "proj_d"]);
    expect(memoryMoveCategories("fact")).toEqual(["user", "project", "preference", "fact", "general"]);
    expect(memoryMoveCategories("custom")).toContain("custom");
  });

  it("moves with one request addressed by the entry's own scope", async () => {
    const api = vi.fn(async () => ({}));
    await moveMemory(api, saved[1]!, { to: "global", block: "preference" });
    expect(api).toHaveBeenCalledWith("/memory/m2/move?project_id=proj_b", {
      method: "POST",
      body: JSON.stringify({ to: "global", block: "preference" }),
    });
  });
});

describe("keeping and dismissing proposals in place (H-40 on the Memory page)", () => {
  it("addresses each proposal by its own scope and goes on past a failure", async () => {
    const api = vi.fn(async (path: string) => {
      if (path.startsWith("/memory/p1/")) throw new Error("memory p1 is confirmed, not awaiting review");
      return {};
    });
    const result = await decideMemories(api, queue.pending, "confirm", (e) => (e as Error).message);
    expect(api.mock.calls.map(([path]) => path)).toEqual([
      "/memory/p1/confirm?project_id=proj_b",
      "/memory/p2/confirm?project_id=global",
    ]);
    expect(result).toEqual({ done: 1, failed: ["memory p1 is confirmed, not awaiting review"] });
    expect(memoryDecisionText("confirm", result)).toBe(
      "Kept 1. 1 not changed: memory p1 is confirmed, not awaiting review",
    );
    expect(memoryDecisionText("dismiss", { done: 2, failed: [] })).toBe("Dismissed 2.");
  });

  it("says it in Chinese too", async () => {
    await setLang("zh");
    expect(memoryGroupLabel("global")).toBe("关于你");
    expect(memoryDecisionText("dismiss", { done: 2, failed: [] })).toBe("已不保留 2 条。");
  });
});
