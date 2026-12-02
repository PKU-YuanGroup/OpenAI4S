import type { ComponentChildren } from "preact";
import { useEffect, useState } from "preact/hooks";
import { t } from "../../i18n";
import { copyFailedText, copyText } from "../../features/chrome/clipboard";
import { localClock } from "../../features/chrome/dom";
import type { StandardReadiness } from "../../features/customize/environment";
import { hint } from "../../features/customize/host";
import { ot } from "../../features/onboarding/copy";
import { OPTIONAL_ENVIRONMENTS } from "../../features/onboarding/provision";
import type { OnboardingNetwork, OnboardingStatus } from "../../features/onboarding/status";
import { ProvisionPanel } from "./ProvisionPanel";

export function CopyCommand({ item }: { item: { command: string; label: string } }) {
  const [copied, setCopied] = useState(false);
  useEffect(() => {
    if (!copied) return;
    const timer = setTimeout(() => setCopied(false), 1200);
    return () => clearTimeout(timer);
  }, [copied]);
  return (
    <div class="standard-readiness-command">
      <code aria-label={item.label || undefined}>{item.command}</code>
      <button
        type="button"
        class="outline-btn small"
        onClick={async () => {
          if (await copyText(item.command)) {
            setCopied(true);
            hint(t("environment.readiness.copied"));
          } else {
            hint(copyFailedText(), true);
          }
        }}
      >
        {copied ? t("code.copied") : t("environment.readiness.copy")}
      </button>
    </div>
  );
}

/** What builds a missing managed environment (`doctor.MISSING_ENVIRONMENTS_REMEDY`). */
const SETUP_COMMAND = "openai4s setup";

/** The card's one-line state, without "standard profile" or "readiness" jargon. */
function environmentSummary(readiness: StandardReadiness): string {
  if (readiness.ready) return ot("onboarding.env.state.ready");
  if (
    readiness.state === "needs_setup" ||
    readiness.state === "needs_repair" ||
    readiness.state === "runtime_mismatch"
  ) {
    return ot("onboarding.env.state." + readiness.state);
  }
  return ot("onboarding.env.state.unavailable");
}

/** A standard environment's name with what it is: "python" alone read as "your Python". */
function environmentLabel(name: string): string {
  const key = "onboarding.env.name." + name;
  const label = ot(key);
  return label === key ? name : label;
}

/**
 * The standard-profile readiness card: first-run setup shows it, and so does
 * Settings -> Compute, which adds a Refresh `action` to its head.
 *
 * An environment that does not exist yet is listed once, with what it is.
 * Its whole manifest used to be listed again as "packages missing from
 * python", which read as numpy and pandas missing from the Python the
 * sessions run on (the daemon's own, where they are installed), and nothing
 * said whether any of it mattered.
 */
/** The standard environments a build should cover: the ones with a gap, else both. */
export function environmentsToBuild(readiness: StandardReadiness): string[] {
  const gaps = ["python", "r"].filter(
    (name) =>
      readiness.missing_environments.includes(name) ||
      (readiness.missing_packages[name] || []).length > 0,
  );
  return gaps.length ? gaps : ["python", "r"];
}

export function EnvironmentCard({
  readiness,
  action,
  canBuild = true,
  onBuilt,
}: {
  readiness: StandardReadiness;
  action?: ComponentChildren;
  /** False for a team member: building is an administrator's action. */
  canBuild?: boolean;
  /** Re-read readiness once a build started here (or elsewhere) ends. */
  onBuilt?: () => void;
}) {
  const absent = readiness.missing_environments;
  const mismatched = readiness.runtime_mismatch || [];
  const gap = readiness.state === "needs_setup" || readiness.state === "needs_repair";
  return (
    <section class={"standard-readiness-card state-" + readiness.state}>
      <div class="standard-readiness-head">
        <div>
          <div class="standard-readiness-title">{ot("onboarding.env.title")}</div>
          <div class="standard-readiness-summary">{environmentSummary(readiness)}</div>
        </div>
        {action}
      </div>
      {absent.length ? (
        <div class="standard-readiness-gap">
          <div class="standard-readiness-label">{ot("onboarding.env.missing")}</div>
          <ul>
            {absent.map((name) => (
              <li key={name}>{environmentLabel(name)}</li>
            ))}
          </ul>
        </div>
      ) : null}
      {/* H-52: its own state and words; never "packages missing", never a rebuild. */}
      {mismatched.length ? (
        <div class="standard-readiness-gap" data-runtime-mismatch="">
          <ul>
            {mismatched.map((name) => (
              <li key={name}>
                {ot("onboarding.env.runtimeMismatch", name, name === "r" ? "R (Rscript)" : "Python")}
              </li>
            ))}
          </ul>
          <div class="standard-readiness-explicit">{ot("onboarding.env.runtimeMismatchWhat")}</div>
        </div>
      ) : null}
      {Object.entries(readiness.missing_packages).map(([environment, packages]) =>
        packages.length && !absent.includes(environment) ? (
          <div class="standard-readiness-gap" key={environment}>
            <div class="standard-readiness-label">
              {ot("onboarding.env.missingPackages", environment)}
            </div>
            <ul class="standard-readiness-packages">
              {packages.map((packageName) => (
                <li key={packageName}>{packageName}</li>
              ))}
            </ul>
          </div>
        ) : null,
      )}
      {/* G-16: one click builds them; the terminal command stays below. */}
      <ProvisionPanel
        environments={environmentsToBuild(readiness)}
        repair={readiness.state === "needs_repair"}
        offerStart={gap}
        canBuild={canBuild}
        onFinished={onBuilt ? () => onBuilt() : undefined}
      />
      {/* H-53: opt-in, once Python and R are ready; nothing downloads until Add. */}
      {readiness.ready ? (
        <div class="standard-readiness-gap" data-optional-environment="deep-learning">
          <div class="standard-readiness-label">{ot("onboarding.env.dl.title")}</div>
          <div class="standard-readiness-explicit">{ot("onboarding.env.dl.what")}</div>
          {/* R1-UIC-9: not `compact` (a second place for a job another panel
              reports): no other panel reports this one's job, so a failed
              build shows its failing lines, its log and "Try again" here. */}
          <ProvisionPanel
            environments={[...OPTIONAL_ENVIRONMENTS]}
            label={ot("onboarding.env.dl.add")}
            canBuild={canBuild}
          />
        </div>
      ) : null}
      {readiness.ready ? null : (
        // The terminal step stays as the alternative to the button above.
        // FR-3: one instruction wherever environments are missing -- the CLI
        // banner's and `doctor`'s; the daemon's generation-repair commands
        // (`env plan` / `env apply`) are not a second path here.
        <details class="standard-readiness-remediation" data-readiness-commands="">
          <summary>{ot("onboarding.env.showCommand")}</summary>
          <div class="standard-readiness-explicit" data-readiness-optional="">
            {ot("onboarding.env.optional")}
          </div>
          {readiness.remediation ? (
            <div class="standard-readiness-label">{ot("onboarding.env.remediation")}</div>
          ) : null}
          {readiness.remediation && absent.length ? (
            <>
              <div class="standard-readiness-explicit">{t("environment.readiness.explicitOnly")}</div>
              <CopyCommand item={{ command: SETUP_COMMAND, label: "" }} />
              <div class="standard-readiness-explicit">{ot("onboarding.env.notOnPath")}</div>
            </>
          ) : null}
        </details>
      )}
    </section>
  );
}

/** `platform.system()` as people name it. */
function systemName(platform: string): string {
  if (platform === "Darwin") return "macOS";
  return platform || "—";
}

/**
 * Network access in two parts that work differently (ENV-3): requests the app
 * makes for the agent (web search, web pages, science databases), which the
 * Settings switch and the domain limit govern, and code running in cells,
 * which the kernel sandbox blocks by default. "Allow network: yes · egress:
 * off · Contacted anyone: no" named the flags, not what they do.
 */
function NetworkCard({
  network,
  platform,
  nativeRuntime,
}: {
  network: OnboardingNetwork;
  platform: string;
  nativeRuntime: boolean;
}) {
  return (
    <section class="standard-readiness-card" data-onboarding-network="">
      <div class="standard-readiness-title">{ot("onboarding.readiness.network")}</div>
      <div class="ds" data-network="app">
        {ot(
          "onboarding.readiness.appNetwork",
          network.allow_network
            ? ot("onboarding.readiness.appNetworkOn")
            : ot("onboarding.readiness.appNetworkOff"),
        )}
      </div>
      <div class="ds">
        {ot("onboarding.readiness.platform", systemName(platform))} ·{" "}
        {nativeRuntime ? ot("onboarding.readiness.runtimeYes") : ot("onboarding.readiness.runtimeNo")}
      </div>
      <details class="onb-more">
        <summary>{ot("onboarding.readiness.more")}</summary>
        <div class="ds" data-network="egress">
          {network.egress === "allowlist"
            ? ot("onboarding.readiness.egressOn")
            : ot("onboarding.readiness.egressOff")}
        </div>
        <div class="ds" data-network="kernel">
          {ot("onboarding.readiness.kernelNetwork")}
        </div>
        {network.contacted ? null : (
          <div class="ds">{ot("onboarding.readiness.notContacted")}</div>
        )}
      </details>
    </section>
  );
}

/**
 * The first-run readiness step's own re-read of `GET /api/v1/onboarding`.
 *
 * `refreshing` is deliberately separate from the wizard's `busy`: this is a
 * local read, and Skip/Continue must stay usable while it waits. The action
 * doubles as the retry — a failed read keeps the previous snapshot on screen
 * and reports "not refreshed: <reason>" until a new click succeeds.
 * `refreshedAt` is the client time of the last *successful refresh*.
 */
export function ReadinessPanel({
  status,
  onRefresh,
  refreshing = false,
  refreshedAt = null,
  refreshError = "",
}: {
  status: OnboardingStatus;
  onRefresh?: () => void;
  refreshing?: boolean;
  refreshedAt?: number | null;
  refreshError?: string;
}) {
  const control = onRefresh ? (
    <button
      type="button"
      class="outline-btn small"
      disabled={refreshing}
      onClick={onRefresh}
    >
      {refreshing ? ot("onboarding.readiness.refreshing") : ot("onboarding.readiness.refresh")}
    </button>
  ) : undefined;
  let readState: ComponentChildren = null;
  if (refreshing) {
    readState = <div class="onb-refresh-state">{ot("onboarding.readiness.refreshing")}</div>;
  } else if (refreshError) {
    readState = (
      <div class="onb-refresh-state error" role="alert">
        {ot("onboarding.readiness.refreshFailed", refreshError)}
      </div>
    );
  } else if (refreshedAt != null) {
    readState = (
      <div class="onb-refresh-state">
        {ot("onboarding.readiness.lastRead", localClock(refreshedAt))}
      </div>
    );
  }
  return (
    <div class="onb-readiness">
      {status.environment ? (
        <EnvironmentCard
          readiness={status.environment}
          action={control}
          canBuild={status.can_configure}
          onBuilt={onRefresh}
        />
      ) : onRefresh ? (
        // The daemon reported no environment projection at all. The refresh
        // action must still exist: re-reading is how it can come back.
        <div class="onb-refresh-row">{control}</div>
      ) : null}
      {readState}
      <NetworkCard
        network={status.network}
        platform={status.platform}
        nativeRuntime={status.native_runtime_supported}
      />
    </div>
  );
}
