import { LANG, tOptional } from "../../i18n/runtime";

/**
 * M-02 copy. New dashboard attention strings live here so we do not
 * rewrite the generated F-07 `i18n/en.ts` / `zh.ts` extract.
 */
const COPY: Record<"zh" | "en", Record<string, string>> = {
  zh: {
    "attention.title": "需要处理",
    "attention.empty": "没有需要处理的事项",
    "attention.untitled": "未命名会话",
    "attention.kind.running": "运行中",
    "attention.kind.queued": "排队中",
    "attention.kind.approval": "待批准",
    "attention.kind.recovery": "可恢复失败",
    "attention.kind.blocked": "只读",
    "attention.kind.compute": "远程计算",
    "attention.hint.watch": "查看进度",
    "attention.hint.approve": "去批准",
    "attention.hint.restore": "去恢复",
    "attention.hint.retry": "去重试",
    "attention.hint.inspect": "去查看",
    "attention.hint.queue": "排队第 {0} 位",
    "attention.meta.project": "{0}",
    "attention.severity.high": "高",
    "attention.severity.medium": "中",
    "attention.severity.low": "低",
    // G-34: what a card is stuck on and how long it has waited.
    "attention.step.line": "卡在：{0} · 已等 {1}",
    "attention.step.lineNoTime": "卡在：{0}",
    "attention.step.withTarget": "{0}（{1}）",
    "attention.step.approval": "等你批准",
    "attention.step.recoveryFailed": "恢复会话失败",
    "attention.step.recoveryPartial": "会话只恢复了一部分",
    "attention.step.viewOnly": "只读，需重新开始后才能继续",
    "attention.step.compute": "远程任务状态未知",
    "attention.step.tool.web_fetch": "抓取网页",
    "attention.step.tool.web_download": "下载文件",
    "attention.step.tool.request_network_access": "申请联网",
    "attention.step.tool.bash": "运行命令",
    "attention.step.tool.env_create": "创建环境",
    "attention.step.tool.env_create_task": "为任务创建环境",
    "attention.step.tool.env_use": "切换环境",
    "attention.step.tool.env_setup": "安装软件包",
    "attention.step.tool.call_mcp_tool": "调用连接器",
    "attention.step.tool.edit_file": "修改文件",
    "attention.step.tool.save_artifact": "保存文件",
    "attention.step.tool.project_import_file": "导入项目文件",
    "attention.step.tool.science_import_dataset": "导入数据集",
    "attention.step.tool.compute_submit": "提交远程任务",
    "attention.step.tool.delegate_task": "启动子智能体",
    "attention.step.tool.stage_model_asset": "准备模型文件",
  },
  en: {
    "attention.title": "Needs attention",
    "attention.empty": "Nothing needs attention",
    "attention.untitled": "Untitled session",
    "attention.kind.running": "Running",
    "attention.kind.queued": "Queued",
    "attention.kind.approval": "Pending approval",
    "attention.kind.recovery": "Recoverable failure",
    "attention.kind.blocked": "View only",
    "attention.kind.compute": "Remote compute",
    "attention.hint.watch": "Watch",
    "attention.hint.approve": "Approve",
    "attention.hint.restore": "Restore",
    "attention.hint.retry": "Retry",
    "attention.hint.inspect": "Inspect",
    "attention.hint.queue": "Queue position {0}",
    "attention.meta.project": "{0}",
    "attention.severity.high": "High",
    "attention.severity.medium": "Medium",
    "attention.severity.low": "Low",
    "attention.step.line": "Stuck at: {0} · waiting {1}",
    "attention.step.lineNoTime": "Stuck at: {0}",
    "attention.step.withTarget": "{0}: {1}",
    "attention.step.approval": "your approval",
    "attention.step.recoveryFailed": "restoring the session failed",
    "attention.step.recoveryPartial": "the session was only partly restored",
    "attention.step.viewOnly": "view only until restarted fresh",
    "attention.step.compute": "a remote job in an unknown state",
    "attention.step.tool.web_fetch": "Fetch a web page",
    "attention.step.tool.web_download": "Download a file",
    "attention.step.tool.request_network_access": "Network access",
    "attention.step.tool.bash": "Run a command",
    "attention.step.tool.env_create": "Create an environment",
    "attention.step.tool.env_create_task": "Create an environment for a task",
    "attention.step.tool.env_use": "Switch environment",
    "attention.step.tool.env_setup": "Install packages",
    "attention.step.tool.call_mcp_tool": "Call a connector",
    "attention.step.tool.edit_file": "Edit a file",
    "attention.step.tool.save_artifact": "Save a file",
    "attention.step.tool.project_import_file": "Import a project file",
    "attention.step.tool.science_import_dataset": "Import a dataset",
    "attention.step.tool.compute_submit": "Submit a remote job",
    "attention.step.tool.delegate_task": "Start a sub-agent",
    "attention.step.tool.stage_model_asset": "Stage a model file",
  },
};

export function attentionT(key: string, ...args: unknown[]): string {
  const fromDict = tOptional(key);
  const table = COPY[LANG] || COPY.en;
  let s = fromDict != null ? fromDict : table[key] || COPY.en[key] || key;
  if (args.length) {
    s = String(s).replace(/\{(\d+)\}/g, (m, i) =>
      args[+i] != null ? String(args[+i]) : m,
    );
  }
  return s;
}
