import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
// M-45: confirmations are the workbench's own dialog; a test answers through dialogMock.
const dialogMock = vi.hoisted(() => ({ answer: (_text: string): boolean | Promise<boolean> => false }));
vi.mock("../chrome/dialog", () => ({
  askConfirm: async (text: string) => dialogMock.answer(text),
  askText: async () => null,
  showNotice: async () => undefined,
}));

const highlightCalls = vi.hoisted(() => vi.fn());

// E / TEAM-13: the Notebook download reports through the session package's saver.
const saved = vi.hoisted(() => ({ flashes: [] as string[], urls: [] as string[] }));
vi.mock("../sessions/package", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../sessions/package")>()),
  saveExport: async (url: string, _name: string, onResponse?: (r: Response) => void) => {
    saved.urls.push(url);
    onResponse?.(
      new Response("{}", {
        headers: { "Content-Disposition": "attachment; filename=\"x.ipynb\"; filename*=UTF-8''Growth%20assay.ipynb" },
      }),
    );
    return 2048;
  },
  flash: (text: string) => void saved.flashes.push(text),
}));
vi.mock("../md/highlight", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../md/highlight")>();
  return {
    ...actual,
    mdHighlight: (code: string, lang?: string) => {
      highlightCalls(code, lang);
      return actual.mdHighlight(code, lang);
    },
  };
});

import {
  _kc,
  _liveCell,
  _nbDirty,
  _nbReading,
  _nbSched,
  _replDrafts,
  cells,
  liveCells,
  pendingReplIdentity,
  variableInspector,
} from "../../stores/notebook";
import { currentId } from "../../stores/session";
import { bytes, PREVIEW_READ_MAX_BYTES } from "../artifacts/api";
import { filesT } from "../artifacts/copy";
import { computeT } from "../compute/copy";
import { resetKernelMonitor, stopSessionKernels, stoppingSessions } from "../compute/monitor";
import { resetStoreFields } from "../../stores/signal-field";
import { _replayGap, running } from "../../stores/stream";
import { branchState, executionQueue, securityState } from "../../stores/timeline";
import { activeTab, dock } from "../../stores/ui";
import { t } from "../../i18n/runtime";
import { copyFailedText } from "../chrome/clipboard";
import { queueRefusalText } from "../chrome/queue-refusal";
import { FakeDoc } from "../messages/fakeDom.testkit";
import { hint as statusLine } from "../sessions/chrome";
import { LIVE_OUTPUT_CHAR_CAP, LIVE_OUTPUT_TRUNCATION } from "../stream/cap";
import { registerBuiltinHandlers, setArtifactCreatedSideEffects } from "../ws/handlers";
import { onEvent, resetWsHandlers } from "../ws/registry";
import {
  appendTextNodeDelta,
  cellOutput,
  loadExecutionLog,
  mergeNotebookCells,
  nbCellChunk,
  nbCellDraft,
  nbCellFinished,
  nbCellKey,
  nbCellStart,
  nbFindCell,
  notebookFetch,
  notebookViewEntries,
  paintStreamedText,
  projectNotebookCells,
  resetCellOutputs,
  setNotebookApi,
  similarCode,
} from "./cells";
import {
  exportDownloadName,
  highlightCellSource,
  highlightTraceback,
  mountLiveNotebookFigure,
  notebookArtifactState,
  renderTableInto,
  notebookExportHref,
  notebookExportLink,
  NOTEBOOK_EXPORTS,
  notebookLanguages,
  relabelNotebookExports,
  resetHighlightMemo,
  resetNotebookCellCaches,
} from "./chrome";
import { LANG, setLang } from "../../i18n/runtime";
import { ReplHistory, caretOnFirstLine, caretOnLastLine, indent } from "./editor";
import { environmentMenuItems, envSelectable, envSourceLabel } from "./envmenu";
import { nbT } from "./copy";
import { installNotebook } from "./install";
import { setExecutionFetch } from "../execution/api";
import { branchT } from "../execution/copy";
import type { NotebookCell } from "./types";
import {
  copyNotebookCell,
  currentKernelStatus,
  editAsNewCell,
  executeNotebookCode,
  forkNotebookCell,
  handleKernelStatus,
  kernelAction,
  kernelCtl,
  forkPending,
  invalidateKernelCache,
  kernelView,
  nbSwitchEnv,
  nbUseDefaultR,
  notebookOnTurnDone,
  promoteNotebookCell,
  reconcileReplReceipts,
  recheckReplReceipt,
  refreshKernelState,
  replBusy,
  replEnabledNow,
  replHistory,
  replInterruptible,
  replLoad,
  replNotice,
  resetReplReceipts,
  shortRuntime,
  syncKernel,
} from "./kernel";
import {
  REPL_RECEIPT_GRACE_MS,
  REPL_RECEIPT_PREFIX,
  outstandingReplReceipts,
  rememberReplReceipt,
} from "./receipt";
import { rememberExecutionState } from "../timeline/island";
import {
  followStreamingOutput,
  isNearBottom,
  measureNotebookFollow,
  nbRender,
  onNotebookScroll,
  setNotebookRenderImpl,
  takeJumpToLatest,
} from "./scroll";

function flushRaf(queue: Array<(t: number) => void>): void {
  const q = queue.splice(0);
  for (const cb of q) cb(0);
}

describe("F-14 Notebook", () => {
  const rafs: Array<(t: number) => void> = [];
  let paints = 0;

  beforeEach(() => {
    resetStoreFields();
    resetWsHandlers();
    resetCellOutputs();
    resetHighlightMemo();
    highlightCalls.mockClear();
    setNotebookApi(null);
    setArtifactCreatedSideEffects(null);
    rafs.length = 0;
    paints = 0;
    vi.stubGlobal("requestAnimationFrame", (cb: (t: number) => void) => {
      rafs.push(cb);
      return rafs.length;
    });
    setNotebookRenderImpl(() => {
      paints++;
    });
    dock.value = { open: true, tab: "notebook" };
    activeTab.value = "notebook";
    currentId.value = "frame-1";
    installNotebook({});
    registerBuiltinHandlers();
  });

  afterEach(() => {
    dialogMock.answer = () => false;
    vi.unstubAllGlobals();
    setNotebookRenderImpl(null);
    setNotebookApi(null);
    setArtifactCreatedSideEffects(null);
    resetWsHandlers();
  });

  describe("mergeNotebookCells", () => {
    it("drops prior-frame output and highlight identities but reuses current-frame entries", () => {
      const oldOutput = cellOutput("shared-cell-id");
      oldOutput.stdout.value = "old frame output";
      const oldHtml = highlightCellSource("shared-cell-id", "print(1)", "python");

      expect(cellOutput("shared-cell-id")).toBe(oldOutput);
      expect(highlightCellSource("shared-cell-id", "print(1)", "python")).toBe(oldHtml);
      expect(highlightCalls).toHaveBeenCalledTimes(1);

      resetNotebookCellCaches("frame-1", "frame-1");
      expect(cellOutput("shared-cell-id")).toBe(oldOutput);
      expect(highlightCellSource("shared-cell-id", "print(1)", "python")).toBe(oldHtml);
      expect(highlightCalls).toHaveBeenCalledTimes(1);

      resetNotebookCellCaches("frame-1", "frame-2");

      const currentOutput = cellOutput("shared-cell-id");
      expect(currentOutput).not.toBe(oldOutput);
      expect(currentOutput.stdout.value).toBe("");
      const currentHtml = highlightCellSource("shared-cell-id", "print(1)", "python");
      expect(currentHtml).toBe(oldHtml);
      expect(highlightCalls).toHaveBeenCalledTimes(2);
      expect(cellOutput("shared-cell-id")).toBe(currentOutput);
      expect(highlightCellSource("shared-cell-id", "print(1)", "python")).toBe(currentHtml);
      expect(highlightCalls).toHaveBeenCalledTimes(2);
    });

    it("keys by producing_cell_id and lets the server record win", () => {
      const local = [
        { producing_cell_id: "c1", cell_index: 1, source: "local", stdout: "old" },
        { producing_cell_id: "c2", cell_index: 2, source: "keep" },
      ];
      const server = [{ producing_cell_id: "c1", cell_index: 1, source: "server", stdout: "new" }];
      const merged = mergeNotebookCells(server, local);
      expect(merged).toHaveLength(2);
      expect(merged[0] && merged[0].source).toBe("server");
      expect(merged[0] && merged[0].stdout).toBe("new");
      expect(merged[1] && merged[1].producing_cell_id).toBe("c2");
    });

    it("sorts by cell_index then by key", () => {
      const merged = mergeNotebookCells(
        [
          { producing_cell_id: "b", cell_index: 2 },
          { producing_cell_id: "a", cell_index: 1 },
        ],
        [{ producing_cell_id: "c", cell_index: 1 }],
      );
      expect(merged.map(nbCellKey)).toEqual(["a", "c", "b"]);
    });

    it("falls back to legacy:kernel:index when no cell id", () => {
      const cell = { kernel_id: "r", cell_index: 3, source: "x" };
      expect(nbCellKey(cell)).toBe("legacy:r:3");
    });
  });

  describe("_seenChunks replay dedup (app.js:9851-9853)", () => {
    function start(id: string): void {
      nbCellStart({
        type: "notebook_cell_start",
        producing_cell_id: id,
        cell_id: id,
        cell_index: 1,
        kernel_id: "python",
        language: "python",
      });
      flushRaf(rafs);
    }

    it("ignores a replayed chunk_id on the same stream", () => {
      start("c1");
      nbCellChunk({
        producing_cell_id: "c1",
        stream: "stdout",
        chunk_id: 1,
        chunk: "hello",
      });
      nbCellChunk({
        producing_cell_id: "c1",
        stream: "stdout",
        chunk_id: 1,
        chunk: "hello",
      });
      const cell = nbFindCell("c1");
      expect(cell && cell.stdout).toBe("hello");
      expect(cellOutput("c1").stdout.value).toBe("hello");
    });

    it("treats the same chunk_id on stderr as a different key", () => {
      start("c1");
      nbCellChunk({ producing_cell_id: "c1", stream: "stdout", chunk_id: 1, chunk: "out" });
      nbCellChunk({ producing_cell_id: "c1", stream: "stderr", chunk_id: 1, chunk: "err" });
      const cell = nbFindCell("c1");
      expect(cell && cell.stdout).toBe("out");
      expect(cell && cell.stderr).toBe("err");
    });

    it("accepts chunk_id 0 (nullish check, not truthy)", () => {
      start("c1");
      nbCellChunk({ producing_cell_id: "c1", stream: "stdout", chunk_id: 0, chunk: "zero" });
      nbCellChunk({ producing_cell_id: "c1", stream: "stdout", chunk_id: 0, chunk: "again" });
      expect(nbFindCell("c1") && nbFindCell("c1")!.stdout).toBe("zero");
    });

    it("falls back to sequence when chunk_id is absent", () => {
      start("c1");
      nbCellChunk({ producing_cell_id: "c1", stream: "stdout", sequence: 4, chunk: "a" });
      nbCellChunk({ producing_cell_id: "c1", stream: "stdout", sequence: 4, chunk: "a" });
      expect(nbFindCell("c1") && nbFindCell("c1")!.stdout).toBe("a");
    });

    it("updates only the matching cell's output signal", () => {
      start("c1");
      start("c2");
      nbCellChunk({ producing_cell_id: "c1", chunk_id: 1, chunk: "one" });
      expect(cellOutput("c1").stdout.value).toBe("one");
      expect(cellOutput("c2").stdout.value).toBe("");
      expect(nbFindCell("c2") && nbFindCell("c2")!.stdout).toBe("");
    });

    it("does not schedule a pane rebuild on chunk", () => {
      start("c1");
      paints = 0;
      nbCellChunk({ producing_cell_id: "c1", chunk_id: 1, chunk: "x" });
      flushRaf(rafs);
      expect(paints).toBe(0);
    });

    it("caps live output at 1MB", () => {
      start("c1");
      nbCellChunk({
        producing_cell_id: "c1",
        chunk_id: 1,
        chunk: "x".repeat(LIVE_OUTPUT_CHAR_CAP + 50),
      });
      const out = nbFindCell("c1")!.stdout || "";
      expect(out.endsWith(LIVE_OUTPUT_TRUNCATION)).toBe(true);
      expect(out.length).toBe(LIVE_OUTPUT_CHAR_CAP + LIVE_OUTPUT_TRUNCATION.length);
    });
  });

  describe("start / finished / draft", () => {
    it("does not inherit stdout from a finished cell on replay start", () => {
      cells.value = [
        {
          producing_cell_id: "c1",
          cell_id: "c1",
          stdout: "old-complete",
          status: "ok",
          live: false,
        },
      ];
      nbCellStart({
        producing_cell_id: "c1",
        cell_id: "c1",
        cell_index: 1,
      });
      const cell = nbFindCell("c1");
      expect(cell && cell.stdout).toBe("");
      expect(cell && cell.live).toBe(true);
      expect(cell && cell._seenChunks).toBeUndefined();
      expect(asSavedHas("c1")).toBe(false);
    });

    it("inherits stdout and _seenChunks from an already-running live cell", () => {
      nbCellStart({ producing_cell_id: "c1", cell_id: "c1" });
      nbCellChunk({ producing_cell_id: "c1", chunk_id: 1, chunk: "keep" });
      const seen = nbFindCell("c1")!._seenChunks;
      nbCellStart({ producing_cell_id: "c1", cell_id: "c1" });
      const cell = nbFindCell("c1");
      expect(cell && cell.stdout).toBe("keep");
      expect(cell && cell._seenChunks).toBe(seen);
    });

    it("moves a finished cell out of liveCells into cells", () => {
      nbCellStart({ producing_cell_id: "c1", cell_id: "c1", cell_index: 2 });
      nbCellFinished({
        producing_cell_id: "c1",
        cell_id: "c1",
        stdout: "done",
        status: "ok",
      });
      expect(asLiveHas("c1")).toBe(false);
      expect(asSavedHas("c1")).toBe(true);
      expect(nbFindCell("c1") && nbFindCell("c1")!.live).toBe(false);
      expect(nbFindCell("c1") && nbFindCell("c1")!.stdout).toBe("done");
    });

    it("ignores a stale draft revision", () => {
      nbCellDraft({ draft_id: "d1", revision: 2, source: "v2" });
      nbCellDraft({ draft_id: "d1", revision: 1, source: "v1" });
      expect(nbFindCell("d1") && nbFindCell("d1")!.source).toBe("v2");
    });

    it("discards a draft", () => {
      nbCellDraft({ draft_id: "d1", revision: 1, source: "x" });
      nbCellDraft({ draft_id: "d1", revision: 2, status: "discarded" });
      expect(nbFindCell("d1")).toBeNull();
      expect(_liveCell.value).toBeNull();
    });
  });

  describe("_kc invalidate timings", () => {
    function seedCache(): void {
      const kc = _kc.value;
      kc.id = "frame-1";
      kc.st = { alive: true, state: "running" };
      kc.stAt = 99;
      kc.envs = [{ name: "python" }];
      kc.cur = "python";
      kc.envAt = 77;
    }

    function expectInvalidated(): void {
      const kc = _kc.value;
      expect(kc.id).toBeNull();
      expect(kc.st).toBeNull();
      expect(kc.stAt).toBe(0);
      expect(kc.envs).toBeNull();
      expect(kc.cur).toBeNull();
      expect(kc.envAt).toBe(0);
    }

    it("clears id/st/envs (app.js:9955)", () => {
      seedCache();
      const before = _kc.value;
      invalidateKernelCache();
      expectInvalidated();
      // A new object, not an in-place edit: whoever reads `_kc` hears about
      // it without a hand-maintained epoch counter.
      expect(_kc.value).not.toBe(before);
    });

    it("invalidates on kernel_status for the open session", () => {
      seedCache();
      onEvent({ type: "kernel_status", frame_id: "frame-1", status: "restarted", generation: 2 });
      expectInvalidated();
    });

    it("stores a kernel_status sandbox scrubbed, keeping the permission state", () => {
      securityState.value = {
        sandbox: { state: "old" },
        permission: { mode: "ask", pending_count: 2, unattended: "deny" },
      };
      onEvent({
        type: "kernel_status",
        frame_id: "frame-1",
        status: "restarted",
        sandbox: { state: "enforced", mode: 7, runtimes: "not-a-list", detail: "x".repeat(900) },
      });
      const state = securityState.value as {
        sandbox: { state: string; mode: string; runtimes: unknown[]; detail: string };
        permission: { mode: string; pending_count: number };
      };
      expect(state.sandbox.state).toBe("enforced");
      expect(state.sandbox.mode).toBe("7");
      expect(state.sandbox.runtimes).toEqual([]);
      expect(state.sandbox.detail.length).toBeLessThanOrEqual(500);
      expect(state.permission).toEqual({ mode: "ask", pending_count: 2, unattended: "deny" });
    });

    it("does not invalidate kernel_status for another session", () => {
      seedCache();
      onEvent({ type: "kernel_status", frame_id: "other", status: "stopped" });
      expect(_kc.value.id).toBe("frame-1");
      expect(_kc.value.st).toEqual({ alive: true, state: "running" });
    });

    it("invalidates on notebookOnTurnDone (F-11 turnDone hook, app.js:5854)", () => {
      seedCache();
      notebookOnTurnDone();
      expectInvalidated();
    });

    it("invalidates on nbSwitchEnv (app.js:10060)", async () => {
      seedCache();
      setNotebookApi(async () => ({ ok: true }));
      await nbSwitchEnv("science");
      expectInvalidated();
    });
  });

  describe("kernel status reads", () => {
    type Pending = { path: string; answer: (body: Record<string, unknown>) => void };
    function deferApi(): Pending[] {
      const pending: Pending[] = [];
      setNotebookApi(
        (path) =>
          new Promise((resolve) => {
            pending.push({ path, answer: resolve });
          }),
      );
      return pending;
    }
    const settle = (): Promise<void> => new Promise((resolve) => setTimeout(resolve, 0));

    it("a read still out for the previous session does not block the new one", async () => {
      const pending = deferApi();
      currentId.value = "frame-a";
      void refreshKernelState();
      invalidateKernelCache();
      currentId.value = "frame-b";
      void refreshKernelState();
      expect(pending.map((p) => p.path)).toEqual(["/frames/frame-a/kernel", "/frames/frame-b/kernel"]);
      pending[1]!.answer({ alive: true, state: "running" });
      pending[0]!.answer({ alive: false, state: "stopped" });
      await settle();
      expect(_kc.value.id).toBe("frame-b");
      expect(_kc.value.st).toEqual({ alive: true, state: "running" });
    });

    it("an answer that crossed an invalidation is shown, then read again", async () => {
      const pending = deferApi();
      void refreshKernelState();
      invalidateKernelCache();
      pending[0]!.answer({ alive: true, generation: 1 });
      await settle();
      expect(_kc.value.st).toEqual({ alive: true, generation: 1 });
      void refreshKernelState();
      expect(pending).toHaveLength(2);
      pending[1]!.answer({ alive: true, generation: 2 });
      await settle();
      expect(_kc.value.st).toEqual({ alive: true, generation: 2 });
    });

    it("keeps the last read on screen across an invalidation", async () => {
      setNotebookApi(async () => ({ alive: true, state: "running", repl_enabled: true }));
      await refreshKernelState();
      const shown = kernelView.value;
      expect(replEnabledNow()).toBe(true);
      invalidateKernelCache();
      expect(_kc.value.st).toBeNull();
      // Clearing what was shown flashed the status line to "…" and unmounted
      // the REPL panel after every turn, until the next read landed.
      expect(kernelView.value).toBe(shown);
      expect(currentKernelStatus()).toEqual({ alive: true, state: "running", repl_enabled: true });
      expect(replEnabledNow()).toBe(true);
    });

    it("shows nothing read for another session", async () => {
      setNotebookApi(async () => ({ alive: true, repl_enabled: true }));
      await refreshKernelState();
      currentId.value = "frame-2";
      expect(currentKernelStatus()).toBeNull();
      expect(replEnabledNow()).toBe(false);
    });

    it("reads only while the Notebook is on screen, and not again while fresh", async () => {
      const paths: string[] = [];
      setNotebookApi(async (path) => {
        paths.push(path);
        return path.endsWith("/environments") ? { environments: [], current: "python" } : { alive: true };
      });
      dock.value = { open: false, tab: "notebook" };
      syncKernel(true);
      dock.value = { open: true, tab: "files" };
      activeTab.value = "files";
      syncKernel(true);
      await settle();
      expect(paths).toEqual([]);
      activeTab.value = "notebook";
      syncKernel(true);
      await settle();
      expect(paths).toEqual(["/frames/frame-1/kernel", "/frames/frame-1/environments"]);
      syncKernel(true);
      await settle();
      expect(paths).toHaveLength(2);
    });
  });

  describe("cell actions: one request each, and only true feedback", () => {
    it("a second REPL submission while the first is in flight sends nothing", async () => {
      const posts: string[] = [];
      let answer: (body: Record<string, unknown>) => void = () => undefined;
      setNotebookApi((path) => {
        posts.push(path);
        return new Promise((resolve) => {
          answer = resolve;
        });
      });
      const first = executeNotebookCode("print(1)", "python");
      // A double click on Rerun: each POST carried a new execution_id, and
      // the server's FIFO ran code with side effects twice.
      const second = executeNotebookCode("print(1)", "python");
      expect(posts).toEqual(["/frames/frame-1/kernel/execute"]);
      expect(await second).toBe(false);
      answer({ status: "accepted" });
      expect(await first).toBe(true);
    });

    it("says a refused manual run in the Notebook, not under the chat composer (SYNC-27)", async () => {
      // The switch went off in another window: the refusal was written under
      // the chat composer, away from the Notebook the code was typed in.
      const hints: Array<[string, boolean | undefined]> = [];
      vi.stubGlobal("hint", (msg: string, err?: boolean) => hints.push([msg, err]));
      const paths: string[] = [];
      setNotebookApi(async (path) => {
        paths.push(path);
        if (path.endsWith("/kernel/execute")) {
          // A 403, as `notebookFetch` reports it: a definite refusal.
          throw Object.assign(
            new Error("notebook REPL is disabled; turn on manual Notebook cells in Settings → General"),
            { status: 403 },
          );
        }
        return { alive: true, repl_enabled: false };
      });
      expect(await executeNotebookCode("print(1)", "python")).toBe(false);
      expect(replNotice.value).toEqual({
        sid: "frame-1",
        text: expect.stringContaining("notebook REPL is disabled"),
      });
      expect(hints.filter(([, err]) => err)).toEqual([]);
      // The next accepted run clears it.
      setNotebookApi(async () => ({ status: "accepted" }));
      expect(await executeNotebookCode("print(2)", "python")).toBe(true);
      expect(replNotice.value).toBeNull();
    });

    it("a REPL execution whose terminal event was lost settles after a replay gap", async () => {
      // NB-2: a dropped socket lost `execution_state`; the input stayed
      // disabled until a reload because nothing else cleared the pending run.
      const tick = (): Promise<void> => new Promise((resolve) => setTimeout(resolve, 0));
      let listed = true;
      const reads: string[] = [];
      setNotebookApi(async (path) => {
        reads.push(path);
        if (path.endsWith("/kernel/execute")) {
          // P0-2: the server mints the execution id the 202 names.
          return {
            status: "accepted",
            admission_state: "accepted",
            execution_id: "repl-server-minted",
            owner: { kind: "user_repl", id: "repl-server-minted" },
          };
        }
        if (path.endsWith("/execution-queue")) {
          return listed
            ? { owner: { execution_id: (pendingReplIdentity.value as { execution_id: string }).execution_id }, queue: [] }
            : { owner: null, queue: [] };
        }
        return { cells: [] };
      });
      expect(await executeNotebookCode("for i in range(5000): print(i)", "python")).toBe(true);
      expect(replBusy.value).toBe(true);
      _replayGap.value = "frame-1";
      await tick();
      expect(reads.filter((p) => p.endsWith("/execution-queue"))).toHaveLength(1);
      expect(replBusy.value).toBe(true); // still running on the server
      _replayGap.value = null;
      listed = false;
      _replayGap.value = "frame-1";
      await tick();
      expect(replBusy.value).toBe(false);
      expect(pendingReplIdentity.value).toBeNull();
    });

    it("Restart interrupts the user's own running cell instead of queueing behind it", async () => {
      // NB-10: a restart waited for the running REPL cell, and the header kept
      // the old generation and "Busy" with nothing saying a restart was asked.
      dialogMock.answer = () => true;
      vi.stubGlobal("hint", () => undefined);
      executionQueue.value = {
        owner: { execution_id: "repl-1", owner: { kind: "user_repl", id: "repl-1" } },
        queue: [],
      };
      const paths: string[] = [];
      let seenAction: unknown = "unset";
      setNotebookApi(async (path) => {
        paths.push(path);
        if (path.endsWith("/kernel/restart")) seenAction = kernelAction.value;
        return { ok: true };
      });
      await kernelCtl("restart");
      expect(paths).toEqual(["/frames/frame-1/kernel/interrupt", "/frames/frame-1/kernel/restart"]);
      expect(seenAction).toEqual({ sid: "frame-1", action: "restart" });
      expect(kernelAction.value).toBeNull();
    });

    it("a restart or stop drops the Variable Inspector's read of the old namespace", () => {
      variableInspector.value = {
        language: "python",
        results: { python: { variables: [{ name: "v" }] }, r: { variables: [] } },
        loading: null,
        error: "",
        request: 1,
      };
      handleKernelStatus({ type: "kernel_status", status: "env_changed" });
      expect(Object.keys(variableInspector.value.results)).toEqual(["r"]);
      handleKernelStatus({ type: "kernel_status", status: "restarted", generation: 2 });
      expect(variableInspector.value.results).toEqual({});
    });

    it("Fork sends one request while one is out, and says when the branch exists", async () => {
      branchState.value = { capabilities: { fork_from_cell: true } };
      const hints: string[] = [];
      vi.stubGlobal("hintThroughReread", (say: () => string) => hints.push(say()));
      const posts: string[] = [];
      let answer: (response: Response) => void = () => undefined;
      vi.stubGlobal("fetch", (url: string) => {
        posts.push(url);
        return new Promise<Response>((resolve) => {
          answer = resolve;
        });
      });
      const cell = { producing_cell_id: "c7", fork_checkpoint_id: "ckpt-0123456789" };
      const first = forkNotebookCell(cell);
      const second = forkNotebookCell(cell);
      expect(posts).toEqual(["/api/v1/frames/frame-1/branches/fork"]);
      await second;
      answer(new Response(JSON.stringify({ branch_id: "b2" }), { status: 200 }));
      await first;
      expect(hints).toEqual([t("branch.forked", shortRuntime("ckpt-0123456789"))]);
      expect(forkPending.value).toBeNull();
    });

    it("Fork shows the server's refusal, not a success", async () => {
      branchState.value = { capabilities: { fork_from_cell: true } };
      const hints: string[] = [];
      vi.stubGlobal("hintThroughReread", (say: () => string) => hints.push(say()));
      const sentence = "historical source has no exact cursor checkpoint";
      vi.stubGlobal("fetch", async () => new Response(JSON.stringify({ error: sentence }), { status: 409 }));
      await forkNotebookCell({ producing_cell_id: "c7", fork_checkpoint_id: "ckpt-1" });
      // R1-UIA-12: the 409 for no cursor checkpoint says why, not "failed: <sentence>".
      expect(hints).toEqual([branchT("branch.noCheckpoint")]);
      expect(forkPending.value).toBeNull();
    });

    it("saving a cell as a file while the session runs says why in the page's language", async () => {
      const before = LANG;
      branchState.value = { capabilities: { promote: true } };
      const hints: Array<[string, boolean | undefined]> = [];
      vi.stubGlobal("hint", (message: string, err?: boolean) => hints.push([message, err]));
      vi.stubGlobal("fetch", async () => new Response(JSON.stringify({
        error: "session workspace is busy with another execution",
        code: "trusted_capture_busy", status: 409, request_id: "r1",
      }), { status: 409 }));
      try {
        await setLang("zh");
        await promoteNotebookCell({ producing_cell_id: "c7" });
        expect(hints).toEqual([["Notebook 操作失败：会话正忙，请等当前任务或后台任务结束后再试", true]]);
      } finally {
        await setLang(before);
      }
    });

    it("Copy says it failed when no write was confirmed, and leaves the REPL draft alone", async () => {
      const hints: Array<[string, boolean | undefined]> = [];
      vi.stubGlobal("hint", (message: string, err?: boolean) => hints.push([message, err]));
      vi.stubGlobal("navigator", { clipboard: { writeText: () => Promise.reject(new Error("denied")) } });
      vi.stubGlobal("document", undefined);
      const drafts = _replDrafts.value;
      await copyNotebookCell("print(1)");
      expect(hints).toEqual([[copyFailedText(), true]]);
      expect(_replDrafts.value).toBe(drafts);
      expect(_replDrafts.value).toEqual({ python: "", r: "" });
    });

    it("Copy says it copied only after a confirmed write", async () => {
      const hints: Array<[string, boolean | undefined]> = [];
      vi.stubGlobal("hint", (message: string, err?: boolean) => hints.push([message, err]));
      let written = "";
      vi.stubGlobal("navigator", {
        clipboard: {
          writeText: async (text: string) => {
            written = text;
          },
        },
      });
      await copyNotebookCell("print(2)");
      expect(written).toBe("print(2)");
      expect(hints).toEqual([[t("nb.action.copied"), undefined]]);
    });
  });

  describe("Stop says what it cancels, and afterwards only what the server confirmed", () => {
    const posts: string[] = [];
    const dialogs: string[] = [];
    const hints: Array<[string, boolean]> = [];
    const lasting: string[] = [];
    let answer: () => Response | Promise<Response>;
    let before = LANG;

    const STOP = "POST /api/v1/frames/frame-1/kernel/stop";
    const json = (body: unknown, status = 200) => () => new Response(JSON.stringify(body), { status });
    /** The daemon's answer to a stop with two executions queued behind the running one. */
    const receipt = (over: Record<string, unknown> = {}) => ({
      ok: true,
      state: "stopped",
      frame_id: "frame-1",
      cancelled_queued: ["exec-a", "exec-b"],
      ...over,
    });
    const settle = () => new Promise((resolve) => setTimeout(resolve, 5));

    beforeEach(async () => {
      before = LANG;
      await setLang("zh");
      resetKernelMonitor();
      posts.length = 0;
      dialogs.length = 0;
      hints.length = 0;
      answer = json(receipt());
      dialogMock.answer = (text) => {
        dialogs.push(text);
        return true;
      };
      vi.stubGlobal("hint", (msg: string, err?: boolean) => void hints.push([msg, err === true]));
      lasting.length = 0;
      vi.stubGlobal("hintRefusal", (say: () => string) => {
        lasting.push(say());
        hints.push([say(), true]);
      });
      vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
        posts.push(`${init?.method || "GET"} ${url}`);
        return answer();
      });
    });

    afterEach(async () => {
      await setLang(before);
    });

    it("says before it is confirmed what stops, what is cancelled and what is kept", async () => {
      for (const [lang, facts] of [
        ["zh", ["停止正在执行的智能体回合或单元", "取消排队中的消息和单元", "重新启动内核后也不会再执行", "清空内存中的变量", "会话、Notebook 和文件都保留"]],
        ["en", ["stops the agent turn or cell that is running", "cancels queued messages and cells", "will not run after a restart", "clears the variables in memory", "session, Notebook and files are kept"]],
      ] as const) {
        await setLang(lang);
        dialogs.length = 0;
        await kernelCtl("stop");
        expect(dialogs).toHaveLength(1);
        for (const fact of facts) expect(dialogs[0]).toContain(fact);
        // The queue can change while the dialog is open: no count is promised.
        expect(dialogs[0]).not.toMatch(/\d/);
        // The Compute panel's Stop does the same thing, so it says the same thing.
        const effects = (text: string) => text.slice(text.search(/[？?]/) + 1).trim();
        expect(effects(computeT("compute.stopConfirm", "Clustering run"))).toBe(effects(dialogs[0]!));
      }
    });

    const zhUnconfirmed = "停止结果未确认，请先查看内核状态，再决定是否重新停止。";
    const enUnconfirmed = "Stop not confirmed. Check the kernel's status before you stop it again.";
    const zhUncounted = "内核已停止，取消的排队项数未知。";
    const enUncounted = "Kernel stopped; how many queued items were cancelled is not known.";
    it.each<[string, () => Response | Promise<Response>, string, string, boolean]>([
      ["two queued items", json(receipt()), "内核已停止，取消了 2 项排队中的工作。", "Kernel stopped; 2 queued items were cancelled.", false],
      [
        "one queued item",
        json(receipt({ cancelled_queued: ["exec-a"] })),
        "内核已停止，取消了 1 项排队中的工作。",
        "Kernel stopped; 1 queued item was cancelled.",
        false,
      ],
      [
        "an empty queue",
        json(receipt({ cancelled_queued: [] })),
        "内核已停止，取消了 0 项排队中的工作。",
        "Kernel stopped; 0 queued items were cancelled.",
        false,
      ],
      ["no count", json(receipt({ cancelled_queued: undefined })), zhUncounted, enUncounted, false],
      ["a count that is not a list", json(receipt({ cancelled_queued: 2 })), zhUncounted, enUncounted, false],
      ["a repeated id", json(receipt({ cancelled_queued: ["exec-a", "exec-a"] })), zhUncounted, enUncounted, false],
      ["an empty id", json(receipt({ cancelled_queued: ["exec-a", ""] })), zhUncounted, enUncounted, false],
      [
        "no resident kernel",
        json(receipt({ state: "none", cancelled_queued: [] })),
        "这个会话没有运行中的内核。",
        "This session has no kernel running.",
        false,
      ],
      ["another session's receipt", json(receipt({ frame_id: "frame-2" })), zhUnconfirmed, enUnconfirmed, true],
      ["no state", json(receipt({ state: undefined })), zhUnconfirmed, enUnconfirmed, true],
      ["an empty body", () => new Response("", { status: 200 }), zhUnconfirmed, enUnconfirmed, true],
      ["a proxy's page", () => new Response("<html>sign in</html>", { status: 200 }), zhUnconfirmed, enUnconfirmed, true],
      ["a 503", json({ error: "upstream unavailable", status: 503 }, 503), zhUnconfirmed, enUnconfirmed, true],
      ["a lost connection", () => Promise.reject(new TypeError("Failed to fetch")), zhUnconfirmed, enUnconfirmed, true],
      [
        "a 403",
        json({ error: "notebook REPL is disabled", status: 403, request_id: "r-1" }, 403),
        "内核操作失败：notebook REPL is disabled [r-1]",
        "Kernel operation failed: notebook REPL is disabled [r-1]",
        true,
      ],
      ["a 404", json({ error: "not found", status: 404 }, 404), "内核操作失败：not found", "Kernel operation failed: not found", true],
    ])("reports %s, once, and drops the kernel status it had read", async (_name, reply, zh, en, isError) => {
      answer = reply;
      for (const [lang, line] of [["zh", zh], ["en", en]] as const) {
        await setLang(lang);
        hints.length = 0;
        posts.length = 0;
        rafs.length = 0;
        _kc.value = { ..._kc.value, id: "frame-1", st: { alive: true } };
        await kernelCtl("stop");
        await settle();
        expect(hints).toEqual([[line, isError]]);
        // Nothing is sent again: a second stop could cancel work queued since.
        expect(posts).toEqual([STOP]);
        // The header reads the status again on the repaint this asks for.
        expect(_kc.value.st).toBeNull();
        expect(rafs).toHaveLength(1);
        flushRaf(rafs);
        expect(kernelAction.value).toBeNull();
        expect(stoppingSessions.value.has("frame-1")).toBe(false);
      }
    });

    it.each(["zh", "en"] as const)("sends nothing when the dialog is cancelled, and can be asked again (%s)", async (lang) => {
      await setLang(lang);
      dialogMock.answer = () => false;
      await kernelCtl("stop");
      expect(posts).toEqual([]);
      expect(hints).toEqual([]);
      dialogMock.answer = () => true;
      await kernelCtl("stop");
      expect(posts).toEqual([STOP]);
    });

    it.each([
      ["zh", "正在停止…", "内核已停止，取消了 2 项排队中的工作。"],
      ["en", "Stopping…", "Kernel stopped; 2 queued items were cancelled."],
    ] as const)("asks once and sends once however often Stop is clicked (%s)", async (lang, stopping, line) => {
      await setLang(lang);
      let confirm: (yes: boolean) => void = () => undefined;
      dialogMock.answer = (text) => {
        dialogs.push(text);
        return new Promise((resolve) => (confirm = resolve));
      };
      let reply: (response: Response) => void = () => undefined;
      answer = () => new Promise((resolve) => (reply = resolve));
      const first = kernelCtl("stop");
      const second = kernelCtl("stop");
      await settle();
      expect(dialogs).toHaveLength(1);
      expect(posts).toEqual([]);
      confirm(true);
      await vi.waitFor(() => expect(posts).toEqual([STOP]));
      expect(kernelAction.value).toEqual({ sid: "frame-1", action: "stop" });
      // In flight: a click that still reaches Stop is answered, not sent.
      dialogMock.answer = (text) => {
        dialogs.push(text);
        return true;
      };
      await kernelCtl("stop");
      expect(dialogs).toHaveLength(1);
      expect(posts).toEqual([STOP]);
      expect(hints).toEqual([[stopping, false]]);
      reply(json(receipt())());
      await Promise.all([first, second]);
      expect(hints).toEqual([[stopping, false], [line, false]]);
      expect(posts).toEqual([STOP]);
      expect(kernelAction.value).toBeNull();
    });

    it("shares one stop per session with the Compute panel", async () => {
      let reply: (body: unknown) => void = () => undefined;
      const fromPanel = stopSessionKernels("frame-1", () => new Promise((resolve) => (reply = resolve)));
      await kernelCtl("stop");
      expect(dialogs).toEqual([]);
      expect(posts).toEqual([]);
      // The Notebook's own button is not off for the panel's stop, so the click is answered.
      expect(hints).toEqual([["正在停止…", false]]);
      reply(receipt());
      expect(await fromPanel).toEqual({ kind: "stopped", cancelled: 2 });

      let release: (response: Response) => void = () => undefined;
      answer = () => new Promise((resolve) => (release = resolve));
      const fromNotebook = kernelCtl("stop");
      await vi.waitFor(() => expect(posts).toEqual([STOP]));
      const post = vi.fn(async () => receipt());
      expect(await stopSessionKernels("frame-1", post)).toEqual({ kind: "busy" });
      expect(post).not.toHaveBeenCalled();
      // Another session's kernel is not held up by it.
      expect(await stopSessionKernels("frame-2", async () => receipt({ frame_id: "frame-2" }))).toEqual({
        kind: "stopped",
        cancelled: 2,
      });
      release(json(receipt())());
      await fromNotebook;
    });

    it.each<[string, () => Response | Promise<Response>]>([
      ["a receipt", json(receipt())],
      ["a refusal", json({ error: "notebook REPL is disabled", status: 403 }, 403)],
      ["a lost connection", () => Promise.reject(new TypeError("Failed to fetch"))],
    ])("says nothing on a session opened while the stop was out (%s)", async (_name, reply) => {
      for (const lang of ["zh", "en"] as const) {
        await setLang(lang);
        currentId.value = "frame-1";
        posts.length = 0;
        let release: () => void = () => undefined;
        answer = () => new Promise<void>((resolve) => (release = resolve)).then(reply);
        const stop = kernelCtl("stop");
        await vi.waitFor(() => expect(posts).toEqual([STOP]));
        currentId.value = "frame-2";
        release();
        await stop;
        expect(hints).toEqual([]);
        expect(posts).toEqual([STOP]);
      }
    });

    it("sends nothing when another session was opened behind the dialog", async () => {
      dialogMock.answer = () => {
        currentId.value = "frame-2";
        return true;
      };
      await kernelCtl("stop");
      expect(posts).toEqual([]);
      expect(hints).toEqual([]);
    });

    it("keeps the count when the socket's own 'kernel stopped' arrives after the answer", async () => {
      // Two connections: the event is sent first, but nothing orders their arrival.
      const line = "内核已停止，取消了 2 项排队中的工作。";
      const stopped = { type: "kernel_status", status: "stopped", frame_id: "frame-1" };
      await kernelCtl("stop");
      handleKernelStatus(stopped);
      expect(hints[hints.length - 1]).toEqual([line, false]);

      // Someone else's stop has no receipt here, so it stays the general line.
      const now = Date.now();
      const clock = vi.spyOn(Date, "now").mockReturnValue(now + 60_000);
      try {
        handleKernelStatus(stopped);
        expect(hints[hints.length - 1]).toEqual([t("kernel.stopped"), false]);
      } finally {
        clock.mockRestore();
      }
      await kernelCtl("stop");
      currentId.value = "frame-2";
      handleKernelStatus({ ...stopped, frame_id: "frame-2" });
      expect(hints[hints.length - 1]).toEqual([t("kernel.stopped"), false]);
    });

    it("lets the socket settle a stop whose answer was lost", async () => {
      answer = () => Promise.reject(new TypeError("Failed to fetch"));
      await kernelCtl("stop");
      expect(hints).toEqual([[zhUnconfirmed, true]]);
      handleKernelStatus({ type: "kernel_status", status: "stopped", frame_id: "frame-1" });
      expect(hints[1]).toEqual([t("kernel.stopped"), false]);
    });

    it("leaves Start and Restart as they were", async () => {
      answer = json({ ok: true, state: "stopped", frame_id: "frame-1", cancelled_queued: ["exec-a"] });
      await kernelCtl("start");
      await kernelCtl("restart");
      expect(dialogs).toEqual([t("nb.kernel.restartConfirm")]);
      expect(posts).toEqual([
        "POST /api/v1/frames/frame-1/kernel/start",
        "POST /api/v1/frames/frame-1/kernel/restart",
      ]);
      expect(hints).toEqual([]);
      answer = json({ error: "kernel is busy", status: 409 }, 409);
      await kernelCtl("start");
      expect(hints).toEqual([["内核操作失败：kernel is busy", true]]);
    });

    const waiting: Array<[string, () => Promise<unknown>, string]> = [
      ["Start", () => kernelCtl("start"), "nb.kernel.opFailed"],
      ["Restart", () => kernelCtl("restart"), "nb.kernel.opFailed"],
      ["another environment", () => nbSwitchEnv("science"), "nb.kernel.envSwitchFailed"],
      ["the default R", () => nbUseDefaultR(), "nb.kernel.envSwitchFailed"],
    ];

    it.each(waiting)("says in the page's language that %s never got its turn, and why", async (_what, press, line) => {
      const dropped: string[] = [];
      vi.stubGlobal("dropHint", (of: string) => dropped.push(of));
      for (const code of ["execution_cancelled", "branch_changed"]) {
        hints.length = lasting.length = 0;
        const refused = json({ error: "the server's sentence", code, status: 409, request_id: "r1" }, 409);
        answer = () => {
          expect(dropped.splice(0)).toEqual(["kernel"]); // why the last try failed is gone by now
          return refused();
        };
        await press();
        expect(hints).toEqual([[t(line, queueRefusalText({ code })), true]]);
        // After a switch this window reads the session again, which clears any other line.
        expect(lasting).toEqual([hints[0]![0]]);
        expect(hints[0]![0]).not.toMatch(/[A-Za-z]{3}/);
      }
      // A failure keeps its text, and the id under which the server logged it.
      hints.length = 0;
      answer = json({ error: "Internal server error", code: "internal_error", status: 500, request_id: "req-7" }, 500);
      await press();
      expect(hints).toEqual([[t(line, "Internal server error [req-7]"), true]]);
    });

    // Where the refusal is a notice, the line went on saying that the restart will run.
    it("says that a restart waits for the agent only as long as it waits", async () => {
      const page = new FakeDoc();
      const line = page.createElement("div");
      line.id = "composer-hint";
      page.body.appendChild(line);
      vi.stubGlobal("document", page);
      vi.stubGlobal("hintRefusal", () => undefined);
      running.value = true;
      executionQueue.value = { owner: { execution_id: "t-1", owner: { kind: "agent", id: "t-1" } }, queue: [] };
      const said: string[] = [];
      answer = () => {
        said.push(line.textContent.trim());
        currentId.value = "frame-2"; // where a turn runs as well
        statusLine("");
        said.push(line.textContent.trim());
        currentId.value = "frame-1";
        running.value = false; // the turn ends, and the restart has its turn
        statusLine("");
        said.push(line.textContent);
        running.value = true;
        statusLine("");
        return json({ error: "x", code: "execution_cancelled", status: 409 }, 409)();
      };
      await kernelCtl("restart");
      expect(said).toEqual([nbT("nb.kernel.restartWaits"), t("toast.running"), ""]);
      expect(line.textContent.trim()).toBe(t("toast.running"));
    });

    it.each(waiting)("does not say in another session why %s was refused", async (_what, press) => {
      answer = () => {
        currentId.value = "frame-2";
        return json({ error: "x", code: "branch_changed", status: 409 }, 409)();
      };
      await press();
      expect(hints).toEqual([]);
    });
  });

  describe("scroll follow + reading delay (app.js:10339-10350, 9900-9908)", () => {
    it("treats <120px from the bottom as following", () => {
      expect(isNearBottom({ scrollHeight: 1000, scrollTop: 890, clientHeight: 100 })).toBe(true);
      expect(isNearBottom({ scrollHeight: 1000, scrollTop: 700, clientHeight: 100 })).toBe(false);
      expect(measureNotebookFollow(null)).toBe(true);
    });

    it("marks dirty and skips paint while running and reading", () => {
      running.value = true;
      _nbReading.value = true;
      paints = 0;
      nbRender();
      expect(_nbDirty.value).toBe(true);
      expect(_nbSched.value).toBe(false);
      flushRaf(rafs);
      expect(paints).toBe(0);
    });

    it("flushes the deferred render when the user returns to the bottom", () => {
      running.value = true;
      _nbReading.value = true;
      _nbDirty.value = true;
      const body = { scrollHeight: 500, scrollTop: 400, clientHeight: 100 };
      onNotebookScroll(body);
      expect(_nbReading.value).toBe(false);
      expect(_nbDirty.value).toBe(false);
      expect(_nbSched.value).toBe(true);
      flushRaf(rafs);
      expect(paints).toBe(1);
    });

    it("sets _nbReading when scrolled up", () => {
      const body = { scrollHeight: 500, scrollTop: 0, clientHeight: 100 };
      onNotebookScroll(body);
      expect(_nbReading.value).toBe(true);
    });

    it("keeps the painted list while the reader is scrolled up during a turn", () => {
      const failed = {
        producing_cell_id: "a",
        cell_index: 1,
        origin: "agent",
        status: "error",
        kernel_id: "python",
        language: "python",
      };
      cells.value = [failed];
      expect(notebookViewEntries().map(nbCellKey)).toEqual(["a"]);
      running.value = true;
      _nbReading.value = true;
      // The agent retries: projected, the failed cell folds into the retry's
      // revisions. Painting that now would pull it out from under the reader.
      liveCells.value = [{ ...failed, producing_cell_id: "b", cell_index: 2, status: "running", live: true }];
      expect(notebookViewEntries().map(nbCellKey)).toEqual(["a"]);
      expect(_nbDirty.value).toBe(true);
      _nbReading.value = false;
      const flushed = notebookViewEntries();
      expect(flushed.map(nbCellKey)).toEqual(["b"]);
      expect((flushed[0]!._revisions || []).map(nbCellKey)).toEqual(["a"]);
    });

    it("scrolling another dock pane says nothing about the Notebook", () => {
      // `.dock-body` scrolls for every pane; the Timeline scrolled up must not
      // hold the Notebook's list the next time it is opened.
      activeTab.value = "timeline";
      onNotebookScroll({ scrollHeight: 2000, scrollTop: 0, clientHeight: 400 });
      expect(_nbReading.value).toBe(false);
    });

    it("comes back from another pane painting the current list", () => {
      cells.value = [{ producing_cell_id: "a", cell_index: 1 }];
      notebookViewEntries();
      onNotebookScroll({ scrollHeight: 2000, scrollTop: 0, clientHeight: 400 });
      expect(_nbReading.value).toBe(true);
      running.value = true;
      activeTab.value = "files";
      expect(_nbReading.value).toBe(false);
      cells.value = [
        { producing_cell_id: "a", cell_index: 1 },
        { producing_cell_id: "b", cell_index: 2 },
      ];
      activeTab.value = "notebook";
      expect(notebookViewEntries().map(nbCellKey)).toEqual(["a", "b"]);
    });

    // M-54: the Notebook opened at cell 1 and stayed there.
    it("opens at the latest cell, once there is a cell to show", () => {
      takeJumpToLatest(true);
      activeTab.value = "files";
      activeTab.value = "notebook";
      expect(takeJumpToLatest(false)).toBe(false);
      expect(takeJumpToLatest(true)).toBe(true);
      expect(takeJumpToLatest(true)).toBe(false);
      currentId.value = "frame-2";
      expect(takeJumpToLatest(true)).toBe(true);
    });

    // M-57: streaming output pushed the end away by itself, after which no
    // new cell was followed and the list could be held for the whole turn.
    it("keeps a following reader at the end while output streams, and only them", () => {
      const body = { scrollHeight: 3000, scrollTop: 0, clientHeight: 400 };
      vi.stubGlobal("document", { getElementById: () => ({ parentElement: body }) });
      running.value = true;
      _nbReading.value = false;
      followStreamingOutput();
      followStreamingOutput();
      expect(rafs).toHaveLength(1);
      flushRaf(rafs);
      expect(body.scrollTop).toBe(3000);
      // The scroll event of our own move, after more output landed, is not
      // the reader scrolling away.
      body.scrollHeight = 3600;
      onNotebookScroll(body);
      expect(_nbReading.value).toBe(false);

      // A reader who scrolled up is left where they are.
      body.scrollTop = 0;
      onNotebookScroll(body);
      expect(_nbReading.value).toBe(true);
      followStreamingOutput();
      flushRaf(rafs);
      expect(body.scrollTop).toBe(0);
    });

    // M-77: the variable list had to be refreshed by hand after every run.
    it("reads a variable list the reader loaded again when the turn ends", async () => {
      const reads: string[] = [];
      setExecutionFetch(async (url) => {
        reads.push(String(url));
        return new Response(JSON.stringify({ available: false, state: "busy" }));
      });
      try {
        running.value = true;
        running.value = false;
        await Promise.resolve();
        expect(reads).toEqual([]);
        variableInspector.value = { ...variableInspector.value, language: "python", results: { python: {} } };
        running.value = true;
        running.value = false;
        await vi.waitFor(() => expect(reads).toHaveLength(1));
      } finally {
        setExecutionFetch(null);
      }
    });

    it("never holds back another session's list", () => {
      cells.value = [{ producing_cell_id: "a", cell_index: 1 }];
      notebookViewEntries();
      running.value = true;
      _nbReading.value = true;
      currentId.value = "frame-2";
      cells.value = [{ producing_cell_id: "z", cell_index: 1 }];
      expect(notebookViewEntries().map(nbCellKey)).toEqual(["z"]);
    });
  });

  describe("window contract + traceback", () => {
    it("assigns highlightTraceback and notebookExportLink on the install target", () => {
      const target: Record<string, unknown> = {};
      installNotebook(target);
      expect(target.highlightTraceback).toBe(highlightTraceback);
      expect(typeof target.notebookExportLink).toBe("function");
    });

    it("escapes XSS samples in highlightTraceback", () => {
      const html = highlightTraceback(
        'File "<img src=x onerror=\\"window.__xssProbe()\\">", line 1\n' +
          "ValueError: <script>window.__xssProbe()</script>",
      );
      expect(html).not.toMatch(/<script/i);
      expect(html).not.toMatch(/<img/i);
      expect(html).toContain("&lt;");
      expect(html).toContain("tb-loc");
      expect(html).toContain("tb-final");
    });

    it("makes the clean notebook the primary export and keeps the raw log (NB-1)", () => {
      const primary = NOTEBOOK_EXPORTS[0]!;
      const raw = NOTEBOOK_EXPORTS[1]!;
      expect(primary.variant).toBe("clean");
      expect(notebookExportHref("f-exec-root", primary)).toBe(
        "/api/v1/frames/f-exec-root/notebook/export?variant=clean",
      );
      expect(raw.language).toBe("bundle");
      expect(notebookExportHref("f-exec-root", raw)).toBe(
        "/api/v1/frames/f-exec-root/notebook/export?language=bundle",
      );
      expect(primary.label?.()).toMatch(/ipynb/);
      expect(raw.label?.()).not.toBe(primary.label?.());
    });

    // SYNC-8 follow-up: the split-button is built once per session (or per
    // provenance panel) and its labels stayed in the language they were built in.
    it("relabels a built export button when the language changes", async () => {
      class Node {
        tagName: string;
        className = "";
        textContent = "";
        innerHTML = "";
        href = "";
        onclick: unknown = null;
        attrs = new Map<string, string>();
        kids: Node[] = [];
        constructor(tag: string) {
          this.tagName = tag.toUpperCase();
        }
        setAttribute(name: string, value: string) {
          this.attrs.set(name, String(value));
        }
        getAttribute(name: string) {
          return this.attrs.has(name) ? this.attrs.get(name)! : null;
        }
        appendChild(kid: Node) {
          this.kids.push(kid);
          return kid;
        }
        querySelectorAll(selector: string): Node[] {
          const out: Node[] = [];
          const match = (n: Node) =>
            selector.startsWith("[")
              ? n.attrs.has(selector.slice(1, -1))
              : selector.startsWith(".")
                ? n.className.split(/\s+/).includes(selector.slice(1))
                : false;
          const walk = (n: Node) => n.kids.forEach((kid) => { if (match(kid)) out.push(kid); walk(kid); });
          walk(this);
          return out;
        }
      }
      const body = new Node("body");
      const doc = Object.assign(body, {
        body,
        documentElement: new Node("html"),
        createElement: (tag: string) => new Node(tag),
      });
      vi.stubGlobal("document", doc);
      const before = LANG;
      try {
        await setLang("en");
        body.appendChild(notebookExportLink("f-lang") as unknown as Node);
        const label = () => body.querySelectorAll("[data-nb-export]").map((n) => n.textContent);
        expect(label()[0]).toBe(NOTEBOOK_EXPORTS[0]!.label!());
        const english = label();
        await setLang("zh");
        expect(label()[0]).toBe(NOTEBOOK_EXPORTS[0]!.label!());
        expect(label()).not.toEqual(english);
        relabelNotebookExports(doc as unknown as ParentNode);
        expect(label()).toHaveLength(NOTEBOOK_EXPORTS.length);
      } finally {
        await setLang(before);
        vi.unstubAllGlobals();
      }
    });

    // E / M-61 and TEAM-13: the label named both formats whatever the session
    // held, and a click said nothing about whether anything arrived.
    it("names .ipynb or .zip from the session's languages, and says what was downloaded", async () => {
      expect(notebookLanguages(["python", "python — lab_env"])).toBe("python");
      expect(notebookLanguages(["r — lab_env", "python"])).toBe("python r");
      const made: Array<Record<string, any>> = [];
      vi.stubGlobal("document", {
        querySelectorAll: () => [],
        documentElement: {},
        createElement: (tag: string) => {
          const attrs = new Map<string, string>();
          const node: Record<string, any> = {
            tagName: tag.toUpperCase(),
            className: "",
            textContent: "",
            innerHTML: "",
            href: "",
            kids: [] as unknown[],
            setAttribute: (k: string, v: string) => void attrs.set(k, v),
            getAttribute: (k: string) => (attrs.has(k) ? attrs.get(k)! : null),
            appendChild: (kid: unknown) => (node.kids.push(kid), kid),
          };
          made.push(node);
          return node;
        },
      });
      const before = LANG;
      try {
        await setLang("en");
        const label = (languages: string) => {
          made.length = 0;
          notebookExportLink("f-lang", languages);
          return made.find((n) => n.getAttribute("data-nb-export") === "0")!.textContent;
        };
        expect(label("python")).toBe("Download notebook (.ipynb)");
        expect(label("r")).toBe("Download notebook (.ipynb)");
        expect(label("python r")).toBe("Download notebooks (.zip: Python and R)");
        made.length = 0;
        saved.flashes.length = 0;
        saved.urls.length = 0;
        notebookExportLink("f-lang", "python");
        const primary = made.find((n) => n.className === "prov-dlbtn")!;
        let prevented = false;
        primary.onclick({ button: 0, preventDefault: () => (prevented = true) });
        // The download path imports `../sessions/package` lazily; on a busy CI
        // worker that first import took longer than waitFor's 1 s default.
        await vi.waitFor(() => expect(saved.flashes).toHaveLength(1), { timeout: 10000 });
        expect(prevented).toBe(true);
        expect(saved.urls).toEqual(["/api/v1/frames/f-lang/notebook/export?variant=clean"]);
        expect(saved.flashes[0]).toBe("Downloaded Growth assay.ipynb (2.0 KB)");
      } finally {
        await setLang(before);
        vi.unstubAllGlobals();
      }
    });

    // CLI-2: the clean notebook saved as "RNA-seq质控与差异分析.ipynb" and the
    // Markdown as "f-7f16ab70f984.md"; every Notebook export takes the server's
    // (session-title) name now.
    it("lets the server name every Notebook export, and only sources.zip by frame id", () => {
      for (const option of NOTEBOOK_EXPORTS) {
        const name = exportDownloadName("f-7f16ab70f984", option);
        if (option.path) expect(name).toBe("f-7f16ab70f984.sources.zip");
        else expect(name).toBe("");
      }
    });

    it("builds the sources.zip export on the execution-sources route", () => {
      const sources = NOTEBOOK_EXPORTS.find((o) => o.suffix === "sources.zip");
      expect(sources).toBeTruthy();
      expect(notebookExportHref("f-exec-root", sources!)).toBe(
        "/api/v1/frames/f-exec-root/execution-sources/export",
      );
    });
  });

  describe("live figure mount + highlight cache", () => {
    it("pushes an image onto the producing live cell while running", () => {
      running.value = true;
      nbCellStart({ producing_cell_id: "c1", cell_id: "c1" });
      mountLiveNotebookFigure({
        type: "artifact_created",
        artifact: {
          filename: "plot.png",
          content_type: "image/png",
          producing_cell_id: "c1",
        },
      });
      expect(nbFindCell("c1") && nbFindCell("c1")!.figures).toEqual(["plot.png"]);
      expect(cellOutput("c1").figures.value).toEqual(["plot.png"]);
    });

    it("returns the same highlight HTML when source is unchanged", () => {
      const a = highlightCellSource("c1", "print(1)", "python");
      const b = highlightCellSource("c1", "print(1)", "python");
      expect(a).toBe(b);
      const c = highlightCellSource("c1", "print(2)", "python");
      expect(c).not.toBe(a);
    });
  });

  describe("appendTextNodeDelta", () => {
    it("appends only the new suffix", () => {
      const node = {
        data: "hel",
        appendData(s: string) {
          this.data += s;
        },
      };
      const seen = appendTextNodeDelta(node, 3, "hello");
      expect(node.data).toBe("hello");
      expect(seen).toBe(5);
    });

    it("replaces when the next text is shorter (truncation)", () => {
      const node = {
        data: "hello world",
        appendData(s: string) {
          this.data += s;
        },
      };
      appendTextNodeDelta(node, 11, "hi");
      expect(node.data).toBe("hi");
    });
  });

  describe("paintStreamedText (a <pre> that came back after being elided)", () => {
    type FakeText = { data: string; appendData: (s: string) => void };
    function fakePre(): { firstChild: FakeText | null; appendChild: (node: FakeText) => void } {
      const pre = {
        firstChild: null as FakeText | null,
        appendChild(node: FakeText) {
          pre.firstChild = node;
        },
      };
      return pre;
    }
    function paint(pre: ReturnType<typeof fakePre> | null, seen: number, text: string): number {
      return paintStreamedText(pre as unknown as Parameters<typeof paintStreamedText>[0], seen, text);
    }

    beforeEach(() => {
      vi.stubGlobal("document", {
        createTextNode: (data: string): FakeText => ({
          data,
          appendData(s: string) {
            this.data += s;
          },
        }),
      });
    });

    it("repaints the whole output when the <pre> was unmounted in between", () => {
      const first = fakePre();
      let seen = paint(first, 0, "abc");
      expect(first.firstChild?.data).toBe("abc");
      seen = paint(null, seen, "abc\u0000\u0001");
      expect(seen).toBe(0);
      const second = fakePre();
      paint(second, seen, "abcdef");
      expect(second.firstChild?.data).toBe("abcdef");
    });

    it("starts a new, empty <pre> from zero whatever count it is handed", () => {
      const first = fakePre();
      const seen = paint(first, 0, "abc");
      const second = fakePre();
      paint(second, seen, "abcdef");
      expect(second.firstChild?.data).toBe("abcdef");
      paint(second, 6, "abcdefgh");
      expect(second.firstChild?.data).toBe("abcdefgh");
    });

    it("shows a finished record exactly, not as a tail on what streamed", () => {
      const pre = fakePre();
      const seen = paint(pre, 0, "partial line");
      paintStreamedText(pre as unknown as Parameters<typeof paintStreamedText>[0], seen, "final record!", true);
      expect(pre.firstChild?.data).toBe("final record!");
    });
  });

  describe("projectNotebookCells", () => {
    it("groups agent retries after a failed cell", () => {
      const grouped = projectNotebookCells([
        {
          producing_cell_id: "a",
          origin: "agent",
          status: "error",
          kernel_id: "python",
          language: "python",
        },
        {
          producing_cell_id: "b",
          origin: "agent",
          status: "ok",
          kernel_id: "python",
          language: "python",
        },
      ]);
      expect(grouped).toHaveLength(1);
      expect(grouped[0] && grouped[0].producing_cell_id).toBe("b");
      expect(grouped[0] && grouped[0].attempt_count).toBe(2);
      expect(grouped[0] && grouped[0]._revisions && grouped[0]!._revisions!.length).toBe(1);
    });

    // NB-4: a failed import folded into the next, unrelated cell as "2
    // attempts". The same sources as the server's twin test
    // (test_an_unrelated_cell_after_a_failure_is_not_its_retry).
    it("keeps an unrelated cell after a failure as its own cell", () => {
      const cell = (id: string, source: string, status: string): NotebookCell => ({
        producing_cell_id: id, origin: "agent", status, kernel_id: "python", language: "python", source,
      });
      const projected = projectNotebookCells([
        cell("load", "import openpyxl\nwb = openpyxl.load_workbook('demo.xlsx')", "error"),
        cell("probe", "host.env.list(['openpyxl', 'pandas'])", "ok"),
        cell("fit", "model = fit(table, start=0.5)", "error"),
        cell("refit", "model = fit(table, start=0.1, bounds=(0, 1))", "ok"),
      ]);
      expect(projected.map(nbCellKey)).toEqual(["load", "probe", "refit"]);
      expect(projected.map((entry) => entry.attempt_count)).toEqual([1, 1, 2]);
      expect((projected[2]!._revisions || []).map(nbCellKey)).toEqual(["fit"]);
    });

    it("judges a draft only once it runs, not while its source is still arriving", () => {
      const failed: NotebookCell = {
        producing_cell_id: "a", origin: "agent", status: "error", kernel_id: "python", language: "python",
        source: "model = fit(table, start=0.5)",
      };
      const retry: NotebookCell = {
        ...failed, producing_cell_id: "b", status: "drafting", draft: true, live: true,
      };
      expect(projectNotebookCells([failed, retry]).map(nbCellKey)).toEqual(["a", "b"]);
      expect(projectNotebookCells([failed, { ...retry, draft: false, status: "running" }]).map(nbCellKey)).toEqual(["b"]);
    });

    it("compares code by its identifiers and numbers", () => {
      expect(similarCode("score = calculate(table)", "table = load()\nscore = calculate(table)")).toBe(true);
      expect(similarCode("import openpyxl", "host.env.list(['pandas'])")).toBe(false);
      // Nothing to compare on either side: only identical text is the same step.
      expect(similarCode("", "")).toBe(true);
      expect(similarCode("# 读取", "# 绘图")).toBe(false);
    });

    // The memoized cell view only skips a cell whose props are the same
    // object; every projection used to clone every cell.
    it("returns the same projected object for finished records that did not change", () => {
      const failed = { producing_cell_id: "a", origin: "agent", status: "error", kernel_id: "python", language: "python" };
      const retry = { producing_cell_id: "b", origin: "agent", status: "ok", kernel_id: "python", language: "python" };
      const other = { producing_cell_id: "c", origin: "user", status: "ok" };
      const first = projectNotebookCells([failed, retry, other]);
      const second = projectNotebookCells([failed, retry, other]);
      expect(second).toHaveLength(2);
      expect(second[0]).toBe(first[0]);
      expect(second[1]).toBe(first[1]);
      const changed = { ...other, stdout: "new" };
      const third = projectNotebookCells([failed, retry, changed]);
      expect(third[0]).toBe(first[0]);
      expect(third[1]).not.toBe(first[1]);
      expect(third[1]!.stdout).toBe("new");
    });

    it("rebuilds a group with a running member, whose record changes in place", () => {
      const live: NotebookCell = { producing_cell_id: "r", live: true, status: "running" };
      const before = projectNotebookCells([live]);
      live.output_artifacts = [{ filename: "p.png", artifact_id: "art", version_id: "v1", url: "/u" }];
      const after = projectNotebookCells([live]);
      expect(after[0]).not.toBe(before[0]);
      expect(after[0]!.output_artifacts).toHaveLength(1);
    });

    it("keeps a record's identity when the execution log sends it back unchanged", async () => {
      let stdout = "1\n";
      setNotebookApi(async () => ({
        entries: [
          { producing_cell_id: "k1", cell_index: 1, status: "ok", stdout, figures: ["f.png"] },
          { producing_cell_id: "k2", cell_index: 2, status: "ok", stdout: "2\n" },
        ],
        kernels: ["python"],
      }));
      await loadExecutionLog("frame-1");
      const [k1, k2] = cells.value as NotebookCell[];
      await loadExecutionLog("frame-1");
      expect((cells.value as NotebookCell[])[0]).toBe(k1);
      expect((cells.value as NotebookCell[])[1]).toBe(k2);
      stdout = "1\nmore\n";
      await loadExecutionLog("frame-1");
      expect((cells.value as NotebookCell[])[0]).not.toBe(k1);
      expect((cells.value as NotebookCell[])[0]!.stdout).toBe("1\nmore\n");
      expect((cells.value as NotebookCell[])[1]).toBe(k2);
    });
  });

  describe("WS wiring", () => {
    it("routes notebook_cell_* only when mine(fid)", () => {
      currentId.value = "frame-1";
      onEvent({
        type: "notebook_cell_start",
        root_frame_id: "frame-1",
        producing_cell_id: "c9",
        cell_id: "c9",
      });
      expect(nbFindCell("c9")).toBeTruthy();
      onEvent({
        type: "notebook_cell_start",
        root_frame_id: "other",
        producing_cell_id: "c8",
        cell_id: "c8",
      });
      expect(nbFindCell("c8")).toBeNull();
    });
  });
});

function asLiveHas(id: string): boolean {
  return (liveCells.value as { producing_cell_id?: string }[]).some(
    (c) => c.producing_cell_id === id,
  );
}

function asSavedHas(id: string): boolean {
  return (cells.value as { producing_cell_id?: string }[]).some((c) => c.producing_cell_id === id);
}


describe("Notebook immutable output selection", () => {
  const binding = { filename: "one/plot.png", artifact_id: "a", version_id: "v1", url: "/api/v1/artifacts/versions/v1" };
  it("matches the full filename and distinguishes saving, unknown and ambiguous history", () => {
    expect(notebookArtifactState({ output_artifacts: [binding] }, "one/plot.png").artifact).toBe(binding);
    expect(notebookArtifactState({ output_artifacts: [binding] }, "two/plot.png").state).toBe("unconfirmed");
    expect(notebookArtifactState({ live: true }, "one/plot.png").state).toBe("saving");
    expect(notebookArtifactState({}, "one/plot.png").state).toBe("unconfirmed");
    expect(notebookArtifactState({ output_artifacts: [binding, { ...binding, version_id: "v2" }] }, binding.filename).state).toBe("unconfirmed");
  });
  class ArtifactNode {
    children: ArtifactNode[] = [];
    textContent = "";
    className = "";
    href = "";
    parent: ArtifactNode | null = null;
    onclick: (() => void) | null = null;
    attrs: Record<string, string> = {};
    constructor(public tag: string) {}
    appendChild(child: ArtifactNode) { this.children.push(child); child.parent = this; return child; }
    remove() { if (this.parent) this.parent.children = this.parent.children.filter((c) => c !== this); }
    setAttribute(name: string, value: string) { this.attrs[name] = value; }
  }
  const errorCard = (holder: ArtifactNode) => holder.children[0];
  const retryButton = (holder: ArtifactNode) =>
    errorCard(holder)?.children.find(
      (node) => node.tag === "button" && node.textContent === filesT("viewer.read.retry"),
    );
  const downloadLink = (holder: ArtifactNode) =>
    errorCard(holder)?.children.find((node) => node.tag === "a");

  it("keeps a failed exact table visible with its reason, download and retry", async () => {
    const holder = new ArtifactNode("div");
    const reads: string[] = [];
    vi.stubGlobal("document", { createElement: (tag: string) => new ArtifactNode(tag) });
    vi.stubGlobal("fetch", async (url: string) => {
      reads.push(url);
      return new Response(reads.length === 1 ? "missing" : "a,b\n1,2", { status: reads.length === 1 ? 404 : 200 });
    });
    try {
      const dispose = renderTableInto(holder as unknown as HTMLElement, "table.csv", "/api/v1/artifacts/versions/table-v1");
      await new Promise((resolve) => setTimeout(resolve, 0));
      expect(errorCard(holder)?.className).toBe("nbc-artifact-error");
      expect(errorCard(holder)?.children[0]?.textContent).toBe(
        filesT("viewer.read.failedStatus", 404),
      );
      expect(downloadLink(holder)?.href).toBe("/api/v1/artifacts/versions/table-v1");
      retryButton(holder)!.onclick?.();
      await new Promise((resolve) => setTimeout(resolve, 0));
      expect(reads).toEqual(["/api/v1/artifacts/versions/table-v1", "/api/v1/artifacts/versions/table-v1"]);
      expect(holder.children[0]?.className).toBe("nbc-table-scroll");
      dispose();
    } finally { vi.unstubAllGlobals(); }
  });

  it("draws every row of a table that writes inch marks in its cells", async () => {
    const holder = new ArtifactNode("div");
    vi.stubGlobal("document", { createElement: (tag: string) => new ArtifactNode(tag) });
    vi.stubGlobal("fetch", async () => new Response('id,name\n1,12" pipe\n2,elbow\n3,5" tee\n'));
    try {
      const dispose = renderTableInto(holder as unknown as HTMLElement, "table.csv", "/api/v1/artifacts/versions/fittings-v1");
      await new Promise((resolve) => setTimeout(resolve, 0));
      const body = holder.children[0]!.children[0]!.children[1]!;
      expect(body.children.map((tr) => tr.children.map((td) => td.textContent))).toEqual([
        ["1", '12" pipe'], ["2", "elbow"], ["3", '5" tee'],
      ]);
      dispose();
    } finally { vi.unstubAllGlobals(); }
  });

  // P1-2: a confirmed output whose snapshot is gone says so; no retry can help.
  it("says an exact table's snapshot is unavailable, with its download and no retry", async () => {
    const holder = new ArtifactNode("div");
    vi.stubGlobal("document", { createElement: (tag: string) => new ArtifactNode(tag) });
    vi.stubGlobal("fetch", async () => new Response(
      JSON.stringify({ error: "artifact version snapshot is unavailable", code: "artifact_version_unavailable" }),
      { status: 404, headers: { "content-type": "application/json; charset=utf-8" } },
    ));
    try {
      const dispose = renderTableInto(holder as unknown as HTMLElement, "table.csv", "/api/v1/artifacts/versions/gone-v1");
      await new Promise((resolve) => setTimeout(resolve, 0));
      expect(errorCard(holder)?.className).toBe("nbc-artifact-error");
      expect(errorCard(holder)?.children[0]?.textContent).toBe(filesT("files.version.snapshotUnavailable"));
      expect(retryButton(holder)).toBeUndefined();
      expect(downloadLink(holder)?.href).toBe("/api/v1/artifacts/versions/gone-v1");
      dispose();
    } finally { vi.unstubAllGlobals(); }
  });

  it("shows the read limit without a pointless retry, and retries a failed read", async () => {
    const holder = new ArtifactNode("div");
    let missing = true;
    let busy = false;
    vi.stubGlobal("document", { createElement: (tag: string) => new ArtifactNode(tag) });
    vi.stubGlobal("fetch", async () => {
      if (busy) return new Response("busy", { status: 503 });
      if (missing) {
        return {
          ok: true,
          status: 200,
          headers: new Headers({ "content-length": String(9 * 1024 * 1024) }),
          body: {
            cancel: async () => {},
            getReader: () => {
              throw new Error("the body must not be read");
            },
          },
        } as unknown as Response;
      }
      return new Response("a,b\n1,2\n");
    });
    try {
      const url = "/api/v1/artifacts/versions/table-limit";
      const dispose = renderTableInto(holder as unknown as HTMLElement, "table.csv", url);
      await new Promise((resolve) => setTimeout(resolve, 0));
      expect(errorCard(holder)?.children[0]?.textContent).toBe(
        filesT("viewer.read.limit", bytes(PREVIEW_READ_MAX_BYTES)),
      );
      // ART-2: over the limit on every attempt, so only the download is offered.
      expect(retryButton(holder)).toBeUndefined();
      expect(downloadLink(holder)?.href).toBe(url);
      dispose();
      busy = true;
      const again = new ArtifactNode("div");
      const disposeAgain = renderTableInto(again as unknown as HTMLElement, "table.csv", url);
      await new Promise((resolve) => setTimeout(resolve, 0));
      expect(retryButton(again)).toBeDefined();
      busy = false;
      missing = false;
      retryButton(again)!.onclick?.();
      await new Promise((resolve) => setTimeout(resolve, 0));
      expect(again.children[0]?.className).toBe("nbc-table-scroll");
      disposeAgain();
    } finally { vi.unstubAllGlobals(); }
  });
});

describe("REPL editor keys (NB-7)", () => {
  it("Tab indents at the caret and every selected line; Shift+Tab dedents", () => {
    expect(indent({ value: "x = 1", start: 0, end: 0 }, false)).toEqual({ value: "    x = 1", start: 4, end: 4 });
    const block = "for i in r:\nprint(i)\nprint(2)";
    const selected = indent({ value: block, start: 12, end: block.length }, false);
    expect(selected.value).toBe("for i in r:\n    print(i)\n    print(2)");
    const back = indent({ value: selected.value, start: selected.start, end: selected.end }, true);
    expect(back.value).toBe(block);
    // A selection that ends at a line start leaves that line alone.
    expect(indent({ value: "a\nb\nc", start: 0, end: 2 }, false).value).toBe("    a\nb\nc");
  });

  it("↑ on the first line recalls earlier input and ↓ walks back to the draft", () => {
    expect(caretOnFirstLine({ value: "a\nb", start: 1, end: 1 })).toBe(true);
    expect(caretOnFirstLine({ value: "a\nb", start: 3, end: 3 })).toBe(false);
    expect(caretOnLastLine({ value: "a\nb", start: 3, end: 3 })).toBe(true);
    const history = new ReplHistory();
    const entries = ["x = 1", "y = 2"];
    expect(history.older(entries, "draft")).toBe("y = 2");
    expect(history.older(entries, "y = 2")).toBe("x = 1");
    expect(history.older(entries, "x = 1")).toBeNull();
    expect(history.newer(entries)).toBe("y = 2");
    expect(history.newer(entries)).toBe("draft");
    expect(history.newer(entries)).toBeNull();
  });

  it("history is this session's REPL cells of the language; Edit loads a cell", () => {
    cells.value = [
      { producing_cell_id: "a", origin: "user", language: "python", source: "x = 1" },
      { producing_cell_id: "b", origin: "agent", language: "python", source: "agent()" },
      { producing_cell_id: "c", origin: "user", language: "r", source: "y <- 2" },
      { producing_cell_id: "d", origin: "user", language: "python", source: "x + 1" },
    ];
    expect(replHistory("python")).toEqual(["x = 1", "x + 1"]);
    expect(replHistory("r")).toEqual(["y <- 2"]);
    editAsNewCell({ producing_cell_id: "c", language: "r", source: "y <- 2" });
    expect(replLoad.value).toMatchObject({ code: "y <- 2", language: "r" });
  });
});

describe("Session options environment picker (ENV-6)", () => {
  const envs = [
    { name: "base", language: "python", runnable: true, builtin: true, notable: ["numpy"] },
    { name: "work", language: "python", runnable: true, builtin: false },
    { name: "r-mini", language: "r", runnable: false, builtin: false },
    { name: "broken", language: "python", runnable: false, builtin: true },
  ];

  beforeEach(() => {
    vi.stubGlobal("document", {
      createElement: () => ({ className: "", textContent: "", setAttribute: () => undefined }),
      querySelector: () => null,
    });
  });

  it("labels built-in and local environments and lets an R environment be chosen", () => {
    expect(envSourceLabel(envs[0]!)).toBe(nbT("nb.env.builtin"));
    expect(envSourceLabel(envs[1]!)).toBe(nbT("nb.env.local"));
    expect(envSelectable(envs[2]!)).toBe(true);
    expect(envSelectable(envs[3]!)).toBe(false);

    const picked: string[] = [];
    const items = environmentMenuItems({ envs, current: "base", currentR: null }, (name) => picked.push(name));
    const labels = items.map((item) => ("label" in item && item.label) || (item.node ? item.node.textContent : "sep"));
    expect(labels[0]).toBe(nbT("nb.env.group", "Python", "base"));
    expect(labels[1]).toContain("✓  base · " + nbT("nb.env.builtin"));
    expect(labels[2]).toContain("work · " + nbT("nb.env.local"));
    expect(labels).toContain(nbT("nb.env.group", "R", nbT("nb.env.default")));
    const click = (name: string) =>
      items.find((item) => "label" in item && typeof item.label === "string" && item.label.includes(name + " · "));
    click("work")!.onClick!();
    click("r-mini")!.onClick!();
    click("base")!.onClick!(); // already in use: no request
    click("broken")!.onClick!(); // cannot run: explained, not sent
    expect(picked).toEqual(["work", "r-mini"]);
  });

  it("says what the R default resolves to (ENV-3)", () => {
    const python = { available: true, environment: "base", kind: "builtin", version: "3.13.1" };
    const r = { available: true, selected: false, environment: "lab_env", kind: "local", version: "4.4.1" };
    const headings = (choice: Parameters<typeof environmentMenuItems>[0]) =>
      environmentMenuItems(choice, () => undefined)
        .map((item) => (item.node ? item.node.textContent : ""))
        .filter(Boolean);

    expect(headings({ envs, current: "base", currentR: null, runtimes: { python, r } })).toContain(
      nbT("nb.env.group", "R", nbT("nb.env.default") + " → lab_env · local · R 4.4.1"),
    );
    // A chosen R environment is named as before.
    expect(headings({ envs, current: "base", currentR: "lab_env", runtimes: { python, r } })).toContain(
      nbT("nb.env.group", "R", "lab_env"),
    );
    // No R environment to pick from: the group still says which R runs.
    const pythonOnly = envs.filter((row) => row.language === "python");
    expect(
      headings({ envs: pythonOnly, current: "base", currentR: null, runtimes: { python, r: { ...r, environment: "" } } }),
    ).toContain(nbT("nb.env.group", "R", nbT("nb.env.default") + " → R installed on this computer · local · R 4.4.1"));
  });

  // SCI-20: no ticked "default" row in the R group, and no way back to it
  // once a local R was picked.
  it("offers a default R row that goes back, and says which key package it lacks", () => {
    const python = { available: true, environment: "base", kind: "builtin", version: "3.13.1" };
    const r = {
      available: true,
      selected: false,
      checked: true,
      environment: "lab_env",
      kind: "local",
      version: "4.4.1",
      packages: [
        { name: "jsonlite", available: false },
        { name: "ggplot2", available: true },
      ],
    };
    const backToDefault = vi.fn();
    const labels = (currentR: string | null) =>
      environmentMenuItems({ envs, current: "base", currentR, runtimes: { python, r } }, () => undefined, backToDefault);
    const inUse = labels(null).find((item) => String(item.label || "").includes(nbT("nb.env.rDefaultRow", "")));
    expect(inUse?.label).toBe(
      "✓  " + nbT("nb.env.rDefaultRow", "lab_env · local · R 4.4.1 · jsonlite is not available"),
    );
    inUse?.onClick?.();
    expect(backToDefault).not.toHaveBeenCalled();

    const picked = labels("lab_env").find((item) => String(item.label || "").startsWith(nbT("nb.env.rDefaultRow", "")));
    expect(picked?.label).toBe(nbT("nb.env.rDefaultRow", nbT("nb.env.rDefaultAuto")));
    picked?.onClick?.();
    expect(backToDefault).toHaveBeenCalledTimes(1);
  });
});

/**
 * P0-2: a manual Cell's submission receipt. The page mints the key and
 * stores it (ids only) before the POST; a lost answer is asked about through
 * `GET /kernel/admissions/{id}`, never resent; Interrupt waits for a target
 * the server confirmed.
 */
describe("P0-2 manual Cell submission receipts", () => {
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

  type Call = { path: string; method: string; body: Record<string, unknown> };
  let store: MemoryStorage;
  let calls: Call[];
  const RECEIPT = /\/kernel\/admissions\//;
  const posts = (): Call[] => calls.filter((c) => c.method === "POST");
  const receiptReads = (): Call[] => calls.filter((c) => RECEIPT.test(c.path));
  const httpError = (status: number, message = "HTTP " + status): Error =>
    Object.assign(new Error(message), { status, code: "", requestId: "" });
  const keys = (): string[] => outstandingReplReceipts("frame-1");

  /** `routes` answers by path; a function may throw to model an HTTP error or a lost connection. */
  function api(routes: Record<string, (call: Call) => unknown>): void {
    setNotebookApi(async (path, init) => {
      const call: Call = {
        path,
        method: String(init?.method || "GET"),
        body: init?.body ? (JSON.parse(String(init.body)) as Record<string, unknown>) : {},
      };
      calls.push(call);
      for (const [suffix, answer] of Object.entries(routes)) {
        if (suffix === "receipt" ? RECEIPT.test(path) : path.endsWith(suffix)) {
          return (await answer(call)) as Record<string, unknown> | null;
        }
      }
      return { cells: [], entries: [] };
    });
  }

  beforeEach(() => {
    resetStoreFields();
    resetWsHandlers();
    resetReplReceipts();
    setNotebookApi(null);
    store = new MemoryStorage();
    calls = [];
    vi.stubGlobal("localStorage", store);
    vi.stubGlobal("hint", () => undefined);
    vi.stubGlobal("requestAnimationFrame", (cb: (t: number) => void) => setTimeout(() => cb(0), 0));
    vi.useFakeTimers();
    vi.setSystemTime(1_700_000_000_000);
    setNotebookRenderImpl(() => undefined);
    dock.value = { open: true, tab: "notebook" };
    activeTab.value = "notebook";
    currentId.value = "frame-1";
  });

  afterEach(() => {
    resetReplReceipts();
    vi.useRealTimers();
    vi.unstubAllGlobals();
    setNotebookRenderImpl(null);
    setNotebookApi(null);
  });

  it("stores a 32-hex key before the POST, sends no execution id, and adopts the server's", async () => {
    let storedAtPost: string[] = [];
    let entriesAtPost: Array<[string, string]> = [];
    api({
      "/kernel/execute": (call) => {
        storedAtPost = keys();
        entriesAtPost = [...store.data.entries()];
        expect(call.body).toMatchObject({ code: "x = 1", language: "python" });
        expect(call.body).not.toHaveProperty("execution_id");
        return {
          status: "accepted",
          admission_state: "accepted",
          execution_id: "repl-srv",
          owner: { kind: "user_repl", id: "repl-srv" },
          client_request_id: call.body.client_request_id,
        };
      },
    });
    expect(await executeNotebookCode("x = 1", "python")).toBe(true);
    const sent = String(posts()[0]!.body.client_request_id);
    expect(sent).toMatch(/^[0-9a-f]{32}$/);
    expect(storedAtPost).toEqual([sent]);
    // Ids only: the key names the session and the receipt, the value is the
    // mint time, and the code is nowhere in storage. Answered, it is forgotten.
    expect(entriesAtPost).toEqual([[REPL_RECEIPT_PREFIX("frame-1") + sent, String(Date.now())]]);
    expect([...store.data.entries()]).toEqual([]);
    expect(pendingReplIdentity.value).toEqual({
      frame_id: "frame-1",
      client_request_id: sent,
      execution_id: "repl-srv",
      owner: { kind: "user_repl", id: "repl-srv" },
      accepted: true,
      confirmed: true,
    });
    expect(replBusy.value).toBe(true);
    expect(replInterruptible.value).toBe(true);
  });

  it("settles a Cell whose terminal event arrived before its 202", async () => {
    let answer: (value: unknown) => void = () => undefined;
    api({
      "/kernel/execute": () =>
        new Promise((resolve) => {
          answer = resolve;
        }),
    });
    const run = executeNotebookCode("x = 1", "python");
    // Before the 202 the page has no execution id to match this against.
    rememberExecutionState({
      type: "execution_state",
      frame_id: "frame-1",
      execution_id: "repl-fast",
      owner: { kind: "user_repl", id: "repl-fast" },
      status: "completed",
    });
    expect(replBusy.value).toBe(true);
    answer({
      status: "accepted",
      admission_state: "accepted",
      execution_id: "repl-fast",
      owner: { kind: "user_repl", id: "repl-fast" },
    });
    expect(await run).toBe(true);
    expect(pendingReplIdentity.value).toBeNull();
    expect(replBusy.value).toBe(false);
    expect(calls.some((c) => c.path.endsWith("/execution-log"))).toBe(true);
  });

  it("a 4xx is a definite refusal: the key goes, the draft stays, nothing is asked", async () => {
    api({
      "/kernel/execute": () => {
        throw httpError(429, "the session queue is full");
      },
    });
    expect(await executeNotebookCode("x = 1", "python")).toBe(false);
    expect(keys()).toEqual([]);
    expect(receiptReads()).toEqual([]);
    expect(pendingReplIdentity.value).toBeNull();
    expect(replNotice.value).toEqual({ sid: "frame-1", text: expect.stringContaining("the session queue is full") });
  });

  it("a lost answer asks the receipt, stays busy without Interrupt, and never resends", async () => {
    api({
      "/kernel/execute": () => {
        throw new TypeError("Failed to fetch");
      },
      receipt: () => {
        throw httpError(404);
      },
    });
    expect(await executeNotebookCode("x = 1", "python")).toBe(false);
    const sent = String(posts()[0]!.body.client_request_id);
    expect(receiptReads()).toHaveLength(1);
    expect(replNotice.value).toEqual({ sid: "frame-1", text: nbT("nb.receipt.pending"), receipt: sent });
    expect(pendingReplIdentity.value).toEqual({ frame_id: "frame-1", client_request_id: sent, unconfirmed: true });
    expect(replBusy.value).toBe(true);
    // Another tab's Cell is running, and still Interrupt is not offered:
    // nothing names this submission's execution yet.
    executionQueue.value = {
      owner: { execution_id: "repl-other-tab", owner: { kind: "user_repl", id: "repl-other-tab" } },
      queue: [],
    };
    expect(replInterruptible.value).toBe(false);
    expect(keys()).toEqual([sent]);

    // Three bounded re-asks, three seconds apart; no POST among them.
    await vi.advanceTimersByTimeAsync(3000 * 3 + 10);
    expect(receiptReads()).toHaveLength(4);
    expect(posts()).toHaveLength(1);
    expect(replBusy.value).toBe(true);
    // Still inside the grace: the REPL stays busy until it ends.
    executionQueue.value = { owner: null, queue: [] };
    await vi.advanceTimersByTimeAsync(REPL_RECEIPT_GRACE_MS);
    expect(pendingReplIdentity.value).toBeNull();
    expect(replBusy.value).toBe(false);
    expect(replNotice.value && replNotice.value.receipt).toBe(sent);
    // Past the grace a 404 means the server never claimed it.
    expect(keys()).toEqual([]);
    expect(posts()).toHaveLength(1);
  });

  it("a 5xx whose receipt says accepted restores the exact execution and keeps no key", async () => {
    let sent = "";
    api({
      "/kernel/execute": (call) => {
        sent = String(call.body.client_request_id);
        throw httpError(502, "bad gateway");
      },
      receipt: () => ({
        admission_state: "accepted",
        language: "python",
        execution_id: "repl-srv",
        owner: { kind: "user_repl", id: "repl-srv" },
        producing_cell_id: null,
      }),
      "/execution-queue": () => ({ owner: { execution_id: "repl-srv" }, queue: [] }),
    });
    expect(await executeNotebookCode("x = 1", "python")).toBe(true);
    expect(pendingReplIdentity.value).toMatchObject({
      client_request_id: sent,
      execution_id: "repl-srv",
      confirmed: true,
    });
    expect(replInterruptible.value).toBe(true);
    expect(replNotice.value).toBeNull();
    expect(keys()).toEqual([]);
    expect(posts()).toHaveLength(1);
  });

  it("a lost answer whose receipt says refused keeps the draft and says why", async () => {
    api({
      "/kernel/execute": () => {
        throw new TypeError("network down");
      },
      receipt: () => ({ admission_state: "refused", refusal: { code: "branch_changed", status: 409 } }),
    });
    expect(await executeNotebookCode("x = 1", "python")).toBe(false);
    expect(pendingReplIdentity.value).toBeNull();
    expect(replNotice.value).toEqual({
      sid: "frame-1",
      text: nbT("nb.receipt.refused", queueRefusalText({ code: "branch_changed" })),
    });
    expect(keys()).toEqual([]);
    expect(posts()).toHaveLength(1);
  });

  it("a refusal that has no words here shows its code", async () => {
    api({
      "/kernel/execute": () => {
        throw new TypeError("network down");
      },
      receipt: () => ({ admission_state: "refused", refusal: { code: "queue_full", status: 429 } }),
    });
    expect(await executeNotebookCode("x = 1", "python")).toBe(false);
    expect(replNotice.value).toEqual({ sid: "frame-1", text: nbT("nb.receipt.refused", "queue_full") });
  });

  it("503 and offline receipt reads leave the submission pending, and Check again asks without a POST", async () => {
    let receiptAnswer: () => unknown = () => {
      throw httpError(503);
    };
    api({
      "/kernel/execute": () => {
        throw httpError(503);
      },
      receipt: () => receiptAnswer(),
    });
    expect(await executeNotebookCode("x = 1", "python")).toBe(false);
    const sent = String(posts()[0]!.body.client_request_id);
    expect(replNotice.value && replNotice.value.receipt).toBe(sent);
    receiptAnswer = () => {
      throw new TypeError("offline");
    };
    recheckReplReceipt("frame-1", sent);
    await vi.advanceTimersByTimeAsync(0);
    expect(receiptReads()).toHaveLength(2);
    expect(replNotice.value && replNotice.value.receipt).toBe(sent);
    expect(keys()).toEqual([sent]);
    expect(posts()).toHaveLength(1);
  });

  it("a reopened page restores an accepted, still-running Cell by its exact id", async () => {
    rememberReplReceipt("frame-1", "a".repeat(32));
    api({
      receipt: () => ({
        admission_state: "accepted",
        language: "r",
        execution_id: "repl-reopened",
        owner: { kind: "user_repl", id: "repl-reopened" },
      }),
      "/execution-queue": () => ({ owner: null, queue: [{ execution_id: "repl-reopened", queue_position: 1 }] }),
    });
    await reconcileReplReceipts("frame-1");
    expect(pendingReplIdentity.value).toEqual({
      frame_id: "frame-1",
      client_request_id: "a".repeat(32),
      execution_id: "repl-reopened",
      owner: { kind: "user_repl", id: "repl-reopened" },
      accepted: true,
      confirmed: true,
    });
    expect(replInterruptible.value).toBe(true);
    expect(keys()).toEqual([]);
    expect(posts()).toEqual([]);
  });

  it("a reopened page reads history for a finished Cell and says a refused one was not run", async () => {
    rememberReplReceipt("frame-1", "b".repeat(32));
    vi.setSystemTime(1_700_000_000_001);
    rememberReplReceipt("frame-1", "c".repeat(32));
    api({
      receipt: (call) =>
        call.path.includes("b".repeat(32))
          ? { admission_state: "accepted", execution_id: "repl-done", producing_cell_id: "c-done" }
          : { admission_state: "refused", refusal: { code: "queue_full", status: 429 } },
      "/execution-queue": () => ({ owner: null, queue: [] }),
    });
    await reconcileReplReceipts("frame-1");
    expect(pendingReplIdentity.value).toBeNull();
    expect(calls.some((c) => c.path.endsWith("/execution-log"))).toBe(true);
    expect(replNotice.value).toEqual({ sid: "frame-1", text: nbT("nb.receipt.refusedEarlier", "queue_full") });
    expect(keys()).toEqual([]);
    expect(posts()).toEqual([]);
  });

  it("a reopened page asks a just-minted key quietly, and past the grace shows Check again", async () => {
    rememberReplReceipt("frame-1", "d".repeat(32));
    api({
      receipt: () => {
        throw httpError(404);
      },
    });
    await reconcileReplReceipts("frame-1");
    // Another tab's POST may not have arrived yet: no notice, no busy REPL.
    expect(replNotice.value).toBeNull();
    expect(replBusy.value).toBe(false);
    expect(keys()).toEqual(["d".repeat(32)]);
    await vi.advanceTimersByTimeAsync(3000);
    expect(receiptReads()).toHaveLength(2);
    // Aged past the grace, the next answer is taken at face value.
    store.setItem(REPL_RECEIPT_PREFIX("frame-1") + "d".repeat(32), String(Date.now() - 2 * REPL_RECEIPT_GRACE_MS));
    await vi.advanceTimersByTimeAsync(3000);
    expect(replNotice.value).toEqual({ sid: "frame-1", text: nbT("nb.receipt.pending"), receipt: "d".repeat(32) });
    expect(replBusy.value).toBe(false);
    expect(posts()).toEqual([]);
  });

  it("notebookFetch keeps a 4xx, a 5xx and a lost connection apart", async () => {
    vi.stubGlobal("fetch", async (url: string) => {
      if (String(url).endsWith("/refused")) {
        return new Response(JSON.stringify({ error: "queue full", code: "queue_full", request_id: "req-9" }), {
          status: 429,
        });
      }
      if (String(url).endsWith("/broken")) return new Response("<html>bad gateway</html>", { status: 502 });
      throw new TypeError("Failed to fetch");
    });
    const caught = async (path: string): Promise<Record<string, unknown>> => {
      try {
        await notebookFetch(path);
      } catch (error) {
        return error as Record<string, unknown>;
      }
      throw new Error("no error");
    };
    const refused = await caught("/refused");
    expect(refused.message).toBe("queue full");
    expect([refused.status, refused.code, refused.requestId]).toEqual([429, "queue_full", "req-9"]);
    const broken = await caught("/broken");
    expect([broken.message, broken.status, broken.code]).toEqual(["HTTP 502", 502, ""]);
    const lost = await caught("/lost");
    expect(lost.status).toBeUndefined();
  });

  it("an older pending identity without a receipt key still names its own execution", () => {
    pendingReplIdentity.value = { frame_id: "frame-1", execution_id: "repl-old", owner: { kind: "user_repl", id: "repl-old" } };
    expect(replInterruptible.value).toBe(true);
    pendingReplIdentity.value = { frame_id: "frame-1", client_request_id: "e".repeat(32), accepted: true };
    expect(replInterruptible.value).toBe(false);
  });

  /**
   * The socket's replay_end calls the REPL re-check through the lane name the
   * page's install assigns, as it calls every later lane.
   */
  function installReplLanes(): void {
    const target: Record<string, unknown> = {};
    installNotebook(target);
    vi.stubGlobal("reconcilePendingRepl", target.reconcilePendingRepl);
    registerBuiltinHandlers();
  }

  const subscribed = (fid: string): void => {
    onEvent({ type: "replay_begin", root_frame_id: fid, from_seq: 0, to_seq: 0 });
    onEvent({ type: "replay_end", root_frame_id: fid, to_seq: 0 });
  };

  it("a Cell restored from its receipt that ended before the page subscribed is settled once it has (B2-1)", async () => {
    installReplLanes();
    rememberReplReceipt("frame-1", "a".repeat(32));
    let listed = true;
    api({
      receipt: () => ({
        admission_state: "accepted",
        language: "python",
        execution_id: "repl-restored",
        owner: { kind: "user_repl", id: "repl-restored" },
      }),
      "/execution-queue": () =>
        listed ? { owner: { execution_id: "repl-restored" }, queue: [] } : { owner: null, queue: [] },
    });
    await reconcileReplReceipts("frame-1");
    await vi.advanceTimersByTimeAsync(0);
    expect(pendingReplIdentity.value).toMatchObject({ execution_id: "repl-restored", confirmed: true });
    // It ends before this page's view_session reaches the daemon, so its
    // terminal event reaches nobody here; the receipt's key is already gone.
    listed = false;
    expect(keys()).toEqual([]);
    subscribed("frame-1");
    await vi.advanceTimersByTimeAsync(0);
    expect(pendingReplIdentity.value).toBeNull();
    expect(replBusy.value).toBe(false);
    expect(replInterruptible.value).toBe(false);
    expect(calls.some((c) => c.path.endsWith("/execution-log"))).toBe(true);
    expect(posts()).toEqual([]);
  });

  it("a Cell adopted after the subscription, from a queue read taken before it, is asked again (B2-1)", async () => {
    installReplLanes();
    rememberReplReceipt("frame-1", "a".repeat(32));
    let firstRead: (value: unknown) => void = () => undefined;
    let queueReads = 0;
    api({
      receipt: () => ({
        admission_state: "accepted",
        execution_id: "repl-late",
        owner: { kind: "user_repl", id: "repl-late" },
      }),
      "/execution-queue": () => {
        queueReads += 1;
        if (queueReads === 1) {
          return new Promise((resolve) => {
            firstRead = resolve;
          });
        }
        return { owner: null, queue: [] };
      },
    });
    const reopening = reconcileReplReceipts("frame-1");
    await vi.advanceTimersByTimeAsync(0);
    // The subscription is in place while that read is out; nothing is adopted yet.
    subscribed("frame-1");
    await vi.advanceTimersByTimeAsync(0);
    // The read was taken before the subscription and still lists the Cell,
    // which then ended in between: its end reached nobody.
    firstRead({ owner: { execution_id: "repl-late" }, queue: [] });
    await reopening;
    await vi.advanceTimersByTimeAsync(0);
    expect(queueReads).toBe(2);
    expect(pendingReplIdentity.value).toBeNull();
    expect(replBusy.value).toBe(false);
  });

  it("a Cell that ended while its session was off screen is settled on the way back (B2-2)", async () => {
    installReplLanes();
    let listed = true;
    api({
      "/kernel/execute": () => ({
        status: "accepted",
        admission_state: "accepted",
        execution_id: "repl-away",
        owner: { kind: "user_repl", id: "repl-away" },
      }),
      "/execution-queue": () =>
        listed ? { owner: { execution_id: "repl-away" }, queue: [] } : { owner: null, queue: [] },
    });
    expect(await executeNotebookCode("x = 1", "python")).toBe(true);
    // Another session is opened (this one is unsubscribed), and the Cell ends.
    currentId.value = "frame-2";
    listed = false;
    currentId.value = "frame-1";
    await reconcileReplReceipts("frame-1");
    subscribed("frame-1");
    await vi.advanceTimersByTimeAsync(0);
    expect(pendingReplIdentity.value).toBeNull();
    expect(replBusy.value).toBe(false);
    expect(posts()).toHaveLength(1);
  });

  it("a Cell still running when the page subscribes keeps the REPL until its end (B2-1)", async () => {
    installReplLanes();
    rememberReplReceipt("frame-1", "a".repeat(32));
    api({
      receipt: () => ({
        admission_state: "accepted",
        execution_id: "repl-still",
        owner: { kind: "user_repl", id: "repl-still" },
      }),
      "/execution-queue": () => ({ owner: { execution_id: "repl-still" }, queue: [] }),
    });
    await reconcileReplReceipts("frame-1");
    subscribed("frame-1");
    await vi.advanceTimersByTimeAsync(0);
    expect(pendingReplIdentity.value).toMatchObject({ execution_id: "repl-still", confirmed: true });
    expect(replInterruptible.value).toBe(true);
    // Its end now reaches this page.
    rememberExecutionState({
      type: "execution_state",
      frame_id: "frame-1",
      execution_id: "repl-still",
      owner: { kind: "user_repl", id: "repl-still" },
      status: "completed",
    });
    expect(pendingReplIdentity.value).toBeNull();
    // Another session's replay never re-checks this one.
    pendingReplIdentity.value = {
      frame_id: "frame-1",
      execution_id: "repl-next",
      owner: { kind: "user_repl", id: "repl-next" },
      accepted: true,
    };
    const before = calls.length;
    currentId.value = "frame-2";
    subscribed("frame-1");
    await vi.advanceTimersByTimeAsync(0);
    expect(calls.length).toBe(before);
  });

  /** Storage that refuses every write, as with a full quota or blocked site data. */
  const refuseWrites = (): void => {
    store.setItem = () => {
      throw Object.assign(new Error("The quota has been exceeded."), { name: "QuotaExceededError" });
    };
  };

  it("without writable storage a lost answer still holds the REPL for the whole grace (B2-4)", async () => {
    refuseWrites();
    api({
      "/kernel/execute": () => {
        throw new TypeError("Failed to fetch");
      },
      receipt: () => {
        throw httpError(404);
      },
    });
    expect(await executeNotebookCode("x = 1", "python")).toBe(false);
    const sent = String(posts()[0]!.body.client_request_id);
    expect(keys()).toEqual([]);
    // The three re-asks are spent at 9 s; the grace runs from the mint time.
    await vi.advanceTimersByTimeAsync(3000 * 3 + 100);
    expect(receiptReads()).toHaveLength(4);
    expect(replBusy.value).toBe(true);
    expect(pendingReplIdentity.value).toEqual({ frame_id: "frame-1", client_request_id: sent, unconfirmed: true });
    await vi.advanceTimersByTimeAsync(REPL_RECEIPT_GRACE_MS - (3000 * 3 + 100) - 200);
    expect(replBusy.value).toBe(true);
    await vi.advanceTimersByTimeAsync(400);
    expect(replBusy.value).toBe(false);
    expect(replNotice.value).toEqual({ sid: "frame-1", text: nbT("nb.receipt.pending"), receipt: sent });
    expect(posts()).toHaveLength(1);
  });

  it("without writable storage a session switch during the re-asks does not strand them (B2-4)", async () => {
    refuseWrites();
    api({
      "/kernel/execute": () => {
        throw new TypeError("Failed to fetch");
      },
      receipt: () => {
        throw httpError(404);
      },
    });
    expect(await executeNotebookCode("x = 1", "python")).toBe(false);
    const sent = String(posts()[0]!.body.client_request_id);
    // Another session within the first 3 s: the sweep comes due off screen and
    // is dropped, and that session's own notice replaces this one's.
    currentId.value = "frame-2";
    await vi.advanceTimersByTimeAsync(3100);
    expect(receiptReads()).toHaveLength(1);
    replNotice.value = { sid: "frame-2", text: "another session's notice" };
    // Back: what opening the session asks, with no stored key to find.
    currentId.value = "frame-1";
    await reconcileReplReceipts("frame-1");
    expect(receiptReads()).toHaveLength(2);
    expect(replNotice.value).toEqual({ sid: "frame-1", text: nbT("nb.receipt.pending"), receipt: sent });
    await vi.advanceTimersByTimeAsync(3000 * 3 + 100);
    expect(receiptReads()).toHaveLength(5);
    await vi.advanceTimersByTimeAsync(REPL_RECEIPT_GRACE_MS);
    expect(pendingReplIdentity.value).toBeNull();
    expect(replBusy.value).toBe(false);
    expect(replNotice.value && replNotice.value.receipt).toBe(sent);
    expect(posts()).toHaveLength(1);
  });

  it("with storage the grace follows the stored stamp; the page's own mint time only stands in for a missing one (B2-4)", async () => {
    api({
      "/kernel/execute": () => {
        throw new TypeError("Failed to fetch");
      },
      receipt: () => {
        throw httpError(404);
      },
    });
    expect(await executeNotebookCode("x = 1", "python")).toBe(false);
    const sent = String(posts()[0]!.body.client_request_id);
    // A stored stamp is what every page goes by, this one included: aged, it
    // gives no lease, and the REPL is released once the re-asks are spent.
    store.setItem(REPL_RECEIPT_PREFIX("frame-1") + sent, String(Date.now() - 2 * REPL_RECEIPT_GRACE_MS));
    await vi.advanceTimersByTimeAsync(3000 * 3 + 100);
    expect(replBusy.value).toBe(false);
    expect(keys()).toEqual([]);
    expect(replNotice.value && replNotice.value.receipt).toBe(sent);
  });

  it("a reopened page whose receipt reads pending says so and holds the REPL until it is decided (B2-5)", async () => {
    const id = "f".repeat(32);
    // Just minted, so inside the grace: the server has claimed it but not
    // admitted it (its POST waits behind a kernel Stop, say).
    rememberReplReceipt("frame-1", id);
    let answer: () => unknown = () => ({ admission_state: "pending", language: "python" });
    api({
      receipt: () => answer(),
      "/execution-queue": () => ({ owner: { execution_id: "repl-claimed" }, queue: [] }),
    });
    await reconcileReplReceipts("frame-1");
    expect(replNotice.value).toEqual({ sid: "frame-1", text: nbT("nb.receipt.pending"), receipt: id });
    expect(pendingReplIdentity.value).toEqual({ frame_id: "frame-1", client_request_id: id, unconfirmed: true });
    expect(replBusy.value).toBe(true);
    expect(replInterruptible.value).toBe(false);
    // Admitted: the next re-ask finds it running, and the REPL follows it.
    answer = () => ({
      admission_state: "accepted",
      execution_id: "repl-claimed",
      owner: { kind: "user_repl", id: "repl-claimed" },
    });
    await vi.advanceTimersByTimeAsync(3000);
    expect(pendingReplIdentity.value).toMatchObject({ client_request_id: id, execution_id: "repl-claimed", confirmed: true });
    expect(replInterruptible.value).toBe(true);
    expect(replNotice.value).toBeNull();
    expect(keys()).toEqual([]);
    expect(posts()).toEqual([]);
  });

  it("a reopened receipt that stays pending releases the REPL as the page's own would (B2-5)", async () => {
    const id = "f".repeat(32);
    rememberReplReceipt("frame-1", id);
    api({ receipt: () => ({ admission_state: "pending" }) });
    await reconcileReplReceipts("frame-1");
    expect(replBusy.value).toBe(true);
    await vi.advanceTimersByTimeAsync(3000 * 3 + 100);
    expect(receiptReads()).toHaveLength(4);
    // The re-asks are spent but the key is still inside its grace.
    expect(replBusy.value).toBe(true);
    await vi.advanceTimersByTimeAsync(REPL_RECEIPT_GRACE_MS);
    expect(replBusy.value).toBe(false);
    expect(replNotice.value).toEqual({ sid: "frame-1", text: nbT("nb.receipt.pending"), receipt: id });
    // Pending is not "never claimed": the key stays for the next open to ask.
    expect(keys()).toEqual([id]);
    expect(posts()).toEqual([]);
  });

  it("inside the grace only a 404 is asked quietly; a claim it cannot read is said, without holding the REPL (B2-5)", async () => {
    const id = "f".repeat(32);
    rememberReplReceipt("frame-1", id);
    api({
      receipt: () => {
        throw httpError(503);
      },
    });
    await reconcileReplReceipts("frame-1");
    expect(replNotice.value).toEqual({ sid: "frame-1", text: nbT("nb.receipt.pending"), receipt: id });
    expect(replBusy.value).toBe(false);
    expect(pendingReplIdentity.value).toBeNull();
  });

  it("a reopened pending receipt does not take over a REPL already waiting for another submission (B2-5)", async () => {
    const id = "f".repeat(32);
    rememberReplReceipt("frame-1", id);
    const other = { frame_id: "frame-1", client_request_id: "1".repeat(32), unconfirmed: true };
    pendingReplIdentity.value = other;
    api({ receipt: () => ({ admission_state: "pending" }) });
    await reconcileReplReceipts("frame-1");
    expect(pendingReplIdentity.value).toEqual(other);
  });

  /** A key minted long enough ago that it is past its grace. */
  const agedKey = (id: string): void => {
    store.setItem(REPL_RECEIPT_PREFIX("frame-1") + id, String(Date.now() - 10 * REPL_RECEIPT_GRACE_MS));
  };

  it("an indeterminate receipt is said once and forgotten, not asked about on every open (B2-7)", async () => {
    const id = "e".repeat(32);
    agedKey(id);
    // A previous daemon correlated the Cell and stopped before recording
    // whether it started: final on the server.
    api({ receipt: () => ({ admission_state: "indeterminate", execution_id: "repl-lost" }) });
    await reconcileReplReceipts("frame-1");
    expect(replNotice.value).toEqual({ sid: "frame-1", text: nbT("nb.receipt.indeterminate") });
    expect(keys()).toEqual([]);
    expect(replBusy.value).toBe(false);
    await vi.advanceTimersByTimeAsync(3 * REPL_RECEIPT_GRACE_MS);
    expect(receiptReads()).toHaveLength(1);
    // The next page to open the session has nothing to ask and nothing to say.
    resetReplReceipts();
    replNotice.value = null;
    await reconcileReplReceipts("frame-1");
    expect(receiptReads()).toHaveLength(1);
    expect(replNotice.value).toBeNull();
    expect(posts()).toEqual([]);
  });

  it("a just-minted key whose receipt is indeterminate is said at once, not asked quietly (B2-7)", async () => {
    const id = "e".repeat(32);
    rememberReplReceipt("frame-1", id);
    api({ receipt: () => ({ admission_state: "indeterminate" }) });
    await reconcileReplReceipts("frame-1");
    expect(replNotice.value).toEqual({ sid: "frame-1", text: nbT("nb.receipt.indeterminate") });
    expect(keys()).toEqual([]);
  });

  it("the page's own submission whose receipt is indeterminate lets the REPL go and keeps the draft (B2-7)", async () => {
    api({
      "/kernel/execute": () => {
        throw new TypeError("Failed to fetch");
      },
      receipt: () => ({ admission_state: "indeterminate", execution_id: "repl-lost" }),
    });
    // False: the caller keeps the draft, and nothing is resent.
    expect(await executeNotebookCode("x = 1", "python")).toBe(false);
    expect(replNotice.value).toEqual({ sid: "frame-1", text: nbT("nb.receipt.indeterminate") });
    expect(pendingReplIdentity.value).toBeNull();
    expect(replBusy.value).toBe(false);
    expect(keys()).toEqual([]);
    await vi.advanceTimersByTimeAsync(2 * REPL_RECEIPT_GRACE_MS);
    expect(receiptReads()).toHaveLength(1);
    expect(posts()).toHaveLength(1);
  });

  it("an indeterminate answer that lands while the session is off screen is said on the next open (B2-7)", async () => {
    const id = "e".repeat(32);
    agedKey(id);
    let held: (value: unknown) => void = () => undefined;
    let asks = 0;
    api({
      receipt: () => {
        asks += 1;
        if (asks === 1) {
          return new Promise((resolve) => {
            held = resolve;
          });
        }
        return { admission_state: "indeterminate" };
      },
    });
    const reopening = reconcileReplReceipts("frame-1");
    await vi.advanceTimersByTimeAsync(0);
    currentId.value = "frame-2";
    held({ admission_state: "indeterminate" });
    await reopening;
    // Nobody was told, so it is not forgotten yet.
    expect(keys()).toEqual([id]);
    expect(replNotice.value).toBeNull();
    currentId.value = "frame-1";
    await reconcileReplReceipts("frame-1");
    expect(replNotice.value).toEqual({ sid: "frame-1", text: nbT("nb.receipt.indeterminate") });
    expect(keys()).toEqual([]);
  });

  it("a receipt answer the page cannot read stays pending confirmation (B2-7)", async () => {
    const id = "e".repeat(32);
    agedKey(id);
    // A 200 whose body is not the receipt (a proxy's page): nothing final.
    api({ receipt: () => null });
    await reconcileReplReceipts("frame-1");
    expect(replNotice.value).toEqual({ sid: "frame-1", text: nbT("nb.receipt.pending"), receipt: id });
    expect(keys()).toEqual([id]);
  });

  /**
   * The POST's answer and the first receipt read are lost; later reads say
   * what `later` returns. The Cell is running when it is found accepted.
   */
  function lostThenLater(later: () => unknown): void {
    let reads = 0;
    api({
      "/kernel/execute": () => {
        throw new TypeError("Failed to fetch");
      },
      receipt: () => {
        reads += 1;
        if (reads === 1) throw new TypeError("Failed to fetch");
        return later();
      },
      "/execution-queue": () => ({ owner: { execution_id: "repl-late" }, queue: [] }),
    });
  }
  const acceptedLate = (): unknown => ({
    admission_state: "accepted",
    execution_id: "repl-late",
    owner: { kind: "user_repl", id: "repl-late" },
  });

  it("a Cell found accepted on a later re-ask tells its caller, once, to let go of the code (B2-6)", async () => {
    lostThenLater(acceptedLate);
    const released = vi.fn();
    expect(await executeNotebookCode("x = 1", "python", released)).toBe(false);
    expect(released).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(3000);
    expect(pendingReplIdentity.value).toMatchObject({ execution_id: "repl-late", confirmed: true });
    expect(released).toHaveBeenCalledTimes(1);
    await vi.advanceTimersByTimeAsync(3 * REPL_RECEIPT_GRACE_MS);
    expect(released).toHaveBeenCalledTimes(1);
    expect(posts()).toHaveLength(1);
  });

  it("an accepted first receipt answer lets go of the code once, not twice (B2-8)", async () => {
    api({
      "/kernel/execute": () => {
        throw httpError(502);
      },
      receipt: () => acceptedLate(),
      "/execution-queue": () => ({ owner: { execution_id: "repl-late" }, queue: [] }),
    });
    const released = vi.fn();
    expect(await executeNotebookCode("x = 1", "python", released)).toBe(true);
    expect(released).toHaveBeenCalledTimes(1);
    // Decided: nothing asks about it again, and nothing lets go a second time.
    await vi.advanceTimersByTimeAsync(3 * REPL_RECEIPT_GRACE_MS);
    await reconcileReplReceipts("frame-1");
    expect(released).toHaveBeenCalledTimes(1);
    expect(receiptReads()).toHaveLength(1);
    expect(posts()).toHaveLength(1);
  });

  it("a later refusal or indeterminate answer releases nothing (B2-6)", async () => {
    for (const later of [
      () => ({ admission_state: "refused", refusal: { code: "queue_full", status: 429 } }),
      () => ({ admission_state: "indeterminate" }),
    ]) {
      lostThenLater(later);
      const released = vi.fn();
      expect(await executeNotebookCode("x = 1", "python", released)).toBe(false);
      await vi.advanceTimersByTimeAsync(3000);
      expect(pendingReplIdentity.value).toBeNull();
      expect(released).not.toHaveBeenCalled();
    }
  });

  it("Check again, and a reopen of the session, that find it accepted let go of the code too (B2-6)", async () => {
    // Check again.
    lostThenLater(acceptedLate);
    const byCheck = vi.fn();
    expect(await executeNotebookCode("x = 1", "python", byCheck)).toBe(false);
    const first = String(posts()[0]!.body.client_request_id);
    recheckReplReceipt("frame-1", first);
    await vi.advanceTimersByTimeAsync(0);
    expect(byCheck).toHaveBeenCalledTimes(1);
    // A reopen: the session is left before the re-ask comes due, and opened again.
    resetReplReceipts();
    pendingReplIdentity.value = null;
    calls = [];
    lostThenLater(acceptedLate);
    const byReopen = vi.fn();
    expect(await executeNotebookCode("y = 2", "python", byReopen)).toBe(false);
    currentId.value = "frame-2";
    await vi.advanceTimersByTimeAsync(3100);
    expect(byReopen).not.toHaveBeenCalled();
    currentId.value = "frame-1";
    await reconcileReplReceipts("frame-1");
    expect(byReopen).toHaveBeenCalledTimes(1);
  });

  /**
   * The POST's answer is lost and the first receipt read stays out until the
   * test loses or answers it; every read that answers finds the Cell
   * accepted and running.
   */
  function lostWithFirstReadOut(): { loseFirstRead: () => void; answerFirstRead: () => void } {
    let reads = 0;
    let lose: () => void = () => undefined;
    let answer: () => void = () => undefined;
    api({
      "/kernel/execute": () => {
        throw new TypeError("Failed to fetch");
      },
      receipt: () => {
        reads += 1;
        if (reads > 1) return acceptedLate();
        return new Promise((resolve, reject) => {
          lose = () => reject(new TypeError("Failed to fetch"));
          answer = () => resolve(acceptedLate());
        });
      },
      "/execution-queue": () => ({ owner: { execution_id: "repl-late" }, queue: [] }),
    });
    return { loseFirstRead: () => lose(), answerFirstRead: () => answer() };
  }

  const askedWhileFirstReadOut: Array<[string, (id: string) => Promise<unknown>]> = [
    [
      "Check again",
      (id) => {
        recheckReplReceipt("frame-1", id);
        return vi.advanceTimersByTimeAsync(0);
      },
    ],
    [
      "a reopen of the session",
      async () => {
        currentId.value = "frame-2";
        await vi.advanceTimersByTimeAsync(3100);
        currentId.value = "frame-1";
        await reconcileReplReceipts("frame-1");
      },
    ],
  ];
  for (const [how, ask] of askedWhileFirstReadOut) {
    it(`${how} that finds it accepted while the first read is still out lets go of the code, once (B2-8)`, async () => {
      const first = lostWithFirstReadOut();
      const released = vi.fn();
      const run = executeNotebookCode("x = 1", "python", released);
      await vi.advanceTimersByTimeAsync(0);
      const id = String(posts()[0]!.body.client_request_id);
      // The notice and its Check again are up before the first read answers.
      expect(replNotice.value).toEqual({ sid: "frame-1", text: nbT("nb.receipt.pending"), receipt: id });
      expect(receiptReads()).toHaveLength(1);
      await ask(id);
      expect(receiptReads()).toHaveLength(2);
      expect(pendingReplIdentity.value).toMatchObject({ execution_id: "repl-late", confirmed: true });
      expect(released).toHaveBeenCalledTimes(1);
      // Then the first read is lost after all: it was superseded and changes nothing.
      first.loseFirstRead();
      expect(await run).toBe(false);
      await vi.advanceTimersByTimeAsync(3 * REPL_RECEIPT_GRACE_MS);
      expect(released).toHaveBeenCalledTimes(1);
      expect(pendingReplIdentity.value).toMatchObject({ execution_id: "repl-late", confirmed: true });
      expect(posts()).toHaveLength(1);
    });
  }

  it("a first read that answers accepted after Check again decided the receipt hands its caller nothing more (B2-8)", async () => {
    const first = lostWithFirstReadOut();
    const released = vi.fn();
    const run = executeNotebookCode("x = 1", "python", released);
    await vi.advanceTimersByTimeAsync(0);
    recheckReplReceipt("frame-1", String(posts()[0]!.body.client_request_id));
    await vi.advanceTimersByTimeAsync(0);
    expect(released).toHaveBeenCalledTimes(1);
    // A true now would have the caller clear its input again, at a moment the
    // user may already be writing the next Cell there.
    first.answerFirstRead();
    expect(await run).toBe(false);
    expect(released).toHaveBeenCalledTimes(1);
    expect(pendingReplIdentity.value).toMatchObject({ execution_id: "repl-late", confirmed: true });
    expect(receiptReads()).toHaveLength(2);
  });

  it("another key's re-ask sweep that finds it accepted while the first read is still out lets go of the code, once (B2-8)", async () => {
    // Another tab's key, just minted and not yet claimed: re-asked quietly
    // every 3 s, without holding the REPL.
    const other = "e".repeat(32);
    rememberReplReceipt("frame-1", other);
    let reads = 0;
    let loseFirstRead: () => void = () => undefined;
    api({
      "/kernel/execute": () => {
        throw new TypeError("Failed to fetch");
      },
      receipt: (call) => {
        if (call.path.endsWith(other)) throw httpError(404);
        reads += 1;
        if (reads > 1) return acceptedLate();
        return new Promise((_resolve, reject) => {
          loseFirstRead = () => reject(new TypeError("Failed to fetch"));
        });
      },
      "/execution-queue": () => ({ owner: { execution_id: "repl-late" }, queue: [] }),
    });
    await reconcileReplReceipts("frame-1");
    expect(replBusy.value).toBe(false);
    const released = vi.fn();
    const run = executeNotebookCode("x = 1", "python", released);
    await vi.advanceTimersByTimeAsync(0);
    expect(reads).toBe(1);
    // The other key's sweep comes due and asks every key of the session it
    // watches, this one too, while its own first read is still out.
    await vi.advanceTimersByTimeAsync(3000);
    expect(reads).toBe(2);
    expect(pendingReplIdentity.value).toMatchObject({ execution_id: "repl-late", confirmed: true });
    expect(released).toHaveBeenCalledTimes(1);
    loseFirstRead();
    expect(await run).toBe(false);
    expect(released).toHaveBeenCalledTimes(1);
    expect(posts()).toHaveLength(1);
  });
});
