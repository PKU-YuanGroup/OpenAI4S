import { copyLookup } from "../../i18n/copy";

/** G-128: Settings -> Usage. */
export const usageT = copyLookup({
  en: {
    "usage.tab": "Usage",
    "usage.title": "Usage",
    "usage.sub":
      "Tokens your sessions used, summed from the model calls OpenAI4S already records. Nothing new is measured.",
    "usage.subTeam":
      "Tokens your own sessions used, summed from the model calls OpenAI4S already records. Other members' sessions are not included.",
    "usage.range": "Range",
    "usage.range.7": "Last 7 days",
    "usage.range.30": "Last 30 days",
    "usage.calls": "Model calls",
    "usage.fresh": "New input",
    "usage.cached": "Cached input",
    "usage.output": "Output",
    "usage.total": "Total tokens",
    "usage.unknown": "{0} model calls did not report their usage; they are counted as calls but add no tokens.",
    "usage.byDay": "By day",
    "usage.bySession": "By session",
    "usage.byModel": "By model",
    "usage.day": "Day",
    "usage.session": "Session",
    "usage.model": "Model",
    "usage.untitled": "Untitled session",
    "usage.deleted": "Deleted session",
    "usage.noModel": "Model not recorded",
    "usage.empty": "No model calls in this range.",
    "usage.open": "Open {0}",
    "usage.loading": "Reading usage…",
    // G-130
    "usage.cacheShare": "Input from cache",
    "usage.footnote":
      "New input is context sent to the model for the first time. Cached input is context sent again that the provider read back from its prompt cache; most providers bill it at a fraction of the new-input price, so two runs with the same total can cost very different amounts. Output includes any reasoning tokens. The counts are the provider's own, as reported with each call.",
  },
  zh: {
    "usage.tab": "用量",
    "usage.title": "用量",
    "usage.sub": "你的会话用掉的 token，按 OpenAI4S 已经记录的每次模型调用汇总，不做任何新的计量。",
    "usage.subTeam": "你自己的会话用掉的 token，按 OpenAI4S 已经记录的每次模型调用汇总；不包括其他成员的会话。",
    "usage.range": "时间范围",
    "usage.range.7": "最近 7 天",
    "usage.range.30": "最近 30 天",
    "usage.calls": "模型调用",
    "usage.fresh": "新输入",
    "usage.cached": "缓存输入",
    "usage.output": "输出",
    "usage.total": "token 合计",
    "usage.unknown": "有 {0} 次模型调用没有报告用量；它们计入调用次数，但不计入 token。",
    "usage.byDay": "按天",
    "usage.bySession": "按会话",
    "usage.byModel": "按模型",
    "usage.day": "日期",
    "usage.session": "会话",
    "usage.model": "模型",
    "usage.untitled": "未命名会话",
    "usage.deleted": "已删除的会话",
    "usage.noModel": "未记录模型",
    "usage.empty": "这段时间没有模型调用。",
    "usage.open": "打开 {0}",
    "usage.loading": "正在读取用量…",
    // G-130
    "usage.cacheShare": "来自缓存的输入",
    "usage.footnote":
      "新输入是第一次发给模型的上下文；缓存输入是再次发送、由服务商从提示缓存中读回的上下文，多数服务商只按新输入价格的一小部分计费，因此 token 总数相同的两次运行，费用可能相差很大。输出包含推理 token。这些数字都来自服务商随每次调用报告的用量。",
  },
});
