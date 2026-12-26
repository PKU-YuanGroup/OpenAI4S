import { afterEach, describe, expect, it } from "vitest";

import { acDetectFrom } from "../features/autocomplete/detect";
import {
  clearMentions,
  composerMentions,
  mentionsPayload,
  rememberMention,
  stripRefVersions,
} from "../features/autocomplete/mentions";
import {
  FILE_SECTIONS,
  arrangeSkillPicker,
  artifactToAcItem,
  bySection,
  rankSkillItems,
  skillToAcItem,
  type AcItem,
} from "../features/autocomplete/rank";
import { fc } from "./fc";

afterEach(() => {
  clearMentions();
});

/** Skill names and descriptions that never contain a collection's id. */
const SKILLS = [
  { name: "literature-review", description: "Review the literature on a question" },
  { name: "plot-figure", description: "Draw a figure from a table" },
  { name: "fold-change", description: "Fold change between two groups" },
  { name: "dock-ligand", description: "Dock a ligand to a target" },
  { name: "align-reads", description: "Align reads to a reference" },
  { name: "qc-report", description: "A quality report for a run" },
  { name: "survival-curve", description: "Kaplan-Meier survival" },
];
const COLLECTIONS = ["bioskills", "chemkit"];

const catalogArb = fc.uniqueArray(
  fc.record({
    skill: fc.constantFrom(...SKILLS),
    collection: fc.oneof({ weight: 2, arbitrary: fc.constant("") }, { weight: 3, arbitrary: fc.constantFrom(...COLLECTIONS) }),
    needs: fc.oneof({ weight: 3, arbitrary: fc.constant(null) }, { weight: 1, arbitrary: fc.constant(["gpu"]) }),
  }),
  { selector: (row) => row.skill.name, minLength: 1, maxLength: SKILLS.length },
);

/** Queries: none, a skill's own words, or a way of writing a collection's id. */
const queryArb = fc.constantFrom(
  "",
  "  ",
  "lit",
  "figure",
  "fold",
  "qc",
  "文献",
  "bio",
  "BioSkills",
  "bio_skills",
  "bio-sk",
  "chem",
  "chemkit",
  "ch",
  "zzz",
);

/** Positions in the catalog of the skills used lately, most recent first. */
const recentArb = fc.shuffledSubarray([0, 1, 2, 3, 4, 5, 6, 7], { maxLength: 5 });

/** The query a collection's id is reached by: at least three of its letters, spelling aside. */
function collectionNamed(query: string): string | null {
  const q = query.trim().toLowerCase().replace(/[\s_-]+/g, "");
  return q.length >= 3 ? (COLLECTIONS.find((id) => id.startsWith(q)) ?? null) : null;
}

describe("the / skill picker", () => {
  // Rule: the composer's / picker accounts for every matching skill once --
  // what it lists plus what "Show all" counts -- recent runnable skills
  // first in the order used, nothing this machine cannot run before "Show
  // all" (after it, dimmed, with its reason), only recent or curated skills
  // with nothing typed; a query that starts a collection's id reaches all its
  // members there, and only there (Settings matches the skill's own words).
  // Generalises: e38aa8a99, f70f67c19, d44b23741
  it("lists every match once, runnable and recent first, and reaches a collection by its name", async () => {
    await fc.assert(
      fc.property(catalogArb, queryArb, fc.boolean(), recentArb, (rows, query, showAll, recentAt) => {
        const items = rows.map((row) =>
          skillToAcItem({
            name: row.skill.name,
            description: row.skill.description,
            collection: row.collection || undefined,
            readiness: row.needs ? { state: "needs_setup", missing: row.needs } : { state: "ready" },
          }),
        );
        const names = rows.map((row) => row.skill.name);
        // Used here lately, most recent first; may name a skill no longer in the catalog.
        const recent = recentAt.map((index) => names[index] ?? "removed-skill");
        const factsOf = new Map(rows.map((row) => [row.skill.name, row]));
        const runs = (name: string) => !factsOf.get(name)!.needs;

        const matches = rankSkillItems(items, query, { byCollection: true }).map((item) => item.insert);
        const settings = rankSkillItems(items, query).map((item) => item.insert);
        const named = collectionNamed(query);
        if (named) {
          const members = names.filter((name) => factsOf.get(name)!.collection === named);
          for (const member of members) expect(matches).toContain(member);
          for (const member of members) expect(settings).not.toContain(member);
        }

        const reason = (missing: string[]) => `needs ${missing.join(", ")}`;
        const { rows: shown, hidden } = arrangeSkillPicker(items, query, recent, showAll, reason);
        const shownNames = shown.map((item) => item.insert);
        expect(new Set(shownNames).size).toBe(shownNames.length);
        for (const name of shownNames) expect(matches).toContain(name);
        expect(shownNames.length + hidden).toBe(matches.length);

        const recentShown = recent.filter((name) => matches.includes(name) && runs(name));
        expect(shownNames.slice(0, recentShown.length)).toEqual(recentShown);
        const firstDimmed = shown.findIndex((item) => item.dimmed);
        if (!showAll) {
          expect(firstDimmed).toBe(-1);
          for (const name of shownNames) expect(runs(name)).toBe(true);
          if (!query.trim()) {
            for (const name of shownNames) expect(recent.includes(name) || !factsOf.get(name)!.collection).toBe(true);
          } else expect(hidden).toBe(matches.filter((name) => !runs(name)).length);
        } else {
          expect(hidden).toBe(0);
          shown.forEach((item, index) => {
            const dimmed = !runs(item.insert);
            expect(!!item.dimmed).toBe(dimmed);
            if (dimmed) {
              expect(index).toBeGreaterThanOrEqual(firstDimmed);
              expect(item.sub.startsWith("needs gpu")).toBe(true);
            } else if (firstDimmed >= 0) expect(index).toBeLessThan(firstDimmed);
          });
        }
      }),
    );
  });
});

const FILES = ["data.csv", "data.csv.bak", "fig_1.png", "notes.md", "a-b.txt"];
const versionArb = fc.stringMatching(/^v-[0-9a-f]{8}$/);

describe("the @ file picker", () => {
  // Rule: an @ row inserts the file's bare name -- its version is pinned
  // beside the text, never written into it -- and the rows are listed by
  // section (open in the panel, this conversation, the project), each
  // section keeping its own order.
  // Generalises: 0212e5169, 9ddb39496
  it("inserts the bare name, pins the version, and lists the rows by section", async () => {
    const artifactArb = fc.record({
      filename: fc.constantFrom(...FILES),
      artifact_id: fc.constantFrom("a-1", "a-2", "a-3", "a-4", "a-5"),
      version_id: fc.oneof(versionArb, fc.constant(null)),
      root_frame_id: fc.constantFrom("f-1", "f-2", null),
      size_bytes: fc.oneof(fc.nat({ max: 5_000_000 }), fc.constant(null)),
    });
    await fc.assert(
      fc.property(fc.array(artifactArb, { maxLength: 8 }), fc.constantFrom("a-1", "a-3", null), (artifacts, open) => {
        const rows = artifacts.map((a) =>
          artifactToAcItem(a, "f-1", "from another conversation", { openArtifactId: open }),
        );
        rows.forEach((row, index) => {
          const a = artifacts[index]!;
          expect(row.insert).toBe(a.filename);
          expect(row.label).toBe(a.filename);
          if (a.version_id) {
            expect(row.mention?.version_id).toBe(a.version_id);
            expect(row.mention?.filename).toBe(a.filename);
          } else expect(row.mention).toBeUndefined();
          for (const text of [row.insert, row.label, row.sub]) expect(text).not.toContain("#v-");
          const section = a.artifact_id === open ? "open" : a.root_frame_id === "f-1" ? "session" : "project";
          expect(row.section).toBe(section);
        });
        const listed = bySection(rows);
        expect(listed).toHaveLength(rows.length);
        const order = (item: AcItem) => FILE_SECTIONS.indexOf(item.section!);
        for (let i = 1; i < listed.length; i += 1) {
          const [a, b] = [listed[i - 1]!, listed[i]!];
          expect(order(a)).toBeLessThanOrEqual(order(b));
          if (order(a) === order(b)) expect(rows.indexOf(a)).toBeLessThan(rows.indexOf(b));
        }
      }),
    );
  });

  // Rule: a message carries one pin per `@name` token still in its text --
  // that name's latest picks, oldest first -- and none for a token deleted
  // or only written inside another word or name; an old text-form
  // `@name#v-…` reads as `@name`.
  // Generalises: 0212e5169
  it("sends a pin for each @ token left in the text, and reads an old pinned token as its name", async () => {
    type Step = { pick: string; version: string } | { word: string } | { drop: number };
    const stepArb: fc.Arbitrary<Step> = fc.oneof(
      { weight: 4, arbitrary: fc.record({ pick: fc.constantFrom(...FILES), version: fc.constantFrom("v-1", "v-2", "v-3", "v-4", "v-5", "v-6") }) },
      {
        weight: 2,
        arbitrary: fc.record({
          word: fc.constantFrom("see", "x@data.csv", "@data.csvx", "@data.csv/1", "data.csv", "数据", "@notes.md#v-abc"),
        }),
      },
      { weight: 2, arbitrary: fc.record({ drop: fc.nat({ max: 9 }) }) },
    );
    await fc.assert(
      fc.property(fc.array(stepArb, { maxLength: 14 }), (steps) => {
        clearMentions();
        const parts: string[] = [];
        let picks: Array<{ filename: string; version_id: string }> = [];
        for (const step of steps) {
          if ("pick" in step) {
            rememberMention({ filename: step.pick, version_id: step.version, artifact_id: "", root_frame_id: "" });
            picks = [...picks.filter((p) => p.version_id !== step.version), { filename: step.pick, version_id: step.version }];
            parts.push("@" + step.pick);
          } else if ("word" in step) parts.push(step.word);
          else if (parts.length) parts.splice(step.drop % parts.length, 1);
        }
        const text = parts.join(" ");
        const tokens = (name: string) => parts.filter((part) => part === "@" + name).length;
        // Each name keeps its latest picks, as many as its tokens.
        const kept = picks.filter((pick, index) => {
          const later = picks.slice(index + 1).filter((p) => p.filename === pick.filename).length;
          return later < tokens(pick.filename);
        });
        expect(mentionsPayload(composerMentions(text))).toEqual(kept);
      }),
    );

    const partArb = fc.oneof(
      fc.constantFrom("see", "数据", "#v-abcdef12", "@x#v-abc", "@fig.png#tag"),
      fc.tuple(fc.constantFrom(...FILES), fc.stringMatching(/^[0-9A-Za-z]{6,12}$/)).map(([name, id]) => ({ name, id })),
    );
    await fc.assert(
      fc.property(fc.array(partArb, { maxLength: 8 }), (parts) => {
        const sent = parts.map((p) => (typeof p === "string" ? p : `@${p.name}#v-${p.id}`)).join(" ");
        const read = parts.map((p) => (typeof p === "string" ? p : `@${p.name}`)).join(" ");
        expect(stripRefVersions(sent)).toBe(read);
      }),
    );
  });
});

describe("the composer's trigger at the caret", () => {
  // Rule: `@`, `#` or `/` opens its picker at the caret when it starts the
  // text or follows whitespace, and `/` also straight after CJK text; the
  // query is everything typed after it, and nothing opens after a Latin
  // letter, digit or punctuation.
  // Generalises: 9a79c43c9
  it("opens at a word's start, and / also straight after CJK text", async () => {
    const BEFORE: Record<string, "space" | "cjk" | "other"> = {
      "": "space",
      " ": "space",
      "\n": "space",
      "\t": "space",
      请: "cjk",
      の: "cjk",
      "，": "cjk",
      "。": "cjk",
      a: "other",
      "7": "other",
      ".": "other",
      ")": "other",
    };
    await fc.assert(
      fc.property(
        fc.constantFrom("", "use the ", "请用", "x"),
        fc.constantFrom(...Object.keys(BEFORE)),
        fc.constantFrom("@", "#", "/"),
        fc.string({ unit: fc.constantFrom("l", "i", "t", "文", "献", "-", "_", ".", "1"), maxLength: 6 }),
        (lead, before, trigger, query) => {
          const prefix = before === "" ? "" : lead + before;
          const text = prefix + trigger + query;
          const got = acDetectFrom(text, text.length);
          const kind = BEFORE[before]!;
          if (kind === "space") {
            expect(got).toEqual({ trigger, query, start: prefix.length });
          } else if (kind === "cjk" && trigger === "/") {
            expect(got).toEqual({ trigger, query, start: prefix.length, afterCjk: true });
          } else expect(got).toBeNull();
        },
      ),
    );
  });
});
