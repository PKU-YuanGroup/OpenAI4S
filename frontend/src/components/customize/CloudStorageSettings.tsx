import { useEffect, useState } from "preact/hooks";
import { copyLookup } from "../../i18n/copy";
import { api, apiErrorText } from "../../features/customize/api";
import { isTeamMember } from "../../features/chrome/team-identity";
import { useAlive } from "./use-timer-lease";
import { ActionStatus, Hdr, type ActionNote } from "./ui";

export const cloudSetT = copyLookup({
  zh: {
    "cs.title": "云存储（S3 兼容）",
    "cs.sub": "产物菜单里的「导出到云存储」会把当前版本上传到这里设置的存储桶。",
    "cs.endpoint": "服务地址",
    "cs.region": "区域",
    "cs.bucket": "存储桶",
    "cs.prefix": "路径前缀（可选）",
    "cs.pathStyle": "使用路径式地址（MinIO、Ceph 等需要）",
    "cs.accessKey": "Access key ID",
    "cs.secretKey": "Secret access key",
    "cs.keySet": "已保存；留空则保持不变",
    "cs.save": "保存",
    "cs.saved": "已保存。密钥保存在凭据存储里，不会再显示。",
    "cs.failed": "无法保存：{0}",
    "cs.ready": "已设置，可以导出。",
    "cs.notReady": "还没有设置完整：需要服务地址、区域、存储桶和两个密钥。",
    "cs.where": "对象名为 <前缀>/<产物 ID>/<版本 ID>/<文件名>，不会覆盖其他版本。",
  },
  en: {
    "cs.title": "Cloud storage (S3-compatible)",
    "cs.sub": "“Export to cloud storage” in an artifact's menu uploads the version shown to the bucket set here.",
    "cs.endpoint": "Endpoint",
    "cs.region": "Region",
    "cs.bucket": "Bucket",
    "cs.prefix": "Key prefix (optional)",
    "cs.pathStyle": "Path-style addressing (MinIO, Ceph and similar need it)",
    "cs.accessKey": "Access key ID",
    "cs.secretKey": "Secret access key",
    "cs.keySet": "Saved; leave empty to keep it",
    "cs.save": "Save",
    "cs.saved": "Saved. The keys are kept in the credential store and are not shown again.",
    "cs.failed": "Could not save: {0}",
    "cs.ready": "Set up; exports can run.",
    "cs.notReady": "Not complete yet: an endpoint, region, bucket and both keys are needed.",
    "cs.where": "Objects are named <prefix>/<artifact id>/<version id>/<file name>, so one never overwrites another version.",
  },
});

export type CloudSettings = {
  endpoint: string;
  region: string;
  bucket: string;
  prefix: string;
  path_style: boolean;
  has_access_key: boolean;
  has_secret_key: boolean;
  configured: boolean;
};

export function parseCloudSettings(raw: unknown): CloudSettings | null {
  const row = raw && typeof raw === "object" ? (raw as Record<string, unknown>) : null;
  if (!row || typeof row.endpoint !== "string") return null;
  const str = (v: unknown) => (typeof v === "string" ? v : "");
  return {
    endpoint: str(row.endpoint),
    region: str(row.region),
    bucket: str(row.bucket),
    prefix: str(row.prefix),
    path_style: row.path_style !== false,
    has_access_key: row.has_access_key === true,
    has_secret_key: row.has_secret_key === true,
    configured: row.configured === true,
  };
}

/** What a Save sends: the fields, and a key only when one was typed. */
export function saveBody(form: CloudSettings, accessKey: string, secretKey: string): Record<string, unknown> {
  const body: Record<string, unknown> = {
    endpoint: form.endpoint.trim(),
    region: form.region.trim(),
    bucket: form.bucket.trim(),
    prefix: form.prefix.trim(),
    path_style: form.path_style,
  };
  if (accessKey.trim()) body.access_key_id = accessKey.trim();
  if (secretKey.trim()) body.secret_access_key = secretKey.trim();
  return body;
}

/** G-84: the bucket an artifact export goes to, on Settings → Storage. */
export function CloudStorageSettings() {
  const alive = useAlive();
  const [form, setForm] = useState<CloudSettings | null>(null);
  const [accessKey, setAccessKey] = useState("");
  const [secretKey, setSecretKey] = useState("");
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState<ActionNote>(null);

  useEffect(() => {
    void (async () => {
      try {
        const next = parseCloudSettings(await api("/object-storage/settings"));
        if (alive()) setForm(next);
      } catch {
        /* an older daemon: show nothing */
      }
    })();
  }, [alive]);

  if (!form) return null;
  const readOnly = isTeamMember();
  const field = (key: "endpoint" | "region" | "bucket" | "prefix", label: string, placeholder: string) => (
    <label class="cs-field">
      <span>{label}</span>
      <input
        class="cust-input"
        value={form[key]}
        placeholder={placeholder}
        disabled={readOnly}
        onInput={(e) => setForm({ ...form, [key]: (e.target as HTMLInputElement).value })}
      />
    </label>
  );
  const secret = (label: string, value: string, set: (v: string) => void, saved: boolean) => (
    <label class="cs-field">
      <span>{label}</span>
      <input
        class="cust-input"
        type="password"
        autocomplete="off"
        value={value}
        placeholder={saved ? cloudSetT("cs.keySet") : ""}
        disabled={readOnly}
        onInput={(e) => set((e.target as HTMLInputElement).value)}
      />
    </label>
  );

  const save = async () => {
    setBusy(true);
    setNote(null);
    try {
      const next = parseCloudSettings(
        await api("/object-storage/settings", { method: "PUT", body: JSON.stringify(saveBody(form, accessKey, secretKey)) }),
      );
      if (next) setForm(next);
      setAccessKey("");
      setSecretKey("");
      setNote({ text: cloudSetT("cs.saved") });
    } catch (e) {
      setNote({ text: cloudSetT("cs.failed", apiErrorText(e)), err: true });
    }
    setBusy(false);
  };

  return (
    <div class="cs-box" data-cloud-storage="">
      <Hdr title={cloudSetT("cs.title")} sub={cloudSetT("cs.sub")} />
      <div class={"cs-state " + (form.configured ? "ok" : "")}>
        {cloudSetT(form.configured ? "cs.ready" : "cs.notReady")}
      </div>
      <div class="cs-grid">
        {field("endpoint", cloudSetT("cs.endpoint"), "https://s3.us-east-1.amazonaws.com")}
        {field("region", cloudSetT("cs.region"), "us-east-1")}
        {field("bucket", cloudSetT("cs.bucket"), "my-results")}
        {field("prefix", cloudSetT("cs.prefix"), "openai4s/exports")}
        {secret(cloudSetT("cs.accessKey"), accessKey, setAccessKey, form.has_access_key)}
        {secret(cloudSetT("cs.secretKey"), secretKey, setSecretKey, form.has_secret_key)}
      </div>
      <label class="cs-check">
        <input
          type="checkbox"
          checked={form.path_style}
          disabled={readOnly}
          onChange={(e) => setForm({ ...form, path_style: (e.target as HTMLInputElement).checked })}
        />
        <span>{cloudSetT("cs.pathStyle")}</span>
      </label>
      <div class="cs-note">{cloudSetT("cs.where")}</div>
      {readOnly ? null : (
        <button type="button" class="solid-btn small" data-action="save-cloud-storage" disabled={busy} onClick={() => void save()}>
          {cloudSetT("cs.save")}
        </button>
      )}
      <ActionStatus note={note} />
    </div>
  );
}
