import { describe, expect, it } from "vitest";

import {
  INITIAL_WIZARD,
  REQUIRED_STEPS,
  reduceWizard,
  type PathChoice,
  type RequiredStep,
  type WizardAction,
  type WizardReceipt,
  type WizardState,
} from "../features/onboarding/machine";
import {
  capabilityBadgeRows,
  capabilityBadgeText,
} from "../features/onboarding/badges";
import {
  modelT,
  type CapabilityReceipt,
  type EffectiveCapabilities,
} from "../features/customize/models";
import { fc } from "./fc";

/** Properties of the first-run wizard's state machine (`features/onboarding/machine.ts`). */

/** Two model identities, each under two display names (a rename is not a new model). */
const PATHS: PathChoice[] = [
  {
    kind: "cloud",
    profileId: "p1",
    provider: "ark",
    model: "m1",
    baseUrl: "https://a.example/v1",
    name: "one",
  },
  {
    kind: "existing",
    profileId: "p1",
    provider: "ark",
    model: "m1",
    baseUrl: "https://a.example/v1",
    name: "renamed",
  },
  {
    kind: "cloud",
    profileId: "p2",
    provider: "openai",
    model: "m2",
    baseUrl: "https://b.example/v1",
    name: "two",
  },
  {
    kind: "local",
    profileId: "",
    provider: "ollama",
    model: "llama",
    baseUrl: "http://127.0.0.1:11434",
    name: "local",
  },
];
const identity = (p: PathChoice | null) =>
  p ? [p.profileId, p.provider, p.model, p.baseUrl].join("\u0000") : null;

const evidence = fc.constantFrom(
  "true" as const,
  "false" as const,
  "unknown" as const,
);
const receipt: fc.Arbitrary<WizardReceipt | null> = fc.option(
  fc.record({
    native_tool_call: evidence,
    streaming: evidence,
    stale: fc.boolean(),
    native_completion: fc.boolean(),
    reachable: fc.boolean(),
  }),
  { nil: null },
);
const step = fc.constantFrom(...REQUIRED_STEPS);

/** A probe answer, addressed to the chosen profile, another one, or none named. */
type Probe = {
  r: WizardReceipt | null;
  reachable: boolean;
  who: "current" | "other" | "unsaid";
  detail: string;
};
type Event = WizardAction | Probe;

const w = (
  weight: number,
  arbitrary: fc.Arbitrary<Event>,
): fc.WeightedArbitrary<Event> => ({ weight, arbitrary });

const action: fc.Arbitrary<Event> = fc.oneof(
  w(
    1,
    fc
      .boolean()
      .map((complete): WizardAction => ({ type: "hydrate", complete })),
  ),
  w(
    1,
    fc
      .tuple(step, fc.constantFrom(...PATHS))
      .map(([s, path]): WizardAction => ({ type: "resume", step: s, path })),
  ),
  w(
    4,
    fc
      .tuple(
        fc.constantFrom(...PATHS),
        fc.option(fc.boolean(), { nil: undefined }),
      )
      .map(([path, saved]): WizardAction =>
        saved === undefined
          ? { type: "choosePath", path }
          : { type: "choosePath", path, saved },
      ),
  ),
  w(
    2,
    step.map((s): WizardAction => ({ type: "goto", step: s })),
  ),
  w(4, fc.constant<WizardAction>({ type: "next" })),
  w(3, fc.constant<WizardAction>({ type: "startTest" })),
  w(2, fc.constant<WizardAction>({ type: "providerRequest" })),
  w(
    5,
    fc
      .tuple(
        receipt,
        fc.boolean(),
        fc.constantFrom(
          "current" as const,
          "other" as const,
          "unsaid" as const,
        ),
        fc.string({ maxLength: 6 }),
      )
      .map(([r, reachable, who, detail]): Event => ({
        r,
        reachable,
        who,
        detail,
      })),
  ),
  w(1, fc.constant<WizardAction>({ type: "markReadinessSeen" })),
  w(
    1,
    fc.constant<WizardAction>({ type: "fail", message: "x", requestId: "r" }),
  ),
);

describe("the first-run wizard", () => {
  /**
   * Rule: over any sequence of wizard events, the Test step is ticked
   * exactly when the model now chosen answered a reachable probe or the
   * user pressed Continue on that step -- never on pressing Test, never by
   * a failed probe, never carried over to a different model, never by a
   * probe of another profile (which changes nothing at all); "Connection
   * works" (a reachable receipt) shows only after a reachable probe; Choose
   * a model is ticked only by Continue, a saved choice or a resume past it,
   * never by a click on a choice; and every Test and model-list fetch is
   * counted as one provider request.
   * Generalises: 593ba8222, 6ad3e760d, 3f4271f13, 929f5d9e6, e97849eb4, 5251268c1
   */
  it("ticks Test and Choose a model only for what was decided", async () => {
    await fc.assert(
      fc.property(fc.array(action, { maxLength: 40 }), (events) => {
        let state: WizardState = INITIAL_WIZARD;
        let testOk = false;
        let pathDecided = false;
        let lastProbeReachable = false;
        let requests = 0;
        for (const event of events) {
          let sent: WizardAction;
          if ("r" in event) {
            const current = state.path?.profileId ?? "";
            const profileId =
              event.who === "current"
                ? current
                : event.who === "other"
                  ? current + "-other"
                  : undefined;
            sent = {
              type: "testResult",
              receipt: event.r,
              detail: event.detail,
              reachable: event.reachable,
              ...(profileId === undefined ? {} : { profileId }),
            };
          } else sent = event;
          const before = state;
          state = reduceWizard(state, sent);
          switch (sent.type) {
            case "hydrate":
              testOk = pathDecided = lastProbeReachable = false;
              requests = 0;
              break;
            case "resume":
              testOk = lastProbeReachable = false;
              pathDecided = sent.step !== "path";
              requests = 0;
              break;
            case "choosePath":
              if (identity(before.path) !== identity(sent.path))
                testOk = lastProbeReachable = false;
              if (sent.saved) pathDecided = true;
              break;
            case "next":
              if (before.step === "path" && before.path) pathDecided = true;
              if (before.step === "test") testOk = true;
              break;
            case "startTest":
            case "providerRequest":
              requests += 1;
              break;
            case "testResult":
              if (
                sent.profileId !== undefined &&
                sent.profileId !== (before.path?.profileId ?? "")
              ) {
                // A probe of another profile is not this wizard's answer.
                expect(state).toEqual(before);
                break;
              }
              testOk = sent.reachable;
              lastProbeReachable = sent.reachable;
              break;
          }
          const decided: readonly RequiredStep[] = state.decided;
          expect(new Set(decided).size).toBe(decided.length);
          for (const s of decided) expect(REQUIRED_STEPS).toContain(s);
          expect(decided.includes("test")).toBe(testOk);
          expect(decided.includes("path")).toBe(pathDecided);
          if (state.receipt?.reachable) expect(lastProbeReachable).toBe(true);
          expect(state.providerRequests).toBe(requests);
        }
      }),
    );
  });
});

describe("a model's capability badges", () => {
  const evidence = fc.constantFrom(
    "true" as const,
    "false" as const,
    "unknown" as const,
  );
  const capReceipt: fc.Arbitrary<CapabilityReceipt | null> = fc.option(
    fc.record({
      native_tool_call: evidence,
      streaming: evidence,
      stale: fc.boolean(),
      native_completion: fc.boolean(),
      reachable: fc.boolean(),
    }),
    { nil: null },
  );
  const one = fc.record({
    value: fc.boolean(),
    source: fc.constantFrom(
      "catalog" as const,
      "explicit_override" as const,
      "probe" as const,
    ),
  });
  const effective: fc.Arbitrary<EffectiveCapabilities | null> = fc.option(
    fc.record({ tool_calling: one, streaming: one }, { requiredKeys: [] }),
    { nil: null },
  );

  /**
   * Rule: once a test has run (the profile has a probe receipt), no badge
   * says the model is "not tested" -- the "In use" line never contradicts
   * the "Last test" line above it; with no receipt, a catalogue default
   * still says it was not tested.
   * Generalises: bf09f09f3
   */
  it("never call a tested model untested", async () => {
    const untested = modelT("model.effective.source.catalog");
    await fc.assert(
      fc.property(capReceipt, effective, (receipt, eff) => {
        for (const row of capabilityBadgeRows(receipt, "", eff)) {
          const text = capabilityBadgeText(row);
          if (receipt) expect(text).not.toContain(untested);
          else if (row.effective?.source === "catalog")
            expect(text).toContain(untested);
        }
      }),
    );
  });
});
