/**
 * G-131: Settings remembers the sections visited while it is open, so Back
 * and Forward retrace them, and it can be maximised to the whole window.
 *
 * The section history lives only while the modal is open (closing forgets
 * it). The maximised choice is kept in this browser; storage is a
 * convenience, every read and write is wrapped.
 */
import { signal } from "@preact/signals";
import { useEffect } from "preact/hooks";
import { copyLookup, type CopyTable } from "../../i18n/copy";
import { custTab } from "../../features/customize/actions";
import { Icon } from "./icons";
import "./settings-nav.css";

const COPY: CopyTable = {
  zh: {
    "settingsNav.back": "上一个分区",
    "settingsNav.forward": "下一个分区",
    "settingsNav.maximize": "最大化",
    "settingsNav.restore": "还原大小",
  },
  en: {
    "settingsNav.back": "Back",
    "settingsNav.forward": "Forward",
    "settingsNav.maximize": "Maximize",
    "settingsNav.restore": "Restore size",
  },
};

export const settingsNavT = copyLookup(COPY);

// ------------------------------------------------------------ section history

export type SectionHistory = { stack: string[]; index: number };

export const MAX_SECTIONS = 50;

/** A section was shown: the history after the current point is replaced by it. */
export function visit(history: SectionHistory, tab: string): SectionHistory {
  if (history.stack[history.index] === tab) return history;
  const stack = history.stack.slice(0, history.index + 1);
  stack.push(tab);
  const trimmed = stack.slice(-MAX_SECTIONS);
  return { stack: trimmed, index: trimmed.length - 1 };
}

export function canGo(history: SectionHistory, step: -1 | 1): boolean {
  const next = history.index + step;
  return next >= 0 && next < history.stack.length;
}

export function go(history: SectionHistory, step: -1 | 1): SectionHistory {
  return canGo(history, step) ? { stack: history.stack, index: history.index + step } : history;
}

export const sectionHistory = signal<SectionHistory>({ stack: [], index: -1 });

/** Follow the section on screen; closing Settings forgets the trail. */
export function noteSection(tab: string, open: boolean): void {
  if (!open) {
    if (sectionHistory.value.stack.length) sectionHistory.value = { stack: [], index: -1 };
    return;
  }
  const next = visit(sectionHistory.value, tab);
  if (next !== sectionHistory.value) sectionHistory.value = next;
}

/** Back (`-1`) or Forward (`1`): move along the trail and show that section. */
export function stepSection(step: -1 | 1, show: (tab: string) => void = custTab): boolean {
  const history = sectionHistory.value;
  if (!canGo(history, step)) return false;
  const next = go(history, step);
  // Moved first, so the section's own visit finds itself already current.
  sectionHistory.value = next;
  show(next.stack[next.index]!);
  return true;
}

// ------------------------------------------------------------------ maximise

const MAX_KEY = "os-settings-maximized";

function readMaximized(): boolean {
  try {
    return localStorage.getItem(MAX_KEY) === "1";
  } catch {
    return false;
  }
}

export const settingsMaximized = signal<boolean>(readMaximized());

export function setSettingsMaximized(on: boolean): void {
  settingsMaximized.value = on;
  try {
    if (on) localStorage.setItem(MAX_KEY, "1");
    else localStorage.removeItem(MAX_KEY);
  } catch {
    /* blocked storage: the size lasts for this page */
  }
}

// ----------------------------------------------------------------- controls

/** Back, Forward and Maximise, beside the close button. */
export function SettingsNav({ tab, open }: { tab: string; open: boolean }) {
  useEffect(() => {
    noteSection(tab, open);
  }, [tab, open]);
  const history = sectionHistory.value;
  const max = settingsMaximized.value;
  const sizeLabel = settingsNavT(max ? "settingsNav.restore" : "settingsNav.maximize");
  return (
    <>
      <button
        type="button"
        class="icon-ghost cust-nav-btn cust-nav-back"
        aria-label={settingsNavT("settingsNav.back")}
        title={settingsNavT("settingsNav.back")}
        disabled={!canGo(history, -1)}
        onClick={() => stepSection(-1)}
      >
        <Icon name="arrow-left" size={16} />
      </button>
      <button
        type="button"
        class="icon-ghost cust-nav-btn cust-nav-forward"
        aria-label={settingsNavT("settingsNav.forward")}
        title={settingsNavT("settingsNav.forward")}
        disabled={!canGo(history, 1)}
        onClick={() => stepSection(1)}
      >
        <Icon name="chevron-right" size={16} />
      </button>
      <button
        type="button"
        class="icon-ghost cust-nav-btn cust-nav-size"
        aria-label={sizeLabel}
        title={sizeLabel}
        aria-pressed={max ? "true" : "false"}
        onClick={() => setSettingsMaximized(!max)}
      >
        {/* A square to maximise; two overlapping ones to restore. */}
        <Icon name={max ? "copy" : "box"} size={16} />
      </button>
    </>
  );
}
