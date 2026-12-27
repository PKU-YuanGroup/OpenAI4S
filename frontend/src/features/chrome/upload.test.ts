import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { LANG, setLang } from "../../i18n/runtime";
import { _openGen, currentId, project, sessions } from "../../stores/session";
import { resetStoreFields } from "../../stores/signal-field";
import { _resetAttachments, composerAttachments } from "./attachments";
import {
  UPLOAD_BUSY_WAIT_MS,
  UPLOAD_STATE,
  UPLOAD_TIMING,
  UPLOAD_WAIT_LIMIT_MS,
  createUploadSession,
  pendingUploadsFor,
  readUploadFile,
  uploadBatchMatches,
  uploadFailureMatches,
  uploadFiles,
  uploadTarget,
  waitForPendingUploads,
  type UploadBatch,
} from "./upload";

type FetchCall = { path: string; body: Record<string, unknown> };

// UP-3: the same-name prompt is the person's answer; tests decide it.
const conflict = vi.hoisted(() => ({
  answer: "rename" as "rename" | "version" | "cancel",
  asked: [] as string[],
}));
vi.mock("./upload-conflict", async (importOriginal) => {
  const actual = await importOriginal<typeof import("./upload-conflict")>();
  return {
    ...actual,
    askUploadConflict: async (name: string) => {
      conflict.asked.push(name);
      return conflict.answer;
    },
  };
});

function stubDom(workspaceHidden = false): void {
  const workspace = {
    classList: { contains: (cls: string) => cls === "hidden" && workspaceHidden },
  };
  vi.stubGlobal("document", {
    querySelector: (sel: string) => (sel === "#workspace" ? workspace : null),
    getElementById: () => null,
  });
  vi.stubGlobal("window", {});
}

/** A FileReader that yields `data:...;base64,<payload>` on the next microtask. */
function stubReader(payload: (file: { name: string }) => string | Error): void {
  class FakeReader {
    result: string | null = null;
    error: unknown = null;
    onload: (() => void) | null = null;
    onerror: (() => void) | null = null;
    onabort: (() => void) | null = null;
    readAsDataURL(file: { name: string }): void {
      const out = payload(file);
      void Promise.resolve().then(() => {
        if (out instanceof Error) {
          this.error = out;
          this.onerror?.();
          return;
        }
        this.result = out;
        this.onload?.();
      });
    }
  }
  vi.stubGlobal("FileReader", FakeReader);
}

function file(name: string): File {
  return { name } as unknown as File;
}

function stubFetch(handler: (path: string, body: Record<string, unknown>) => unknown): FetchCall[] {
  const calls: FetchCall[] = [];
  vi.stubGlobal("fetch", (url: string, opts: { body?: string }) => {
    const path = String(url).replace("/api/v1", "");
    const body = opts && opts.body ? (JSON.parse(opts.body) as Record<string, unknown>) : {};
    calls.push({ path, body });
    return Promise.resolve({
      ok: true,
      status: 200,
      text: () => Promise.resolve(JSON.stringify(handler(path, body) ?? {})),
    });
  });
  return calls;
}

function batch(over: Partial<UploadBatch>): UploadBatch {
  return {
    frameAtSelection: null,
    targetFrameId: null,
    projectId: null,
    targetSource: null,
    targetPromise: null,
    promise: null,
    ...over,
  };
}

describe("F-20 composer uploads (app.js:11049-11199)", () => {
  beforeEach(() => {
    resetStoreFields();
    UPLOAD_STATE.pending.clear();
    UPLOAD_STATE.failures.clear();
    UPLOAD_STATE.creations.clear();
    stubDom();
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("readUploadFile rejects a data URL with no comma instead of uploading empty bytes", async () => {
    stubReader(() => "not-a-data-url");
    await expect(readUploadFile(file("a.csv"))).rejects.toThrow("file could not be encoded");
  });

  it("a new visit does not share an older flight or lose its cache to old cleanup", async () => {
    project.value = "A"; currentId.value = "existing";
    const answers: Array<(value: unknown) => void> = [];
    vi.stubGlobal("fetch", () => new Promise((resolve) => { answers.push(resolve); }));
    const old = createUploadSession("A");
    _openGen.value += 2;
    const fresh = createUploadSession("A");
    expect(fresh).not.toBe(old);
    const response = (id: string) => ({ ok: true, status: 200, text: async () => JSON.stringify({ id }) });
    answers[0]!(response("old")); await old.opened;
    expect(await old).toBe("old"); // Accepted destination remains available to its upload.
    expect(createUploadSession("A")).toBe(fresh);
    expect(answers).toHaveLength(2);
    answers[1]!(response("fresh")); await fresh.opened;
    expect(await fresh).toBe("fresh");
    expect(currentId.value).toBe("existing");
  });

  it("readUploadFile rejects on reader error", async () => {
    stubReader(() => new Error("boom"));
    await expect(readUploadFile(file("a.csv"))).rejects.toThrow("boom");
  });

  it("createUploadSession shares one flight per project, and `fresh` opts out", async () => {
    let n = 0;
    const calls = stubFetch(() => ({ id: `frame_${++n}` }));
    currentId.value = "already_open"; // keeps the auto-open branch out of the way
    const a = createUploadSession("proj_1");
    const b = createUploadSession("proj_1");
    expect(b).toBe(a);
    const fresh = createUploadSession("proj_1", { fresh: true });
    expect(fresh).not.toBe(a);
    expect(await a).toBe("frame_1");
    expect(await fresh).toBe("frame_2");
    expect(calls.filter((c) => c.path === "/frames")).toHaveLength(2);
    // The shared entry is released once the whole flight (`opened`) settles,
    // so the next Attach re-creates.
    await a.opened;
    expect(UPLOAD_STATE.creations.size).toBe(0);
  });

  it("createUploadSession's `opened` settles only after the adopted conversation opened", async () => {
    // The first send used to dispatch as soon as the id was published, while
    // the creation was still running loadSessions()+openConversation(); the
    // open then reset the turn it had just started. `opened` is the seam a
    // sender awaits so its dispatch follows the reset instead of racing it.
    stubDom();
    const order: string[] = [];
    let releaseSessions: () => void = () => {};
    const sessionsHeld = new Promise<void>((resolve) => {
      releaseSessions = resolve;
    });
    vi.stubGlobal("window", {
      loadSessions: () => {
        order.push("loadSessions");
        return sessionsHeld;
      },
      openConversation: (fid: string) => {
        order.push(`openConversation:${fid}`);
        return Promise.resolve();
      },
    });
    stubFetch(() => ({ id: "frame_new" }));
    currentId.value = null;
    project.value = "proj_1";

    const creation = createUploadSession("proj_1");
    expect(await creation).toBe("frame_new");
    // Published and subscribed before the sidebar refresh resolves...
    expect(currentId.value).toBe("frame_new");
    expect(order).toEqual(["loadSessions"]);
    let opened = false;
    void creation.opened.then(() => {
      opened = true;
    });
    await Promise.resolve();
    expect(opened).toBe(false); // ...and `opened` waits for the open itself.
    releaseSessions();
    await creation.opened;
    expect(order).toEqual(["loadSessions", "openConversation:frame_new"]);
    expect(UPLOAD_STATE.creations.size).toBe(0);
  });

  it("createUploadSession's `opened` settles without adopting when the frame was not adopted", async () => {
    stubDom();
    vi.stubGlobal("window", {
      loadSessions: () => Promise.reject(new Error("must not be called")),
      openConversation: () => Promise.reject(new Error("must not be called")),
    });
    stubFetch(() => ({ id: "frame_new" }));
    currentId.value = "already_open";
    const creation = createUploadSession("proj_1", { fresh: true });
    expect(await creation).toBe("frame_new");
    await expect(creation.opened).resolves.toBeUndefined();
    expect(currentId.value).toBe("already_open");
  });

  it("createUploadSession does not adopt the new frame when the user navigated away", async () => {
    stubFetch(() => ({ id: "frame_new" }));
    currentId.value = null;
    project.value = "proj_1";
    const creating = createUploadSession("proj_1");
    currentId.value = "user_opened_this"; // navigation during POST /frames
    expect(await creating).toBe("frame_new");
    expect(currentId.value).toBe("user_opened_this");
  });

  it("createUploadSession does not adopt the frame while the workspace is hidden", async () => {
    stubDom(true);
    stubFetch(() => ({ id: "frame_new" }));
    currentId.value = null;
    project.value = null;
    expect(await createUploadSession(null)).toBe("frame_new");
    expect(currentId.value).toBeNull();
  });

  it("uploadBatchMatches: a sibling frame's bytes never hold up an unrelated send", () => {
    // This used to match on project alone whenever the batch's destination was
    // still unresolved, to cover the window where createUploadSession had
    // published currentId but not yet resolved. That guess also caught a batch
    // bound to a DIFFERENT frame: attach from an empty composer, open an
    // existing conversation, and its next send waited on those bytes -- up to
    // the full stall budget. The window is closed at the source now (the frame
    // is published as soon as POST /frames answers), so the guess is gone.
    const unresolved = batch({ projectId: "proj_1" });
    expect(uploadBatchMatches(unresolved, "frame_sibling", "proj_1", null)).toBe(false);

    // What still matches: the send adopted the very creation the batch is on.
    const creation = Promise.resolve("frame_x");
    const adopted = batch({ projectId: "proj_2", targetSource: creation, targetFrameId: "frame_x" });
    expect(uploadBatchMatches(adopted, null, "proj_2", creation)).toBe(true);
    // ...and once the destination is known, it matches by id on any path.
    expect(uploadBatchMatches(adopted, "frame_x", null, null)).toBe(true);

    const settled = batch({ frameAtSelection: "frame_a", targetFrameId: "frame_a" });
    expect(uploadBatchMatches(settled, "frame_a", null, null)).toBe(true);
    expect(uploadBatchMatches(settled, "frame_b", null, null)).toBe(false);
  });

  it("createUploadSession names its frame as soon as POST /frames answers", () => {
    // The property that made the project-wide guess unnecessary: callers wait
    // for the destination, not for loadSessions()+openConversation().
    stubDom();
    let releaseSessions: () => void = () => {};
    const sessionsHeld = new Promise<void>((resolve) => {
      releaseSessions = resolve;
    });
    vi.stubGlobal("window", {
      loadSessions: () => sessionsHeld,
      openConversation: () => Promise.resolve(),
    });
    vi.stubGlobal("fetch", (_url: string) =>
      Promise.resolve({
        ok: true,
        status: 200,
        text: () => Promise.resolve(JSON.stringify({ id: "frame_new" })),
      }),
    );

    const pending = createUploadSession("proj_1");
    // Resolves while the opening work is still parked on loadSessions().
    return pending.then((frameId) => {
      expect(frameId).toBe("frame_new");
      releaseSessions();
    });
  });

  it("uploadFailureMatches keys on the frame when there is one, else the project", () => {
    const frameless = { frameId: null, projectId: "proj_1", results: [] };
    expect(uploadFailureMatches(frameless, null, "proj_1")).toBe(true);
    expect(uploadFailureMatches(frameless, "frame_a", "proj_1")).toBe(false);
    const bound = { frameId: "frame_a", projectId: "proj_1", results: [] };
    expect(uploadFailureMatches(bound, "frame_a", null)).toBe(true);
  });

  it("uploadFiles binds bytes to the conversation open at SELECTION, not at POST", async () => {
    stubReader((f) => `data:text/csv;base64,${f.name}`);
    const calls = stubFetch(() => ({}));
    currentId.value = "frame_at_selection";
    const done = uploadFiles([file("a.csv")]);
    currentId.value = "frame_the_user_switched_to"; // while FileReader works
    const results = await done;
    expect(results[0]?.ok).toBe(true);
    expect(results[0]?.frameId).toBe("frame_at_selection");
    const upload = calls.find((c) => c.path === "/uploads");
    expect(upload?.body.frame_id).toBe("frame_at_selection");
    expect(upload?.body.content_base64).toBe("a.csv");
  });

  it("uploadFiles registers the batch before any await, so Enter cannot overtake it", () => {
    stubReader((f) => `data:text/csv;base64,${f.name}`);
    stubFetch(() => ({}));
    currentId.value = "frame_a";
    const done = uploadFiles([file("a.csv")]);
    expect(pendingUploadsFor("frame_a", null, null)).toHaveLength(1);
    return done.then(() => expect(UPLOAD_STATE.pending.size).toBe(0));
  });

  it("waitForPendingUploads keeps looping while new matching batches appear", async () => {
    stubReader((f) => `data:text/csv;base64,${f.name}`);
    stubFetch(() => ({}));
    currentId.value = "frame_a";
    void uploadFiles([file("a.csv")]);
    const first = [...UPLOAD_STATE.pending][0];
    void first?.promise?.then(() => {
      void uploadFiles([file("b.csv")]); // a second selection lands mid-wait
    });
    const ready = await waitForPendingUploads("frame_a", null, null);
    expect(ready.ok).toBe(true);
    expect(UPLOAD_STATE.pending.size).toBe(0);
  });

  it("a failure is recorded for the destination and a fresh selection supersedes it", async () => {
    stubReader(() => new Error("unreadable"));
    stubFetch(() => ({}));
    currentId.value = "frame_a";
    await uploadFiles([file("a.csv")]);
    expect(UPLOAD_STATE.failures.size).toBe(1);
    const blocked = await waitForPendingUploads("frame_a", null, null);
    expect(blocked.ok).toBe(false);
    expect(blocked.failures).toHaveLength(1);

    stubReader((f) => `data:text/csv;base64,${f.name}`);
    await uploadFiles([file("a.csv")]); // deliberate retry
    expect(UPLOAD_STATE.failures.size).toBe(0);
    const ok = await waitForPendingUploads("frame_a", null, null);
    expect(ok.ok).toBe(true);
  });

  it("the failure set is bounded at 64", async () => {
    stubReader(() => new Error("unreadable"));
    stubFetch(() => ({}));
    for (let i = 0; i < 70; i++) {
      currentId.value = `frame_${i}`;
      await uploadFiles([file(`f${i}.csv`)]);
    }
    expect(UPLOAD_STATE.failures.size).toBe(64);
  });

  it("the stall budget stays at the app.js value", () => {
    expect(UPLOAD_WAIT_LIMIT_MS).toBe(120000);
  });

  // P0-1: the project-file import freezes its destination at the click and
  // checks it again after every await; it reads it through `uploadTarget`, so
  // its check and the destination uploadFiles binds cannot disagree.
  it("uploadTarget names the frame and project uploadFiles binds the bytes to", async () => {
    stubReader((f) => `data:text/csv;base64,${f.name}`);
    const calls = stubFetch(() => ({}));
    expect(uploadTarget()).toEqual({ frameId: null, projectId: null });
    // The project comes from the open session's row when none is selected.
    currentId.value = "frame_a";
    sessions.value = [{ id: "frame_a", project_id: "proj_row" }];
    expect(uploadTarget()).toEqual({ frameId: "frame_a", projectId: "proj_row" });
    await uploadFiles([file("a.csv")]);
    project.value = "proj_open";
    expect(uploadTarget()).toEqual({ frameId: "frame_a", projectId: "proj_open" });
    await uploadFiles([file("b.csv")]);
    expect(calls.filter((c) => c.path === "/uploads").map((c) => [c.body.frame_id, c.body.project_id])).toEqual([
      ["frame_a", "proj_row"],
      ["frame_a", "proj_open"],
    ]);
  });

  describe("an upload names the Artifact it stored (P0-1)", () => {
    beforeEach(() => {
      _resetAttachments();
      stubReader((f) => `data:text/csv;base64,${f.name}`);
    });

    it("a plain upload carries the artifact_id /uploads answered with", async () => {
      stubFetch((path) => (path === "/uploads" ? { artifact_id: "art-7", id: "art-7", filename: "a.csv" } : {}));
      currentId.value = "frame_a";
      const [result] = await uploadFiles([file("a.csv")]);
      expect(result).toEqual({ ok: true, frameId: "frame_a", filename: "a.csv", artifactId: "art-7" });
    });

    it("the first session's upload names the created frame and its Artifact", async () => {
      const calls = stubFetch((path) =>
        path === "/frames" ? { id: "frame_new" } : { artifact_id: "art-n", id: "art-n", filename: "a.csv" },
      );
      currentId.value = null;
      project.value = "proj_1";
      const [result] = await uploadFiles([file("a.csv")]);
      expect(result).toEqual({ ok: true, frameId: "frame_new", filename: "a.csv", artifactId: "art-n" });
      expect(calls.find((c) => c.path === "/uploads")?.body.frame_id).toBe("frame_new");
      expect(composerAttachments().map((a) => [a.frameId, a.artifactId])).toEqual([["frame_new", "art-n"]]);
    });

    it("an answer without artifact_id leaves artifactId out, and the chip as it was", async () => {
      stubFetch(() => ({ filename: "a.csv" }));
      currentId.value = "frame_a";
      const [result] = await uploadFiles([file("a.csv")]);
      expect(result).toEqual({ ok: true, frameId: "frame_a", filename: "a.csv" });
      expect(composerAttachments().map((a) => [a.state, a.artifactId])).toEqual([["ready", ""]]);
    });

    it("a failed upload names no Artifact", async () => {
      vi.stubGlobal("fetch", () =>
        Promise.resolve({
          ok: false,
          status: 413,
          text: () => Promise.resolve(JSON.stringify({ error: "too large", code: "payload_too_large" })),
        }),
      );
      currentId.value = "frame_a";
      const [result] = await uploadFiles([file("a.csv")]);
      expect(result?.ok).toBe(false);
      expect(result).not.toHaveProperty("artifactId");
    });
  });

  describe("a taken name asks before anything is replaced (UP-3)", () => {
    function stubTakenName(stored: string): FetchCall[] {
      const calls: FetchCall[] = [];
      vi.stubGlobal("fetch", (url: string, opts: { body?: string }) => {
        const path = String(url).replace("/api/v1", "");
        const body = opts && opts.body ? (JSON.parse(opts.body) as Record<string, unknown>) : {};
        calls.push({ path, body });
        const taken = path === "/uploads" && body.if_exists === "error";
        const payload = taken
          ? { error: "a file named a.csv already exists in this session", code: "artifact_exists", status: 409 }
          : { artifact_id: "a-1", filename: body.if_exists === "rename" ? stored : body.filename };
        return Promise.resolve({
          ok: !taken,
          status: taken ? 409 : 200,
          text: () => Promise.resolve(JSON.stringify(payload)),
        });
      });
      return calls;
    }

    beforeEach(() => {
      conflict.asked.length = 0;
      stubReader((f) => `data:text/csv;base64,${f.name}`);
      currentId.value = "frame_a";
    });

    it("every upload is first sent with if_exists=error", async () => {
      const calls = stubFetch(() => ({ filename: "a.csv" }));
      const [result] = await uploadFiles([file("a.csv")]);
      expect(result?.ok).toBe(true);
      expect(calls.find((c) => c.path === "/uploads")?.body.if_exists).toBe("error");
      expect(conflict.asked).toEqual([]);
    });

    it("keep both re-sends with rename and reports the stored name", async () => {
      conflict.answer = "rename";
      const calls = stubTakenName("a-2.csv");
      const [result] = await uploadFiles([file("a.csv")]);
      expect(conflict.asked).toEqual(["a.csv"]);
      expect(calls.filter((c) => c.path === "/uploads").map((c) => c.body.if_exists)).toEqual(["error", "rename"]);
      expect(result).toMatchObject({ ok: true, filename: "a-2.csv" });
      expect(UPLOAD_STATE.failures.size).toBe(0);
    });

    // P0-1: the renamed copy is its own Artifact; a caller opens it by this id,
    // not by a file name another row may also carry.
    it("keep both names the renamed copy's Artifact", async () => {
      conflict.answer = "rename";
      stubTakenName("a-2.csv");
      const [result] = await uploadFiles([file("a.csv")]);
      expect(result).toEqual({ ok: true, frameId: "frame_a", filename: "a-2.csv", artifactId: "a-1" });
    });

    it("replace re-sends as a new version", async () => {
      conflict.answer = "version";
      const calls = stubTakenName("unused");
      const [result] = await uploadFiles([file("a.csv")]);
      expect(calls.filter((c) => c.path === "/uploads").map((c) => c.body.if_exists)).toEqual(["error", "version"]);
      expect(result).toMatchObject({ ok: true, filename: "a.csv", artifactId: "a-1" });
    });

    it("M-10: each upload shows in the composer tray, named as stored, until the message is sent", async () => {
      _resetAttachments();
      conflict.answer = "rename";
      stubTakenName("a-2.csv");
      const pending = uploadFiles([file("a.csv")]);
      // Shown while it uploads, before any answer arrived.
      expect(composerAttachments().map((a) => [a.name, a.state, a.frameId])).toEqual([["a.csv", "uploading", "frame_a"]]);
      await pending;
      expect(composerAttachments().map((a) => [a.name, a.state, a.artifactId, a.created])).toEqual([
        ["a-2.csv", "ready", "a-1", true],
      ]);
    });

    it("M-10: a replaced file is a new version of an existing Artifact, not one × may delete", async () => {
      _resetAttachments();
      conflict.answer = "version";
      stubTakenName("unused");
      await uploadFiles([file("a.csv")]);
      expect(composerAttachments().map((a) => [a.name, a.created])).toEqual([["a.csv", false]]);
    });

    it("cancel writes nothing, is not a failure, and does not hold a send", async () => {
      conflict.answer = "cancel";
      const calls = stubTakenName("unused");
      const [result] = await uploadFiles([file("a.csv")]);
      expect(calls.filter((c) => c.path === "/uploads")).toHaveLength(1);
      expect(result).toMatchObject({ ok: true, skipped: true });
      expect(result).not.toHaveProperty("artifactId");
      const ready = await waitForPendingUploads("frame_a", null, null);
      expect(ready.ok).toBe(true);
    });
  });
});

describe("UP-1/UP-2: several files and a busy session", () => {
  beforeEach(() => {
    resetStoreFields();
    UPLOAD_STATE.pending.clear();
    UPLOAD_STATE.failures.clear();
    UPLOAD_STATE.creations.clear();
    stubDom();
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  /** fetch stub with per-request status codes and in-flight tracking. */
  function stubSequencedFetch(
    respond: (path: string, body: Record<string, unknown>) => { status: number; body: unknown },
  ): { calls: FetchCall[]; maxInFlight: () => number } {
    const calls: FetchCall[] = [];
    let inFlight = 0;
    let max = 0;
    vi.stubGlobal("fetch", async (url: string, opts: { body?: string }) => {
      const path = String(url).replace("/api/v1", "");
      const body = opts && opts.body ? (JSON.parse(opts.body) as Record<string, unknown>) : {};
      calls.push({ path, body });
      inFlight += 1;
      max = Math.max(max, inFlight);
      await Promise.resolve();
      await Promise.resolve();
      inFlight -= 1;
      const answer = respond(path, body);
      return {
        ok: answer.status < 400,
        status: answer.status,
        text: () => Promise.resolve(JSON.stringify(answer.body ?? {})),
      };
    });
    return { calls, maxInFlight: () => max };
  }

  it("a multi-file selection uploads one file at a time and every file lands", async () => {
    stubReader((f) => `data:text/csv;base64,${f.name}`);
    const { calls, maxInFlight } = stubSequencedFetch(() => ({ status: 200, body: {} }));
    currentId.value = "frame_a";

    const results = await uploadFiles([file("a.csv"), file("b.csv"), file("c.csv")]);

    expect(results.map((r) => r.ok)).toEqual([true, true, true]);
    expect(calls.filter((c) => c.path === "/uploads")).toHaveLength(3);
    expect(maxInFlight()).toBe(1);
  });

  it("a same-name question holds the queue and a cancelled file is neither uploaded nor failed (UP-1 + UP-3)", async () => {
    stubReader((f) => `data:text/csv;base64,${f.name}`);
    conflict.asked.length = 0;
    conflict.answer = "cancel";
    const { calls, maxInFlight } = stubSequencedFetch((path, body) => {
      if (path === "/uploads" && body.filename === "taken.csv" && body.if_exists === "error") {
        return { status: 409, body: { error: "exists", code: "artifact_exists", status: 409 } };
      }
      return { status: 200, body: { filename: body.filename } };
    });
    currentId.value = "frame_a";

    const results = await uploadFiles([file("taken.csv"), file("new.csv")]);

    expect(conflict.asked).toEqual(["taken.csv"]);
    expect(results.map((r) => [r.filename, r.ok, !!r.skipped])).toEqual([
      ["taken.csv", true, true],
      ["new.csv", true, false],
    ]);
    // The second file was sent only after the question about the first.
    expect(calls.filter((c) => c.path === "/uploads").map((c) => c.body.filename)).toEqual([
      "taken.csv",
      "new.csv",
    ]);
    expect(maxInFlight()).toBe(1);
    expect(UPLOAD_STATE.failures.size).toBe(0);
  });

  it("a busy session queues the upload until its run ends, then sends it", async () => {
    stubReader((f) => `data:text/csv;base64,${f.name}`);
    const original = { ...UPLOAD_TIMING };
    UPLOAD_TIMING.sleep = () => Promise.resolve();
    let uploads = 0;
    let statusPolls = 0;
    const { calls } = stubSequencedFetch((path) => {
      if (path === "/uploads") {
        uploads += 1;
        return uploads === 1
          ? {
              status: 409,
              body: {
                error: "session workspace is busy with another execution",
                code: "trusted_capture_busy",
                status: 409,
              },
            }
          : { status: 200, body: {} };
      }
      if (path === "/frames/frame_a/status") {
        statusPolls += 1;
        return { status: 200, body: { running: statusPolls < 3 } };
      }
      return { status: 200, body: {} };
    });
    currentId.value = "frame_a";
    try {
      const results = await uploadFiles([file("late.csv")]);
      expect(results[0]?.ok).toBe(true);
      expect(statusPolls).toBe(3);
      expect(calls.filter((c) => c.path === "/uploads")).toHaveLength(2);
    } finally {
      Object.assign(UPLOAD_TIMING, original);
    }
  });

  it.each([
    [["late.csv"], "上传失败：会话正忙，请等当前任务或后台任务结束后再试"],
    [["late.csv", "later.csv"], "已上传 0/2 个文件。未上传：" +
      "late.csv (会话正忙，请等当前任务或后台任务结束后再试); later.csv (会话正忙，请等当前任务或后台任务结束后再试)"],
  ])("an upload that waited its limit out says why in the page's language (%j)", async (names, says) => {
    const before = LANG;
    vi.unstubAllGlobals();
    await setLang("zh");
    stubReader((f) => `data:text/csv;base64,${f.name}`);
    stubSequencedFetch((path) => path === "/uploads"
      ? {
          status: 409,
          body: {
            error: "session workspace is busy with another execution",
            code: "trusted_capture_busy", status: 409, request_id: "r1",
          },
        }
      : { status: 200, body: {} });
    const said: string[] = [];
    const line = { innerHTML: "", setAttribute: () => undefined, appendChild: (n: { textContent: string }) => said.push(n.textContent) };
    vi.stubGlobal("window", {});
    vi.stubGlobal("document", {
      querySelector: (sel: string) => (sel === "#composer-hint" ? line : null),
      getElementById: () => null,
      createElement: () => ({ style: {}, textContent: "" }),
    });
    const original = { ...UPLOAD_TIMING };
    let clock = 0;
    UPLOAD_TIMING.now = () => (clock += UPLOAD_BUSY_WAIT_MS + 1);
    currentId.value = "frame_a";
    try {
      const results = await uploadFiles(names.map(file));
      expect(results.map((r) => r.ok)).toEqual(names.map(() => false));
      await Promise.resolve();
      expect(said.at(-1)).toBe(says);
    } finally {
      Object.assign(UPLOAD_TIMING, original);
      vi.unstubAllGlobals();
      await setLang(before);
    }
  });

  it("a refusal that is not a busy session fails at once and is recorded", async () => {
    stubReader((f) => `data:text/csv;base64,${f.name}`);
    stubSequencedFetch((path) =>
      path === "/uploads"
        ? { status: 413, body: { error: "too large", code: "payload_too_large" } }
        : { status: 200, body: {} },
    );
    currentId.value = "frame_a";

    const results = await uploadFiles([file("a.csv"), file("b.csv")]);

    expect(results.map((r) => r.ok)).toEqual([false, false]);
    expect(UPLOAD_STATE.failures.size).toBe(1);
  });
});
