/**
 * G-97: Settings -> Licensing (`GET/PUT /licensing`): the use intent, the
 * skills whose model or data licence restricts commercial use, and the
 * third-party components this build ships.
 */

import { api } from "../customize/api";

export const USE_INTENTS = ["non_commercial", "commercial", ""] as const;
export type UseIntent = (typeof USE_INTENTS)[number];

export type RestrictedSkill = { name: string; note: string; license: string; confirmed: boolean };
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
        note: text(item.note),
        license: text(item.license),
        confirmed: item.confirmed === true,
      }))
      .filter((item) => item.name),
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

export async function confirmSkill(name: string, confirmed: boolean): Promise<Licensing> {
  return sanitizeLicensing(
    await api("/licensing", { method: "PUT", body: JSON.stringify({ confirm: { name, confirmed } }) }),
  );
}
