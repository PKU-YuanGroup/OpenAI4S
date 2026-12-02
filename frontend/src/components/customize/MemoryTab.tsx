import { useState } from "preact/hooks";
import { t } from "../../i18n";
import { api, apiErrorText } from "../../features/customize/api";
import { askText } from "../../features/chrome/dialog";
import { refreshCustTab } from "../../features/customize/actions";
import { asList, asString, customizeProject, hint } from "../../features/customize/host";
import {
  MEMORY_BLOCKS,
  filterMemories,
  memScopeIds,
  memScopeLabel,
  memoryAppliedText,
  memoryBlockHint,
  memoryBlockLabel,
  memoryPageT,
  memorySourceLabel,
} from "../../features/customize/memory";
import { roleT, settingsReadOnly } from "../../features/customize/roles";
import { useAlive } from "./use-timer-lease";
import { useOptimisticToggle, useTabRead } from "./hooks";
import { Empty, Hdr, IconGhost, Pill, Subhead, Toggle } from "./ui";
import "./memory-tab.css";

/**
 * A scope's name. Its own component: the project list it reads changes far
 * more often than anything else on this tab.
 */
function ScopeName({ pid }: { pid: string }) {
  return <>{memScopeLabel(pid)}</>;
}

function InjectedInto({ pid }: { pid: string }) {
  return <>{t("cust.memory.injectedInto", memScopeLabel(pid))}</>;
}

export function MemoryTab() {
  const alive = useAlive();
  const [err, setErr] = useState<string | null>(null);
  const [enabled, setEnabled] = useState<boolean | null>(null);
  const [memories, setMemories] = useState<Record<string, unknown>[]>([]);
  const [cats, setCats] = useState<Record<string, unknown>[]>([]);
  const [ctx, setCtx] = useState<Record<string, unknown> | null>(null);
  // Team member (TEAM-23): the switch and the all-projects tier are the
  // admin's (403 `admin_only`); a member saves memory for a project.
  const readOnly = settingsReadOnly();
  const scopes = memScopeIds(customizeProject.value).filter((id) => !readOnly || id !== "global");
  const active = scopes[scopes.length - 1] || "global";
  const [block, setBlock] = useState("user");
  const [scope, setScope] = useState(active);
  const [content, setContent] = useState("");
  const [saving, setSaving] = useState(false);
  // G-125: automatic capture, search, and a clear-all with an in-page confirm.
  const [auto, setAuto] = useState<Record<string, unknown> | null>(null);
  const [query, setQuery] = useState("");
  const [confirmClear, setConfirmClear] = useState(false);
  const [clearNote, setClearNote] = useState<string | null>(null);
  const autoSwitch = useOptimisticToggle(auto ? auto.switch === true : null, (on) =>
    api("/memory/auto", { method: "PUT", body: JSON.stringify({ enabled: on }) }),
  );
  const memory = useOptimisticToggle(
    enabled,
    (on) =>
      api("/memory/enabled", {
        method: "PUT",
        body: JSON.stringify({ enabled: on }),
      }),
    { done: (on) => hint(on ? t("toast.memory.enabled") : t("toast.memory.disabled")) },
  );

  useTabRead(
    "memory",
    async (current) => {
      const [m, mem, cat, context, autoState] = await Promise.all([
        api("/memory/enabled"),
        api("/memory?project_id=all").catch(() => ({ memories: [] })),
        api("/memory/categories?project_id=all").catch(() => ({ categories: [] })),
        api(`/memory/context?project_id=${encodeURIComponent(active)}`).catch(() => null),
        api("/memory/auto").catch(() => null),
      ]);
      if (!current()) return;
      setEnabled(!!m.enabled);
      setAuto(autoState);
      setMemories(asList(mem.memories) as Record<string, unknown>[]);
      setCats(asList(cat.categories) as Record<string, unknown>[]);
      setCtx(context);
      setScope(active);
    },
    setErr,
    [active],
  );

  if (err) return <div>{err}</div>;

  const groups: Record<string, Record<string, unknown>[]> = {};
  const shown = filterMemories(memories, query);
  shown.forEach((x) => {
    const b = asString(x.block, "general");
    (groups[b] = groups[b] || []).push(x);
  });

  return (
    <div>
      <Hdr title={t("cust.memory.title")} sub={t("cust.memory.desc")} />
      <div class="cust-row">
        <div class="info">
          <div class="nm">{t("cust.memory.enableName")}</div>
          <div class="ds">
            {memory.on ? t("cust.memory.enabledDesc") : t("cust.memory.disabledDesc")}
            {readOnly ? " " + roleT("role.memory.toggleMember") : ""}
          </div>
        </div>
        <Toggle
          on={memory.on}
          label={t("cust.memory.enableName")}
          disabled={!memory.ready || readOnly}
          onClick={() => {
            if (!readOnly) memory.toggle();
          }}
        />
      </div>
      {auto ? (
        <div class="cust-row" data-memory-auto="">
          <div class="info">
            <div class="nm">{memoryPageT("memory.auto.name")}</div>
            <div class="ds">
              {memoryPageT("memory.auto.desc", Number(auto.daily_cap) || 0)}
              {auto.server_off ? " " + memoryPageT("memory.auto.serverOff") : ""}
            </div>
          </div>
          <Toggle
            on={autoSwitch.on && memory.on && !auto.server_off}
            label={memoryPageT("memory.auto.name")}
            disabled={!autoSwitch.ready || !memory.on || !!auto.server_off}
            onClick={autoSwitch.toggle}
          />
        </div>
      ) : null}
      <div class="cust-row">
        <div class="info">
          <div class="nm">{t("cust.memory.addName")}</div>
          {!scopes.length ? (
            <div class="ds" data-admin-only="">
              {roleT("role.memory.scopeMember")}
            </div>
          ) : (
          <div class="job-submit">
            <select
              class="cust-input"
              style={{ flex: "0 0 150px" }}
              title={t("cust.memory.scopeName")}
              value={scope}
              onChange={(e) => setScope((e.target as HTMLSelectElement).value)}
            >
              {scopes.map((id) => (
                <option value={id} key={id}>
                  <ScopeName pid={id} />
                </option>
              ))}
            </select>
            <select
              class="cust-input"
              style={{ flex: "0 0 120px" }}
              value={block}
              onChange={(e) => setBlock((e.target as HTMLSelectElement).value)}
            >
              {MEMORY_BLOCKS.map((k) => (
                <option value={k} key={k}>
                  {memoryBlockLabel(k)}
                </option>
              ))}
            </select>
            <input
              class="cust-input"
              placeholder={t("cust.memory.contentPlaceholder")}
              value={content}
              onInput={(e) => setContent((e.target as HTMLInputElement).value)}
            />
            <button
              type="button"
              class="solid-btn small"
              disabled={saving}
              onClick={async () => {
                const v = content.trim();
                if (!v || saving) return;
                setSaving(true);
                try {
                  await api("/memory", {
                    method: "POST",
                    body: JSON.stringify({
                      content: v,
                      block,
                      project_id: scope,
                    }),
                  });
                  setContent("");
                  refreshCustTab("memory");
                } catch (e) {
                  hint(t("artifact.save.err", apiErrorText(e)), true);
                } finally {
                  if (alive()) setSaving(false);
                }
              }}
            >
              {t("common.save")}
            </button>
          </div>
          )}
          {scopes.length ? (
            <div class="ds" data-memory-block-hint="">
              {memoryBlockHint(block)}
            </div>
          ) : null}
        </div>
      </div>
      {ctx ? (
        <div class="cust-row">
          <div class="info">
            <div class="nm">
              <InjectedInto pid={active} />
            </div>
            <div class="ds" data-memory-applied="">
              {memoryAppliedText(ctx)}
            </div>
          </div>
        </div>
      ) : null}
      {cats.length ? (
        <div class="cust-row">
          <div class="info">
            <div class="nm">{t("cust.memory.categories")}</div>
            <div class="ds">
              {cats.map((k, i) => (
                <Pill key={i}>
                  {memoryBlockLabel(asString(k.block, "general")) + " · " + String(k.count)}
                </Pill>
              ))}
            </div>
          </div>
        </div>
      ) : null}
      {memories.length ? (
        <div class="cust-row mem-tools">
          <div class="info">
            <input
              class="cust-input"
              type="search"
              value={query}
              placeholder={memoryPageT("memory.search")}
              aria-label={memoryPageT("memory.search")}
              onInput={(e) => setQuery((e.target as HTMLInputElement).value)}
            />
            {query.trim() && !shown.length ? (
              <div class="ds" role="status">
                {memoryPageT("memory.searchNone", query.trim())}
              </div>
            ) : null}
            {confirmClear ? (
              <div class="mem-clear-ask" role="alert">
                <div class="ds prof-warn">{memoryPageT("memory.clearAsk", memories.length)}</div>
                <div class="cust-actrow">
                  <button
                    type="button"
                    class="outline-btn small mem-clear-go"
                    onClick={async () => {
                      try {
                        const r = await api("/memory/clear", {
                          method: "POST",
                          body: JSON.stringify({ project_id: "all", confirm: true }),
                        });
                        setClearNote(memoryPageT("memory.cleared", Number(r.deleted) || 0));
                        setConfirmClear(false);
                        refreshCustTab("memory");
                      } catch (e) {
                        setClearNote(apiErrorText(e));
                      }
                    }}
                  >
                    {memoryPageT("memory.clearConfirm")}
                  </button>
                  <button type="button" class="outline-btn small" onClick={() => setConfirmClear(false)}>
                    {memoryPageT("memory.clearCancel")}
                  </button>
                </div>
              </div>
            ) : null}
            {clearNote ? <div class="ds">{clearNote}</div> : null}
          </div>
          {!readOnly && !confirmClear ? (
            <button
              type="button"
              class="outline-btn small"
              onClick={() => {
                setClearNote(null);
                setConfirmClear(true);
              }}
            >
              {memoryPageT("memory.clear")}
            </button>
          ) : null}
        </div>
      ) : null}
      {Object.keys(groups)
        .sort()
        .map((b) => (
          <div key={b}>
            <Subhead>{memoryBlockLabel(b)}</Subhead>
            {(groups[b] || []).map((x) => (
              <div class="cust-row" key={asString(x.memory_id)}>
                <div class="info">
                  <div class="ds">{asString(x.content)}</div>
                  <div class="ds">
                    <Pill>
                      <ScopeName pid={asString(x.project_id)} />
                    </Pill>
                    {memorySourceLabel(x.source) ? <Pill>{memorySourceLabel(x.source)}</Pill> : null}
                    {x.updated_at ? <Pill>{t("cust.memory.edited")}</Pill> : null}
                  </div>
                </div>
                <IconGhost
                  name="pencil"
                  title={t("common.edit")}
                  size={14}
                  onClick={async () => {
                    const next = await askText(t("cust.memory.editPrompt"), asString(x.content));
                    if (next === null) return;
                    const value = String(next).trim();
                    if (!value || value === asString(x.content)) return;
                    try {
                      await api(
                        `/memory/${x.memory_id}?project_id=${encodeURIComponent(asString(x.project_id, "global"))}`,
                        { method: "PATCH", body: JSON.stringify({ content: value }) },
                      );
                      refreshCustTab("memory");
                    } catch (e) {
                      hint(apiErrorText(e), true);
                    }
                  }}
                />
                <IconGhost
                  name="trash-2"
                  title={t("common.delete")}
                  size={14}
                  onClick={async () => {
                    try {
                      await api(
                        `/memory/${x.memory_id}?project_id=${encodeURIComponent(asString(x.project_id, "global"))}`,
                        { method: "DELETE" },
                      );
                      refreshCustTab("memory");
                    } catch (e) {
                      hint(apiErrorText(e), true);
                    }
                  }}
                />
              </div>
            ))}
          </div>
        ))}
      {!memories.length ? <Empty>{t("cust.memory.empty")}</Empty> : null}
    </div>
  );
}
