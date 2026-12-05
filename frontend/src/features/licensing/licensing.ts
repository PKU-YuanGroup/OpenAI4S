/**
 * G-97: Settings -> Licensing (`GET/PUT /licensing`): the use intent, the
 * skills whose model or data licence restricts commercial use, and the
 * third-party components this build ships. A restricted skill's row is one
 * document of it: a confirmation names the skill and the `digest` (SHA-256)
 * of its SKILL.md, so two skills that share a name are confirmed apart.
 */

import { api } from "../customize/api";

export const USE_INTENTS = ["non_commercial", "commercial", ""] as const;
export type UseIntent = (typeof USE_INTENTS)[number];

export type RestrictedSkill = { name: string; digest: string; note: string; license: string; confirmed: boolean };
export type ThirdParty = { name: string; kind: string; license: string; version: string; source: string; used_for: string };
export type Licensing = { use_intent: UseIntent; restricted_skills: RestrictedSkill[]; third_party: ThirdParty[] };

function text(value: unknown): string {
  return typeof value === "string" ? value : "";
}

function records(value: unknown): Record<string, unknown>[] {
  return Array.isArray(value)
    ? value.filter((item): item is Record<string, unknown> => !!item && typeof item === "object")
    : [];
}

export function sanitizeLicensing(raw: unknown): Licensing {
  const row = raw && typeof raw === "object" ? (raw as Record<string, unknown>) : {};
  const intent = text(row.use_intent);
  return {
    use_intent: (USE_INTENTS as readonly string[]).includes(intent) ? (intent as UseIntent) : "",
    restricted_skills: records(row.restricted_skills)
      .map((item) => ({
        name: text(item.name),
        digest: text(item.digest),
        note: text(item.note),
        license: text(item.license),
        confirmed: item.confirmed === true,
      }))
      // A row with no digest names no document, and cannot be confirmed.
      .filter((item) => item.name && item.digest),
    third_party: records(row.third_party)
      .map((item) => ({
        name: text(item.name),
        kind: text(item.kind),
        license: text(item.license),
        version: text(item.version),
        source: text(item.source),
        used_for: text(item.used_for),
      }))
      .filter((item) => item.name),
  };
}

export async function readLicensing(): Promise<Licensing> {
  return sanitizeLicensing(await api("/licensing"));
}

export async function setUseIntent(intent: UseIntent): Promise<Licensing> {
  return sanitizeLicensing(await api("/licensing", { method: "PUT", body: JSON.stringify({ use_intent: intent }) }));
}

export async function confirmSkill(name: string, digest: string, confirmed: boolean): Promise<Licensing> {
  return sanitizeLicensing(
    await api("/licensing", { method: "PUT", body: JSON.stringify({ confirm: { name, digest, confirmed } }) }),
  );
}
