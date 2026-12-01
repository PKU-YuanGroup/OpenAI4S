/**
 * I18N-1: Chinese for what the daemon describes in English on two Settings
 * pages -- the built-in specialists (`openai4s/specialists.py`) and the
 * connector catalog (`gateway._CONNECTOR_DIRECTORY`). Settings showed that
 * English in the Chinese UI. Only the product's own entries are translated,
 * by name or id; text a person wrote is shown as written, and English is the
 * daemon's own wording. Code (`host.*`, tool names) stays as it is.
 */

import { copyLookup, overrideLookup } from "../../i18n/copy";
import { LANG, languageRevision } from "../../i18n/runtime";

const SPECIALIST_ZH: Record<string, string> = {
  SCIENTIST:
    "主研究智能体。编写调用完整 host.* 工具集（bash、web_search/web_fetch、文件与 grep/glob 工具、委派、技能）的 Python，产出可发表级的图表、表格和报告。",
  SCOUT:
    "只读侦察。检索文献和你的文件（web_search、web_fetch、grep、glob、read_file），返回一份简明的线索图，不做任何写入。",
  GENERAL:
    "通用子智能体，处理一个独立的子任务；可使用完整工具集，并通过 host.delegate(...) 返回结构化结果。",
  REMOTE_GPU_PROVISIONER:
    "远程 GPU 配置专家。已有 SSH GPU 主机、但结构预测（fold）、ESM 突变打分或 ProteinMPNN 服务尚未就绪时，它检查主机，安装或找到真实的封装程序，验证后登记为可用能力。",
  PLAN: "规划智能体（计划模式）。调查并提出分步计划，不执行任何改动。",
  REVIEWER:
    "依据证据的审阅者。检查已完成的回答、执行轨迹和生成的产物，找出缺少依据的结论、缺失的交付物、溯源缺口和可复现性风险；不写文件，也不调用工具。",
};

const CONNECTOR_ZH: Record<string, string> = {
  example: "本地演示用 MCP 服务器（echo / now / calc / random_int），始终可用，无需安装。",
  "protein-design":
    "九个可审计的原子工具：骨架生成、序列设计、结构/复合物预测、Rosetta 打分与松弛、ESM-2 自然度和 OpenMM 能量最小化。后端和模型权重尚未就绪时，按一套明确、经金丝雀验证的流程启用。",
  filesystem: "读取和列出某个根目录下的文件（官方 MCP 服务器；需要 Node）。",
  fetch: "抓取网址并返回其内容（官方；需要 Node）。",
  time: "时间与时区工具（官方；需要 Node）。",
  "sequential-thinking": "结构化的分步推理工具（官方；需要 Node）。",
};

/**
 * SYNC-21: the description a fresh install's configured rows are seeded with
 * (the gateway's seed), which differs from the catalog's; still the
 * product's own words, so it is translated like the catalog's.
 */
const SEEDED_EN: Record<string, string> = {
  example: "Local demo MCP server: echo / now / calc / random_int.",
};

/**
 * Owner decision 31: the read-only scout was called EXPLORE, which read as
 * the autonomous Explore mode. It is SCOUT now and 侦察 in Chinese, with the
 * name the agent uses beside it.
 */
const SPECIALIST_NAME_ZH: Record<string, string> = {
  SCOUT: "侦察（SCOUT）",
};

/**
 * G-127: what a person reads for each built-in role -- a name and one
 * sentence about what it does for them. The role id the agent uses and the
 * description of its tools move into the row's details.
 */
const SPECIALIST_USER: Record<string, { en: [string, string]; zh: [string, string] }> = {
  SCIENTIST: {
    en: ["Research agent", "Does the analysis itself: writes and runs code, makes figures and tables, and writes up the results."],
    zh: ["研究智能体", "负责分析本身：编写并运行代码，制作图表，整理成报告。"],
  },
  SCOUT: {
    en: ["Scout", "Searches the literature and your files and comes back with a short map of leads, without changing anything."],
    zh: ["侦察", "检索文献和你的文件，带回一份简短的线索图，不做任何改动。"],
  },
  GENERAL: {
    en: ["General helper", "Takes one self-contained part of a task off the main agent's hands and hands back the result."],
    zh: ["通用助手", "接手任务里一个独立的部分，完成后把结果交回主智能体。"],
  },
  REMOTE_GPU_PROVISIONER: {
    en: ["GPU setup", "Gets a remote GPU machine ready for structure prediction and protein design, and checks the tools really work."],
    zh: ["GPU 配置", "把远程 GPU 主机准备好，用于结构预测和蛋白设计，并验证这些工具确实可用。"],
  },
  PLAN: {
    en: ["Planner", "Looks into the task and proposes a step-by-step plan before anything is changed."],
    zh: ["规划", "先调查任务、提出分步计划，在此之前不做任何改动。"],
  },
  REVIEWER: {
    en: ["Reviewer", "Checks a finished answer against its evidence and points out unsupported claims and missing pieces."],
    zh: ["审阅", "对照证据检查已完成的回答，指出缺乏依据的结论和遗漏的内容。"],
  },
};

function specialistUser(row: Record<string, unknown>): [string, string] | null {
  void languageRevision.value; // a render reading this repaints on a switch
  if (row.source !== "bundled") return null;
  const entry = SPECIALIST_USER[String(row.name ?? "")];
  if (!entry) return null;
  return LANG === "zh" ? entry.zh : entry.en;
}

/** G-127: a built-in role's user-facing name; a person's own is kept. */
export function specialistTitle(row: Record<string, unknown>): string {
  return specialistUser(row)?.[0] ?? specialistName(row);
}

/** G-127: one sentence on what a built-in role does for the user. */
export function specialistSummary(row: Record<string, unknown>): string {
  return specialistUser(row)?.[1] ?? specialistDescription(row);
}

/** G-127: true when the row has internal details worth a disclosure. */
export function specialistHasDetails(row: Record<string, unknown>): boolean {
  return specialistUser(row) !== null;
}

export const specialistDetailsT = copyLookup({
  zh: {
    "spec.details": "详情",
    "spec.agentName": "智能体使用的名称：",
  },
  en: {
    "spec.details": "Details",
    "spec.agentName": "Name the agent uses:",
  },
});

/** The badges beside a specialist's name. */
const BADGE_ZH: Record<string, string> = {
  primary: "主智能体",
  subagent: "子智能体",
  agent: "智能体",
  plan: "计划模式",
  custom: "自定义",
};

function zh(table: Record<string, string>, key: string): string | null {
  void languageRevision.value; // a render reading this repaints on a switch
  return LANG === "zh" ? (table[key] ?? null) : null;
}

/** A bundled specialist's description in the UI language. */
export function specialistDescription(row: Record<string, unknown>): string {
  const described = String(row.description ?? "");
  if (row.source !== "bundled") return described;
  return zh(SPECIALIST_ZH, String(row.name ?? "")) ?? described;
}

/** A bundled specialist's name in the UI language; a person's own is kept. */
export function specialistName(row: Record<string, unknown>): string {
  const name = String(row.name ?? "");
  if (row.source !== "bundled") return name;
  return zh(SPECIALIST_NAME_ZH, name) ?? name;
}

/**
 * A catalog connector's description in the UI language. A configured row
 * carries the copy it was added with; it is translated only while it is still
 * the catalog's own text (`catalog`), never once a person changed it.
 */
export function connectorDescription(id: unknown, description: unknown, catalog?: unknown): string {
  const described = String(description ?? "");
  const seeded = SEEDED_EN[String(id ?? "")] === described;
  if (catalog !== undefined && catalog !== description && !seeded) return described;
  return zh(CONNECTOR_ZH, String(id ?? "")) ?? described;
}

export function specialistBadge(word: string): string {
  return zh(BADGE_ZH, word) ?? word;
}

/**
 * SET-4: the Specialists and Connectors tabs were described in the agent's
 * API ("call with host.delegate(task, name=…)", "host.mcp.call(id, tool,
 * args)"). These say what a person can do instead; the generated
 * dictionaries are byte-checked extracts, so the correction lives here.
 */
export const settingsT = overrideLookup({
  zh: {
    "cust.specialists.desc": "可以把子任务交给这些专家智能体：内置角色和你自定义的专家。",
    "cust.connectors.desc": "MCP 工具服务器：连接外部工具后，智能体可以调用这些外部工具。",
  },
  en: {
    "cust.specialists.desc": "The agent can hand subtasks to these specialist agents: the built-in roles and your own.",
    "cust.connectors.desc": "MCP tool servers: once connected, the agent can call these external tools.",
  },
});

/**
 * The id shown beside a connector's name, or "" when it only repeats the name
 * (the seeded example connector read "Example example").
 */
export function connectorIdBadge(name: unknown, id: unknown): string {
  const plain = (value: unknown) => String(value ?? "").toLowerCase().replace(/[^a-z0-9]+/g, "");
  const shown = String(id ?? "");
  return plain(name) && plain(name) === plain(shown) ? "" : shown;
}
