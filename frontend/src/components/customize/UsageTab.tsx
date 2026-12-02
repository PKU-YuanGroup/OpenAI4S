import { useState } from "preact/hooks";
import type { ComponentChildren } from "preact";
import { isReady } from "../../compat/stub";
import { closeCust } from "../../features/customize/actions";
import { usageT } from "../../features/usage/copy";
import {
  USAGE_RANGES,
  formatCost,
  formatCount,
  readUsage,
  totalTokens,
  type UsageBucket,
  type UsageRange,
  type UsageReport,
} from "../../features/usage/usage";
import { useTabRead } from "./hooks";
import { Hdr } from "./ui";
import "./usage.css";

/**
 * The token columns every table shares: calls, new input, cached input,
 * output -- and, G-129, the estimated cost when some model has a price.
 */
function Cells({ row, currency }: { row: UsageBucket; currency: string }) {
  return (
    <>
      <td class="usage-num">{formatCount(row.calls)}</td>
      <td class="usage-num">{formatCount(row.fresh_input)}</td>
      <td class="usage-num">{formatCount(row.cached_input)}</td>
      <td class="usage-num">{formatCount(row.output)}</td>
      {currency ? <td class="usage-num">{formatCost(row.cost || 0, currency)}</td> : null}
    </>
  );
}

function Table({
  label,
  first,
  currency,
  children,
}: {
  label: string;
  first: string;
  currency: string;
  children: ComponentChildren;
}) {
  return (
    <div class="usage-scroll" role="region" aria-label={label} tabIndex={0}>
      <table class="usage-table">
        <thead>
          <tr>
            <th scope="col">{first}</th>
            <th scope="col" class="usage-num">{usageT("usage.calls")}</th>
            <th scope="col" class="usage-num">{usageT("usage.fresh")}</th>
            <th scope="col" class="usage-num">{usageT("usage.cached")}</th>
            <th scope="col" class="usage-num">{usageT("usage.output")}</th>
            {currency ? <th scope="col" class="usage-num">{usageT("usage.cost")}</th> : null}
          </tr>
        </thead>
        <tbody>{children}</tbody>
      </table>
    </div>
  );
}

function openSession(sessionId: string, projectId: string): void {
  const open = (globalThis as Record<string, unknown>).openConversation;
  if (!isReady(open)) return;
  closeCust();
  void (open as (fid: string, pid: string) => unknown)(sessionId, projectId);
}

/**
 * G-128: Settings -> Usage. Seven or thirty days of the caller's own model
 * calls, by day, session and model, with new input, cached input and output
 * as separate columns. Built from the per-call usage the server already
 * stores (`GET /usage`).
 */
export function UsageTab() {
  const [range, setRange] = useState<UsageRange>(7);
  const [report, setReport] = useState<UsageReport | null>(null);
  const [err, setErr] = useState<string | null>(null);

  useTabRead(
    "usage",
    async (current) => {
      const next = await readUsage(range);
      if (current()) setReport(next);
    },
    setErr,
    [range],
  );

  const sub = report?.scope === "own_sessions" ? usageT("usage.subTeam") : usageT("usage.sub");
  return (
    <div class="usage-tab">
      <Hdr title={usageT("usage.title")} sub={sub} />
      <div class="usage-range" role="group" aria-label={usageT("usage.range")}>
        {USAGE_RANGES.map((days) => (
          <button
            key={days}
            type="button"
            class={"outline-btn small" + (range === days ? " active" : "")}
            aria-pressed={range === days ? "true" : "false"}
            data-usage-range={String(days)}
            onClick={() => setRange(days)}
          >
            {usageT("usage.range." + days)}
          </button>
        ))}
      </div>
      {err ? <div class="usage-error">{err}</div> : null}
      {!report && !err ? <div class="usage-note">{usageT("usage.loading")}</div> : null}
      {report ? <UsageBody report={report} /> : null}
    </div>
  );
}

/** H-57: a purpose in words; one this page does not know is shown as is. */
export function purposeLabel(purpose: string): string {
  const key = "usage.purpose." + (purpose || "other");
  const label = usageT(key);
  return label === key ? purpose : label;
}

/** G-130: the cached part of all input, as a whole percent ("–" without input). */
export function cacheShare(row: UsageBucket): string {
  const input = row.fresh_input + row.cached_input;
  return input ? Math.round((row.cached_input / input) * 100) + "%" : "–";
}

export function UsageBody({ report }: { report: UsageReport }) {
  const total = report.total;
  if (!total.calls) return <div class="usage-note">{usageT("usage.empty")}</div>;
  const stats: Array<[string, string]> = [
    ["usage.total", formatCount(totalTokens(total))],
    ["usage.calls", formatCount(total.calls)],
    ["usage.fresh", formatCount(total.fresh_input)],
    ["usage.cached", formatCount(total.cached_input)],
    // G-130: how much of the input came back from the provider's cache, in
    // the open rather than behind a hover.
    ["usage.cacheShare", cacheShare(total)],
    ["usage.output", formatCount(total.output)],
  ];
  // G-129: only where the user entered a price, and always called an estimate.
  const estimate = report.cost_estimate;
  const currency = estimate?.currency || "";
  if (estimate) stats.push(["usage.cost", formatCost(total.cost || 0, currency)]);
  return (
    <>
      <dl class="usage-totals" data-usage-totals="">
        {stats.map(([key, value]) => (
          <div class="usage-stat" key={key}>
            <dt>{usageT(key)}</dt>
            <dd>{value}</dd>
          </div>
        ))}
      </dl>
      {total.unknown_calls ? (
        <div class="usage-note">{usageT("usage.unknown", total.unknown_calls)}</div>
      ) : null}
      <p class="usage-note" data-usage-cost-note="">
        {estimate
          ? total.unpriced_calls
            ? usageT("usage.costNote", currency, total.unpriced_calls)
            : usageT("usage.costNoteAll", currency)
          : usageT("usage.costNone")}
      </p>
      <p class="usage-note" data-usage-footnote="">
        {usageT("usage.footnote")}
      </p>
      <h3 class="usage-h">{usageT("usage.byDay")}</h3>
      <Table label={usageT("usage.byDay")} first={usageT("usage.day")} currency={currency}>
        {report.days.map((row) => (
          <tr key={row.day}>
            <th scope="row">{row.day}</th>
            <Cells row={row} currency={currency} />
          </tr>
        ))}
      </Table>
      <h3 class="usage-h">{usageT("usage.bySession")}</h3>
      <Table label={usageT("usage.bySession")} first={usageT("usage.session")} currency={currency}>
        {report.sessions.map((row) => {
          const name = row.deleted
            ? usageT("usage.deleted")
            : row.name || usageT("usage.untitled");
          return (
            <tr key={row.session_id} data-usage-session={row.session_id}>
              <th scope="row">
                {row.deleted ? (
                  name
                ) : (
                  <button
                    type="button"
                    class="usage-link"
                    aria-label={usageT("usage.open", name)}
                    onClick={() => openSession(row.session_id, row.project_id)}
                  >
                    {name}
                  </button>
                )}
              </th>
              <Cells row={row} currency={currency} />
            </tr>
          );
        })}
      </Table>
      <h3 class="usage-h">{usageT("usage.byModel")}</h3>
      <Table label={usageT("usage.byModel")} first={usageT("usage.model")} currency={currency}>
        {report.models.map((row) => (
          <tr key={row.model}>
            <th scope="row">{row.model || usageT("usage.noModel")}</th>
            <Cells row={row} currency={currency} />
          </tr>
        ))}
      </Table>
      {report.purposes.length ? (
        <>
          <h3 class="usage-h">{usageT("usage.byPurpose")}</h3>
          <Table label={usageT("usage.byPurpose")} first={usageT("usage.purpose")} currency={currency}>
            {report.purposes.map((row) => (
              <tr key={row.purpose} data-usage-purpose={row.purpose}>
                <th scope="row">{purposeLabel(row.purpose)}</th>
                <Cells row={row} currency={currency} />
              </tr>
            ))}
          </Table>
          <p class="usage-note" data-usage-purpose-note="">
            {usageT("usage.purposeNote")}
          </p>
        </>
      ) : null}
    </>
  );
}
