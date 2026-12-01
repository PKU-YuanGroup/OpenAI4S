import { copyLookup, type CopyTable } from "../../i18n/copy";

/**
 * The `/` skill picker's footer lines. Feature-local: the generated
 * dictionaries are not edited by hand.
 */
const COPY: CopyTable = {
  zh: {
    "ac.skills.all": "共 {0} 个技能 · 输入名称、说明里的词或中文关键词筛选",
    "ac.skills.allMore": "共 {0} 个技能，显示前 {1} 个 · 输入名称、说明里的词或中文关键词筛选",
    "ac.skills.one": "1 个匹配",
    "ac.skills.matches": "{0} 个匹配",
    "ac.skills.matchesMore": "显示前 {1} 个，共 {0} 个匹配 · 继续输入可缩小范围",
    "ac.skills.none": "没有匹配「{0}」的技能 · 换个说法，或用英文名称试试",
    // G-49: the @ file picker's sections and version choice.
    "ac.files.open": "在面板中打开",
    "ac.files.session": "本次对话",
    "ac.files.project": "项目中的其他文件",
    "ac.files.folder": "项目文件夹",
    "ac.files.fromSession": "来自「{0}」",
    "ac.files.version": "第 {0} 版，共 {1} 版",
    "ac.files.versionsHint": "← → 选择版本",
    // G-50: the / picker's commands, "Show all" and unrunnable skills.
    "ac.skills.showAll": "显示全部（另有 {0} 个）",
    "ac.skills.needs": "本机无法运行：需要 {0}",
    "ac.command.btw": "顺带问一句，不打断当前会话",
    "ac.command": "命令",
  },
  en: {
    "ac.skills.all": "{0} skills · type a name, a word from the description, or a Chinese keyword",
    "ac.skills.allMore": "{0} skills, showing the first {1} · type a name, a word from the description, or a Chinese keyword",
    "ac.skills.one": "1 match",
    "ac.skills.matches": "{0} matches",
    "ac.skills.matchesMore": "Showing {1} of {0} matches · keep typing to narrow",
    "ac.skills.none": "No skill matches “{0}” · try other words or the English name",
    "ac.files.open": "Open in the panel",
    "ac.files.session": "This conversation",
    "ac.files.project": "Other project files",
    "ac.files.folder": "Project folder",
    "ac.files.fromSession": "from “{0}”",
    "ac.files.version": "version {0} of {1}",
    "ac.files.versionsHint": "← → choose a version",
    "ac.skills.showAll": "Show all ({0} more)",
    "ac.skills.needs": "Cannot run here: needs {0}",
    "ac.command.btw": "Ask a side question without interrupting the session",
    "ac.command": "Command",
  },
};

export const acT = copyLookup(COPY);
