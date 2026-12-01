/**
 * A session's model options in the session options menu (G-44).
 *
 * Reasoning effort is a session option with an instance default
 * (`GET/PATCH /frames/{id}/model-options`). Where the session's model cannot
 * take one, the item is shown disabled and says why, rather than offering a
 * choice the request would silently drop.
 */

import { api, apiErrorText } from "../sessions/api";
import { hint, openMenu, type MenuItem } from "../sessions/chrome";
import { el } from "../sessions/dom";
import { composerT } from "./copy";

export type EffortSupport = { supported: boolean; parameter: string; reason: string };

export type ModelOptions = {
  reasoning_effort: string;
  effective_reasoning_effort: string;
  reasoning_effort_source: string;
  default_reasoning_effort: string;
  efforts: string[];
  reasoning_effort_support: EffortSupport;
};

/** The session's options, or null when the read failed. */
export async function loadModelOptions(frameId: string): Promise<ModelOptions | null> {
  try {
    return (await api(`/frames/${encodeURIComponent(frameId)}/model-options`)) as ModelOptions;
  } catch {
    return null;
  }
}

function effortWord(value: string): string {
  return value ? composerT("composer2.effort." + value) : composerT("composer2.effortModelDefault");
}

/** What "Default" means for this session: the instance default, else the model's own. */
function defaultWord(options: ModelOptions): string {
  return composerT("composer2.effortDefault", effortWord(options.default_reasoning_effort || ""));
}

export type EffortMenuModel = {
  disabled: boolean;
  label: string;
  desc: string;
  choices: Array<{ value: string; label: string; current: boolean }>;
};

/** The menu entry and its choices, as plain data (rendered by `reasoningEffortMenuItem`). */
export function effortMenuModel(options: ModelOptions | null): EffortMenuModel {
  const support = options?.reasoning_effort_support;
  if (!options || !support || !support.supported) {
    const reason = (support && support.reason) || "no_model";
    const specific = composerT("composer2.effortOff." + reason);
    return {
      disabled: true,
      label: composerT("composer2.effortSet", composerT("composer2.effortOff")),
      desc: specific.startsWith("composer2.") ? composerT("composer2.effortOff") : specific,
      choices: [],
    };
  }
  const own = options.reasoning_effort || "";
  const shown = own ? effortWord(own) : defaultWord(options);
  const levels = (options.efforts && options.efforts.length ? options.efforts : ["low", "medium", "high"]).map(
    (value) => ({ value, label: effortWord(value), current: own === value }),
  );
  return {
    disabled: false,
    label: composerT("composer2.effortSet", shown),
    desc: composerT("composer2.effortDesc"),
    choices: [{ value: "", label: defaultWord(options), current: !own }, ...levels],
  };
}

/** PATCH the session's choice ("" goes back to the default). */
export async function setReasoningEffort(frameId: string, value: string): Promise<boolean> {
  try {
    await api(`/frames/${encodeURIComponent(frameId)}/model-options`, {
      method: "PATCH",
      body: JSON.stringify({ reasoning_effort: value }),
    });
    return true;
  } catch (e) {
    hint(composerT("composer2.effortFailed", apiErrorText(e)), true);
    return false;
  }
}

/** A disabled menu row that still says why (a button, so it is announced and focusable). */
function disabledRow(label: string, desc: string): HTMLElement {
  const row = el("button", "ctx-item has-desc");
  row.type = "button";
  row.disabled = true;
  row.setAttribute?.("role", "menuitem");
  row.setAttribute?.("aria-disabled", "true");
  const text = el("span", "ctx-text");
  text.appendChild(el("span", null, label));
  text.appendChild(el("span", "ctx-desc", desc));
  row.appendChild(text);
  return row;
}

/** The session options menu's reasoning-effort entry. */
export function reasoningEffortMenuItem(anchor: Element, frameId: string, options: ModelOptions | null): MenuItem {
  const model = effortMenuModel(options);
  if (model.disabled) return { node: disabledRow(model.label, model.desc) };
  return {
    label: model.label,
    desc: model.desc,
    icon: "sliders",
    onClick: () =>
      openMenu(
        anchor,
        model.choices.map((choice) => ({
          label: (choice.current ? "✓  " : "") + choice.label,
          icon: "circle-dot",
          onClick: async () => {
            if (await setReasoningEffort(frameId, choice.value)) {
              hint(composerT("composer2.effortSet", choice.label));
            }
          },
        })),
      ),
  };
}
