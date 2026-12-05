/**
 * Permission gate cards. Port of app.js:6460-6614.
 *
 * DOM class names (`.perm-card`, `.perm-card.resolved`, `.allowed`, `.denied`)
 * are frozen — they are in the E2E contract. Registry is null-proto so keys
 * like `__proto__` cannot pollute.
 */

import { LANG, t } from "../../i18n/runtime";
import { permCards, running, stepEls } from "../../stores/stream";
import { bytes } from "../artifacts/api";
import { autoModeStatus } from "../automode/status";
import { ruleRefusalText } from "../customize/permissions";
import { custTabLabel } from "../customize/tabs";
import { syncPendingApproval } from "../messages/approval";
import { el } from "../messages/dom";
import { down } from "../messages/scroll";
import { adoptIntoLiveStream, ensure, placeInLiveStream, type LiveStream } from "../messages/stream";
import { api, apiErrorText } from "../sessions/api";
import { hint } from "../sessions/chrome";
import { callLane } from "./host";
import { iconEl } from "./icon";
import { foldDownloadDecision } from "./step";
import { stepTitleText } from "./step-title";
import "./permission.css";

const PERM_SCOPE_KEYS: Record<string, string> = {
  once: "perm.scope.once",
  conversation: "perm.scope.conversation",
  project: "perm.scope.project",
  global: "perm.scope.global",
};

export function permScopeCn(s: string): string {
  return PERM_SCOPE_KEYS[s] ? t(PERM_SCOPE_KEYS[s]) : s;
}

type PermEvent = {
  decision_id?: string;
  frame_id?: string;
  tool?: string;
  /** The step view the request was asked from: its card's kind, title and input. */
  kind?: string;
  title?: string;
  target?: string;
  input?: Record<string, unknown>;
  sub_agent?: unknown;
  /** SCI-21: which sub-agent asks -- its name and the first sentence of its task. */
  sub_agent_name?: string;
  sub_agent_task?: string;
  dangerous?: unknown;
  policy_review_kind?: string;
  resolved_file_path?: string;
  scopes?: string[];
  suggested_patterns?: string[];
  /** Pick-one options: the chosen id is the decision's `pattern`. */
  choices?: Array<{ id?: string; label?: string }>;
  allow?: unknown;
  scope?: string;
};

type PermHandle = {
  card: HTMLElement;
  allow: HTMLButtonElement;
  deny: HTMLButtonElement;
  resolved: boolean;
  resolution?: unknown;
  /** What `markPermCard` was told, so a language switch can say it again. */
  allowed?: boolean;
  scope?: string | null;
  /** Re-say an open card's composed labels (the rule picker) after a language switch. */
  relabel?: () => void;
  /** Re-say the title, which is composed from the request (`permTitle`). */
  retitle?: () => void;
  /** What was asked: an allowed download folds into its download card (SCI-11). */
  request?: PermEvent;
};

function rec(value: unknown): Record<string, unknown> {
  return value && typeof value === "object" ? (value as Record<string, unknown>) : {};
}

export function permActionLine(m: PermEvent): { mono: boolean; text: string } {
  const inp = rec(m.input);
  const tool = m.tool;
  if (tool === "bash") return { mono: true, text: String(inp.command || m.target || "") };
  if (
    tool === "write_file" ||
    tool === "edit_file" ||
    tool === "read_file" ||
    tool === "save_artifact"
  ) {
    return { mono: true, text: String(inp.path || inp.filename || m.target || "") };
  }
  // The whole address, not only its host: the host alone does not say what is fetched.
  if (tool === "web_fetch" || tool === "web_download") {
    return { mono: true, text: String(inp.url || m.target || "") };
  }
  // G-87: a domain card raised by a fetch outside the allowlist categories
  // carries the fetch's own input, so it shows the whole address too.
  if (tool === "request_network_access") {
    return { mono: true, text: String(inp.url || inp.domain || m.target || "") };
  }
  if (tool === "web_search" || tool === SEARCH_FALLBACK) {
    return { mono: false, text: "“" + String(inp.query || m.target || "") + "”" };
  }
  if (tool === "env_setup" || tool === "env_create_task") {
    const packages = Array.isArray(inp.packages) ? inp.packages : [];
    return {
      mono: true,
      text: packages.length ? packages.join(" ") : String(inp.name || m.target || ""),
    };
  }
  if (tool === "mcp_call") {
    return { mono: true, text: String(inp.server || "") + "/" + String(inp.tool || "") };
  }
  if (tool === "delegate") {
    return { mono: false, text: String(inp.specialist || m.target || "") };
  }
  if (tool === "env_use") {
    return { mono: true, text: String(inp.name || m.target || "") };
  }
  if (tool === "dynamic_tool_define") {
    return { mono: true, text: String(inp.name || m.target || "") };
  }
  return { mono: true, text: String(m.target || "") };
}

/**
 * Feature-local copy for a card's title. The server words titles in English
 * ("Downloading from files.example.org"); the request already carries its
 * tool and input, so the kinds a user is asked about most are titled from
 * those, in the UI language. Any other kind falls back to the server's text
 * through the step-title templates.
 */
const TITLE_COPY: Record<"en" | "zh", Record<string, string>> = {
  en: {
    download: "Download {0} from {1}",
    downloadFrom: "Download from {0}",
    install: "Install {0} into {1}",
    installOnly: "Install {0}",
    useLocal: "Switch to your local environment {0}",
    use: "Switch to the {0} environment",
    createTask: "Create the {0} environment for this task",
    createTaskOnly: "Create a new environment for this task",
  },
  zh: {
    download: "从 {1} 下载 {0}",
    downloadFrom: "从 {0} 下载",
    install: "安装 {0} 到 {1}",
    installOnly: "安装 {0}",
    useLocal: "切换到本机环境 {0}",
    use: "切换到 {0} 环境",
    createTask: "为这个任务新建环境 {0}",
    createTaskOnly: "为这个任务新建一个环境",
  },
};

function titleCopy(key: string, ...args: string[]): string {
  let text = TITLE_COPY[LANG === "zh" ? "zh" : "en"][key] || key;
  args.forEach((value, index) => {
    text = text.split("{" + index + "}").join(value);
  });
  return text;
}

function hostOf(url: string): string {
  return url.replace(/^https?:\/\/(www\.)?/i, "").split(/[/?#]/)[0] || "";
}

function lastSegment(path: string): string {
  return path.replace(/\\/g, "/").split(/[?#]/)[0]!.split("/").filter(Boolean).pop() || "";
}

/**
 * Where a download lands, as a path inside the workspace. An absolute path
 * (or one that climbs out) is shown by its file name only: a card never
 * prints a local directory.
 */
export function workspaceTarget(path: unknown): string {
  const raw = String(path || "").trim().replace(/\\/g, "/").replace(/^(\.\/)+/, "");
  if (!raw) return "";
  const escapes = raw.startsWith("/") || raw.startsWith("~") || /^[A-Za-z]:/.test(raw) || raw.split("/").includes("..");
  return escapes ? lastSegment(raw) : raw;
}

export function permTitle(m: PermEvent): string {
  const inp = rec(m.input);
  if (m.tool === "web_download") {
    const url = String(inp.url || "");
    const host = hostOf(url) || String(m.target || "");
    const file = lastSegment(String(inp.path || "")) || (hostOf(url) ? lastSegment(url.replace(/^https?:\/\/[^/]*/i, "")) : "");
    if (host) return file ? titleCopy("download", file, host) : titleCopy("downloadFrom", host);
  }
  if (m.tool === "env_setup" && Array.isArray(inp.packages) && inp.packages.length) {
    const packages = inp.packages.map(String).join(", ");
    return inp.environment ? titleCopy("install", packages, String(inp.environment)) : titleCopy("installOnly", packages);
  }
  if (m.tool === "env_use" && inp.name) {
    return titleCopy(inp.local === true ? "useLocal" : "use", String(inp.name));
  }
  if (m.tool === "env_create_task") {
    const name = String(inp.environment || inp.target_env_name || "");
    return name ? titleCopy("createTask", name) : titleCopy("createTaskOnly");
  }
  return m.title ? stepTitleText(String(m.title)) : t("perm.title.run", m.tool);
}

/** Feature-local copy for the context a card shows before the user decides. */
const CONTEXT_COPY: Record<"en" | "zh", Record<string, string>> = {
  en: {
    downloadTo: "Saves to the workspace as: {0}",
    downloadSize: "Size: {0}",
    downloadLimit: "Size is not known before the download; it stops at {0}.",
    downloadWhy:
      "A download asks first because it writes a file into this project; reading a web page writes nothing and does not ask.",
    installInto: "Installs into: {0}",
    installKeep:
      "Packages already in this environment keep their versions; an install that would change one is refused.",
    installOnce: "Every install asks; this approval is not remembered.",
    installAppEnv: "This is the environment OpenAI4S itself runs in: the packages go next to the app's own.",
    installShared: "Every session that uses {0} sees these packages, not only this one.",
    installThisEnv: "this environment",
    installPrivate: "Only this session's environment changes.",
    installUndo: "To undo, uninstall them from that environment; Settings → {0} shows what each environment has.",
    installInterpreter: "Interpreter: {0}",
    installUndoCommand: "Undo with: {0}",
    localEnv:
      "This is one of your own conda environments, not one OpenAI4S set up. If you allow it, the following cells run with its interpreter.",
    runsIn: "Runs in the {0} environment (python → {1})",
    cwd: "Working directory: {0}",
    sandboxOn: "Kernel sandbox: on ({0}); network {1}",
    sandboxOff: "Kernel sandbox: not enforced; the command can reach the network and files outside the workspace",
    networkBlocked: "blocked",
    networkAllowed: "allowed",
    toolDescription: "What it does",
    toolCode: "Code that will run ({0} characters)",
    toolInput: "Input schema",
    subAgentTask: "Asked by the sub-agent working on: {0}",
    subAgentNamed: "Asked by the sub-agent {0}",
    envReason: "The agent's reason: {0}",
    details: "Details",
    networkReason: "“{0}”",
    agentSupplied: "Reason supplied by the agent, not checked by OpenAI4S.",
    networkOutside:
      "{0} is outside the allowlist categories switched on in {1}. Allowing it here does not switch a category on; a wider scope remembers this host only.",
    taskEnvName: "New environment: {0}",
    taskEnvPython: "Python version: {0}",
    taskEnvChannel: "Packages come only from the {0} channel.",
    taskEnvWhere: "Built in the OpenAI4S data folder; no existing environment changes.",
    taskEnvWhereOther: "Built in: {0}; no existing environment changes.",
    taskEnvSwitch:
      "Once it is built, this session's Python kernel switches to it from the next cell. The build can take minutes.",
    taskEnvOnce: "Every new environment asks; this approval is not remembered.",
    taskEnvInvalid: "The request is not valid: {0}",
  },
  zh: {
    downloadTo: "保存到工作区：{0}",
    downloadSize: "大小：{0}",
    downloadLimit: "下载前无法得知大小；超过 {0} 会中止。",
    downloadWhy: "下载会把文件写进这个项目，所以要先询问；读取网页不写文件，不需要询问。",
    installInto: "安装到：{0}",
    installKeep: "这个环境里已安装的包保持原版本；需要改动它们的安装会被拒绝。",
    installOnce: "每次安装都会询问；这次批准不会被记住。",
    installAppEnv: "这是 OpenAI4S 自身运行所用的环境：包会装在应用自己的依赖旁边。",
    installShared: "所有使用 {0} 的会话都会看到这些包，不只是这个会话。",
    installThisEnv: "这个环境",
    installPrivate: "只改动这个会话的环境。",
    installUndo: "如需撤销，从该环境中卸载这些包；设置 → {0} 中可以看到每个环境装了什么。",
    installInterpreter: "解释器：{0}",
    installUndoCommand: "撤销命令：{0}",
    localEnv:
      "这是你本机的 conda 环境，不是 OpenAI4S 自带的环境。允许后，后续单元会用它的解释器运行。",
    runsIn: "运行环境：{0}（python → {1}）",
    cwd: "工作目录：{0}",
    sandboxOn: "内核沙盒：已启用（{0}），网络{1}",
    sandboxOff: "内核沙盒：未强制，命令可以联网、可以访问工作区以外的文件",
    networkBlocked: "已阻止",
    networkAllowed: "可访问",
    toolDescription: "用途",
    toolCode: "将要运行的代码（{0} 个字符）",
    toolInput: "输入参数结构",
    subAgentTask: "发起请求的子智能体正在做：{0}",
    subAgentNamed: "发起请求的子智能体：{0}",
    envReason: "智能体给出的原因：{0}",
    details: "详情",
    networkReason: "“{0}”",
    agentSupplied: "以上理由由智能体提供，OpenAI4S 未核实。",
    networkOutside: "{0} 不在 {1} 中已开启的白名单分类里。在这里允许不会开启任何分类；选择更大的范围只会记住这个域名。",
    taskEnvName: "新环境：{0}",
    taskEnvPython: "Python 版本：{0}",
    taskEnvChannel: "包只从 {0} 频道获取。",
    taskEnvWhere: "建在 OpenAI4S 数据目录里；不改动任何已有环境。",
    taskEnvWhereOther: "建在：{0}；不改动任何已有环境。",
    taskEnvSwitch: "构建完成后，这个会话的 Python 内核从下一个单元起切换到它。构建可能需要几分钟。",
    taskEnvOnce: "每次新建环境都会询问；这次批准不会被记住。",
    taskEnvInvalid: "请求无效：{0}",
  },
};

function ctx(key: string, ...args: string[]): string {
  let text = CONTEXT_COPY[LANG === "zh" ? "zh" : "en"][key] || key;
  args.forEach((value, index) => {
    text = text.split("{" + index + "}").join(value);
  });
  return text;
}

/**
 * Plain-text lines and code blocks a card needs so the user knows what they
 * are approving: which environment an install or shell command touches,
 * whether the kernel sandbox holds, and the full code of a dynamic tool.
 *
 * G-92: `details` are the implementation facts behind a shell command -- the
 * interpreter path, the working directory, the sandbox backend -- shown in a
 * collapsed block, so the card body is the command and one plain sentence. A
 * sandbox that is not enforced stays in `lines`: that is a risk to decide on,
 * not a detail.
 */
export function permContext(m: PermEvent): {
  lines: string[];
  code: Array<{ label: string; text: string }>;
  details: string[];
} {
  const inp = rec(m.input);
  const lines: string[] = [];
  const details: string[] = [];
  const code: Array<{ label: string; text: string }> = [];
  // SCI-21: two sub-agents of one kind ran side by side; the card said only
  // "Sub-agent". The request names which one, by its task.
  if (m.sub_agent) {
    const task = String(m.sub_agent_task || "").trim();
    const name = String(m.sub_agent_name || "").trim();
    if (task) lines.push(ctx("subAgentTask", name ? `${task} (${name})` : task));
    else if (name) lines.push(ctx("subAgentNamed", name));
  }
  if (m.tool === "web_download") {
    const target = workspaceTarget(inp.path);
    if (target) lines.push(ctx("downloadTo", target));
    // Known only when the request states it; otherwise the cap it will stop at.
    const size = Number(inp.size_bytes);
    const limit = Number(inp.max_bytes);
    if (Number.isFinite(size) && size > 0) lines.push(ctx("downloadSize", bytes(size)));
    else if (Number.isFinite(limit) && limit > 0) lines.push(ctx("downloadLimit", bytes(limit)));
    // SCI-11: reading a page went through, a download of the same site asked.
    lines.push(ctx("downloadWhy"));
  } else if (m.tool === "env_setup") {
    // G-27: where the packages go, who else sees them, and how to undo it.
    // `target_is_app_env` / `affects_all_sessions` come from the install
    // payload when the server knows them; absent, the card claims neither.
    const env = String(inp.environment || "");
    const top = rec(m);
    const flag = (key: string): unknown => (key in inp ? inp[key] : top[key]);
    if (env) lines.push(ctx("installInto", env));
    if (flag("target_is_app_env") === true) lines.push(ctx("installAppEnv"));
    const shared = flag("affects_all_sessions");
    if (shared === true) lines.push(ctx("installShared", env || ctx("installThisEnv")));
    else if (shared === false) lines.push(ctx("installPrivate"));
    lines.push(ctx("installKeep"));
    lines.push(ctx("installOnce"));
    lines.push(ctx("installUndo", custTabLabel("compute")));
    const interpreter = String(inp.interpreter || "");
    if (interpreter) {
      details.push(ctx("installInterpreter", interpreter));
      const names = (Array.isArray(inp.packages) ? inp.packages : [])
        .map((p) => String(p).split(/[\s\[<>=!~;@]/)[0] || "")
        .filter(Boolean);
      if (names.length) details.push(ctx("installUndoCommand", `${interpreter} -m pip uninstall ${names.join(" ")}`));
    }
  } else if (m.tool === "env_create_task") {
    // G-21: built like the install card -- what is built, from where, where
    // it lands and what happens next. Every field is optional: a card stored
    // by an older daemon, or one whose arguments did not validate, claims
    // only what it carries.
    const text = (value: unknown): string => (typeof value === "string" ? value.trim() : "");
    const invalid = text(inp.error);
    if (invalid) lines.push(ctx("taskEnvInvalid", invalid));
    const name = text(inp.environment) || text(inp.target_env_name);
    if (name) lines.push(ctx("taskEnvName", name));
    const python = text(inp.python);
    if (python) lines.push(ctx("taskEnvPython", python));
    const channel = text(inp.channel);
    if (channel) lines.push(ctx("taskEnvChannel", channel));
    const where = text(inp.location);
    if (where === "OpenAI4S data folder") lines.push(ctx("taskEnvWhere"));
    else if (where) lines.push(ctx("taskEnvWhereOther", where));
    if (!invalid) lines.push(ctx("taskEnvSwitch"));
    const reason = text(inp.reason).replace(/\s+/g, " ");
    if (reason) {
      lines.push(ctx("envReason", reason.length > 300 ? reason.slice(0, 300) + "…" : reason));
      lines.push(ctx("agentSupplied"));
    }
    lines.push(ctx("taskEnvOnce"));
  } else if (m.tool === "request_network_access") {
    // G-89: the reason the agent gave for reaching this domain, quoted and
    // marked as the agent's own words: it is model text, not a verified fact.
    const reason = String(inp.reason || "").trim().replace(/\s+/g, " ");
    if (reason) {
      lines.push(ctx("networkReason", reason.length > 600 ? reason.slice(0, 600) + "…" : reason));
      lines.push(ctx("agentSupplied"));
    }
    // G-87: raised by the fetch itself (no reason of the agent's), because the
    // host is outside the allowlist categories that are switched on.
    if (!reason && inp.url) {
      lines.push(ctx("networkOutside", String(m.target || ""), t("common.settings") + " → " + custTabLabel("network")));
    }
  } else if (m.tool === "env_use") {
    // SCI-21: the reason the model gave for the switch, in its own words.
    const reason = String(inp.reason || "").trim();
    if (reason) lines.push(ctx("envReason", reason));
    if (inp.local === true) lines.push(ctx("localEnv"));
  } else if (m.tool === "bash") {
    if (inp.environment) {
      details.push(ctx("runsIn", String(inp.environment), String(inp.python || "?")));
    }
    if (inp.cwd) details.push(ctx("cwd", String(inp.cwd)));
    const sandbox = rec(inp.sandbox);
    if (Object.keys(sandbox).length) {
      if (sandbox.enforced === true) {
        details.push(
          ctx(
            "sandboxOn",
            String(sandbox.backend || "sandbox"),
            ctx(sandbox.network === "blocked" ? "networkBlocked" : "networkAllowed"),
          ),
        );
      } else {
        lines.push(ctx("sandboxOff"));
      }
    }
  } else if (m.tool === "dynamic_tool_define") {
    if (inp.description) lines.push(ctx("toolDescription") + ": " + String(inp.description));
    const implementation = typeof inp.implementation === "string" ? inp.implementation : "";
    if (implementation) {
      code.push({ label: ctx("toolCode", String(implementation.length)), text: implementation });
    }
    if (inp.input_schema && typeof inp.input_schema === "object") {
      code.push({ label: ctx("toolInput"), text: JSON.stringify(inp.input_schema, null, 2) });
    }
  }
  return { lines, code, details };
}

/**
 * Every card starts at "once": a standing rule is written only when the user
 * widens the scope. It used to start at "this conversation" with the whole
 * raw command as the rule -- a rule the next, different command never matched.
 */
export function defaultRememberScope(_m: PermEvent): string {
  return "once";
}

const ALL_SCOPES = ["once", "conversation", "project", "global"];

/**
 * The scopes a card offers. A package install asks every time (owner decision
 * 1): the server sends only "once" for it and refuses a wider allow. A request
 * stored before that rule still carries every scope, so an install is held to
 * "once" here as well.
 */
export function rememberScopes(m: PermEvent): string[] {
  // G-21: a task environment is built only on a fresh "once" too.
  if (m.tool === "env_setup" || m.tool === "env_create_task") return ["once"];
  return m.scopes && m.scopes.length ? m.scopes : ALL_SCOPES;
}

/**
 * The rule a widened scope starts from, never `*`. For a shell command that is
 * its prefix (`python3 -c *`): the exact string never comes back. The server
 * offers a prefix only for a single simple command, and a wildcard bash rule
 * only ever covers single simple commands. Other tools start from their exact
 * target (a path, a domain, a server/tool), which does recur.
 *
 * G-90: a two-word command (`Rscript analysis.R`, `which python3`) is
 * remembered at the program (`Rscript *`): its second word is the argument
 * that changes from call to call, so `Rscript analysis.R *` asked again for
 * the next script. The server also matches a `<command> *` rule against the
 * bare `<command>`, so a rule already saved in that shape answers it.
 */
export function defaultRememberPattern(m: PermEvent): string {
  const patterns = (m.suggested_patterns || []).filter((p) => !!p && p !== "*");
  if (m.tool === "bash") {
    const words = String(m.target || "").trim().split(/\s+/).filter(Boolean);
    if (words.length === 2) {
      const program = patterns.find((p) => p === words[0] + " *");
      if (program) return program;
    }
    const prefix = patterns.find((p) => p.endsWith(" *"));
    if (prefix) return prefix;
  }
  return patterns[0] || String(m.target || "");
}

/** Feature-local copy for the "remember as" rule picker. */
const RULE_COPY: Record<"en" | "zh", Record<string, string>> = {
  en: {
    exactCommand: "This exact command",
    everything: "Everything (not recommended)",
    prefixNote:
      "Covers single commands that start like this; a chain with ; && | or > still asks.",
    everythingNote: "Allows every call of this kind in the chosen scope without asking.",
  },
  zh: {
    exactCommand: "仅这条命令",
    everything: "全部（不建议）",
    prefixNote: "放行以此开头的单条命令；含 ; && | > 等的组合命令仍会询问。",
    everythingNote: "在所选范围内，这类操作全部不再询问。",
  },
};

function ruleCopy(key: string): string {
  return RULE_COPY[LANG === "zh" ? "zh" : "en"][key] || key;
}

function ruleChipLabel(m: PermEvent, pattern: string): string {
  if (pattern === "*") return ruleCopy("everything");
  if (m.tool === "bash" && pattern === String(m.target || "")) return ruleCopy("exactCommand");
  return pattern;
}

function ruleNote(m: PermEvent, pattern: string): string {
  if (pattern === "*") return ruleCopy("everythingNote");
  if (m.tool === "bash" && pattern.endsWith(" *")) return ruleCopy("prefixNote");
  return "";
}

/**
 * G-91: feature-local copy for what each remember scope means -- how long it
 * lasts and what it covers -- and for the preview of the rule a widened scope
 * saves. The card used to offer four bare labels.
 */
const SCOPE_COPY: Record<"en" | "zh", Record<string, string>> = {
  en: {
    once: "Only this call. Nothing is saved.",
    conversation: "Until this conversation ends.",
    project: "Remembered for this project, in all its conversations.",
    global: "Remembered across all projects.",
    whereConversation: "this conversation",
    whereProject: "this project",
    whereGlobal: "all projects",
    preview: "Rule to save: {0} · {1} · for {2}. Allow saves it as allow, Deny as deny; change it any time in {3}.",
  },
  zh: {
    once: "只这一次，不保存规则。",
    conversation: "到这个对话结束为止。",
    project: "在这个项目的所有对话中记住。",
    global: "在所有项目中记住。",
    whereConversation: "这个对话",
    whereProject: "这个项目",
    whereGlobal: "所有项目",
    preview: "将保存的规则：{0} · {1} · 适用于{2}。点“允许”存为允许，点“拒绝”存为拒绝；随时可在 {3} 中修改。",
  },
};

function scopeCopy(key: string, ...args: string[]): string {
  let text = SCOPE_COPY[LANG === "zh" ? "zh" : "en"][key] ?? "";
  args.forEach((value, index) => {
    text = text.split("{" + index + "}").join(value);
  });
  return text;
}

/** One line on how long a remember scope lasts and what it covers ("" for an unknown scope). */
export function scopeDescription(scope: string): string {
  return ["once", "conversation", "project", "global"].includes(scope) ? scopeCopy(scope) : "";
}

/** Where a standing rule is changed: "Settings → Permissions", in the UI language. */
function permissionsSettingsPath(): string {
  return t("common.settings") + " → " + custTabLabel("permissions");
}

/**
 * The rule a decision with a widened scope saves, as one sentence: tool,
 * pattern, the scope it applies to and where to change it. "" for "once",
 * which saves nothing.
 */
export function rulePreview(tool: string, pattern: string, scope: string): string {
  const where = { conversation: "whereConversation", project: "whereProject", global: "whereGlobal" }[scope];
  if (!where) return "";
  return scopeCopy("preview", tool || "*", pattern || "*", scopeCopy(where), permissionsSettingsPath());
}

/**
 * G-93: the first approval card of a session, while Auto Mode is off, points
 * at Auto Mode with a button that opens where it is set (the session options
 * menu). It never switches anything on: that stays the user's choice.
 */
const AUTOMODE_COPY: Record<"en" | "zh", Record<string, string>> = {
  en: {
    pointer: "Approving routine steps one by one? Auto Mode can review approvals for you.",
    open: "Open Auto Mode settings",
  },
  zh: {
    pointer: "需要逐条批准常规操作？自动模式可以替你审核审批。",
    open: "打开自动模式设置",
  },
};

function autoModeCopy(key: string): string {
  return AUTOMODE_COPY[LANG === "zh" ? "zh" : "en"][key] || key;
}

/** Sessions whose first card already carried the pointer (this page's lifetime). */
const autoModePointerShown = new Set<string>();

/** Test support: forget which sessions were shown the pointer. */
export function resetAutoModePointer(): void {
  autoModePointerShown.clear();
}

/** True only when the session's Auto Mode is known to be on (a preset, or approvals it reviews). */
export function autoModeIsOn(): boolean {
  const status = autoModeStatus();
  if (status.phase !== "ready") return false;
  const selection = status.view.selection;
  return selection.preset === "autonomous" || selection.approvals_reviewer === "auto_review";
}

function takeAutoModePointer(frameId: string): boolean {
  if (!frameId || autoModePointerShown.has(frameId) || autoModeIsOn()) return false;
  autoModePointerShown.add(frameId);
  return true;
}

/** Open the session options menu, where Auto Mode is shown and set. */
function openAutoModeSetting(): void {
  const button = typeof document !== "undefined" ? document.getElementById("session-options-btn") : null;
  if (button) (button as HTMLElement).click();
}

/** The one-line pointer and its button; `paint` re-says it in the current language. */
function autoModePointer(): { node: HTMLElement; paint: () => void } {
  const node = el("div", "perm-automode");
  const text = el("span", "perm-automode-text");
  const button = el("button", "perm-automode-btn") as HTMLButtonElement;
  button.type = "button";
  button.onclick = () => openAutoModeSetting();
  node.appendChild(text);
  node.appendChild(button);
  const paint = (): void => {
    text.textContent = autoModeCopy("pointer");
    button.textContent = autoModeCopy("open");
  };
  paint();
  return { node, paint };
}

/** Feature-local copy: `i18n/en.ts` / `zh.ts` are generated extracts of app.js. */
const RESOLVING_COPY: Record<"en" | "zh", string> = {
  en: "Decision received; it is still being recorded.",
  zh: "已收到决定，正在记录。",
};

/** The Host's Doubao-quota fallback prompt (`openai4s/host/search.py`). */
const SEARCH_FALLBACK = "web_search_fallback";
const CHOICE_COPY: Record<"en" | "zh", Record<string, string>> = {
  en: {
    title: "Doubao search quota is spent",
    sub: "Finish this search with another engine? Pick one and allow; deny and this search returns the quota error.",
    choose: "Use instead",
  },
  zh: {
    title: "豆包搜索配额已用尽",
    sub: "要换用其他搜索引擎完成这次搜索吗？选一个引擎后允许；拒绝则这次搜索直接返回配额错误。",
    choose: "换用",
  },
};

function choiceCopy(key: string): string {
  return CHOICE_COPY[LANG === "zh" ? "zh" : "en"][key] || key;
}

/** Outcomes a stored request can have that the live allow/deny copy cannot say. */
const OUTCOME_COPY: Record<"en" | "zh", Record<string, string>> = {
  en: {
    timed_out: "Timed out · not run",
    cancelled: "Cancelled with the turn · not run",
    failed: "Could not be recorded · not run",
    reason: "Reason: {0}",
    decidedElsewhere: "This approval was already decided elsewhere; the card now shows that decision.",
  },
  zh: {
    timed_out: "已超时 · 未执行",
    cancelled: "已随任务取消 · 未执行",
    failed: "未能记录 · 未执行",
    reason: "原因：{0}",
    decidedElsewhere: "该审批已在别处处理，卡片已更新为该决定。",
  },
};

function outcomeCopy(key: string, arg = ""): string {
  return (OUTCOME_COPY[LANG === "zh" ? "zh" : "en"][key] || key).replace("{0}", arg);
}

/**
 * A fixed card label that follows a language switch: `data-i18n` makes the
 * switch's static repaint (`applyStaticI18n`) re-translate it in place, so an
 * open card keeps whatever the user already typed or picked.
 */
function labelEl(tag: string, className: string, key: string): HTMLElement {
  const node = el(tag, className, t(key));
  node.setAttribute("data-i18n", key);
  return node;
}

/**
 * Say every decided card's outcome again in the language just applied. Its
 * status line is composed (a scope, a reason, a feature-local outcome), so the
 * static repaint cannot re-translate it: "Allowed" stayed "已允许".
 */
export function relabelPermissionCards(): void {
  const reg = registry();
  for (const id of Object.keys(reg)) {
    const h = reg[id];
    if (h && h.card.isConnected && h.retitle) h.retitle();
    if (h && h.resolved && h.card.isConnected) markPermCard(id, !!h.allowed, h.scope ?? null, h.resolution);
    else if (h && !h.resolved && h.card.isConnected && h.relabel) h.relabel();
  }
}

function statusLine(card: HTMLElement): HTMLElement {
  let st = card.querySelector(".perm-status") as HTMLElement | null;
  if (!st) {
    st = el("div", "perm-status");
    card.appendChild(st);
  }
  return st;
}

/** Accepted, commit in flight: the buttons stay down until permission_resolved. */
function showResolving(card: HTMLElement): void {
  statusLine(card).textContent = RESOLVING_COPY[LANG === "zh" ? "zh" : "en"];
}

function registry(): Record<string, PermHandle> {
  let reg = permCards.value as Record<string, PermHandle> | null;
  if (!reg) {
    reg = Object.create(null) as Record<string, PermHandle>;
    permCards.value = reg;
  }
  return reg;
}

type StepTwin = { card: HTMLElement; step: { kind?: unknown; title?: unknown; input?: unknown; status?: unknown } };

/**
 * The step card this request was asked from: the same view (kind, title and
 * input) the Host projected both from, newest first, and not one that ran.
 */
function stepTwin(request: PermEvent): StepTwin | null {
  if (!request.kind || !request.title) return null;
  const input = JSON.stringify(request.input ?? null);
  const handles = Object.values((stepEls.value || {}) as Record<string, StepTwin | undefined>);
  for (let i = handles.length - 1; i >= 0; i--) {
    const handle = handles[i];
    if (!handle || !handle.card || !handle.step) continue;
    const step = handle.step;
    if (step.kind !== request.kind || step.title !== request.title || step.status === "done") continue;
    if (JSON.stringify(step.input ?? null) === input) return handle;
  }
  return null;
}

/**
 * PERM-2: a request that was not allowed left two cards saying the same
 * thing -- its step ("You declined · not run", with the reason) and the
 * decided approval ("Denied · Reason: …"). The approval goes inside its step
 * card, one click away, as an allowed download's does (SCI-11). False when no
 * such step card is on screen: the approval stays where it is.
 */
function foldRefusedDecision(card: HTMLElement, request: PermEvent): boolean {
  const parent = card.parentElement;
  if (parent && parent.classList.contains("s-children")) return true;
  const twin = stepTwin(request);
  if (!twin) return false;
  let box = (Array.from(twin.card.children) as HTMLElement[]).find((kid) => kid.classList.contains("s-children"));
  if (!box) {
    box = el("div", "s-children");
    twin.card.appendChild(box);
  }
  box.appendChild(card);
  return true;
}

export function markPermCard(
  id: string,
  allowed: boolean,
  scope: string | null,
  resolution: unknown,
): void {
  const reg = registry();
  if (!Object.prototype.hasOwnProperty.call(reg, id)) return;
  const h = reg[id];
  if (!h) return;
  h.resolved = true;
  h.resolution = resolution || null;
  h.allowed = allowed;
  h.scope = scope;
  if (h.allow) h.allow.disabled = true;
  if (h.deny) h.deny.disabled = true;
  h.card.classList.add("resolved", allowed ? "allowed" : "denied");
  const st = statusLine(h.card);
  const res = rec(resolution);
  const afterRestart = res.resolution_context === "after_restart";
  const outcome = !allowed && typeof res.state === "string" &&
    ["timed_out", "cancelled", "failed"].includes(res.state) ? res.state : "";
  st.textContent = outcome
    ? outcomeCopy(outcome)
    : afterRestart
    ? allowed
      ? t("perm.status.afterRestartAllowed")
      : t("perm.status.afterRestartDenied")
    : allowed
      ? scope && scope !== "once"
        ? t("perm.status.allowedScope", permScopeCn(scope))
        : t("perm.status.allowed")
      : t("perm.status.denied");
  // A denial's reason is part of the decision: every tab, and a reload, shows
  // the one the deciding user typed (it used to survive only in that tab's
  // input box).
  const reason = !allowed && !outcome && typeof res.message === "string" ? res.message.trim() : "";
  h.card.querySelector(".perm-reason")?.remove();
  if (reason) st.after(el("div", "perm-reason", outcomeCopy("reason", reason)));
  const oldContinue = h.card.querySelector(".perm-continue");
  if (oldContinue) oldContinue.remove();
  if (allowed && res.requires_continue === true) {
    const cont = el("button", "perm-continue", t("perm.btn.continueReplan")) as HTMLButtonElement;
    cont.onclick = async () => {
      if (running.value) {
        hint(t("toast.running"), false, true);
        return;
      }
      cont.disabled = true;
      try {
        await callLane("send", t("perm.continuePrompt"));
      } finally {
        if (cont.isConnected && !running.value) cont.disabled = false;
      }
    };
    h.card.appendChild(cont);
  }
  // SCI-11: an allowed download is shown once, as its download card.
  if (allowed && h.card.isConnected && h.request) foldDownloadDecision(h.card, h.request);
  // PERM-2: so is a request that was not allowed, as its step card.
  if (!allowed && h.card.isConnected && h.request) foldRefusedDecision(h.card, h.request);
  // Not while a reopen paints history off-DOM: that registry is not the one
  // on screen until the paint swaps it in (messages/open.ts syncs then).
  if (h.card.isConnected) syncPendingApproval();
}

export function renderPermissionCard(m: PermEvent): void {
  const id = String(m.decision_id || "");
  if (!id) return;
  const reg = registry();
  const prev = Object.prototype.hasOwnProperty.call(reg, id) ? reg[id] : undefined;
  if (prev && prev.card && prev.card.isConnected) {
    // Rendered from stored history by a reopen; the replayed (or re-sent
    // pending) event places it in the running turn, as a step's does.
    if (adoptIntoLiveStream(prev.card)) down();
    if (!prev.resolved) syncPendingApproval({ reveal: true });
    return;
  }
  let st: LiveStream | null = null;
  try {
    st = ensure();
  } catch {
    st = null;
  }
  const handle = buildPermissionCard(m);
  // G-93: the session's first live card, while Auto Mode is off.
  if (takeAutoModePointer(String(m.frame_id || ""))) {
    const pointer = autoModePointer();
    handle.card.appendChild(pointer.node);
    const relabel = handle.relabel;
    handle.relabel = () => {
      if (relabel) relabel();
      pointer.paint();
    };
  }
  if (st && st.wrap) {
    // The prose before the request stays above the card and what follows it
    // starts below, matching the stored order (the card used to sit under
    // the turn's text so far, and later text kept growing above it).
    placeInLiveStream(handle.card, st);
  } else {
    const host = typeof document !== "undefined" ? document.getElementById("messages") : null;
    if (!host) return;
    host.appendChild(handle.card);
  }
  reg[id] = handle;
  down();
  // The turn is blocked on this card: say so everywhere and bring it into view.
  syncPendingApproval({ reveal: true });
}

/** A durable approval request as `GET /frames/{fid}/approvals` returns it. */
export type StoredApproval = PermEvent & {
  state?: string | null;
  message?: string | null;
  created_at?: string | null;
  resolution_context?: string | null;
};

/**
 * One stored decision, where history places it. A reload used to drop every
 * card -- the live events were their only source -- so a transcript kept no
 * trace of what was allowed or denied, and each tab showed only the cards it
 * had been open for. A pending one stays answerable.
 */
export function renderStoredPermission(
  stored: StoredApproval,
  target?: ParentNode | null,
): HTMLElement | null {
  const id = String(stored.decision_id || "");
  if (!id) return null;
  const handle = buildPermissionCard(stored);
  handle.card.dataset.ts = String(new Date(String(stored.created_at || "")).getTime() || 0);
  registry()[id] = handle;
  const state = String(stored.state || "pending");
  if (state !== "pending") markPermCard(id, state === "allowed", stored.scope || null, stored);
  // As the live card folded (SCI-11): its download was painted just before it.
  if (state === "allowed" && foldDownloadDecision(handle.card, stored)) return handle.card;
  // PERM-2: likewise a refusal, inside the step card that says it was refused.
  if (state !== "pending" && state !== "allowed" && foldRefusedDecision(handle.card, stored)) return handle.card;
  const host = target || (typeof document !== "undefined" ? document.getElementById("messages") : null);
  host?.appendChild(handle.card);
  return handle.card;
}

function buildPermissionCard(m: PermEvent): PermHandle {
  const id = String(m.decision_id || "");
  const card = el("div", "perm-card");
  card.dataset.decisionId = id;
  const head = el("div", "perm-head");
  head.appendChild(iconEl("lock", 15, "perm-ic"));
  const fallback = m.tool === SEARCH_FALLBACK;
  const title = el("span", "perm-title");
  // Composed from the request, so a language switch says it again (`retitle`).
  const paintTitle = (): void => {
    title.textContent = fallback ? choiceCopy("title") : permTitle(m);
  };
  paintTitle();
  head.appendChild(title);
  if (m.sub_agent) head.appendChild(labelEl("span", "perm-badge", "perm.badge.subAgent"));
  if (m.dangerous) head.appendChild(labelEl("span", "perm-badge danger", "perm.badge.dangerous"));
  card.appendChild(head);
  card.appendChild(
    fallback ? el("div", "perm-sub", choiceCopy("sub")) : labelEl("div", "perm-sub", "perm.sub.approvalNeeded"),
  );
  const act = permActionLine(m);
  if (act.text) card.appendChild(el("div", "perm-detail" + (act.mono ? " mono" : ""), act.text));
  const context = permContext(m);
  context.lines.forEach((line) => card.appendChild(el("div", "perm-ctx", line)));
  if (context.details.length) {
    // G-92: paths and the sandbox backend, one click away, closed.
    const more = el("details", "perm-more") as HTMLDetailsElement;
    more.appendChild(el("summary", "perm-more-sum", ctx("details")));
    context.details.forEach((line) => more.appendChild(el("div", "perm-ctx", line)));
    card.appendChild(more);
  }
  context.code.forEach((block, index) => {
    const wrap = el("details", "perm-codewrap") as HTMLDetailsElement;
    // The code a dynamic tool will run is the decision itself: open it.
    if (index === 0) wrap.open = true;
    wrap.appendChild(el("summary", "perm-lbl", block.label));
    wrap.appendChild(el("pre", "perm-code", block.text));
    card.appendChild(wrap);
  });
  const fileReviewKeys: Record<string, string> = {
    credential_path: "perm.review.credential_path",
    dynamic_file_search: "perm.review.dynamic_file_search",
    unreviewable_path: "perm.review.unreviewable_path",
    verification_failed: "perm.review.verification_failed",
  };
  const fileReviewKey = m.policy_review_kind ? fileReviewKeys[m.policy_review_kind] : undefined;
  if (fileReviewKey) {
    card.appendChild(el("div", "perm-sub", t(fileReviewKey)));
    if (m.resolved_file_path) {
      card.appendChild(
        el("div", "perm-detail mono", t("perm.lbl.resolvedPath", m.resolved_file_path)),
      );
    }
  }

  const choices = (m.choices || []).filter((c) => c && c.id);
  let choice = choices.length ? String(choices[0]?.id) : "";
  // Assigned below once the preview exists; a choice repaints it.
  let paintPreview: () => void = () => undefined;
  if (choices.length) {
    card.appendChild(el("div", "perm-lbl", choiceCopy("choose")));
    const choiceRow = el("div", "perm-scope perm-choices");
    const choiceSegs: HTMLElement[] = [];
    choices.forEach((c) => {
      const id = String(c.id);
      const b = el("button", "perm-seg" + (id === choice ? " active" : ""), c.label || id);
      b.setAttribute("data-choice", id);
      b.onclick = () => {
        choice = id;
        choiceSegs.forEach((x) => x.classList.remove("active"));
        b.classList.add("active");
        paintPreview();
      };
      choiceSegs.push(b);
      choiceRow.appendChild(b);
    });
    card.appendChild(choiceRow);
  }

  let scope = defaultRememberScope(m);
  const scopes = rememberScopes(m);
  // With "once" the only choice there is nothing to remember: no row at all.
  const remember = scopes.length > 1;
  if (remember) card.appendChild(labelEl("div", "perm-lbl", "perm.lbl.rememberScope"));
  const scRow = el("div", "perm-scope perm-scope-described");
  const segs: Record<string, HTMLElement> = {};
  // G-91: each scope says how long it lasts and what it covers.
  const scopeDescs: Array<[string, HTMLElement]> = [];
  const patWrap = el("div", "perm-pat");
  const preview = el("div", "perm-preview");
  scopes.forEach((s) => {
    const option = el("div", "perm-opt");
    const b = PERM_SCOPE_KEYS[s]
      ? labelEl("button", "perm-seg" + (s === scope ? " active" : ""), PERM_SCOPE_KEYS[s])
      : el("button", "perm-seg" + (s === scope ? " active" : ""), permScopeCn(s));
    b.dataset.scope = s;
    b.onclick = () => {
      scope = s;
      Object.values(segs).forEach((x) => x.classList.remove("active"));
      b.classList.add("active");
      patWrap.style.display = scope === "once" || choices.length ? "none" : "";
      paintPreview();
    };
    segs[s] = b;
    option.appendChild(b);
    const desc = el("div", "perm-seg-desc", scopeDescription(s));
    scopeDescs.push([s, desc]);
    option.appendChild(desc);
    scRow.appendChild(option);
  });
  if (remember) card.appendChild(scRow);
  // With choices the remembered rule's pattern IS the choice, so no free text.
  patWrap.style.display = scope === "once" || choices.length ? "none" : "";

  patWrap.appendChild(labelEl("div", "perm-lbl", "perm.lbl.rememberRule"));
  const patIn = el("input", "perm-in") as HTMLInputElement;
  patIn.type = "text";
  patIn.value = defaultRememberPattern(m);
  patWrap.appendChild(patIn);
  const ruleChips: HTMLElement[] = [];
  const note = el("div", "perm-note");
  // What a widened scope will save, exactly as `submit` sends it.
  const savedPattern = (): string => {
    if (choices.length) {
      const picked = choices.find((c) => String(c.id) === choice);
      return String(picked?.label || choice);
    }
    return patIn.value.trim() || defaultRememberPattern(m) || "*";
  };
  paintPreview = (): void => {
    preview.textContent = remember ? rulePreview(String(m.tool || ""), savedPattern(), scope) : "";
  };
  const paintRule = (): void => {
    const value = patIn.value.trim();
    ruleChips.forEach((chip) => {
      chip.classList.toggle("active", chip.dataset.pattern === value);
      chip.textContent = ruleChipLabel(m, String(chip.dataset.pattern || ""));
    });
    note.textContent = ruleNote(m, value);
    scopeDescs.forEach(([s, desc]) => {
      desc.textContent = scopeDescription(s);
    });
    paintPreview();
  };
  if (m.suggested_patterns && m.suggested_patterns.length > 1) {
    const chips = el("div", "perm-chips");
    m.suggested_patterns.forEach((p) => {
      // Named for what they cover; the exact pattern is the input's value.
      const c = el("button", "perm-chip" + (p === "*" ? " danger" : ""), ruleChipLabel(m, p));
      c.dataset.pattern = p;
      c.title = p;
      c.onclick = () => {
        patIn.value = p;
        paintRule();
      };
      ruleChips.push(c);
      chips.appendChild(c);
    });
    patWrap.appendChild(chips);
  }
  patIn.oninput = paintRule;
  patWrap.appendChild(note);
  paintRule();
  if (remember) card.appendChild(patWrap);
  if (remember) card.appendChild(preview);

  const fb = el("input", "perm-fb") as HTMLInputElement;
  fb.type = "text";
  fb.placeholder = t("perm.placeholder.denyReason");
  fb.setAttribute("data-i18n-ph", "perm.placeholder.denyReason");
  card.appendChild(fb);

  const btns = el("div", "perm-btns");
  const allow = labelEl("button", "perm-allow", "perm.btn.allow") as HTMLButtonElement;
  const deny = labelEl("button", "perm-deny", "perm.btn.deny") as HTMLButtonElement;
  const submit = async (ok: boolean): Promise<void> => {
    allow.disabled = deny.disabled = true;
    const body: Record<string, unknown> = { decision_id: m.decision_id, allow: ok, scope };
    if (choices.length) body.pattern = choice;
    // An emptied rule falls back to the narrow default, not to allow-everything.
    else if (scope !== "once") body.pattern = patIn.value.trim() || defaultRememberPattern(m) || "*";
    if (!ok && fb.value.trim()) body.message = fb.value.trim();
    let resolution: unknown;
    try {
      resolution = await api(`/frames/${encodeURIComponent(String(m.frame_id))}/decision`, {
        method: "POST",
        body: JSON.stringify(body),
      });
      const recRes = rec(resolution);
      if (recRes.code === "decision_resolving") {
        // 202: the decision was accepted and its durable commit is still in
        // flight (the server bounds its own wait). Not a failure: offering
        // the buttons again would re-submit a decision about to commit (409).
        // The tool thread's permission_resolved event settles the card.
        showResolving(card);
        return;
      }
      if (!resolution || recRes.ok !== true) {
        throw new Error(String(recRes.error || "permission decision was not accepted"));
      }
    } catch (e) {
      const err = e as { body?: { output_committed?: unknown }; code?: unknown } | null;
      if (err && (err.code === "decision_already_resolved" || err.code === "decision_expired")) {
        // Answered in another tab (or timed out) while this card still looked
        // open: show what was decided rather than offering the buttons again.
        if (await reconcilePermissionCards(String(m.frame_id || ""), [id])) {
          hint(outcomeCopy("decidedElsewhere"));
          return;
        }
      }
      const committed = !!(err && err.body && err.body.output_committed);
      if (!committed) allow.disabled = deny.disabled = false;
      // Owner decision 14: a remembered answer whose text names no host is
      // refused, and said in the page's language as Settings says it.
      const refusal = ruleRefusalText(e, String(body.pattern ?? m.target ?? ""));
      hint(refusal ?? t("toast.submitFailed", apiErrorText(e)), true);
      return;
    }
    // The reason box hides with the buttons; the card keeps what was typed.
    markPermCard(id, ok, scope, ok ? resolution : { ...rec(resolution), message: body.message });
  };
  allow.onclick = () => void submit(true);
  deny.onclick = () => void submit(false);
  btns.appendChild(allow);
  btns.appendChild(deny);
  card.appendChild(btns);
  return { card, allow, deny, resolved: false, relabel: paintRule, retitle: paintTitle, request: m };
}

export function resolvePermissionCard(m: PermEvent): void {
  const id = String(m.decision_id || "");
  const reg = registry();
  if (!Object.prototype.hasOwnProperty.call(reg, id)) return;
  const h = reg[id];
  if (h && !h.resolved) markPermCard(id, !!m.allow, m.scope || null, m);
}

/**
 * Settle the cards this tab still shows as open from the stored decisions.
 * A decision made while the socket was down arrives neither in the replay
 * nor in the pending-approval snapshot, so after a reconnect the card kept
 * its buttons and an Allow answered "decision is already allowed". `only`
 * limits the check to those cards. True when at least one card settled.
 */
export async function reconcilePermissionCards(fid: string, only?: string[]): Promise<boolean> {
  const open = (): string[] => {
    const reg = registry();
    return Object.keys(reg).filter((id) => {
      const h = reg[id];
      return !!h && !h.resolved && (!only || only.includes(id));
    });
  };
  if (!fid || !open().length) return false;
  let rows: unknown;
  try {
    rows = await api(`/frames/${encodeURIComponent(fid)}/approvals`);
  } catch {
    return false;
  }
  const list = rec(rows).approvals;
  if (!Array.isArray(list)) return false;
  const pending = new Set(open());
  let settled = false;
  for (const raw of list) {
    const row = rec(raw);
    const id = String(row.decision_id || "");
    const state = String(row.state || "");
    if (!pending.has(id) || !state || state === "pending") continue;
    markPermCard(id, state === "allowed", typeof row.scope === "string" ? row.scope : null, row);
    settled = true;
  }
  return settled;
}
