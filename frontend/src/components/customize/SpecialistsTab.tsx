import { useState } from "preact/hooks";
import { t } from "../../i18n";
import { api, apiErrorText } from "../../features/customize/api";
import { refreshCustTab } from "../../features/customize/actions";
import {
  settingsT,
  specialistBadge,
  specialistDescription,
  specialistDetailsT,
  specialistHasDetails,
  specialistSummary,
  specialistTitle,
} from "../../features/customize/copy";
import "./specialists-tab.css";
import { nestedEditor } from "../../features/customize/state";
import {
  asList,
  asString,
  confirmAction,
  hint,
} from "../../features/customize/host";
import { useOptimisticToggle, useTabRead } from "./hooks";
import { Hdr, IconGhost, Pill, Subhead, Toggle } from "./ui";

export function SpecialistsTab() {
  const [err, setErr] = useState<string | null>(null);
  const [builtin, setBuiltin] = useState<Record<string, unknown>[]>([]);
  const [custom, setCustom] = useState<Record<string, unknown>[]>([]);

  useTabRead(
    "specialists",
    async (current) => {
      const d = await api("/specialists");
      if (!current()) return;
      setBuiltin(asList(d.builtin) as Record<string, unknown>[]);
      setCustom(asList(d.specialists) as Record<string, unknown>[]);
    },
    setErr,
  );

  if (err) return <div>{err}</div>;

  return (
    <div>
      <Hdr title={t("cust.tab.specialists")} sub={settingsT("cust.specialists.desc")} />
      <div class="cust-row">
        <div class="info">
          <div class="nm">{t("cust.specialists.yours")}</div>
          <div class="cust-actrow">
            <button
              type="button"
              class="outline-btn small"
              onClick={() => {
                nestedEditor.value = { kind: "specialist", name: null };
              }}
            >
              {t("cust.specialists.newBtn")}
            </button>
          </div>
        </div>
      </div>
      {custom.map((s) => (
        <div class="cust-row" key={asString(s.name)}>
          <div class="info">
            <div class="nm">
              <span>{asString(s.name)}</span> <Pill>{specialistBadge("custom")}</Pill>
            </div>
            <div class="ds">{asString(s.description)}</div>
          </div>
          <IconGhost
            name="pencil"
            title={t("common.edit")}
            onClick={() => {
              nestedEditor.value = { kind: "specialist", name: asString(s.name) };
            }}
          />
          <IconGhost
            name="trash-2"
            title={t("common.delete")}
            onClick={async () => {
              if (!(await confirmAction(t("cust.specialists.deleteConfirm", asString(s.name)))))
                return;
              try {
                await api(`/specialists/${encodeURIComponent(asString(s.name))}`, {
                  method: "DELETE",
                });
                refreshCustTab("specialists");
              } catch (e) {
                hint(t("toast.deleteFailed", apiErrorText(e)), true);
              }
            }}
          />
        </div>
      ))}
      <Subhead>{t("cust.specialists.builtinRoles")}</Subhead>
      {builtin.map((ag) => (
        <BuiltinRow key={asString(ag.name)} ag={ag} />
      ))}
    </div>
  );
}

export function BuiltinRow({ ag }: { ag: Record<string, unknown> }) {
  const enabled = useOptimisticToggle(ag.enabled !== false, (on) =>
    api(`/agents/${encodeURIComponent(asString(ag.name))}/enabled`, {
      method: "PUT",
      body: JSON.stringify({ enabled: on }),
    }),
  );
  // G-127: a name and one sentence a person reads; the role id the agent uses
  // and the description of its tools sit in the row's details.
  const title = specialistTitle(ag);
  return (
    <div class="cust-row">
      <div class="info">
        <div class="nm">
          <span>{title}</span> <Pill>{specialistBadge(asString(ag.mode, "agent"))}</Pill>
          {ag.supportsPlanMode ? (
            <>
              {" "}
              <Pill>{specialistBadge("plan")}</Pill>
            </>
          ) : null}
        </div>
        <div class="ds">{specialistSummary(ag)}</div>
        {specialistHasDetails(ag) ? (
          <details class="spec-more">
            <summary>{specialistDetailsT("spec.details")}</summary>
            <div class="ds">
              {specialistDetailsT("spec.agentName")} <code>{asString(ag.name)}</code>
            </div>
            <div class="ds">{specialistDescription(ag)}</div>
          </details>
        ) : null}
      </div>
      <Toggle on={enabled.on} label={title} onClick={enabled.toggle} />
    </div>
  );
}
