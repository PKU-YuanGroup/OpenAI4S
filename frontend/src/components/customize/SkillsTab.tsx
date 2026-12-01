import type { ComponentChildren } from "preact";
import { useEffect, useState } from "preact/hooks";
import { LANG, t } from "../../i18n";
import { copyLookup } from "../../i18n/copy";
import { rankSkillItems, skillToAcItem, type AcItem } from "../../features/autocomplete/rank";
import { renderMd } from "../../features/md/render";
import { api, apiErrorText } from "../../features/customize/api";
import { closeCust, custTab, refreshCustTab } from "../../features/customize/actions";
import { nestedEditor } from "../../features/customize/state";
import {
  skillReadinessNote,
  skillReadinessParts,
  skillReadinessT,
} from "../../features/customize/environment";
import {
  asList,
  asString,
  confirmAction,
  customizeProject,
  dropSkillsCatalog,
  insertSkillMention,
} from "../../features/customize/host";
import { useOptimisticToggle, useTabRead } from "./hooks";
import { Icon } from "./icons";
import { ActionStatus, Empty, Hdr, IconGhost, Pill, Toggle, type ActionNote } from "./ui";
import "./skills-tab.css";
import { SkillGitHubImport, ghT } from "./SkillGitHubImport";

type Skill = Record<string, unknown>;

/** Search and network-limit strings the generated dictionaries do not carry. */
const st = copyLookup({
  zh: {
    "skills.search": "搜索技能：名称、说明里的词或中文关键词",
    "skills.searchCount": "{0} 个匹配",
    "skills.searchNone": "没有匹配「{0}」的技能",
    "skills.searchInCollection": "其中 {0} 个在 {1} 合集里",
    "skills.collectionHit": "{0} 合集匹配：共 {1} 个技能，展开即可查看。",
    "skills.net": "辅助代码限定联网 · {0} 个域名",
    "skills.netOff": "辅助代码不能联网",
    "skills.netTip":
      "这个技能自带的辅助函数（kernel.py）只能访问：{0}。它们访问其他网站的请求会被拒绝，批准也无法放宽。本会话的其他联网不受影响。",
    "skills.netOffTip":
      "这个技能自带的辅助函数（kernel.py）不能联网，批准也无法放开。本会话的其他联网——智能体自己的单元代码、网页检索、网页读取、host.bash——不受影响。",
    "skills.expand": "展开完整说明",
    "skills.collapse": "收起",
    "skills.needs": "需要：{0}",
    "skills.needsNothing": "需要：除内核外没有声明其他要求",
    "skills.req.gpu": "NVIDIA GPU",
    "skills.req.science": "科学计算 Python 包",
    "skills.network": "联网：{0}",
    "skills.doc": "SKILL.md 全文",
    "skills.docLoading": "正在读取 SKILL.md…",
    "skills.docFailed": "无法读取 SKILL.md：{0}",
    "skills.group.featured": "精选 · {0}",
    "skills.group.imported": "导入 · {0}",
    "skills.group.mine": "我的 · {0}",
    "skills.importedFrom": "导入自：{0}",
    "skills.group.unrunnable": "本机暂时用不了 · {0}",
    "skills.group.unrunnableWhy": "这些技能仍保留在列表里，但按本机目前的条件，智能体无法在这里运行它们：",
  },
  en: {
    "skills.search": "Search skills: name, a word from the description, or a Chinese keyword",
    "skills.searchCount": "{0}",
    "skills.searchNone": "No skill matches “{0}”",
    "skills.searchInCollection": "{0} of them in the {1} collection",
    "skills.collectionHit": "The {0} collection matches: {1}, listed when you show it.",
    "skills.net": "Helpers limited · {0}",
    "skills.netOff": "Helpers have no network",
    "skills.netTip":
      "This Skill's own helper functions (its kernel.py) can reach only: {0}. Their requests to other sites are refused, and approving one cannot widen the limit. The rest of this session's network is unchanged.",
    "skills.netOffTip":
      "This Skill's own helper functions (its kernel.py) cannot reach the network, and approving a request cannot lift that. The rest of this session's network is unchanged: the agent's own cells, web search, web fetch and host.bash.",
    "skills.expand": "Show the full description",
    "skills.collapse": "Hide",
    "skills.needs": "Needs: {0}",
    "skills.needsNothing": "Needs: nothing declared beyond the kernel",
    "skills.req.gpu": "an NVIDIA GPU",
    "skills.req.science": "scientific Python packages",
    "skills.network": "Network: {0}",
    "skills.doc": "SKILL.md",
    "skills.docLoading": "Reading SKILL.md…",
    "skills.docFailed": "Could not read SKILL.md: {0}",
    "skills.group.featured": "Featured · {0}",
    "skills.group.imported": "Imported · {0}",
    "skills.group.mine": "Mine · {0}",
    "skills.importedFrom": "Imported from: {0}",
    "skills.group.unrunnable": "Not usable on this machine yet · {0}",
    "skills.group.unrunnableWhy":
      "These skills stay in the list, but as this machine is set up the agent cannot run them here:",
  },
});

/** The domains a `host_only` skill's own helpers are limited to, or null. */
export function skillNetworkDomains(s: Skill): string[] | null {
  const caps = s.capabilities && typeof s.capabilities === "object" ? (s.capabilities as Skill) : {};
  const network = caps.network && typeof caps.network === "object" ? (caps.network as Skill) : {};
  if (network.mode !== "host_only") return null;
  return asList(network.domains).map((domain) => String(domain));
}

/**
 * SCI-07: what a `host_only` skill's manifest does, in words. It limits only
 * the Skill's own helper code (owner decision 34), never the session; with no
 * declared domain the helpers have no network at all, which used to read as
 * "limited to the domains it declares:" followed by nothing. Same meaning as
 * the conversation's network notice (`send/skill-network.ts`).
 */
export function skillNetworkCopy(domains: string[]): { summary: string; detail: string } {
  if (!domains.length) return { summary: st("skills.netOff"), detail: st("skills.netOffTip") };
  const count =
    LANG === "en" ? (domains.length === 1 ? "1 domain" : `${domains.length} domains`) : domains.length;
  return {
    summary: st("skills.net", count),
    detail: st("skills.netTip", domains.join(LANG === "en" ? ", " : "、")),
  };
}

/**
 * SCI-06: what a Skill's expanded row states besides its recipe -- the whole
 * description (the catalog's is cut at 200 characters, usually before "use
 * this skill when"), what it needs in words, and its network mode. `doc` is
 * `GET /skills/{name}` once it has answered.
 */
export function skillDetailFacts(
  s: Skill,
  doc: Skill | null,
): { description: string; needs: string; network: string | null } {
  const description =
    asString(doc?.full_description) || asString(doc?.description) || asString(s.description);
  const needs = asList(s.requirements)
    .map((item) => String(item).toLowerCase())
    .map((item) =>
      item === "gpu" ? st("skills.req.gpu") : item === "science" ? st("skills.req.science") : item,
    );
  const caps = s.capabilities && typeof s.capabilities === "object" ? (s.capabilities as Skill) : {};
  const net = caps.network && typeof caps.network === "object" ? (caps.network as Skill) : {};
  const ui = net.ui && typeof net.ui === "object" ? (net.ui as Skill) : {};
  const label = asString(LANG === "en" ? ui.label_en : ui.label_zh);
  return {
    description,
    needs: needs.length ? st("skills.needs", needs.join(LANG === "en" ? ", " : "、")) : st("skills.needsNothing"),
    network: label ? st("skills.network", label) : null,
  };
}

/** The expanded half of a Skill row: the full description, its needs, and SKILL.md. */
function SkillDetail({ s, scope, children }: { s: Skill; scope: string; children?: ComponentChildren }) {
  const [doc, setDoc] = useState<Skill | null>(null);
  const [failed, setFailed] = useState<string | null>(null);
  const name = asString(s.name);
  // A project Skill has no document route outside its project; its row says
  // what the catalog knows.
  const readable = scope !== "project";
  useEffect(() => {
    if (!readable) return undefined;
    let live = true;
    api(`/skills/${encodeURIComponent(name)}`).then(
      (read) => {
        if (live) setDoc(read);
      },
      (error) => {
        if (live) setFailed(apiErrorText(error));
      },
    );
    return () => {
      live = false;
    };
  }, [name, readable]);
  const facts = skillDetailFacts(s, doc);
  const body = doc ? asString(doc.body) : "";
  return (
    <div class="skill-detail">
      <div class="skill-detail-desc">{facts.description}</div>
      {children}
      <div class="skill-detail-fact">{facts.needs}</div>
      {facts.network ? <div class="skill-detail-fact">{facts.network}</div> : null}
      {!readable ? null : failed ? (
        <div class="skill-detail-fact prof-warn">{st("skills.docFailed", failed)}</div>
      ) : !doc ? (
        <div class="skill-detail-fact">{st("skills.docLoading")}</div>
      ) : body.trim() ? (
        <>
          <div class="skill-detail-head">{st("skills.doc")}</div>
          <div
            class="md skill-doc"
            dangerouslySetInnerHTML={{ __html: renderMd(body, { resources: "none" }) }}
          />
        </>
      ) : null}
    </div>
  );
}

/**
 * G-122: the name a row shows and the id beside it. The server's
 * `displayName` is the declared title or a name made from the id; the id stays
 * the key (enable switch, `/` mention, routes) and is shown as secondary text
 * whenever it reads differently.
 */
export function skillRowNames(s: Skill): { shown: string; id: string | null } {
  const id = asString(s.name);
  const shown = asString(s.displayName) || id;
  return { shown, id: id && id !== shown ? id : null };
}

/**
 * G-119: a Skill this machine cannot run as it is set up -- a requirement
 * checked and missing (an NVIDIA GPU) or a load the agent is refused. A
 * requirement nobody can check here ("unknown") is not enough: it may run.
 */
export function cannotRunHere(s: Skill): boolean {
  const rd = s.readiness && typeof s.readiness === "object" ? (s.readiness as Skill) : null;
  return !!rd && rd.state === "needs_setup" && skillReadinessParts(s) !== null;
}

/** The reasons a group of unrunnable Skills share, each said once (G-119). */
export function unrunnableReasons(skills: Skill[]): { lines: string[]; compute: boolean } {
  const lines: string[] = [];
  let compute = false;
  skills.forEach((s) => {
    const parts = skillReadinessParts(s);
    if (!parts) return;
    compute = compute || parts.compute;
    parts.lines.forEach((line) => {
      if (!lines.includes(line)) lines.push(line);
    });
  });
  return { lines, compute };
}

export type SkillGroupId = "featured" | "imported" | "mine";

const GROUP_ORDER: SkillGroupId[] = ["featured", "imported", "mine"];

/**
 * G-120: which group a row belongs to. The daemon says (`group`); an older
 * one does not, and then shipped Skills are Featured and the rest are Mine.
 */
export function skillGroup(s: Skill): SkillGroupId {
  if (s.group === "featured" || s.group === "imported" || s.group === "mine") return s.group;
  return s.scope === "bundled" ? "featured" : "mine";
}

export type SkillGroup = {
  id: SkillGroupId;
  /** Skills in the group, collection members included. */
  count: number;
  singles: Skill[];
  /** A collection stays one row (its members listed when shown). */
  collections: Array<{ cid: string; members: Skill[] }>;
};

/**
 * G-119 / G-120: the catalog as the tab draws it -- Featured, Imported and
 * Mine, each with its count and empty groups left out, and the Skills this
 * machine cannot run set apart. A collection is one row in its group.
 */
export function groupSkills(skills: Skill[]): { groups: SkillGroup[]; unrunnable: Skill[] } {
  const unrunnable: Skill[] = [];
  const byGroup = new Map<SkillGroupId, { singles: Skill[]; collections: Map<string, Skill[]> }>();
  GROUP_ORDER.forEach((id) => byGroup.set(id, { singles: [], collections: new Map() }));
  skills.forEach((s) => {
    const slot = byGroup.get(skillGroup(s))!;
    const cid = asString(s.collection);
    if (cid) {
      slot.collections.set(cid, [...(slot.collections.get(cid) || []), s]);
    } else if (cannotRunHere(s)) {
      unrunnable.push(s);
    } else {
      slot.singles.push(s);
    }
  });
  const groups = GROUP_ORDER.map((id) => {
    const slot = byGroup.get(id)!;
    const collections = [...slot.collections.keys()]
      .sort()
      .map((cid) => ({ cid, members: slot.collections.get(cid) || [] }));
    const count = slot.singles.length + collections.reduce((n, c) => n + c.members.length, 0);
    return { id, count, singles: slot.singles, collections };
  }).filter((group) => group.count > 0);
  return { groups, unrunnable };
}

/**
 * G-119: the Skills this machine cannot run, folded into one closed group
 * whose explanation is said once, above the rows, instead of in red under
 * every one of them.
 */
function UnrunnableGroup({ skills, pid }: { skills: Skill[]; pid: string | null }) {
  if (!skills.length) return null;
  const why = unrunnableReasons(skills);
  return (
    <details class="skill-group skill-group-unrunnable" data-skill-group="unrunnable">
      <summary class="skill-group-head">{st("skills.group.unrunnable", skills.length)}</summary>
      <div class="ds skill-group-why">
        <div>{st("skills.group.unrunnableWhy")}</div>
        <ul>
          {why.lines.map((line) => (
            <li key={line}>{line}</li>
          ))}
        </ul>
        {why.compute ? (
          <button type="button" class="outline-btn small skill-ready-go" onClick={() => custTab("compute")}>
            {skillReadinessT("ready.openCompute")}
          </button>
        ) : null}
      </div>
      {skills.map((s) => (
        <SkillRow key={asString(s.name) + asString(s.scope)} s={s} pid={pid} quiet />
      ))}
    </details>
  );
}

function skillScope(s: Skill): "project" | "bundled" | "personal" {
  if (s.scope === "project") return "project";
  if (s.scope === "bundled") return "bundled";
  return "personal";
}

/**
 * The catalog rows matching `query`, best first -- the `/` picker's ranking,
 * so a skill found one way is found the other.
 */
export function searchSkills(skills: Skill[], query: string): Skill[] {
  const byItem = new Map<AcItem, Skill>();
  const items = skills.map((s) => {
    const domains = skillNetworkDomains(s);
    const item = skillToAcItem({
      name: asString(s.name),
      displayName: asString(s.displayName || s.name),
      // The domains are searchable too: "pubmed" finds the skill that reaches it.
      description: asString(s.description) + (domains ? " " + domains.join(" ") : ""),
      collection: s.collection,
    });
    byItem.set(item, s);
    return item;
  });
  return rankSkillItems(items, query).map((item) => byItem.get(item) as Skill);
}

/** Lowercase, with spaces, hyphens and underscores dropped: "bio skills" is "bioskills". */
function collectionKey(text: string): string {
  return text.toLowerCase().replace(/[\s_-]+/g, "");
}

export type SkillSearch = {
  hits: Skill[];
  /** Collections the query names by id (SCI-09), with every member. */
  named: Array<{ id: string; members: Skill[] }>;
  /** How many of `hits` sit inside each collection. */
  inCollections: Array<{ id: string; count: number }>;
};

/**
 * SCI-09: a search reaches a collection by its own name as well as its
 * members. "bioskills" used to answer "No skill matches" over a list whose
 * last row was "bioskills collection (561 skills)": the members are named
 * `bio-...` and none of their descriptions says "bioskills".
 */
export function searchSkillCatalog(skills: Skill[], query: string): SkillSearch {
  const hits = searchSkills(skills, query);
  const key = collectionKey(query.trim());
  const members = new Map<string, Skill[]>();
  skills.forEach((s) => {
    const cid = asString(s.collection);
    if (cid) members.set(cid, [...(members.get(cid) || []), s]);
  });
  const named =
    key.length >= 3
      ? [...members.keys()]
          .filter((cid) => collectionKey(cid).includes(key))
          .sort()
          .map((id) => ({ id, members: members.get(id) || [] }))
      : [];
  const counts = new Map<string, number>();
  hits.forEach((s) => {
    const cid = asString(s.collection);
    if (cid) counts.set(cid, (counts.get(cid) || 0) + 1);
  });
  const inCollections = [...counts.entries()]
    .sort(([a], [b]) => a.localeCompare(b))
    .map(([id, count]) => ({ id, count }));
  return { hits, named, inCollections };
}

/** The line above the results: how many, how many inside a collection, which collection matched. */
export function skillSearchCountText(found: SkillSearch, query: string): string {
  const parts: string[] = [];
  if (found.hits.length) {
    const n = found.hits.length;
    const count = st("skills.searchCount", LANG === "en" ? (n === 1 ? "1 match" : `${n} matches`) : n);
    const inside = found.inCollections.map(({ id, count: c }) => st("skills.searchInCollection", c, id));
    const [sep, end] = LANG === "en" ? [", ", "."] : ["，", "。"];
    parts.push(inside.length ? count + sep + inside.join(sep) + end : count);
  }
  found.named.forEach(({ id, members }) => {
    const n = members.length;
    parts.push(st("skills.collectionHit", id, LANG === "en" ? (n === 1 ? "1 skill" : `${n} skills`) : n));
  });
  return parts.length ? parts.join(" ") : st("skills.searchNone", query.trim());
}

/** A collection folded to one row, with its members listed when shown. */
function CollectionRows({
  cid,
  members,
  open,
  onToggle,
  pid,
}: {
  cid: string;
  members: Skill[];
  open: boolean;
  onToggle: () => void;
  pid: string | null;
}) {
  return (
    <div data-skill-collection={cid}>
      <div class="cust-row">
        <div class="info">
          <div class="nm">{t("cust.skills.collection", cid, members.length)}</div>
          <div class="ds">{t("cust.skills.collectionDesc")}</div>
        </div>
        <button type="button" class="outline-btn small" onClick={onToggle}>
          {t(open ? "cust.skills.collectionHide" : "cust.skills.collectionShow")}
        </button>
      </div>
      {open ? members.map((s) => <SkillRow key={asString(s.name) + cid} s={s} pid={pid} />) : null}
    </div>
  );
}

export function SkillRow({ s, pid, quiet = false }: { s: Skill; pid: string | null; quiet?: boolean }) {
  const scope = skillScope(s);
  const { shown: name, id: shownId } = skillRowNames(s);
  // `quiet`: inside the unrunnable group, which says why once (G-119).
  const note = quiet ? null : skillReadinessNote(s);
  const domains = skillNetworkDomains(s);
  const network = domains ? skillNetworkCopy(domains) : null;
  const enabled = useOptimisticToggle(s.enabled !== false, (on) =>
    api(`/skills/catalog/${encodeURIComponent(asString(s.name))}/enabled`, {
      method: "PUT",
      body: JSON.stringify({ enabled: on }),
    }),
  );
  // SCI-04: a failed delete is said in the row, not behind the dialog.
  const [actionNote, setActionNote] = useState<ActionNote>(null);
  // SCI-06: the name opens the whole description, the needs and SKILL.md.
  const [open, setOpen] = useState(false);
  const toggleOpen = () => setOpen(!open);
  // Why it cannot run here and what loading it does to the network: right
  // under the description, open or not, never below a long SKILL.md.
  const importedFrom = asString(s.importedFrom);
  const limits = (
    <>
      {importedFrom ? (
        <div class="ds skill-source">{st("skills.importedFrom", importedFrom)}</div>
      ) : null}
      {note ? (
        <div class="ds prof-warn skill-ready">
          <span>{note.text}</span>
          {note.compute ? (
            <button type="button" class="outline-btn small skill-ready-go" onClick={() => custTab("compute")}>
              {skillReadinessT("ready.openCompute")}
            </button>
          ) : null}
        </div>
      ) : null}
      {network ? (
        <details class="skill-net">
          <summary>{network.summary}</summary>
          <div class="ds">{network.detail}</div>
        </details>
      ) : null}
    </>
  );
  return (
    <div class={"cust-row" + (open ? " skill-open" : "")}>
      <div class="info">
        <div class="nm">
          <button
            type="button"
            class="skill-name"
            data-skill-expand=""
            aria-expanded={open ? "true" : "false"}
            title={st(open ? "skills.collapse" : "skills.expand")}
            onClick={toggleOpen}
          >
            <Icon name={open ? "chevron-down" : "chevron-right"} size={14} />
            <span>{name}</span>
          </button>{" "}
          {shownId ? (
            <>
              <code class="skill-id">{shownId}</code>{" "}
            </>
          ) : null}
          <Pill>{t(`skill.scope.${scope}`)}</Pill>
        </div>
        {open ? (
          <SkillDetail s={s} scope={scope}>
            {limits}
          </SkillDetail>
        ) : (
          <>
            <div class="ds skill-desc" onClick={toggleOpen}>
              {asString(s.description)}
            </div>
            {limits}
          </>
        )}
        <ActionStatus note={actionNote} />
      </div>
      <button
        type="button"
        class="outline-btn small skill-use"
        aria-label={t("skill.useInChat")}
        title={t("skill.useInChat")}
        onClick={() => {
          closeCust();
          insertSkillMention(asString(s.name));
        }}
      >
        <Icon name="message-square" size={14} />
        <span>{t("skill.useInChat")}</span>
      </button>
      {s.versioned ? (
        <IconGhost
          name="clock"
          title={t("skill.historyBtn")}
          onClick={() => {
            nestedEditor.value = {
              kind: "skill-history",
              name: asString(s.name),
              scope,
              projectId: scope === "project" ? pid : null,
            };
          }}
        />
      ) : null}
      {s.editable && scope === "personal" ? (
        <>
          <IconGhost
            name="pencil"
            title={t("common.edit")}
            onClick={() => {
              nestedEditor.value = { kind: "skill", name: asString(s.name) };
            }}
          />
          <IconGhost
            name="trash-2"
            title={t("common.delete")}
            onClick={async () => {
              if (!(await confirmAction(t("cust.skills.deleteConfirm", asString(s.name))))) return;
              try {
                await api(`/skills/${encodeURIComponent(asString(s.name))}`, {
                  method: "DELETE",
                });
                dropSkillsCatalog();
                refreshCustTab("skills");
              } catch (e) {
                setActionNote({ text: t("toast.deleteFailed", apiErrorText(e)), err: true });
              }
            }}
          />
        </>
      ) : null}
      {scope !== "project" ? (
        <Toggle on={enabled.on} label={asString(s.name)} onClick={enabled.toggle} />
      ) : null}
    </div>
  );
}

export function SkillsTab() {
  const [err, setErr] = useState<string | null>(null);
  const [skills, setSkills] = useState<Skill[]>([]);
  const [openCollections, setOpenCollections] = useState<Record<string, boolean>>({});
  const [query, setQuery] = useState("");
  // G-121: the GitHub import panel, opened from the "Your skills" row.
  const [showGitHub, setShowGitHub] = useState(false);
  const pid = customizeProject.value;

  useTabRead(
    "skills",
    async (current) => {
      const personalRequest = api("/skills/catalog");
      const projectRequest = pid
        ? api(`/projects/${encodeURIComponent(pid)}/skills/catalog`).catch(() => ({
            skills: [],
          }))
        : Promise.resolve({ skills: [] });
      const [personalData, projectData] = await Promise.all([
        personalRequest,
        projectRequest,
      ]);
      if (!current()) return;
      const personalSkills = asList(personalData.skills) as Skill[];
      const projectSkills = asList(projectData.skills) as Skill[];
      setSkills([...personalSkills, ...projectSkills]);
    },
    setErr,
    [pid],
  );

  if (err) return <div>{err}</div>;

  const search = (
    <input
      class="cust-input skill-search"
      type="search"
      value={query}
      placeholder={st("skills.search")}
      aria-label={st("skills.search")}
      onInput={(e) => setQuery((e.target as HTMLInputElement).value)}
    />
  );
  const trimmed = query.trim();
  const toggleCollection = (cid: string) =>
    setOpenCollections((prev) => ({ ...prev, [cid]: !prev[cid] }));
  if (trimmed) {
    // A search reaches collection members too: 561 of the 612 skills are inside
    // one; and the collection itself by its name (SCI-09).
    const found = searchSkillCatalog(skills, trimmed);
    return (
      <div>
        <Hdr title={t("palette.group.skills")} sub={t("cust.skills.desc", skills.length)} />
        {search}
        <div class="cust-note skill-search-count" role="status">
          {skillSearchCountText(found, trimmed)}
        </div>
        {found.named.map(({ id, members }) => (
          <CollectionRows
            key={id}
            cid={id}
            members={members}
            open={!!openCollections[id]}
            onToggle={() => toggleCollection(id)}
            pid={pid}
          />
        ))}
        {found.hits.map((s) => (
          <SkillRow key={asString(s.name) + asString(s.scope)} s={s} pid={pid} />
        ))}
      </div>
    );
  }

  const { groups, unrunnable } = groupSkills(skills);

  return (
    <div>
      <Hdr title={t("palette.group.skills")} sub={t("cust.skills.desc", skills.length)} />
      {search}
      <div class="cust-row">
        <div class="info">
          <div class="nm">{t("cust.skills.yourSkills")}</div>
          <div class="cust-actrow">
            <button
              type="button"
              class="outline-btn small"
              onClick={() => {
                nestedEditor.value = { kind: "skill", name: null };
              }}
            >
              {t("cust.skills.newBtn")}
            </button>
            <button
              type="button"
              class="outline-btn small"
              onClick={() => {
                nestedEditor.value = { kind: "skill-import" };
              }}
            >
              {t("cust.skills.importBtn")}
            </button>
            <button
              type="button"
              class="outline-btn small"
              aria-expanded={showGitHub ? "true" : "false"}
              onClick={() => setShowGitHub(!showGitHub)}
            >
              {ghT("gh.open")}
            </button>
          </div>
        </div>
      </div>
      {showGitHub ? <SkillGitHubImport /> : null}
      {groups.map((group) => (
        <section class="skill-group" data-skill-group={group.id} key={group.id}>
          <h3 class="skill-group-head">{st(`skills.group.${group.id}`, group.count)}</h3>
          {group.singles.map((s) => (
            <SkillRow key={asString(s.name) + asString(s.scope)} s={s} pid={pid} />
          ))}
          {group.collections.map(({ cid, members }) => (
            <CollectionRows
              key={cid}
              cid={cid}
              members={members}
              open={!!openCollections[cid]}
              onToggle={() => toggleCollection(cid)}
              pid={pid}
            />
          ))}
        </section>
      ))}
      <UnrunnableGroup skills={unrunnable} pid={pid} />
      {!skills.length ? <Empty>{t("cust.skills.desc", 0)}</Empty> : null}
    </div>
  );
}
