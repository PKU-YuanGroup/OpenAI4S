import { copyLookup, type CopyTable } from "../../i18n/copy";
import { LANG } from "../../i18n/runtime";

export type SendCopyKey =
  | "send"
  | "queue"
  | "queuedBadge"
  | "reviewing"
  | "reviewFinding"
  | "planDesc"
  | "exploreDesc"
  | "modeChipTitle"
  | "technicalDetails"
  | "hideTechnicalDetails"
  | "subagentTask"
  | "subagentSteps"
  | "subagentStep"
  | "stepQuery";

/** Labels the generated F-07 dictionaries do not carry (app.js hard-coded them in English). */
const COPY: Record<"en" | "zh", Record<SendCopyKey, string>> = {
  en: {
    send: "Send",
    queue: "Queue: runs after the current turn",
    queuedBadge: "Queued · not sent yet",
    reviewing: "Reviewing",
    reviewFinding: "Review finding",
    planDesc: "Drafts a step-by-step plan for you to review; nothing runs until you approve it.",
    exploreDesc:
      "Works through the whole investigation on its own, without stopping to ask, and ends with a written report.",
    modeChipTitle: "{0} is on for your next messages: {1} Click to turn it off.",
    technicalDetails: "Technical details",
    hideTechnicalDetails: "Hide technical details",
    subagentTask: "Sub-agent · {0}",
    subagentSteps: "{0} steps inside",
    subagentStep: "1 step inside",
    stepQuery: "{0} “{1}”",
  },
  zh: {
    send: "发送",
    queue: "加入队列：当前任务结束后运行",
    queuedBadge: "排队中 · 尚未发送",
    reviewing: "正在审阅",
    reviewFinding: "审阅发现",
    planDesc: "先写出分步计划给你审阅，你批准后才开始执行。",
    exploreDesc: "不停下来询问，自主连续完成整个研究，最后写出报告。",
    modeChipTitle: "{0}已开启，作用于接下来发送的消息：{1}点击关闭。",
    technicalDetails: "技术细节",
    hideTechnicalDetails: "收起技术细节",
    subagentTask: "子智能体 · {0}",
    subagentSteps: "内含 {0} 个步骤",
    subagentStep: "内含 1 个步骤",
    stepQuery: "{0}：“{1}”",
  },
};

export function sendCopy(key: SendCopyKey, ...args: string[]): string {
  let text = COPY[LANG === "en" ? "en" : "zh"][key];
  args.forEach((value, index) => {
    text = text.split("{" + index + "}").join(value);
  });
  return text;
}

/**
 * CHAT-6: the words of a step's structured summary
 * (`host_dispatch._step_end_view` `summary_parts`). Each part names one of
 * these keys; `{n}`, `{name}`, `{reason}`, `{from}`, `{to}` and `{total}` are
 * its values. A key missing here makes the card fall back to the English line.
 */
export type SummaryCopyKey =
  | "failed"
  | "failedReason"
  | "lines"
  | "pastEnd"
  | "noMatch"
  | "active"
  | "notInstalled"
  | "rolledBack"
  | "charsRead"
  | "loaded"
  | "networkLimited"
  | "helpersLimited"
  | "switched"
  | "recommend"
  | "missing"
  | "installed"
  | "ready"
  | "inspected"
  | "restored"
  | "saved"
  | "done"
  | "folded"
  | "delegate.completed"
  | "delegate.partial"
  | "delegate.blocked"
  | "delegate.failed"
  | "delegate.stopped"
  | "delegate.started"
  | "delegate.malformed result"
  | "answered"
  | "agentDecides";

const SUMMARY_COPY: Record<"en" | "zh", Record<SummaryCopyKey, string>> = {
  en: {
    failed: "failed",
    failedReason: "failed: {reason}",
    lines: "lines {from}–{to} of {total}",
    pastEnd: "past the end ({total} lines)",
    noMatch: "no match",
    active: "active",
    notInstalled: "not installed",
    rolledBack: "rolled back",
    charsRead: "{n} chars read",
    loaded: "loaded",
    networkLimited: "network limited to {n}",
    helpersLimited: "helpers limited to {n}",
    switched: "→ {name}",
    recommend: "use {name}",
    missing: "{n} missing",
    installed: "installed {name}",
    ready: "ready",
    inspected: "inspected",
    restored: "restored as new version",
    saved: "saved",
    done: "done",
    folded: "folded",
    "delegate.completed": "completed",
    "delegate.partial": "partial",
    "delegate.blocked": "blocked",
    "delegate.failed": "failed",
    "delegate.stopped": "stopped",
    "delegate.started": "started",
    "delegate.malformed result": "malformed result",
    answered: "{n} of {total} answered",
    agentDecides: "left to the agent",
  },
  zh: {
    failed: "失败",
    failedReason: "失败：{reason}",
    lines: "第 {from}–{to} 行，共 {total} 行",
    pastEnd: "已超出文件末尾（共 {total} 行）",
    noMatch: "没有匹配",
    active: "已启用",
    notInstalled: "未安装",
    rolledBack: "已回滚",
    charsRead: "已读取 {n} 个字符",
    loaded: "已加载",
    networkLimited: "网络限于 {n}",
    helpersLimited: "辅助代码联网限于 {n}",
    switched: "→ {name}",
    recommend: "建议使用 {name}",
    missing: "缺少 {n} 个软件包",
    installed: "已安装 {name}",
    ready: "就绪",
    inspected: "已查看",
    restored: "已恢复为新版本",
    saved: "已保存",
    done: "完成",
    folded: "结构预测完成",
    "delegate.completed": "已完成",
    "delegate.partial": "部分完成",
    "delegate.blocked": "受阻",
    "delegate.failed": "失败",
    "delegate.stopped": "已停止",
    "delegate.started": "已启动",
    "delegate.malformed result": "结果格式有误",
    answered: "已回答 {n}/{total} 题",
    agentDecides: "交给智能体决定",
  },
};

/** `{n} {unit}` per language: English singular and plural, Chinese measure word. */
const SUMMARY_UNITS: Record<"en" | "zh", Record<string, readonly [string, string]>> = {
  en: {
    result: ["result", "results"],
    char: ["char", "chars"],
    byte: ["byte", "bytes"],
    database: ["database", "databases"],
    change: ["change", "changes"],
    item: ["item", "items"],
    step: ["step", "steps"],
    suggestion: ["suggestion", "suggestions"],
    version: ["version", "versions"],
    line: ["line", "lines"],
    env: ["env", "envs"],
    domain: ["domain", "domains"],
    child: ["child", "children"],
  },
  zh: {
    result: ["条结果", "条结果"],
    char: ["个字符", "个字符"],
    byte: ["字节", "字节"],
    database: ["个数据库", "个数据库"],
    change: ["处修改", "处修改"],
    item: ["项", "项"],
    step: ["步", "步"],
    suggestion: ["条建议", "条建议"],
    version: ["个版本", "个版本"],
    line: ["行", "行"],
    env: ["个运行环境", "个运行环境"],
    domain: ["个域名", "个域名"],
    child: ["个子智能体", "个子智能体"],
  },
};

function summaryLang(): "en" | "zh" {
  return LANG === "en" ? "en" : "zh";
}

/** A summary template in the UI language, or null when the key is not one of ours. */
export function summaryCopy(key: string, values: Record<string, string> = {}): string | null {
  const table = SUMMARY_COPY[summaryLang()] as Record<string, string>;
  if (!Object.prototype.hasOwnProperty.call(table, key)) return null;
  return table[key]!.replace(/\{(\w+)\}/g, (match, name: string) => values[name] ?? match);
}

/** "6 results" / "6 条结果"; null for a unit this table does not know. */
export function summaryCount(n: number, unit: string): string | null {
  const lang = summaryLang();
  const table = SUMMARY_UNITS[lang];
  if (!Object.prototype.hasOwnProperty.call(table, unit)) return null;
  const [one, many] = table[unit]!;
  return `${n.toLocaleString("en-US")} ${n === 1 ? one : many}`;
}

/**
 * The composer's newer actions (G-60 "Wrap up now", G-46 the Send menu,
 * G-47 side questions). Keys are namespaced `composer2.*` so the generated
 * dictionaries, which `copyLookup` reads first, can never shadow them.
 */
const COMPOSER_COPY: CopyTable = {
  en: {
    "composer2.wrapUp": "Wrap up now",
    "composer2.wrapUpTitle":
      "Ask the agent, at its next step and without stopping it, to finish with the evidence it already has",
    "composer2.wrapUpRequest":
      "Please wrap up now: finish with the evidence you already have, and say plainly what is left undone.",
    "composer2.wrapUpSent": "Asked the agent to wrap up at its next step",
    "composer2.wrapUpFailed": "Could not ask the agent to wrap up: {0}",
    // G-44: reasoning effort, a session option with an instance default.
    "composer2.effort": "Reasoning effort",
    "composer2.effortDesc": "How much the model thinks before it acts, in this session",
    "composer2.effort.low": "Low",
    "composer2.effort.medium": "Medium",
    "composer2.effort.high": "High",
    "composer2.effortDefault": "Default ({0})",
    "composer2.effortModelDefault": "The model's default",
    "composer2.effortSet": "Reasoning effort · {0}",
    "composer2.effortFailed": "Could not change the reasoning effort: {0}",
    "composer2.effortOff": "Not adjustable for this model",
    "composer2.effortOff.not_reasoning": "This model does not offer an adjustable reasoning effort",
    "composer2.effortOff.local_server": "A local model server takes no reasoning-effort setting",
    "composer2.effortOff.unknown_model": "This model's reasoning setting is not known, so none is sent",
    "composer2.effortOff.unknown_provider": "This provider takes no reasoning-effort setting",
    "composer2.effortOff.no_model": "No model is available for this session yet",
    // G-51: the model a sub-agent uses when its task names none.
    "composer2.subagent": "Sub-agent model",
    "composer2.subagentDesc": "The model a sub-agent uses when its task names none",
    "composer2.subagentDefault": "Default ({0})",
    "composer2.subagentMain": "Same as the main model",
    "composer2.subagentSet": "Sub-agent model · {0}",
    "composer2.subagentFailed": "Could not change the sub-agent model: {0}",
    // G-52: Settings -> General -> Model, the instance's model defaults together.
    "composer2.defaults.head": "Model",
    "composer2.defaults.desc":
      "The models this server uses by default. A session can change its own reasoning effort, sub-agent model and review model from its options menu.",
    "composer2.defaults.model": "Default model",
    "composer2.defaults.modelDesc": "New sessions start on it. Add, test and choose models on the Models page.",
    "composer2.defaults.openModels": "Open Models",
    "composer2.defaults.none": "No model configured yet",
    "composer2.defaults.effortDesc":
      "How much a reasoning model thinks before it acts, unless a session chooses otherwise. Models that take no setting ignore it.",
    "composer2.defaults.effortEnv": "Environment default: {0}",
    "composer2.defaults.subagentDesc": "The model a sub-agent runs on when its task names none.",
    "composer2.defaults.review": "Review model",
    "composer2.defaults.reviewDesc": "The model that reviews a finished answer when review is on.",
    "composer2.defaults.reviewSame": "Automatic: another saved model, else the agent's",
    "composer2.defaults.title": "Title model",
    "composer2.defaults.titleDesc":
      "A cheaper model on each session's own provider for writing session titles. Empty uses the session's model.",
    "composer2.defaults.titlePlaceholder": "Same as the session's model",
    "composer2.defaults.titleEnv": "OPENAI4S_TITLE_MODEL is {0}; a value saved here wins over it.",
    "composer2.defaults.save": "Save",
    "composer2.defaults.saved": "Saved",
    "composer2.defaults.failed": "Could not save the model defaults: {0}",
    // G-53: a profile's fallback model.
    "composer2.fallback": "If it declines or fails:",
    "composer2.fallbackDesc":
      "When this model declines a request, returns nothing, or cannot be reached after its retries, the turn continues once on this model and says so",
    "composer2.fallbackNone": "Stop (no fallback)",
    "composer2.fallbackSaved": "Fallback model saved",
    "composer2.fallbackFailed": "Could not save the fallback model: {0}",
    // G-47: a side question, answered without interrupting the session.
    "composer2.side": "Ask a side question",
    "composer2.sideDesc": "Answered from this conversation without interrupting the agent or adding to the transcript",
    "composer2.sideHead": "Side question · not added to the conversation",
    "composer2.sideThinking": "Answering…",
    "composer2.sideClose": "Dismiss the side question",
    "composer2.sideEmpty": "Type the question after /btw",
    "composer2.sideNoSession": "Open a session to ask a side question about it",
    "composer2.sideNoModel": "No model is configured, so a side question cannot be answered",
    "composer2.sideBusy": "The previous side question is still being answered",
    "composer2.sideFailed": "Could not answer the side question: {0}",
    "composer2.sideNoAnswer": "The model gave no answer.",
    // G-45: the composer's model menu.
    "composer2.model.menu": "Model",
    "composer2.model.environment": "Server configuration",
    "composer2.model.profile": "Saved model",
    "composer2.model.vision": "Vision",
    "composer2.model.reasoning": "Reasoning",
    "composer2.model.more": "More models…",
    "composer2.model.moreDesc": "Add, test and manage models in Settings",
    // G-46: the menu beside Send.
    "composer2.sendMenu": "More ways to send",
    "composer2.planFirst": "Plan first",
    "composer2.planFirstDesc": "Draft a step-by-step plan for this message to review before anything runs; plan mode stays as it was",
    "composer2.sendMenuEmpty": "Type a message first",
  },
  zh: {
    "composer2.wrapUp": "现在收尾",
    "composer2.wrapUpTitle": "不停止当前回合，在它的下一步请智能体用已有证据完成任务",
    "composer2.wrapUpRequest": "请现在收尾：用你已有的证据完成任务，并直接说明还有哪些没有做。",
    "composer2.wrapUpSent": "已请智能体在下一步收尾",
    "composer2.wrapUpFailed": "无法请智能体收尾：{0}",
    "composer2.effort": "推理强度",
    "composer2.effortDesc": "模型在行动前思考多少（仅本会话）",
    "composer2.effort.low": "低",
    "composer2.effort.medium": "中",
    "composer2.effort.high": "高",
    "composer2.effortDefault": "默认（{0}）",
    "composer2.effortModelDefault": "模型默认",
    "composer2.effortSet": "推理强度 · {0}",
    "composer2.effortFailed": "无法修改推理强度：{0}",
    "composer2.effortOff": "此模型不可调整",
    "composer2.effortOff.not_reasoning": "此模型不提供可调整的推理强度",
    "composer2.effortOff.local_server": "本地模型服务不接受推理强度设置",
    "composer2.effortOff.unknown_model": "无法确定此模型的推理参数，因此不发送任何设置",
    "composer2.effortOff.unknown_provider": "此提供方不接受推理强度设置",
    "composer2.effortOff.no_model": "此会话还没有可用的模型",
    "composer2.subagent": "子智能体模型",
    "composer2.subagentDesc": "子智能体的任务没有指定模型时使用的模型",
    "composer2.subagentDefault": "默认（{0}）",
    "composer2.subagentMain": "与主模型相同",
    "composer2.subagentSet": "子智能体模型 · {0}",
    "composer2.subagentFailed": "无法修改子智能体模型：{0}",
    "composer2.defaults.head": "模型",
    "composer2.defaults.desc": "这台服务器默认使用的模型。每个会话可以在会话选项菜单里修改自己的推理强度、子智能体模型和审阅模型。",
    "composer2.defaults.model": "默认模型",
    "composer2.defaults.modelDesc": "新会话从这个模型开始。在「模型」页添加、测试和选择模型。",
    "composer2.defaults.openModels": "打开模型页",
    "composer2.defaults.none": "还没有配置模型",
    "composer2.defaults.effortDesc": "推理模型在行动前思考多少，会话另选时以会话为准。不接受该设置的模型会忽略它。",
    "composer2.defaults.effortEnv": "环境变量默认值：{0}",
    "composer2.defaults.subagentDesc": "子智能体的任务没有指定模型时使用的模型。",
    "composer2.defaults.review": "审阅模型",
    "composer2.defaults.reviewDesc": "开启审阅时用来审阅最终回答的模型。",
    "composer2.defaults.reviewSame": "自动：另一个已保存的模型，没有则用智能体的模型",
    "composer2.defaults.title": "标题模型",
    "composer2.defaults.titleDesc": "在每个会话自己的服务商上用于生成会话标题的更便宜的模型。留空则使用会话的模型。",
    "composer2.defaults.titlePlaceholder": "与会话的模型相同",
    "composer2.defaults.titleEnv": "OPENAI4S_TITLE_MODEL 为 {0}；在这里保存的值优先。",
    "composer2.defaults.save": "保存",
    "composer2.defaults.saved": "已保存",
    "composer2.defaults.failed": "无法保存模型默认值：{0}",
    "composer2.fallback": "拒答或失败时：",
    "composer2.fallbackDesc": "当这个模型拒绝请求、返回空回复或多次重试后仍无法连接时，本轮改由所选模型继续一次，并在对话中说明",
    "composer2.fallbackNone": "停止（不换模型）",
    "composer2.fallbackSaved": "已保存备用模型",
    "composer2.fallbackFailed": "无法保存备用模型：{0}",
    "composer2.side": "顺带问一句",
    "composer2.sideDesc": "根据当前对话回答，不打断智能体，也不写入对话记录",
    "composer2.sideHead": "顺带一问 · 不写入对话",
    "composer2.sideThinking": "正在回答…",
    "composer2.sideClose": "关闭这条顺带一问",
    "composer2.sideEmpty": "请在 /btw 后面写上问题",
    "composer2.sideNoSession": "先打开一个会话，才能就它顺带提问",
    "composer2.sideNoModel": "还没有配置模型，无法回答顺带一问",
    "composer2.sideBusy": "上一条顺带一问还在回答中",
    "composer2.sideFailed": "无法回答顺带一问：{0}",
    "composer2.sideNoAnswer": "模型没有给出回答。",
    "composer2.model.menu": "模型",
    "composer2.model.environment": "服务器配置",
    "composer2.model.profile": "已保存的模型",
    "composer2.model.vision": "看图",
    "composer2.model.reasoning": "推理",
    "composer2.model.more": "更多模型…",
    "composer2.model.moreDesc": "在设置中添加、测试和管理模型",
    "composer2.sendMenu": "更多发送方式",
    "composer2.planFirst": "先出计划",
    "composer2.planFirstDesc": "先为这条消息写出分步计划，审阅后才开始执行；计划模式保持原样",
    "composer2.sendMenuEmpty": "请先输入消息",
  },
};

export const composerT = copyLookup(COMPOSER_COPY);
