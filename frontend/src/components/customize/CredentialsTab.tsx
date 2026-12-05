import { useState } from "preact/hooks";
import { apiErrorText } from "../../features/customize/api";
import { openCust } from "../../features/customize/actions";
import { settingsReadOnly } from "../../features/customize/roles";
import { custTabLabel, isCustTab } from "../../features/customize/tabs";
import { credT } from "../../features/credentials/copy";
import {
  addCustomCredential,
  groupCredentials,
  readCredentials,
  removeCredential,
  saveCredential,
  PROXY_ID,
  type CredentialList,
  type CredentialRow,
} from "../../features/credentials/credentials";
import { useTabRead } from "./hooks";
import { ActionStatus, Hdr, type ActionNote } from "./ui";
import "./credentials-page.css";

function status(row: CredentialRow): string {
  if (!row.configured) return credT("cred.unset");
  return row.source === "environment" ? credT("cred.setEnv") : credT("cred.set");
}

/** A credential this page saves: a write-only field, Save, and Remove once set. */
function OwnRow({
  row,
  onChange,
}: {
  row: CredentialRow;
  onChange: (next: CredentialList | null, note: ActionNote) => void;
}) {
  const [value, setValue] = useState("");
  const [busy, setBusy] = useState(false);
  const id = "cred-" + row.id;
  // G-95: the proxy prefix is an address the user may read back.
  const proxy = row.id === PROXY_ID;
  const run = async (action: () => Promise<CredentialList>, done: string) => {
    setBusy(true);
    try {
      const next = await action();
      setValue("");
      onChange(next, { text: done });
    } catch (e) {
      onChange(null, { text: apiErrorText(e), err: true });
    }
    setBusy(false);
  };
  return (
    <div class="cred-own">
      <input
        id={id}
        class="cust-input"
        {...(proxy ? { type: "url" } : { type: "password" })}
        autocomplete="off"
        spellcheck={false}
        value={value}
        aria-label={row.label}
        placeholder={
          proxy
            ? credT("cred.proxyPlaceholder")
            : row.configured
              ? credT("cred.placeholderReplace")
              : credT("cred.placeholder")
        }
        onInput={(e) => setValue((e.currentTarget as HTMLInputElement).value)}
      />
      <button
        type="button"
        class="solid-btn small"
        disabled={busy || !value.trim()}
        data-cred-save={row.id}
        onClick={() => void run(() => saveCredential(row.id, value), credT("cred.saved"))}
      >
        {credT("cred.save")}
      </button>
      {row.configured ? (
        <button
          type="button"
          class="outline-btn small"
          disabled={busy}
          data-cred-remove={row.id}
          onClick={() => void run(() => removeCredential(row.id), credT("cred.removed"))}
        >
          {credT("cred.remove")}
        </button>
      ) : null}
    </div>
  );
}

export function CredentialRows({
  list,
  onChange,
}: {
  list: CredentialList;
  onChange: (next: CredentialList | null, note: ActionNote) => void;
}) {
  return (
    <>
      {groupCredentials(list.credentials).map(({ group, rows }) => (
        <section class="cred-group" key={group} aria-labelledby={"cred-group-" + group}>
          <h3 id={"cred-group-" + group} class="cred-h">
            {credT("cred.group." + group)}
          </h3>
          {rows.map((row) => (
            <div class="cred-row" key={row.id} data-credential={row.id}>
              <div class="cred-info">
                <div class="cred-name">
                  {row.label}
                  {row.detail ? <span class="cred-detail"> · {row.detail}</span> : null}
                </div>
                <div class={"cred-state" + (row.configured ? " set" : "")}>{status(row)}</div>
                {row.managed_on === "credentials" ? (
                  <div class="cred-note">
                    {row.id === PROXY_ID
                      ? credT("cred.proxyNote") + (row.display ? " " + row.display : "")
                      : row.sent_to
                        ? credT("cred.sentTo", row.sent_to)
                        : credT("cred.storedOnly")}
                  </div>
                ) : null}
              </div>
              {row.managed_on === "credentials" ? (
                <OwnRow row={row} onChange={onChange} />
              ) : isCustTab(row.managed_on) ? (
                <button
                  type="button"
                  class="outline-btn small"
                  data-cred-manage={row.managed_on}
                  onClick={() => openCust(row.managed_on)}
                >
                  {credT("cred.manage", custTabLabel(row.managed_on))}
                </button>
              ) : null}
            </div>
          ))}
        </section>
      ))}
    </>
  );
}

/**
 * G-94: Settings -> Credentials. Every credential the installation holds,
 * grouped, with where it is managed; the ones that had no page (a GitHub
 * token, scholarly API keys, custom entries) are saved here. No value is
 * ever shown after it is saved.
 */
export function CredentialsTab() {
  const [list, setList] = useState<CredentialList | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [note, setNote] = useState<ActionNote>(null);
  const [name, setName] = useState("");
  const [value, setValue] = useState("");

  useTabRead(
    "credentials",
    async (current) => {
      const next = await readCredentials();
      if (current()) setList(next);
    },
    setErr,
  );

  const changed = (next: CredentialList | null, message: ActionNote) => {
    if (next) setList(next);
    setNote(message);
  };

  const add = async () => {
    try {
      changed(await addCustomCredential(name, value), { text: credT("cred.saved") });
      setName("");
      setValue("");
    } catch (e) {
      setNote({ text: apiErrorText(e), err: true });
    }
  };

  return (
    <div class="cred-tab">
      <Hdr title={credT("cred.title")} sub={credT("cred.sub")} />
      {err ? <div class="cred-note">{err}</div> : null}
      {list ? (
        <>
          {list.backend ? <div class="cred-note">{credT("cred.backend", list.backend)}</div> : null}
          <CredentialRows list={list} onChange={changed} />
          <section class="cred-group" aria-labelledby="cred-add-title">
            <h3 id="cred-add-title" class="cred-h">
              {credT("cred.addCustom")}
            </h3>
            <div class="cred-own">
              <input
                class="cust-input"
                value={name}
                autocomplete="off"
                aria-label={credT("cred.customName")}
                placeholder={credT("cred.customName")}
                onInput={(e) => setName((e.currentTarget as HTMLInputElement).value.toUpperCase())}
              />
              <input
                class="cust-input"
                type="password"
                autocomplete="off"
                value={value}
                aria-label={credT("cred.placeholder")}
                placeholder={credT("cred.placeholder")}
                onInput={(e) => setValue((e.currentTarget as HTMLInputElement).value)}
              />
              <button
                type="button"
                class="solid-btn small"
                disabled={!name.trim() || !value.trim()}
                onClick={() => void add()}
              >
                {credT("cred.add")}
              </button>
            </div>
          </section>
        </>
      ) : null}
      <ActionStatus note={note} />
    </div>
  );
}

/**
 * One line other Settings pages show, pointing at the Credentials page. Not
 * for a team member: the page is an operator's.
 */
export function CredentialsLink() {
  if (settingsReadOnly()) return null;
  return (
    <div class="cred-link" data-credentials-link="">
      <span>{credT("cred.link")}</span>{" "}
      <button type="button" class="outline-btn small" onClick={() => openCust("credentials")}>
        {credT("cred.linkOpen")}
      </button>
    </div>
  );
}
