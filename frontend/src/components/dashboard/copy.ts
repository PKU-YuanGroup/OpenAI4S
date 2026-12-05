import { LANG, tOptional } from "../../i18n/runtime";

/**
 * Dashboard hero copy. New strings live here so the generated F-07
 * `i18n/en.ts` / `zh.ts` extract stays byte-identical to `app.js`.
 */
const COPY: Record<"zh" | "en", Record<string, string>> = {
  zh: {
    "dash.hero.title": "从哪里继续？",
    "dash.hero.sub":
      "回到正在运行的分析，或新建一个项目。智能体会编写并运行 Python 与 R 代码、联网检索、调用技能，并把图表、报告和结构文件留在项目里。",
    // G-35: the header's kernel memory (the waiting count is sessions/copy.ts).
    "dash.count.compute": "内核内存 {0}",
    "dash.count.computeTip": "运行中的 {0} 个内核占用的内存",
    "dash.count.computeTip.one": "运行中的 {0} 个内核占用的内存",
  },
  en: {
    "dash.hero.title": "Where to next?",
    "dash.hero.sub":
      "Return to a running analysis or start a new project. The agent writes and runs Python and R, searches the web, calls skills, and keeps the figures, reports and structure files in the project.",
    "dash.count.compute": "{0} compute",
    "dash.count.computeTip": "Memory held by the {0} running kernels",
    // H-61: not "the 1 running kernels".
    "dash.count.computeTip.one": "Memory held by the running kernel",
  },
};

export function dashT(key: string): string {
  const fromDict = tOptional(key);
  if (fromDict != null) return fromDict;
  const table = COPY[LANG] || COPY.en;
  return table[key] || COPY.en[key] || key;
}

/** `dashT` with `{0}`, `{1}`… filled in. */
export function dashF(key: string, ...args: Array<string | number>): string {
  return dashT(key).replace(/\{(\d+)\}/g, (whole, index: string) => {
    const value = args[Number(index)];
    return value === undefined ? whole : String(value);
  });
}
