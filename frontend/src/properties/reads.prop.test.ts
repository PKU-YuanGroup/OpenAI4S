import { afterEach, describe, expect, it } from "vitest";

import {
  ApiError,
  fetchArtifactText,
  looksBinary,
  readArtifactPrefix,
  setArtifactsFetch,
} from "../features/artifacts/api";
import { fc } from "./fc";

/**
 * Properties of reading an artifact's bytes (`features/artifacts/api.ts`):
 * budgeted text reads, their errors, and the binary sniff that decides
 * whether bytes are shown as text at all.
 */

afterEach(() => setArtifactsFetch(null));

/** Text without a leading byte-order mark: ASCII, accents, CJK, emoji, newlines. */
const fileText = fc
  .array(fc.constantFrom("a", "Z", "0", " ", "\n", "é", "基因", "😀", ","), {
    maxLength: 24,
  })
  .map((parts) => parts.join(""));

/** A body served as `chunks` with the given headers, read as a stream. */
function streamed(
  bytes: Uint8Array,
  cuts: number[],
  headers: Record<string, string>,
  status = 200,
): Response {
  const points = [...new Set(cuts.map((c) => c % (bytes.length + 1)))].sort(
    (a, b) => a - b,
  );
  const chunks: Uint8Array[] = [];
  let from = 0;
  for (const at of [...points, bytes.length]) {
    if (at > from) chunks.push(bytes.slice(from, at));
    from = Math.max(from, at);
  }
  const lower = Object.fromEntries(
    Object.entries(headers).map(([k, v]) => [k.toLowerCase(), v]),
  );
  return {
    ok: status >= 200 && status < 300,
    status,
    headers: { get: (name: string) => lower[name.toLowerCase()] ?? null },
    body: new ReadableStream<Uint8Array>({
      start(controller) {
        for (const chunk of chunks) controller.enqueue(chunk);
        controller.close();
      },
    }),
  } as unknown as Response;
}

describe("reading an artifact's bytes", () => {
  /**
   * Rule: a budgeted prefix read returns a prefix of the file, says
   * "complete" only of the whole file, and says it whenever it can know --
   * the body ended inside the budget, or an uncompressed body declared
   * exactly the length that arrived -- however the bytes are chunked.
   * Generalises: 6449e79a6
   */
  it("reads a prefix that is whole exactly when it can know so", async () => {
    await fc.assert(
      fc.asyncProperty(
        fileText,
        fc.integer({ min: 1, max: 80 }),
        fc.array(fc.nat(), { maxLength: 4 }),
        fc.boolean(),
        fc.constantFrom("", "identity", "gzip"),
        async (text, budget, cuts, declare, encoding) => {
          const bytes = new TextEncoder().encode(text);
          const headers: Record<string, string> = {};
          if (declare) headers["Content-Length"] = String(bytes.length);
          if (encoding) headers["Content-Encoding"] = encoding;
          setArtifactsFetch(async () => streamed(bytes, cuts, headers));
          const read = await readArtifactPrefix("/a", { maxBytes: budget });
          expect(text.startsWith(read.text)).toBe(true);
          if (!read.truncated) expect(read.text).toBe(text);
          const provable =
            bytes.length < budget ||
            (declare && encoding !== "gzip" && bytes.length <= budget);
          if (provable) expect(read.truncated).toBe(false);
        },
      ),
    );
  });

  /**
   * Rule: a read the server refuses keeps the HTTP status of the refusal,
   * whatever its JSON error body carries (a `status` field included); the
   * body lends only its code and message.
   * Generalises: eda10dba6
   */
  it("keeps a refused read's HTTP status, whatever its error body says", async () => {
    await fc.assert(
      fc.asyncProperty(
        fc.integer({ min: 400, max: 599 }),
        fc.record(
          {
            status: fc.oneof(
              fc.integer({ min: 100, max: 599 }),
              fc.string({ maxLength: 3 }),
            ),
            code: fc.constantFrom(
              "artifact_version_unavailable",
              "not_found",
              "x",
            ),
            error: fc.string({ maxLength: 8 }),
          },
          { requiredKeys: [] },
        ),
        fc.boolean(),
        async (status, body, prefix) => {
          const bytes = new TextEncoder().encode(JSON.stringify(body));
          setArtifactsFetch(async () =>
            streamed(bytes, [], { "content-type": "application/json" }, status),
          );
          const error = await (
            prefix
              ? readArtifactPrefix("/a", { maxBytes: 64 })
              : fetchArtifactText("/a")
          ).then(
            () => null,
            (e: unknown) => e,
          );
          expect(error).toBeInstanceOf(ApiError);
          expect((error as ApiError).status).toBe(status);
          expect((error as ApiError).code).toBe(body.code ?? "");
        },
      ),
    );
  });

  /**
   * Rule: a protein or nucleotide sequence written on one line -- any length,
   * any mix of upper and lower case, after a FASTA header -- is text, while
   * base64 of random bytes is still recognised as an encoded blob.
   * Generalises: f4e42ce89
   */
  it("reads a one-line sequence as text and a random base64 blob as binary", async () => {
    const residues = fc.constantFrom(..."ACDEFGHIKLMNPQRSTVWYacgtnN");
    const sequence = fc
      .tuple(
        fc.option(
          fc.constantFrom(
            ">sp|P0DTC2|SPIKE_SARS2 Spike glycoprotein\n",
            ">chr1 1273 bp\n",
            ">seq_17\n",
          ),
          {
            nil: "",
          },
        ),
        fc.array(residues, { minLength: 1200, maxLength: 4000 }),
        fc.option(fc.nat({ max: 99999 }), { nil: undefined }),
      )
      .map(
        ([header, letters, serial]) =>
          header +
          letters.join("") +
          (serial === undefined ? "" : String(serial)),
      );
    await fc.assert(
      fc.property(sequence, (s) => {
        expect(looksBinary(s)).toBe(false);
      }),
    );
    await fc.assert(
      fc.property(
        fc.noBias(fc.uint8Array({ minLength: 900, maxLength: 3000 })),
        (raw) => {
          expect(looksBinary(btoa(String.fromCharCode(...raw)))).toBe(true);
        },
      ),
    );
  });
});
