/**
 * Memory scope helpers. Port of app.js:11993-12003.
 * Save always sends the chosen scope — never the literal "default".
 */
import { t } from "../../i18n";
import { copyLookup } from "../../i18n/copy";
import { projectName } from "./host";

export function memScopeLabel(pid: string | null | undefined): string {
  if (!pid || pid === "global") return t("cust.memory.scope.global");
  return projectName(pid);
}

/** Where a memory can be saved: global, then the current project when there is one. */
export function memScopeIds(pid: string | null): string[] {
  return pid ? ["global", pid] : ["global"];
}

export const MEMORY_BLOCKS = [
  "user",
  "project",
  "preference",
  "fact",
  "general",
] as const;

/**
 * M-81: the type menu offered the stored enum (user / project / preference /
 * fact / general), and the context line read "1 injected · 0 omitted · 0
 * inherited from global · 0 hidden by this project's own blocks".
 * Feature-local: the generated `i18n/en.ts` / `zh.ts` are byte-checked extracts.
 */
const memoryT = copyLookup({
  zh: {
    "memory.block.user": "关于你",
    "memory.block.project": "项目背景",
    "memory.block.preference": "偏好",
    "memory.block.fact": "事实",
    "memory.block.general": "其他",
    "memory.hint.user": "你是谁、做什么研究，例如「我是结构生物学博士后」。",
    "memory.hint.project": "这个项目的目标、数据和约定。",
    "memory.hint.preference": "你希望智能体怎么做，例如「图里的标注用英文」。",
    "memory.hint.fact": "需要记住的具体事实，例如数据存放位置或样本数。",
    "memory.hint.general": "不属于以上几类的内容。",
    "memory.applied": "新会话开始时会带上 {0} 条记忆",
    "memory.applied.omitted": "另有 {0} 条因篇幅省略",
    "memory.applied.inherited": "其中 {0} 条来自全局",
    "memory.applied.overridden": "{0} 条全局记忆被本项目的同类记忆取代",
    "memory.applied.sep": "；",
    "memory.source.user": "你",
    "memory.source.agent": "智能体",
    "memory.source.auto": "自动",
    "memory.search": "搜索记忆",
    "memory.searchNone": "没有匹配「{0}」的记忆",
    "memory.clear": "全部清空",
    "memory.clearAsk": "删除所有范围内的全部 {0} 条记忆？此操作无法撤销。",
    "memory.clearConfirm": "全部删除",
    "memory.clearCancel": "取消",
    "memory.cleared": "已删除 {0} 条记忆。",
    "memory.auto.name": "自动记忆",
    "memory.auto.desc":
      "每轮完成后，用一次小的模型调用从你的消息里记下长期有效的偏好或事实（从不记录密钥或文件内容），每天最多 {0} 次。这些记忆标为“自动”。",
    "memory.auto.serverOff": "本服务器已关闭自动记忆。",
  },
  en: {
    "memory.block.user": "About you",
    "memory.block.project": "Project context",
    "memory.block.preference": "Preference",
    "memory.block.fact": "Fact",
    "memory.block.general": "Other",
    "memory.hint.user": "Who you are and what you work on, e.g. \"I am a structural biology postdoc\".",
    "memory.hint.project": "The project's aims, data and conventions.",
    "memory.hint.preference": "How you want the agent to work, e.g. \"label figures in English\".",
    "memory.hint.fact": "A specific fact to remember, such as where the data lives or the sample count.",
    "memory.hint.general": "Anything that fits none of the above.",
    "memory.applied": "Saved memories added to each new conversation: {0}",
    "memory.applied.omitted": "{0} more left out for length",
    "memory.applied.inherited": "{0} of them from Global",
    "memory.applied.overridden": "{0} Global memories replaced by this project's own of the same type",
    "memory.applied.sep": "; ",
    "memory.source.user": "you",
    "memory.source.agent": "agent",
    "memory.source.auto": "auto",
    "memory.search": "Search memories",
    "memory.searchNone": "No memory matches “{0}”",
    "memory.clear": "Clear all",
    "memory.clearAsk": "Delete all {0} memories in every scope? This cannot be undone.",
    "memory.clearConfirm": "Delete all",
    "memory.clearCancel": "Cancel",
    "memory.cleared": "Deleted {0} memories.",
    "memory.auto.name": "Remember automatically",
    "memory.auto.desc":
      "After a finished turn, one small model call keeps lasting preferences or facts from your message (never secrets or file contents), at most {0} calls a day. Those memories are marked auto.",
    "memory.auto.serverOff": "Turned off for this server.",
  },
});

export const memoryPageT = memoryT;

/** G-125: who wrote a memory, or null for one saved before sources were kept. */
export function memorySourceLabel(source: unknown): string | null {
  if (source !== "user" && source !== "agent" && source !== "auto") return null;
  return memoryT("memory.source." + source);
}

/** G-125: the rows whose text holds every word of the query (case-insensitive). */
export function filterMemories<T extends Record<string, unknown>>(rows: T[], query: string): T[] {
  const words = query.toLowerCase().split(/\s+/).filter(Boolean);
  if (!words.length) return rows;
  return rows.filter((row) => {
    const text = `${String(row.content ?? "")} ${String(row.block ?? "")}`.toLowerCase();
    return words.every((word) => text.includes(word));
  });
}

/** A memory type's name; an unknown stored value is shown as it is. */
export function memoryBlockLabel(block: string): string {
  const key = "memory.block." + block;
  const label = memoryT(key);
  return label === key ? block : label;
}

/** One line on what a memory type is for, or "" for an unknown one. */
export function memoryBlockHint(block: string): string {
  const key = "memory.hint." + block;
  const hint = memoryT(key);
  return hint === key ? "" : hint;
}

/** What a scope's new conversations start with; the other counts only when they are not zero. */
export function memoryAppliedText(ctx: Record<string, unknown>): string {
  const count = (value: unknown) => Math.max(0, Number(value) || 0);
  const parts = [memoryT("memory.applied", count(ctx.included_count))];
  const omitted = Array.isArray(ctx.omitted) ? ctx.omitted.length : 0;
  if (omitted) parts.push(memoryT("memory.applied.omitted", omitted));
  if (count(ctx.inherited_count)) parts.push(memoryT("memory.applied.inherited", count(ctx.inherited_count)));
  if (count(ctx.overridden_count)) parts.push(memoryT("memory.applied.overridden", count(ctx.overridden_count)));
  return parts.join(memoryT("memory.applied.sep"));
}
