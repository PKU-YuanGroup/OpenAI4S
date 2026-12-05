import { useState } from "preact/hooks";
import { t } from "../../i18n";
import { api, apiErrorText } from "../../features/customize/api";
import { refreshCustTab } from "../../features/customize/actions";
import { confirmAction, hint } from "../../features/customize/host";
import {
  addedPattern,
  categoryLabel,
  decisionLabel,
  globalRulesSummary,
  groupDecision,
  groupRules,
  installRule,
  permT,
  ruleCount,
  ruleRefusalText,
  toolDescription,
  type PermRule,
} from "../../features/customize/permissions";
import { roleT, settingsReadOnly } from "../../features/customize/roles";
import { currentId } from "../../stores/session";
import { useOptimistic, useTabRead } from "./hooks";
import { Hdr, IconGhost, Note } from "./ui";

type ScopeMeta = { scope: string; scope_id: string; label: string };
type ScopeKey = "conversation" | "project" | "global";
type Rule = PermRule;

/** `installs`: a rule about package installs, which may not allow (PERM-1). */
function DecSelect({
  value,
  disabled,
  installs,
  onChange,
}: {
  value: string;
  disabled?: boolean;
  installs?: boolean;
  onChange: (v: string) => void;
}) {
  return (
    <select
      class="perm-dec"
      value={value}
      disabled={disabled}
      onChange={(e) => onChange((e.target as HTMLSelectElement).value)}
    >
      <option
        value="allow"
        disabled={!!installs}
        title={installs ? permT("permrules.installOnce") : undefined}
      >
        {t("perm.btn.allow")}
      </option>
      <option value="ask">{t("cust.perm.decision.ask")}</option>
      <option value="deny">{t("perm.btn.deny")}</option>
    </select>
  );
}

/** `locked`: a team member, who may not reset the global tier (TEAM-23). */
function ResetRow({ locked }: { locked: boolean }) {
  return (
    <div class="cust-row">
      <div class="info">
        <div class="nm">{t("cust.perm.resetName")}</div>
        <div class="ds">
          {t("cust.perm.resetDesc")}
          {locked ? " " + roleT("role.perm.resetMember") : ""}
        </div>
      </div>
      <button
        type="button"
        class="outline-btn small"
        disabled={locked}
        title={locked ? roleT("role.perm.resetMember") : undefined}
        onClick={async () => {
          if (locked) return;
          if (!(await confirmAction(t("cust.perm.resetConfirm")))) return;
          try {
            await api("/permissions/reset", { method: "POST" });
            refreshCustTab("permissions");
            hint(t("toast.perm.resetDone"));
          } catch (e) {
            hint(t("toast.failed", apiErrorText(e)), true);
          }
        }}
      >
        {t("cust.perm.resetBtn")}
      </button>
    </div>
  );
}

/**
 * One rule. The decision is optimistic: the select moves at once, and a
 * refused write puts it back. It used to stay on the refused choice -- nothing
 * re-rendered, so Preact never reset the select -- while the rule kept its
 * old decision.
 */
function RuleRow({ g, r, locked }: { g: ScopeMeta; r: Rule; locked: boolean }) {
  const decision = useOptimistic<string>(
    r.decision,
    (next) =>
      api("/permissions", {
        method: "POST",
        body: JSON.stringify({
          scope: g.scope,
          scope_id: g.scope_id,
          tool: r.tool,
          pattern: r.pattern,
          decision: next,
        }),
      }),
    {
      done: () => {
        hint(t("toast.perm.ruleUpdated"));
        // R9-LOOK-1: a network rule is stored one way for an allow and
        // another for a deny, so this row may hold another text now.
        refreshCustTab("permissions");
      },
      failed: (e) =>
        hint(ruleRefusalText(e, r.pattern) ?? t("toast.perm.updateFailed", apiErrorText(e)), true),
    },
  );
  const what = toolDescription(r.tool);
  const installs = installRule(r.tool, r.pattern);
  return (
    <div class="perm-rule">
      <span class="perm-rtool">{r.tool}</span>
      <span class="perm-rwhat">
        {what ? <span class="perm-rdesc">{what}</span> : null}
        <span class="perm-rpat mono">{r.pattern}</span>
        {installs && r.decision === "allow" ? (
          <span class="perm-rdesc">{permT("permrules.installIgnored")}</span>
        ) : null}
      </span>
      <DecSelect
        value={decision.value ?? r.decision}
        disabled={decision.busy || locked}
        installs={installs}
        onChange={decision.set}
      />
      {locked ? null : (
      <IconGhost
        name="trash-2"
        title={t("common.delete")}
        onClick={async () => {
          try {
            await api(`/permissions/${r.rule_id}`, { method: "DELETE" });
            refreshCustTab("permissions");
          } catch (e) {
            hint(t("toast.deleteFailed", apiErrorText(e)), true);
          }
        }}
      />
      )}
    </div>
  );
}

/**
 * PERM-3: one collapsible group of a scope's rules -- what they govern and
 * what they amount to on the header, the tool names and patterns inside.
 */
function RuleGroup({
  g,
  category,
  rules,
  locked,
}: {
  g: ScopeMeta;
  category: string;
  rules: Rule[];
  locked: boolean;
}) {
  const decision = groupDecision(rules);
  return (
    <details class="perm-grp" data-category={category} data-decision={decision}>
      <summary class="perm-grp-h">
        <span class="perm-grp-name">{categoryLabel(category)}</span>
        {" · "}
        <span class="perm-grp-dec">{decisionLabel(decision)}</span>
        {" · "}
        <span class="perm-grp-n">{ruleCount(rules.length)}</span>
      </summary>
      {rules.map((r) => (
        <RuleRow key={r.rule_id} g={g} r={r} locked={locked} />
      ))}
    </details>
  );
}

function AddRow({ g }: { g: ScopeMeta }) {
  const [tool, setTool] = useState("");
  const [pat, setPat] = useState("*");
  const [dec, setDec] = useState("ask");
  const installs = installRule(tool.trim(), pat.trim() || "*");
  const refused = installs && dec === "allow";
  return (
    <div class="perm-rule perm-add">
      <input
        class="perm-in"
        placeholder={t("cust.perm.toolPlaceholder")}
        value={tool}
        onInput={(e) => setTool((e.target as HTMLInputElement).value)}
      />
      <input
        class="perm-in"
        placeholder={t("cust.perm.patternPlaceholder")}
        value={pat}
        onInput={(e) => setPat((e.target as HTMLInputElement).value)}
      />
      <DecSelect value={dec} installs={installs} onChange={setDec} />
      {refused ? <span class="perm-rdesc">{permT("permrules.installOnce")}</span> : null}
      <button
        type="button"
        class="outline-btn small"
        onClick={async () => {
          if (!tool.trim()) {
            hint(t("toast.perm.enterTool"), true);
            return;
          }
          if (refused) {
            // The server refuses it too; say why here instead of a failed save.
            hint(permT("permrules.installOnce"), true);
            return;
          }
          const pattern = addedPattern(tool.trim(), pat);
          try {
            await api("/permissions", {
              method: "POST",
              body: JSON.stringify({
                scope: g.scope,
                scope_id: g.scope_id,
                tool: tool.trim(),
                pattern,
                decision: dec,
              }),
            });
            setTool("");
            setPat("*");
            setDec("ask");
            refreshCustTab("permissions");
          } catch (e) {
            hint(ruleRefusalText(e, pattern) ?? t("toast.addFailed", apiErrorText(e)), true);
          }
        }}
      >
        {t("common.add")}
      </button>
    </div>
  );
}

export function PermissionsTab() {
  const [note, setNote] = useState<string | null>(null);
  const [data, setData] = useState<Record<string, unknown> | null>(null);
  const [scopes, setScopes] = useState<ScopeKey[]>([]);

  useTabRead(
    "permissions",
    async (current) => {
      // Global rules exist with or without a session. With none open the tab
      // used to print "only global defaults are shown below" and stop there.
      const id = currentId.value;
      const next = await api(id ? `/frames/${id}/permissions` : "/permissions");
      if (!current()) return;
      setNote(id ? null : t("cust.perm.noSessionNote"));
      setScopes(id ? ["conversation", "project", "global"] : ["global"]);
      setData(next);
    },
    setNote,
  );

  const meta: Record<string, ScopeMeta> | null = data
    ? {
        global: { scope: "global", scope_id: "", label: t("cust.perm.scope.global") },
        project: {
          scope: "project",
          scope_id: String(data.project_id || ""),
          label: t("cust.perm.scope.project"),
        },
        conversation: {
          scope: "conversation",
          scope_id: String(data.root_frame_id || ""),
          label: t("cust.perm.scope.conversation"),
        },
      }
    : null;

  const byScope = (data && (data.rules as Record<string, Rule[]> | undefined)) || {};
  // Team member: the global tier is the admin's (403 `admin_only`); their own
  // conversation and project rules stay editable.
  const readOnly = settingsReadOnly();

  return (
    <div>
      <Hdr title={t("cust.perm.title")} sub={permT("permrules.desc")} />
      {data ? <Note>{globalRulesSummary(byScope.global || [])}</Note> : null}
      {note ? <Note>{note}</Note> : null}
      {meta
        ? scopes.map((k) => {
            const g = meta[k]!;
            const rules = byScope[k] || [];
            const locked = readOnly && k === "global";
            return (
              <div class="perm-sec" key={k}>
                <div class="perm-sec-h">{g.label}</div>
                {locked ? (
                  <div data-admin-only="">
                    <Note>{roleT("role.perm.globalMember")}</Note>
                  </div>
                ) : null}
                {!rules.length ? <Note>{t("cust.perm.noRules")}</Note> : null}
                {groupRules(rules).map((group) => (
                  <RuleGroup
                    key={group.category}
                    g={g}
                    category={group.category}
                    rules={group.rules}
                    locked={locked}
                  />
                ))}
                {locked ? null : <AddRow g={g} />}
              </div>
            );
          })
        : null}
      <ResetRow locked={readOnly} />
    </div>
  );
}
