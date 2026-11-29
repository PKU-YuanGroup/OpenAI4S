import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import * as admission from "../send/admission";
import {
  CLIENT_REQUEST_ID_RE,
  executionPosition,
  forgetStamp,
  mintClientRequestId,
  outstandingStamps,
  rememberStamp,
  stampGraceLeft,
  stampWithinGrace,
} from "./receipts";

class MemoryStorage {
  readonly data = new Map<string, string>();
  get length(): number {
    return this.data.size;
  }
  key(index: number): string | null {
    return [...this.data.keys()][index] ?? null;
  }
  getItem(key: string): string | null {
    return this.data.has(key) ? (this.data.get(key) as string) : null;
  }
  setItem(key: string, value: string): void {
    this.data.set(key, String(value));
  }
  removeItem(key: string): void {
    this.data.delete(key);
  }
}

const PREFIX = "openai4s.test-receipt.f-1.";

describe("receipt ids", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("mints 128 bits as 32 lowercase hex, distinct per call", () => {
    const first = mintClientRequestId();
    const second = mintClientRequestId();
    expect(first).toMatch(CLIENT_REQUEST_ID_RE);
    expect(second).toMatch(CLIENT_REQUEST_ID_RE);
    expect(first).not.toBe(second);
  });

  it("refuses rather than fall back without a platform CSPRNG", () => {
    vi.stubGlobal("crypto", {});
    expect(() => mintClientRequestId()).toThrow(/getRandomValues/);
  });

  it("is the same helper the chat send path re-exports", () => {
    expect(admission.mintClientRequestId).toBe(mintClientRequestId);
    expect(admission.executionPosition).toBe(executionPosition);
  });

  it("places an execution in a snapshot: 0 running, n queued, null gone", () => {
    const snapshot = {
      owner: { execution_id: "run" },
      queue: [{ execution_id: "q", queue_position: 2 }, { execution_id: "q0", queue_position: 0 }],
    };
    expect(executionPosition(snapshot, "run")).toBe(0);
    expect(executionPosition(snapshot, "q")).toBe(2);
    expect(executionPosition(snapshot, "q0")).toBe(1);
    expect(executionPosition(snapshot, "gone")).toBeNull();
    expect(executionPosition(null, "run")).toBeNull();
    expect(executionPosition(snapshot, "")).toBeNull();
  });
});

describe("receipt stamps", () => {
  let store: MemoryStorage;

  beforeEach(() => {
    store = new MemoryStorage();
    vi.stubGlobal("localStorage", store);
    vi.useFakeTimers();
    vi.setSystemTime(1_700_000_000_000);
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  it("keeps one independent key per id, oldest first, ties broken on the id", () => {
    rememberStamp(PREFIX, "b");
    rememberStamp(PREFIX, "a");
    vi.setSystemTime(1_700_000_000_005);
    rememberStamp(PREFIX, "c");
    store.setItem("openai4s.test-receipt.f-2.z", "1");
    expect(outstandingStamps(PREFIX)).toEqual(["a", "b", "c"]);
    forgetStamp(PREFIX, "b");
    expect(outstandingStamps(PREFIX)).toEqual(["a", "c"]);
    // The value is the mint time and nothing else.
    expect(store.getItem(PREFIX + "c")).toBe("1700000000005");
  });

  it("protects a fresh stamp for its grace, and a corrupt or future one not at all", () => {
    rememberStamp(PREFIX, "fresh");
    expect(stampWithinGrace(PREFIX, "fresh", 60_000)).toBe(true);
    expect(stampGraceLeft(PREFIX, "fresh", 60_000)).toBe(60_000);
    vi.setSystemTime(1_700_000_045_000);
    expect(stampGraceLeft(PREFIX, "fresh", 60_000)).toBe(15_000);
    vi.setSystemTime(1_700_000_061_000);
    expect(stampWithinGrace(PREFIX, "fresh", 60_000)).toBe(false);
    expect(stampGraceLeft(PREFIX, "fresh", 60_000)).toBe(0);
    for (const value of ["not-a-number", "0", String(Date.now() + 60_000)]) {
      store.setItem(PREFIX + "bad", value);
      expect(stampWithinGrace(PREFIX, "bad", 60_000)).toBe(false);
      expect(stampGraceLeft(PREFIX, "bad", 60_000)).toBe(0);
    }
    expect(stampWithinGrace(PREFIX, "never", 60_000)).toBe(false);
  });

  it("survives storage that refuses every access (private mode, blocked site data)", () => {
    vi.stubGlobal("localStorage", {
      get length(): number {
        throw new Error("denied");
      },
      key: () => {
        throw new Error("denied");
      },
      getItem: () => {
        throw new Error("denied");
      },
      setItem: () => {
        throw new Error("denied");
      },
      removeItem: () => {
        throw new Error("denied");
      },
    });
    expect(() => rememberStamp(PREFIX, "x")).not.toThrow();
    expect(() => forgetStamp(PREFIX, "x")).not.toThrow();
    expect(outstandingStamps(PREFIX)).toEqual([]);
    expect(stampWithinGrace(PREFIX, "x", 60_000)).toBe(false);
    expect(stampGraceLeft(PREFIX, "x", 60_000)).toBe(0);
  });
});
