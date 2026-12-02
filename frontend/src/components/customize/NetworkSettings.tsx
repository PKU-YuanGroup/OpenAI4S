import type { ComponentChildren } from "preact";
import { useState } from "preact/hooks";
import { t } from "../../i18n";
import { copyLookup } from "../../i18n/copy";
import { api, apiErrorText } from "../../features/customize/api";
import { asList, asRecord, asString, hint } from "../../features/customize/host";
import { roleT } from "../../features/customize/roles";
import { ActionStatus, Toggle, type ActionNote } from "./ui";
import "./network-settings.css";

/**
 * Settings -> Network values that change while the daemon runs
 * (`GET`/`PUT /network/settings`). G-88: the egress mode used to be read once
 * from `OPENAI4S_EGRESS`, so the page could only hand over a restart command.
 */
export const netT = copyLookup({
  zh: {
    "egress.name": "出网白名单",
    "egress.mode.off": "关闭",
    "egress.mode.ask": "白名单外询问",
    "egress.mode.allowlist": "仅白名单",
    "egress.desc.off": "关闭：应用联网不受下列分组限制。",
    "egress.desc.ask": "白名单外询问（默认）：域名不在下面已开启的分类里时，先弹出审批卡。",
    "egress.more.ask":
      "适用于智能体读取网页和下载文件，也适用于单元代码经内核出网代理发出的请求：请求会等你在审批卡上作答。对单元代码，“仅此一次”只放行发出请求的那个单元，更宽的范围会保存成规则；拒绝在本会话内一直有效。无人值守的运行会被拒绝，并写明域名和这项设置。本机地址从不询问。",
    "egress.more.allowlist":
      "智能体的网页读取、搜索和下载只能访问下列分类里的域名和你批准过的域名，其他域名直接被拒绝，智能体可以申请放行。新的单元还要求内核沙盒已证明能阻止直接联网。",
    "egress.more.off": "不检查域名。内核里的代码仍由沙盒阻止直接联网，这一页的设置不会放开它。",
    "more": "了解更多",
    "category.on": "{0}：已开启",
    "category.off": "{0}：已关闭",
    "category.failed": "没有保存这个分类：{0}",
    "egress.desc.allowlist": "仅白名单：只能访问下列分类里的域名和你批准过的域名。",
    "egress.env": "由服务器上的 OPENAI4S_EGRESS={0} 决定，它优先于这一页。要在这里选择，请去掉这个变量并重启服务器。",
    "egress.saved": "出网白名单：{0}",
    "egress.failed": "没有保存出网白名单设置：{0}",
    "install.name": "代理与软件包镜像",
    "install.desc": "用于安装软件包和构建环境。留空表示使用默认地址。",
    "install.proxy_url": "代理地址",
    "install.proxy_url.ph": "http://proxy.example.org:3128",
    "install.conda_channel_alias": "Conda 镜像（channel alias）",
    "install.conda_channel_alias.ph": "https://mirrors.example.edu.cn/anaconda",
    "install.pypi_index_url": "PyPI 索引地址",
    "install.pypi_index_url.ph": "https://mirrors.example.edu.cn/pypi/simple",
    "install.env": "服务器环境里设置了 {0}，安装时以它为准。",
    "install.credentials": "带用户名或密码的地址不会保存在这里；凭据请放进密钥存储或服务器的环境变量。",
    "install.saved": "代理与镜像已保存",
    "install.failed": "没有保存：{0}",
    "contact.name": "联系邮箱（可选）",
    "contact.desc":
      "只在智能体查询 NCBI E-utilities（email 与 tool 参数）、Crossref 和 OpenAlex（mailto 参数）以及 Europe PMC（email 参数）时随请求发送，这些服务用它联系调用方；绝不发往其他任何地方，也不会出现在对话里。",
    "contact.ph": "name@example.org",
    "contact.saved": "联系邮箱已保存",
    "contact.cleared": "联系邮箱已清除",
  },
  en: {
    "egress.name": "Outbound allowlist",
    "egress.mode.off": "Off",
    "egress.mode.ask": "Ask outside the lists",
    "egress.mode.allowlist": "Allowlist only",
    "egress.desc.off": "Off: app networking is not limited to the groups below.",
    "egress.desc.ask":
      "Ask outside the lists (default): a host outside the categories switched on below asks you first.",
    "egress.more.ask":
      "Applies to the agent reading pages and downloading files, and to requests code in cells makes through the kernel's egress proxy: the request waits for your answer on the approval card. For a cell, \"Once\" lets that cell through and a wider scope saves a rule; a refusal stands for the session. An unattended run is refused, naming the host and this setting. Local addresses never ask.",
    "egress.more.allowlist":
      "The agent's page reads, searches and downloads reach only the domains in the categories below and the ones you approved; any other domain is refused and the agent can ask for it. A new cell also needs a kernel sandbox proven to block direct network.",
    "egress.more.off": "No domain is checked. Code in cells is still kept off the network by the kernel sandbox; nothing here opens it.",
    "more": "Learn more",
    "category.on": "{0}: on",
    "category.off": "{0}: off",
    "category.failed": "The category was not saved: {0}",
    "egress.desc.allowlist":
      "Allowlist only: only the domains in the categories below and the ones you approved are reachable.",
    "egress.env":
      "Set by OPENAI4S_EGRESS={0} on this server, which wins over this page. To choose here, unset it and restart the server.",
    "egress.saved": "Outbound allowlist: {0}",
    "egress.failed": "The outbound allowlist setting was not saved: {0}",
    "install.name": "Proxy and package mirrors",
    "install.desc": "Used by package installs and environment builds. Leave a field empty for the default.",
    "install.proxy_url": "Proxy address",
    "install.proxy_url.ph": "http://proxy.example.org:3128",
    "install.conda_channel_alias": "Conda mirror (channel alias)",
    "install.conda_channel_alias.ph": "https://mirrors.example.edu.cn/anaconda",
    "install.pypi_index_url": "PyPI index URL",
    "install.pypi_index_url.ph": "https://mirrors.example.edu.cn/pypi/simple",
    "install.env": "{0} is set on this server and is used instead.",
    "install.credentials":
      "A URL with a user name or password is not saved here; keep credentials in the secret store or the server's environment.",
    "install.saved": "Proxy and mirrors saved",
    "install.failed": "Not saved: {0}",
    "contact.name": "Contact email (optional)",
    "contact.desc":
      "Sent only with the agent's requests to NCBI E-utilities (email and tool parameters), Crossref and OpenAlex (mailto parameter) and Europe PMC (email parameter), which use it to reach the caller. Never sent anywhere else, and never shown in the conversation.",
    "contact.ph": "name@example.org",
    "contact.saved": "Contact email saved",
    "contact.cleared": "Contact email cleared",
  },
});

/** The egress part of `GET /network/settings`. */
export type EgressState = {
  mode: string;
  source: string;
  envValue: string | null;
  modes: string[];
};

/** G-26: the URL fields package installs and environment builds read. */
export const INSTALL_FIELDS = ["proxy_url", "conda_channel_alias", "pypi_index_url"] as const;
export type InstallField = (typeof INSTALL_FIELDS)[number];

export type InstallState = {
  values: Record<InstallField, string>;
  /** Per field, the server variable that wins over the stored value. */
  envOverrides: Partial<Record<InstallField, string>>;
};

/** G-96: the contact email and the hosts it is sent to. */
export type ContactState = { email: string; recipients: string[] };

/** G-87: one allowlist category and whether it is switched on. */
export type CategoryState = { id: string; name: string; enabled: boolean; domains: string[] };

/** The whole `GET /network/settings` body, as the page uses it. */
export type NetworkSettings = {
  egress: EgressState;
  categories: CategoryState[];
  install: InstallState;
  contact: ContactState;
};

function readCategories(raw: unknown): CategoryState[] {
  return asList(raw)
    .map((item) => asRecord(item))
    .filter((item) => typeof item.id === "string" && item.id)
    .map((item) => ({
      id: String(item.id),
      name: asString(item.name) || String(item.id),
      enabled: item.enabled !== false,
      domains: asList(item.domains).map((host) => String(host)),
    }));
}

function readInstall(raw: unknown): InstallState {
  const rec = asRecord(raw);
  const overrides = asRecord(rec.env_overrides);
  const values = {} as Record<InstallField, string>;
  const envOverrides: Partial<Record<InstallField, string>> = {};
  for (const field of INSTALL_FIELDS) {
    values[field] = asString(rec[field]);
    if (typeof overrides[field] === "string" && overrides[field]) envOverrides[field] = String(overrides[field]);
  }
  return { values, envOverrides };
}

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
    categories: readCategories(asRecord(body).categories),
    install: readInstall(asRecord(body).install),
    contact: {
      email: asString(asRecord(asRecord(body).contact).email),
      recipients: asList(asRecord(asRecord(body).contact).recipients).map((host) => String(host)),
    },
  };
}

/** One PUT of `/network/settings`; the answer as the page reads it. */
async function putSettings(body: Record<string, unknown>): Promise<NetworkSettings> {
  const answer = await api("/network/settings", { method: "PUT", body: JSON.stringify(body) });
  const next = readNetworkSettings(answer);
  if (!next) throw new Error(String(asRecord(answer).error || "unexpected response"));
  return next;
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

function modeDetails(mode: string): string {
  const key = "egress.more." + mode;
  const label = netT(key);
  return label === key ? "" : label;
}

/**
 * G-86: a section says one sentence; the rest is one click away, closed.
 * Keyboard reachable through the native summary, with a visible focus ring.
 */
export function LearnMore({ children }: { children: ComponentChildren }) {
  return (
    <details class="net-more">
      <summary>{netT("more")}</summary>
      <div class="ds">{children}</div>
    </details>
  );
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
      const next = await putSettings({ egress_mode: mode });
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
        {modeDetails(state.mode) ? <LearnMore>{modeDetails(state.mode)}</LearnMore> : null}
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

/**
 * G-26: proxy address, conda channel alias and PyPI index, saved together.
 * Package installs and environment builds read them; a variable the server
 * already sets wins and is named under its field.
 */
export function InstallSourcesSetting({
  state,
  readOnly,
  onSaved,
}: {
  state: InstallState | null;
  readOnly: boolean;
  onSaved: (next: NetworkSettings) => void;
}) {
  const [drafts, setDrafts] = useState<Record<string, string> | null>(null);
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState<ActionNote>(null);
  if (!state) return null;
  const value = (field: InstallField): string => (drafts && field in drafts ? drafts[field]! : state.values[field]);
  const save = async (): Promise<void> => {
    if (readOnly || busy) return;
    const body: Record<string, string> = {};
    for (const field of INSTALL_FIELDS) body[field] = value(field).trim();
    setBusy(true);
    try {
      const next = await putSettings(body);
      setDrafts(null);
      onSaved(next);
      setNote({ text: netT("install.saved") });
    } catch (error) {
      const code = (error as { code?: unknown } | null)?.code;
      setNote({
        text: netT("install.failed", code === "credentials_in_url" ? netT("install.credentials") : apiErrorText(error)),
        err: true,
      });
    } finally {
      setBusy(false);
    }
  };
  return (
    <div class="cust-row net-install" data-network-install="">
      <div class="info">
        <div class="nm">{netT("install.name")}</div>
        <div class="ds">{netT("install.desc")}</div>
        {INSTALL_FIELDS.map((field) => {
          const id = "network-" + field.replace(/_/g, "-");
          const override = state.envOverrides[field];
          return (
            <div class="datapro-field" key={field}>
              <label class="skill-lbl" for={id}>
                {netT("install." + field)}
              </label>
              <div class="datapro-input-row">
                <input
                  id={id}
                  class="cust-input"
                  type="url"
                  inputMode="url"
                  autocomplete="off"
                  autocapitalize="off"
                  spellcheck={false}
                  disabled={readOnly || busy}
                  value={value(field)}
                  placeholder={netT("install." + field + ".ph")}
                  onInput={(event) => {
                    const next = (event.target as HTMLInputElement).value;
                    setDrafts((prev) => ({ ...(prev || {}), [field]: next }));
                  }}
                  onKeyDown={(event) => {
                    if (event.key === "Enter") {
                      event.preventDefault();
                      void save();
                    }
                  }}
                />
              </div>
              {override ? (
                <div class="ds" data-env-override={override}>
                  {netT("install.env", override)}
                </div>
              ) : null}
            </div>
          );
        })}
        {readOnly ? (
          <div class="ds">{roleT("role.adminOnly")}</div>
        ) : (
          <div class="datapro-input-row">
            <button
              type="button"
              class="solid-btn small"
              data-action="network-install-save"
              disabled={busy}
              onClick={() => void save()}
            >
              {t(busy ? "common.saving" : "common.save")}
            </button>
          </div>
        )}
        <ActionStatus note={note} />
      </div>
    </div>
  );
}

/**
 * G-96: an optional contact email for the scholarly APIs that ask for one.
 * The field says exactly which services receive it and that nothing else does.
 */
export function ContactEmailSetting({
  state,
  readOnly,
  onSaved,
}: {
  state: ContactState | null;
  readOnly: boolean;
  onSaved: (next: NetworkSettings) => void;
}) {
  const [draft, setDraft] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState<ActionNote>(null);
  if (!state) return null;
  const value = draft ?? state.email;
  const save = async (): Promise<void> => {
    if (readOnly || busy) return;
    setBusy(true);
    try {
      const next = await putSettings({ contact_email: value.trim() });
      setDraft(null);
      onSaved(next);
      setNote({ text: netT(next.contact.email ? "contact.saved" : "contact.cleared") });
    } catch (error) {
      setNote({ text: netT("install.failed", apiErrorText(error)), err: true });
    } finally {
      setBusy(false);
    }
  };
  return (
    <div class="cust-row net-contact" data-network-contact="">
      <div class="info">
        <label class="nm" for="network-contact-email">
          {netT("contact.name")}
        </label>
        <div class="ds">{netT("contact.desc")}</div>
        <div class="datapro-input-row">
          <input
            id="network-contact-email"
            class="cust-input"
            type="email"
            autocomplete="email"
            spellcheck={false}
            disabled={readOnly || busy}
            value={value}
            placeholder={netT("contact.ph")}
            onInput={(event) => setDraft((event.target as HTMLInputElement).value)}
            onKeyDown={(event) => {
              if (event.key === "Enter") {
                event.preventDefault();
                void save();
              }
            }}
          />
          {readOnly ? null : (
            <button
              type="button"
              class="solid-btn small"
              data-action="network-contact-save"
              disabled={busy}
              onClick={() => void save()}
            >
              {t(busy ? "common.saving" : "common.save")}
            </button>
          )}
        </div>
        {readOnly ? <div class="ds">{roleT("role.adminOnly")}</div> : null}
        <ActionStatus note={note} />
      </div>
    </div>
  );
}

/**
 * G-87: the switch on one allowlist category row. Nothing renders until the
 * runtime settings are read (an older daemon has no categories).
 */
export function CategoryToggle({
  category,
  label,
  readOnly,
  onSaved,
}: {
  category: CategoryState | null;
  label: string;
  readOnly: boolean;
  onSaved: (next: NetworkSettings) => void;
}) {
  const [busy, setBusy] = useState(false);
  if (!category) return null;
  const flip = async (): Promise<void> => {
    if (readOnly || busy) return;
    const next = !category.enabled;
    setBusy(true);
    try {
      const saved = await putSettings({ categories: { [category.id]: next } });
      onSaved(saved);
      hint(netT(next ? "category.on" : "category.off", label));
    } catch (error) {
      hint(netT("category.failed", apiErrorText(error)), true);
    } finally {
      setBusy(false);
    }
  };
  return (
    <Toggle
      on={category.enabled}
      label={label}
      disabled={readOnly || busy}
      title={readOnly ? roleT("role.adminOnly") : undefined}
      onClick={() => void flip()}
    />
  );
}
