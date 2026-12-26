import { describe, expect, it } from "vitest";

import { addedPattern, groupDecision, groupRules, installRule, ruleCategory, type PermRule } from "../features/customize/permissions";
import { fc } from "./fc";

/** Properties of Settings -> Permissions (`features/customize/permissions.ts`). */

const TOOLS = ["read_file", "write_file", "web_fetch", "request_network_access", "env_setup", "bash", "exec_background", "mcp_call", "skills_edit", "credentials_set", "delegate", "*", "made_up_tool"];
const tool = fc.constantFrom(...TOOLS);
const commands = fc.constantFrom("*", "ls -la", "pip install numpy", "sudo apt-get install -y curl", "python3 -m pip install x", "Rscript -e 'install.packages(\"x\")'", "uv pip sync", "git status", "npm ci", "echo done");
const rule = fc.record({ tool, pattern: commands, decision: fc.constantFrom("allow", "ask", "deny") });

describe("adding a permission rule", () => {
  /**
   * Rule: a rule is sent with the pattern as typed, trimmed; an empty box
   * means every call (`*`), but a network rule typed as only spaces is sent
   * as typed for the server to refuse, never widened to `*`.
   * Generalises: f9ffcb569
   */
  it("never widens a typed network rule to every request", async () => {
    const typed = fc.oneof(fc.constantFrom("", " ", "   ", "\t", " 　 ", "example.org", " *.example.org ", "10.0.0.0/8"), fc.string({ maxLength: 8 }));
    await fc.assert(
      fc.property(tool, typed, (name, text) => {
        const sent = addedPattern(name, text);
        if (text.trim()) return void expect(sent).toBe(text.trim());
        if (name === "request_network_access" && text) return void expect(sent).toBe(text);
        expect(sent).toBe("*");
      }),
    );
  });
});

describe("the rules listed by category", () => {
  /**
   * Rule: the rules of a scope are listed by category, each rule exactly
   * once, under its own category, in the order it came; a category's
   * heading names one decision only when every rule in it has that
   * decision, and an allow for a package install counts as asking.
   * Generalises: ac519fcae, bf64cdef0
   */
  it("lists each rule once and heads each group honestly", async () => {
    await fc.assert(
      fc.property(fc.array(rule, { maxLength: 12 }).map((rules) => rules.map((r, i): PermRule => ({ ...r, rule_id: "r" + i }))), (rules) => {
        const groups = groupRules(rules);
        expect(groups.flatMap((g) => g.rules.map((r) => r.rule_id)).sort()).toEqual(rules.map((r) => r.rule_id).sort());
        expect(new Set(groups.map((g) => g.category)).size).toBe(groups.length);
        for (const group of groups) {
          expect(group.rules.length).toBeGreaterThan(0);
          expect(group.rules).toEqual(rules.filter((r) => ruleCategory(r.tool) === group.category));
          const effective = new Set(group.rules.map((r) => (r.decision === "allow" && installRule(r.tool, r.pattern) ? "ask" : r.decision)));
          const heading = groupDecision(group.rules);
          expect(heading).toBe(effective.size === 1 ? [...effective][0] : "mixed");
          if (group.rules.some((r) => r.tool === "env_setup" || (r.tool === "bash" && /\b(?:pip|apt-get|npm) (?:install|ci)\b|install\.packages/.test(r.pattern)))) {
            if (heading === "allow") throw new Error("a package install reads as allowed: " + JSON.stringify(group.rules));
          }
        }
      }),
    );
  });
});
