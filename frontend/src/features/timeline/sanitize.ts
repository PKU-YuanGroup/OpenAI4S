/**
 * Allowlist sanitizers for Action Timeline and workbench projections.
 * Verbatim port of app.js:2769-3276 plus sanitizeComputeTasks (4925-4946).
 *
 * These are pure: they never write S, never touch the DOM, and never fetch.
 * `sanitizeVariableInspection` reads `branchState` only to match the original
 * exact-scope gate (app.js:3154).
 */

import { publicText } from "../scrub/scrub";
import { ACTION_TIMELINE_PAGE_SIZE, branchState } from "../../stores/timeline";
import { t } from "../../i18n/runtime";
import type {
  ActionTimeline,
  BranchState,
  BranchUndo,
  ComputeTask,
  ComputeTasks,
  ContextState,
  ArtifactEvidence,
  ArtifactEvidenceItem,
  DelegationChild,
  DelegationState,
  ExecutionQueue,
  ExecutionTicket,
  QueueMetadata,
  RecoveryActions,
  RecoveryState,
  RevertMutationResult,
  RevertPreview,
  SecurityState,
  TimelineAttempt,
  TimelineEvent,
  TimelineGroup,
  TimelineRestartDecision,
} from "./types";

export function publicList(
  value: unknown,
  limit = 24,
  textLimit = 160,
): string[] {
  return (Array.isArray(value) ? value : [])
    .slice(0, limit)
    .map((item) => publicText(item, textLimit))
    .filter(Boolean);
}

export function publicArtifacts(result: unknown): string[] {
  const found: string[] = [];
  const add = (value: unknown) => {
    const text = publicText(value, 160);
    if (text && !found.includes(text) && found.length < 16) found.push(text);
  };
  const walk = (value: unknown, depth: number) => {
    if (depth > 2 || value == null) return;
    if (Array.isArray(value)) {
      value.slice(0, 16).forEach((item) => walk(item, depth + 1));
      return;
    }
    if (typeof value !== "object") return;
    const rec = value as Record<string, unknown>;
    ["filename", "artifact_id", "version_id"].forEach((key) => {
      if (rec[key] != null) add(rec[key]);
    });
    ["artifact", "artifacts", "files", "files_written"].forEach((key) => {
      if (rec[key] != null) walk(rec[key], depth + 1);
    });
  };
  walk(result, 0);
  return found;
}

export function timelineOrdinal(value: unknown): number | null {
  return value !== null && value !== "" && Number.isFinite(Number(value))
    ? Number(value)
    : null;
}

/**
 * Structural equality for sanitized projections: plain objects, arrays and
 * primitives. Every refresh rebuilds each projection from JSON; comparing
 * lets an unchanged one keep its identity, which is what the ledger's row
 * reuse, the inspector and the Timeline's panel cache all key on.
 */
export function sameProjection(a: unknown, b: unknown): boolean {
  if (Object.is(a, b)) return true;
  if (!a || !b || typeof a !== "object" || typeof b !== "object") return false;
  if (Array.isArray(a) || Array.isArray(b)) {
    if (!Array.isArray(a) || !Array.isArray(b) || a.length !== b.length) return false;
    return a.every((item, index) => sameProjection(item, b[index]));
  }
  const left = a as Record<string, unknown>,
    right = b as Record<string, unknown>;
  const keys = Object.keys(left);
  if (keys.length !== Object.keys(right).length) return false;
  return keys.every(
    (key) => Object.prototype.hasOwnProperty.call(right, key) && sameProjection(left[key], right[key]),
  );
}

/** `previous` when `next` says the same thing, else `next`. */
export function keepUnchanged<T>(previous: T | null | undefined, next: T): T {
  return previous != null && sameProjection(previous, next) ? (previous as T) : next;
}

function asRecord(value: unknown): Record<string, unknown> {
  return value && typeof value === "object" && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : {};
}

/** VIEW-1b: a restart decision row's decision and tool, or null for any other row. */
function restartDecision(value: unknown): TimelineRestartDecision {
  if (!value || typeof value !== "object" || Array.isArray(value)) return null;
  const raw = asRecord(value);
  const decision = raw.decision === "approved" || raw.decision === "denied" ? raw.decision : "resolved";
  return { decision, tool: publicText(raw.tool, 80) };
}

export function sanitizeActionTimeline(payload: unknown): ActionTimeline {
  const source = payload && (asRecord(payload).timeline || asRecord(payload).payload || payload);
  const src = asRecord(source);
  const usage = (value: unknown) => {
    const sourceBag = value && typeof value === "object" ? asRecord(value) : {};
    const number = (key: string) =>
      Number.isSafeInteger(sourceBag[key]) && (sourceBag[key] as number) >= 0
        ? (sourceBag[key] as number)
        : 0;
    return {
      input_tokens: number("input_tokens"),
      output_tokens: number("output_tokens"),
      total_tokens: number("total_tokens"),
      // What the input was made of, for the session token chip's breakdown.
      cache_read: number("cache_read"),
      reasoning_tokens: number("reasoning_tokens"),
    };
  };
  const permission = (value: unknown) =>
    value && typeof value === "object"
      ? publicText(
          [asRecord(value).state, asRecord(value).scope].filter(Boolean).join(" · "),
          80,
        )
      : publicText(value, 80);
  const rawGroups = Array.isArray(src.groups) ? src.groups : [];
  const groups: TimelineGroup[] = rawGroups
    .slice(-ACTION_TIMELINE_PAGE_SIZE)
    .map((raw) => {
      const group = asRecord(raw);
      const events: TimelineEvent[] = (
        Array.isArray(group.events) ? group.events : []
      ).map((rawEvent) => {
        const event = asRecord(rawEvent);
        return {
          event_id: publicText(event.event_id, 96),
          sequence: event.sequence,
          type: publicText(event.type, 64),
          action_id: publicText(event.action_id, 96),
          name: publicText(event.name, 120),
          side_effect_class: publicText(event.side_effect_class, 64),
          resource_keys: publicList(event.resource_keys, 64, 160),
          artifacts: publicList(event.artifacts, 32, 200)
            .concat(publicArtifacts(event.result))
            .slice(0, 32),
          outcome: publicText(event.outcome, 32),
          is_error: !!event.is_error,
          created_at: event.created_at,
        };
      });
      const attempts: TimelineAttempt[] = (
        Array.isArray(group.attempts) ? group.attempts : []
      )
        .slice(-50)
        .map((rawAttempt) => {
          const attempt = asRecord(rawAttempt);
          return {
            attempt_id: publicText(attempt.attempt_id, 96),
            producing_cell_id: publicText(attempt.producing_cell_id, 96),
            attempt_ordinal: attempt.attempt_ordinal,
            generation_id: publicText(attempt.generation_id, 96),
            allocated_at: attempt.allocated_at,
            started_at: attempt.started_at,
            response_at: attempt.response_at,
            capture_at: attempt.capture_at,
            finished_at: attempt.finished_at,
            terminal_state: publicText(attempt.terminal_state, 48),
            error: publicText(attempt.error, 240),
            replayed_from_cell_id: publicText(attempt.replayed_from_cell_id, 96),
          };
        });
      const sessionRaw = group.session;
      const session =
        sessionRaw && typeof sessionRaw === "object"
          ? {
              root_frame_id: publicText(asRecord(sessionRaw).root_frame_id, 96),
              name: publicText(asRecord(sessionRaw).name, 160),
            }
          : null;
      const costNum = +((group.cost as number | string | undefined) ?? NaN);
      return {
        group_id: publicText(group.group_id, 96),
        branch_id: publicText(group.branch_id, 96),
        turn_id: publicText(group.turn_id, 96),
        ordinal: timelineOrdinal(group.ordinal),
        kind: publicText(group.kind, 48),
        language: publicText(group.language, 24),
        provider: publicText(group.provider, 48),
        model: publicText(group.model, 96),
        title: publicText(group.title, 260),
        // VIEW-1: each tool call in the step card's words (`stepTitleText`).
        step_titles: publicList(group.step_titles, 32, 160),
        restart_decision: restartDecision(group.restart_decision),
        status: publicText(group.status, 32),
        owner: publicText(group.owner || group.owner_kind, 80),
        permission: permission(group.permission || group.permission_state),
        replay_policy: publicText(group.replay_policy, 48),
        usage: usage(group.usage),
        cost: Number.isFinite(costNum) && costNum >= 0 ? costNum : null,
        created_at: group.created_at,
        session,
        events,
        attempts,
      };
    })
    .filter((group) => !!group.group_id);
  const firstOrdinal = timelineOrdinal(src.first_ordinal);
  const lastOrdinal = timelineOrdinal(src.last_ordinal);
  const hasMoreBefore = !!(src.has_more_before || src.has_earlier);
  const hasMoreAfter = !!(src.has_more_after || src.has_more);
  const sessionCountRaw = +(src.session_count as number | string);
  const countRaw = +(src.count as number | string);
  const totalRaw = +(src.total_count as number | string);
  const firstGroup = groups[0];
  const lastGroup = groups[groups.length - 1];
  return {
    project_id: publicText(src.project_id, 120),
    root_frame_id: publicText(src.root_frame_id, 96),
    branch_id: publicText(src.branch_id, 96),
    groups,
    session_count: Number.isFinite(sessionCountRaw)
      ? Math.max(0, sessionCountRaw)
      : null,
    count: Number.isFinite(countRaw) ? countRaw : groups.length,
    total_count: Number.isFinite(totalRaw) ? totalRaw : groups.length,
    truncated: !!src.truncated,
    has_more_before: hasMoreBefore,
    has_more_after: hasMoreAfter,
    has_earlier: hasMoreBefore,
    has_more: hasMoreAfter,
    first_ordinal:
      firstOrdinal != null ? firstOrdinal : (firstGroup ? firstGroup.ordinal : null),
    last_ordinal:
      lastOrdinal != null ? lastOrdinal : (lastGroup ? lastGroup.ordinal : null),
    running: !!src.running,
  };
}

export function mergeActionTimelines(
  current: ActionTimeline | null | undefined,
  incoming: ActionTimeline | null | undefined,
  direction = "latest",
): ActionTimeline | null | undefined {
  if (!current) return incoming;
  if (!incoming) return current;
  if (
    (current.root_frame_id &&
      incoming.root_frame_id &&
      current.root_frame_id !== incoming.root_frame_id) ||
    (current.branch_id &&
      incoming.branch_id &&
      current.branch_id !== incoming.branch_id)
  )
    return incoming;
  const deduped = new Map<string, TimelineGroup>();
  const known = new Map((current.groups || []).map((group) => [group && group.group_id, group]));
  const ordered =
    direction === "before"
      ? (incoming.groups || []).concat(current.groups || [])
      : (current.groups || []).concat(incoming.groups || []);
  ordered.forEach((group) => {
    if (!group || !group.group_id) return;
    // A re-sent group that did not change keeps the object already on screen.
    const previous = known.get(group.group_id);
    deduped.set(group.group_id, previous && sameProjection(previous, group) ? previous : group);
  });
  const groups = Array.from(deduped.values()).sort((a, b) => {
    const left = timelineOrdinal(a.ordinal),
      right = timelineOrdinal(b.ordinal);
    if (left != null && right != null && left !== right) return left - right;
    return (+(a.created_at as number) || 0) - (+(b.created_at as number) || 0);
  });
  const currentFirst = timelineOrdinal(current.first_ordinal),
    incomingFirst = timelineOrdinal(incoming.first_ordinal);
  const beforeSource =
    direction === "before"
      ? incoming
      : currentFirst != null &&
          (incomingFirst == null || currentFirst <= incomingFirst)
        ? current
        : incoming;
  const afterSource = direction === "before" ? current : incoming;
  const hasMoreBefore = !!beforeSource.has_more_before;
  const hasMoreAfter = !!afterSource.has_more_after;
  const first = groups[0];
  const last = groups[groups.length - 1];
  const merged: ActionTimeline = {
    ...afterSource,
    root_frame_id: incoming.root_frame_id || current.root_frame_id,
    branch_id: incoming.branch_id || current.branch_id,
    groups,
    count: groups.length,
    total_count: Math.max(
      +current.total_count || 0,
      +incoming.total_count || 0,
      groups.length,
    ),
    truncated: hasMoreBefore || hasMoreAfter,
    has_more_before: hasMoreBefore,
    has_more_after: hasMoreAfter,
    has_earlier: hasMoreBefore,
    has_more: hasMoreAfter,
    first_ordinal: groups.length ? (first ? first.ordinal : null) : null,
    last_ordinal: groups.length ? (last ? last.ordinal : null) : null,
    running: direction === "before" ? !!current.running : !!incoming.running,
  };
  return sameProjection(current, merged) ? current : merged;
}

export function queueMetadata(raw: unknown): QueueMetadata {
  const m = asRecord(raw);
  const rev = +((m.model_profile_revision as number | string) ?? NaN);
  return {
    preview: publicText(m.preview, 160),
    request_id: publicText(m.request_id, 96),
    model_profile_id: publicText(m.model_profile_id, 96),
    model_profile_revision: Number.isFinite(rev) && rev > 0 ? rev : null,
    // G-48: absent (an older server) reads as steerable; only `false` refuses.
    steerable: m.steerable !== false,
    steer: m.steer === true,
  };
}

export function sanitizeExecutionQueue(payload: unknown): ExecutionQueue {
  const wrapped = asRecord(payload);
  const source = asRecord(
    wrapped.execution || wrapped.payload || payload || {},
  );
  const ticket = (item: unknown): ExecutionTicket | null => {
    if (!item) return null;
    const rec = asRecord(item);
    const owner = asRecord(rec.owner);
    return {
      execution_id: publicText(rec.execution_id, 96),
      status: publicText(rec.status, 32),
      owner: {
        kind: publicText(owner.kind || rec.owner_kind, 48),
        id: publicText(owner.id || rec.owner_id, 96),
      },
      branch_id: publicText(rec.branch_id, 96),
      language: publicText(rec.language, 24),
      generation_id: publicText(rec.generation_id, 96),
      resource_keys: publicList(rec.resource_keys),
      queue_position: Number.isFinite(+(rec.queue_position as number))
        ? +(rec.queue_position as number)
        : null,
      queued_at: rec.queued_at,
      started_at: rec.started_at,
      cancel_requested: !!rec.cancel_requested,
      held: rec.held === true,
      metadata: queueMetadata(rec.metadata),
    };
  };
  const queue = (Array.isArray(source.queue) ? source.queue : [])
    .slice(0, 100)
    .map(ticket)
    .filter((item): item is ExecutionTicket => !!item);
  return {
    owner: ticket(source.owner),
    queue,
    queued_count: Number.isFinite(+(source.queued_count as number))
      ? +(source.queued_count as number)
      : Array.isArray(source.queue)
        ? source.queue.length
        : 0,
    active_count: Number.isFinite(+(source.active_count as number))
      ? +(source.active_count as number)
      : source.owner
        ? 1
        : 0,
    closed: !!source.closed,
    close_reason: publicText(source.close_reason, 160),
  };
}

export function sanitizeRecovery(payload: unknown): RecoveryState {
  const wrapped = asRecord(payload);
  const source = asRecord(wrapped.recovery || wrapped.payload || payload || {});
  const generations = asRecord(source.generations);
  const current = asRecord(source.current);
  const candidateJournal = source.log || source.events || current.events;
  const journal = Array.isArray(candidateJournal)
    ? candidateJournal
    : /recovery_log/.test(String(source.type || ""))
      ? [source]
      : [];
  const pythonGen = asRecord(generations.python);
  return {
    status: publicText(source.status || source.state, 48),
    progress: Number.isFinite(+(source.progress as number))
      ? Math.max(0, Math.min(1, +(source.progress as number)))
      : null,
    state_revision: source.state_revision,
    branch_id: publicText(source.branch_id, 96),
    view_only: source.view_only === true,
    trust_state: publicText(source.trust_state, 32),
    explicit_recovery_required: source.explicit_recovery_required === true,
    python_generation_id: publicText(
      source.python_generation_id ||
        pythonGen.generation_id ||
        generations.python,
      96,
    ),
    r_generation_id: publicText(
      source.r_generation_id ||
        asRecord(generations.r).generation_id ||
        generations.r,
      96,
    ),
    message: publicText(
      source.message || source.reason || source.error || current.phase,
      240,
    ),
    log: journal.slice(-50).map((raw) => {
      const item = asRecord(raw);
      return {
        status: publicText(item.status || item.state || item.type, 48),
        message: publicText(
          item.message ||
            item.reason ||
            item.error ||
            [item.phase, item.status].filter(Boolean).join(": "),
          240,
        ),
        at: item.at || item.created_at,
      };
    }),
  };
}

export const RECOVERY_ACTION_IDS = ["restore", "retry", "restart_fresh"] as const;

export function sanitizeRecoveryActions(payload: unknown): RecoveryActions {
  const wrapped = asRecord(payload);
  const source = asRecord(wrapped.recovery || wrapped.payload || payload || {});
  const advertised = new Map(
    (Array.isArray(source.actions) ? source.actions : []).map((item) => {
      const rec = asRecord(item);
      return [String((rec && rec.id) || ""), rec || {}];
    }),
  );
  return {
    root_frame_id: publicText(source.root_frame_id, 96),
    branch_id: publicText(source.branch_id, 96),
    checkpoint_id: publicText(source.checkpoint_id, 96),
    state: publicText(source.state, 48),
    view_only: source.view_only === true,
    trust_state: publicText(source.trust_state, 32),
    explicit_recovery_required: source.explicit_recovery_required === true,
    actions: RECOVERY_ACTION_IDS.map((id) => {
      const item = advertised.get(id);
      return {
        id,
        enabled: !!(item && item.enabled === true),
        reason: publicText(
          item ? item.reason : t("recovery.action.unavailable"),
          240,
        ),
        requires_confirmation: !!(item && item.requires_confirmation === true),
        requires_ticket: !!(item && item.requires_ticket === true),
      };
    }),
  };
}

export function sanitizeRevertPreview(source: unknown): RevertPreview | null {
  if (!source || typeof source !== "object") return null;
  const rec = asRecord(source);
  const workspace = asRecord(rec.workspace);
  const count = (value: unknown) =>
    Array.isArray(value) ? Math.min(value.length, 1000000) : 0;
  const delta = (value: unknown) =>
    Number.isFinite(Number(value))
      ? Math.max(-1000000, Math.min(1000000, Number(value)))
      : 0;
  const setDelta = (value: unknown) => {
    const bag = asRecord(value);
    return {
      added_count: count(bag.added),
      removed_count: count(bag.removed),
    };
  };
  return {
    branch_id: publicText(rec.branch_id, 96),
    current_checkpoint_id: publicText(rec.current_checkpoint_id, 96),
    target_checkpoint_id: publicText(rec.target_checkpoint_id, 96),
    can_apply: !!rec.can_apply,
    messages: { delta: delta(asRecord(rec.messages).delta) },
    notebook: { delta: delta(asRecord(rec.notebook).delta) },
    actions: { delta: delta(asRecord(rec.actions).delta) },
    workspace: {
      writes_count: count(workspace.writes),
      deletes_count: count(workspace.deletes),
      conflicts_count: count(workspace.conflicts),
    },
    artifacts: setDelta(rec.artifacts),
    environment: rec.environment ? { changed: true } : null,
    permissions: rec.permissions ? { changed: true } : null,
  };
}

export function sanitizeBranches(payload: unknown): BranchState {
  const wrapped = asRecord(payload);
  const source = asRecord(wrapped.branch || wrapped.payload || payload || {});
  const capabilities = asRecord(source.capabilities || source.actions);
  const capabilityEnabled = (value: unknown) =>
    value === true ||
    !!(value && typeof value === "object" && asRecord(value).enabled === true);
  const capabilityReason = (value: unknown) =>
    publicText(
      value && typeof value === "object" ? asRecord(value).reason : "",
      200,
    );
  const checkpoints = (items: unknown) =>
    (Array.isArray(items) ? items : []).slice(0, 100).map((item) => {
      const cp = item && typeof item === "object" ? asRecord(item) : {};
      const metadata =
        cp.metadata && typeof cp.metadata === "object"
          ? asRecord(cp.metadata)
          : {};
      return {
        checkpoint_id: publicText(cp.checkpoint_id || cp.id, 96),
        parent_checkpoint_id: publicText(cp.parent_checkpoint_id, 96),
        reason: publicText(cp.reason, 80),
        created_at: cp.created_at,
        message_cursor: cp.message_cursor,
        action_cursor: cp.action_cursor,
        cell_cursor: cp.cell_cursor,
        internal: cp.internal === true || cp.internal === 1,
        source_kind: publicText(cp.source_kind, 24),
        source_id: publicText(cp.source_id, 96),
        requires_kernel_recovery: !!(
          metadata.requires_kernel_recovery || cp.requires_kernel_recovery
        ),
        undo_revert_checkpoint_id: publicText(
          metadata.undo_checkpoint_id ? cp.checkpoint_id || cp.id : "",
          96,
        ),
      };
    });
  const fork = asRecord(capabilities.fork);
  return {
    root_frame_id: publicText(source.root_frame_id, 96),
    branch_id: publicText(source.branch_id || source.current_branch_id, 96),
    capabilities: {
      checkpoint: capabilityEnabled(capabilities.checkpoint),
      fork: capabilityEnabled(capabilities.fork),
      fork_from_cell: capabilityEnabled(fork.fork_from_cell),
      fork_from_message: capabilityEnabled(fork.fork_from_message),
      revert_preview: capabilityEnabled(
        capabilities.revert_preview || capabilities.preview_revert,
      ),
      revert: capabilityEnabled(capabilities.revert),
      activate: capabilityEnabled(capabilities.activate),
      promote: capabilityEnabled(
        capabilities.promote || capabilities.promote_artifact,
      ),
    },
    capability_reasons: {
      checkpoint: capabilityReason(capabilities.checkpoint),
      fork: capabilityReason(capabilities.fork),
      fork_from_cell: publicText(fork.fork_from_cell_reason, 200),
      fork_from_message: publicText(fork.fork_from_message_reason, 200),
      revert_preview: capabilityReason(
        capabilities.revert_preview || capabilities.preview_revert,
      ),
      revert: capabilityReason(capabilities.revert),
      activate: capabilityReason(capabilities.activate),
    },
    branches: (Array.isArray(source.branches) ? source.branches : [])
      .slice(0, 100)
      .map((item) => {
        const branch = item && typeof item === "object" ? asRecord(item) : {};
        return {
          branch_id: publicText(branch.branch_id || branch.id, 96),
          name: publicText(branch.name, 120),
          head_checkpoint_id: publicText(branch.head_checkpoint_id, 96),
          created_at: branch.created_at,
          active: branch.active === true,
          view_only: branch.view_only === true,
          activatable: branch.activatable === true,
          checkpoints: checkpoints(branch.checkpoints),
        };
      }),
    revert_preview: sanitizeRevertPreview(source.revert_preview),
  };
}

/**
 * A revert preview is requested by the client and lives only in the client's
 * branch state, so every projection refresh (sanitizeBranches builds a new
 * state) used to drop it together with its Revert button. Carry it over while
 * it still describes the branch: same branch, and a head that has not moved
 * since the preview was taken (its diff is relative to that head). A refresh
 * that brings its own preview wins.
 */
export function carryRevertPreview(
  previous: BranchState | null | undefined,
  next: BranchState,
): BranchState {
  const preview = previous && previous.revert_preview;
  if (!preview || next.revert_preview) return next;
  if (preview.branch_id && preview.branch_id !== next.branch_id) return next;
  const branch = (next.branches || []).find((item) => item.branch_id === next.branch_id);
  if (!branch) return next;
  const unchanged = preview.current_checkpoint_id
    ? preview.current_checkpoint_id === branch.head_checkpoint_id
    : (branch.checkpoints || []).some(
        (checkpoint) => checkpoint.checkpoint_id === preview.target_checkpoint_id,
      );
  return unchanged ? { ...next, revert_preview: preview } : next;
}

/** Why a switch takes a checkpoint: of the branch it leaves, and of the one it opens. */
const SWITCH_REASONS = new Set(["branch_left", "branch_opened"]);

export function branchUndoFromProjection(state: BranchState | null): BranchUndo | null {
  if (!state || !state.branch_id || !state.capabilities || state.capabilities.revert !== true)
    return null;
  const branch = (state.branches || []).find(
    (item) => item.branch_id === state.branch_id,
  );
  const listed = new Map(
    ((branch && branch.checkpoints) || []).map((item) => [item.checkpoint_id, item]),
  );
  let checkpoint = branch && listed.get(branch.head_checkpoint_id);
  // They record the branch as it is, and take nothing back: the revert before
  // them can be undone as if the person had never left.
  while (checkpoint && SWITCH_REASONS.has(checkpoint.reason)) {
    listed.delete(checkpoint.checkpoint_id);
    checkpoint = listed.get(checkpoint.parent_checkpoint_id);
  }
  return checkpoint && checkpoint.undo_revert_checkpoint_id
    ? {
        branch_id: state.branch_id,
        revert_checkpoint_id: checkpoint.undo_revert_checkpoint_id,
      }
    : null;
}

export function sanitizeRevertMutationResult(
  source: unknown,
): RevertMutationResult {
  const rec = asRecord(source);
  const checkpoint = asRecord(rec.checkpoint);
  return {
    ok: !!(source && rec.ok === true),
    branch_id: publicText(checkpoint.branch_id, 96),
    revert_checkpoint_id: publicText(checkpoint.checkpoint_id, 96),
    requires_kernel_recovery: !!(source && rec.requires_kernel_recovery === true),
  };
}

export function sanitizeVariableInspection(
  payload: unknown,
  frameId: string,
  language: string,
): {
  available: boolean;
  root_frame_id: string;
  branch_id: string;
  language: string;
  state: string;
  generation_id: string;
  state_revision: number;
  variables: Array<Record<string, unknown>>;
  truncated: boolean;
  reason: string;
} {
  const source = payload && typeof payload === "object" ? asRecord(payload) : {};
  const allowedStates = [
    "active",
    "busy",
    "ended",
    "not_started",
    "restoring",
    "unsupported",
    "failed",
  ];
  const state = allowedStates.includes(String(source.state || ""))
    ? String(source.state)
    : "failed";
  const storedBranch = asRecord(branchState.value).branch_id;
  const activeBranch = publicText(storedBranch, 96) || frameId;
  const exactScope =
    publicText(source.root_frame_id, 96) === frameId &&
    publicText(source.branch_id, 96) === activeBranch &&
    source.language === language;
  const primitive = (value: unknown) => {
    if (value === null || typeof value === "boolean") return value;
    if (typeof value === "number" && Number.isFinite(value)) return value;
    if (typeof value === "string") return publicText(value, 240);
    return undefined;
  };
  const variables = (Array.isArray(source.variables) ? source.variables : [])
    .slice(0, 500)
    .map((raw) => {
      const item = raw && typeof raw === "object" ? asRecord(raw) : {};
      const safe: Record<string, unknown> = {
        name: publicText(item.name, 160),
        type: publicText(item.type, 160),
      };
      const kind = publicText(item.kind, 32);
      if (kind) safe.kind = kind;
      if (Number.isSafeInteger(item.length) && (item.length as number) >= 0)
        safe.length = Math.min(item.length as number, 1000000000000);
      const preview = primitive(item.preview);
      if (preview !== undefined) safe.preview = preview;
      const fingerprint = publicText(item.fingerprint, 128).toLowerCase();
      if (/^[a-f0-9]{8,128}$/.test(fingerprint)) safe.fingerprint = fingerprint;
      // A table's shape and first column labels (NB-3).
      for (const key of ["rows", "columns"] as const) {
        const count = item[key];
        if (Number.isSafeInteger(count) && (count as number) >= 0) safe[key] = count;
      }
      if (Array.isArray(item.column_names))
        safe.column_names = publicList(item.column_names, 20, 80);
      return safe;
    })
    .filter((item) => item.name && item.type);
  const available = !!(
    source.available === true &&
    exactScope &&
    state === "active"
  );
  return {
    available,
    root_frame_id: exactScope ? frameId : "",
    branch_id: exactScope ? activeBranch : "",
    language,
    state: exactScope ? state : "failed",
    generation_id: publicText(source.generation_id, 96),
    state_revision:
      Number.isSafeInteger(source.state_revision) &&
      (source.state_revision as number) >= 0
        ? (source.state_revision as number)
        : 0,
    variables: available ? variables : [],
    truncated: available && !!source.truncated,
    reason: publicText(source.reason, 200),
  };
}

export function sanitizeContext(payload: unknown): ContextState {
  const wrapped = asRecord(payload);
  const source = asRecord(wrapped.context || wrapped.payload || payload || {});
  const layers = source.layers || source.segments || source.composition || [];
  const history = Array.isArray(source.compaction_history)
    ? source.compaction_history
    : [];
  return {
    token_count: Number.isFinite(+(source.token_count as number))
      ? +(source.token_count as number)
      : null,
    token_limit: Number.isFinite(+(source.token_limit as number))
      ? +(source.token_limit as number)
      : null,
    output_reserve: Number.isFinite(+(source.output_reserve as number))
      ? +(source.output_reserve as number)
      : null,
    message_count: Number.isFinite(+(source.message_count as number))
      ? +(source.message_count as number)
      : null,
    compaction_count: Number.isFinite(+(source.compaction_count as number))
      ? Math.max(0, +(source.compaction_count as number))
      : history.length,
    handoff: !!(source.handoff || source.handoff_id),
    compressed: !!(source.compressed || source.compaction_count),
    layers: (Array.isArray(layers) ? layers : []).slice(0, 100).map((raw) => {
      const layer = asRecord(raw);
      return {
        name: publicText(layer.name || layer.kind || layer.type, 120),
        kind: publicText(layer.kind || layer.type, 64),
        token_count: Number.isFinite(+(layer.token_count as number))
          ? +(layer.token_count as number)
          : null,
        status: publicText(layer.status, 48),
        compressed: !!layer.compressed,
      };
    }),
    omitted: (Array.isArray(source.omitted) ? source.omitted : [])
      .slice(0, 20)
      .map((raw) => {
        const item = asRecord(raw);
        return {
          kind: publicText(item && item.kind, 48),
          count: Math.max(0, Number(item && item.count) || 0),
          reasons: (
            Array.isArray(item && item.reasons) ? (item.reasons as unknown[]) : []
          )
            .slice(0, 8)
            .map((r) => {
              const rec = asRecord(r);
              return {
                reason: publicText(rec && rec.reason, 48),
                count: Math.max(0, Number(rec && rec.count) || 0),
              };
            }),
        };
      }),
    compaction_history: history.slice(0, 50).map((raw) => {
      const item = asRecord(raw);
      return {
        archive_id: publicText(item && item.archive_id, 120),
        branch_id: publicText(item && item.branch_id, 120),
        generation_id: publicText(item && item.generation_id, 120),
        created_at: Number(item.created_at) || 0,
        message_count: Number.isFinite(+(item.message_count as number))
          ? Math.max(0, +(item.message_count as number))
          : 0,
        tokens_before: Number.isFinite(+(item.tokens_before as number))
          ? Math.max(0, +(item.tokens_before as number))
          : 0,
        tokens_after: Number.isFinite(+(item.tokens_after as number))
          ? Math.max(0, +(item.tokens_after as number))
          : 0,
        artifact_count: Array.isArray(item && item.artifact_refs)
          ? Math.min((item.artifact_refs as unknown[]).length, 100)
          : 0,
      };
    }),
  };
}

export function sanitizeSecurity(payload: unknown): SecurityState {
  const wrapped = asRecord(payload);
  const source = asRecord(wrapped.security || wrapped.payload || payload || {});
  const sandbox = asRecord(
    source.sandbox ||
      source.kernel_sandbox ||
      (/sandbox/.test(String(source.type || "")) ? source : {}),
  );
  const permission = asRecord(source.permission || source.permissions);
  return {
    sandbox: {
      state: publicText(sandbox.state || sandbox.status, 48),
      mode: publicText(sandbox.mode, 32),
      backend: publicText(sandbox.backend, 64),
      enforced: !!sandbox.enforced,
      self_test_passed: sandbox.self_test_passed === true,
      network_policy: publicText(sandbox.network_policy, 64),
      egress_proxy: publicText(sandbox.egress_proxy, 32),
      detail: publicText(sandbox.detail || sandbox.warning, 500),
      generation_ended: !!sandbox.generation_ended,
      runtimes: (Array.isArray(sandbox.runtimes) ? sandbox.runtimes : [])
        .slice(0, 2)
        .map((raw) => {
          const runtime = asRecord(raw);
          return {
            language: publicText(runtime.language, 16),
            source: publicText(runtime.source, 32),
            generation_state: publicText(runtime.generation_state, 48),
            generation_ended: !!runtime.generation_ended,
            generation_ended_reason: publicText(
              runtime.generation_ended_reason,
              80,
            ),
          };
        }),
    },
    permission: {
      mode: publicText(permission.mode || permission.policy, 48),
      pending_count: Number.isFinite(+(permission.pending_count as number))
        ? +(permission.pending_count as number)
        : 0,
      unattended: publicText(permission.unattended, 48),
    },
  };
}

const EVIDENCE_VERDICTS = new Set([
  "verified_version_and_producer",
  "insufficient_evidence",
]);
const EVIDENCE_REASONS = new Set([
  "other_frame",
  "no_checksum",
  "no_snapshot",
  "snapshot_missing",
  "size_mismatch",
  "cell_not_recorded",
  "cell_failed",
  "cell_other_frame",
  "no_cell_receipt",
]);
const EVIDENCE_CELL_STATUS = new Set(["ok", "error", "interrupted"]);
const EVIDENCE_CAPTURE_KIND = new Set([
  "version_created",
  "same_cell_merge",
  "head_checksum_reused",
]);
const EVIDENCE_SHA256 = /^[0-9a-f]{64}$/;

function evidenceCount(value: unknown, fallback: number): number {
  const number = typeof value === "number" ? value : Number.NaN;
  if (!Number.isSafeInteger(number) || number < 0) return fallback;
  return Math.min(number, 1000000);
}

function sanitizeEvidenceItem(raw: unknown): ArtifactEvidenceItem | null {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return null;
  const item = raw as Record<string, unknown>;
  if (typeof item.verdict !== "string" || !EVIDENCE_VERDICTS.has(item.verdict)) {
    return null;
  }
  const checksum =
    typeof item.checksum === "string" && EVIDENCE_SHA256.test(item.checksum)
      ? item.checksum
      : null;
  const reasons = (Array.isArray(item.reasons) ? item.reasons : [])
    .filter((reason): reason is string => typeof reason === "string" && EVIDENCE_REASONS.has(reason))
    .slice(0, 4);
  const cellStatus =
    typeof item.cell_status === "string" && EVIDENCE_CELL_STATUS.has(item.cell_status)
      ? (item.cell_status as ArtifactEvidenceItem["cell_status"])
      : null;
  const captureKind =
    typeof item.capture_kind === "string" && EVIDENCE_CAPTURE_KIND.has(item.capture_kind)
      ? (item.capture_kind as ArtifactEvidenceItem["capture_kind"])
      : null;
  const versionId = typeof item.version_id === "string" ? item.version_id.trim() : "";
  if (!versionId) return null;
  const size =
    typeof item.size_bytes === "number" &&
    Number.isInteger(item.size_bytes) &&
    item.size_bytes >= 0
      ? item.size_bytes
      : null;
  let verdict = item.verdict as ArtifactEvidenceItem["verdict"];
  let keptReasons = reasons;
  if (verdict === "verified_version_and_producer" && checksum === null) {
    verdict = "insufficient_evidence";
    if (!keptReasons.includes("no_checksum")) {
      keptReasons = ["no_checksum", ...keptReasons].slice(0, 4);
    }
  }
  return {
    filename: publicText(item.filename, 200),
    artifact_id: publicText(item.artifact_id, 200),
    version_id: publicText(versionId, 200),
    checksum,
    size_bytes: size,
    capture_kind: captureKind,
    producing_cell_id:
      typeof item.producing_cell_id === "string" && item.producing_cell_id
        ? publicText(item.producing_cell_id, 200)
        : null,
    cell_status: cellStatus,
    verdict,
    reasons: keptReasons,
  };
}

export function sanitizeArtifactEvidence(raw: unknown): ArtifactEvidence | undefined {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return undefined;
  const record = raw as Record<string, unknown>;
  if (record.scope !== "version_and_producer") return undefined;
  const items = (Array.isArray(record.items) ? record.items : [])
    .slice(0, 12)
    .map(sanitizeEvidenceItem)
    .filter((item): item is ArtifactEvidenceItem => item != null);
  const evidence: ArtifactEvidence = {
    scope: "version_and_producer",
    items,
    total: Math.max(evidenceCount(record.total, items.length), items.length),
    truncated: record.truncated === true,
  };
  if (record.unavailable === true) evidence.unavailable = true;
  if (typeof record.checked_at === "number" && Number.isFinite(record.checked_at)) {
    evidence.checked_at = record.checked_at;
  }
  return evidence;
}

export function sanitizeDelegations(payload: unknown): DelegationState {
  const wrapped = asRecord(payload);
  const source = asRecord(
    wrapped.delegation || wrapped.payload || payload || {},
  );
  const count = (value: unknown) =>
    Number.isSafeInteger(+((value as number) ?? NaN)) &&
    +((value as number) ?? NaN) >= 0
      ? Math.min(+((value as number) ?? 0), 1000000)
      : 0;
  const budgetSource =
    source.budget && typeof source.budget === "object"
      ? asRecord(source.budget)
      : null;
  const budget = budgetSource
    ? {
        limit: count(budgetSource.limit),
        spawned: count(budgetSource.spawned),
        active: count(budgetSource.active),
        remaining: count(budgetSource.remaining),
      }
    : null;
  const children = (Array.isArray(source.children) ? source.children : [])
    .slice(0, 1000)
    .map((raw) => {
      const item = raw && typeof raw === "object" ? asRecord(raw) : {};
      const progress =
        item.progress && typeof item.progress === "object"
          ? asRecord(item.progress)
          : {};
      const steering =
        item.steering && typeof item.steering === "object"
          ? asRecord(item.steering)
          : {};
      const overrides =
        item.overrides && typeof item.overrides === "object"
          ? asRecord(item.overrides)
          : {};
      const child: DelegationChild = {
        child_id: publicText(item.child_id, 96),
        parent_child_id: publicText(item.parent_child_id, 96),
        frame_id: publicText(item.frame_id, 96),
        name: publicText(item.name, 160),
        status: publicText(item.status, 32),
        depth: Math.min(count(item.depth), 16),
        task_status: publicText(item.task_status, 32),
        stop_reason: publicText(item.stop_reason, 160),
        error: publicText(item.error, 240),
        created_at: item.created_at,
        started_at: item.started_at,
        finished_at: item.finished_at,
        progress: {
          turn_boundary: count(progress.turn_boundary),
          max_turns: count(progress.max_turns) || null,
        },
        steering: {
          queued: count(steering.queued),
          delivered: count(steering.delivered),
          discarded: count(steering.discarded),
        },
        overrides: {
          model: publicText(overrides.model, 120),
          steps: count(overrides.steps) || null,
          permission_count: Array.isArray(overrides.permissions)
            ? Math.min((overrides.permissions as unknown[]).length, 100)
            : 0,
          capability_count: Array.isArray(overrides.capabilities)
            ? Math.min((overrides.capabilities as unknown[]).length, 100)
            : 0,
        },
      };
      if (Object.prototype.hasOwnProperty.call(item, "artifact_evidence")) {
        const evidence = sanitizeArtifactEvidence(item.artifact_evidence);
        if (evidence) child.artifact_evidence = evidence;
      }
      return child;
    })
    .filter((item) => item.child_id);
  return {
    root_frame_id: publicText(source.root_frame_id, 96),
    initialized: source.initialized === true,
    budget,
    stats:
      source.stats && typeof source.stats === "object"
        ? {
            total: count(asRecord(source.stats).total),
            pending: count(asRecord(source.stats).pending),
            running: count(asRecord(source.stats).running),
            done: count(asRecord(source.stats).done),
            failed: count(asRecord(source.stats).failed),
            stopped: count(asRecord(source.stats).stopped),
          }
        : {
            total: children.length,
            pending: 0,
            running: 0,
            done: 0,
            failed: 0,
            stopped: 0,
          },
    children,
  };
}

const COMPUTE_TASK_PAGE_LIMIT = 200;
/**
 * The server mints the cursor as unpadded base64url. It is opaque and sent back
 * verbatim, so it is validated rather than scrubbed: rewriting or clipping it
 * (as display text would be) turns the next page into `400 invalid_cursor`.
 */
const COMPUTE_CURSOR = /^[A-Za-z0-9_-]{1,512}$/;

/**
 * A same-owner total is optional. `undefined` is "this service did not say",
 * which is not the same as zero and must not become one downstream.
 */
function optionalCount(value: unknown): number | undefined {
  if (typeof value !== "number" || !Number.isFinite(value)) return undefined;
  return Math.max(0, Math.floor(value));
}

/** What a stop writes on a job that it ended with its sandbox, because it is still worth knowing. */
const BY_THE_STOP = [
  "the provider did not answer whether this job had already ended",
  "uploading its files used up the lifetime of the sandbox",
];

function sanitizeComputeTask(raw: unknown): ComputeTask {
  const task = asRecord(raw);
  const outputs = asRecord(task.outputs);
  // What ended these is in `termination_reason`. A `reason` beside it is from
  // before, such as a submit that got no answer, or the stop itself has written it.
  const released =
    (task.termination_reason === "handle_closed" || task.termination_reason === "sandbox_destroyed") &&
    !BY_THE_STOP.some((start) => String(task.reason ?? "").startsWith(start));
  return {
    job_id: publicText(task.job_id, 120),
    provider: publicText(task.provider, 64),
    status: publicText(task.status, 32) || "unknown",
    reason: publicText((!released && task.reason) || task.termination_reason, 500),
    live: !!task.live,
    terminal: !!task.terminal,
    updated_at: Number(task.updated_at) || 0,
    outputs: {
      file_count: Math.max(0, Number(outputs.file_count) || 0),
      total_bytes: Math.max(0, Number(outputs.total_bytes) || 0),
    },
  };
}

/** The states a remote job ends in. The service never moves a job out of one. */
const COMPUTE_ENDED: ReadonlySet<string> = new Set([
  "succeeded",
  "failed",
  "timed_out",
  "cancelled",
]);
/** The states in which a job may still be running, and so still be billed. */
const COMPUTE_IN_FLIGHT: ReadonlySet<string> = new Set([
  "queued",
  "staging",
  "submitted",
  "running",
  "unknown",
]);

/** Whether the record says how the job ended. `unknown` does not. */
export function computeTaskEnded(task: ComputeTask): boolean {
  return COMPUTE_ENDED.has(task.status);
}

/**
 * The job in the answer to a refresh or a cancel, or `null` when the answer
 * proves nothing about `jobId`: it is about another job, or its state is
 * missing or not one this page knows. A caller with `null` must not change
 * the row or say how the job is doing.
 */
export function computeTaskAnswer(raw: unknown, jobId: string): ComputeTask | null {
  const source = asRecord(raw);
  const status = typeof source.status === "string" ? source.status : "";
  const ended = COMPUTE_ENDED.has(status);
  if (!jobId || source.job_id !== jobId || !(ended || COMPUTE_IN_FLIGHT.has(status))) return null;
  return { ...sanitizeComputeTask(source), live: !ended, terminal: ended };
}

/** The listing inside an answer; a wrapping service puts it under `payload`. */
function computeTasksSource(payload: unknown): Record<string, unknown> {
  const wrapped = asRecord(payload);
  return asRecord(wrapped.tasks ? payload : wrapped.payload || payload || {});
}

export function sanitizeComputeTasks(payload: unknown): ComputeTasks {
  const source = computeTasksSource(payload);
  const tasks = Array.isArray(source.tasks) ? source.tasks : [];
  const cursor =
    typeof source.next_cursor === "string" && COMPUTE_CURSOR.test(source.next_cursor)
      ? source.next_cursor
      : "";
  return {
    polled: !!source.polled,
    live_count: Math.max(0, Math.floor(Number(source.live_count) || 0)),
    total_live_count: optionalCount(source.total_live_count),
    has_more: source.has_more === true,
    next_cursor: cursor || null,
    tasks: tasks.slice(0, COMPUTE_TASK_PAGE_LIMIT).map(sanitizeComputeTask),
  };
}

/**
 * One page of the listing, or `null` when the answer holds no list. That is a
 * failed read: shown as an empty list, it would hide a job that is being
 * billed. `whole` means the service said that nothing follows this page; a
 * service without paging fields never says so.
 */
export function readComputeTaskPage(
  payload: unknown,
): { page: ComputeTasks; whole: boolean } | null {
  const source = computeTasksSource(payload);
  if (!Array.isArray(source.tasks)) return null;
  return {
    page: sanitizeComputeTasks(payload),
    whole: source.has_more === false && !source.next_cursor,
  };
}

/**
 * Which of two copies of one job to show. The copy asked for later is newer,
 * unless something was written while it was on its way (`overlapped`). Then a
 * job that has ended stays ended, whatever the slower answer says; otherwise
 * the record's own update time decides, and a tie keeps what is shown.
 */
function newerComputeTask(
  held: ComputeTask,
  next: ComputeTask,
  overlapped: boolean,
): ComputeTask {
  if (!overlapped) return next;
  const ended = computeTaskEnded(held);
  if (ended !== computeTaskEnded(next)) return ended ? held : next;
  return next.updated_at <= held.updated_at ? held : next;
}

function liveComputeTasks(tasks: ComputeTask[]): number {
  return tasks.filter((task) => task.live).length;
}

/**
 * Put one answered job into the pages already loaded, on whichever page its
 * row is. The loaded rows are counted again; the session's total stays the
 * service's own number. Nothing changes (the same object comes back) when the
 * job is not loaded or its row already shows something newer.
 */
export function updateComputeTask(
  held: ComputeTasks,
  task: ComputeTask,
  overlapped: boolean,
): ComputeTasks {
  const at = held.tasks.findIndex((row) => row.job_id === task.job_id);
  const row = held.tasks[at];
  const next = row && newerComputeTask(row, task, overlapped);
  if (!next || next === row) return held;
  const tasks = held.tasks.slice();
  tasks[at] = next;
  return { ...held, live_count: liveComputeTasks(tasks), tasks };
}

/**
 * Append a next page to the page already held. The later page is the newer
 * observation of a repeated job, so it replaces the earlier copy in place,
 * except as `newerComputeTask` says. The page-scoped `live_count` is
 * recomputed over what is loaded, while the same-owner total and the cursor
 * come from the newest response (falling back to the held total only when the
 * newer page omitted it).
 */
export function mergeComputeTaskPages(
  previous: ComputeTasks | null,
  next: ComputeTasks,
  overlapped = false,
): ComputeTasks {
  const tasks: ComputeTask[] = previous ? previous.tasks.slice() : [];
  const index = new Map<string, number>();
  tasks.forEach((task, position) => {
    // A row with no job id cannot be a stable identity; do not collapse two
    // malformed rows into one.
    if (task.job_id) index.set(task.job_id, position);
  });
  for (const task of next.tasks) {
    const at = task.job_id ? index.get(task.job_id) : undefined;
    const held = at == null ? undefined : tasks[at];
    if (at == null || !held) {
      if (task.job_id) index.set(task.job_id, tasks.length);
      tasks.push(task);
    } else {
      tasks[at] = newerComputeTask(held, task, overlapped);
    }
  }
  return {
    polled: next.polled,
    live_count: liveComputeTasks(tasks),
    total_live_count:
      next.total_live_count !== undefined
        ? next.total_live_count
        : previous?.total_live_count,
    has_more: next.has_more,
    next_cursor: next.next_cursor,
    tasks,
  };
}

/**
 * Re-read the first page under pages a "load more" already appended. The new
 * first page leads (it is the newer observation of its rows and holds any job
 * recorded since); the older appended rows follow in their held order. The
 * position stays the deepest one already reached, so the next "load more"
 * continues after the last row shown rather than repeating page two.
 *
 * With `onePage` there are no pages below to keep: only the new rows stay,
 * and the position is the new page's own.
 */
export function refreshFirstComputeTaskPage(
  held: ComputeTasks,
  first: ComputeTasks,
  { onePage = false, overlapped = false } = {},
): ComputeTasks {
  const shown = new Map(held.tasks.map((task) => [task.job_id, task]));
  const rows = first.tasks.map((task) => {
    const before = task.job_id ? shown.get(task.job_id) : undefined;
    return before ? newerComputeTask(before, task, overlapped) : task;
  });
  if (onePage) return { ...first, live_count: liveComputeTasks(rows), tasks: rows };
  const seen = new Set(rows.map((task) => task.job_id).filter(Boolean));
  const tasks = [
    ...rows,
    ...held.tasks.filter((task) => !task.job_id || !seen.has(task.job_id)),
  ];
  return {
    polled: first.polled,
    live_count: liveComputeTasks(tasks),
    total_live_count:
      first.total_live_count !== undefined
        ? first.total_live_count
        : held.total_live_count,
    has_more: held.has_more,
    next_cursor: held.next_cursor,
    tasks,
  };
}
