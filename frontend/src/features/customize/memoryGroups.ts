/**
 * H-47: Settings → Memory grouped the way people look for a memory.
 *
 * The page listed every memory under its category only (one long "Preference"
 * list, every row tagged Global), so what a project had remembered could only
 * be found by searching. Here the left column is "About you" (the global tier)
 * and one group per project, each with its count and, apart, how many
 * proposals wait for review (H-40). A saved entry can be moved to another
 * project or category (`POST /memory/{id}/move`), and proposals are kept or
 * dismissed in place, one at a time or all at once.
 *
 * Pure helpers and the page's own copy; `MemoryTab.tsx` draws them. The copy
 * is feature-local: the generated `i18n/en.ts` / `zh.ts` are byte-checked.
 */
import { copyLookup } from "../../i18n/copy";
import { projects } from "../../stores/session";
import { MEMORY_BLOCKS } from "./memory";
import { projectName } from "./host";

export type MemoryRow = Record<string, unknown>;
export type ReviewQueue = { pending: MemoryRow[]; held: MemoryRow[] };
export type MemoryGroup = { id: string; saved: number; review: number };
export type MemoryApi = (path: string, init?: RequestInit) => Promise<unknown>;

export const GLOBAL_GROUP = "global";

export const memoryGroupsT = copyLookup({
  en: {
    "memory.groups.label": "Memory groups",
    "memory.group.global": "About you",
    "memory.group.globalHint": "Used in every project.",
    "memory.group.current": "current",
    "memory.group.review": "{0} to review",
    "memory.group.empty": "Nothing saved here yet.",
    "memory.review.title": "To review · {0}",
    "memory.review.desc": "Proposed automatically after a conversation. Not used until you keep it.",
    "memory.review.held": "seen in one conversation; waiting for a second",
    "memory.review.keep": "Keep",
    "memory.review.dismiss": "Dismiss",
    "memory.review.keepAll": "Keep all {0}",
    "memory.review.dismissAll": "Dismiss all {0}",
    "memory.review.kept": "Kept {0}.",
    "memory.review.dismissed": "Dismissed {0}.",
    "memory.review.failed": "{0} not changed: {1}",
    "memory.move": "Move to another project or category",
    "memory.move.to": "Move to",
    "memory.move.category": "Category",
    "memory.move.go": "Move",
    "memory.move.cancel": "Cancel",
    "memory.move.done": "Moved to {0} · {1}.",
  },
  zh: {
    "memory.groups.label": "记忆分组",
    "memory.group.global": "关于你",
    "memory.group.globalHint": "所有项目都会用到。",
    "memory.group.current": "当前",
    "memory.group.review": "{0} 条待确认",
    "memory.group.empty": "这里还没有保存的记忆。",
    "memory.review.title": "待确认 · {0}",
    "memory.review.desc": "对话结束后自动提出。你保留之后才会使用。",
    "memory.review.held": "只在一次对话里出现过，等待第二次印证",
    "memory.review.keep": "保留",
    "memory.review.dismiss": "不保留",
    "memory.review.keepAll": "全部保留（{0}）",
    "memory.review.dismissAll": "全部不保留（{0}）",
    "memory.review.kept": "已保留 {0} 条。",
    "memory.review.dismissed": "已不保留 {0} 条。",
    "memory.review.failed": "{0} 条未更改：{1}",
    "memory.move": "移到别的项目或类别",
    "memory.move.to": "移到",
    "memory.move.category": "类别",
    "memory.move.go": "移动",
    "memory.move.cancel": "取消",
    "memory.move.done": "已移到 {0} · {1}。",
  },
});

/** A row's scope: `global` or the project it belongs to. */
export function rowScope(row: MemoryRow): string {
  return typeof row.project_id === "string" && row.project_id ? row.project_id : GLOBAL_GROUP;
}

/** A group's name: "About you" for the global tier, else the project's name. */
export function memoryGroupLabel(id: string): string {
  return id === GLOBAL_GROUP ? memoryGroupsT("memory.group.global") : projectName(id);
}

/** Every row of a review queue, pending first. */
export function reviewRows(queue: ReviewQueue): MemoryRow[] {
  return [...queue.pending, ...queue.held];
}

/**
 * The left column: "About you" first, then the current project, then every
 * other project that has something saved or proposed, by name. `visible` is
 * what the search left; it sets the saved counts, not which groups exist.
 */
export function memoryGroups(
  saved: MemoryRow[],
  queue: ReviewQueue,
  current: string | null,
  visible: MemoryRow[] = saved,
): MemoryGroup[] {
  const ids = new Set<string>([GLOBAL_GROUP]);
  if (current) ids.add(current);
  for (const row of [...saved, ...reviewRows(queue)]) ids.add(rowScope(row));
  const rank = (id: string) => (id === GLOBAL_GROUP ? 0 : id === current ? 1 : 2);
  return [...ids]
    .sort((a, b) => rank(a) - rank(b) || memoryGroupLabel(a).localeCompare(memoryGroupLabel(b)))
    .map((id) => ({
      id,
      saved: visible.filter((row) => rowScope(row) === id).length,
      review: reviewRows(queue).filter((row) => rowScope(row) === id).length,
    }));
}

/**
 * The group the page opens on: the one chosen, while it exists; else the
 * first with proposals to review; else the current project when it has
 * memories; else the first that has any; else "About you".
 */
export function pickMemoryGroup(groups: MemoryGroup[], chosen: string | null, current: string | null): string {
  const has = (id: string | null) => !!id && groups.some((group) => group.id === id);
  if (has(chosen)) return chosen as string;
  const waiting = groups.find((group) => group.review > 0);
  if (waiting) return waiting.id;
  if (has(current) && groups.some((group) => group.id === current && group.saved > 0)) return current as string;
  return (groups.find((group) => group.saved > 0) || { id: GLOBAL_GROUP }).id;
}

/** A group's rows by category, in the order the add menu offers them; others after, by name. */
export function memoriesByCategory(rows: MemoryRow[]): Array<{ block: string; rows: MemoryRow[] }> {
  const known: readonly string[] = MEMORY_BLOCKS;
  const order = (block: string) => {
    const at = known.indexOf(block);
    return at < 0 ? known.length : at;
  };
  const byBlock = new Map<string, MemoryRow[]>();
  for (const row of rows) {
    const block = typeof row.block === "string" && row.block ? row.block : "general";
    byBlock.set(block, [...(byBlock.get(block) || []), row]);
  }
  return [...byBlock.keys()]
    .sort((a, b) => order(a) - order(b) || a.localeCompare(b))
    .map((block) => ({ block, rows: byBlock.get(block) || [] }));
}

/** Where an entry can go: "About you" (not for a team member), every project, and where it is now. */
export function memoryMoveTargets(here: string, readOnly: boolean): string[] {
  const list = projects.value as Array<{ project_id?: string; id?: string }>;
  const ids = list.map((p) => p.project_id || p.id || "").filter(Boolean);
  const targets = [...(readOnly ? [] : [GLOBAL_GROUP]), ...ids];
  if (!targets.includes(here)) targets.unshift(here);
  return [...new Set(targets)];
}

/** The categories a move can pick: the five, plus the entry's own when it is another. */
export function memoryMoveCategories(block: string): string[] {
  const known: readonly string[] = MEMORY_BLOCKS;
  return known.includes(block) ? [...known] : [...known, block];
}

/** The move request's body, or null when nothing would change. */
export function memoryMoveBody(row: MemoryRow, to: string, block: string): { to?: string; block?: string } | null {
  const body: { to?: string; block?: string } = {};
  if (to && to !== rowScope(row)) body.to = to;
  const now = typeof row.block === "string" && row.block ? row.block : "general";
  if (block && block !== now) body.block = block;
  return body.to || body.block ? body : null;
}

function memoryPath(row: MemoryRow, action: string): string {
  return (
    `/memory/${encodeURIComponent(String(row.memory_id || ""))}/${action}` +
    `?project_id=${encodeURIComponent(rowScope(row))}`
  );
}

/** File one entry elsewhere: one request, addressed by the row's own scope. */
export async function moveMemory(api: MemoryApi, row: MemoryRow, body: { to?: string; block?: string }): Promise<unknown> {
  return api(memoryPath(row, "move"), { method: "POST", body: JSON.stringify(body) });
}

/**
 * Keep or dismiss proposals, one request each, addressed by each row's own
 * scope (a statement about the person is `global` even when proposed in a
 * project). One failure does not stop the rest; what failed is reported.
 */
export async function decideMemories(
  api: MemoryApi,
  rows: MemoryRow[],
  verb: "confirm" | "dismiss",
  errorText: (error: unknown) => string,
): Promise<{ done: number; failed: string[] }> {
  let done = 0;
  const failed: string[] = [];
  for (const row of rows) {
    try {
      await api(memoryPath(row, verb), { method: "POST" });
      done += 1;
    } catch (error) {
      failed.push(errorText(error));
    }
  }
  return { done, failed };
}

/** The line said after a review action: what changed, and what did not. */
export function memoryDecisionText(verb: "confirm" | "dismiss", result: { done: number; failed: string[] }): string {
  const parts: string[] = [];
  if (result.done) {
    parts.push(memoryGroupsT(verb === "confirm" ? "memory.review.kept" : "memory.review.dismissed", result.done));
  }
  if (result.failed.length) {
    parts.push(memoryGroupsT("memory.review.failed", result.failed.length, [...new Set(result.failed)].join("; ")));
  }
  return parts.join(" ");
}
