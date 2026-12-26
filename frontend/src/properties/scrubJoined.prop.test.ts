import { describe, expect, it } from "vitest";

import { publicModelId, publicText } from "../features/scrub/scrub";
import { fc } from "./fc";

/**
 * Properties of the credential scrubber (`features/scrub`) for a key that is
 * not its own token: one joined to a name by `_`, and a word that only ends
 * in a key prefix.
 */

const chars = (alphabet: string, min: number, max: number) =>
  fc.array(fc.constantFrom(...alphabet), { minLength: min, maxLength: max }).map((cs) => cs.join(""));
const HEX = "0123456789abcdef";
const ALNUM = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789";

/** Synthetic keys in two providers' published shapes (none is a real credential). */
const key = fc
  .oneof(
    fc
      .tuple(chars(HEX, 8, 8), chars(HEX, 4, 4), chars(HEX, 4, 4), chars(HEX, 4, 4), chars(HEX, 12, 12), chars(ALNUM, 5, 5))
      .map((parts) => "ark-" + parts.join("-")),
    fc.oneof(chars(ALNUM, 48, 48), chars(HEX, 32, 32)).map((body) => "sk-" + body),
  )
  .filter((k) => /\d/.test(k.replace(/^(?:ark|sk)-/, "")))
  .chain((k) => fc.constantFrom(k, k.replace(/^(ark|sk)/, (p) => p.toUpperCase())));

/** A name a key is assigned to or filed under, ending in the `_` that joins them. */
const name = fc.constantFrom("KEY_", "TOKEN_", "x_", "creds_", "MY_KEY_", "数据_", "_", "9_", "a-b_");
const before = fc.constantFrom("", " ", "set ", "export ", "\n", "(");
/** What follows a key: nothing a key's own characters could continue into. */
const after = fc.constantFrom("", " ", " saved", "\n", ")", ", next");

/** Words that end in a key prefix, followed by what a prefix is followed by. */
const prefixWord = fc.constantFrom("task", "dark", "disk", "mask", "benchmark", "landmark", "Spark", "9ark", "risk");
const tail = fc
  .array(fc.constantFrom("management", "mode", "usage", "report", "suite", "v2", "2026", "latest", "theme"), {
    minLength: 2,
    maxLength: 4,
  })
  .map((words) => words.join("-"));

describe("scrubbing a key that is joined to other text", () => {
  /**
   * Rule: a provider key joined to a name by `_` (`KEY_sk-…`, a file named
   * `creds_ark-….txt`) is replaced by "[redacted]" and the name kept.
   */
  it("hides a key that follows a name and an underscore", async () => {
    await fc.assert(
      fc.property(before, name, key, after, (lead, label, secret, rest) => {
        const text = lead + label + secret + rest;
        const expected = lead + label + "[redacted]" + rest;
        expect(publicText(text, 10_000)).toBe(expected);
        expect(publicModelId(text, 10_000)).toBe(expected.trim());
      }),
    );
  });

  /**
   * Rule: a key behind a name that itself reads as a key prefix
   * (`OPENAI_API_KEY_sk-…`) is hidden from that prefix on.
   */
  it("hides a key behind a name that ends in a key prefix", async () => {
    await fc.assert(
      fc.property(fc.constantFrom("OPENAI_API_KEY_", "ARK_API_KEY_", "MY_ACCESS_TOKEN_"), key, (label, secret) => {
        const shown = publicText(label + secret, 10_000);
        expect(shown).not.toContain(secret.slice(4));
        expect(shown).toMatch(/^(?:OPENAI_|MY_)?\[redacted\]$/);
        expect(publicModelId(label + secret, 10_000)).not.toContain(secret.slice(4));
      }),
    );
  });

  /**
   * Rule: a word that ends in a key prefix (`task-…`, `dark-…`,
   * `benchmark-…`) is not a key: it is shown as written.
   */
  it("shows a word that only ends in a key prefix", async () => {
    await fc.assert(
      fc.property(prefixWord, fc.constantFrom("-", "_"), tail, (word, joint, rest) => {
        const text = word + joint + rest;
        expect(publicText(text, 10_000)).toBe(text);
        expect(publicModelId(text, 10_000)).toBe(text);
      }),
    );
  });
});
