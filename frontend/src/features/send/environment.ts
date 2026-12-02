/**
 * Standard-profile readiness used by send() / turnDone. Port of
 * app.js:7842-7906. Sanitize lives in F-19 `customize/environment.ts`.
 */

import {
  _environmentStatusPromise,
  _environmentStatusRefreshFailed,
  environmentStatus,
  standardProfileReadiness,
} from "../../stores/customize";
import { i18nReady, onLanguageChange, t } from "../../i18n/runtime";
import {
  sanitizeStandardProfileReadiness,
  type StandardReadiness,
} from "../customize/environment";
import { ot } from "../onboarding/copy";
import { api } from "../sessions/api";
import { hint } from "../sessions/chrome";
import { callLane } from "./host";

export function isEnvironmentReadinessError(error: unknown): boolean {
  const err = error as { status?: number; code?: string } | null;
  return !!(
    err &&
    ((err.status === 409 && err.code === "environment_not_ready") ||
      (err.status === 503 && err.code === "environment_readiness_unavailable"))
  );
}

function environmentReadinessSummary(readiness: StandardReadiness | null): string {
  if (!readiness || readiness.state === "unavailable") {
    return t("environment.readiness.bannerUnavailable");
  }
  // H-52: "0 environments and 0 packages missing" said nothing true.
  if (readiness.state === "runtime_mismatch") return ot("onboarding.env.state.runtime_mismatch");
  const packageCount = Object.values(readiness.missing_packages || {}).reduce(
    (count, names) => count + names.length,
    0,
  );
  return t(
    "environment.readiness.bannerMissing",
    readiness.missing_environments.length,
    packageCount,
  );
}

export function renderEnvironmentReadinessBanner(): void {
  if (typeof document === "undefined") return;
  const readiness = standardProfileReadiness.value as StandardReadiness | null;
  const visible = !!(readiness && readiness.enabled === true && readiness.ready !== true);
  document.querySelectorAll(".environment-readiness-banner").forEach((banner) => {
    banner.classList.toggle("hidden", !visible);
    if (!visible) return;
    const title = banner.querySelector("[data-environment-readiness-title]");
    const summary = banner.querySelector("[data-environment-readiness-summary]");
    const action = banner.querySelector("[data-open-environment-readiness]");
    if (title) title.textContent = t("environment.readiness.bannerTitle");
    if (summary) summary.textContent = environmentReadinessSummary(readiness);
    if (action) action.textContent = t("environment.readiness.openCompute");
  });
}

export async function refreshEnvironmentStatus(): Promise<unknown> {
  const existing = _environmentStatusPromise.value as Promise<unknown> | null;
  if (existing) return existing;
  const pending = (async () => {
    try {
      const payload = await api("/environments/status");
      _environmentStatusRefreshFailed.value = false;
      environmentStatus.value = payload && typeof payload === "object" ? payload : null;
      const env = environmentStatus.value as { standard_profile_readiness?: unknown } | null;
      standardProfileReadiness.value = sanitizeStandardProfileReadiness(
        env && env.standard_profile_readiness,
      );
    } catch {
      _environmentStatusRefreshFailed.value = true;
      const prev = standardProfileReadiness.value as StandardReadiness | null;
      if (prev && prev.enabled === true) {
        standardProfileReadiness.value = {
          ...prev,
          ready: false,
          state: "unavailable",
          reason: "status_refresh_failed",
        };
      }
    }
    renderEnvironmentReadinessBanner();
    return environmentStatus.value;
  })();
  _environmentStatusPromise.value = pending;
  try {
    return await pending;
  } finally {
    _environmentStatusPromise.value = null;
  }
}

let readinessBooted = false;

/**
 * The load-time readiness fetch. app.js ran `await refreshEnvironmentStatus()`
 * during init; the port kept the function and dropped that call, so the banner
 * had nothing to show until a send was refused or the Compute tab was opened.
 *
 * Two things the legacy call did not need to care about:
 *
 * - The banner is written through `t()`. A fetch that beat the locale chunk
 *   would leave bare keys on screen, so this waits for the dictionaries (and
 *   fetches anyway if they fail -- a banner in the wrong words still says the
 *   environment is not ready).
 * - Nothing repainted the banner on a language switch, so its text stayed in
 *   whichever language was active when it was painted.
 *
 * Not awaited by the caller: the banner is advisory and the first view must
 * not wait on it. A failed fetch leaves the banner hidden.
 */
export function bootEnvironmentReadiness(): void {
  if (readinessBooted) return;
  readinessBooted = true;
  onLanguageChange(() => renderEnvironmentReadinessBanner());
  const fetchOnce = () => void refreshEnvironmentStatus();
  void i18nReady().then(fetchOnce, fetchOnce);
}

export function handleEnvironmentReadinessTerminal(detail: unknown): boolean {
  const rec = detail && typeof detail === "object" ? (detail as Record<string, unknown>) : null;
  const code = rec && rec.code;
  if (
    !rec ||
    rec.status !== "failed" ||
    !["environment_not_ready", "environment_readiness_unavailable"].includes(String(code || ""))
  ) {
    return false;
  }
  void refreshEnvironmentStatus().finally(() => {
    callLane("openCust", "compute");
    hint(t("environment.readiness.sendBlocked"), true);
  });
  return true;
}

export function unavailableReadinessSnapshot(): StandardReadiness {
  return {
    schema_version: 1,
    enabled: true,
    ready: false,
    state: "unavailable",
    reason: "status_refresh_failed",
    requirements_digest: "",
    missing_environments: [],
    missing_packages: {},
    remediation: null,
  };
}
