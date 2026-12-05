import { useState } from "preact/hooks";
import { t } from "../../i18n";
import { api, apiErrorText } from "../../features/customize/api";
import { askText } from "../../features/chrome/dialog";
import { refreshCustTab } from "../../features/customize/actions";
import { asList, asRecord, asString, customizeProject, hint } from "../../features/customize/host";
import { copyLookup } from "../../i18n/copy";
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
import {
  type MemoryRow,
  type ReviewQueue,
  decideMemories,
  memoriesByCategory,
  memoryDecisionText,
  memoryGroupLabel,
  memoryGroups,
  memoryGroupsT,
  memoryMoveBody,
  memoryMoveCategories,
  memoryMoveTargets,
  moveMemory,
  pickMemoryGroup,
  reviewRows,
  rowScope,
} from "../../features/customize/memoryGroups";
import { roleT, settingsReadOnly } from "../../features/customize/roles";
import { useAlive } from "./use-timer-lease";
import { useOptimisticToggle, useTabRead } from "./hooks";
import { type ActionNote, ActionStatus, Empty, Hdr, IconGhost, Pill, Subhead, Toggle } from "./ui";
import "./memory-tab.css";

/** R1-UIC-16: a proposed correction (`replaces`, R1-MEM-12) and what Keep replaced. */
const fixT = copyLookup({
  en: {
    "memory.fix.pill": "Correction",
    "memory.fix.replaced": "Replaced: {0}.",
  },
  zh: {
    "memory.fix.pill": "更正",
    "memory.fix.replaced": "已替换：{0}。",
  },
});

/**
 * R1-UIC-18: what automatic capture refused today (`refused_today` of
 * `GET /memory/auto`, R1-MEM-22), a count per reason. The reasons are
 * `memory_capture.refusal`'s; an unknown one is shown by its stored name.
 */
const refusedT = copyLookup({
  en: {
    "memory.refused.line": "Not saved today: {0}.",
    "memory.refused.sep": "; ",
    "memory.refused.multi_line": "{0} ran over several lines",
    "memory.refused.too_long": "{0} too long",
    "memory.refused.code": "{0} contained code",
    "memory.refused.credential": "{0} looked like a password or key",
    "memory.refused.empty": "{0} empty",
    "memory.refused.other": "{1}: {0}",
  },
  zh: {
    "memory.refused.line": "今天没有保存：{0}。",
    "memory.refused.sep": "；",
    "memory.refused.multi_line": "{0} 条跨了多行",
    "memory.refused.too_long": "{0} 条太长",
    "memory.refused.code": "{0} 条含有代码",
    "memory.refused.credential": "{0} 条像是密码或密钥",
    "memory.refused.empty": "{0} 条为空",
    "memory.refused.other": "{1}：{0} 条",
  },
});

/** Today's refusals in words, or "" when there were none. */
export function refusedTodayText(raw: unknown): string {
  const parts = Object.entries(asRecord(raw))
    .filter(([, count]) => typeof count === "number" && Number.isFinite(count) && count > 0)
    .map(([reason, count]) => {
      const key = "memory.refused." + reason;
      const known = reason !== "line" && reason !== "sep" && reason !== "other" && refusedT(key, count) !== key;
      return known ? refusedT(key, count) : refusedT("memory.refused.other", count, reason);
    });
  return parts.length ? refusedT("memory.refused.line", parts.join(refusedT("memory.refused.sep"))) : "";
}

/** The text of the memory a proposal would replace, or "". */
function replacesText(row: MemoryRow): string {
  return asString(asRecord(row.replaces).content);
}

/**
 * A scope's name. Its own component: the project list it reads changes far
 * more often than anything else on this tab.
 */
function ScopeName({ pid }: { pid: string }) {
  return <>{memScopeLabel(pid)}</>;
}

/** H-47: a group's name -- "About you" for the global tier, else the project's. */
function GroupName({ id }: { id: string }) {
  return <>{memoryGroupLabel(id)}</>;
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
  // H-47: the group open on the right, the entry being moved, the review
  // action in flight, and what the last one did.
  const [review, setReview] = useState<ReviewQueue>({ pending: [], held: [] });
  const [chosen, setChosen] = useState<string | null>(null);
  const [moving, setMoving] = useState<{ id: string; to: string; block: string } | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [reviewNote, setReviewNote] = useState<ActionNote>(null);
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
      const [m, mem, cat, context, autoState, queue] = await Promise.all([
        api("/memory/enabled"),
        api("/memory?project_id=all").catch(() => ({ memories: [] })),
        api("/memory/categories?project_id=all").catch(() => ({ categories: [] })),
        api(`/memory/context?project_id=${encodeURIComponent(active)}`).catch(() => null),
        api("/memory/auto").catch(() => null),
        // H-47: what capture proposed, in every scope, as the list is read.
        api("/memory/pending?project_id=all").catch(() => ({ pending: [], held: [] })),
      ]);
      if (!current()) return;
      setEnabled(!!m.enabled);
      setAuto(autoState);
      setReview({
        pending: asList(queue && queue.pending) as MemoryRow[],
        held: asList(queue && queue.held) as MemoryRow[],
      });
      setMemories(asList(mem.memories) as Record<string, unknown>[]);
      setCats(asList(cat.categories) as Record<string, unknown>[]);
      setCtx(context);
      setScope(active);
    },
    setErr,
    [active],
  );

  if (err) return <div>{err}</div>;

  // H-47: "About you" and one group per project; the search sets the counts.
  const shown = filterMemories(memories, query);
  const current = active === "global" ? null : active;
  const groups = memoryGroups(memories, review, current, shown);
  const gid = pickMemoryGroup(groups, chosen, current);
  const savedHere = shown.filter((x) => rowScope(x) === gid);
  const pendingHere = review.pending.filter((x) => rowScope(x) === gid);
  const reviewHere = [...pendingHere, ...review.held.filter((x) => rowScope(x) === gid)];

  const decide = async (rows: MemoryRow[], verb: "confirm" | "dismiss", key: string) => {
    if (busy) return;
    setBusy(key);
    setChosen(gid); // the page stays on this group when its queue empties
    setReviewNote(null);
    try {
      // A kept correction's answer names the memory it took out of effect.
      const replaced: string[] = [];
      const send = async (path: string, init?: RequestInit) => {
        const answer = await api(path, init);
        const old = asString(asRecord(answer.replaced).content);
        if (old) replaced.push(`“${old}”`);
        return answer;
      };
      const result = await decideMemories(send, rows, verb, apiErrorText);
      if (!alive()) return;
      const said = memoryDecisionText(verb, result);
      setReviewNote({
        text: replaced.length ? said + " " + fixT("memory.fix.replaced", replaced.join("; ")) : said,
        err: result.failed.length > 0,
      });
      refreshCustTab("memory");
    } finally {
      if (alive()) setBusy(null);
    }
  };

  const move = async (x: MemoryRow) => {
    if (!moving || busy) return;
    const body = memoryMoveBody(x, moving.to, moving.block);
    if (!body) {
      setMoving(null);
      return;
    }
    setBusy(asString(x.memory_id));
    setChosen(gid);
    try {
      await moveMemory(api, x, body);
      if (!alive()) return;
      setMoving(null);
      hint(memoryGroupsT("memory.move.done", memoryGroupLabel(moving.to), memoryBlockLabel(moving.block)));
      refreshCustTab("memory");
    } catch (e) {
      hint(apiErrorText(e), true);
    } finally {
      if (alive()) setBusy(null);
    }
  };

  const savedRow = (x: MemoryRow) => {
    const id = asString(x.memory_id);
    const here = moving && moving.id === id ? moving : null;
    return (
      <div class="cust-row mem-row" key={id}>
        <div class="info">
          <div class="ds">{asString(x.content)}</div>
          <div class="ds">
            {memorySourceLabel(x.source) ? <Pill>{memorySourceLabel(x.source)}</Pill> : null}
            {x.updated_at ? <Pill>{t("cust.memory.edited")}</Pill> : null}
          </div>
          {here ? (
            <div class="mem-move" data-memory-move="">
              <select
                class="cust-input"
                aria-label={memoryGroupsT("memory.move.to")}
                title={memoryGroupsT("memory.move.to")}
                value={here.to}
                onChange={(e) => setMoving({ ...here, to: (e.target as HTMLSelectElement).value })}
              >
                {memoryMoveTargets(rowScope(x), readOnly).map((pid) => (
                  <option value={pid} key={pid}>
                    <GroupName id={pid} />
                  </option>
                ))}
              </select>
              <select
                class="cust-input"
                aria-label={memoryGroupsT("memory.move.category")}
                title={memoryGroupsT("memory.move.category")}
                value={here.block}
                onChange={(e) => setMoving({ ...here, block: (e.target as HTMLSelectElement).value })}
              >
                {memoryMoveCategories(asString(x.block, "general")).map((b) => (
                  <option value={b} key={b}>
                    {memoryBlockLabel(b)}
                  </option>
                ))}
              </select>
              <button type="button" class="solid-btn small" disabled={busy === id} onClick={() => void move(x)}>
                {memoryGroupsT("memory.move.go")}
              </button>
              <button type="button" class="outline-btn small" onClick={() => setMoving(null)}>
                {memoryGroupsT("memory.move.cancel")}
              </button>
            </div>
          ) : null}
        </div>
        <div class="mem-row-acts">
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
            name="folder"
            title={memoryGroupsT("memory.move")}
            size={14}
            onClick={() =>
              setMoving(here ? null : { id, to: rowScope(x), block: asString(x.block, "general") })
            }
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
      </div>
    );
  };

  const reviewRow = (x: MemoryRow) => {
    const id = asString(x.memory_id);
    const held = x.status === "held";
    const old = replacesText(x);
    return (
      <div class="cust-row mem-review-row" key={id} data-memory-status={held ? "held" : "pending"}>
        <div class="info">
          {old ? (
            <div class="ds mem-review-fix" data-memory-replaces={asString(asRecord(x.replaces).memory_id)}>
              <span class="mem-review-old">{old}</span>
              {" → "}
              <span>{asString(x.content)}</span>
            </div>
          ) : (
            <div class="ds">{asString(x.content)}</div>
          )}
          <div class="ds">
            <Pill>{memoryBlockLabel(asString(x.block, "general"))}</Pill>
            {old ? <Pill>{fixT("memory.fix.pill")}</Pill> : null}
            {held ? <Pill>{memoryGroupsT("memory.review.held")}</Pill> : null}
          </div>
        </div>
        <div class="cust-actrow">
          <button type="button" class="solid-btn small" disabled={!!busy} onClick={() => void decide([x], "confirm", id)}>
            {memoryGroupsT("memory.review.keep")}
          </button>
          <button type="button" class="outline-btn small" disabled={!!busy} onClick={() => void decide([x], "dismiss", id)}>
            {memoryGroupsT("memory.review.dismiss")}
          </button>
        </div>
      </div>
    );
  };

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
            {refusedTodayText(auto.refused_today) ? (
              <div class="ds" data-memory-refused="">
                {refusedTodayText(auto.refused_today)}
              </div>
            ) : null}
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
      {memories.length || reviewRows(review).length ? (
        <div class="mem-layout" data-memory-groups="">
          <nav class="mem-groups" aria-label={memoryGroupsT("memory.groups.label")}>
            {groups.map((g) => (
              <button
                type="button"
                key={g.id}
                class={"mem-group" + (g.id === gid ? " on" : "")}
                aria-pressed={g.id === gid}
                data-memory-group={g.id}
                onClick={() => {
                  setChosen(g.id);
                  setMoving(null);
                  setReviewNote(null);
                }}
              >
                <span class="mem-group-name">
                  <GroupName id={g.id} />
                  {g.id === current ? (
                    <span class="mem-group-tag">{memoryGroupsT("memory.group.current")}</span>
                  ) : null}
                </span>
                <span class="mem-group-count">{g.saved}</span>
                {g.review ? (
                  <span class="mem-group-review">{memoryGroupsT("memory.group.review", g.review)}</span>
                ) : null}
              </button>
            ))}
          </nav>
          <div class="mem-group-body">
            {gid === "global" ? <div class="mem-group-hint">{memoryGroupsT("memory.group.globalHint")}</div> : null}
            <ActionStatus note={reviewNote} />
            {reviewHere.length ? (
              <div class="mem-review" data-memory-review="">
                <div class="mem-review-head">
                  <div class="nm">{memoryGroupsT("memory.review.title", reviewHere.length)}</div>
                  {pendingHere.length > 1 ? (
                    <div class="cust-actrow">
                      <button
                        type="button"
                        class="outline-btn small"
                        disabled={!!busy}
                        onClick={() => void decide(pendingHere, "confirm", "all")}
                      >
                        {memoryGroupsT("memory.review.keepAll", pendingHere.length)}
                      </button>
                      <button
                        type="button"
                        class="outline-btn small"
                        disabled={!!busy}
                        onClick={() => void decide(pendingHere, "dismiss", "all")}
                      >
                        {memoryGroupsT("memory.review.dismissAll", pendingHere.length)}
                      </button>
                    </div>
                  ) : null}
                </div>
                <div class="ds">{memoryGroupsT("memory.review.desc")}</div>
                {reviewHere.map(reviewRow)}
              </div>
            ) : null}
            {memoriesByCategory(savedHere).map(({ block: b, rows }) => (
              <div key={b}>
                <Subhead>{memoryBlockLabel(b) + " · " + rows.length}</Subhead>
                {rows.map(savedRow)}
              </div>
            ))}
            {!savedHere.length && !reviewHere.length ? (
              <Empty>
                {query.trim() ? memoryPageT("memory.searchNone", query.trim()) : memoryGroupsT("memory.group.empty")}
              </Empty>
            ) : null}
          </div>
        </div>
      ) : null}
      {!memories.length && !reviewRows(review).length ? <Empty>{t("cust.memory.empty")}</Empty> : null}
    </div>
  );
}
