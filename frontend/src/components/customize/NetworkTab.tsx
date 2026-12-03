import { useEffect, useState } from "preact/hooks";
import { t } from "../../i18n";
import { copyLookup } from "../../i18n/copy";
import { api } from "../../features/customize/api";
import { asList, asString, hint } from "../../features/customize/host";
import {
  createTelemetryDrain,
  readTelemetryConsent,
} from "../../features/customize/telemetry";
import { useAlive } from "./use-timer-lease";
import { useOptimisticToggle, useTabRead } from "./hooks";
import { markCustomizeLoaded } from "../../features/customize/load";
import { roleT, settingsReadOnly } from "../../features/customize/roles";
import { Hdr, Note, Pill, Toggle } from "./ui";
import { CredentialsLink } from "./CredentialsTab";
import { DoubaoSearchCard } from "./vendors/doubao";
import { OllamaWebCard } from "./vendors/ollama";
import { SearchEngines } from "./SearchEngines";
import {
  CategoryToggle,
  ContactEmailSetting,
  EgressModeSetting,
  InstallSourcesSetting,
  LearnMore,
  NetworkGrants,
  readNetworkSettings,
  type NetworkSettings,
} from "./NetworkSettings";

/**
 * The allowlist section's words: what the domain groups are, when they apply,
 * and the group names, which the server sends in English.
 */
const nt = copyLookup({
  zh: {
    "network.desc":
      "应用联网：OpenAI4S 替智能体发出的请求——网页搜索、读取网页、科学数据库、下载数据，由下面的开关和白名单控制；调用模型服务不受影响。内核联网：单元里运行的代码自己上网，默认由沙盒阻止，这里的设置不会放开它。",
    "network.sub": "控制 OpenAI4S 替智能体发出的联网请求。",
    "allowlist.sub": "下面已开启的分类里的域名，智能体可以直接访问。",
    "network.allowName": "应用联网",
    "network.enabledDesc": "已开启 — 智能体可以检索文献、查询科学数据库、读取网页和下载数据",
    "network.disabledDesc": "已关闭 — 智能体不再联网检索，只用本地知识和已有文件",
    "allowlist.title": "出网白名单（按用途分组的域名）",
    "allowlist.skills":
      "另外，加载带联网清单的技能（如 literature-review）会把那个会话进一步限定到技能声明的域名，可在「技能」页查看。",
    "allowlist.granted": "已批准的域名：{0}",
    "allowlist.more": "还有 {0} 个",
    "group.Literature & preprints": "文献与预印本",
    "group.Package indexes": "软件包索引",
    "group.Professional datasets": "专业数据集",
    "group.Web search": "网页搜索",
    "group.NCBI / NIH": "NCBI / NIH",
    "group.Genomics": "基因组学",
    "group.Proteomics & structures": "蛋白质组学与结构",
    "group.Clinical & pharmacology": "临床与药理",
  },
  en: {
    "network.desc":
      "App networking: requests OpenAI4S makes for the agent — web search, reading web pages, science databases, downloading data — governed by the switch and allowlist below; calls to the model service are not affected. Kernel networking: code running in cells going online itself, blocked by the sandbox by default; nothing here opens it.",
    "network.sub": "Controls the requests OpenAI4S makes online for the agent.",
    "allowlist.sub": "The agent reaches hosts in the categories switched on below without asking.",
    "network.allowName": "App networking",
    "network.enabledDesc": "On — the agent can search literature, query science databases, read web pages and download data",
    "network.disabledDesc": "Off — the agent does not search online and uses only local knowledge and existing files",
    "allowlist.title": "Outbound allowlist (domains grouped by purpose)",
    "allowlist.skills":
      "A Skill with a network manifest (such as literature-review) further limits the session that loads it to the domains it declares; see the Skills tab.",
    "allowlist.granted": "Approved domains: {0}",
    "allowlist.more": "{0} more",
  },
});

/** A group's name in the UI language; the server's English name otherwise. */
export function allowlistGroupName(name: string): string {
  const key = "group." + name;
  const label = nt(key);
  return label === key ? name : label;
}

const GROUP_PILLS = 12;

export function NetworkTab() {
  const alive = useAlive();
  const [err, setErr] = useState<string | null>(null);
  const [allow, setAllow] = useState<{
    enabled: boolean | null;
    groups: Array<Record<string, unknown>>;
    mode: string;
    granted: string[];
  }>({ enabled: null, groups: [], mode: "off", granted: [] });
  const [doubao, setDoubao] = useState<{
    config: Record<string, unknown> | null;
    error: unknown;
  }>({ config: null, error: null });
  const [ollama, setOllama] = useState<{
    config: Record<string, unknown> | null;
    error: unknown;
  }>({ config: null, error: null });
  const [search, setSearch] = useState<Record<string, unknown>>({});
  const [settings, setSettings] = useState<NetworkSettings | null>(null);
  const network = useOptimisticToggle(
    allow.enabled,
    (on) =>
      api("/network/status", {
        method: "PUT",
        body: JSON.stringify({ enabled: on }),
      }),
    {
      done: (_on, r) => {
        hint(
          (r as Record<string, unknown>).enabled
            ? t("toast.network.enabled")
            : t("toast.network.disabled"),
        );
      },
    },
  );

  useTabRead(
    "network",
    async (current) => {
      const [d, db, ol] = await Promise.all([
        api("/preferences/builtin-allowlist"),
        api("/doubao-search/config")
          .then((config) => ({ config, error: null as unknown }))
          .catch((error) => ({ config: {} as Record<string, unknown>, error })),
        api("/ollama-web/config")
          .then((config) => ({ config, error: null as unknown }))
          .catch((error) => ({ config: {} as Record<string, unknown>, error })),
      ]);
      if (!current()) return;
      setAllow({
        enabled: !!d.enabled,
        groups: asList(d.groups) as Array<Record<string, unknown>>,
        mode: asString(d.egress_mode) || "off",
        granted: asList(d.granted).map((item) => String(item)),
      });
      setDoubao(db);
      setOllama(ol);
      markCustomizeLoaded();
      try {
        const sc = await api("/search/config");
        if (current()) setSearch(sc);
      } catch {
        /* original swallowed */
      }
      // G-88: the runtime egress setting. An older daemon has no route; the
      // section is then simply not shown.
      try {
        const ns = await api("/network/settings");
        if (current()) setSettings(readNetworkSettings(ns));
      } catch {
        /* no runtime network settings on this daemon */
      }
    },
    setErr,
  );

  if (err) return <div>{err}</div>;
  // Team member (TEAM-23): every write here is the admin's (403 `admin_only`);
  // the page shows the state, without the key forms.
  const readOnly = settingsReadOnly();

  return (
    <div>
      {/* ENV-3: "the agent's web_search / web_fetch / bash and code requests"
          put code in cells under a switch that never reached it: the switch
          governs the app's own requests, the kernel sandbox governs code. */}
      {/* G-86: one sentence; the app-vs-kernel explanation is one click away. */}
      <Hdr title={t("cust.network.title")} sub={nt("network.sub")} />
      <CredentialsLink />
      <LearnMore>{nt("network.desc")}</LearnMore>
      {readOnly ? (
        <div data-admin-only="">
          <Note>{roleT("role.network.member")}</Note>
        </div>
      ) : (
        <>
          <OllamaWebCard config={ollama.config} configError={ollama.error} />
          <DoubaoSearchCard config={doubao.config} configError={doubao.error} />
        </>
      )}
      <div class="cust-row">
        <div class="info">
          <div class="nm">{nt("network.allowName")}</div>
          <div class="ds">
            {network.on ? nt("network.enabledDesc") : nt("network.disabledDesc")}
          </div>
        </div>
        <Toggle
          on={network.on}
          label={nt("network.allowName")}
          disabled={!network.ready || readOnly}
          title={readOnly ? roleT("role.adminOnly") : undefined}
          onClick={() => {
            if (!readOnly) network.toggle();
          }}
        />
      </div>
      <SearchEngines raw={search} onSaved={setSearch} readOnly={readOnly} />
      {allow.groups.length ? (
        <div
          class="search-engines-head allowlist-head"
          data-egress-mode={settings ? settings.egress.mode : allow.mode}
        >
          <div class="nm">{nt("allowlist.title")}</div>
          <div class="ds">{nt("allowlist.sub")}</div>
          <LearnMore>{nt("allowlist.skills")}</LearnMore>
          {allow.granted.length ? (
            <div class="ds">{nt("allowlist.granted", allow.granted.join(", "))}</div>
          ) : null}
        </div>
      ) : null}
      <EgressModeSetting
        state={settings ? settings.egress : null}
        readOnly={readOnly}
        onSaved={setSettings}
      />
      <NetworkGrants grants={settings ? settings.grants : null} onSaved={setSettings} />
      <InstallSourcesSetting
        state={settings ? settings.install : null}
        readOnly={readOnly}
        onSaved={setSettings}
      />
      <ContactEmailSetting
        state={settings ? settings.contact : null}
        readOnly={readOnly}
        onSaved={setSettings}
      />
      {allow.groups.map((g, i) => {
        const domains = asList(g.domains).map((dm) => String(dm));
        const hidden = domains.length - GROUP_PILLS;
        const name = allowlistGroupName(asString(g.name || g.label));
        // G-87: each category is a switch, read from the runtime settings.
        const category = settings?.categories.find((c) => c.id === asString(g.id)) || null;
        return (
          <div class="cust-row" key={i} data-egress-category={asString(g.id)}>
            <div class="info">
              <div class="nm">
                <span>{name}</span>
              </div>
              <div class="ds" title={domains.join(", ")}>
                {domains.slice(0, GROUP_PILLS).map((dm) => (
                  <Pill key={dm}>{dm}</Pill>
                ))}
                {hidden > 0 ? <Pill>{nt("allowlist.more", hidden)}</Pill> : null}
              </div>
            </div>
            <CategoryToggle category={category} label={name} readOnly={readOnly} onSaved={setSettings} />
          </div>
        );
      })}
      <TelemetryToggle alive={alive} readOnly={readOnly} />
    </div>
  );
}

function TelemetryToggle({ alive, readOnly }: { alive: () => boolean; readOnly: boolean }) {
  const [consent, setConsent] = useState<{
    enabled: boolean;
    env_locked: boolean;
  } | null>(null);
  const [on, setOn] = useState(false);

  useEffect(() => {
    void (async () => {
      try {
        const d = await api("/telemetry/consent");
        if (!alive()) return;
        const next = readTelemetryConsent(d);
        setConsent(next);
        setOn(next.enabled);
      } catch {
        /* original returns */
      }
    })();
  }, [alive]);

  if (!consent) return null;

  if (consent.env_locked || readOnly) {
    const why = consent.env_locked ? t("cust.telemetry.envlock") : roleT("role.adminOnly");
    return (
      <div class="cust-row">
        <div class="info">
          <div class="nm">{t("cust.telemetry.name")}</div>
          <div class="ds">{why}</div>
        </div>
        <Toggle on={consent.enabled} disabled title={why} label={t("cust.telemetry.name")} onClick={() => {}} />
      </div>
    );
  }

  return (
    <LiveTelemetry initial={consent.enabled} on={on} setOn={setOn} alive={alive} />
  );
}

function LiveTelemetry({
  initial,
  on,
  setOn,
  alive,
}: {
  initial: boolean;
  on: boolean;
  setOn: (v: boolean) => void;
  alive: () => boolean;
}) {
  const [drain] = useState(() =>
    createTelemetryDrain(initial, (next) => setOn(next), { alive }),
  );
  return (
    <div class="cust-row">
      <div class="info">
        <div class="nm">{t("cust.telemetry.name")}</div>
        <div class="ds">{on ? t("cust.telemetry.on") : t("cust.telemetry.off")}</div>
      </div>
      <Toggle on={on} label={t("cust.telemetry.name")} onClick={() => drain.onclick()} />
    </div>
  );
}
