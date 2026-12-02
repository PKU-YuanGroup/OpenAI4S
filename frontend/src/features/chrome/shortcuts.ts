/**
 * G-40: the keyboard shortcuts, listed in one dialog reachable from the ⌘K
 * palette. Every row is a key the workbench actually binds today
 * (chrome/index.ts, chrome/palette.ts, autocomplete/composer.ts,
 * send/send.ts, notebook/Notebook.tsx); a new binding adds its row here.
 *
 * The dialog uses the shared modal trap (Tab cycles inside, Escape or the
 * scrim closes it, focus returns to what opened it).
 */

import { cmdT } from "./commands-copy";
import { modKey } from "./keys";
import { closeModalEl, openModalEl } from "./modal";

export type Shortcut = { keys: string[]; label: string };
export type ShortcutGroup = { title: string; rows: Shortcut[] };

export function shortcutGroups(mod = modKey()): ShortcutGroup[] {
  return [
    {
      title: cmdT("shortcuts.group.everywhere"),
      rows: [
        { keys: [mod, "K"], label: cmdT("shortcuts.palette") },
        { keys: [mod, "B"], label: cmdT("shortcuts.sidebar") },
        { keys: [mod, "⇧", "L"], label: cmdT("shortcuts.theme") },
        { keys: ["esc"], label: cmdT("shortcuts.escape") },
      ],
    },
    {
      title: cmdT("shortcuts.group.composer"),
      rows: [
        { keys: ["↵"], label: cmdT("shortcuts.send") },
        { keys: ["⇧", "↵"], label: cmdT("shortcuts.newline") },
        { keys: ["@"], label: cmdT("shortcuts.mentionFile") },
        { keys: ["#"], label: cmdT("shortcuts.mentionSession") },
        { keys: ["/"], label: cmdT("shortcuts.skill") },
        { keys: ["↑", "↓"], label: cmdT("shortcuts.pickerMove") },
        { keys: ["↵ / Tab"], label: cmdT("shortcuts.pickerPick") },
      ],
    },
    {
      title: cmdT("shortcuts.group.palette"),
      rows: [
        { keys: ["↑", "↓"], label: cmdT("shortcuts.pickerMove") },
        { keys: ["↵"], label: cmdT("shortcuts.paletteOpen") },
        { keys: ["⇧", "↵"], label: cmdT("shortcuts.paletteMention") },
        { keys: [mod, "↵"], label: cmdT("shortcuts.paletteBeside") },
      ],
    },
    {
      title: cmdT("shortcuts.group.notebook"),
      rows: [
        { keys: ["⇧", "↵"], label: cmdT("shortcuts.runCell") },
        { keys: [mod, "↵"], label: cmdT("shortcuts.runCell") },
        { keys: ["Tab"], label: cmdT("shortcuts.indent") },
        { keys: ["esc", "Tab"], label: cmdT("shortcuts.leaveEditor") },
      ],
    },
  ];
}

let openModal: HTMLElement | null = null;

function node<K extends keyof HTMLElementTagNameMap>(tag: K, cls?: string, text?: string): HTMLElementTagNameMap[K] {
  const out = document.createElement(tag);
  if (cls) out.className = cls;
  if (text != null) out.textContent = text;
  return out;
}

/** Open the list (once; a second call while it is open does nothing). */
export function openShortcuts(): boolean {
  if (typeof document === "undefined" || !document.body) return false;
  // Closed by another path (the shared trap hides the top modal): forget it.
  if (openModal && (!openModal.isConnected || openModal.classList.contains("hidden"))) {
    openModal.remove();
    openModal = null;
  }
  if (openModal) return false;
  const modal = node("div", "modal hidden shortcuts-modal");
  modal.setAttribute("role", "dialog");
  modal.setAttribute("aria-modal", "true");
  modal.setAttribute("aria-labelledby", "shortcuts-title");
  const box = node("div", "modal-box small-box");
  const head = node("div", "modal-head");
  const title = node("span", undefined, cmdT("shortcuts.title"));
  title.id = "shortcuts-title";
  head.appendChild(title);
  const close = node("button", "icon-ghost shortcuts-close", "×");
  close.type = "button";
  close.setAttribute("aria-label", cmdT("keys.close"));
  close.setAttribute("data-autofocus", "");
  head.appendChild(close);
  box.appendChild(head);
  const body = node("div", "shortcuts-body");
  for (const group of shortcutGroups()) {
    body.appendChild(node("h3", "shortcuts-group", group.title));
    const list = node("dl", "shortcuts-list");
    for (const row of group.rows) {
      const keys = node("dt");
      row.keys.forEach((key) => keys.appendChild(node("kbd", undefined, key)));
      list.appendChild(keys);
      list.appendChild(node("dd", undefined, row.label));
    }
    body.appendChild(list);
  }
  box.appendChild(body);
  modal.appendChild(box);
  document.body.appendChild(modal);
  const finish = (): void => {
    if (openModal !== modal) return;
    openModal = null;
    closeModalEl(modal);
    modal.remove();
  };
  close.addEventListener("click", finish);
  modal.addEventListener("keydown", (event) => {
    if (event.key === "Escape") {
      event.preventDefault();
      event.stopPropagation();
      finish();
    }
  });
  modal.addEventListener("click", (event) => {
    if (event.target === modal) finish();
  });
  openModal = modal;
  openModalEl(modal);
  return true;
}
