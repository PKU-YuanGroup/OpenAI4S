import { useEffect, useState } from "preact/hooks";
import { copyLookup } from "../../i18n/copy";
import { api, apiErrorText } from "../../features/customize/api";
import { useAlive } from "./use-timer-lease";
import { ActionStatus, type ActionNote } from "./ui";
import "./credentials.css";

/** Feature-local: the generated `i18n/en.ts` / `zh.ts` are byte-checked extracts. */
export const credT = copyLookup({
  zh: {
    "cred.NVIDIA_API_KEY": "NVIDIA API 密钥（nvapi-…，托管 NIM）",
    "cred.NGC_API_KEY": "NGC API 密钥（本机 NIM 容器）",
    "cred.MODAL_TOKEN_ID": "Modal 令牌 ID（ak-…）",
    "cred.MODAL_TOKEN_SECRET": "Modal 令牌密钥（as-…）",
    "cred.saved": "已保存",
    "cred.env": "已在守护进程的环境变量中设置（优先于这里保存的值）",
    "cred.unset": "未设置",
    "cred.placeholder": "粘贴密钥",
    "cred.save": "保存",
    "cred.saving": "正在保存…",
    "cred.clear": "清除",
    "cred.savedNote": "已保存到凭据存储；之后不会再显示。",
    "cred.clearedNote": "已清除。",
    "cred.test": "测试连接",
    "cred.testing": "正在测试…",
    "cred.test.ok": "连接成功（HTTP {0}）。",
    "cred.test.key_refused": "服务拒绝了这个密钥（HTTP {0}）。",
    "cred.test.not_configured": "还没有设置 {0}。",
    "cred.test.unreachable": "连不上服务：{0}",
    "cred.test.egress_blocked": "网络设置不允许访问这个服务：{0}",
    "cred.test.http_error": "服务返回了 HTTP {0}。",
    "cred.test.no_test": "这个提供方没有连接测试。",
    "cred.failed": "操作失败：{0}",
  },
  en: {
    "cred.NVIDIA_API_KEY": "NVIDIA API key (nvapi-…, hosted NIM)",
    "cred.NGC_API_KEY": "NGC API key (NIM containers on this machine)",
    "cred.MODAL_TOKEN_ID": "Modal token ID (ak-…)",
    "cred.MODAL_TOKEN_SECRET": "Modal token secret (as-…)",
    "cred.saved": "Saved",
    "cred.env": "Set in the daemon's environment (wins over a value saved here)",
    "cred.unset": "Not set",
    "cred.placeholder": "Paste the key",
    "cred.save": "Save",
    "cred.saving": "Saving…",
    "cred.clear": "Clear",
    "cred.savedNote": "Saved to the credential store; it is not shown again.",
    "cred.clearedNote": "Cleared.",
    "cred.test": "Test connection",
    "cred.testing": "Testing…",
    "cred.test.ok": "Connected (HTTP {0}).",
    "cred.test.key_refused": "The service refused this key (HTTP {0}).",
    "cred.test.not_configured": "{0} is not set yet.",
    "cred.test.unreachable": "Could not reach the service: {0}",
    "cred.test.egress_blocked": "Settings → Network does not allow this service: {0}",
    "cred.test.http_error": "The service answered HTTP {0}.",
    "cred.test.no_test": "This provider has no connection test.",
    "cred.failed": "Could not do that: {0}",
  },
});

export type SecretRow = { name: string; configured: boolean; source: "environment" | "saved" | null };
export type CredentialView = { provider: string; secrets: SecretRow[]; test_available: boolean };

export function parseCredentials(raw: unknown): CredentialView | null {
  const row = raw && typeof raw === "object" ? (raw as Record<string, unknown>) : null;
  if (!row || !Array.isArray(row.secrets)) return null;
  return {
    provider: String(row.provider || ""),
    test_available: row.test_available === true,
    secrets: row.secrets
      .map((s) => (s && typeof s === "object" ? (s as Record<string, unknown>) : null))
      .filter((s): s is Record<string, unknown> => !!s && typeof s.name === "string")
      .map((s) => ({
        name: String(s.name),
        configured: s.configured === true,
        source: s.source === "environment" || s.source === "saved" ? s.source : null,
      })),
  };
}

/** The test's answer in words; never anything but the code, status and detail. */
export function testOutcome(raw: Record<string, unknown>): ActionNote {
  const code = String(raw.code || "");
  const status = raw.status != null ? String(raw.status) : "";
  const detail = typeof raw.detail === "string" ? raw.detail : String(raw.secret || "");
  const key = "cred.test." + (code || "http_error");
  const text = credT(key, code === "not_configured" ? detail : status || detail);
  return { text: text === key ? credT("cred.failed", code) : text, err: raw.ok !== true };
}

function sourceText(row: SecretRow): string {
  if (row.source === "environment") return credT("cred.env");
  if (row.source === "saved") return credT("cred.saved");
  return credT("cred.unset");
}

export function SecretField({
  row,
  busy,
  onSave,
}: {
  row: SecretRow;
  busy: boolean;
  onSave: (name: string, value: string) => void;
}) {
  const [value, setValue] = useState("");
  const id = "cred-" + row.name;
  return (
    <div class="cred-field" data-secret={row.name}>
      <label for={id} class="cred-label">
        {credT("cred." + row.name) === "cred." + row.name ? row.name : credT("cred." + row.name)}
        <span class={"cred-state " + (row.configured ? "set" : "unset")}>{sourceText(row)}</span>
      </label>
      <div class="job-submit">
        <input
          id={id}
          class="cust-input"
          type="password"
          autocomplete="off"
          spellcheck={false}
          placeholder={credT("cred.placeholder")}
          value={value}
          onInput={(e) => setValue((e.target as HTMLInputElement).value)}
        />
        <button
          type="button"
          class="solid-btn small"
          data-action="save-secret"
          disabled={busy || !value.trim()}
          onClick={() => {
            onSave(row.name, value);
            setValue("");
          }}
        >
          {credT("cred.save")}
        </button>
        {row.source === "saved" ? (
          <button type="button" class="outline-btn small" data-action="clear-secret" disabled={busy} onClick={() => onSave(row.name, "")}>
            {credT("cred.clear")}
          </button>
        ) : null}
      </div>
    </div>
  );
}

/**
 * G-82: a BYOC provider's declared secrets, saved through the credentials
 * broker from Settings → Compute, and a connection test. A saved value is
 * never shown again: the daemon answers only whether each one is set and
 * where from.
 */
export function ProviderCredentials({ provider }: { provider: string }) {
  const alive = useAlive();
  const [view, setView] = useState<CredentialView | null>(null);
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState<ActionNote>(null);

  useEffect(() => {
    void (async () => {
      try {
        const next = parseCredentials(await api(`/compute/providers/${provider}/credentials`));
        if (alive()) setView(next);
      } catch {
        /* an older daemon, or not this user's to manage: show nothing */
      }
    })();
  }, [alive, provider]);

  if (!view) return null;

  const save = async (name: string, value: string) => {
    setBusy(true);
    setNote(null);
    try {
      const next = parseCredentials(
        await api(`/compute/providers/${provider}/credentials`, {
          method: "PUT",
          body: JSON.stringify({ name, value }),
        }),
      );
      if (next) setView(next);
      setNote({ text: credT(value ? "cred.savedNote" : "cred.clearedNote") });
    } catch (e) {
      setNote({ text: credT("cred.failed", apiErrorText(e)), err: true });
    }
    setBusy(false);
  };

  const test = async () => {
    setBusy(true);
    setNote(null);
    try {
      setNote(testOutcome(await api(`/compute/providers/${provider}/test`, { method: "POST" })));
    } catch (e) {
      setNote({ text: credT("cred.failed", apiErrorText(e)), err: true });
    }
    setBusy(false);
  };

  return (
    <div class="cred-box" data-provider={provider}>
      {view.secrets.map((row) => (
        <SecretField key={row.name} row={row} busy={busy} onSave={(n, v) => void save(n, v)} />
      ))}
      {view.test_available ? (
        <button type="button" class="outline-btn small" data-action="test-provider" disabled={busy} onClick={() => void test()}>
          {busy ? credT("cred.testing") : credT("cred.test")}
        </button>
      ) : null}
      <ActionStatus note={note} />
    </div>
  );
}
