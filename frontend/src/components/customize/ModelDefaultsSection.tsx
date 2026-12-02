import "./model-defaults.css";
import { useEffect, useState } from "preact/hooks";
import { api, apiErrorText } from "../../features/customize/api";
import { hint } from "../../features/customize/host";
import { openCustomize } from "../../features/customize";
import { composerT } from "../../features/send/copy";
import { SAME_AS_MAIN } from "../../features/send/modelOptions";
import { defaultModel, defaultModelName, models } from "../../stores/customize";
import { useAlive } from "./use-timer-lease";
import { CustRow, Seg, Subhead } from "./ui";

/** `GET /settings/model-defaults`. */
export type ModelDefaults = {
  default_reasoning_effort: string;
  env_reasoning_effort: string;
  efforts: string[];
  subagent_model: string;
  reviewer_model: string;
  title_model: string;
  env_title_model: string;
};

export function readModelDefaults(raw: unknown): ModelDefaults {
  const row = raw && typeof raw === "object" ? (raw as Record<string, unknown>) : {};
  const text = (value: unknown) => (typeof value === "string" ? value : "");
  return {
    default_reasoning_effort: text(row.default_reasoning_effort),
    env_reasoning_effort: text(row.env_reasoning_effort),
    efforts: Array.isArray(row.efforts) ? row.efforts.map(String) : ["low", "medium", "high"],
    subagent_model: text(row.subagent_model),
    reviewer_model: text(row.reviewer_model),
    title_model: text(row.title_model),
    env_title_model: text(row.env_title_model),
  };
}

type Entry = { id: string; name?: string };

/**
 * G-52: Settings -> General -> Model. The default model, reasoning effort,
 * sub-agent model, review model and title model of this server, together.
 * The default model is chosen on the Models page (linked); the others are
 * edited here (`PUT /settings/model-defaults`, admin-only in team mode).
 */
export function ModelDefaultsSection() {
  const alive = useAlive();
  const [defaults, setDefaults] = useState<ModelDefaults | null>(null);
  const [title, setTitle] = useState("");
  useEffect(() => {
    void api("/settings/model-defaults")
      .then((raw) => {
        if (!alive()) return;
        const read = readModelDefaults(raw);
        setDefaults(read);
        setTitle(read.title_model);
      })
      .catch(() => undefined);
  }, []);
  const list = (models.value || []) as Entry[];
  const current = typeof defaultModel.value === "string" ? defaultModel.value : "";
  const currentName =
    (typeof defaultModelName.value === "string" && defaultModelName.value) ||
    list.find((entry) => entry.id === current)?.name ||
    current ||
    composerT("composer2.defaults.none");

  async function save(body: Record<string, string>): Promise<void> {
    try {
      const raw = await api("/settings/model-defaults", { method: "PUT", body: JSON.stringify(body) });
      if (!alive()) return;
      const read = readModelDefaults(raw);
      setDefaults(read);
      setTitle(read.title_model);
      hint(composerT("composer2.defaults.saved"));
    } catch (e) {
      hint(composerT("composer2.defaults.failed", apiErrorText(e)), true);
    }
  }

  const effortOptions: Array<[string, string]> = [
    ["", composerT("composer2.effortModelDefault")],
    ...((defaults?.efforts || ["low", "medium", "high"]).map(
      (value) => [value, composerT("composer2.effort." + value)] as [string, string],
    )),
  ];
  const modelOptions = (sameLabel: string, chosen: string) => {
    const rows = [{ id: "", name: sameLabel }, ...list];
    if (chosen && !list.some((entry) => entry.id === chosen)) rows.push({ id: chosen, name: chosen });
    return rows.map((entry) => (
      <option key={entry.id} value={entry.id}>
        {entry.name || entry.id}
      </option>
    ));
  };

  return (
    <div class="model-defaults" data-model-defaults="">
      <Subhead>{composerT("composer2.defaults.head")}</Subhead>
      <div class="cust-sub">{composerT("composer2.defaults.desc")}</div>
      <CustRow name={composerT("composer2.defaults.model")} desc={composerT("composer2.defaults.modelDesc")}>
        <span class="model-defaults-value">{currentName}</span>
        <button type="button" class="outline-btn small" onClick={() => void openCustomize("models")}>
          {composerT("composer2.defaults.openModels")}
        </button>
      </CustRow>
      <CustRow
        name={composerT("composer2.effort")}
        desc={
          composerT("composer2.defaults.effortDesc") +
          (defaults?.env_reasoning_effort
            ? " " + composerT("composer2.defaults.effortEnv", composerT("composer2.effort." + defaults.env_reasoning_effort))
            : "")
        }
      >
        <Seg
          value={defaults?.default_reasoning_effort || ""}
          options={effortOptions}
          onPick={(value) => void save({ default_reasoning_effort: value })}
        />
      </CustRow>
      <CustRow name={composerT("composer2.subagent")} desc={composerT("composer2.defaults.subagentDesc")}>
        <select
          class="cust-input model-defaults-select"
          aria-label={composerT("composer2.subagent")}
          value={defaults?.subagent_model || ""}
          disabled={!defaults}
          onChange={(e) => void save({ subagent_model: (e.target as HTMLSelectElement).value || SAME_AS_MAIN })}
        >
          {modelOptions(composerT("composer2.subagentMain"), defaults?.subagent_model || "")}
        </select>
      </CustRow>
      <CustRow name={composerT("composer2.defaults.review")} desc={composerT("composer2.defaults.reviewDesc")}>
        <select
          class="cust-input model-defaults-select"
          aria-label={composerT("composer2.defaults.review")}
          value={defaults?.reviewer_model || ""}
          disabled={!defaults}
          onChange={(e) => void save({ reviewer_model: (e.target as HTMLSelectElement).value })}
        >
          {modelOptions(composerT("composer2.defaults.reviewSame"), defaults?.reviewer_model || "")}
        </select>
      </CustRow>
      <CustRow
        name={composerT("composer2.defaults.title")}
        desc={
          composerT("composer2.defaults.titleDesc") +
          (defaults?.env_title_model ? " " + composerT("composer2.defaults.titleEnv", defaults.env_title_model) : "")
        }
      >
        <form
          class="model-defaults-title"
          onSubmit={(e) => {
            e.preventDefault();
            void save({ title_model: title.trim() });
          }}
        >
          <input
            class="cust-input"
            aria-label={composerT("composer2.defaults.title")}
            placeholder={composerT("composer2.defaults.titlePlaceholder")}
            value={title}
            disabled={!defaults}
            onInput={(e) => setTitle((e.target as HTMLInputElement).value)}
          />
          <button type="submit" class="outline-btn small" disabled={!defaults || title.trim() === (defaults?.title_model || "")}>
            {composerT("composer2.defaults.save")}
          </button>
        </form>
      </CustRow>
    </div>
  );
}
