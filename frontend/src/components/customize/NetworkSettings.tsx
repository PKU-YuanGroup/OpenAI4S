import type { ComponentChildren } from "preact";
import { useRef, useState } from "preact/hooks";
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
    "grants.name": "当前额外放行的域名",
    "grants.desc": "在上面的设置之外，经审批或已保存的规则放行的域名。",
    "grants.empty": "除了上面保存的设置，目前没有额外放行任何域名。",
    "grants.scope.process": "服务器停止前对所有会话放行",
    "grants.scope.session_grant": "为一个会话批准，服务器停止前有效",
    "grants.scope.session": "为一个会话保存的规则",
    "grants.scope.saved_rule": "为项目或所有会话保存的规则",
    "grants.scope.once": "仅此一次，用于正在运行的单元",
    "grants.scope.auto_approve": "不经询问就批准联网申请的规则（批准的主机只对提出申请的会话放行）",
    "grants.rule.conversation": "用于一个会话",
    "grants.rule.project": "用于一个项目",
    "grants.rule.global": "用于所有会话",
    "grants.everyTool": "为所有工具写的规则，撤销后其他工具也会重新询问",
    "grants.toolGlob": "为名字匹配 {0} 的所有工具写的规则，撤销后那些工具也会重新询问",
    "grants.closedByDeny": "有一条拒绝规则关掉了这个主机，现在访问不到",
    "grants.endsWithCell": "这个单元结束时失效，无需撤销",
    "grants.revoke": "撤销",
    "grants.revoking": "正在撤销…",
    "grants.revoked": "已撤销 {0}",
    "grants.failed": "没有撤销：{0}",
    "grants.forbidden": "你没有权限撤销这项放行，请联系管理员。",
    "grants.ownerOnly": "只有这个会话的所有者或管理员可以撤销这项放行。",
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
    "grants.name": "Hosts allowed beyond this setting",
    "grants.desc": "Hosts let through by an approval or a saved rule, on top of the setting above.",
    "grants.empty": "Nothing is allowed beyond the saved setting above.",
    "grants.scope.process": "Allowed for every session until the server stops",
    "grants.scope.session_grant": "Approved for one session, until the server stops",
    "grants.scope.session": "Saved rules for one session",
    "grants.scope.saved_rule": "Saved rules for a project or every session",
    "grants.scope.once": "Allowed once, for a running Cell",
    "grants.scope.auto_approve":
      "Rules that approve a network request without asking (the host is then allowed for the session that asked)",
    "grants.rule.conversation": "For one session",
    "grants.rule.project": "For one project",
    "grants.rule.global": "For every session",
    "grants.everyTool": "A rule for every tool; revoked, other tools ask again too",
    "grants.toolGlob": "A rule for every tool named like {0}; revoked, those tools ask again too",
    "grants.closedByDeny": "A deny rule closes this host; it cannot be reached now",
    "grants.endsWithCell": "Ends when that Cell finishes; nothing to revoke",
    "grants.revoke": "Revoke",
    "grants.revoking": "Revoking…",
    "grants.revoked": "{0} revoked",
    "grants.failed": "Not revoked: {0}",
    "grants.forbidden": "You may not revoke this grant. Ask an administrator.",
    "grants.ownerOnly": "Only this session's owner or an administrator can revoke this grant.",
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

/**
 * R1-UIC-15: one network grant in effect. `revoke` is the row's own route as
 * the server wrote it; the page never builds one. `null` when it has none.
 */
export type GrantRow = {
  key: string;
  host: string;
  scope: string;
  ruleScope: string;
  /** R2-16: "auto_approve" for a glob rule, which opens no host by itself. */
  effect: string;
  /**
   * R3-NET-2: a rule's tool; "*" for a rule written for every tool.
   * R6-REV-6: or a glob this tool's name matches ("request_*").
   */
  tool: string;
  /** R3-NET-8: a saved deny rule closes this host; the grant opens nothing. */
  closedByDeny: boolean;
  revoke: { method: string; path: string } | null;
};

/** The whole `GET /network/settings` body, as the page uses it. */
export type NetworkSettings = {
  egress: EgressState;
  categories: CategoryState[];
  install: InstallState;
  contact: ContactState;
  /** `null` when the daemon does not list grants (an older one). */
  grants: GrantRow[] | null;
};

function readGrants(raw: unknown): GrantRow[] | null {
  if (!Array.isArray(raw)) return null;
  return raw
    .map((item) => asRecord(item))
    .filter((item) => typeof item.host === "string" && item.host)
    .map((item, index) => {
      const revoke = asRecord(item.revoke);
      const method = asString(revoke.method).toUpperCase();
      const path = asString(revoke.path);
      return {
        key: [asString(item.scope), asString(item.rule_id), asString(item.cell_id), String(item.host), index].join("|"),
        host: String(item.host),
        scope: asString(item.scope),
        ruleScope: asString(item.rule_scope),
        effect: asString(item.effect),
        tool: asString(item.tool),
        closedByDeny: item.closed_by_deny === true,
        revoke: method && path.startsWith("/") && !path.startsWith("//") ? { method, path } : null,
      };
    });
}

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
    grants: readGrants(asRecord(body).grants),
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

const GRANT_SCOPES = ["process", "session_grant", "session", "saved_rule", "once", "auto_approve"];
/** The tool whose card these rules answer; a row names any other tool it was written for. */
const NETWORK_TOOL = "request_network_access";

/**
 * R2-14: the group a row is listed under. The server's scope "session" is two
 * things since R1-NET-13: a saved rule for one session (it names its rule's
 * scope), and an approval given to one session with no rule saved, which
 * lasts until the server stops. The second was listed under "Saved rules for
 * one session", although nothing was saved and a restart ends it.
 *
 * R2-16: a saved rule whose pattern is a glob (`*`, `*.example.org`) opens no
 * host by itself since R2-13; it answers a request without a card. Listed
 * among the hosts it read "* is allowed", so it has a group of its own.
 */
function grantGroup(row: GrantRow): string {
  if (row.effect === "auto_approve") return "auto_approve";
  return row.scope === "session" && !row.ruleScope ? "session_grant" : row.scope;
}

/** A known scope in plain words; an unknown one under its stored name. */
function grantScopeLabel(scope: string): string {
  const key = "grants.scope." + scope;
  const label = netT(key);
  return label === key ? scope || "?" : label;
}

function grantRuleLabel(ruleScope: string): string {
  const key = "grants.rule." + ruleScope;
  const label = netT(key);
  return label === key ? "" : label;
}

function groupGrants(grants: GrantRow[]): Array<[string, GrantRow[]]> {
  const groups = new Map<string, GrantRow[]>();
  for (const scope of GRANT_SCOPES) groups.set(scope, []);
  for (const row of grants) {
    const group = grantGroup(row);
    const rows = groups.get(group) || [];
    rows.push(row);
    groups.set(group, rows);
  }
  return [...groups].filter(([, rows]) => rows.length > 0);
}

function revokeRefusal(error: unknown): string {
  const refusal = error && typeof error === "object" ? (error as { status?: unknown; code?: unknown }) : null;
  if (refusal?.status !== 403) return netT("grants.failed", apiErrorText(error));
  // A session's grant or rule is its owner's to take back (`owner_only`);
  // an instance-wide one is an administrator's.
  return netT(refusal.code === "owner_only" ? "grants.ownerOnly" : "grants.forbidden");
}

/** What `refocusAfterRevoke` reads of the list: the page's element, or a stand-in. */
export type RevokeList = {
  querySelectorAll(selector: string): ArrayLike<unknown>;
  querySelector(selector: string): unknown;
  contains(node: unknown): boolean;
};

/**
 * R4-LEAD-3: where the keyboard goes once a Revoke has answered. The pressed
 * button is disabled while the request runs and its row is then removed, so
 * focus fell to the page's body and the next Tab started from the top of the
 * page. `place` is the pressed row's place among the Revoke buttons: after a
 * revoke that is the row that moved up into it (the last row when there is no
 * such row), after a refusal the same row. With no button left, the line that
 * says nothing is allowed, or the list's name. Focus the person has moved
 * somewhere else meanwhile is left where they put it.
 */
export function refocusAfterRevoke(list: RevokeList | null, place: number, active: unknown, body: unknown): void {
  if (!list || place < 0) return;
  if (active && active !== body && !list.contains(active)) return;
  const buttons = list.querySelectorAll("button[data-grant-revoke]");
  const target = buttons.length
    ? buttons[Math.min(place, buttons.length - 1)]
    : (list.querySelector("[data-network-grants-empty]") ?? list.querySelector("[data-network-grants-name]"));
  (target as { focus(): void } | null)?.focus();
}

/**
 * R1-UIC-15: the network grants in effect, by scope. Revoke sends the row's
 * own `revoke` route once (a second press while it runs does nothing), then
 * reads the settings again. A `once` row has no revoke: it ends with its Cell.
 */
export function NetworkGrants({
  grants,
  onSaved,
}: {
  grants: GrantRow[] | null;
  onSaved: (next: NetworkSettings) => void;
}) {
  const [busy, setBusy] = useState<string | null>(null);
  const [note, setNote] = useState<ActionNote>(null);
  const running = useRef(false);
  const list = useRef<HTMLDivElement | null>(null);
  if (!grants) return null;
  const revoke = async (row: GrantRow): Promise<void> => {
    if (!row.revoke || running.current) return;
    running.current = true;
    // R4-LEAD-3: this row's place among the Revoke buttons, in the order drawn.
    const place = groupGrants(grants)
      .flatMap(([, rows]) => rows)
      .filter((item) => item.revoke)
      .findIndex((item) => item.key === row.key);
    setBusy(row.key);
    setNote(null);
    try {
      await api(row.revoke.path, { method: row.revoke.method });
      setNote({ text: netT("grants.revoked", row.host) });
    } catch (error) {
      setNote({ text: revokeRefusal(error), err: true });
    }
    try {
      const next = readNetworkSettings(await api("/network/settings"));
      if (next) onSaved(next);
    } catch {
      /* the list stays as it was read */
    }
    running.current = false;
    setBusy(null);
    // The list is drawn again before a timer runs.
    setTimeout(() => {
      const drawn = list.current;
      if (drawn) refocusAfterRevoke(drawn, place, drawn.ownerDocument.activeElement, drawn.ownerDocument.body);
    }, 0);
  };
  return (
    <div class="cust-row net-grants" data-network-grants="" ref={list}>
      <div class="info">
        <div class="nm" data-network-grants-name="" tabIndex={-1}>
          {netT("grants.name")}
        </div>
        <div class="ds">{netT("grants.desc")}</div>
        {grants.length ? (
          groupGrants(grants).map(([scope, rows]) => (
            <div class="net-grant-group" data-grant-scope={scope} key={scope}>
              <div class="net-grant-scope">{grantScopeLabel(scope)}</div>
              <ul class="net-grant-list">
                {rows.map((row) => {
                  // The "session" group's heading already says whose rule it is.
                  const rule = scope === "session" ? "" : grantRuleLabel(row.ruleScope);
                  return (
                    <li class="net-grant" data-grant-host={row.host} key={row.key}>
                      <span class="net-grant-host">{row.host}</span>
                      {rule ? <span class="ds">{rule}</span> : null}
                      {row.tool === "*" ? (
                        <span class="ds">{netT("grants.everyTool")}</span>
                      ) : row.tool && row.tool !== NETWORK_TOOL ? (
                        <span class="ds" data-grant-tool={row.tool}>
                          {netT("grants.toolGlob", row.tool)}
                        </span>
                      ) : null}
                      {row.closedByDeny ? (
                        <span class="ds" data-grant-closed="">
                          {netT("grants.closedByDeny")}
                        </span>
                      ) : null}
                      {row.revoke ? (
                        <button
                          type="button"
                          class="outline-btn small"
                          data-grant-revoke=""
                          disabled={busy !== null}
                          onClick={() => void revoke(row)}
                          // A held key is one revoke: focus now lands on the next row's button.
                          onKeyDown={(event) => {
                            if (event.repeat) event.preventDefault();
                          }}
                        >
                          {netT(busy === row.key ? "grants.revoking" : "grants.revoke")}
                        </button>
                      ) : row.scope === "once" ? (
                        <span class="ds">{netT("grants.endsWithCell")}</span>
                      ) : null}
                    </li>
                  );
                })}
              </ul>
            </div>
          ))
        ) : (
          <div class="ds" data-network-grants-empty="" tabIndex={-1}>
            {netT("grants.empty")}
          </div>
        )}
        <ActionStatus note={note} />
      </div>
    </div>
  );
}
