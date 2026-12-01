import { describe, expect, it } from "vitest";
import { skillRowNames } from "./SkillsTab";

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
