/**
 * G-74: the read-only Notebook's notice acts on the manual-cells switch.
 *
 * It used to tell the reader where to look ("turn on … in Settings →
 * General") and open Settings at the top of General. The switch stays where
 * the owner put it (Settings → General, off by default, admin-only in team
 * mode); this module lets the notice flip it when the daemon says this user
 * may (`GET /notebook/settings` `can_change`), and otherwise open Settings
 * with that switch in view.
 */
import { signal } from "@preact/signals";
import { openCustomize } from "../customize";
import { api, apiErrorText } from "../customize/api";
import { hint } from "../customize/host";
import { announceNotebookSwitch } from "../customize/notebook-sync";
import { nbT } from "./copy";
import { notebookOnTurnDone } from "./kernel";

export type ManualCellsSwitch = { repl_enabled: boolean; env_forced: boolean; can_change: boolean };

/** The daemon's answer, once read; `null` before that or when the read failed. */
export const manualCellsSwitch = signal<ManualCellsSwitch | null>(null);
/** A turn-on request is in flight. */
export const manualCellsBusy = signal(false);

let readStarted = false;

export function parseManualCellsSwitch(raw: unknown): ManualCellsSwitch | null {
  if (!raw || typeof raw !== "object") return null;
  const row = raw as Record<string, unknown>;
  if (typeof row.repl_enabled !== "boolean") return null;
  return {
    repl_enabled: row.repl_enabled,
    env_forced: row.env_forced === true,
    can_change: row.can_change === true,
  };
}

/**
 * Read the switch once per page. An older daemon without the route, or a
 * failed read, leaves the notice's plain "Open Settings" path in place.
 */
export function requestManualCellsSwitch(
  read: () => Promise<unknown> = () => api("/notebook/settings"),
): Promise<void> {
  if (readStarted) return Promise.resolve();
  readStarted = true;
  return read().then(
    (raw) => {
      const parsed = parseManualCellsSwitch(raw);
      if (parsed) manualCellsSwitch.value = parsed;
    },
    () => undefined,
  );
}

/** Tests: forget the read. */
export function resetManualCellsSwitch(): void {
  readStarted = false;
  manualCellsSwitch.value = null;
  manualCellsBusy.value = false;
}

/** Turn manual cells on, the way the Settings switch does. */
export async function turnOnManualCells(
  put: () => Promise<unknown> = () =>
    api("/notebook/settings", { method: "PUT", body: JSON.stringify({ repl_enabled: true }) }),
): Promise<boolean> {
  const current = manualCellsSwitch.value;
  if (manualCellsBusy.value || !current || !current.can_change) return false;
  manualCellsBusy.value = true;
  try {
    const answer = parseManualCellsSwitch(await put());
    manualCellsSwitch.value = answer || { ...current, repl_enabled: true };
    hint(nbT("nb.readonly.turnedOn"));
    // The open Notebook reads the switch from its kernel status, and this
    // browser's other windows are told at once (SYNC-27).
    notebookOnTurnDone();
    announceNotebookSwitch();
    return true;
  } catch (error) {
    hint(nbT("nb.readonly.failed", apiErrorText(error)), true);
    return false;
  } finally {
    manualCellsBusy.value = false;
  }
}

/** How long to wait for Settings to draw the switch (it reads the daemon first). */
const SETTING_WAIT_MS = 3000;
const SETTING_POLL_MS = 50;

/** Open Settings → General with the manual-cells switch in view (and focused when usable). */
export async function showManualCellsSetting(open: (tab: string) => Promise<void> = openCustomize): Promise<boolean> {
  await open("general");
  if (typeof document === "undefined") return false;
  const deadline = Date.now() + SETTING_WAIT_MS;
  for (;;) {
    const row = document.querySelector<HTMLElement>('[data-setting="notebook-repl"]');
    if (row) {
      row.scrollIntoView({ block: "center" });
      const button = row.querySelector<HTMLButtonElement>("button[role=switch]");
      if (button && !button.disabled) button.focus();
      return true;
    }
    if (Date.now() >= deadline) return false;
    await new Promise((resolve) => setTimeout(resolve, SETTING_POLL_MS));
  }
}
