import { afterAll, describe, expect, it } from "vitest";

import { setLang } from "../i18n/runtime";
import {
  defaultRememberPattern,
  defaultRememberScope,
  rememberScopes,
  rulePreview,
} from "../features/send/permission";
import { fc } from "./fc";

afterAll(async () => {
  await setLang("en");
});

const ALL_SCOPES = ["once", "conversation", "project", "global"];
const WORDS = ["python3", "-c", "print(1)", "Rscript", "analysis.R", "which", "ls", "-la"];

/** A request as the server words it: the command or target, and the rules it suggests. */
const anyRequestArb = fc
  .record({
    tool: fc.constantFrom("bash", "bash", "read_file", "fetch", "env_setup", "env_create_task", "mcp"),
    words: fc.array(fc.constantFrom(...WORDS), { minLength: 1, maxLength: 4 }),
    path: fc.constantFrom("data/a.csv", "example.org", "srv/tool", ""),
    pick: fc.array(fc.nat({ max: 6 }), { maxLength: 6 }),
    scopes: fc.constantFrom(undefined, [] as string[], ["once"], ALL_SCOPES, ["once", "conversation"]),
  })
  .map((r) => {
    const target = r.tool === "bash" ? r.words.join(" ") : r.path;
    // What the server may suggest: `*`, the exact target, and for a command each word prefix `<words> *`.
    const offered =
      r.tool === "bash"
        ? ["*", target, ...r.words.map((_, k) => r.words.slice(0, k + 1).join(" ") + " *")]
        : ["*", target];
    const suggested = [...new Set(r.pick.map((i) => offered[i % offered.length]!))];
    return { tool: r.tool, target, suggested_patterns: suggested, ...(r.scopes ? { scopes: r.scopes } : {}) };
  });

/** A program and its one argument (`Rscript analysis.R`), with the server's rules in any order. */
const twoWordArb = fc
  .tuple(fc.constantFrom("Rscript", "which", "python3"), fc.constantFrom("analysis.R", "python3", "-la"))
  .chain(([program, argument]) => {
    const target = `${program} ${argument}`;
    return fc
      .shuffledSubarray(["*", target, `${target} *`, `${program} *`], { minLength: 1 })
      .map((suggested) => ({ tool: "bash", target, suggested_patterns: suggested }));
  });

const requestArb = fc.oneof(
  { weight: 3, arbitrary: anyRequestArb },
  { weight: 1, arbitrary: twoWordArb as fc.Arbitrary<{ tool: string; target: string; suggested_patterns: string[]; scopes?: string[] }> },
);

describe("an approval card's remember choice", () => {
  // Rule: an approval card starts at "once" and saves nothing; widened, it
  // proposes a rule the server suggested and never `*` -- for a shell
  // command a prefix of its own words (`python3 -c *`), and for a two-word
  // command its program (`Rscript *`), since the argument changes each call;
  // building an environment is asked every time; and a widened scope's
  // preview names the tool, the rule and where it applies.
  // Generalises: a37aee562, aa126b2aa, ae2450a67, f3cc28f22
  it("starts at once, proposes a suggested rule that is never everything, and previews it", async () => {
    for (const lang of ["en", "zh"] as const) {
      await setLang(lang);
      await fc.assert(
        fc.property(requestArb, fc.constantFrom(...ALL_SCOPES, "forever"), (m, scope) => {
          expect(defaultRememberScope(m)).toBe("once");
          const scopes = rememberScopes(m);
          if (m.tool === "env_setup" || m.tool === "env_create_task") expect(scopes).toEqual(["once"]);
          else expect(scopes).toEqual(m.scopes && m.scopes.length ? m.scopes : ALL_SCOPES);

          const pattern = defaultRememberPattern(m);
          expect(pattern).not.toBe("*");
          const usable = m.suggested_patterns.filter((p) => p && p !== "*");
          if (usable.length) expect(usable).toContain(pattern);
          else expect(pattern).toBe(m.target);
          if (m.tool === "bash") {
            const words = m.target.split(" ");
            const prefixes = usable.filter((p) => p.endsWith(" *"));
            if (prefixes.length) {
              expect(pattern.endsWith(" *")).toBe(true);
              expect((m.target + " ").startsWith(pattern.slice(0, -1))).toBe(true);
            }
            if (words.length === 2 && usable.includes(words[0] + " *")) expect(pattern).toBe(words[0] + " *");
          }

          const preview = rulePreview(m.tool, pattern, scope);
          if (scope === "once" || scope === "forever") expect(preview).toBe("");
          else {
            expect(preview).toContain(m.tool);
            expect(preview).toContain(pattern || "*");
            const where = {
              en: { conversation: "this conversation", project: "this project", global: "all projects" },
              zh: { conversation: "这个对话", project: "这个项目", global: "所有项目" },
            }[lang][scope as "conversation" | "project" | "global"];
            expect(preview).toContain(where);
          }
        }),
      );
    }
  });
});
