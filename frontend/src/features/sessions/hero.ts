/**
 * G-36: the home page's welcome hero (the large serif question and its pitch)
 * took about four tenths of the first screen on every visit. Once the person
 * has sessions it folds to its action row, so the first screen is what needs
 * attention, the projects and the recent sessions.
 *
 * Whether there were sessions is also remembered in this browser, only so a
 * reload starts folded instead of jumping once the lists arrive. The read is
 * a convenience: blocked storage just means the first paint is the full hero.
 */
import { $ } from "./dom";

const KEY = "os-dash-has-sessions";

export const HERO_COMPACT_CLASS = "compact";

/** What this browser last saw: "yes" for sessions, anything else for none. */
export function storedHasSessions(): boolean {
  try {
    return localStorage.getItem(KEY) === "1";
  } catch {
    return false;
  }
}

function remember(has: boolean): void {
  try {
    if (has) localStorage.setItem(KEY, "1");
    else localStorage.removeItem(KEY);
  } catch {
    /* blocked storage: the fold still follows the lists on this page */
  }
}

/** Fold or unfold the hero. Classes are added and removed, never toggled (old DOMs and the tests' fakes). */
export function applyDashHero(has: boolean): void {
  const hero = $(".dash-hero");
  if (!hero) return;
  if (has) hero.classList.add(HERO_COMPACT_CLASS);
  else hero.classList.remove(HERO_COMPACT_CLASS);
}

/**
 * The lists answered: fold when there is at least one session (running,
 * waiting on the person or recent). Call only with a confirmed read; an
 * unread or failed list says nothing about whether sessions exist.
 */
export function noteDashSessions(has: boolean): void {
  remember(has);
  applyDashHero(has);
}
