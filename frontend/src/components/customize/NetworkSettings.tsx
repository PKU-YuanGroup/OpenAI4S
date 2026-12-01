import { useState } from "preact/hooks";
import { copyLookup } from "../../i18n/copy";
import { api, apiErrorText } from "../../features/customize/api";
import { asList, asRecord, asString, hint } from "../../features/customize/host";
import { roleT } from "../../features/customize/roles";

/**
 * Settings -> Network values that change while the daemon runs
 * (`GET`/`PUT /network/settings`). G-88: the egress mode used to be read once
 * from `OPENAI4S_EGRESS`, so the page could only hand over a restart command.
 */
export const netT = copyLookup({
  zh: {
    "egress.name": "出网白名单",
    "egress.mode.off": "关闭",
    "egress.mode.allowlist": "仅白名单",
    "egress.desc.off": "关闭：应用联网不受下列分组限制。",
    "egress.desc.allowlist":
      "仅白名单：应用联网只能访问下列分组里的域名和你批准过的域名，访问其他域名会弹出审批卡；新的单元还要求内核沙盒能阻止直接联网。",
    "egress.env": "由服务器上的 OPENAI4S_EGRESS={0} 决定，它优先于这一页。要在这里选择，请去掉这个变量并重启服务器。",
    "egress.saved": "出网白名单：{0}",
    "egress.failed": "没有保存出网白名单设置：{0}",
  },
  en: {
    "egress.name": "Outbound allowlist",
    "egress.mode.off": "Off",
    "egress.mode.allowlist": "Allowlist only",
    "egress.desc.off": "Off: app networking is not limited to the groups below.",
    "egress.desc.allowlist":
      "Allowlist only: app networking reaches only the domains in the groups below and the ones you approved; any other domain asks you on an approval card, and a new cell also needs a kernel sandbox that blocks direct network.",
    "egress.env":
      "Set by OPENAI4S_EGRESS={0} on this server, which wins over this page. To choose here, unset it and restart the server.",
    "egress.saved": "Outbound allowlist: {0}",
    "egress.failed": "The outbound allowlist setting was not saved: {0}",
  },
});

/** The egress part of `GET /network/settings`. */
export type EgressState = {
  mode: string;
  source: string;
  envValue: string | null;
  modes: string[];
};

/** The whole `GET /network/settings` body, as the page uses it. */
export type NetworkSettings = { egress: EgressState };

/** `null` for a body without the egress object (an older daemon, a stub). */
export function readNetworkSettings(body: unknown): NetworkSettings | null {
  const raw = asRecord(body).egress;
  if (!raw || typeof raw !== "object") return null;
  const egress = asRecord(raw);
  const modes = asList(egress.modes).map((mode) => String(mode));
  return {
    egress: {
      mode: asString(egress.mode) || "off",
      source: asString(egress.source) || "default",
      envValue: typeof egress.env_value === "string" && egress.env_value ? egress.env_value : null,
      modes: modes.length ? modes : ["off", "allowlist"],
    },
  };
}

function modeLabel(mode: string): string {
  const key = "egress.mode." + mode;
  const label = netT(key);
  return label === key ? mode : label;
}

function modeDescription(mode: string): string {
  const key = "egress.desc." + mode;
  const label = netT(key);
  return label === key ? "" : label;
}

/**
 * G-88: the egress mode, switched at runtime. Locked with the reason when
 * `OPENAI4S_EGRESS` decides it, and for a team member.
 */
export function EgressModeSetting({
  state,
  readOnly,
  onSaved,
}: {
  state: EgressState | null;
  readOnly: boolean;
  onSaved: (next: NetworkSettings) => void;
}) {
  const [busy, setBusy] = useState(false);
  if (!state) return null;
  const envLocked = state.source === "env";
  const locked = readOnly || envLocked || busy;
  const reason = envLocked
    ? netT("egress.env", state.envValue || state.mode)
    : readOnly
      ? roleT("role.adminOnly")
      : "";
  const pick = async (mode: string): Promise<void> => {
    if (locked || mode === state.mode) return;
    setBusy(true);
    try {
      const body = await api("/network/settings", {
        method: "PUT",
        body: JSON.stringify({ egress_mode: mode }),
      });
      const next = readNetworkSettings(body);
      if (!next) throw new Error(String(asRecord(body).error || "unexpected response"));
      onSaved(next);
      hint(netT("egress.saved", modeLabel(next.egress.mode)));
    } catch (error) {
      hint(netT("egress.failed", apiErrorText(error)), true);
    } finally {
      setBusy(false);
    }
  };
  return (
    <div class="cust-row" data-egress-setting={state.mode}>
      <div class="info">
        <div class="nm">{netT("egress.name")}</div>
        <div class="ds">{modeDescription(state.mode)}</div>
        {reason ? (
          <div class="ds" data-egress-locked={envLocked ? "env" : "member"}>
            {reason}
          </div>
        ) : null}
      </div>
      <div class="seg" role="group" aria-label={netT("egress.name")}>
        {state.modes.map((mode) => (
          <button
            key={mode}
            type="button"
            class={"seg-btn" + (mode === state.mode ? " active" : "")}
            aria-pressed={mode === state.mode ? "true" : "false"}
            disabled={locked}
            title={reason || undefined}
            onClick={() => void pick(mode)}
          >
            {modeLabel(mode)}
          </button>
        ))}
      </div>
    </div>
  );
}
