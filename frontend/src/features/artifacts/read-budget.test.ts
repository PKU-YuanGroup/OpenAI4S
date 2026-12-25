import { afterEach, describe, expect, it, vi } from "vitest";
import { resetStoreFields } from "../../stores/signal-field";
import {
  ApiError,
  ArtifactReadError,
  isApiStatus,
  isArtifactReadAborted,
  PREVIEW_READ_MAX_BYTES,
  PREVIEW_READ_TIMEOUT_MS,
  abortPreviewReads,
  beginPreviewRead,
  previewObjectUrl,
  readArtifactPrefix,
  readArtifactBytes,
  fetchArtifactText,
  setArtifactsFetch,
  THUMB_READ_CONCURRENCY,
  THUMB_READ_MAX_BYTES,
} from "./api";

function encoded(text: string): Uint8Array {
  return new TextEncoder().encode(text);
}

function streamed(
  chunks: Uint8Array[],
  hooks: {
    onCancel?: () => void;
    onPull?: () => void;
    neverClose?: boolean;
  } = {},
): ReadableStream<Uint8Array> {
  let index = 0;
  return new ReadableStream<Uint8Array>({
    pull(controller) {
      hooks.onPull?.();
      if (hooks.neverClose) return;
      if (index < chunks.length) controller.enqueue(chunks[index++]!);
      else controller.close();
    },
    cancel() {
      hooks.onCancel?.();
    },
  });
}

function responseOf(
  chunks: Uint8Array[],
  init: ResponseInit = {},
  hooks: { onCancel?: () => void; onPull?: () => void; neverClose?: boolean } = {},
): Response {
  return new Response(streamed(chunks, hooks), init);
}

function bodyless(headers: Record<string, string>, text = ""): Response {
  return {
    ok: true,
    status: 200,
    body: null,
    headers: new Headers(headers),
    text: async () => text,
  } as unknown as Response;
}

afterEach(() => {
  setArtifactsFetch(null);
  resetStoreFields();
});

describe("frozen preview read numbers (F1)", () => {
  it("pins the four constants by name and value", () => {
    expect(PREVIEW_READ_MAX_BYTES).toBe(8_388_608);
    expect(THUMB_READ_MAX_BYTES).toBe(262_144);
    expect(THUMB_READ_CONCURRENCY).toBe(4);
    expect(PREVIEW_READ_TIMEOUT_MS).toBe(15_000);
  });
});

describe("fetchArtifactText: strict mode (F2)", () => {
  it("returns the complete body when it is exactly at the limit", async () => {
    const chunk = new Uint8Array(6).fill(65);
    setArtifactsFetch(async () => responseOf([chunk, chunk]));
    await expect(fetchArtifactText("/api/v1/artifacts/a", { maxBytes: 12 })).resolves.toBe(
      "AAAAAA".repeat(2),
    );
  });

  it("stops at the first byte over the budget with no length header and cancels the reader", async () => {
    let cancelled = false;
    const chunk = new Uint8Array(8).fill(66);
    setArtifactsFetch(
      async () =>
        new Response(
          streamed([chunk, chunk, chunk, chunk], {
            onCancel: () => {
              cancelled = true;
            },
          }),
        ),
    );
    const error = await fetchArtifactText("/api/v1/artifacts/a", { maxBytes: 12 }).catch(
      (e: unknown) => e,
    );
    expect(error).toBeInstanceOf(ArtifactReadError);
    expect((error as ArtifactReadError).kind).toBe("too_large");
    expect((error as ArtifactReadError).maxBytes).toBe(12);
    expect((error as ArtifactReadError).bytes).toBe(12);
    expect(cancelled).toBe(true);
  });

  it("rejects a body that forges a small Content-Length", async () => {
    const chunk = new Uint8Array(8).fill(67);
    setArtifactsFetch(
      async () =>
        new Response(streamed([chunk, chunk, chunk]), {
          headers: { "content-length": "8" },
        }),
    );
    const error = await fetchArtifactText("/api/v1/artifacts/a", { maxBytes: 12 }).catch(
      (e: unknown) => e,
    );
    expect((error as ArtifactReadError).kind).toBe("too_large");
  });

  it("rejects from an oversized Content-Length before reading the body", async () => {
    let readers = 0;
    let cancelled = false;
    setArtifactsFetch(
      async () =>
        ({
          ok: true,
          status: 200,
          headers: new Headers({ "content-length": "9000000" }),
          body: {
            cancel: async () => {
              cancelled = true;
            },
            getReader: () => {
              readers += 1;
              throw new Error("the body must not be read");
            },
          },
        }) as unknown as Response,
    );
    const error = await fetchArtifactText("/api/v1/artifacts/big").catch((e: unknown) => e);
    expect((error as ArtifactReadError).kind).toBe("too_large");
    expect((error as ArtifactReadError).maxBytes).toBe(PREVIEW_READ_MAX_BYTES);
    expect(readers).toBe(0);
    expect(cancelled).toBe(true);
  });

  it("throws ApiError with the HTTP status for a non-2xx response", async () => {
    setArtifactsFetch(async () => new Response("server error", { status: 500 }));
    const error = await fetchArtifactText("/api/v1/artifacts/e").catch((e: unknown) => e);
    expect(error).toBeInstanceOf(ApiError);
    expect((error as ApiError).status).toBe(500);
    expect(isApiStatus(error, 500)).toBe(true);
  });

  it("times out a stalled body and reports timeout", async () => {
    setArtifactsFetch(
      async () =>
        new Response(
          new ReadableStream<Uint8Array>({
            pull() {
              /* never delivers, never closes */
            },
          }),
        ),
    );
    const error = await fetchArtifactText("/api/v1/artifacts/t", { timeoutMs: 25 }).catch(
      (e: unknown) => e,
    );
    expect((error as ArtifactReadError).kind).toBe("timeout");
    expect(isArtifactReadAborted(error)).toBe(false);
  });

  it("starts the clock again with every part only when asked: a slow body then arrives, a silent one still ends", async () => {
    vi.useFakeTimers();
    try {
      const parts = (count: number): Response => {
        let sent = 0;
        return new Response(new ReadableStream<Uint8Array>({
          async pull(controller) {
            if (sent === count) return new Promise<void>(() => {});
            await new Promise((resolve) => setTimeout(resolve, 60));
            controller.enqueue(encoded("abc")); sent += 1;
            if (sent === 4) controller.close();
          },
        }));
      };
      const outcome = async (count: number, timeoutRestarts?: boolean): Promise<unknown> => {
        setArtifactsFetch(async () => parts(count));
        const read = readArtifactBytes("/api/v1/artifacts/t", { timeoutMs: 100, timeoutRestarts }).then((bytes) => bytes.length, (error: ArtifactReadError) => error.kind);
        await vi.advanceTimersByTimeAsync(1_000);
        return read;
      };
      expect([await outcome(4, true), await outcome(4), await outcome(2, true), await outcome(0, true)]).toEqual([12, "timeout", "timeout", "timeout"]);
    } finally {
      vi.useRealTimers();
    }
  });

  it("reports an external abort as aborted, not as a failed read", async () => {
    setArtifactsFetch(async (_url, init) => {
      const signal = init?.signal;
      return new Response(
        new ReadableStream<Uint8Array>({
          start(controller) {
            signal?.addEventListener("abort", () => {
              controller.error(new DOMException("aborted", "AbortError"));
            });
          },
          pull() {
            /* waits for the abort */
          },
        }),
      );
    });
    const controller = new AbortController();
    const read = fetchArtifactText("/api/v1/artifacts/c", { signal: controller.signal });
    controller.abort();
    const error = await read.catch((e: unknown) => e);
    expect((error as ArtifactReadError).kind).toBe("aborted");
    expect(isArtifactReadAborted(error)).toBe(true);
  });
});

describe("fetchArtifactText: no-body fallback rule (F2)", () => {
  it("falls back to response.text() only for identity encoding with a small known length", async () => {
    setArtifactsFetch(async () => bodyless({ "content-length": "5" }, "hello"));
    await expect(fetchArtifactText("/api/v1/artifacts/n")).resolves.toBe("hello");
  });

  it("refuses a compressed body it cannot size while streaming", async () => {
    setArtifactsFetch(async () =>
      bodyless({ "content-length": "5", "content-encoding": "gzip" }, "hello"),
    );
    const error = await fetchArtifactText("/api/v1/artifacts/n").catch((e: unknown) => e);
    expect((error as ArtifactReadError).kind).toBe("too_large");
  });

  it("refuses a body whose size is not knowable at all", async () => {
    setArtifactsFetch(async () => bodyless({}, "hello"));
    const error = await fetchArtifactText("/api/v1/artifacts/n").catch((e: unknown) => e);
    expect((error as ArtifactReadError).kind).toBe("too_large");
  });
});

describe("readArtifactPrefix: prefix mode (F2)", () => {
  it("returns a complete prefix with truncated false below the budget", async () => {
    setArtifactsFetch(async () => responseOf([encoded("complete file")]));
    await expect(
      readArtifactPrefix("/api/v1/artifacts/p", { maxBytes: 100 }),
    ).resolves.toEqual({ text: "complete file", truncated: false, encoding: "utf-8" });
  });

  it("stops exactly at the budget, cancels the reader and marks truncated", async () => {
    let cancelled = false;
    const chunk = encoded("0123456789");
    setArtifactsFetch(
      async () =>
        new Response(
          streamed([chunk, chunk], {
            onCancel: () => {
              cancelled = true;
            },
          }),
        ),
    );
    const read = await readArtifactPrefix("/api/v1/artifacts/p", { maxBytes: 10 });
    expect(read).toEqual({ text: "0123456789", truncated: true, encoding: "utf-8" });
    expect(cancelled).toBe(true);
  });

  it("a file whose declared length is exactly the budget is complete, not partial", async () => {
    const chunk = encoded("0123456789");
    setArtifactsFetch(
      async () =>
        new Response(streamed([chunk]), { headers: { "content-length": "10" } }),
    );
    const read = await readArtifactPrefix("/api/v1/artifacts/p", { maxBytes: 10 });
    expect(read).toEqual({ text: "0123456789", truncated: false, encoding: "utf-8" });
  });

  it("drops an incomplete trailing UTF-8 sequence instead of emitting a replacement character", async () => {
    const text = "AAAAAAAAA" + "é" + "Z";
    setArtifactsFetch(async () => responseOf([encoded(text)]));
    const read = await readArtifactPrefix("/api/v1/artifacts/p", { maxBytes: 10 });
    expect(read.truncated).toBe(true);
    expect(read.text).toBe("AAAAAAAAA");
    expect(read.text).not.toContain("\uFFFD");
  });

  it("revokes blob URLs only for the preview being repainted or already detached", () => {
    const revoked: string[] = [];
    let n = 0;
    vi.stubGlobal("URL", {
      createObjectURL: () => `blob:${++n}`,
      revokeObjectURL: (url: string) => {
        revoked.push(url);
      },
    });
    class Owner {
      isConnected = true;
      private kids: Owner[] = [];
      contains(node: unknown): boolean {
        return node === this || this.kids.some((kid) => kid.contains(node));
      }
    }
    const dock = new Owner();
    const modal = new Owner();
    const dockUrl = previewObjectUrl(new Uint8Array([1]), "image/png", dock as unknown as Element);
    const modalUrl = previewObjectUrl(new Uint8Array([2]), "application/pdf", modal as unknown as Element);
    beginPreviewRead(modal as unknown as Element);
    expect(revoked).toEqual([modalUrl]);
    dock.isConnected = false;
    abortPreviewReads();
    expect(revoked).toContain(dockUrl);
    expect(revoked.filter((url) => url === dockUrl)).toHaveLength(1);
    vi.unstubAllGlobals();
  });

  it("returns every byte of a binary body and rejects a body past the budget", async () => {
    const raw = new Uint8Array([0xff, 0xfe, 0x00, 0x41]);
    setArtifactsFetch(async () => responseOf([raw]));
    await expect(readArtifactBytes("/api/v1/artifacts/b", { maxBytes: 4 })).resolves.toEqual(raw);
    setArtifactsFetch(async () => responseOf([raw]));
    const error = await readArtifactBytes("/api/v1/artifacts/b", { maxBytes: 3 }).catch(
      (caught: unknown) => caught,
    );
    expect(error).toBeInstanceOf(ArtifactReadError);
    expect((error as ArtifactReadError).kind).toBe("too_large");
  });

  it("decodes multi-byte characters that fit wholly inside the prefix", async () => {
    setArtifactsFetch(async () => responseOf([encoded("中文报告")]));
    // "中文报告" is 12 UTF-8 bytes; reading exactly to the budget keeps every
    // whole character and marks the read truncated.
    await expect(readArtifactPrefix("/api/v1/artifacts/p", { maxBytes: 12 })).resolves.toEqual({
      text: "中文报告",
      truncated: true,
      encoding: "utf-8",
    });
  });

  it("decodes a GBK/GB18030 file as GB18030 and says so (UP-4)", async () => {
    // "患者编号,年龄\n张三,42\n" in GBK.
    const gbk = new Uint8Array([
      0xbb, 0xbc, 0xd5, 0xdf, 0xb1, 0xe0, 0xba, 0xc5, 0x2c, 0xc4, 0xea, 0xc1, 0xe4, 0x0a,
      0xd5, 0xc5, 0xc8, 0xfd, 0x2c, 0x34, 0x32, 0x0a,
    ]);
    setArtifactsFetch(async () => responseOf([gbk]));
    const seen: string[] = [];
    await expect(
      fetchArtifactText("/api/v1/artifacts/g", { onEncoding: (e) => seen.push(e) }),
    ).resolves.toBe("患者编号,年龄\n张三,42\n");
    expect(seen).toEqual(["gb18030"]);
    // A prefix cut inside a double-byte character drops the half character.
    setArtifactsFetch(async () => responseOf([gbk]));
    const prefix = await readArtifactPrefix("/api/v1/artifacts/g", { maxBytes: 3 });
    expect(prefix).toEqual({ text: "患", truncated: true, encoding: "gb18030" });
  });
});

// ART-2: "Retry reading" sat on every over-limit state, where a second read
// can only be refused again.
describe("read failures that a retry cannot change", () => {
  it("offers no retry for a file over the read limit, and carries its declared size", async () => {
    const { readRetryHelps } = await import("./copy");
    setArtifactsFetch(async () => new Response("x", { headers: { "content-length": "17825792" } }));
    const error = await fetchArtifactText("/api/v1/artifacts/big").catch((caught: unknown) => caught);
    expect((error as ArtifactReadError).kind).toBe("too_large");
    expect((error as ArtifactReadError).declared).toBe(17825792);
    expect(readRetryHelps(error)).toBe(false);
    expect(readRetryHelps(new ArtifactReadError("timeout", "slow", { maxBytes: 8 }))).toBe(true);
    expect(readRetryHelps(new ApiError(null, 503))).toBe(true);
    setArtifactsFetch(null);
  });
});

// P1-2: an exact version that exists but whose snapshot is gone or corrupt is
// a 404 like an unknown one; only the body's code tells them apart.
describe("an exact version whose snapshot is unavailable", () => {
  const unavailable = () =>
    new Response(
      JSON.stringify({ error: "artifact version snapshot is unavailable", code: "artifact_version_unavailable", status: 404 }),
      { status: 404, headers: { "content-type": "application/json; charset=utf-8" } },
    );

  it("says so, offers no retry, and is told apart from a plain 404", async () => {
    const { filesT, readFailureText, readRetryHelps } = await import("./copy");
    const { isSnapshotUnavailable } = await import("./api");
    setArtifactsFetch(async () => unavailable());
    const error = await fetchArtifactText("/api/v1/artifacts/versions/v-1").catch((e: unknown) => e);
    expect(error).toBeInstanceOf(ApiError);
    expect((error as ApiError).status).toBe(404);
    expect(isSnapshotUnavailable(error)).toBe(true);
    expect(readFailureText(error)).toBe(filesT("files.version.snapshotUnavailable"));
    expect(readRetryHelps(error)).toBe(false);

    setArtifactsFetch(async () =>
      new Response(JSON.stringify({ error: "artifact not found", code: "not_found" }), {
        status: 404,
        headers: { "content-type": "application/json" },
      }),
    );
    const missing = await readArtifactBytes("/api/v1/artifacts/versions/v-2").catch((e: unknown) => e);
    expect(isSnapshotUnavailable(missing)).toBe(false);
    expect(readFailureText(missing)).toBe(filesT("viewer.read.failedStatus", 404));
    expect(readRetryHelps(missing)).toBe(true);
  });

  // A large read the daemon could not stage (full data volume, no free
  // descriptor) says nothing about the snapshot: Retry stays (review E-1).
  it("keeps Retry for a read the daemon could not stage (503)", async () => {
    const { filesT, readFailureText, readRetryHelps } = await import("./copy");
    const { exactSnapshotGone, isSnapshotUnavailable } = await import("./api");
    setArtifactsFetch(async () =>
      new Response(
        JSON.stringify({ error: "artifact version could not be prepared for reading", code: "artifact_read_staging_failed", status: 503 }),
        { status: 503, headers: { "content-type": "application/json; charset=utf-8" } },
      ),
    );
    const error = await readArtifactBytes("/api/v1/artifacts/versions/v-big").catch((e: unknown) => e);
    expect(error).toBeInstanceOf(ApiError);
    expect((error as ApiError).status).toBe(503);
    expect((error as ApiError).code).toBe("artifact_read_staging_failed");
    expect(isSnapshotUnavailable(error)).toBe(false);
    expect(readRetryHelps(error)).toBe(true);
    expect(readFailureText(error)).toBe(filesT("viewer.read.failedStatus", 503));
    // The probe an <img> failure asks (Notebook figures) does not call it gone.
    await expect(exactSnapshotGone("/api/v1/artifacts/versions/v-big")).resolves.toBe(false);
  });

  it("reads only a small JSON error body, and cancels any other unread", async () => {
    const { isSnapshotUnavailable, responseError } = await import("./api");
    let cancelled = 0;
    const big = JSON.stringify({ code: "artifact_version_unavailable", padding: "x".repeat(20000) });
    const large = new Response(streamed([encoded(big)], { onCancel: () => (cancelled += 1) }), {
      status: 404,
      headers: { "content-type": "application/json", "content-length": String(big.length) },
    });
    expect(isSnapshotUnavailable(await responseError(large))).toBe(false);
    const html = new Response(streamed([encoded("<h1>gateway</h1>")], { onCancel: () => (cancelled += 1) }), {
      status: 404,
      headers: { "content-type": "text/html" },
    });
    expect(isSnapshotUnavailable(await responseError(html))).toBe(false);
    expect(cancelled).toBe(2);
    const garbled = new Response("{not json", {
      status: 404,
      headers: { "content-type": "application/json", "content-length": "9" },
    });
    expect(isSnapshotUnavailable(await responseError(garbled))).toBe(false);
    // A body's own `status` field (a domain state, say) never replaces the
    // status line a byte read answered with.
    const domain = new Response(JSON.stringify({ error: "x", code: "c", status: "failed" }), {
      status: 409,
      headers: { "content-type": "application/json" },
    });
    const error = await responseError(domain);
    expect([error.status, error.code]).toEqual([409, "c"]);
  });

  it("lets an image that failed ask why, without downloading a version that works", async () => {
    const { exactSnapshotGone } = await import("./api");
    let cancelled = 0;
    setArtifactsFetch(async (url) =>
      url.endsWith("/gone")
        ? unavailable()
        : new Response(streamed([new Uint8Array(4096)], { onCancel: () => (cancelled += 1) }), {
            headers: { "content-length": "4096", "content-type": "image/png" },
          }),
    );
    expect(await exactSnapshotGone("/api/v1/artifacts/versions/gone")).toBe(true);
    expect(await exactSnapshotGone("/api/v1/artifacts/versions/fine")).toBe(false);
    // Refused at its declared length: the working image's body is never read.
    expect(cancelled).toBe(1);
    setArtifactsFetch(async () => {
      throw new TypeError("network down");
    });
    expect(await exactSnapshotGone("/api/v1/artifacts/versions/offline")).toBe(false);
  });
});
