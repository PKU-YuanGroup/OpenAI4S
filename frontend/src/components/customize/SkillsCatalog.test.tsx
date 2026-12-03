import { describe, expect, it } from "vitest";
import { setLang } from "../../i18n/runtime";
import { cannotRunHere, groupSkills, skillGroup, skillRowNames, unrunnableReasons } from "./SkillsTab";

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

  // R7-LEAD-1: the catalogue says a Skill whose SKILL.md cannot be read is not ready.
  it("include a Skill whose document cannot be read, with that reason", async () => {
    await setLang("en");
    const unread = {
      name: "locked-skill",
      scope: "personal",
      group: "mine",
      description: "",
      readiness: { state: "needs_setup", missing: [], unverifiable: [], blocked_on: ["document_unreadable"] },
    };
    expect(cannotRunHere(unread)).toBe(true);
    const { groups, unrunnable } = groupSkills([unread, { ...READY_SKILL, scope: "personal", group: "mine" }]);
    expect(unrunnable.map((s) => s.name)).toEqual(["locked-skill"]);
    expect(groups.map((g) => [g.id, g.singles.map((s) => s.name)])).toEqual([["mine", ["audit-dataset"]]]);
    expect(unrunnableReasons(unrunnable)).toEqual({
      lines: ["Its SKILL.md cannot be read, so the agent cannot load this Skill. Open the row to see why."],
      compute: false,
    });
  });
});

describe("skills grouped by where they came from (G-120)", () => {
  const featured = { name: "audit-dataset", scope: "bundled", group: "featured", readiness: { state: "ready" } };
  const member = (name: string) => ({ name, scope: "bundled", group: "featured", collection: "bioskills" });
  const imported = { name: "lit-scan", scope: "personal", group: "imported", importedFrom: "paste" };
  const mine = { name: "my-qc", scope: "personal", group: "mine" };

  it("draws Featured, Imported and Mine with their counts, a collection as one row", () => {
    const { groups, unrunnable } = groupSkills([mine, member("bio-a"), imported, featured, member("bio-b"), GPU_SKILL]);
    expect(groups.map((g) => [g.id, g.count])).toEqual([
      ["featured", 3],
      ["imported", 1],
      ["mine", 1],
    ]);
    const first = groups[0]!;
    expect(first.singles.map((s) => s.name)).toEqual(["audit-dataset"]);
    expect(first.collections).toEqual([{ cid: "bioskills", members: [member("bio-a"), member("bio-b")] }]);
    // The GPU skill has no group of its own here: it is set apart (G-119).
    expect(unrunnable.map((s) => s.name)).toEqual(["alphafold2"]);
  });

  it("leaves an empty group out", () => {
    expect(groupSkills([featured]).groups.map((g) => g.id)).toEqual(["featured"]);
  });

  it("says how a GitHub import went: how many went in, and why each other did not (G-121)", async () => {
    const { githubImportSummary } = await import("./SkillGitHubImport");
    expect(
      githubImportSummary([
        { dir: "skills/a", ok: true },
        { dir: "skills/alphafold2", ok: false, error: "'alphafold2' is a built-in Skill name" },
      ]),
    ).toEqual({ ok: 1, failed: ["skills/alphafold2: 'alphafold2' is a built-in Skill name"] });
    expect(githubImportSummary(undefined)).toEqual({ ok: 0, failed: [] });
  });

  it("falls back to the scope when an older daemon sends no group", () => {
    expect(skillGroup({ name: "x", scope: "bundled" })).toBe("featured");
    expect(skillGroup({ name: "y", scope: "personal" })).toBe("mine");
    expect(skillGroup({ name: "z", scope: "project" })).toBe("mine");
  });
});
