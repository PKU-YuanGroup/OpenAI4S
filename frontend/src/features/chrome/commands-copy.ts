/**
 * Copy for the workbench's navigation commands: the documentation entry
 * (G-43), key hints and the shortcuts list (G-40), the palette's new commands,
 * result keys and scope (G-39). Feature-local because the generated
 * `i18n/en.ts` / `zh.ts` are byte-checked extracts.
 */

import { copyLookup, type CopyTable } from "../../i18n/copy";

const COPY: CopyTable = {
  zh: {
    "cmd.docs": "文档",
    "cmd.docsTip": "在新标签页打开 OpenAI4S 文档",
    // G-40: key hints and the shortcuts list.
    "keys.navigate": "移动",
    "keys.select": "选择",
    "keys.open": "打开",
    "keys.close": "关闭",
    "cmd.shortcuts": "键盘快捷键",
    "cmd.shortcutsTip": "列出工作台的所有快捷键",
    "shortcuts.title": "键盘快捷键",
    "shortcuts.group.everywhere": "任何地方",
    "shortcuts.group.composer": "输入框",
    "shortcuts.group.palette": "命令面板",
    "shortcuts.group.notebook": "Notebook 手动单元",
    "shortcuts.palette": "打开或关闭命令面板",
    "shortcuts.sidebar": "显示或隐藏侧栏",
    "shortcuts.theme": "切换主题",
    "shortcuts.escape": "关闭菜单、选择器或对话框",
    "shortcuts.send": "发送（运行中则排队）",
    "shortcuts.newline": "换行",
    "shortcuts.mentionFile": "引用文件",
    "shortcuts.mentionSession": "引用会话",
    "shortcuts.skill": "使用技能",
    "shortcuts.pickerMove": "在列表中移动",
    "shortcuts.pickerPick": "选中高亮的一项",
    "shortcuts.paletteOpen": "打开高亮的一项",
    "shortcuts.runCell": "运行单元",
    "shortcuts.indent": "缩进",
    "shortcuts.leaveEditor": "离开编辑框（先按 esc 再按 Tab）",
  },
  en: {
    "cmd.docs": "Documentation",
    "cmd.docsTip": "Open the OpenAI4S documentation in a new tab",
    "keys.navigate": "navigate",
    "keys.select": "select",
    "keys.open": "open",
    "keys.close": "close",
    "cmd.shortcuts": "Keyboard shortcuts",
    "cmd.shortcutsTip": "List every shortcut of the workbench",
    "shortcuts.title": "Keyboard shortcuts",
    "shortcuts.group.everywhere": "Anywhere",
    "shortcuts.group.composer": "Composer",
    "shortcuts.group.palette": "Command palette",
    "shortcuts.group.notebook": "Notebook manual cells",
    "shortcuts.palette": "Open or close the command palette",
    "shortcuts.sidebar": "Show or hide the sidebar",
    "shortcuts.theme": "Switch the theme",
    "shortcuts.escape": "Close a menu, picker or dialog",
    "shortcuts.send": "Send (queued while a turn runs)",
    "shortcuts.newline": "New line",
    "shortcuts.mentionFile": "Mention a file",
    "shortcuts.mentionSession": "Mention a session",
    "shortcuts.skill": "Use a skill",
    "shortcuts.pickerMove": "Move through the list",
    "shortcuts.pickerPick": "Pick the highlighted row",
    "shortcuts.paletteOpen": "Open the highlighted row",
    "shortcuts.runCell": "Run the cell",
    "shortcuts.indent": "Indent",
    "shortcuts.leaveEditor": "Leave the editor (esc, then Tab)",
  },
};

export const cmdT = copyLookup(COPY);
