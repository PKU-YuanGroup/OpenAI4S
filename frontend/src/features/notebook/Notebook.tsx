/**
 * Notebook dock: kernel chips / REPL header rendered apart from the cell list.
 * CellList is keyed by producing_cell_id; live chunks append a text node;
 * completed cells are memoized. Replaces app.js:10333-10630 `innerHTML=""` rebuild.
 */

import { render } from "preact";
import type { ComponentChildren } from "preact";
import { memo } from "preact/compat";
import { useLayoutEffect, useRef, useState } from "preact/hooks";
import { isReady } from "../../compat/stub";
import { t } from "../../i18n/runtime";
import {
  _kc,
  _replDrafts,
  _replLanguage,
  execSources,
  kernelFilter,
} from "../../stores/notebook";
import { currentId } from "../../stores/session";
import { running } from "../../stores/stream";
import { executionQueue } from "../../stores/timeline";
import { activeTab, dock } from "../../stores/ui";
import { publicText } from "../scrub/scrub";
import { cellOwnTitle } from "../timeline/model";
import { cellOutput, markNotebookSeen, nbCellKey, nbFindCell, notebookViewEntries, paintStreamedText, unseenNotebookCells } from "./cells";
import {
  notebookArtifactState,
  el,
  highlightCellSource,
  highlightTraceback,
  looksBinary,
  notebookExportLink,
  notebookLanguages,
  renderTableInto,
  stripAnsi,
} from "./chrome";
import {
  canForkFromCell,
  canPromote,
  canRerun,
  copyNotebookCell,
  currentKernelEnvs,
  editAsNewCell,
  currentKernelStatus,
  envChoice,
  executeNotebookCode,
  forkBusy,
  forkNotebookCell,
  identityForOwner,
  interruptRepl,
  kernelAction,
  kernelCtl,
  kernelIdFromEnv,
  kernelLabel,
  nbSwitchEnv,
  promoteNotebookCell,
  recheckReplReceipt,
  replBusy,
  replEnabled,
  replHistory,
  replInterruptible,
  replLoad,
  replNotice,
  runtimeBadge,
  runtimeStatusText,
  shortRuntime,
  shownKernelSlot,
  syncKernel,
} from "./kernel";
import {
  bindNotebookScroll,
  followLiveOutput,
  followingRun,
  onNotebookScroll,
  measureNotebookFollow,
  nbRender,
  scrollNotebookToEnd,
  setNotebookRenderImpl,
  takeJumpToLatest,
} from "./scroll";
import { bytes, exactSnapshotGone } from "../artifacts/api";
import { countText, filesT } from "../artifacts/copy";
import { FOLD_FIRST, citedArtifactIds, foldItems } from "../artifacts/fold";
import { applyArtifactDeepLink } from "../artifacts/ui";
import { openCustomize } from "../customize";
import { iconSvg } from "../icons/paths";
import type { KernelEnvRow, KernelStatus, NotebookCell, NotebookOutputArtifact, ScrollBox } from "./types";
import { nbLabelT, nbT } from "./copy";
import { ReplHistory, caretOnFirstLine, caretOnLastLine, indent, type EditorState } from "./editor";
import { envLanguage, envSelectable, envSourceLabel } from "./envmenu";
import { managedRProvides } from "./managedR";
import { computeT } from "../compute/copy";
import { formatBytes } from "../compute/monitor";
import {
  manualCellsBusy,
  manualCellsSwitch,
  requestManualCellsSwitch,
  showManualCellsSetting,
  turnOnManualCells,
} from "./manual-cells";
import "./notebook.css";

function notebookCellState(cell: NotebookCell): {
  key: string;
  cls: string;
  reasons?: unknown[];
} {
  if (cell.draft) return { key: "drafting", cls: "drafting" };
  if (String(cell.replay_policy || "").toLowerCase() === "never") {
    return { key: "nonReplayable", cls: "non-replayable" };
  }
  if (cell._historicalRevision) return { key: "historical", cls: "historical" };
  if (cell.stale === true) {
    return {
      key: "stale",
      cls: "stale",
      reasons: Array.isArray(cell.stale_reasons) ? cell.stale_reasons : [],
    };
  }
  return { key: "current", cls: "current" };
}

/** "python [3]" for a cell the Notebook shows, by its producing id. */
function cellRef(id: string): string {
  const cell = nbFindCell(id);
  if (!cell || cell.cell_index == null) return nbT("nb.stale.laterCell");
  return kernelLabel(cell.language || cell.kernel_id || "python") + " [" + cell.cell_index + "]";
}

const SUPERSEDED = /^(?:depends on (\S+)(?: \(S\d+\))?: )?variable '([^']+)' was superseded by (\S+)(?: \(S\d+\))?$/;
const UNCERTAIN = /^(\S+)(?: \(S\d+\))? may have mutated unknown namespace state$/;

/**
 * SCI-23: why a cell is stale, in words and with the cell numbers the
 * Notebook shows. The reason was only in a tooltip, as "variable '_seq' was
 * superseded by c-4653d2c179b5 (S3)" -- an internal id, not "python [3]".
 */
export function staleReasonWords(reason: unknown): string {
  const text = publicText(reason, 400);
  const superseded = SUPERSEDED.exec(text);
  if (superseded) {
    const [, via, variable, by] = superseded;
    const sentence = nbT("nb.stale.superseded", cellRef(by!), variable);
    return via ? nbT("nb.stale.via", cellRef(via), sentence) : sentence;
  }
  const uncertain = UNCERTAIN.exec(text);
  if (uncertain) return nbT("nb.stale.uncertain", cellRef(uncertain[1]!));
  return nbT("nb.stale.other");
}

/**
 * M-54: almost every cell wore a "Current" badge, which said nothing. A cell
 * whose results still hold shows no state; the others say what they are.
 */
function CellStateBadge({ state }: { state: ReturnType<typeof notebookCellState> }) {
  if (state.key === "current") return null;
  const reasons = (state.reasons || []).map(staleReasonWords);
  return (
    <>
      <span class={"nbc-state " + state.cls} title={reasons.join("\n")}>
        {nbLabelT("nb.cell." + state.key)}
      </span>
      {reasons.length ? <span class="nbc-state-reason">{reasons[0]}</span> : null}
    </>
  );
}

/**
 * The notice an output judged binary shows instead (send/step.ts `binElide`).
 * It used to be an empty `<div class="bin-elide">`, so the whole output --
 * and the ordinary log lines before the binary part -- vanished without a word.
 */
function BinaryElided({ length }: { length: number }) {
  return (
    <div class="bin-elide">
      <span class="ic" dangerouslySetInnerHTML={{ __html: iconSvg("file", 13) }} />
      <span>{t("output.binaryElided", bytes(length))}</span>
    </div>
  );
}

/** Past either bound an output that is already complete starts collapsed. */
const LONG_OUTPUT_LINES = 60;
const LONG_OUTPUT_CHARS = 6000;

/** Lines in an output, counted only as far as the bound needs. */
function outputLines(text: string, stopAt = Infinity): number {
  let lines = 1;
  for (let at = text.indexOf("\n"); at >= 0 && at < text.length - 1; at = text.indexOf("\n", at + 1)) {
    lines += 1;
    if (lines > stopAt) break;
  }
  return lines;
}

export function outputIsLong(text: string): boolean {
  return text.length > LONG_OUTPUT_CHARS || outputLines(text, LONG_OUTPUT_LINES) > LONG_OUTPUT_LINES;
}

/** The disclosure's label: which stream it is, and how much a collapsed one holds. */
export function outputLabel(text: string, isError: boolean, live: boolean): string {
  const name = nbT(isError ? "nb.output.stderr" : "nb.output.stdout");
  return !live && outputIsLong(text) ? nbT("nb.output.long", name, outputLines(text)) : name;
}

/**
 * One output block for a running and a finished cell. It used to be two
 * components, and the switch at completion remounted the block, so an output
 * the reader had opened snapped shut. A running cell appends its chunks; a
 * finished one shows its final record exactly.
 *
 * Open when it first appears -- a running cell's progress is visible as it
 * prints -- except a long output that is already complete. After that the
 * reader's choice stands: `open` is set once, never passed as a prop, so a
 * re-render cannot snap it back.
 */
export function CellOutput({ text, isError, live }: { text: string; isError: boolean; live: boolean }) {
  const preRef = useRef<HTMLPreElement>(null);
  const boxRef = useRef<HTMLDetailsElement>(null);
  const seen = useRef(0);
  const opened = useRef(false);
  useLayoutEffect(() => {
    seen.current = paintStreamedText(preRef.current, seen.current, text, !live);
    const box = boxRef.current;
    if (box && !opened.current) {
      opened.current = true;
      box.open = live || !outputIsLong(text);
    }
  }, [text, live]);
  if (!text) return null;
  if (looksBinary(text)) return <BinaryElided length={text.length} />;
  return (
    <details ref={boxRef} class={"nbc-disclosure" + (isError ? " error" : "")}>
      <summary>{outputLabel(text, isError, live)}</summary>
      <pre ref={preRef} class={isError ? "nbc-err" : "nbc-out"} />
    </details>
  );
}

/** A running cell reads its output signal; a finished one its record. */
function CellStream({ cell, stream, live }: { cell: NotebookCell; stream: "stdout" | "stderr"; live: boolean }) {
  const text = live ? cellOutput(nbCellKey(cell))[stream].value : String(cell[stream] || "");
  return <CellOutput text={text} isError={stream === "stderr"} live={live} />;
}

/** A cell's status word in the UI language ("ok" / "running" read as English in Chinese). */
function cellStatusLabel(status: string): string {
  const key = "nb.cell.status." + status;
  const label = nbT(key);
  return label === key ? status : label;
}

function CodeBlock(opts: {
  cacheKey: string;
  source: string;
  lang: string;
  langLabel: string;
  status: string;
  env?: string;
}) {
  const html = highlightCellSource(opts.cacheKey, opts.source || "", opts.lang);
  return (
    <div class="os-code">
      <div class="oc-head">
        <span class="oc-lang">
          <span>{opts.langLabel}</span>
        </span>
        <div class="oc-right">
          {opts.status ? <span class={"nbc-status " + opts.status}>{cellStatusLabel(opts.status)}</span> : null}
          {opts.env ? (
            <span class="oc-env">
              <span class="oc-env-k">env</span>
              <span class="oc-env-v">{opts.env}</span>
            </span>
          ) : null}
        </div>
      </div>
      <pre class="oc-src">
        <code dangerouslySetInnerHTML={{ __html: html }} />
      </pre>
    </div>
  );
}

const KERNEL_EXITED = "the kernel process exited before this cell finished (";

/**
 * The reader-language explanation of a cell whose kernel process died. The
 * server's sentence (cell_run `KERNEL_EXITED_MESSAGE`) is English and stays in
 * the record; this says the same thing, with the exit status read from it.
 */
export function kernelExitText(error: string): string | null {
  const at = String(error || "").indexOf(KERNEL_EXITED);
  if (at < 0) return null;
  const detail = String(error).slice(at + KERNEL_EXITED.length);
  let m: RegExpExecArray | null;
  let what: string;
  if ((m = /^exit code (-?\d+): killed with SIGKILL/.exec(detail))) what = nbT("nb.crash.oom", m[1]);
  else if ((m = /^killed by signal (\d+)(?: \((\w+)\))?/.exec(detail)))
    what = nbT("nb.crash.signal", m[2] ? `${m[1]} (${m[2]})` : m[1]);
  else if ((m = /^exit code (-?\d+)/.exec(detail))) what = nbT("nb.crash.exitCode", m[1]);
  else what = nbT("nb.crash.unknown");
  return nbT("nb.crash.notice", what);
}

function KernelExitNotice({ error }: { error: string }) {
  const text = kernelExitText(error);
  return text ? (
    <div class="nbc-kernel-exit" role="alert">
      {text}
    </div>
  ) : null;
}

const MISSING_MODULE = /No module named '([A-Za-z_][\w.]*)'/;
const MISSING_R_PACKAGE = /there is no package called [‘'`"]([A-Za-z][\w.]*)[’'`"]/;
/** Import names whose package is called something else (server/completions.py keeps the same table). */
const PACKAGE_OF_MODULE: Record<string, string> = {
  Bio: "biopython",
  sklearn: "scikit-learn",
  skimage: "scikit-image",
  PIL: "pillow",
  cv2: "opencv-python",
  yaml: "pyyaml",
  bs4: "beautifulsoup4",
  dateutil: "python-dateutil",
  Crypto: "pycryptodome",
  docx: "python-docx",
  pptx: "python-pptx",
};

/**
 * SCI-32: a cell that failed on a package it does not have, and the package
 * to install ("Bio" is "biopython"). Null for any other failure.
 */
export function missingPackage(error: string): { language: "python" | "r"; module: string; pkg: string } | null {
  const text = stripAnsi(String(error || ""));
  const python = MISSING_MODULE.exec(text);
  if (python) {
    const module = (python[1] || "").split(".")[0] || "";
    return { language: "python", module, pkg: PACKAGE_OF_MODULE[module] || module };
  }
  const r = MISSING_R_PACKAGE.exec(text);
  return r ? { language: "r", module: r[1] || "", pkg: r[1] || "" } : null;
}

/**
 * The next step under that failure: where to install a Python package; for R
 * (G-25), the Settings action that builds the managed R environment.
 */
function MissingPackageHint({ error }: { error: string }) {
  const miss = missingPackage(error);
  if (!miss) return null;
  if (miss.language === "r") {
    // G-20: say whether the managed R environment would have it.
    if (!managedRProvides(miss.pkg)) {
      return <div class="nbc-missing">{nbT("nb.missing.rOther", miss.pkg)}</div>;
    }
    return (
      <div class="nbc-missing">
        {nbT("nb.missing.r", miss.pkg)}{" "}
        <button type="button" class="nbc-action" onClick={() => void openCustomize("compute")}>
          {nbT("nb.missing.open")}
        </button>
      </div>
    );
  }
  return (
    <div class="nbc-missing">
      {miss.pkg !== miss.module ? nbT("nb.missing.renamed", miss.module, miss.pkg) : nbT("nb.missing.plain", miss.pkg)}{" "}
      {nbT("nb.missing.python")}{" "}
      <button type="button" class="nbc-action" onClick={() => void openCustomize("compute")}>
        {nbT("nb.missing.open")}
      </button>
    </div>
  );
}

function ErrorBlock({ raw }: { raw: string }) {
  const txt = stripAnsi(raw).replace(/\s+$/, "");
  const nonEmpty = txt.split("\n").filter((l) => l.trim());
  const summary = nonEmpty.length
    ? (nonEmpty[nonEmpty.length - 1] as string).trim()
    : t("nb.error.default");
  const m = summary.match(
    /^([A-Za-z_][\w.]*(?:Error|Exception|Warning|Interrupt|Exit|Fault))\b:?\s*([\s\S]*)$/,
  );
  return (
    <div class="nbc-error open">
      <div class={"nbc-error-head" + (nonEmpty.length > 1 ? " clickable" : "")}>
        {m ? (
          <>
            <span class="nbc-err-type">{m[1]}</span>
            {m[2] ? <span class="nbc-err-text">{m[2]}</span> : null}
          </>
        ) : (
          <span class="nbc-err-text">{summary}</span>
        )}
      </div>
      {nonEmpty.length > 1 ? (
        <pre class="nbc-error-tb" dangerouslySetInnerHTML={{ __html: highlightTraceback(txt) }} />
      ) : null}
    </div>
  );
}

function OutputLinks({ artifact }: { artifact: NotebookOutputArtifact }) {
  return <div class="nbc-actions">
    <a href={artifact.url} download={artifact.filename}>{filesT("nb.artifact.download")}</a>
    <button class="nbc-action" onClick={() => void applyArtifactDeepLink({ artifactId: artifact.artifact_id, versionId: artifact.version_id })}>
      {filesT("nb.artifact.open")}
    </button>
    <button class="nbc-action" onClick={() => void applyArtifactDeepLink({ artifactId: artifact.artifact_id, versionId: null })}>
      {filesT("nb.artifact.latest")}
    </button>
  </div>;
}

function ConfirmedFigure({ artifact }: { artifact: NotebookOutputArtifact }) {
  const [failed, setFailed] = useState<"" | "read" | "snapshot">("");
  const [attempt, setAttempt] = useState(0);
  const onError = () => {
    setFailed("read");
    // An image cannot say why it failed. A version whose snapshot is gone
    // (P1-2) says so once asked, and no retry can bring it back.
    void exactSnapshotGone(artifact.url).then((gone) => { if (gone) setFailed("snapshot"); });
  };
  return <figure>
    {failed ? <div class="nbc-artifact-error" role="status">
      {filesT(failed === "snapshot" ? "nb.artifact.snapshotUnavailable" : "nb.artifact.failed")}
      {failed === "snapshot" ? null : <button class="nbc-action" onClick={() => { setFailed(""); setAttempt(attempt + 1); }}>{filesT("nb.artifact.retry")}</button>}
    </div> : <img key={attempt} class="nbc-fig" src={artifact.url} alt={artifact.filename} onError={onError} />}
    <OutputLinks artifact={artifact} />
  </figure>;
}

function CellFigures({ cell, names }: { cell: NotebookCell; names: string[] }) {
  return <>{names.map((filename) => {
    const result = notebookArtifactState(cell, filename);
    return result.artifact
      ? <ConfirmedFigure key={filename + ":" + result.artifact.version_id} artifact={result.artifact} />
      : <div key={filename} class="nbc-artifact-status" role="status">{filename + " · " + filesT("nb.artifact." + result.state)}</div>;
  })}</>;
}

/**
 * NB-3: one chip per file. A cell that redraws `volcano.png` reads the old
 * file and writes the new one, and the two lists painted "volcano.png
 * volcano.png" side by side; a name listed twice in one list did the same.
 * A file both read and written is shown once, as written, and says so.
 */
export function cellIoFiles(cell: NotebookCell): { written: string[]; read: string[]; readAndWritten: Set<string> } {
  const written = [...new Set((cell.files_written || []).filter(Boolean))];
  const writtenSet = new Set(written);
  const readAll = [...new Set((cell.files_read || []).filter(Boolean))];
  return {
    written,
    read: readAll.filter((f) => !writtenSet.has(f)),
    readAndWritten: new Set(readAll.filter((f) => writtenSet.has(f))),
  };
}

export function CellIo({ cell }: { cell: NotebookCell }) {
  // R1-UIB-13: a Cell that wrote 1000 files listed 1000 chips. The first
  // FOLD_FIRST show, and every file an answer cited; "+N more" shows the rest.
  const [unfolded, setUnfolded] = useState(false);
  const { written, read, readAndWritten } = cellIoFiles(cell);
  if (!written.length && !read.length) return null;
  const cited = citedArtifactIds();
  const chips = [...written.map((f) => ({ f, w: true })), ...read.map((f) => ({ f, w: false }))];
  const { shown, hidden } = unfolded
    ? { shown: chips, hidden: 0 }
    : foldItems(chips, FOLD_FIRST, (chip) => chip.w && cited.has(notebookArtifactState(cell, chip.f).artifact?.artifact_id || ""));
  return (
    <div class="nbc-io">
      {shown.map(({ f, w }) => {
        if (!w) return <span key={"r:" + f} class="io-r">
          <span>{f}</span>
        </span>;
        const result = notebookArtifactState(cell, f);
        return <span key={"w:" + f} class="io-w" title={readAndWritten.has(f) ? nbT("nb.io.readAndWritten") : undefined}>
          {result.artifact ? <a href={result.artifact.url} download={f}>{f}</a> : <span>{f + " · " + filesT("nb.artifact." + result.state)}</span>}
        </span>;
      })}
      {hidden ? <button type="button" class="nbc-io-more" onClick={() => setUnfolded(true)}>{t("gen.more", countText(hidden))}</button> : null}
    </div>
  );
}

/**
 * G-72: what the kernel had used by the end of this Cell. `peak_rss_kb` is
 * the process's high-water mark (VmHWM / ru_maxrss), recorded per Cell and
 * shown nowhere; it is labelled as the kernel's, not the Cell's own share.
 */
export function CellUsage({ cell }: { cell: NotebookCell }) {
  const peak = typeof cell.peak_rss_kb === "number" && cell.peak_rss_kb > 0 ? cell.peak_rss_kb : null;
  const cpu = typeof cell.cpu_seconds === "number" && cell.cpu_seconds >= 0 ? cell.cpu_seconds : null;
  if (peak == null && cpu == null) return null;
  return (
    <div class="nbc-usage" title={computeT("compute.cellUsageTitle")}>
      {peak != null ? <span>{computeT("compute.cellUsage", formatBytes(peak * 1024))}</span> : null}
      {cpu != null ? <span>{computeT("compute.cellCpu", cpu.toFixed(cpu < 10 ? 2 : 1))}</span> : null}
    </div>
  );
}

/**
 * SCI-23: why Rerun / Edit as new cell are grey. "This operation is not
 * exposed by the current server" read as a missing feature; it is the manual
 * cells switch, or another manual cell still running.
 */
function unavailableReason(cell: NotebookCell): string {
  if (!canRerun.value) return nbT("nb.action.needsManual");
  if (replBusy.value) return nbT("nb.action.replBusy");
  return cell.live || !String(cell.source || "").trim() ? t("nb.action.unavailable") : "";
}

export function CellActions({ cell }: { cell: NotebookCell }) {
  const appendable =
    canRerun.value && !replBusy.value && !cell.live && !!String(cell.source || "").trim();
  // Loading code into the input runs nothing, so it does not wait for the REPL.
  const editable = canRerun.value && !cell.live && !!String(cell.source || "").trim();
  const canFork =
    !cell.live && canForkFromCell.value && !!publicText(cell.fork_checkpoint_id, 96);
  return (
    <div class="nbc-actions">
      <button class="nbc-action" onClick={() => void copyNotebookCell(cell.source || "")}>
        {t("nb.action.copy")}
      </button>
      <button
        class="nbc-action"
        disabled={!appendable}
        title={appendable ? t("nb.action.rerun") : unavailableReason(cell)}
        onClick={() => {
          if (appendable) void executeNotebookCode(cell.source || "", cell.language || "python");
        }}
      >
        {t("nb.action.rerun")}
      </button>
      <button
        class="nbc-action"
        data-action="edit-as-new-cell"
        disabled={!editable}
        title={editable ? nbT("nb.action.editTitle") : unavailableReason(cell)}
        onClick={() => {
          if (editable) editAsNewCell(cell);
        }}
      >
        {nbT("nb.action.edit")}
      </button>
      {canFork ? (
        <button class="nbc-action" disabled={forkBusy.value} onClick={() => void forkNotebookCell(cell)}>
          {nbLabelT("nb.action.fork")}
        </button>
      ) : null}
      <button
        class="nbc-action"
        disabled={!canPromote.value}
        onClick={() => void promoteNotebookCell(cell)}
      >
        {nbLabelT("nb.action.promote")}
      </button>
    </div>
  );
}

function CellShell({
  cell,
  children,
}: {
  cell: NotebookCell;
  children: ComponentChildren;
}) {
  const k = cell.kernel_id || "python";
  const cellState = notebookCellState(cell);
  return (
    <div
      class={"notebook-cell" + (cell.live ? " live" : "") + (cell.draft ? " draft" : "")}
      data-cell={cell.cell_index != null ? String(cell.cell_index) : ""}
      data-kernel={k}
      data-producing-cell={cell.producing_cell_id || ""}
    >
      {(cell._revisions || []).length ? (
        <details class="nbc-revisions">
          <summary>
            {t("nb.revisions.summary", (cell._revisions || []).length + 1, (cell._revisions || []).length)}
          </summary>
          <div class="nbc-revision-list">
            {(cell._revisions || []).map((rev) => (
              <MemoCellView
                key={nbCellKey(rev)}
                cell={{ ...rev, _revisions: [], _historicalRevision: true }}
              />
            ))}
          </div>
        </details>
      ) : null}
      <div class="nbc-cell-meta">
        <CellStateBadge state={cellState} />
        {/* NB-9: one number per cell. The state revision equals the cell number
            except on a branch or a replay; only then is it a second, labelled fact. */}
        {cell.state_revision != null && cell.state_revision !== cell.cell_index ? (
          <span class="nbc-revision" title={nbT("nb.cell.stateRevisionTip")}>
            {nbT("nb.cell.stateRevision", cell.state_revision)}
          </span>
        ) : null}
      </div>
      {children}
    </div>
  );
}

/** Source and status: a running cell's signals, a finished cell's record. */
function CellCode({ cell, live }: { cell: NotebookCell; live: boolean }) {
  const rec = live ? cellOutput(nbCellKey(cell)) : null;
  const k = cell.kernel_id || "python";
  const idx = cell.cell_index != null ? cell.cell_index : "…";
  return (
    <CodeBlock
      cacheKey={nbCellKey(cell)}
      source={rec ? rec.source.value : cell.source || ""}
      lang={cell.language || k}
      langLabel={kernelLabel(cell.language || k) + " [" + idx + "]"}
      status={rec ? rec.status.value || "running" : cell.status || "ok"}
      env={cell.environment || cell.env}
    />
  );
}

/**
 * NB-1: a cell whose code only runs a workspace script (`exec(open("x.py")
 * .read())`, `%run`, R `source`) shows that script under it, as it was when
 * the cell ran -- the cell's own source says nothing about what ran, and the
 * file may since have been rewritten or deleted.
 */
export function InlinedScript({ cell }: { cell: NotebookCell }) {
  const script = cell.inlined_script;
  if (!script || typeof script.path !== "string" || typeof script.content !== "string") return null;
  const lang = cell.language || cell.kernel_id || "python";
  const html = highlightCellSource("script:" + nbCellKey(cell), script.content, lang);
  return (
    <details class="nbc-script" data-script-path={script.path}>
      <summary>{nbT("nb.script.summary", script.path)}</summary>
      <div class="nbc-script-note">
        {script.truncated
          ? nbT("nb.script.truncated", script.path, bytes(script.size_bytes))
          : nbT("nb.script.note", script.path)}
      </div>
      <pre class="oc-src nbc-script-src">
        <code dangerouslySetInnerHTML={{ __html: html }} />
      </pre>
    </details>
  );
}

function CellFiguresSlot({ cell, live }: { cell: NotebookCell; live: boolean }) {
  const names = live ? cellOutput(nbCellKey(cell)).figures.value : cell.figures || [];
  return <CellFigures cell={cell} names={names} />;
}

const INLINE_IMAGE = /\.(png|jpe?g|gif|webp)$/i;
const MAX_INLINE_IMAGES = 8;

/**
 * Image files the cell wrote itself -- `plt.savefig("x.png")`, an R plot --
 * shown like the figures the kernel captured. Only those appeared inline; a
 * saved image was a file-name chip to click through.
 */
export function writtenImages(cell: NotebookCell): string[] {
  const captured = new Set(cell.figures || []);
  return [...new Set(cell.files_written || [])]
    .filter((name) => INLINE_IMAGE.test(name) && !captured.has(name))
    .slice(0, MAX_INLINE_IMAGES);
}

/**
 * One component for a cell from its first chunk to its final record. A live
 * cell and a finished one used to be different components under the same
 * key, so completion unmounted the card: open outputs and revisions
 * collapsed and the page jumped.
 */
function CellView({ cell }: { cell: NotebookCell }) {
  const live = !!(cell.live || cell.draft);
  const csvs = live ? [] : (cell.files_written || []).filter((f) => /\.(csv|tsv)$/i.test(f)).slice(0, 4);
  const images = live ? [] : writtenImages(cell);
  return (
    <CellShell cell={cell}>
      <CellCode cell={cell} live={live} />
      <InlinedScript cell={cell} />
      <CellStream cell={cell} stream="stdout" live={live} />
      <CellStream cell={cell} stream="stderr" live={live} />
      {cell.error ? <KernelExitNotice error={cell.error} /> : null}
      {cell.error ? <ErrorBlock raw={cell.error} /> : null}
      {cell.error ? <MissingPackageHint error={cell.error} /> : null}
      <CellFiguresSlot cell={cell} live={live} />
      {images.length ? <CellFigures cell={cell} names={images} /> : null}
      {csvs.map((f) => (
        <TableMount key={f} fname={f} cell={cell} />
      ))}
      {live ? null : <CellIo cell={cell} />}
      {live ? null : <CellUsage cell={cell} />}
      {live && cell.origin === "user" && !cell.draft && replInterruptible.value ? <InterruptButton inCell /> : null}
      {live || cell.draft ? null : <CellActions cell={cell} />}
    </CellShell>
  );
}

/**
 * Interrupt the running REPL cell. It was a dark dot with no icon, text or
 * accessible name at the bottom of the panel -- below the fold once there
 * were a few cells -- beside a prominent "Stop" that stops the kernel.
 */
function InterruptButton({ inCell = false }: { inCell?: boolean }) {
  return (
    <div class={inCell ? "nbc-actions nbc-live-actions" : "nb-interrupt-slot"}>
      <button
        class="nb-interrupt"
        data-action={inCell ? "interrupt-cell" : "interrupt-repl"}
        title={nbT("nb.interrupt.title")}
        aria-label={nbT("nb.interrupt.title")}
        onClick={() => void interruptRepl()}
      >
        <span class="nb-interrupt-icon" aria-hidden="true">
          ■
        </span>
        {nbT("nb.interrupt.label")}
      </button>
    </div>
  );
}

function TableMount({ fname, cell }: { fname: string; cell: NotebookCell }) {
  const ref = useRef<HTMLDivElement>(null);
  const result = notebookArtifactState(cell, fname);
  const artifact = result.artifact;
  useLayoutEffect(() => {
    const host = ref.current;
    if (!host) return;
    host.replaceChildren();
    if (artifact) return renderTableInto(host, fname, artifact.url);
  }, [fname, artifact?.url]);
  return <div class="nbc-table-wrap">
    <div class="nbc-table-name">{fname}</div>
    <div ref={ref} />
    {artifact ? <OutputLinks artifact={artifact} /> : <div role="status">{filesT("nb.artifact." + result.state)}</div>}
  </div>;
}

const MemoCellView = memo(CellView);

function GenerationDivider() {
  return (
    <div class="nb-generation-divider" role="note">
      <span>{nbT("nb.generation.divider")}</span>
    </div>
  );
}

/** The kernel slot a cell ran in: R cells share one, every Python env the other. */
function cellSlot(cell: NotebookCell): string {
  return /^r\b/i.test(String(cell.language || cell.kernel_id || "python")) ? "r" : "python";
}

/** Paints the entries it is handed (the reading gate's list), never the cell stores. */
export function CellList({ entries }: { entries: NotebookCell[] }) {
  const filter = kernelFilter.value;
  const shown = filter
    ? entries.filter((e) => (e.kernel_id || "python") === filter)
    : entries;
  if (!shown.length) return <div class="dock-empty">{t("nb.empty")}</div>;
  // A cell that ran in a different kernel generation from the previous cell
  // of its language starts a fresh namespace: after a crash, a restart or an
  // environment switch. The NameError that follows used to be the only sign.
  const generations: Record<string, string> = {};
  const items: ComponentChildren[] = [];
  for (const cell of shown) {
    const key = nbCellKey(cell);
    const slot = cellSlot(cell);
    const generation = publicText(cell.generation_id, 96);
    const previous = generations[slot];
    if (generation) {
      if (previous && previous !== generation) items.push(<GenerationDivider key={"gen:" + key} />);
      generations[slot] = generation;
    }
    items.push(<MemoCellView key={key} cell={cell} />);
  }
  return <>{items}</>;
}

function toggleExecutedCodeLocal(): void {
  const fn = (globalThis as unknown as { toggleExecutedCode?: unknown }).toggleExecutedCode;
  if (isReady(fn)) {
    (fn as () => void)();
    return;
  }
  type ExecSt = {
    open: boolean;
    data: unknown;
    selected: unknown;
    cells: unknown;
    loading: boolean;
    error: string;
    request: number;
  };
  let st = execSources.value as ExecSt | null;
  if (!st) {
    st = {
      open: false,
      data: null,
      selected: null,
      cells: {},
      loading: false,
      error: "",
      request: 0,
    };
    execSources.value = st;
  }
  st.open = !st.open;
  execSources.value = st;
  nbRender();
}

export function KernelChips({ entries }: { entries: NotebookCell[] }) {
  const kernels: string[] = [];
  entries.forEach((e) => {
    const k = e.kernel_id || "python";
    if (!kernels.includes(k)) kernels.push(k);
  });
  const filter = kernelFilter.value;
  const badgeMode = runtimeBadge.value;
  // "Ended · view only" for a session whose kernel never ran was wrong; the
  // Timeline's runtime strip says the same words (runtimeStatusText).
  const badgeText = runtimeStatusText(badgeMode, currentKernelStatus());
  const execOpen = !!(execSources.value && (execSources.value as { open?: boolean }).open);
  return (
    <div class="kernel-chips">
      <button
        class={"kchip" + (filter == null ? " on" : "")}
        onClick={() => {
          kernelFilter.value = null;
          nbRender();
        }}
      >
        {t("nb.chips.all")}
      </button>
      {kernels.map((k) => (
        <button
          key={k}
          class={"kchip" + (filter === k ? " on" : "")}
          onClick={() => {
            kernelFilter.value = k;
            nbRender();
          }}
        >
          {kernelLabel(k)}
        </button>
      ))}
      <div class={"nb-live-badge " + badgeMode}>
        <span class="ld" />
        <span>{badgeText}</span>
      </div>
      {currentId.value ? <ExportMount frameId={currentId.value} languages={notebookLanguages(kernels)} /> : null}
      {currentId.value ? (
        <button class={"kchip nb-exec-toggle" + (execOpen ? " on" : "")} onClick={toggleExecutedCodeLocal}>
          {t("nb.exec.toggle")}
        </button>
      ) : null}
    </div>
  );
}

function ExportMount({ frameId, languages }: { frameId: string; languages: string }) {
  const ref = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    const host = ref.current;
    if (!host) return;
    host.replaceChildren();
    host.appendChild(notebookExportLink(frameId, languages));
  }, [frameId, languages]);
  return <span ref={ref} />;
}

function OwnerChips() {
  const kinds = ["agent", "user_repl", "repair", "review_scratch"];
  return (
    <div class="nb-owners">
      {kinds.map((kind) => {
        const active = identityForOwner(executionQueue.value, kind);
        return (
          <span
            key={kind}
            class={"nb-owner-chip" + (active ? " active" : "")}
            title={active && active.execution_id ? active.execution_id : nbLabelT("nb.owner." + kind)}
          >
            {nbLabelT("nb.owner." + kind)}
          </span>
        );
      })}
    </div>
  );
}

/** The kstate chip: paintKernel()'s text and class, rendered. */
function kernelStateLabel(st: KernelStatus): { text: string; cls: string } {
  const names: Record<string, string> = {
    running: t("nb.kernel.stateActive"),
    stopped: t("nb.kernel.stateStopped"),
    none: t("nb.kernel.stateNone"),
  };
  // After a crash the slot is "none" again but a generation ran: "exited",
  // not "not started". SCI-35: the slot described is R's in a session where
  // only R ran or R is the live one.
  const slot = shownKernelSlot(st);
  const label = st.turn_running
    ? t("dash.badge.running")
    : kernelExited(st)
      ? nbT("nb.kernel.stateExited")
      : names[slot.state] || slot.state;
  const generation = slot.language === "python" && st.generation ? t("nb.kernel.generation", st.generation) : "";
  return {
    text: String(label || "") + generation,
    cls: "kstate " + (st.turn_running ? "run" : slot.state),
  };
}

function kernelTitle(st: KernelStatus): string {
  const env = st.env || {};
  const slot = shownKernelSlot(st);
  return (
    (slot.language === "r" ? kernelLabel("r") : kernelLabel(kernelIdFromEnv(env))) +
    " kernel · " +
    t("nb.kernel.shared") +
    (slot.generation_id ? " · " + nbLabelT("nb.owner.generation", shortRuntime(slot.generation_id)) : "") +
    (env.pending ? t("nb.kernel.pendingSwitch", env.pending) : "")
  );
}

/** A kernel ran and its process is gone (a crash): the next cell starts a new one. */
export function kernelExited(st: KernelStatus): boolean {
  const slot = shownKernelSlot(st);
  return !slot.alive && !st.turn_running && slot.state === "none" && !!slot.generation_id;
}

export function kernelStatusLine(st: KernelStatus): { text: string; cls: string } {
  const env = st.env || {};
  // SCI-35: an R-only session is described by its R slot, not as a Python
  // kernel that never started.
  const slot = shownKernelSlot(st);
  const rt =
    slot.language === "r"
      ? kernelLabel("r")
      : kernelLabel(kernelIdFromEnv(env)) + (env.python_version ? " " + env.python_version : "");
  if (st.turn_running) return { text: t("nb.status.live", rt), cls: "live" };
  if (slot.alive) return { text: t("nb.status.ready", rt), cls: "ready" };
  // A fresh session said "ended — view only" before any cell had run.
  if (slot.state === "stopped") return { text: nbT("nb.status.stopped", rt), cls: "ended" };
  if (slot.state === "ended") return { text: t("nb.status.ended", rt), cls: "ended" };
  if (slot.generation_id) return { text: nbT("nb.status.exited", rt), cls: "ended" };
  return { text: nbT("nb.status.notStarted", rt), cls: "idle" };
}

/**
 * The read-only Notebook's status line and what it is. It never said that
 * manual cells exist or where to turn them on.
 */
export function StatusStrip() {
  const st = currentKernelStatus();
  const line = st ? kernelStatusLine(st) : null;
  return (
    <div class="nb-status">
      <div class={"nb-status-line" + (line ? " " + line.cls : "")}>{line ? line.text : "…"}</div>
      {/* NB-2: "send a message to continue" is the idle line; under "running"
          it told the reader to do what the agent was still doing. */}
      <div class="nb-status-hint">{st && st.turn_running ? nbT("nb.status.runningHint") : t("nb.status.hint")}</div>
      {readOnlyNotice(st)}
    </div>
  );
}

/**
 * G-74: what the read-only Notebook is, and the switch itself rather than
 * directions to it: turned on here when this user may, otherwise Settings
 * opens on it. A quarantined copy cannot run code whatever the switch says.
 */
function readOnlyNotice(st: KernelStatus | null) {
  void requestManualCellsSwitch();
  if (st && st.view_only && st.trust_state === "quarantined") {
    return <div class="nb-status-hint nb-readonly-hint">{nbT("nb.readonly.record")}</div>;
  }
  const sw = manualCellsSwitch.value;
  const busy = manualCellsBusy.value;
  const show = (
    <button
      type="button"
      class={sw ? "outline-btn small" : "nbc-action"}
      data-action="open-notebook-settings"
      onClick={() => void showManualCellsSetting()}
    >
      {nbT(sw ? "nb.readonly.showSetting" : "nb.readonly.openSettings")}
    </button>
  );
  if (!sw) {
    return (
      <div class="nb-status-hint nb-readonly-hint">
        {nbT("nb.readonly.hint")} {show}
      </div>
    );
  }
  if (!sw.can_change) {
    return (
      <div class="nb-status-hint nb-readonly-hint">
        {nbT("nb.readonly.record")} {nbT("nb.readonly.adminOnly")}
        <div class="nb-readonly-actions">{show}</div>
      </div>
    );
  }
  return (
    <div class="nb-status-hint nb-readonly-hint">
      {nbT("nb.readonly.record")}
      <div class="nb-readonly-actions">
        <button
          type="button"
          class="solid-btn small"
          data-action="turn-on-manual-cells"
          title={nbT("nb.readonly.turnOnTitle")}
          disabled={busy}
          aria-busy={busy ? "true" : undefined}
          onClick={() => void turnOnManualCells()}
        >
          {nbT(busy ? "nb.readonly.turningOn" : "nb.readonly.turnOn")}
        </button>
        {show}
      </div>
    </div>
  );
}

function envOptionLabel(e: KernelEnvRow): string {
  const notable = e.notable && e.notable.length ? " — " + e.notable.slice(0, 4).join("/") : "";
  return e.name + (envLanguage(e) === "r" ? " · R" : "") + " · " + envSourceLabel(e) + notable;
}

/** Options from the session's last environment read; a pick shows until the next read answers. */
function EnvSelect() {
  const sid = currentId.value;
  const { envs, cur } = currentKernelEnvs();
  const choice = envChoice.value;
  const picked = choice && choice.sid === sid ? choice : null;
  return (
    <select
      class="nb-env-select"
      title={nbT("nb.env.selectTitle")}
      disabled={!sid || !!(picked && picked.posting)}
      value={picked ? picked.name : cur || undefined}
      onChange={(ev) => void nbSwitchEnv((ev.currentTarget as HTMLSelectElement).value)}
    >
      {envs ? (
        envs.map((e) => (
          <option key={e.name} value={e.name} disabled={!envSelectable(e)} title={e.description || ""}>
            {envOptionLabel(e)}
          </option>
        ))
      ) : (
        <option>{t("nb.env.placeholder")}</option>
      )}
    </select>
  );
}

function readEditor(box: HTMLTextAreaElement): EditorState {
  return { value: box.value, start: box.selectionStart, end: box.selectionEnd };
}

/** The last `replLoad` a panel applied: a remount must not re-apply an old one. */
let appliedReplLoad = 0;

function ReplPanel() {
  const inputRef = useRef<HTMLTextAreaElement>(null);
  const history = useRef(new ReplHistory());
  // Escape releases the next Tab to move focus, so the box is not a trap.
  const tabReleased = useRef(false);
  const load = replLoad.value;
  useLayoutEffect(() => {
    const box = inputRef.current;
    if (!box || !load || load.seq === appliedReplLoad) return;
    appliedReplLoad = load.seq;
    box.value = load.code;
    history.current.reset();
    box.focus();
    box.setSelectionRange(box.value.length, box.value.length);
    if (typeof box.scrollIntoView === "function") box.scrollIntoView({ block: "nearest" });
  }, [load]);
  const sid = currentId.value;
  const st = currentKernelStatus();
  const state = !sid
    ? { text: t("nb.kernel.noSession"), cls: "kstate" }
    : st
      ? kernelStateLabel(st)
      : { text: "…", cls: "kstate" };
  const quarantined = !!(st && st.view_only === true && st.trust_state === "quarantined");
  const reviveHidden = !st || !!(shownKernelSlot(st).alive || st.turn_running || quarantined);
  const busy = replBusy.value;
  const pendingAction = kernelAction.value && kernelAction.value.sid === sid ? kernelAction.value.action : "";
  const shownState = pendingAction ? { text: nbT("nb.kernel.action." + pendingAction), cls: "kstate run" } : state;
  const lang = _replLanguage.value === "r" ? "r" : "python";
  const drafts = _replDrafts.value || { python: "", r: "" };
  return (
    <div class="nb-repl">
      <div class="nb-repl-head">
        <span class="nb-kernel-title">{st ? kernelTitle(st) : "kernel"}</span>
        <div class="nb-repl-actions">
          <EnvSelect />
          <span class={shownState.cls}>{shownState.text}</span>
          <button class="kchip" disabled={!sid || !!pendingAction} title={t("nb.kernel.stopTitle")} onClick={() => void kernelCtl("stop")}>
            {t("nb.kernel.stopLabel")}
          </button>
          <button class="kchip" disabled={!sid || !!pendingAction} title={t("nb.kernel.startTitle")} onClick={() => void kernelCtl("start")}>
            {t("nb.kernel.startLabel")}
          </button>
          <button class="kchip" disabled={!sid || !!pendingAction} title={t("nb.kernel.restartTitle")} onClick={() => void kernelCtl("restart")}>
            {t("nb.kernel.restartLabel")}
          </button>
        </div>
      </div>
      <div
        class={"nb-revive" + (reviveHidden ? " hidden" : "")}
        title={quarantined ? t("runtime.quarantineHint") : ""}
      >
        <span>{t("nb.revive.text")}</span>
        <button class="solid-btn small" onClick={() => void kernelCtl("start")}>
          {t("nb.revive.startBtn")}
        </button>
      </div>
      <div class="nb-repl-body">
        {t("nb.repl.multilineHint")}
        <span class="nb-repl-keys">{nbT("nb.repl.keys")}</span>
      </div>
      <div class="nb-live-input">
        <div class="nb-live-input-bar">
          <label class="nb-language-label">
            {t("nb.repl.language")}
            <select
              class="nb-language-select"
              disabled={busy}
              value={lang}
              onChange={(ev) => {
                const next = (ev.currentTarget as HTMLSelectElement).value === "r" ? "r" : "python";
                const box = inputRef.current;
                drafts[lang] = box ? box.value : drafts[lang] || "";
                _replLanguage.value = next;
                if (box) {
                  box.value = drafts[next] || "";
                  box.placeholder = next === "r" ? "# R" : t("nb.repl.inputPlaceholder");
                  box.focus();
                }
              }}
            >
              <option value="python">Python</option>
              <option value="r">R</option>
            </select>
          </label>
          <div class="nb-live-input-actions">
            <button
              class="solid-btn small"
              disabled={busy || !sid}
              onClick={() => void runDraft()}
            >
              {t("nb.repl.run")}
            </button>
            {/* P0-2: only for a confirmed target, never while a submission is unconfirmed. */}
            {busy && replInterruptible.value ? <InterruptButton /> : null}
          </div>
        </div>
        <textarea
          class="nb-repl-input"
          ref={inputRef}
          rows={3}
          spellcheck={false}
          placeholder={t("nb.repl.inputPlaceholder")}
          disabled={!sid || busy}
          defaultValue={drafts[lang] || ""}
          onInput={(ev) => {
            history.current.reset();
            drafts[_replLanguage.value] = (ev.currentTarget as HTMLTextAreaElement).value;
          }}
          onKeyDown={(event) => {
            if (event.isComposing || event.keyCode === 229) return;
            const box = event.currentTarget as HTMLTextAreaElement;
            const plain = !event.altKey && !event.ctrlKey && !event.metaKey;
            if (event.key === "Enter" && (event.shiftKey || event.ctrlKey || event.metaKey)) {
              event.preventDefault();
              void runDraft();
              return;
            }
            if (event.key === "Escape") {
              tabReleased.current = true;
              return;
            }
            if (event.key === "Tab" && plain) {
              if (tabReleased.current) {
                tabReleased.current = false;
                return;
              }
              event.preventDefault();
              const next = indent(readEditor(box), event.shiftKey);
              box.value = next.value;
              box.setSelectionRange(next.start, next.end);
              drafts[_replLanguage.value] = next.value;
              return;
            }
            tabReleased.current = false;
            const language = _replLanguage.value === "r" ? "r" : "python";
            let recalled: string | null = null;
            if (event.key === "ArrowUp" && plain && !event.shiftKey && caretOnFirstLine(readEditor(box))) {
              recalled = history.current.older(replHistory(language), box.value);
            } else if (event.key === "ArrowDown" && plain && !event.shiftKey && caretOnLastLine(readEditor(box))) {
              recalled = history.current.newer(replHistory(language));
            }
            if (recalled != null) {
              event.preventDefault();
              box.value = recalled;
              box.setSelectionRange(recalled.length, recalled.length);
              drafts[language] = recalled;
            }
          }}
        />
      </div>
      <ReplNotice />
    </div>
  );

  async function runDraft(): Promise<void> {
    const box = inputRef.current;
    const currentLanguage = _replLanguage.value === "r" ? "r" : "python";
    const code = box ? box.value : drafts[currentLanguage] || "";
    // P0-2: a run found accepted only on a later ask lets go of the code then.
    const ok = await executeNotebookCode(code, currentLanguage, () => releaseRunDraft(currentLanguage, code));
    if (ok) {
      // Only text that is still exactly what ran: a slow answer can come after
      // the user opened another session and wrote there (the drafts are shared).
      if (drafts[currentLanguage] === code) drafts[currentLanguage] = "";
      if (box && box.value === code) box.value = "";
      history.current.reset();
    }
    requestAnimationFrame(() => {
      if (box) box.focus();
      // The new cell is the last one: bring it up against the input.
      const dockBody = document.getElementById("dock-notebook")?.parentElement;
      if (ok && dockBody) dockBody.scrollTop = dockBody.scrollHeight;
    });
  }
}

/**
 * A manual run whose answer was lost and that a later ask found accepted
 * (P0-2): the REPL input lets go of the code it ran, as an answered run does,
 * so the next Run is not a second execution. Only while the draft and the
 * input still hold exactly that code; text the user changed since stays.
 */
export function releaseRunDraft(language: "python" | "r", code: string): void {
  const drafts = _replDrafts.value;
  if (drafts && drafts[language] === code) drafts[language] = "";
  const box =
    typeof document !== "undefined" && typeof document.querySelector === "function"
      ? (document.querySelector(".nb-repl-input") as HTMLTextAreaElement | null)
      : null;
  if (box && _replLanguage.value === language && box.value === code) {
    box.value = "";
    // The panel's own input handler resets the ↑/↓ walk and writes the draft.
    box.dispatchEvent(new Event("input", { bubbles: true }));
  }
}

function ExecutedCodeSlot() {
  const st = execSources.value;
  const hostRef = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    const host = hostRef.current;
    if (!host) return;
    host.replaceChildren();
    const fn = (globalThis as unknown as { buildExecutedCodeView?: unknown }).buildExecutedCodeView;
    if (isReady(fn) && st) {
      host.appendChild((fn as (s: unknown) => HTMLElement)(st));
    }
  }, [st]);
  return <div ref={hostRef} />;
}

/**
 * Runs the kernel reads after a dock render (kernel.ts `syncKernel`). It
 * reads the cache, the session and the tab so an invalidation, a session
 * switch or the Notebook coming into view re-runs them.
 */
function KernelSync({ envs }: { envs: boolean }) {
  _kc.value;
  currentId.value;
  activeTab.value;
  dock.value;
  useLayoutEffect(() => {
    syncKernel(envs);
  });
  return null;
}

/**
 * NB-2: the conversation's jump-to-latest, for the Notebook. It reads the
 * cell stores itself, so it appears while the list below is being held.
 */
export function NewCellsPill() {
  const count = running.value ? unseenNotebookCells() : 0;
  if (!count) return null;
  return (
    <button
      type="button"
      class="nb-new-cells"
      onClick={() => {
        const nb = document.getElementById("dock-notebook");
        const body = nb ? (nb.parentElement as unknown as ScrollBox | null) : null;
        if (!body) return;
        body.scrollTop = body.scrollHeight;
        // Resumes the held list now, without waiting for the scroll event.
        onNotebookScroll(body);
      }}
    >
      {nbT(count === 1 ? "nb.newCells.one" : "nb.newCells", count)}
    </button>
  );
}

/** SYNC-27: a refused manual run, said in the Notebook it was typed into. */
function ReplNotice() {
  const notice = replNotice.value;
  if (!notice || notice.sid !== currentId.value) return null;
  const receipt = notice.receipt;
  return (
    <div class="nb-repl-notice" role="alert" data-receipt={receipt ? "unconfirmed" : undefined}>
      {notice.text}
      {/* P0-2: a lost answer is asked about, never resent. */}
      {receipt ? (
        <button
          type="button"
          class="outline-btn small nb-receipt-check"
          onClick={() => recheckReplReceipt(notice.sid, receipt)}
        >
          {nbT("nb.receipt.check")}
        </button>
      ) : null}
    </div>
  );
}

export function NotebookDock({ entries }: { entries: NotebookCell[] }) {
  const execOpen = !!(execSources.value && (execSources.value as { open?: boolean }).open);
  const repl = replEnabled.value;
  return (
    <>
      <KernelSync envs={repl && !execOpen} />
      <KernelChips entries={entries} />
      {execOpen ? (
        <ExecutedCodeSlot />
      ) : (
        <>
          <CellList entries={entries} />
          <OwnerChips />
          {repl ? (
            // NB-3: the input used to be the last thing in a 35,000 px panel.
            <div class="nb-foot">
              <NewCellsPill />
              <ReplPanel />
            </div>
          ) : (
            <>
              <StatusStrip />
              <ReplNotice />
              <NewCellsPill />
            </>
          )}
        </>
      )}
    </>
  );
}

/**
 * app.js:10333-10479 without `innerHTML=""` of the cell list. Every caller
 * (nbRender, the Timeline's refreshes, a tab switch) paints the list the
 * reading gate allows, computed once for the whole dock.
 */
export function renderNotebook(): void {
  if (typeof document === "undefined") return;
  const nb = document.getElementById("dock-notebook");
  if (!nb) return;
  const body = nb.parentElement as unknown as ScrollBox | null;
  const entries = notebookViewEntries();
  // M-54/M-57: open at the latest cell, and keep following a run the reader
  // has not scrolled away from, however far its output pushed the end.
  const jump = takeJumpToLatest(entries.length > 0);
  const follow = jump || measureNotebookFollow(body) || followingRun();
  bindNotebookScroll(body);
  render(<NotebookDock entries={entries} />, nb);
  if (jump) scrollNotebookToEnd(body);
  // Following, or idle: everything painted is something the reader can see.
  if (follow || !running.value) markNotebookSeen();
  followLiveOutput(body, follow);
}

setNotebookRenderImpl(renderNotebook);

/** app.js:10567-10621 — imperative cell for F-16 executed-code view. */
export function cellNode(e: NotebookCell): HTMLElement {
  const k = e.kernel_id || "python";
  const c = el("div", "notebook-cell" + (e.live ? " live" : "") + (e.draft ? " draft" : ""));
  c.setAttribute("data-cell", e.cell_index != null ? String(e.cell_index) : "");
  c.setAttribute("data-kernel", k);
  c.setAttribute("data-producing-cell", e.producing_cell_id || "");
  const st = e.status || (e.live ? "running" : "ok");
  const idx = e.cell_index != null ? e.cell_index : "…";
  const cellState = notebookCellState(e);
  // M-54: a cell whose results hold carries no badge.
  if (cellState.key !== "current") {
    const cellMeta = el("div", "nbc-cell-meta");
    cellMeta.appendChild(el("span", "nbc-state " + cellState.cls, nbLabelT("nb.cell." + cellState.key)));
    const reason = (cellState.reasons || [])[0];
    if (reason != null) cellMeta.appendChild(el("span", "nbc-state-reason", staleReasonWords(reason)));
    c.appendChild(cellMeta);
  }
  const wrap = el("div", "os-code");
  const head = el("div", "oc-head");
  const lg = el("span", "oc-lang");
  lg.appendChild(el("span", null, kernelLabel(e.language || k) + " [" + idx + "]"));
  head.appendChild(lg);
  // G-55: the Cell's own title (the model's description), unless the code
  // below already opens with it as a comment.
  const ownTitle = cellOwnTitle(e.title, e.source);
  if (ownTitle) {
    const titleEl = el("span", "oc-title", ownTitle);
    titleEl.title = ownTitle;
    head.appendChild(titleEl);
  }
  const right = el("div", "oc-right");
  right.appendChild(el("span", "nbc-status " + st, cellStatusLabel(String(st))));
  head.appendChild(right);
  wrap.appendChild(head);
  const pre = el("pre", "oc-src");
  const code = el("code");
  code.innerHTML = highlightCellSource(nbCellKey(e), e.source || "", e.language || k);
  pre.appendChild(code);
  wrap.appendChild(pre);
  c.appendChild(wrap);
  if (e.stdout) {
    const details = el("details", "nbc-disclosure") as HTMLDetailsElement;
    details.appendChild(el("summary", null, outputLabel(e.stdout, false, false)));
    const out = el("pre", "nbc-out");
    out.textContent = e.stdout;
    details.appendChild(out);
    details.open = !outputIsLong(e.stdout);
    c.appendChild(details);
  }
  if (e.stderr) {
    const details = el("details", "nbc-disclosure error") as HTMLDetailsElement;
    details.appendChild(el("summary", null, outputLabel(e.stderr, true, false)));
    const out = el("pre", "nbc-err");
    out.textContent = e.stderr;
    details.appendChild(out);
    details.open = !outputIsLong(e.stderr);
    c.appendChild(details);
  }
  if (e.error) {
    const txt = stripAnsi(e.error).replace(/\s+$/, "");
    const box = el("div", "nbc-error open");
    const headEl = el("div", "nbc-error-head");
    headEl.appendChild(el("span", "nbc-err-text", txt.split("\n").filter((l) => l.trim()).pop() || t("nb.error.default")));
    box.appendChild(headEl);
    const tb = el("pre", "nbc-error-tb");
    tb.innerHTML = highlightTraceback(txt);
    box.appendChild(tb);
    c.appendChild(box);
  }
  return c;
}
