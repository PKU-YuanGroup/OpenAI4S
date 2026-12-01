/**
 * G-40: the keys a picker or the palette answers to, said at its bottom
 * ("↑↓ navigate · ↵ select · esc close"), and the modifier the shortcuts list
 * names (⌘ on a Mac, Ctrl elsewhere).
 */

import { cmdT } from "./commands-copy";

export type KeyHint = { keys: string; label: string };

/** A Mac (or iPad) keyboard: ⌘ rather than Ctrl. */
export function isMacLike(nav: { platform?: string; userAgent?: string } | null = typeof navigator !== "undefined" ? navigator : null): boolean {
  if (!nav) return false;
  const text = `${nav.platform || ""} ${nav.userAgent || ""}`;
  return /Mac|iPhone|iPad|iPod/i.test(text);
}

export function modKey(mac = isMacLike()): string {
  return mac ? "⌘" : "Ctrl";
}

/** The composer's `@` / `#` / `/` pickers. */
export function pickerKeyHints(): KeyHint[] {
  return [
    { keys: "↑↓", label: cmdT("keys.navigate") },
    { keys: "↵ / Tab", label: cmdT("keys.select") },
    { keys: "esc", label: cmdT("keys.close") },
  ];
}

/** The ⌘K palette; ⇧↵ and ⌘↵ are G-39's mention and open-in-a-new-tab. */
export function paletteKeyHints(mod = modKey()): KeyHint[] {
  return [
    { keys: "↑↓", label: cmdT("keys.navigate") },
    { keys: "↵", label: cmdT("keys.open") },
    { keys: "⇧↵", label: cmdT("keys.mention") },
    { keys: `${mod}↵`, label: cmdT("keys.beside") },
    { keys: "esc", label: cmdT("keys.close") },
  ];
}

/** "↑↓ navigate · ↵ select · esc close" as one line of text (a title, a test). */
export function hintText(hints: KeyHint[]): string {
  return hints.map((hint) => `${hint.keys} ${hint.label}`).join(" · ");
}

/**
 * The hint row as nodes: each key in a `<kbd>`, every piece set as text.
 * `make` is `document.createElement` in the page and a fake in tests.
 */
export function keyHintRow(
  hints: KeyHint[],
  cls: string,
  make: (tag: string) => HTMLElement = (tag) => document.createElement(tag),
): HTMLElement {
  const row = make("div");
  row.className = cls;
  // Decorative: the list's own roles already say how it is driven.
  if (typeof row.setAttribute === "function") row.setAttribute("aria-hidden", "true");
  for (const hint of hints) {
    const item = make("span");
    item.className = "key-hint";
    const kbd = make("kbd");
    kbd.textContent = hint.keys;
    item.appendChild(kbd);
    const label = make("span");
    label.textContent = " " + hint.label;
    item.appendChild(label);
    row.appendChild(item);
  }
  return row;
}
