import { describe, expect, it } from "vitest";

import { DIGEST_CHARS, clipDigest, errorHeadline, outputDigest } from "../features/messages/cellDigest";
import { OUTPUT_DIVIDER, bindStreamingPre, countNewlines } from "../features/messages/delta";
import { fc } from "./fc";

/** `text` cut at the given offsets: how a socket happens to deliver one stream. */
function cut(text: string, offsets: number[]): string[] {
  const at = [...new Set(offsets.map((n) => n % (text.length + 1)))].sort((a, b) => a - b);
  const parts: string[] = [];
  let from = 0;
  for (const to of at) {
    parts.push(text.slice(from, to));
    from = to;
  }
  parts.push(text.slice(from));
  return parts;
}

/** Text a cell may hold: letters, digits, punctuation, CJK, emoji, and the divider's own dashes. */
const piece = fc.oneof(
  fc.string({ unit: fc.constantFrom("a", "Z", "7", " ", "-", "%", "|", "#", "=", ".", "图", "数", "😀", "é"), maxLength: 12 }),
  fc.constantFrom("-----", "output", "----- output", "-----\n", OUTPUT_DIVIDER),
);
const linesOf = fc.array(piece, { maxLength: 8 }).map((parts) => parts.join("\n"));

describe("a streamed cell's output line count", () => {
  // Rule: however the stream is cut into chunks -- the divider between the
  // code and the output split across two of them, or across the text a card
  // already held -- the card counts the lines the cell printed after its
  // first divider, never its code; a stream with no divider counts every line.
  // Generalises: b4df4d339
  it("counts the lines after the first divider, for any chunking", async () => {
    await fc.assert(
      fc.property(
        linesOf.filter((code) => !(code + "\n").includes("\n" + OUTPUT_DIVIDER + "\n") && !code.endsWith("\n" + OUTPUT_DIVIDER)),
        fc.boolean(),
        linesOf,
        fc.array(fc.nat(), { maxLength: 10 }),
        fc.nat(),
        (code, divided, output, offsets, initialCut) => {
          const text = divided ? code + "\n" + OUTPUT_DIVIDER + "\n" + output : code + output;
          const split = initialCut % (text.length + 1);
          const received: string[] = [];
          const handle = bindStreamingPre({ appendData: (d) => received.push(d) }, text.slice(0, split));
          for (const chunk of cut(text.slice(split), offsets)) handle.append(chunk);
          expect(handle.text).toBe(text);
          expect(text.slice(0, split) + received.join("")).toBe(text);
          expect(handle.newlines).toBe(countNewlines(text));
          const firstDivider = text.indexOf("\n" + OUTPUT_DIVIDER + "\n");
          const expected = firstDivider < 0 ? countNewlines(text) : countNewlines(text.slice(firstDivider + OUTPUT_DIVIDER.length + 2));
          expect(handle.outputLines).toBe(expected);
          if (divided) expect(handle.outputLines).toBe(countNewlines(output));
        },
      ),
    );
  });
});

// --- the one-line digest on a finished cell's head ---------------------------

const visible = fc.string({ unit: fc.constantFrom("a", "B", "9", "%", "|", "#", " ", "/", ":", "图", "😀", "é"), maxLength: 45 });
const csi = fc.constantFrom("\x1b[31m", "\x1b[0m", "\x1b[1;32m", "\x1b[2K", "\x1b[?25l", "\x1b[3A", "");
/** One state of a terminal line: visible text with colour or cursor codes around and inside it. */
const state = fc.tuple(csi, visible, csi, visible, csi).map(([a, x, b, y, c]) => ({ raw: a + x + b + y + c, plain: x + y }));
/** One printed line: a progress bar redrawn with "\r" ends in its last non-blank state. */
const line = fc.array(state, { minLength: 1, maxLength: 4 });

/** What a terminal leaves on screen for a line: its last non-blank state, trimmed. */
function shown(states: Array<{ plain: string }>): string {
  const kept = states.map((s) => s.plain.trim()).filter(Boolean);
  return kept[kept.length - 1] || "";
}

const LONE_SURROGATE = /[\uD800-\uDBFF](?![\uDC00-\uDFFF])|(?<![\uD800-\uDBFF])[\uDC00-\uDFFF]/;

describe("a finished cell's digest", () => {
  // Rule: a cell that ended well shows the last line it printed as a terminal
  // showed it -- no colour or cursor codes, a redrawn line's final state -- and
  // a failed one its exception line, coloured or not; the digest is at most 60
  // characters, never cuts a character in half, and is the whole line when
  // the line fits.
  // Generalises: a6a2c6eff, e3852fc72
  it("is the last line a terminal would show, clipped by characters", async () => {
    await fc.assert(
      fc.property(
        fc.array(line, { maxLength: 6 }),
        fc.constantFrom("\n", "\r\n"),
        fc.constantFrom("ValueError", "ZeroDivisionError", "pkg.HostError", "KeyboardInterrupt", "Error in f()"),
        visible,
        csi,
        fc.string({ unit: fc.constantFrom("😀", "🧬", "图", "a", " ", "\t"), minLength: 40, maxLength: 120 }),
        (lines, newline, kind, message, colour, long) => {
          const stdout = lines.map((states) => states.map((s) => s.raw).join("\r")).join(newline);
          const last = [...lines].reverse().map(shown).find(Boolean) || "";
          expect(outputDigest("ok", { stdout })).toBe(last);
          expect(outputDigest("stopped", { stdout })).toBe("");

          const headline = `${kind}: ${message}`.trim();
          const error = ["Traceback (most recent call last):", '  File "<cell 3>", line 1', colour + headline + (colour ? "\x1b[0m" : ""), stdout]
            .join(newline);
          const tail = errorHeadline(error);
          if (!/^(?:[A-Za-z_][\w.]*(?:Error|Exception|Interrupt|Exit)\b|Error\b)/.test(last)) expect(tail).toBe(headline);
          expect(outputDigest("failed", { error })).toBe(tail);

          for (const text of [last, long]) {
            const clipped = clipDigest(text);
            const flat = Array.from(text.replace(/\s+/g, " ").trim());
            expect(Array.from(clipped).length).toBeLessThanOrEqual(DIGEST_CHARS);
            expect(LONE_SURROGATE.test(clipped)).toBe(false);
            if (flat.length <= DIGEST_CHARS) expect(clipped).toBe(flat.join(""));
            else expect(clipped.endsWith("…") && flat.join("").startsWith(clipped.slice(0, -1))).toBe(true);
            expect(/[\x1b\r\n\t]/.test(clipped)).toBe(false);
          }
        },
      ),
    );
  });
});
