/**
 * A session's model options in the session options menu (G-44).
 *
 * Reasoning effort is a session option with an instance default
 * (`GET/PATCH /frames/{id}/model-options`). Where the session's model cannot
 * take one, the item is shown disabled and says why, rather than offering a
 * choice the request would silently drop.
 *
 * The sub-agent model (G-51) is the model a delegated sub-agent runs on when
 * its task names none: Default (the instance's, else the main model), "Same as
 * the main model", or any model in the list.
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
  /** G-51: the session's override as stored ("" inherits, "__main__" is the main model). */
  subagent_model?: string;
  default_subagent_model?: string;
};

/** The session override meaning "the main model", whatever the default says. */
export const SAME_AS_MAIN = "__main__";

type ModelEntry = { id: string; name?: string };

function modelName(list: ModelEntry[], id: string): string {
  const entry = list.find((item) => item.id === id);
  return (entry && (entry.name || entry.id)) || id;
}

export type SubagentMenuModel = {
  label: string;
  choices: Array<{ value: string; label: string; current: boolean }>;
};

/** The sub-agent model entry and its choices, as plain data. */
export function subagentMenuModel(options: ModelOptions | null, list: ModelEntry[]): SubagentMenuModel {
  const own = (options && options.subagent_model) || "";
  const instance = (options && options.default_subagent_model) || "";
  const main = composerT("composer2.subagentMain");
  const defaultLabel = composerT("composer2.subagentDefault", instance ? modelName(list, instance) : main);
  const shown = !own ? defaultLabel : own === SAME_AS_MAIN ? main : modelName(list, own);
  const choices = [
    { value: "", label: defaultLabel, current: !own },
    { value: SAME_AS_MAIN, label: main, current: own === SAME_AS_MAIN },
    ...list.map((entry) => ({ value: entry.id, label: entry.name || entry.id, current: own === entry.id })),
  ];
  // A stored choice the list no longer has is still shown, and still current.
  if (own && own !== SAME_AS_MAIN && !list.some((entry) => entry.id === own)) {
    choices.push({ value: own, label: own, current: true });
  }
  return { label: composerT("composer2.subagentSet", shown), choices };
}

/** PATCH the session's sub-agent model ("" goes back to the default). */
export async function setSubagentModel(frameId: string, value: string): Promise<boolean> {
  try {
    await api(`/frames/${encodeURIComponent(frameId)}/model-options`, {
      method: "PATCH",
      body: JSON.stringify({ subagent_model: value }),
    });
    return true;
  } catch (e) {
    hint(composerT("composer2.subagentFailed", apiErrorText(e)), true);
    return false;
  }
}

/** The session options menu's sub-agent model entry. */
export function subagentModelMenuItem(
  anchor: Element,
  frameId: string,
  options: ModelOptions | null,
  list: ModelEntry[],
): MenuItem {
  const model = subagentMenuModel(options, list);
  return {
    label: model.label,
    desc: composerT("composer2.subagentDesc"),
    icon: "users",
    onClick: () =>
      openMenu(
        anchor,
        model.choices.map((choice) => ({
          label: (choice.current ? "✓  " : "") + choice.label,
          icon: "circle-dot",
          onClick: async () => {
            if (await setSubagentModel(frameId, choice.value)) {
              hint(composerT("composer2.subagentSet", choice.label));
            }
          },
        })),
      ),
  };
}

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
