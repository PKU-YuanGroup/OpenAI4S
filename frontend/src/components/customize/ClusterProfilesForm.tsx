import { useEffect, useState } from "preact/hooks";
import { copyLookup } from "../../i18n/copy";
import { api, apiErrorText } from "../../features/customize/api";
import { useAlive } from "./use-timer-lease";
import { ActionStatus, type ActionNote } from "./ui";
import "./cluster-profiles.css";

/** Feature-local: the generated `i18n/en.ts` / `zh.ts` are byte-checked extracts. */
export const clusterT = copyLookup({
  zh: {
    "cl.summary": "编辑集群配置（{0} 个配置）",
    "cl.file": "保存到 {0}，与 `openai4s cluster` 读取的是同一个文件；原文件（含注释）另存为 cluster.toml.bak。",
    "cl.broken": "当前文件无法读取：{0}。保存会用下面的内容替换它。",
    "cl.restart": "文件已改动：重启 OpenAI4S 后正在运行的服务才会使用新的配置；`openai4s cluster` 命令立即生效。",
    "cl.clusterName": "集群名称",
    "cl.prefix": "作业名前缀",
    "cl.profile": "配置名",
    "cl.partition": "分区",
    "cl.qos": "QoS",
    "cl.cpus": "CPU 核数",
    "cl.memory": "内存（MB）",
    "cl.gpus": "GPU 数",
    "cl.walltime": "最长运行时间（小时）",
    "cl.nodes": "节点数",
    "cl.description": "说明",
    "cl.add": "添加配置",
    "cl.remove": "删除",
    "cl.save": "保存",
    "cl.saving": "正在保存…",
    "cl.saved": "已保存。",
    "cl.failed": "无法保存：{0}",
    "cl.noSecrets": "这里没有放密码或令牌的字段：集群账号仍由 SSH 和调度器自己的认证管理。",
  },
  en: {
    "cl.summary": "Edit the cluster configuration ({0} profiles)",
    "cl.file": "Saved to {0}, the same file `openai4s cluster` reads; the previous file, comments included, is kept as cluster.toml.bak.",
    "cl.broken": "The current file cannot be read: {0}. Saving replaces it with what is below.",
    "cl.restart": "The file has changed: restart OpenAI4S for the running server to use it; `openai4s cluster` uses it at once.",
    "cl.clusterName": "Cluster name",
    "cl.prefix": "Job name prefix",
    "cl.profile": "Profile name",
    "cl.partition": "Partition",
    "cl.qos": "QoS",
    "cl.cpus": "CPUs",
    "cl.memory": "Memory (MB)",
    "cl.gpus": "GPUs",
    "cl.walltime": "Wall time (hours)",
    "cl.nodes": "Nodes",
    "cl.description": "Description",
    "cl.add": "Add profile",
    "cl.remove": "Remove",
    "cl.save": "Save",
    "cl.saving": "Saving…",
    "cl.saved": "Saved.",
    "cl.failed": "Could not save: {0}",
    "cl.noSecrets": "There is no field for a password or token: cluster accounts stay with SSH and the scheduler's own authentication.",
  },
});

export type ProfileRow = {
  name: string;
  partition: string;
  qos: string;
  description: string;
  cpus: number;
  memory_mb: number;
  gpus: number;
  walltime_s: number;
  nodes: number;
};
export type ClusterDoc = { name: string; job_name_prefix: string; profiles: ProfileRow[] };
export type ClusterView = { path: string; exists: boolean; config: ClusterDoc; error?: string; restart_required: boolean };

const int = (v: unknown, fallback: number) => (typeof v === "number" && Number.isFinite(v) ? Math.round(v) : fallback);
const str = (v: unknown) => (typeof v === "string" ? v : "");

export function parseClusterView(raw: unknown): ClusterView | null {
  const row = raw && typeof raw === "object" ? (raw as Record<string, unknown>) : null;
  const config = row && row.config && typeof row.config === "object" ? (row.config as Record<string, unknown>) : null;
  if (!row || !config || !Array.isArray(config.profiles)) return null;
  return {
    path: str(row.path),
    exists: row.exists === true,
    error: typeof row.error === "string" ? row.error : undefined,
    restart_required: row.restart_required === true,
    config: {
      name: str(config.name),
      job_name_prefix: str(config.job_name_prefix) || "openai4s",
      profiles: config.profiles
        .map((p) => (p && typeof p === "object" ? (p as Record<string, unknown>) : null))
        .filter((p): p is Record<string, unknown> => !!p)
        .map((p) => ({
          name: str(p.name),
          partition: str(p.partition),
          qos: str(p.qos),
          description: str(p.description),
          cpus: int(p.cpus, 1),
          memory_mb: int(p.memory_mb, 4096),
          gpus: int(p.gpus, 0),
          walltime_s: int(p.walltime_s, 3600),
          nodes: int(p.nodes, 1),
        })),
    },
  };
}

export function blankProfile(): ProfileRow {
  return { name: "", partition: "", qos: "", description: "", cpus: 1, memory_mb: 4096, gpus: 0, walltime_s: 3600, nodes: 1 };
}

/** Hours in the form, whole seconds in the file. */
export function hoursToSeconds(hours: string): number {
  const value = Number(hours);
  return Number.isFinite(value) && value > 0 ? Math.round(value * 3600) : 0;
}

function Field({
  label,
  value,
  type = "text",
  onInput,
}: {
  label: string;
  value: string | number;
  type?: "text" | "number";
  onInput: (value: string) => void;
}) {
  return (
    <label class="cl-field">
      <span>{label}</span>
      <input
        class="cust-input"
        {...(type === "number" ? { type, min: 0 } : { type })}
        value={String(value)}
        onInput={(e) => onInput((e.target as HTMLInputElement).value)}
      />
    </label>
  );
}

/**
 * G-83: cluster profiles as a form, written to `<data_dir>/cluster.toml` --
 * the file `openai4s cluster` reads -- through `GET`/`PUT /cluster/config`.
 * An operator's control; the server validates with the same reader.
 */
export function ClusterProfilesForm() {
  const alive = useAlive();
  const [view, setView] = useState<ClusterView | null>(null);
  const [doc, setDoc] = useState<ClusterDoc | null>(null);
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState<ActionNote>(null);

  useEffect(() => {
    void (async () => {
      try {
        const next = parseClusterView(await api("/cluster/config"));
        if (!alive() || !next) return;
        setView(next);
        setDoc(next.config);
      } catch {
        /* an older daemon, or not this user's: show nothing */
      }
    })();
  }, [alive]);

  if (!view || !doc) return null;

  const setProfile = (index: number, patch: Partial<ProfileRow>) =>
    setDoc({ ...doc, profiles: doc.profiles.map((p, i) => (i === index ? { ...p, ...patch } : p)) });

  const save = async () => {
    setBusy(true);
    setNote(null);
    try {
      const next = parseClusterView(await api("/cluster/config", { method: "PUT", body: JSON.stringify({ config: doc }) }));
      if (next) {
        setView(next);
        setDoc(next.config);
      }
      setNote({ text: clusterT("cl.saved") });
    } catch (e) {
      setNote({ text: clusterT("cl.failed", apiErrorText(e)), err: true });
    }
    setBusy(false);
  };

  return (
    <details class="cl-form" data-cluster-form="">
      <summary>{clusterT("cl.summary", doc.profiles.length)}</summary>
      <div class="ds">
        <span class="rt-line">{clusterT("cl.file", view.path)}</span>
        {view.error ? <span class="rt-line cl-warn">{clusterT("cl.broken", view.error)}</span> : null}
        {view.restart_required && !view.error ? <span class="rt-line cl-warn">{clusterT("cl.restart")}</span> : null}
        <span class="rt-line">{clusterT("cl.noSecrets")}</span>
      </div>
      <div class="cl-grid">
        <Field label={clusterT("cl.clusterName")} value={doc.name} onInput={(v) => setDoc({ ...doc, name: v })} />
        <Field label={clusterT("cl.prefix")} value={doc.job_name_prefix} onInput={(v) => setDoc({ ...doc, job_name_prefix: v })} />
      </div>
      {doc.profiles.map((p, i) => (
        <fieldset class="cl-profile" key={i} data-profile-index={i}>
          <div class="cl-grid">
            <Field label={clusterT("cl.profile")} value={p.name} onInput={(v) => setProfile(i, { name: v.trim().toLowerCase() })} />
            <Field label={clusterT("cl.partition")} value={p.partition} onInput={(v) => setProfile(i, { partition: v })} />
            <Field label={clusterT("cl.qos")} value={p.qos} onInput={(v) => setProfile(i, { qos: v })} />
            <Field label={clusterT("cl.cpus")} type="number" value={p.cpus} onInput={(v) => setProfile(i, { cpus: Math.round(Number(v) || 0) })} />
            <Field label={clusterT("cl.memory")} type="number" value={p.memory_mb} onInput={(v) => setProfile(i, { memory_mb: Math.round(Number(v) || 0) })} />
            <Field label={clusterT("cl.gpus")} type="number" value={p.gpus} onInput={(v) => setProfile(i, { gpus: Math.round(Number(v) || 0) })} />
            <Field label={clusterT("cl.walltime")} type="number" value={p.walltime_s / 3600} onInput={(v) => setProfile(i, { walltime_s: hoursToSeconds(v) })} />
            <Field label={clusterT("cl.nodes")} type="number" value={p.nodes} onInput={(v) => setProfile(i, { nodes: Math.round(Number(v) || 0) })} />
          </div>
          <Field label={clusterT("cl.description")} value={p.description} onInput={(v) => setProfile(i, { description: v })} />
          <button
            type="button"
            class="outline-btn small danger"
            data-action="remove-profile"
            onClick={() => setDoc({ ...doc, profiles: doc.profiles.filter((_, j) => j !== i) })}
          >
            {clusterT("cl.remove")}
          </button>
        </fieldset>
      ))}
      <div class="cl-actions">
        <button type="button" class="outline-btn small" data-action="add-profile" onClick={() => setDoc({ ...doc, profiles: [...doc.profiles, blankProfile()] })}>
          {clusterT("cl.add")}
        </button>
        <button type="button" class="solid-btn small" data-action="save-cluster" disabled={busy} onClick={() => void save()}>
          {busy ? clusterT("cl.saving") : clusterT("cl.save")}
        </button>
      </div>
      <ActionStatus note={note} />
    </details>
  );
}
