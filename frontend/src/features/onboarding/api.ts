import { api } from "../customize/api";
import { sanitizeOnboardingStatus, type OnboardingStatus } from "./status";
import { researchProfile, sanitizeResearchProfile, type ResearchProfile } from "./profile";

export async function fetchOnboarding(): Promise<OnboardingStatus> {
  return sanitizeOnboardingStatus(await api("/onboarding"));
}

/** G-30: save this reader's "about your work" answers; the server's copy wins. */
export async function saveResearchProfile(profile: ResearchProfile): Promise<ResearchProfile> {
  const saved = sanitizeResearchProfile(
    await api("/onboarding/profile", { method: "PUT", body: JSON.stringify(profile) }),
  );
  researchProfile.value = saved;
  return saved;
}

/**
 * Fold a readiness refresh into the snapshot the wizard is holding.
 *
 * A refresh re-reads the *local* environment, network and platform posture;
 * it is not the initialising load. The wizard's step, chosen path, finished
 * Test and its receipt live in its reducer and are never re-hydrated here, and
 * the model identity in the refreshed payload is stale relative to the wizard
 * (it may have saved a profile since) — adopting it would make the Test step
 * describe a different model than the one it measured.
 */
export function mergeReadinessRefresh(
  current: OnboardingStatus,
  refreshed: OnboardingStatus,
): OnboardingStatus {
  return {
    ...current,
    platform: refreshed.platform,
    native_runtime_supported: refreshed.native_runtime_supported,
    network: refreshed.network,
    environment: refreshed.environment,
  };
}

export async function completeOnboarding(
  body: Record<string, unknown>,
): Promise<OnboardingStatus> {
  const payload: Record<string, unknown> = { ...body };
  for (const key of Object.keys(payload)) {
    if (/api[_-]?key|authorization|secret|password/i.test(key) && !payload[key]) {
      delete payload[key];
    }
  }
  return sanitizeOnboardingStatus(
    await api("/onboarding/complete", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  );
}

export interface DiscoveredModels {
  models: string[];
  /** The protocol default when the endpoint serves it, else the first id. */
  defaultModel: string;
}

/** Every failure is a non-2xx, which `api()` already throws as `ApiError`. */
export async function discoverModelProfile(
  body: Record<string, unknown>,
): Promise<DiscoveredModels> {
  const result = await api("/model-profiles/discover", {
    method: "POST",
    body: JSON.stringify(body),
  });
  const models = Array.isArray(result.models)
    ? result.models.map((value) => String(value || "").trim()).filter(Boolean)
    : [];
  const preferred = String(result.default_model || "").trim();
  return { models, defaultModel: models.includes(preferred) ? preferred : models[0] || "" };
}

export async function saveModelProfile(
  body: Record<string, unknown>,
): Promise<Record<string, unknown>> {
  return api("/model-profiles", {
    method: "POST",
    body: JSON.stringify(body),
  });
}

/** Rewrite a profile in place. A body without `api_key` keeps the stored key. */
export async function updateModelProfile(
  id: string,
  body: Record<string, unknown>,
): Promise<Record<string, unknown>> {
  return api(`/model-profiles/${encodeURIComponent(id)}`, {
    method: "PATCH",
    body: JSON.stringify(body),
  });
}

export async function activateModelProfile(id: string): Promise<Record<string, unknown>> {
  return api(`/model-profiles/${encodeURIComponent(id)}/activate`, {
    method: "POST",
  });
}

/** Activate a selected existing profile, then return the authoritative status. */
export async function activateExistingModelProfile(id: string): Promise<OnboardingStatus> {
  const profileId = String(id || "").trim();
  if (!profileId) throw new Error("model profile id is required");
  await activateModelProfile(profileId);
  return fetchOnboarding();
}

export async function probeModelProfile(id: string): Promise<Record<string, unknown>> {
  return api(`/model-profiles/${encodeURIComponent(id)}/probe`, {
    method: "POST",
  });
}
