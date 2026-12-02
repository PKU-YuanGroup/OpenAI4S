import { useState } from "preact/hooks";
import { copyLookup } from "../../i18n/copy";
import { api, apiErrorText } from "../../features/customize/api";
import { formatBytes } from "../../features/compute/monitor";
import { useTabRead } from "./hooks";
import { LearnMore } from "./NetworkSettings";
import { CloudStorageSettings } from "./CloudStorageSettings";
import { ActionStatus, CustRow, Hdr, type ActionNote } from "./ui";
import "./storage.css";

/** Feature-local: the generated `i18n/en.ts` / `zh.ts` are byte-checked extracts. */
export const storageT = copyLookup({
  zh: {
    "storage.title": "存储",
    "storage.sub": "OpenAI4S 把数据放在哪里，以及空间都用在了什么上。",
    "storage.folder": "数据目录",
    "storage.move":
      "要换位置：先停止 OpenAI4S，把整个目录移到新位置，再用 OPENAI4S_DATA_DIR=<新路径> 启动（或 openai4s --data-dir <新路径> serve）。这里不能直接修改，因为正在运行的会话、内核和数据库都在用这个目录。",
    "storage.total": "共 {0}",
    "storage.scannedAt": "统计于 {0}",
    "storage.scan": "重新统计",
    "storage.scanning": "正在统计…",
    "storage.truncated": "目录太大，没有在限定时间内统计完；下面的数字偏小。",
    "storage.files": "{0} 个文件",
    // H-56: "产物 0 B" sat above the row that held every artifact.
    "storage.cat.artifacts": "上传与导入",
    "storage.cat.artifacts.ds":
      "你上传的文件、导入的会话包，以及 save_artifact 保存的副本。会话产生的产物计在「产物版本」里。",
    "storage.cat.versions": "产物版本",
    "storage.cat.versions.ds": "每个产物的全部版本（最新版本也在内），以及检查点用的工作区快照。",
    "storage.cat.workspaces": "工作区",
    "storage.cat.workspaces.ds": "会话、集群、连接器和后台作业的工作目录。",
    "storage.cat.environments": "运行环境",
    "storage.cat.environments.ds": "托管的 Python/R 环境、micromamba 及其工具。",
    "storage.cat.cache": "缓存",
    "storage.cat.cache.ds": "需要时会重新生成的缓存（例如内核的字体列表）。",
    "storage.cat.logs": "日志",
    "storage.cat.logs.ds": "守护进程和编排的日志。",
    "storage.cat.history": "对话存档",
    "storage.cat.history.ds": "压缩归档的旧对话片段和过长的工具输出。",
    "storage.cat.database": "数据库",
    "storage.cat.database.ds": "openai4s.db 及其日志文件。",
    "storage.cat.other": "其他",
    "storage.cat.other.ds": "数据目录顶层的其他文件。",
    "storage.clear": "清除缓存",
    "storage.clearAsk": "清除缓存（{0}）？需要时会重新生成；其他数据不受影响。",
    "storage.clearYes": "清除",
    "storage.clearNo": "取消",
    "storage.clearing": "正在清除…",
    "storage.cleared": "已释放 {0}。",
    "storage.clearFailed": "无法清除缓存：{0}",
  },
  en: {
    "storage.title": "Storage",
    "storage.sub": "Where OpenAI4S keeps its data, and what takes the space.",
    "storage.folder": "Data folder",
    "storage.move":
      "To move it, stop OpenAI4S, move the whole folder, and start it again with OPENAI4S_DATA_DIR=<new path> (or openai4s --data-dir <new path> serve). It cannot be changed here: the running sessions, kernels and database all use this folder.",
    "storage.total": "{0} in total",
    "storage.scannedAt": "measured at {0}",
    "storage.scan": "Measure again",
    "storage.scanning": "Measuring…",
    "storage.truncated": "The folder is too large to measure in the time allowed; the figures below are low.",
    "storage.files": "{0} files",
    // H-56: "Artifacts 0 B" sat above the row that held every artifact.
    "storage.cat.artifacts": "Uploads and imports",
    "storage.cat.artifacts.ds":
      "Files you uploaded, imported session packages, and the copies save_artifact keeps. The artifacts sessions produce are counted under Artifact versions.",
    "storage.cat.versions": "Artifact versions",
    "storage.cat.versions.ds":
      "Every version of each artifact, the latest included, and the workspace snapshots that checkpoints use.",
    "storage.cat.workspaces": "Workspaces",
    "storage.cat.workspaces.ds": "Working folders of sessions, clusters, connectors and background jobs.",
    "storage.cat.environments": "Environments",
    "storage.cat.environments.ds": "Managed Python/R environments, micromamba and its tools.",
    "storage.cat.cache": "Cache",
    "storage.cat.cache.ds": "Caches that are rebuilt when needed (such as the kernels' font list).",
    "storage.cat.logs": "Logs",
    "storage.cat.logs.ds": "The daemon's and orchestration logs.",
    "storage.cat.history": "Conversation archive",
    "storage.cat.history.ds": "Archived older conversation slices and long tool output.",
    "storage.cat.database": "Database",
    "storage.cat.database.ds": "openai4s.db and its journal files.",
    "storage.cat.other": "Other",
    "storage.cat.other.ds": "Other files at the top of the data folder.",
    "storage.clear": "Clear cache",
    "storage.clearAsk": "Clear the cache ({0})? It is rebuilt when needed; nothing else changes.",
    "storage.clearYes": "Clear",
    "storage.clearNo": "Cancel",
    "storage.clearing": "Clearing…",
    "storage.cleared": "Freed {0}.",
    "storage.clearFailed": "Could not clear the cache: {0}",
  },
});

export type StorageCategory = { id: string; bytes: number; files: number; clearable: boolean };
export type StorageUsage = {
  data_dir: string;
  total_bytes: number;
  categories: StorageCategory[];
  truncated: boolean;
  scanned_at: number;
};

/** The route's answer, read defensively; `null` when it is not one. */
export function parseUsage(raw: unknown): StorageUsage | null {
  const row = raw && typeof raw === "object" ? (raw as Record<string, unknown>) : null;
  if (!row || typeof row.data_dir !== "string" || !Array.isArray(row.categories)) return null;
  const num = (v: unknown) => (typeof v === "number" && Number.isFinite(v) ? v : 0);
  return {
    data_dir: row.data_dir,
    total_bytes: num(row.total_bytes),
    truncated: row.truncated === true,
    scanned_at: num(row.scanned_at),
    categories: row.categories
      .map((c) => (c && typeof c === "object" ? (c as Record<string, unknown>) : null))
      .filter((c): c is Record<string, unknown> => !!c && typeof c.id === "string")
      .map((c) => ({ id: String(c.id), bytes: num(c.bytes), files: num(c.files), clearable: c.clearable === true })),
  };
}

const pad2 = (n: number) => String(n).padStart(2, "0");
const clock = (at: number) => {
  const d = new Date(at);
  return `${pad2(d.getHours())}:${pad2(d.getMinutes())}`;
};

export function UsageRow({
  row,
  total,
  onClear,
}: {
  row: StorageCategory;
  total: number;
  onClear?: () => void;
}) {
  const share = total > 0 ? Math.max(row.bytes > 0 ? 1 : 0, Math.round((row.bytes / total) * 100)) : 0;
  return (
    <CustRow
      class="storage-row"
      name={storageT("storage.cat." + row.id)}
      desc={
        <>
          <span class="rt-line">{storageT("storage.cat." + row.id + ".ds")}</span>
          <span class="storage-bar" aria-hidden="true">
            <span class="storage-bar-fill" style={{ width: share + "%" }} />
          </span>
        </>
      }
    >
      <div class="storage-size" data-category={row.id}>
        <span class="storage-bytes">{formatBytes(row.bytes)}</span>
        <span class="storage-files">{storageT("storage.files", row.files)}</span>
        {row.clearable && onClear && row.bytes > 0 ? (
          <button type="button" class="outline-btn small" data-action="clear-cache" onClick={onClear}>
            {storageT("storage.clear")}
          </button>
        ) : null}
      </div>
    </CustRow>
  );
}

export function StorageTab() {
  const [usage, setUsage] = useState<StorageUsage | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState<"" | "scan" | "clear">("");
  const [asking, setAsking] = useState(false);
  const [note, setNote] = useState<ActionNote>(null);

  useTabRead(
    "storage",
    async (current) => {
      const raw = await api("/storage/usage");
      if (current()) setUsage(parseUsage(raw));
    },
    setErr,
  );

  if (err) return <div>{err}</div>;
  if (!usage) return <Hdr title={storageT("storage.title")} sub={storageT("storage.sub")} />;

  const rescan = async () => {
    setBusy("scan");
    try {
      setUsage(parseUsage(await api("/storage/usage?refresh=1")) || usage);
    } catch (e) {
      setNote({ text: apiErrorText(e), err: true });
    }
    setBusy("");
  };

  const clear = async () => {
    setBusy("clear");
    setNote(null);
    try {
      const result = await api("/storage/cache/clear", { method: "POST" });
      const next = parseUsage(result.usage);
      if (next) setUsage(next);
      setNote({ text: storageT("storage.cleared", formatBytes(Number(result.freed_bytes) || 0)) });
    } catch (e) {
      setNote({ text: storageT("storage.clearFailed", apiErrorText(e)), err: true });
    }
    setAsking(false);
    setBusy("");
  };

  const cache = usage.categories.find((c) => c.clearable);
  return (
    <div class="storage-tab">
      <Hdr title={storageT("storage.title")} sub={storageT("storage.sub")} />
      <CustRow name={storageT("storage.folder")} desc={<code class="storage-path">{usage.data_dir}</code>} />
      <LearnMore>{storageT("storage.move")}</LearnMore>
      <div class="storage-total" role="status">
        <span>
          {storageT("storage.total", formatBytes(usage.total_bytes))}
          {usage.scanned_at ? " · " + storageT("storage.scannedAt", clock(usage.scanned_at)) : ""}
        </span>
        <button type="button" class="outline-btn small" data-action="rescan-storage" disabled={!!busy} onClick={() => void rescan()}>
          {busy === "scan" ? storageT("storage.scanning") : storageT("storage.scan")}
        </button>
      </div>
      {usage.truncated ? <div class="storage-note">{storageT("storage.truncated")}</div> : null}
      {usage.categories.map((row) => (
        <UsageRow key={row.id} row={row} total={usage.total_bytes} onClear={row.clearable ? () => setAsking(true) : undefined} />
      ))}
      {asking && cache ? (
        <div class="storage-confirm" role="group" aria-label={storageT("storage.clear")}>
          <span>{storageT("storage.clearAsk", formatBytes(cache.bytes))}</span>
          <button type="button" class="solid-btn small" data-action="confirm-clear-cache" disabled={!!busy} onClick={() => void clear()}>
            {busy === "clear" ? storageT("storage.clearing") : storageT("storage.clearYes")}
          </button>
          <button type="button" class="outline-btn small" disabled={!!busy} onClick={() => setAsking(false)}>
            {storageT("storage.clearNo")}
          </button>
        </div>
      ) : null}
      <ActionStatus note={note} />
      {/* G-84: the bucket an artifact export goes to. */}
      <CloudStorageSettings />
    </div>
  );
}
