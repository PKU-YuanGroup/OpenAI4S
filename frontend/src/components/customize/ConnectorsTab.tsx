import { useState } from "preact/hooks";
import { LANG, t } from "../../i18n";
import { api, apiErrorText } from "../../features/customize/api";
import { refreshCustTab } from "../../features/customize/actions";
import { nestedEditor } from "../../features/customize/state";
import { DATAPRO_CONNECTOR_ID } from "../../features/customize/vendors";
import {
  connectorDescription,
  connectorIdBadge,
  connectorsT,
  scienceSourceDescription,
  settingsT,
} from "../../features/customize/copy";
import {
  asList,
  asString,
  confirmAction,
} from "../../features/customize/host";
import { markCustomizeLoaded } from "../../features/customize/load";
import { useOptimisticToggle, useTabRead } from "./hooks";
import { ActionStatus, Hdr, IconGhost, Pill, Subhead, Toggle, type ActionNote } from "./ui";
import { CredentialsLink } from "./CredentialsTab";
import { DataProCard } from "./vendors/datapro";
import "./connectors-tab.css";

export function ConnectorsTab() {
  const [err, setErr] = useState<string | null>(null);
  const [conns, setConns] = useState<Record<string, unknown>[]>([]);
  const [directory, setDirectory] = useState<Record<string, unknown>[]>([]);
  const [datapro, setDatapro] = useState<{
    config: Record<string, unknown> | null;
    error: unknown;
  }>({ config: null, error: null });
  // G-115: the built-in science sources behind science_search.
  const [sources, setSources] = useState<{ rows: Record<string, unknown>[]; env: string; error: string | null }>({
    rows: [],
    env: "",
    error: null,
  });
  // G-117: the optional directory URL and what its last sync said.
  const [remote, setRemote] = useState<Record<string, unknown>>({ status: "off" });
  const [dirUrl, setDirUrl] = useState<string | null>(null);
  const [name, setName] = useState("");
  const [cmd, setCmd] = useState("");
  // SCI-04: adding from the directory and adding a custom server answer here.
  const [dirNote, setDirNote] = useState<ActionNote>(null);
  const [customNote, setCustomNote] = useState<ActionNote>(null);

  useTabRead(
    "connectors",
    async (current) => {
      const [d, dp, sci] = await Promise.all([
        api("/connectors"),
        api("/datapro/config")
          .then((config) => ({ config, error: null as unknown }))
          .catch((error) => ({ config: {} as Record<string, unknown>, error })),
        api("/connectors/science-sources")
          .then((body) => scienceSourcesState(body))
          .catch((error) => ({ rows: [], env: "", error: apiErrorText(error) })),
      ]);
      if (!current()) return;
      setConns(asList(d.connectors) as Record<string, unknown>[]);
      setDatapro(dp);
      setSources(sci);
      markCustomizeLoaded();
      try {
        const dir = await api("/connectors/directory");
        if (!current()) return;
        setDirectory(asList(dir.directory) as Record<string, unknown>[]);
        setRemote(dir.remote && typeof dir.remote === "object" ? (dir.remote as Record<string, unknown>) : { status: "off" });
      } catch {
        if (!current()) return;
        setDirectory([]);
      }
      try {
        const settings = await api("/connectors/directory/settings");
        if (!current()) return;
        setDirUrl(asString(settings.url));
      } catch {
        if (!current()) return;
        setDirUrl(null);
      }
    },
    setErr,
  );

  if (err) return <div>{err}</div>;

  return (
    <div>
      <Hdr title={t("cust.tab.connectors")} sub={settingsT("cust.connectors.desc")} />
      <CredentialsLink />
      <DataProCard config={datapro.config} configError={datapro.error} />
      <Subhead>{connectorsT("conn.science.head")}</Subhead>
      <div class="cust-note">{connectorsT("conn.science.desc")}</div>
      {sources.error ? (
        <div class="cust-note prof-warn">{connectorsT("conn.science.failed", sources.error)}</div>
      ) : null}
      {sources.rows.map((row) => (
        <ScienceSourceRow key={asString(row.id)} row={row} env={sources.env} />
      ))}
      {conns.some((k) => k.connector_id !== DATAPRO_CONNECTOR_ID) ? (
        <Subhead>{connectorsT("conn.mcp.head")}</Subhead>
      ) : null}
      {conns
        .filter((k) => k.connector_id !== DATAPRO_CONNECTOR_ID)
        .map((k) => (
          <ConnectorRow
            key={asString(k.connector_id)}
            k={k}
            catalog={directory.find((item) => item.id === k.connector_id)?.description}
          />
        ))}
      <Subhead>{t("cust.connectors.fromDirectory")}</Subhead>
      {dirUrl !== null ? <DirectoryUrlRow initial={dirUrl} remote={remote} /> : null}
      <ActionStatus note={dirNote} />
      {directory.map((item) => {
        if (
          item.id === DATAPRO_CONNECTOR_ID ||
          conns.some((k) => k.connector_id === item.id)
        ) {
          return null;
        }
        const fromRemote = item.source === "remote";
        return (
          <div class="cust-row" key={asString(item.id)}>
            <div class="info">
              <div class="nm">
                <span>{asString(item.name)}</span>
                {fromRemote ? <> <Pill>{connectorsT("conn.dir.remoteBadge")}</Pill></> : null}
              </div>
              <div class="ds">
                {fromRemote ? asString(item.description) : connectorDescription(item.id, item.description)}
              </div>
              {fromRemote ? (
                // A synced entry runs a command someone else wrote: show it before Add.
                <div class="ds conn-dir-cmd">
                  {connectorsT("conn.dir.runs", asList(item.command).concat(asList(item.args)).map(String).join(" "))}
                </div>
              ) : null}
            </div>
            <button
              type="button"
              class="outline-btn small"
              onClick={async () => {
                try {
                  const request: Record<string, unknown> = {
                    connector_id: item.id,
                    name: item.name,
                    description: item.description,
                    command: item.command,
                  };
                  if (item.args) request.args = item.args;
                  if (item.env) request.env = item.env;
                  await api("/connectors", {
                    method: "POST",
                    body: JSON.stringify(request),
                  });
                  setDirNote({ text: t("toast.connectors.added", asString(item.name)) });
                  refreshCustTab("connectors");
                } catch (e) {
                  setDirNote({ text: t("toast.addFailed", apiErrorText(e)), err: true });
                }
              }}
            >
              {t("common.add")}
            </button>
          </div>
        );
      })}
      <div class="cust-row">
        <div class="info">
          <div class="nm">{t("cust.connectors.customAddName")}</div>
          <div class="job-submit">
            <input
              class="cust-input"
              placeholder={t("cust.connectors.namePlaceholder")}
              style={{ flex: "0 0 120px" }}
              value={name}
              onInput={(e) => setName((e.target as HTMLInputElement).value)}
            />
            <input
              class="cust-input"
              placeholder={t("cust.connectors.cmdPlaceholder")}
              value={cmd}
              onInput={(e) => setCmd((e.target as HTMLInputElement).value)}
            />
            <button
              type="button"
              class="solid-btn small"
              // Both fields are required; an empty Add used to do nothing visible.
              disabled={!name.trim() || !cmd.trim()}
              onClick={async () => {
                const nm = name.trim();
                const command = cmd.trim();
                if (!nm || !command) return;
                try {
                  await api("/connectors", {
                    method: "POST",
                    body: JSON.stringify({ name: nm, command: command.split(/\s+/) }),
                  });
                  setName("");
                  setCmd("");
                  setCustomNote({ text: t("toast.connectors.added", nm) });
                  refreshCustTab("connectors");
                } catch (e) {
                  setCustomNote({ text: t("toast.addFailed", apiErrorText(e)), err: true });
                }
              }}
            >
              {t("common.add")}
            </button>
          </div>
          <ActionStatus note={customNote} />
        </div>
      </div>
    </div>
  );
}

/** G-117: what the directory's last sync said, in a sentence (or null). */
export function directoryStatusText(remote: Record<string, unknown>): { text: string; err: boolean } | null {
  const status = asString(remote.status);
  if (status === "ok" || status === "cached") {
    return { text: connectorsT("conn.dir.statusOk", Number(remote.count) || 0), err: false };
  }
  if (status === "error") return { text: connectorsT("conn.dir.statusError", asString(remote.error)), err: true };
  return null;
}

/**
 * G-117: the optional directory URL. Nothing is fetched until one is saved;
 * the server fetches it through the egress check, validates it and merges it
 * after the built-in entries.
 */
function DirectoryUrlRow({ initial, remote }: { initial: string; remote: Record<string, unknown> }) {
  const [url, setUrl] = useState(initial);
  const [note, setNote] = useState<ActionNote>(null);
  const status = directoryStatusText(remote);
  return (
    <div class="cust-row">
      <div class="info">
        <div class="nm">{connectorsT("conn.dir.urlLabel")}</div>
        <div class="ds">{connectorsT("conn.dir.urlHint")}</div>
        <div class="job-submit">
          <input
            class="cust-input"
            type="url"
            placeholder="https://"
            aria-label={connectorsT("conn.dir.urlLabel")}
            value={url}
            onInput={(e) => setUrl((e.target as HTMLInputElement).value)}
          />
          <button
            type="button"
            class="outline-btn small"
            disabled={url.trim() === initial}
            onClick={async () => {
              try {
                await api("/connectors/directory/settings", {
                  method: "PUT",
                  body: JSON.stringify({ url: url.trim() }),
                });
                setNote({ text: connectorsT("conn.dir.saved") });
                refreshCustTab("connectors");
              } catch (e) {
                setNote({ text: apiErrorText(e), err: true });
              }
            }}
          >
            {connectorsT("conn.dir.save")}
          </button>
        </div>
        {status ? <div class={"ds" + (status.err ? " prof-warn" : "")}>{status.text}</div> : null}
        <ActionStatus note={note} />
      </div>
    </div>
  );
}

/** G-115: the `/connectors/science-sources` body as the section draws it. */
export function scienceSourcesState(body: Record<string, unknown>): {
  rows: Record<string, unknown>[];
  env: string;
  error: string | null;
} {
  const sw = body.server_switch && typeof body.server_switch === "object" ? (body.server_switch as Record<string, unknown>) : {};
  return {
    rows: asList(body.sources).filter((row) => row && typeof row === "object") as Record<string, unknown>[],
    env: asString(sw.env),
    error: null,
  };
}

/**
 * G-115: one built-in science source -- its name, what it holds and a switch
 * stored on the server. A source the server turned off says so, and its
 * switch cannot turn it on.
 */
export function ScienceSourceRow({ row, env }: { row: Record<string, unknown>; env: string }) {
  const id = asString(row.id);
  const serverOff = row.status === "server_off";
  const enabled = useOptimisticToggle(row.enabled !== false, (on) =>
    api(`/connectors/science-sources/${encodeURIComponent(id)}`, {
      method: "PUT",
      body: JSON.stringify({ enabled: on }),
    }),
  );
  const label = asString(row.label) || id;
  return (
    <div class="cust-row" data-science-source={id}>
      <div class="info">
        <div class="nm">{label}</div>
        <div class="ds">{scienceSourceDescription(row)}</div>
        {serverOff ? <div class="ds prof-warn">{connectorsT("conn.science.serverOff", env)}</div> : null}
      </div>
      <Toggle on={enabled.on && !serverOff} disabled={serverOff} label={label} onClick={enabled.toggle} />
    </div>
  );
}

export function ConnectorRow({ k, catalog }: { k: Record<string, unknown>; catalog?: unknown }) {
  const enabled = useOptimisticToggle(!!k.enabled, (on) =>
    api(`/connectors/${k.connector_id}/enabled`, {
      method: "PUT",
      body: JSON.stringify({ enabled: on }),
    }),
  );
  const [testing, setTesting] = useState(false);
  // SCI-04: a test's answer (the tools it found, or why it failed) in the row.
  const [note, setNote] = useState<ActionNote>(null);
  const badge = connectorIdBadge(k.name, k.connector_id);
  return (
    <div class="cust-row">
      <div class="info">
        <div class="nm">
          <span>{asString(k.name)}</span>
          {badge ? <> <Pill>{badge}</Pill></> : null}
        </div>
        <div class="ds">{connectorDescription(k.connector_id, k.description, catalog)}</div>
        <ActionStatus note={note} />
      </div>
      <IconGhost
        name="pencil"
        title={t("common.edit")}
        onClick={() => {
          nestedEditor.value = { kind: "connector", connector: k };
        }}
      />
      <button
        type="button"
        class="outline-btn small"
        disabled={testing}
        onClick={async () => {
          setTesting(true);
          setNote(null);
          try {
            const r = await api(`/connectors/${k.connector_id}/probe`, { method: "POST" });
            const tools = asList(r.tools) as Array<{ name?: string }>;
            setNote(
              r.ok
                ? { text: t("toast.connectors.probeOk", tools.map((x) => x.name).join(LANG === "en" ? ", " : "、")) }
                : { text: t("toast.failed", asString(r.error)), err: true },
            );
          } catch (e) {
            setNote({ text: t("toast.connectors.testFailed", apiErrorText(e)), err: true });
          }
          setTesting(false);
        }}
      >
        {testing ? t("cust.connectors.testing") : t("cust.connectors.test")}
      </button>
      <Toggle on={enabled.on} label={asString(k.name)} onClick={enabled.toggle} />
      <IconGhost
        name="trash-2"
        title={t("common.delete")}
        onClick={async () => {
          if (!(await confirmAction(t("cust.connectors.deleteConfirm", asString(k.name))))) return;
          try {
            await api(`/connectors/${k.connector_id}`, { method: "DELETE" });
            refreshCustTab("connectors");
          } catch (e) {
            setNote({ text: t("toast.deleteFailed", apiErrorText(e)), err: true });
          }
        }}
      />
    </div>
  );
}
