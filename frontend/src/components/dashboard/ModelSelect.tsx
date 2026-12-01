import "./model-menu.css";
import { signal } from "@preact/signals";
import { t } from "../../i18n";
import { openCustomize } from "../../features/customize";
import {
  chooseComposerModel,
  composerSelection,
  credentialMissing,
  modelT,
  type ComposerModel,
} from "../../features/customize/models";
import { composerT } from "../../features/send/copy";
import { models } from "../../stores/customize";

/**
 * Beside `#model-select` while the next message would be refused for want of
 * an API key. The selector names a default model either way, which read as
 * "ready" on a daemon nobody had configured; this says so before the first
 * send, on the home page and in a session alike, and opens Settings → Models.
 */
export function ModelKeyNotice() {
  if (!credentialMissing.value) return null;
  return (
    <button
      type="button"
      class="nb-model-nokey"
      title={modelT("model.nokey.title")}
      onClick={() => void openCustomize("models")}
    >
      {modelT("model.nokey")}
    </button>
  );
}

export type PickerEntry = {
  id: string;
  name: string;
  /** `environment` or `profile`: where the entry comes from. */
  source: string;
  tags: string[];
  description: string;
  disabled: boolean;
};

export type PickerState = {
  /** The entry shown as chosen ("" with a placeholder, or before anything is configured). */
  value: string;
  /** What the button says: the chosen entry's full name, a placeholder, or "no models". */
  label: string;
  entries: PickerEntry[];
};

/**
 * What the composer's model menu shows, as plain data.
 *
 * It shows the model the open session is pinned to, not the server default:
 * a session runs on its own pin, so showing the default there named a model
 * the conversation was not using. A pin no entry can stand for (a deleted
 * profile, an earlier revision of a listed one) is a disabled placeholder.
 */
export function modelPickerState(): PickerState {
  const list = models.value as ComposerModel[];
  const { value, placeholder } = composerSelection();
  const entries: PickerEntry[] = list.map((entry) => ({
    id: entry.id,
    name: entry.name || entry.id,
    source: entry.source || (entry.revision ? "profile" : "environment"),
    tags: [entry.vision ? "vision" : "", entry.reasoning ? "reasoning" : ""].filter(Boolean),
    description: entry.description || "",
    disabled: false,
  }));
  if (!list.length) return { value: "", label: t("models.none"), entries: [] };
  if (placeholder) {
    entries.unshift({ id: "", name: placeholder, source: "", tags: [], description: "", disabled: true });
    return { value: "", label: placeholder, entries };
  }
  const chosen = entries.find((entry) => entry.id === value);
  // An unlisted default still names something: the first entry, which is the
  // live model `resolve_llm_config` runs an unpinned session on.
  return { value, label: chosen ? chosen.name : entries[0]?.name || t("models.none"), entries };
}

/** Choose an entry: re-pins the open session and makes it the default. */
export function pickComposerModel(id: string): void {
  pickerOpen.value = false;
  if (id) void chooseComposerModel(id);
}

/** Whether the menu is open (module state: one composer, one menu). */
export const pickerOpen = signal(false);

function menuItems(): HTMLElement[] {
  if (typeof document === "undefined") return [];
  return Array.from(document.querySelectorAll("#model-menu [role^='menuitem']")) as HTMLElement[];
}

function focusItem(which: "checked" | "first" | "last" | number): void {
  const run = () => {
    const items = menuItems().filter((item) => !(item as HTMLButtonElement).disabled);
    if (!items.length) return;
    let target: HTMLElement | undefined;
    if (which === "checked") target = items.find((item) => item.getAttribute("aria-checked") === "true") || items[0];
    else if (which === "first") target = items[0];
    else if (which === "last") target = items[items.length - 1];
    else {
      const current = items.indexOf(document.activeElement as HTMLElement);
      target = items[(current + which + items.length) % items.length];
    }
    target?.focus();
  };
  if (typeof requestAnimationFrame === "function") requestAnimationFrame(run);
  else run();
}

function closeMenu(returnFocus: boolean): void {
  pickerOpen.value = false;
  if (returnFocus && typeof document !== "undefined") {
    (document.getElementById("model-select") as HTMLElement | null)?.focus();
  }
}

let outsideBound = false;

function bindOutside(): void {
  if (outsideBound || typeof document === "undefined") return;
  outsideBound = true;
  document.addEventListener("mousedown", (event) => {
    if (!pickerOpen.value) return;
    const target = event.target as Element | null;
    if (target && typeof target.closest === "function" && target.closest(".model-picker")) return;
    pickerOpen.value = false;
  });
}

function onButtonKey(event: KeyboardEvent): void {
  if (event.key === "ArrowDown" || event.key === "ArrowUp") {
    event.preventDefault();
    pickerOpen.value = true;
    bindOutside();
    focusItem(event.key === "ArrowUp" ? "last" : "checked");
  } else if (event.key === "Escape" && pickerOpen.value) {
    event.preventDefault();
    closeMenu(true);
  }
}

function onMenuKey(event: KeyboardEvent): void {
  if (event.key === "ArrowDown") {
    event.preventDefault();
    focusItem(1);
  } else if (event.key === "ArrowUp") {
    event.preventDefault();
    focusItem(-1);
  } else if (event.key === "Home") {
    event.preventDefault();
    focusItem("first");
  } else if (event.key === "End") {
    event.preventDefault();
    focusItem("last");
  } else if (event.key === "Escape") {
    event.preventDefault();
    closeMenu(true);
  } else if (event.key === "Tab") {
    closeMenu(false);
  }
}

function tagWord(tag: string): string {
  return composerT("composer2.model." + tag);
}

/**
 * `#model-select` in the composer (G-45): a button that opens an accessible
 * menu of the configured models -- each with its full name, where it comes
 * from (the server's configuration or a saved profile) and its capability
 * tags -- and a "More models…" entry that opens Settings → Models. The native
 * `<select>` it replaces cut names to "doubao-seed-evolving (enviro…" and
 * could say nothing about a model but its name. Arrow keys, Home/End, Enter
 * and Escape work as in any menu; choosing re-pins the open session through
 * `chooseComposerModel`.
 */
export function ModelSelect() {
  const state = modelPickerState();
  const open = pickerOpen.value;
  return (
    <div class="model-picker">
      <button
        id="model-select"
        type="button"
        class="model-picker-btn"
        data-i18n-title="composer.model"
        title={state.label}
        aria-haspopup="menu"
        aria-expanded={open ? "true" : "false"}
        aria-controls="model-menu"
        value={state.value}
        onClick={() => {
          pickerOpen.value = !open;
          if (!open) {
            bindOutside();
            focusItem("checked");
          }
        }}
        onKeyDown={onButtonKey}
      >
        <span class="model-picker-name">{state.label}</span>
      </button>
      {open ? (
        <div id="model-menu" class="model-menu" role="menu" aria-label={composerT("composer2.model.menu")} onKeyDown={onMenuKey}>
          {state.entries.map((entry) => (
            <button
              key={entry.id || "placeholder"}
              type="button"
              role="menuitemradio"
              class="model-menu-item"
              aria-checked={entry.id && entry.id === state.value ? "true" : "false"}
              disabled={entry.disabled}
              title={entry.description || entry.name}
              onClick={() => pickComposerModel(entry.id)}
            >
              <span class="model-menu-name">{entry.name}</span>
              {entry.disabled ? null : (
                <span class="model-menu-meta">
                  <span class="model-menu-source">
                    {composerT(entry.source === "profile" ? "composer2.model.profile" : "composer2.model.environment")}
                  </span>
                  {entry.tags.map((tag) => (
                    <span key={tag} class="model-menu-tag">
                      {tagWord(tag)}
                    </span>
                  ))}
                </span>
              )}
            </button>
          ))}
          <div class="model-menu-sep" role="separator" />
          <button
            type="button"
            role="menuitem"
            class="model-menu-item model-menu-more"
            title={composerT("composer2.model.moreDesc")}
            onClick={() => {
              closeMenu(false);
              void openCustomize("models");
            }}
          >
            <span class="model-menu-name">{composerT("composer2.model.more")}</span>
            <span class="model-menu-meta">{composerT("composer2.model.moreDesc")}</span>
          </button>
        </div>
      ) : null}
    </div>
  );
}
