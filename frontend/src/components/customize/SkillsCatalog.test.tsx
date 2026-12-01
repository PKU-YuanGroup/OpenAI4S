import { describe, expect, it } from "vitest";
import { setLang } from "../../i18n/runtime";
import { cannotRunHere, skillRowNames, unrunnableReasons } from "./SkillsTab";

// Lane VM: how Settings -> Skills names and groups its rows.

describe("a skill row's names (G-122)", () => {
  it("shows the display name and keeps the id beside it", () => {
    expect(skillRowNames({ name: "admet_genetic", displayName: "ADMET genetic" })).toEqual({
      shown: "ADMET genetic",
      id: "admet_genetic",
    });
  });

  it("shows the id once when it already reads as the name", () => {
    expect(skillRowNames({ name: "Plotting", displayName: "Plotting" })).toEqual({
      shown: "Plotting",
      id: null,
    });
    // An older daemon sends no displayName: the id is the name.
    expect(skillRowNames({ name: "boltz" })).toEqual({ shown: "boltz", id: null });
  });
});

const GPU_SKILL = {
  name: "alphafold2",
  displayName: "AlphaFold2",
  requirements: ["gpu"],
  readiness: { state: "needs_setup", missing: ["gpu"], unverifiable: [], blocked_on: [] },
};
const BOLTZ = { ...GPU_SKILL, name: "boltz", displayName: "Boltz" };
const SCIENCE_SKILL = {
  name: "figure-style",
  requirements: ["science"],
  readiness: { state: "unknown", missing: [], unverifiable: ["science"], blocked_on: [] },
};
const READY_SKILL = { name: "audit-dataset", readiness: { state: "ready" } };

describe("skills this machine cannot run (G-119)", () => {
  it("are the ones with a missing requirement or a refused load, not an unverifiable one", () => {
    expect(cannotRunHere(GPU_SKILL)).toBe(true);
    expect(cannotRunHere(SCIENCE_SKILL)).toBe(false);
    expect(cannotRunHere(READY_SKILL)).toBe(false);
    expect(cannotRunHere({ name: "old-row" })).toBe(false);
  });

  it("share one explanation, each reason said once", async () => {
    await setLang("en");
    const why = unrunnableReasons([GPU_SKILL, BOLTZ]);
    expect(why.lines).toEqual([
      "Needs an NVIDIA GPU, and this machine has none.",
      "With the switch on the agent can still load it, but its GPU steps fail here.",
      "Add a remote GPU in Compute to run them there.",
    ]);
    expect(why.compute).toBe(true);
  });
});
