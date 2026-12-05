import { useEffect, useState } from "preact/hooks";
import { ot } from "../../features/onboarding/copy";
import {
  provisionError,
  provisionHeadline,
  provisionResultLines,
  provisionStatus,
  startProvision,
  watchProvision,
  type ProvisionStatus,
} from "../../features/onboarding/provision";
import "./provision.css";

/**
 * G-16 / G-25: the one-click build of the managed environments, its progress,
 * the failing command's last lines and a retry. The first-run step and
 * Settings → Compute show it in the environment card; the R row in Settings
 * shows it for `r` alone. The job is the daemon's, so a reload shows the same
 * state.
 */
export function ProvisionPanel({
  environments,
  repair = false,
  canBuild = true,
  offerStart = true,
  label,
  compact = false,
  onFinished,
}: {
  environments: string[];
  repair?: boolean;
  /** False for a team member: the build is an administrator's. */
  canBuild?: boolean;
  /** Whether to offer the button when no job is running (readiness says a gap). */
  offerStart?: boolean;
  label?: string;
  /** A second place on the page (the R row): button and state, no log. */
  compact?: boolean;
  onFinished?: (status: ProvisionStatus) => void;
}) {
  const [starting, setStarting] = useState(false);
  useEffect(() => watchProvision(onFinished), []);
  const job = provisionStatus.value;
  const error = provisionError.value;
  const running = !!(job && job.running);
  // H-53: a failed job retries from a panel that builds what it built, so
  // a failed deep-learning add-on never offers to rebuild Python and R.
  const mine = !!job && job.environments.some((name) => environments.includes(name));
  // R1-UIC-2: and only that panel reports how it ended. A running job still
  // names itself in the other one, which says why it offers no button.
  const status = mine ? job : null;
  const headline = provisionHeadline(mine || running ? job : null);
  const results = compact ? [] : provisionResultLines(status);
  const failed = mine && !!status && (status.state === "failed" || status.state === "interrupted");
  const showStart = canBuild && !running && (offerStart || failed);
  const buttonLabel =
    failed && !compact
      ? ot("onboarding.env.buildRetry")
      : label || ot(repair ? "onboarding.env.buildRepair" : "onboarding.env.build");
  if (!headline && !showStart && !error && !(offerStart && !canBuild)) return null;
  return (
    <div class="env-provision" data-env-provision={status ? status.state : "idle"}>
      {showStart ? (
        <div class="env-provision-start">
          <button
            type="button"
            class="solid-btn small"
            disabled={starting}
            onClick={async () => {
              if (starting) return;
              setStarting(true);
              await startProvision(environments, repair);
              setStarting(false);
            }}
          >
            {buttonLabel}
          </button>
          <div class="env-provision-what">{ot("onboarding.env.buildWhat")}</div>
        </div>
      ) : offerStart && !canBuild && !running ? (
        <div class="env-provision-what">{ot("onboarding.env.buildAdminOnly")}</div>
      ) : null}
      {headline ? (
        <div
          class={"env-provision-state" + (failed ? " error" : "")}
          role={failed ? "alert" : "status"}
          aria-live="polite"
        >
          {headline}
        </div>
      ) : null}
      {failed && status && status.error && !headline.includes(status.error) ? (
        // A worded reason ("micromamba did not match its checksum") keeps the
        // daemon's own detail beside it.
        <div class="env-provision-what">{status.error}</div>
      ) : null}
      {results.length ? (
        <ul class="env-provision-results">
          {results.map((line) => (
            <li key={line}>{line}</li>
          ))}
        </ul>
      ) : null}
      {!compact && failed && status && status.error_tail.length ? (
        <div class="env-provision-tail">
          <div class="env-provision-label">{ot("onboarding.env.buildFailTail")}</div>
          <pre>{status.error_tail.join("\n")}</pre>
        </div>
      ) : null}
      {!compact && status && status.log_tail.length ? (
        <details class="env-provision-log" open={running}>
          <summary>{ot("onboarding.env.buildLog")}</summary>
          <pre>{status.log_tail.join("\n")}</pre>
        </details>
      ) : null}
      {error ? (
        <div class="env-provision-state error" role="alert">
          {error}
        </div>
      ) : null}
    </div>
  );
}
