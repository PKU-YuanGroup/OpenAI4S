/**
 * G-16: building the managed Python / R environments from the browser.
 *
 * The first-run step and Settings → Compute used to offer only a terminal
 * command to copy. `POST /environments/provision` now starts the build on
 * the daemon and `GET /environments/provision` reports it — running, done,
 * failed with the failing command's last lines, or interrupted by a restart
 * — so the state is the daemon's, not this tab's, and survives a reload.
 *
 * One status signal and one poller for the page: the readiness card and the
 * R row in Settings show the same job, and a build started from one is seen
 * by the other.
 */
import { signal } from "@preact/signals";
import { api } from "../customize/api";
import { publicText } from "../scrub/scrub";
import { ot } from "./copy";

export type ProvisionResult = {
  state: string;
  generation_id: string;
  detail: string;
};

export type ProvisionStatus = {
  state: "idle" | "running" | "succeeded" | "failed" | "interrupted";
  job_id: string;
  environments: string[];
  repair: boolean;
  current: string;
  results: Record<string, ProvisionResult>;
  tool: string;
  tool_source: string;
  error_code: string;
  error: string;
  error_tail: string[];
  log_tail: string[];
  running: boolean;
};

const STATES = new Set(["idle", "running", "succeeded", "failed", "interrupted"]);
/** H-53: built only when asked; never where new sessions run by default. */
export const OPTIONAL_ENVIRONMENTS: readonly string[] = ["deep-learning"];
const ENVIRONMENTS = new Set(["python", "r", ...OPTIONAL_ENVIRONMENTS]);

function lines(value: unknown, limit: number): string[] {
  return (Array.isArray(value) ? value : [])
    .slice(-limit)
    .map((line) => publicText(line, 600))
    .filter(Boolean);
}

/** Path-free and bounded; anything unexpected reads as "nothing known". */
export function sanitizeProvisionStatus(raw: unknown): ProvisionStatus {
  const row = raw && typeof raw === "object" ? (raw as Record<string, unknown>) : {};
  const state = STATES.has(String(row.state)) ? (String(row.state) as ProvisionStatus["state"]) : "idle";
  const results: Record<string, ProvisionResult> = {};
  const source =
    row.results && typeof row.results === "object" ? (row.results as Record<string, unknown>) : {};
  for (const name of Object.keys(source).sort()) {
    if (!ENVIRONMENTS.has(name)) continue;
    const item = source[name] && typeof source[name] === "object" ? (source[name] as Record<string, unknown>) : {};
    results[name] = {
      state: publicText(item.state, 32) || "pending",
      generation_id: publicText(item.generation_id, 80),
      detail: publicText(item.detail, 600),
    };
  }
  return {
    state,
    job_id: publicText(row.job_id, 80),
    environments: (Array.isArray(row.environments) ? row.environments : [])
      .map((name) => String(name))
      .filter((name) => ENVIRONMENTS.has(name)),
    repair: row.repair === true,
    current: ENVIRONMENTS.has(String(row.current)) ? String(row.current) : "",
    results,
    tool: publicText(row.tool, 32),
    tool_source: publicText(row.tool_source, 32),
    error_code: publicText(row.error_code, 64),
    error: publicText(row.error, 1200),
    error_tail: lines(row.error_tail, 20),
    log_tail: lines(row.log_tail, 40),
    running: state === "running",
  };
}

/** The page's view of the job; null until the first read answers. */
export const provisionStatus = signal<ProvisionStatus | null>(null);
/** Why the last start or read failed, in words (cleared by the next success). */
export const provisionError = signal("");

const POLL_MS = 2000;
let timer: ReturnType<typeof setTimeout> | null = null;
let mounted = 0;
const finishedListeners = new Set<(status: ProvisionStatus) => void>();

export async function fetchProvisionStatus(): Promise<ProvisionStatus> {
  return sanitizeProvisionStatus(await api("/environments/provision"));
}

function schedule(): void {
  if (timer != null || mounted <= 0) return;
  timer = setTimeout(() => {
    timer = null;
    void refreshProvisionStatus();
  }, POLL_MS);
}

/** Read the job once; keep reading while it runs and someone is watching. */
export async function refreshProvisionStatus(): Promise<ProvisionStatus | null> {
  const before = provisionStatus.value;
  try {
    const next = await fetchProvisionStatus();
    provisionStatus.value = next;
    provisionError.value = "";
    if (before && before.running && !next.running) {
      finishedListeners.forEach((listener) => listener(next));
    }
    if (next.running) schedule();
    return next;
  } catch (error) {
    provisionError.value = ot("onboarding.env.buildReadFailed", errorText(error));
    // A failed read while a build runs is retried; the build goes on anyway.
    if (before && before.running) schedule();
    return null;
  }
}

function errorText(error: unknown): string {
  const err = error as { message?: unknown } | null;
  return err && err.message != null ? String(err.message) : String(error);
}

/** Start building `environments`. A build already running is adopted, not an error. */
export async function startProvision(
  environments: string[],
  repair: boolean,
): Promise<ProvisionStatus | null> {
  try {
    const status = sanitizeProvisionStatus(
      await api("/environments/provision", {
        method: "POST",
        body: JSON.stringify({ environments, repair }),
      }),
    );
    provisionStatus.value = status;
    provisionError.value = "";
    schedule();
    return status;
  } catch (error) {
    const err = error as { status?: unknown; code?: unknown; body?: unknown } | null;
    if (err && err.code === "provision_running") {
      const body = err.body && typeof err.body === "object" ? (err.body as Record<string, unknown>) : {};
      provisionStatus.value = sanitizeProvisionStatus(body.status);
      provisionError.value = "";
      schedule();
      return provisionStatus.value;
    }
    provisionError.value = ot("onboarding.env.buildStartFailed", errorText(error));
    return null;
  }
}

/**
 * Watch the job while a component that shows it is mounted. Returns the
 * cleanup; `onFinished` hears a build that ends while it watches (to re-read
 * readiness and the runtime rows).
 */
export function watchProvision(onFinished?: (status: ProvisionStatus) => void): () => void {
  mounted += 1;
  if (onFinished) finishedListeners.add(onFinished);
  void refreshProvisionStatus();
  return () => {
    mounted -= 1;
    if (onFinished) finishedListeners.delete(onFinished);
    if (mounted <= 0 && timer != null) {
      clearTimeout(timer);
      timer = null;
    }
  };
}

/** For tests: forget the page's job state and stop polling. */
export function resetProvisionForTests(): void {
  if (timer != null) clearTimeout(timer);
  timer = null;
  mounted = 0;
  finishedListeners.clear();
  provisionStatus.value = null;
  provisionError.value = "";
}

function envList(names: string[]): string {
  return names.join(" + ");
}

/** The headline for the job, in the current UI language. */
export function provisionHeadline(status: ProvisionStatus | null): string {
  if (!status || status.state === "idle") return "";
  if (status.state === "running") {
    return status.current
      ? ot("onboarding.env.building", status.current)
      : ot("onboarding.env.buildStarting");
  }
  if (status.state === "succeeded") {
    const optional =
      status.environments.length > 0 &&
      status.environments.every((name) => OPTIONAL_ENVIRONMENTS.includes(name));
    return ot(
      optional ? "onboarding.env.buildDoneOptional" : "onboarding.env.buildDone",
      envList(status.environments),
    );
  }
  if (status.state === "interrupted") return ot("onboarding.env.buildInterrupted");
  const code = status.error_code;
  const reason =
    code === "no_tool"
      ? ot("onboarding.env.buildNoTool")
      : code === "bootstrap_disabled"
        ? ot("onboarding.env.buildBootstrapOff")
        : code === "bootstrap_failed"
          ? ot("onboarding.env.buildBootstrapFailed")
          : code === "checksum_mismatch"
            ? ot("onboarding.env.buildChecksum")
            : status.error || code || "?";
  return ot("onboarding.env.buildFailed", reason);
}

/** One line per environment: "python: ready", "r: building…". */
export function provisionResultLines(status: ProvisionStatus | null): string[] {
  if (!status || status.state === "idle") return [];
  return status.environments.map((name) => {
    const result = status.results[name];
    const state = result ? result.state : "pending";
    const key = "onboarding.env.result." + state;
    const line = ot(key, name);
    return line === key ? name + ": " + state : line;
  });
}
