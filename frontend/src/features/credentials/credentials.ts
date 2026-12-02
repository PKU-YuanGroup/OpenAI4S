/**
 * G-94: Settings -> Credentials (`GET /credentials`). One list of every
 * credential the installation holds -- name, purpose, set or not and from
 * where, and the tab that manages it. The page saves only its own entries
 * (`PUT` / `DELETE /credentials/{id}`, `POST /credentials/custom`); a value
 * goes out once and never comes back.
 */

import { api } from "../customize/api";

export type CredentialRow = {
  id: string;
  group: string;
  label: string;
  detail: string;
  configured: boolean;
  source: "saved" | "environment" | "none";
  managed_on: string;
  /** The one API host a saved-here key is sent to; "" when none. */
  sent_to: string;
  /** G-95: shown for the library proxy prefix, which is an address, not a secret. */
  display: string;
};

export type CredentialList = { credentials: CredentialRow[]; backend: string };

/** G-95: the library proxy prefix's id; the only row with a value shown. */
export const PROXY_ID = "literature_proxy";

/** Display order of the groups. */
export const CREDENTIAL_GROUPS = [
  "models",
  "search",
  "connectors",
  "compute",
  "storage",
  "experimental",
  "code",
  "scholarly",
  "literature",
  "custom",
] as const;

function text(value: unknown): string {
  return typeof value === "string" ? value : "";
}

export function sanitizeCredentials(raw: unknown): CredentialList {
  const row = raw && typeof raw === "object" ? (raw as Record<string, unknown>) : {};
  const list = Array.isArray(row.credentials) ? row.credentials : [];
  const credentials = list
    .filter((item): item is Record<string, unknown> => !!item && typeof item === "object")
    .map((item) => ({
      id: text(item.id),
      group: text(item.group),
      label: text(item.label),
      detail: text(item.detail),
      configured: item.configured === true,
      source: (["saved", "environment"].includes(text(item.source)) ? text(item.source) : "none") as CredentialRow["source"],
      managed_on: text(item.managed_on),
      sent_to: text(item.sent_to),
      display: item.id === PROXY_ID ? text(item.display) : "",
    }))
    .filter((item) => item.id && item.label);
  return { credentials, backend: text(row.backend) };
}

/** Rows grouped in display order; a group with no rows is left out. */
export function groupCredentials(rows: CredentialRow[]): Array<{ group: string; rows: CredentialRow[] }> {
  const order = [...CREDENTIAL_GROUPS, ...rows.map((r) => r.group)];
  const seen = new Set<string>();
  const out: Array<{ group: string; rows: CredentialRow[] }> = [];
  for (const group of order) {
    if (seen.has(group)) continue;
    seen.add(group);
    const members = rows.filter((r) => r.group === group);
    if (members.length) out.push({ group, rows: members });
  }
  return out;
}

export async function readCredentials(): Promise<CredentialList> {
  return sanitizeCredentials(await api("/credentials"));
}

export async function saveCredential(id: string, value: string): Promise<CredentialList> {
  return sanitizeCredentials(
    await api(`/credentials/${encodeURIComponent(id)}`, { method: "PUT", body: JSON.stringify({ value }) }),
  );
}

export async function removeCredential(id: string): Promise<CredentialList> {
  return sanitizeCredentials(await api(`/credentials/${encodeURIComponent(id)}`, { method: "DELETE" }));
}

export async function addCustomCredential(name: string, value: string): Promise<CredentialList> {
  return sanitizeCredentials(
    await api("/credentials/custom", { method: "POST", body: JSON.stringify({ name, value }) }),
  );
}
