import { describe, expect, it } from "vitest";

import { publicModelId, publicText } from "../features/scrub/scrub";
import { fc } from "./fc";

/** Properties of the credential scrubber every displayed model id and label passes (`features/scrub`). */

const chars = (alphabet: string, min: number, max: number) =>
  fc.array(fc.constantFrom(...alphabet), { minLength: min, maxLength: max }).map((cs) => cs.join(""));
const HEX = "0123456789abcdef";
const ALNUM = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789";

/** Synthetic keys in each provider's published shape (none is a real credential). */
const key = fc.oneof(
  // Ark: `ark-` + a UUID + a five-character suffix.
  fc
    .tuple(chars(HEX, 8, 8), chars(HEX, 4, 4), chars(HEX, 4, 4), chars(HEX, 4, 4), chars(HEX, 12, 12), chars(ALNUM, 5, 5))
    .map((parts) => "ark-" + parts.join("-")),
  // OpenAI legacy and DeepSeek: `sk-` + one random run.
  fc.oneof(chars(ALNUM, 48, 48), chars(HEX, 32, 32)).map((body) => "sk-" + body),
  // OpenAI project and Anthropic keys: chunked with `-` and `_`.
  fc.tuple(chars(ALNUM + "-_", 60, 120), chars(ALNUM, 1, 1)).map(([body, last]) => "sk-proj-" + body + last),
  chars(ALNUM + "-_", 80, 95).map((body) => "sk-ant-api03-" + body + "AA"),
).filter((k) => /\d/.test(k.replace(/^(?:ark|sk)-(?:proj-|ant-api03-)?/, "")));

/** Words around a key in a message, a label or an id field. */
const word = fc.constantFrom("model", "error:", "endpoint", "数据", "key", "set", "value", "OK");
/** What stands between a key and its neighbours when it is its own token. */
const gap = fc.constantFrom(" ", "=", ": ", '"', "'", "(", ")", ",", "\n", "/", "\t");

/** Model ids as providers name them: short words, versions and dates. */
const modelId = fc
  .tuple(
    fc.constantFrom("ark-", "doubao-", "gpt-", "claude-", "deepseek-", "kimi-", "qwen", "glm-", ""),
    fc.array(
      fc.constantFrom("code", "latest", "pro", "lite", "seed", "vision", "v3", "r1", "4o", "1.5", "3-5", "sonnet", "flash", "250324", "20241022", "2024-08-06", "32k", "thinking"),
      { minLength: 1, maxLength: 4 },
    ),
    fc.constantFrom("-", ".", "_"),
  )
  .map(([prefix, words, sep]) => prefix + words.join(sep))
  // "Short": under the 30 characters past a key prefix no model id reaches.
  .filter((id) => id.replace(/^ark-/, "").length < 30);

describe("scrubbing credentials from displayed text", () => {
  /**
   * Rule: a provider key standing as its own token anywhere in a label or a
   * model id is replaced by "[redacted]" and the text around it kept, while a
   * model id -- `ark-code-latest`, `doubao-seed-1.6`, a dated release -- is
   * shown as written.
   * Generalises: 52275fcad, 74074a98b
   */
  it("hides every key and shows every model id", async () => {
    await fc.assert(
      fc.property(word, gap, key, gap, word, (before, left, secret, right, after) => {
        const text = before + left + secret + right + after;
        const expected = before + left + "[redacted]" + right + after;
        expect(publicText(text, 10_000)).toBe(expected);
        expect(publicModelId(text, 10_000)).toBe(expected.trim());
      }),
    );
    await fc.assert(
      fc.property(modelId, fc.option(fc.tuple(word, gap), { nil: null }), (id, context) => {
        expect(publicModelId(id)).toBe(id);
        if (context) expect(publicModelId(context[0] + context[1] + id)).toBe((context[0] + context[1] + id).trim());
      }),
    );
  });
});
