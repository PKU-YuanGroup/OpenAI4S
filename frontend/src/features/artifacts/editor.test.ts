import { afterEach, describe, expect, it, vi } from "vitest";
import { LANG, setLang } from "../../i18n/runtime";
import { ApiError, setArtifactsFetch } from "./api";
import { filesT } from "./copy";
import { ArtifactEditorStore, EDITOR_MAX_BYTES, readEditorHead, type EditorIO } from "./editor";

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason: unknown) => void;
  const promise = new Promise<T>((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
}
function fixture() {
  const io: EditorIO = {
    head: vi.fn(async (_id, versionId) => ({ versionId: versionId || "v2", sizeBytes: 3, checksum: "a".repeat(64) })),
    text: vi.fn().mockResolvedValue("old"),
    save: vi.fn(async (id, _version, content) => ({ ok: true, artifact_id: id, version_id: "v2", size_bytes: new TextEncoder().encode(content).length, unchanged: false })),
  };
  const store = new ArtifactEditorStore(io);
  const artifact = { id: "a", version_id: "v1", filename: "notes.txt" };
  return { io, store, artifact };
}
async function ready(store: ArtifactEditorStore, artifact = { id: "a", version_id: "v1" }, session = "s") {
  const editor = store.open(session, artifact);
  await vi.waitFor(() => expect(editor.phase).not.toBe("loading"));
  return editor;
}
afterEach(() => setArtifactsFetch(null));

describe("conditional editor lifecycle", () => {
  it("sends nothing during loading or after a failed read, and freezes the version before awaits", async () => {
    const { io, store, artifact } = fixture();
    const body = deferred<string>();
    vi.mocked(io.text).mockReturnValue(body.promise);
    const editor = store.open("s", artifact);
    artifact.version_id = "v2";
    expect(editor.canSave).toBe(false);
    await editor.save();
    expect(io.save).not.toHaveBeenCalled();
    await vi.waitFor(() => expect(io.text).toHaveBeenCalledWith("v1", EDITOR_MAX_BYTES / 2, "a".repeat(64)));
    body.reject(new Error("read failed"));
    await vi.waitFor(() => expect(editor.problem).toBe("load"));
    await editor.save();
    expect(io.save).not.toHaveBeenCalled();
    vi.mocked(io.text).mockResolvedValue("old");
    await editor.load();
    expect(editor.baseline?.versionId).toBe("v1");
    editor.change("changed");
    await editor.save();
    expect(io.save).toHaveBeenCalledWith("a", "v1", "changed");
  });

  it("retains the immutable baseline and draft across mutable rows, redraws and sessions", async () => {
    const { store, artifact } = fixture();
    const editor = await ready(store, artifact);
    editor.change("草稿🙂");
    artifact.version_id = "v9";
    expect(store.open("s", artifact)).toBe(editor);
    expect(editor.text).toBe("草稿🙂");
    expect(editor.baseline).toEqual({ sessionId: "s", artifactId: "a", versionId: "v1", original: "old" });
    expect(store.drafts.get(JSON.stringify(["s", "a", "v1"]))).toBe(editor);
    const other = await ready(store, artifact, "other");
    expect(other).not.toBe(editor);
    expect(other.baseline?.versionId).toBe("v9");
    expect(other.text).toBe("old");
    expect(store.needsLeaveConfirmation).toBe(true);
  });

  it("freezes pending writes, deduplicates clicks and retains state through an early event", async () => {
    const { io, store, artifact } = fixture();
    const response = deferred<unknown>();
    vi.mocked(io.save).mockReturnValue(response.promise);
    const editor = await ready(store, artifact);
    editor.change("new");
    const saving = editor.save();
    expect(editor.phase).toBe("saving");
    expect(editor.change("later")).toBe(false);
    await editor.save();
    artifact.version_id = "v2";
    expect(store.open("s", artifact)).toBe(editor);
    expect(editor.baseline?.versionId).toBe("v1");
    expect(store.discard(editor)).toBe(false);
    response.resolve({ ok: true, artifact_id: "a", version_id: "v2", size_bytes: 3, unchanged: false });
    expect(await saving).not.toBeNull();
    expect(io.save).toHaveBeenCalledTimes(1);
    expect(store.drafts.size).toBe(0);
  });

  it.each([new Error("response lost"), null, "invalid JSON", {}, { ok: true, artifact_id: "a", version_id: "v2" }])("reconciles unknown results without another POST or clearing the draft (%s)", async (result) => {
    const { io, store } = fixture();
    vi.mocked(io.save).mockImplementation(async () => { if (result instanceof Error) throw result; return result; });
    const editor = await ready(store);
    editor.change("new");
    vi.mocked(io.text).mockResolvedValue("new");
    expect(await editor.save()).toBeNull();
    expect(editor.problem).toBe("unknown");
    expect(editor.observed).toEqual({ versionId: "v2", matchesDraft: true });
    expect(editor.text).toBe("new");
    expect(editor.baseline?.original).toBe("old");
    expect(store.needsLeaveConfirmation).toBe(true);
    expect(store.drafts.size).toBe(1);
    await editor.save();
    await editor.check();
    expect(io.save).toHaveBeenCalledTimes(1);
    // The reconciliation read is bounded by the draft it compares against, not
    // by the store's whole budget: its result is never retained, so the old
    // EDITOR_MAX_BYTES let ten drafts issue 80 MiB of pure-overhead reads.
    expect(io.text).toHaveBeenLastCalledWith("v2", 3, "a".repeat(64));
  });

  it("keeps conflict bytes when reconciliation differs or fails; discard creates a new baseline", async () => {
    const { io, store, artifact } = fixture();
    const editor = await ready(store, artifact);
    editor.change("mine");
    vi.mocked(io.save).mockRejectedValue(new ApiError({ code: "artifact_version_conflict" }, 409));
    await editor.save();
    expect(editor.problem).toBe("conflict");
    expect(editor.observed?.matchesDraft).toBe(false);
    vi.mocked(io.head).mockRejectedValue(new Error("deleted"));
    await editor.check();
    expect(editor.checkFailed).toBe(true);
    expect(editor.observed).toBeNull();
    expect(editor.text).toBe("mine");
    expect(store.discard(editor)).toBe(true);
    vi.mocked(io.head).mockResolvedValue({ versionId: "v2", sizeBytes: 3, checksum: "a".repeat(64) });
    const next = await ready(store, { ...artifact, version_id: "v2" });
    expect(next.baseline?.versionId).toBe("v2");
    expect(next.text).toBe("old");
    expect(io.save).toHaveBeenCalledTimes(1);
  });

  it("never treats a pinned artifact as editable", async () => {
    const { store, io, artifact } = fixture();
    const editor = store.open("s", { ...artifact, _exactVersion: true });
    await editor.save();
    expect(editor.canSave).toBe(false);
    expect(io.text).not.toHaveBeenCalled();
    expect(io.save).not.toHaveBeenCalled();
  });
});

/**
 * The session gate refuses a person's change while a run holds the workspace,
 * before it writes anything. The editor took that for a refusal of the draft:
 * it said "The save was rejected", gave no reason, and closed the draft for
 * good, so the edit could only be copied out or discarded after the run.
 */
describe("a save refused because the session is running", () => {
  /** The gate's own answer (`_external_artifact_mutation`). */
  const busy = () => new ApiError({
    error: "session workspace is busy with another execution", code: "trusted_capture_busy", status: 409, request_id: "r1",
  }, 409);

  it("wrote nothing: the draft stays open, and can be saved again when the run is over", async () => {
    const { io, store, artifact } = fixture();
    const editor = await ready(store, artifact);
    editor.change("mine");
    const reads = vi.mocked(io.head).mock.calls.length;
    vi.mocked(io.save).mockRejectedValueOnce(busy());
    expect(await editor.save()).toBeNull();
    expect([editor.problem, editor.phase, editor.canSave]).toEqual(["busy", "ready", true]);
    // A refusal is an answer, not a lost one: there is no version to go and check.
    expect(io.head).toHaveBeenCalledTimes(reads);
    expect(store.needsLeaveConfirmation).toBe(true);
    // The reason stays on screen while the person goes on editing.
    expect(editor.change("mine, and more")).toBe(true);
    expect(editor.problem).toBe("busy");
    vi.mocked(io.save).mockRejectedValueOnce(busy());
    expect(await editor.save()).toBeNull();
    expect(editor.problem).toBe("busy");
    expect(await editor.save()).not.toBeNull();
    // Every attempt names the version the draft was made from.
    expect(vi.mocked(io.save).mock.calls.map(([, version, content]) => [version, content])).toEqual([
      ["v1", "mine"], ["v1", "mine, and more"], ["v1", "mine, and more"],
    ]);
    expect(store.drafts.size).toBe(0);
  });

  it("the refusal is said also after an input that did not fit", async () => {
    // The view puts "this input was not accepted" above every other message, so
    // the refused save went without a word, and the draft looked saved.
    const { io, store } = fixture();
    const editor = await ready(store);
    expect(editor.change("mine")).toBe(true);
    expect(editor.change("x".repeat(EDITOR_MAX_BYTES + 1))).toBe(false);
    expect(editor.inputAtCapacity).toBe(true);
    vi.mocked(io.save).mockRejectedValueOnce(busy());
    expect(await editor.save()).toBeNull();
    expect([editor.problem, editor.inputAtCapacity, editor.text]).toEqual(["busy", false, "mine"]);
  });

  it("a file the run changed meanwhile is still a conflict, not overwritten", async () => {
    const { io, store, artifact } = fixture();
    const editor = await ready(store, artifact);
    editor.change("mine");
    vi.mocked(io.save).mockRejectedValueOnce(busy());
    await editor.save();
    vi.mocked(io.save).mockRejectedValueOnce(new ApiError({ code: "artifact_version_conflict" }, 409));
    await editor.save();
    expect([editor.problem, editor.canSave, editor.text]).toEqual(["conflict", false, "mine"]);
  });

  it.each([
    [409, {}], [409, { code: "session_deleting" }], [400, {}], [403, {}], [404, {}], [415, {}],
    // The gate's code on another status is not the gate's answer.
    [400, { code: "trusted_capture_busy" }],
  ])("any other refusal still closes the draft (%i %j)", async (status, body) => {
    const { io, store, artifact } = fixture();
    const editor = await ready(store, artifact);
    editor.change("mine");
    vi.mocked(io.save).mockRejectedValueOnce(new ApiError(body, status));
    await editor.save();
    expect([editor.problem, editor.canSave, editor.text]).toEqual(["rejected", false, "mine"]);
  });

  it.each([
    ["zh", /会话正忙[^]*继续修改[^]*当前任务或后台任务结束后/],
    ["en", /session was busy[^]*still be edited[^]*when the current run or background job finishes/],
  ] as const)("says why, and what to do next, in %s", async (lang, says) => {
    const before = LANG;
    try {
      await setLang(lang);
      expect(filesT("editor.problem.busy")).toMatch(says);
    } finally { await setLang(before); }
  });
});

describe("draft byte accounting (AUDIT P08)", () => {
  it("encodes only the edited text per keystroke, however many drafts are open", async () => {
    const { store } = fixture();
    const editors = [];
    for (let i = 0; i < 4; i++) editors.push(await ready(store, { id: String(i), version_id: "v1" }));
    const encode = vi.spyOn(TextEncoder.prototype, "encode");
    try {
      for (const text of ["o", "ol", "old!", "old 中文🙂"]) expect(editors[0]!.change(text)).toBe(true);
      expect(encode).toHaveBeenCalledTimes(4);
    } finally {
      encode.mockRestore();
    }
    // The kept counts are still the true UTF-8 sizes: "old" is 3 bytes.
    const utf8 = (text: string) => new TextEncoder().encode(text).byteLength;
    expect(store.bytes).toBe(3 * 4 + 3 * 3 + utf8("old 中文🙂"));
    expect(editors[0]!.change("🙂".repeat(EDITOR_MAX_BYTES / 4))).toBe(false);
    expect(editors[0]!.inputAtCapacity).toBe(true);
  });
});

describe("UTF-8 BOM files (ART-13)", () => {
  const BOM = "﻿";

  it("edits without the BOM and saves it back first, never after typed text", async () => {
    const { io, store } = fixture();
    vi.mocked(io.text).mockResolvedValue(BOM + "患者编号,年龄\nP001,42\n");
    const editor = await ready(store, { id: "a", version_id: "v1" });
    expect(editor.text).toBe("患者编号,年龄\nP001,42\n");
    expect(editor.text.charCodeAt(0)).not.toBe(0xfeff);
    expect(editor.dirty).toBe(false);
    editor.change("X" + editor.text);
    const saved = await editor.save();
    expect(saved).not.toBeNull();
    const content = vi.mocked(io.save).mock.calls[0]?.[2] as string;
    expect(content).toBe(BOM + "X患者编号,年龄\nP001,42\n");
    expect(content.indexOf(BOM, 1)).toBe(-1);
  });

  it("an untouched save sends the original bytes, and a file without a BOM never gains one", async () => {
    const { io, store } = fixture();
    vi.mocked(io.text).mockResolvedValue(BOM + "a,b\n");
    const withBom = await ready(store, { id: "a", version_id: "v1" });
    withBom.change("a,b\n");
    await withBom.save();
    expect(vi.mocked(io.save).mock.calls[0]?.[2]).toBe(BOM + "a,b\n");

    vi.mocked(io.text).mockResolvedValue("a,b\n");
    const plain = await ready(store, { id: "b", version_id: "v1" });
    plain.change("a,b,c\n");
    await plain.save();
    expect(vi.mocked(io.save).mock.calls[1]?.[2]).toBe("a,b,c\n");
  });

  it("reconciles against the stored bytes, BOM included", async () => {
    const { io, store } = fixture();
    vi.mocked(io.text).mockResolvedValue(BOM + "x\n");
    const editor = await ready(store, { id: "a", version_id: "v1" });
    await editor.check();
    expect(editor.observed?.matchesDraft).toBe(true);
  });
});

describe("draft capacity", () => {
  it("does not evict the first ten drafts to accept an eleventh", async () => {
    const { store } = fixture();
    for (let i = 0; i < 10; i++) (await ready(store, { id: String(i), version_id: "v1" })).change(`draft ${i}`);
    expect((await ready(store, { id: "eleventh", version_id: "v1" })).problem).toBe("capacity");
    expect(store.drafts.size).toBe(10);
    expect([...store.drafts.values()].map((draft) => draft.text)).toEqual(Array.from({ length: 10 }, (_, i) => `draft ${i}`));
  });
  it("counts original plus modified UTF-8 bytes across drafts and rejects growth without eviction", async () => {
    const { store, io } = fixture();
    vi.mocked(io.text).mockResolvedValue("");
    const first = await ready(store);
    expect(first.change("🙂".repeat(EDITOR_MAX_BYTES / 4))).toBe(true);
    expect(store.bytes).toBe(EDITOR_MAX_BYTES);
    expect(first.change(first.text + "中")).toBe(false);
    expect(first.inputAtCapacity).toBe(true);
    expect(store.bytes).toBe(EDITOR_MAX_BYTES);
    vi.mocked(io.text).mockResolvedValue("中");
    const second = await ready(store, { id: "second", version_id: "v1" });
    expect(second.problem).toBe("capacity");
    expect(first.text.length).toBe(EDITOR_MAX_BYTES / 2);
  });
  it("bounds the reconciliation read by the declared length, and never answers from it", async () => {
    // The read is pure overhead — nothing it returns is kept — and its limit
    // used to be the whole budget, per editor, on top of the drafts already
    // counted in `bytes`. The ceiling is now the declared length.
    //
    // Only the ceiling. Answering `matchesDraft` from `head.sizeBytes` would
    // be cheaper and wrong: nothing cross-checks that field against the
    // checksum, so the view would claim "read version X, its content differs"
    // and enable the button that opens X, about bytes nobody fetched.
    const { store, io, artifact } = fixture();
    vi.mocked(io.head).mockResolvedValue({ versionId: "v2", sizeBytes: 6, checksum: "a".repeat(64) });
    vi.mocked(io.text).mockResolvedValue("中文");
    const editor = await ready(store, artifact);
    editor.change("中文");
    await editor.check();
    expect(io.text).toHaveBeenLastCalledWith("v2", 6, "a".repeat(64));
    expect(editor.observed).toEqual({ versionId: "v2", matchesDraft: true });

    // A head whose declared length differs is still READ, not assumed: the
    // answer comes from the bytes, and its checksum was verified to get here.
    vi.mocked(io.head).mockResolvedValue({ versionId: "v3", sizeBytes: 9, checksum: "b".repeat(64) });
    vi.mocked(io.text).mockResolvedValue("different");
    await editor.check();
    expect(io.text).toHaveBeenLastCalledWith("v3", 9, "b".repeat(64));
    expect(editor.observed).toEqual({ versionId: "v3", matchesDraft: false });
  });

  it("a reconciliation read that cannot be verified stays unconfirmed", async () => {
    // The safe direction: no `observed` means the view keeps "whether the file
    // was saved remains unconfirmed" and leaves its version button disabled,
    // rather than naming a version it could not read.
    const { store, io, artifact } = fixture();
    const editor = await ready(store, artifact);
    editor.change("mine");
    vi.mocked(io.text).mockRejectedValue(new Error("over the ceiling"));
    await editor.check();
    expect(editor.observed).toBeNull();
    expect(editor.checkFailed).toBe(true);
  });

  it("keeps oversized files read-only without reading their body", async () => {
    const { store, io, artifact } = fixture();
    vi.mocked(io.head).mockResolvedValue({ versionId: "v1", sizeBytes: EDITOR_MAX_BYTES, checksum: "a".repeat(64) });
    const editor = store.open("s", { ...artifact, size_bytes: EDITOR_MAX_BYTES });
    await vi.waitFor(() => expect(editor.problem).toBe("capacity"));
    expect(io.text).not.toHaveBeenCalled();
    expect(editor.canSave).toBe(false);
  });
  it("a read that cannot be kept is not streamed", async () => {
    // `bytes` counts committed drafts only, so a load opened against a full
    // store downloaded its whole allowance and was refused afterwards. The
    // limit is the remaining budget, so the read stops at the first byte.
    //
    // Deliberately bounded by COMMITTED bytes and not by a reservation held
    // across the read: a promise that outlives a read which never settles
    // refuses every other editor with a capacity error the view offers no
    // retry for, which is worse than the over-read it would prevent.
    const { store, io, artifact } = fixture();
    const half = EDITOR_MAX_BYTES / 2;
    vi.mocked(io.head).mockResolvedValue({ versionId: "v1", sizeBytes: half, checksum: "a".repeat(64) });
    vi.mocked(io.text).mockResolvedValue("a".repeat(half));
    const first = await ready(store, { ...artifact, id: "first" });
    expect(first.phase).toBe("ready");
    expect(store.bytes).toBe(EDITOR_MAX_BYTES);
    expect(store.readLimit).toBe(0);

    vi.mocked(io.head).mockResolvedValue({ versionId: "v1", sizeBytes: 3, checksum: "a".repeat(64) });
    const second = await ready(store, { ...artifact, id: "second" });
    expect(second.problem).toBe("capacity");
    expect(io.text).toHaveBeenLastCalledWith("v1", 0, "a".repeat(64));
  });

  it("an empty store still offers a whole draft's worth of read", async () => {
    // The limit must not become a second, tighter cap on the common case.
    const { store, io, artifact } = fixture();
    store.open("s", artifact);
    await vi.waitFor(() => expect(io.text).toHaveBeenCalledWith("v1", EDITOR_MAX_BYTES / 2, "a".repeat(64)));
    expect(store.readLimit).toBeLessThanOrEqual(EDITOR_MAX_BYTES / 2);
  });

  it("a load that never produced a draft releases its reservation", async () => {
    // open() registers the editor before load() runs. A capacity failure has
    // no draft to protect, and the view offers no retry for it, so keeping the
    // reservation held one of ten slots and made open() hand back the same
    // dead object for that artifact for the rest of the session.
    const { store, io, artifact } = fixture();
    vi.mocked(io.head).mockResolvedValue({ versionId: "v1", sizeBytes: EDITOR_MAX_BYTES, checksum: "a".repeat(64) });
    const first = store.open("s", { ...artifact, size_bytes: EDITOR_MAX_BYTES });
    await vi.waitFor(() => expect(first.problem).toBe("capacity"));
    expect(store.drafts.size).toBe(0);
    vi.mocked(io.head).mockResolvedValue({ versionId: "v1", sizeBytes: 3, checksum: "a".repeat(64) });
    const second = await ready(store, artifact);
    expect(second).not.toBe(first);
    expect(second.canSave).toBe(true);
  });
});

it.each([null, {}, { versions: [] }, { versions: [{ version_id: "v1" }] },
  { versions: [{ version_id: "v1", is_latest: true, size_bytes: 1 }, { version_id: "v2", is_latest: true, size_bytes: 1 }] }])("rejects malformed successful head reads (%s)", async (result) => {
  setArtifactsFetch(async () => new Response(JSON.stringify(result), { status: 200 }));
  await expect(readEditorHead("a")).rejects.toThrow();
});


it("refuses mutable live fallback bytes with a mismatching version checksum", async () => {
  setArtifactsFetch(async (url) => url.endsWith("/versions")
    ? new Response(JSON.stringify({ versions: [{ version_id: "v1", size_bytes: 3, checksum: "a".repeat(64), is_latest: true }] }))
    : new Response("different live bytes"));
  const store = new ArtifactEditorStore();
  const editor = await ready(store);
  expect(editor.problem).toBe("load");
  expect(editor.baseline).toBeNull();
  expect(editor.canSave).toBe(false);
});

// P1-2: the exact read serves verified snapshot bytes or refuses; a legacy
// head with no snapshot can no longer be edited from its live bytes.
it("says the baseline version's snapshot is unavailable, and offers no pointless retry", async () => {
  const { filesT } = await import("./copy");
  setArtifactsFetch(async (url) => url.endsWith("/versions")
    ? new Response(JSON.stringify({ versions: [{ version_id: "v1", size_bytes: 3, checksum: "a".repeat(64), is_latest: true }] }))
    : new Response(JSON.stringify({ error: "artifact version snapshot is unavailable", code: "artifact_version_unavailable" }), {
      status: 404,
      headers: { "content-type": "application/json; charset=utf-8" },
    }));
  const editor = await ready(new ArtifactEditorStore());
  expect(editor.problem).toBe("snapshot");
  expect(editor.baseline).toBeNull();
  expect(editor.canSave).toBe(false);
  expect(filesT("editor.problem.snapshot")).toMatch(/snapshot is unavailable|快照不可用/);
  // The same 404 without that code is still an ordinary failed read.
  setArtifactsFetch(async (url) => url.endsWith("/versions")
    ? new Response(JSON.stringify({ versions: [{ version_id: "v1", size_bytes: 3, checksum: "a".repeat(64), is_latest: true }] }))
    : new Response(JSON.stringify({ error: "artifact not found", code: "not_found" }), {
      status: 404,
      headers: { "content-type": "application/json" },
    }));
  expect((await ready(new ArtifactEditorStore())).problem).toBe("load");
});

// Review E-1: a baseline read the daemon could not stage (503) is a failed
// load the user can retry, not a snapshot that is gone; the retry recovers.
it("keeps Retry when the baseline read could not be staged, and a retry loads it", async () => {
  const original = "a,b\n";
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(original));
  const checksum = [...new Uint8Array(digest)].map((byte) => byte.toString(16).padStart(2, "0")).join("");
  let staging = true;
  setArtifactsFetch(async (url) => url.endsWith("/versions")
    ? new Response(JSON.stringify({ versions: [{ version_id: "v1", size_bytes: 4, checksum, is_latest: true }] }))
    : staging
      ? new Response(JSON.stringify({ error: "artifact version could not be prepared for reading", code: "artifact_read_staging_failed" }), {
        status: 503,
        headers: { "content-type": "application/json; charset=utf-8" },
      })
      : new Response(original));
  const editor = await ready(new ArtifactEditorStore());
  expect(editor.problem).toBe("load");
  expect(editor.canSave).toBe(false);
  staging = false;
  await editor.load();
  expect(editor.phase).toBe("ready");
  expect(editor.text).toBe(original);
});


it("verifies a BOM baseline and tolerates unrelated historical versions without evidence", async () => {
  const original = "\ufeff中\n";
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(original));
  const checksum = [...new Uint8Array(digest)].map((byte) => byte.toString(16).padStart(2, "0")).join("");
  const writes: unknown[] = [];
  setArtifactsFetch(async (url, options) => {
    if (url.endsWith("/versions")) return new Response(JSON.stringify({ versions: [
      { version_id: "legacy", size_bytes: null, checksum: null, is_latest: false },
      { version_id: "v1", size_bytes: 7, checksum, is_latest: true },
    ] }));
    if (url.endsWith("/edit")) {
      writes.push(JSON.parse(String(options?.body)));
      return new Response(JSON.stringify({ ok: true, artifact_id: "a", version_id: "v1", size_bytes: 7, unchanged: true }));
    }
    return new Response(original);
  });
  const editor = await ready(new ArtifactEditorStore());
  // ART-13: the checksum covers the BOM, the textarea does not show it, and
  // the save restores it, so an untouched save is byte-identical (7 bytes).
  expect(editor.text).toBe("中\n");
  expect(editor.dirty).toBe(false);
  expect(await editor.save()).not.toBeNull();
  expect(writes).toEqual([{ content: original, expected_version_id: "v1" }]);
  await expect(readEditorHead("a", "legacy")).rejects.toThrow("unverified");
});
