/**
 * Where a session runs (M3b-6): the conversation-head badge, the lost-state
 * banner and the run-location dialog. Port of app.js:8375-8517.
 *
 * Three things a user cannot infer from a spinner: WHERE the kernel is, WHICH
 * of the four readiness conditions is still outstanding, and WHETHER the
 * kernel's memory was lost and quietly replaced. Results produced after a
 * recovery look exactly like results from the session that was lost, so
 * INV-11 makes saying so mandatory.
 */

import { copyLookup } from "../../i18n/copy";
import { _computeLostSeen } from "../../stores/artifacts";
import { _openGen, currentId } from "../../stores/session";
import { computeStatus } from "../../stores/timeline";
import { _modalMode } from "../../stores/ui";
import { queueRefusalText } from "../chrome/queue-refusal";
import { ApiError, api, apiErrorText } from "./api";
import { dropHint, hint, hintRefusal } from "./chrome";
import { $, closeModalEl, el, openModalEl } from "./dom";
import { iconEl } from "./icon";

export const computeT = copyLookup({
  en: {
    "compute.status.loading": "Checking run location…",
    "compute.status.unavailable": "Run location unavailable",
    "compute.status.unsupported": "The run location cannot be changed on this server",
    "compute.status.stale": "last confirmed; may be out of date",
    "compute.status.unconfirmed": "change not confirmed",
    "compute.status.submitting": "that change is still being submitted",
    "compute.status.retry": "Retry",
    "compute.status.invalid": "Invalid run-location response",
    "compute.profiles.unavailable": "Could not load cluster profiles",
    "compute.profiles.invalid": "Invalid cluster-profile response",
    "compute.profiles.empty": "No cluster is set up on this server yet.",
    "compute.status.cluster": "cluster",
  },
  zh: {
    "compute.status.loading": "正在查询运行位置…",
    "compute.status.unavailable": "无法确认运行位置",
    "compute.status.unsupported": "这台服务器不能切换运行位置",
    "compute.status.stale": "上次确认；可能已过期",
    "compute.status.unconfirmed": "变更未确认",
    "compute.status.submitting": "该变更仍在提交中",
    "compute.status.retry": "重试",
    "compute.status.invalid": "运行位置响应无效",
    "compute.profiles.unavailable": "无法加载集群配置",
    "compute.profiles.invalid": "集群配置响应无效",
    "compute.profiles.empty": "这台服务器还没有配置集群。",
    "compute.status.cluster": "集群",
  },
});
const t = computeT;

export type ComputeStatus = {
  location: "local" | "cluster";
  readiness?: { ready?: boolean; blocked_on?: string };
  allocation?: { allocation_id?: string; phase?: string } | null;
  workload?: { profile?: string; phase?: string; reason?: string } | null;
  state_lost_epochs?: unknown[];
};

type ComputeProfile = {
  name: string;
  cpus?: number;
  gpus?: number;
  memory_mb?: number;
  walltime_s?: number;
};

const COMPUTE_BLOCKED_LABEL: Record<string, string> = {
  allocation: "compute.blocked.allocation",
  workspace: "compute.blocked.workspace",
  worker: "compute.blocked.worker",
  kernel: "compute.blocked.kernel",
};

export type ComputeReadState = {
  fid: string;
  generation: number;
  phase: "loading" | "available" | "unsupported" | "unavailable";
  status: ComputeStatus | null;
  error?: string;
  /**
   * The last confirmed position is kept, but a mutation left for this session
   * may or may not have been applied. Never rendered as a confirmed position.
   */
  unconfirmed?: boolean;
};

export type ComputeResult =
  | { phase: "available"; status: ComputeStatus }
  | { phase: "unsupported"; error: string }
  | { phase: "unavailable"; error: string; missing?: true };

// Validate the fields the UI reads. A 200 with an HTML body or an incomplete
// status is unknown, never evidence that the session is running locally.
function isRecord(value: unknown): value is Record<string, unknown> {
  return !!value && typeof value === "object" && !Array.isArray(value);
}

function validStatus(value: unknown): value is ComputeStatus {
  if (!isRecord(value) || (value.location !== "local" && value.location !== "cluster")) return false;
  for (const [key, fields] of [
    ["readiness", { ready: "boolean", blocked_on: "string" }],
    ["allocation", { allocation_id: "string", phase: "string" }],
    ["workload", { profile: "string", phase: "string", reason: "string" }],
  ] as const) {
    const part = value[key];
    if (part == null) continue;
    if (!isRecord(part)) return false;
    for (const [field, type] of Object.entries(fields)) {
      if (part[field] != null && typeof part[field] !== type) return false;
    }
  }
  return value.state_lost_epochs === undefined || (Array.isArray(value.state_lost_epochs)
    && value.state_lost_epochs.every((epoch) => Number.isSafeInteger(epoch) && epoch >= 0));
}

/**
 * Whether a failed read is the daemon saying "this surface does not exist"
 * rather than "I cannot answer right now". Only an explicit routing answer
 * counts: an auth refusal, a network failure or a 5xx is retryable in
 * principle, and treating any of them as absence is how a 503 became "local".
 */
function unsupportedRead(error: unknown): boolean {
  if (!(error instanceof ApiError)) return false;
  if (error.status === 405 || error.status === 501) return true;
  if (error.code === "not_implemented") return true;
  // The gateway's unknown-route envelope names the path it could not route.
  // "404 session not found" names a missing session instead, which is not a
  // capability answer and must stay retryable after navigating away.
  const body = isRecord(error.body) ? error.body : null;
  return error.status === 404 && typeof body?.path === "string";
}

/**
 * A failed mutation is ambiguous unless the daemon refused it: transport
 * errors and 5xx may have been applied before the answer was lost, while a
 * 4xx (barring the retry-later codes) applied nothing. Only the ambiguous ones
 * invalidate the last confirmed position.
 */
function submitOutcomeUnknown(error: unknown): boolean {
  if (!(error instanceof ApiError)) return true;
  if (error.status >= 400 && error.status < 500) {
    return error.status === 408 || error.status === 425 || error.status === 429;
  }
  return true;
}

export async function loadComputeStatus(fid: string): Promise<ComputeResult> {
  try {
    const status = await api(`/sessions/${encodeURIComponent(fid)}/compute`);
    if (!validStatus(status)) throw new Error(t("compute.status.invalid"));
    return { phase: "available", status };
  } catch (error) {
    if (unsupportedRead(error)) return { phase: "unsupported", error: apiErrorText(error) };
    return {
      phase: "unavailable",
      error: apiErrorText(error),
      // "404 session not found": no such session for this login (TEAM-26).
      ...(error instanceof ApiError && error.status === 404 ? { missing: true as const } : {}),
    };
  }
}

/** Never confuse a failed read with Local, or let an older read replace a newer one. */
export async function refreshComputeStatus(fid: string | null | undefined): Promise<ComputeStatus | null> {
  if (!fid || fid !== currentId.value) return null;
  const result = await readComputeStatus(fid);
  return result.phase === "available" ? result.status : null;
}

async function readComputeStatus(fid: string): Promise<ComputeResult> {
  if (fid !== currentId.value) return loadComputeStatus(fid);
  const generation = _openGen.value;
  const previous = computeStatus.value;
  const held = previous?.fid === fid ? previous : null;
  const loading: ComputeReadState = {
    fid,
    generation,
    phase: "loading",
    status: held?.status ?? null,
    // A failed reread is not evidence that an earlier ambiguous mutation was
    // confirmed; only a successful payload may clear this.
    ...(held?.unconfirmed ? { unconfirmed: true } : {}),
  };
  computeStatus.value = loading;
  renderComputeBadge();
  renderComputeLostBanner();
  const result = await loadComputeStatus(fid);
  if (fid !== currentId.value || generation !== _openGen.value || computeStatus.value !== loading) return result;
  if (result.phase === "unavailable" && result.missing) {
    // A session this login cannot see has no run location to report; the
    // page already says it is not there, and "Run location unavailable"
    // beside that read as a second, unrelated failure (TEAM-26).
    computeStatus.value = null;
    renderComputeBadge();
    renderComputeLostBanner();
    return result;
  }
  computeStatus.value = result.phase === "available"
    ? { fid, generation, ...result }
    : { ...loading, ...result };
  renderComputeBadge();
  renderComputeLostBanner();
  return result;
}

function renderComputeBadge(): void {
  const host = $(".conv-head-actions");
  if (!host) return;
  let badge = $("#compute-badge");
  const state = computeStatus.value;
  const status = state?.status;
  const unconfirmed = state?.unconfirmed === true;
  // A local session gets no badge at all: a chip reading "local" on every
  // session of an install with no cluster is pure noise. The exception is a
  // local position whose last mutation is unconfirmed -- silence there would
  // present it as settled.
  if (!state || (state.phase === "available" && status?.location === "local" && !unconfirmed)) {
    badge?.remove();
    return;
  }
  if (!badge) {
    badge = el("button", "compute-badge");
    badge.id = "compute-badge";
    badge.onclick = () => {
      void openRunLocationDialog(currentId.value);
    };
    host.insertBefore(badge, host.firstChild);
  }
  if (state.phase !== "available") {
    badge.innerHTML = "";
    badge.appendChild(iconEl("server", 13));
    const previous = status?.location === "cluster"
      ? status.workload?.profile || t("compute.status.cluster")
      : status ? t("compute.location.local") : "";
    // Lead with the fact we can state: a failed read is never a claim that the
    // feature is missing, and an absent route is never "this machine".
    const key = state.phase === "loading" ? "compute.status.loading"
      : state.phase === "unsupported" ? "compute.status.unsupported"
      : "compute.status.unavailable";
    const notes = state.unconfirmed
      ? `${t("compute.status.stale")}; ${t("compute.status.unconfirmed")}`
      : t("compute.status.stale");
    const text = previous ? `${t(key)} · ${previous} (${notes})` : t(key);
    badge.appendChild(el("span", "cb-label", text));
    badge.className = "compute-badge waiting";
    badge.title = [text, state.error].filter(Boolean).join("\n");
    return;
  }
  if (!status) return;
  const readiness = status.readiness || {};
  const allocation = status.allocation || {};
  const workload = status.workload || {};
  badge.innerHTML = "";
  badge.appendChild(iconEl("server", 13));
  const ready = !!readiness.ready;
  const blockedKey = COMPUTE_BLOCKED_LABEL[readiness.blocked_on || ""];
  const label = ready
    ? `${workload.profile || t("compute.badge.ready")}`
    : blockedKey ? t(blockedKey) : (allocation.phase || workload.phase || "").toLowerCase();
  const position = status.location === "local" ? t("compute.location.local") : label;
  const text = unconfirmed
    ? [position, t("compute.status.unconfirmed")].filter(Boolean).join(" · ")
    : label;
  badge.appendChild(el("span", "cb-label", text));
  badge.className = "compute-badge" + (ready && !unconfirmed ? " ready" : " waiting");
  // The phase is the tooltip rather than the label: an allocation id and a
  // phase name are what a support conversation needs.
  badge.title = [
    workload.profile ? `profile: ${workload.profile}` : "",
    allocation.allocation_id ? `allocation: ${allocation.allocation_id}` : "",
    allocation.phase ? `phase: ${allocation.phase}` : "",
    workload.reason ? `reason: ${workload.reason}` : "",
    unconfirmed ? t("compute.status.unconfirmed") : "",
  ].filter(Boolean).join("\n");
}

function renderComputeLostBanner(): void {
  const status = computeStatus.value?.status;
  const epochs = status?.state_lost_epochs || [];
  const key = currentId.value + ":" + epochs.join(",");
  let banner = $("#compute-lost");
  if (!epochs.length || (_computeLostSeen.value as Record<string, unknown>)[key]) {
    banner?.remove();
    return;
  }
  if (!banner) {
    const messages = $("#messages");
    if (!messages || !messages.parentNode) return;
    banner = el("div", "compute-lost");
    banner.id = "compute-lost";
    messages.parentNode.insertBefore(banner, messages);
  }
  const shown = banner;
  shown.innerHTML = "";
  shown.appendChild(iconEl("alert-triangle", 15));
  const text = el("div", "cl-text");
  text.appendChild(el("strong", null, t("compute.lost.title")));
  text.appendChild(el("div", "cl-body", t("compute.lost.body")));
  shown.appendChild(text);
  const dismiss = el("button", "cl-dismiss", t("compute.lost.dismiss"));
  // Dismissal is per (session, set of lost epochs): a further loss raises it
  // again rather than being swallowed by an earlier "got it".
  dismiss.onclick = () => {
    _computeLostSeen.value = { ...(_computeLostSeen.value as Record<string, unknown>), [key]: true };
    shown.remove();
  };
  shown.appendChild(dismiss);
}

let dialogRead = 0;
/** In-flight mutations keyed by (session, chosen profile or release). */
const pendingSubmits = new Set<string>();

/**
 * Keep the last confirmed position but stop presenting it as confirmed. Only
 * for an ambiguous failure: a refusal never applied the change, and a failed
 * read (which never wrote the state) is already displayed as stale.
 */
function markUnconfirmed(fid: string, generation: number): void {
  const state = computeStatus.value;
  if (!state || state.fid !== fid || state.phase !== "available"
    || fid !== currentId.value || generation !== _openGen.value) return;
  computeStatus.value = { ...state, unconfirmed: true };
  renderComputeBadge();
}

/** The session menu's "Run location", and the badge's click. */
export async function openRunLocationDialog(fid: string | null | undefined): Promise<void> {
  const target = fid || currentId.value;
  if (!target) return;
  const modal = $("#modal");
  const body = $("#modal-body");
  if (!modal || !body) return;
  const wrap = el("div", "run-location");
  const mode = "run-location:" + target;
  _modalMode.value = mode;
  const request = ++dialogRead;
  const generation = _openGen.value;
  const activeSession = currentId.value;
  // Artifact preview and Ketcher reuse this modal without setting its mode.
  // The mounted content and visibility must still belong to this opening.
  const ownsDialog = () => _modalMode.value === mode && request === dialogRead
    && generation === _openGen.value && activeSession === currentId.value
    && body.firstChild === wrap && !modal.classList.contains("hidden");
  const title = $("#modal-title");
  if (title) title.textContent = t("compute.dialog.title");
  const download = $("#modal-download");
  if (download) download.style.display = "none";
  body.innerHTML = "";
  wrap.appendChild(el("div", "rl-hint", t("compute.status.loading")));
  body.appendChild(wrap);
  openModalEl(modal);

  const [loaded, catalog] = await Promise.all([
    readComputeStatus(target),
    loadProfiles(),
  ]);
  // Read ownership also distinguishes two openings of the same session.
  if (!ownsDialog()) return;
  // The catalog may finish after a newer status read. Project the newest
  // active-session evidence rather than reviving this dialog's earlier read.
  const latest = target === currentId.value ? computeStatus.value : null;
  let result: ComputeResult | { phase: "loading" } = loaded;
  if (latest?.fid === target && latest.generation === generation) {
    result = latest.phase === "available" && latest.status
      ? { phase: "available", status: latest.status }
      : latest.phase === "unsupported"
        ? { phase: "unsupported", error: latest.error || t("compute.status.unsupported") }
        : latest.phase === "unavailable"
          ? { phase: "unavailable", error: latest.error || t("compute.status.unavailable") }
          : { phase: "loading" };
  }
  wrap.innerHTML = "";
  // Busy is announced on the region whose actions change, not on the shared
  // modal: a viewer that reuses #modal must not inherit this dialog's state.
  wrap.setAttribute("aria-busy", "false");
  const status = result.phase === "available" ? result.status : null;
  const current = status?.location;
  if (result.phase !== "available") {
    // Three different facts, three different sentences: still checking, this
    // daemon cannot answer now, this daemon has no such surface. Only the last
    // is a capability answer, and none of them is "local".
    const key = result.phase === "loading" ? "compute.status.loading"
      : result.phase === "unsupported" ? "compute.status.unsupported"
      : "compute.status.unavailable";
    wrap.appendChild(el("div", "rl-error", t(key)));
    if (result.phase !== "loading") wrap.appendChild(el("div", "rl-hint", result.error));
    const previous = computeStatus.value;
    if (previous?.fid === target && previous.generation === generation && previous.status) {
      const last = previous.status.location === "cluster"
        ? previous.status.workload?.profile || t("compute.status.cluster") : t("compute.location.local");
      const note = previous.unconfirmed ? t("compute.status.unconfirmed") : t("compute.status.stale");
      wrap.appendChild(el("div", "rl-hint", `${last} · ${note}`));
    }
  }
  // Neither a pending read nor a failed one is a capability answer: Retry
  // re-reads. An absent surface is not retryable and offers no options.
  if ((result.phase !== "available" && result.phase !== "unsupported") || catalog.phase === "error") {
    const retry = el("button", "rl-retry", t("compute.status.retry"));
    retry.type = "button";
    retry.onclick = () => { if (ownsDialog()) void openRunLocationDialog(target); };
    wrap.appendChild(retry);
  }
  // An absent surface has nothing to choose. Offering "This machine" here
  // would be exactly the false Local the read just refused to state.
  if (result.phase === "unsupported") return;

  const actions: HTMLButtonElement[] = [];
  let submitting = false;
  let note: HTMLElement | null = null;
  const setActionsDisabled = (disabled: boolean) => {
    for (const button of actions) button.disabled = disabled || result.phase !== "available";
  };
  const showUnconfirmedNote = () => {
    if (note) {
      note.textContent = t("compute.status.unconfirmed");
      return;
    }
    note = el("div", "rl-hint", t("compute.status.unconfirmed"));
    wrap.appendChild(note);
  };
  const submitKey = (profile: string | null) =>
    target + "\u0000" + (profile === null ? "\u0000release" : profile);
  const choose = async (profile: string | null) => {
    // A button belongs to this window: a click that arrives after the body was
    // replaced or the modal closed must not mutate anything.
    if (!ownsDialog() || result.phase !== "available" || submitting) return;
    const key = submitKey(profile);
    // One mutation per (session, choice) at a time -- also across a reopened
    // window, because the first POST is still an accepted request in flight.
    // That window's copy of the button is enabled again, so a click must say
    // why nothing happens rather than silently doing nothing.
    if (pendingSubmits.has(key)) {
      if (ownsDialog()) hint(t("compute.status.submitting"));
      return;
    }
    submitting = true;
    pendingSubmits.add(key);
    setActionsDisabled(true);
    wrap.setAttribute("aria-busy", "true");
    dropHint("location");
    try {
      if (profile === null) {
        await api(`/sessions/${encodeURIComponent(target)}/compute/release`, { method: "POST", body: "{}" });
      } else {
        await api(`/sessions/${encodeURIComponent(target)}/compute`, {
          method: "POST",
          body: JSON.stringify({ profile }),
        });
      }
      // Accepted: never cancelled or re-sent because the user looked away. A
      // window owned by this call may close; a replacement may not be touched.
      if (ownsDialog()) closeModalEl(modal);
      await refreshComputeStatus(target);
    } catch (error) {
      // The 409 that means "this daemon has no listener" is the one a user
      // will actually hit, and its body already explains itself.
      const ambiguous = submitOutcomeUnknown(error);
      if (ambiguous) markUnconfirmed(target, generation);
      if (ownsDialog()) {
        hintRefusal(() => queueRefusalText(error) || apiErrorText(error), "location");
        if (ambiguous) showUnconfirmedNote();
        setActionsDisabled(false);
      }
    } finally {
      pendingSubmits.delete(key);
      submitting = false;
      // Failure restores clickability above; success has closed this window,
      // where a detached flag is harmless. Either way the region stops being
      // busy exactly when the request settles.
      wrap.setAttribute("aria-busy", "false");
    }
  };

  const local = el("button", "rl-option" + (current === "local" ? " current" : ""));
  local.type = "button";
  local.disabled = result.phase !== "available";
  local.appendChild(el("div", "rl-name", t("compute.location.local")));
  local.appendChild(el("div", "rl-hint", t("compute.location.localHint")));
  local.onclick = () => {
    if (!ownsDialog() || submitting) return;
    if (current === "local") closeModalEl(modal);
    else void choose(null);
  };
  actions.push(local);
  wrap.appendChild(local);

  const profiles = catalog.phase === "available" ? catalog.profiles : [];
  if (catalog.phase === "error") {
    wrap.appendChild(el("div", "rl-error", t("compute.profiles.unavailable")));
    wrap.appendChild(el("div", "rl-hint", catalog.error));
  }
  if (catalog.phase === "available" && !profiles.length) wrap.appendChild(el("div", "rl-empty", t("compute.profiles.empty")));
  profiles.forEach((profile) => {
    const chosen = current === "cluster" && status?.workload?.profile === profile.name;
    const option = el("button", "rl-option" + (chosen ? " current" : ""));
    option.type = "button";
    option.disabled = result.phase !== "available";
    option.appendChild(el("div", "rl-name", profile.name));
    const bits = [
      `${profile.cpus} CPU`,
      profile.gpus ? `${profile.gpus} GPU` : "",
      `${Math.round((profile.memory_mb || 0) / 1024)} GiB`,
      `${Math.round((profile.walltime_s || 0) / 3600)} h`,
    ].filter(Boolean).join(" · ");
    option.appendChild(el("div", "rl-hint", bits));
    option.onclick = () => {
      void choose(profile.name);
    };
    actions.push(option);
    wrap.appendChild(option);
  });

  if (current === "cluster") {
    const release = el("button", "rl-release", t("compute.dialog.release"));
    release.type = "button";
    release.onclick = () => {
      void choose(null);
    };
    actions.push(release);
    wrap.appendChild(release);
  }
}

async function loadProfiles(): Promise<
  { phase: "available"; profiles: ComputeProfile[] } | { phase: "error"; error: string }
> {
  try {
    const catalog = await api("/orchestration/profiles");
    if (!isRecord(catalog) || !Array.isArray(catalog.profiles) || !catalog.profiles.every((profile) =>
      isRecord(profile) && typeof profile.name === "string" && profile.name.length > 0
      && ["cpus", "gpus", "memory_mb", "walltime_s"].every((key) =>
        profile[key] === undefined || (typeof profile[key] === "number" && Number.isFinite(profile[key]))))) {
      throw new Error(t("compute.profiles.invalid"));
    }
    return { phase: "available", profiles: catalog.profiles as ComputeProfile[] };
  } catch (error) {
    return { phase: "error", error: apiErrorText(error) };
  }
}
