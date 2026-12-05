import { beginNavigation } from "./navigation";
/** Home dashboard. app.js:6616-6764, 2685. */

import { LANG, t } from "../../i18n";
import { _openGen, currentId, projects, projectsQuery } from "../../stores/session";
import { _dashPoll } from "../../stores/ui";
import { attentionCards } from "../attention/state";
import { isUnreadEnding } from "../attention/types";
import { approvalCopy } from "../messages/approval";
import { unsub } from "../ws/connect";
import { api, apiErrorText } from "./api";
import { binds } from "./binds";
import { ensureActivateKeys, reportFailure } from "./chrome";
import { dashCopy, displayProjectName, lastTurnOutcome, sessionCopy } from "./copy";
import { iconEl } from "./icon";
import { $, ago, el, navURL, syncMobileChrome } from "./dom";
import {
  canLoadMoreProjects,
  dashProjectList,
  loadProjects,
  normalizeProjectQuery,
  projectDashView,
  type ProjectLike,
} from "./load";
import {
  absorbSessionPage,
  annotateRunningCounts,
  emptySessionWalk,
  filterRootFrames,
  recentDashboardSessions,
  runningDashboardFrames,
  type FramePage,
  type SessionLike,
} from "./paging";
import { openProject } from "./projects";
import { runCardActivity } from "./run-activity";
import { applyDashHero, noteDashSessions, storedHasSessions } from "./hero";
// The example requests are shared with 示例项目's empty session (ONB-4).
import { readExampleSeed, requestExampleSeed, type ExampleStatus } from "../messages/example";

let exampleTimer = 0;
let visBound = false;

function projectCopy(kind: "more" | "retry" | "no-match" | "error"): string {
  if (LANG === "en") {
    if (kind === "more") return "Load more";
    if (kind === "retry") return "Retry";
    if (kind === "no-match") return "No matching projects";
    return "Could not load projects.";
  }
  if (kind === "more") return "加载更多";
  if (kind === "retry") return "重试";
  if (kind === "no-match") return "没有匹配的项目";
  return "无法加载项目。";
}

/** Keystroke debounce for the project search; Enter flushes it. */
export const PROJECT_SEARCH_DEBOUNCE_MS = 150;
let searchTimer = 0;

function searchProjectsNow(): void {
  if (searchTimer) {
    clearTimeout(searchTimer);
    searchTimer = 0;
  }
  void loadProjects({ q: String(projectsQuery.value || "") }).then(() =>
    renderDashProjects(),
  );
}

export function bindProjectSearch(): void {
  const input = $("#dash-project-search") as HTMLInputElement | null;
  if (!input || input.dataset.bound === "1") return;
  input.dataset.bound = "1";
  input.addEventListener("input", () => {
    projectsQuery.value = input.value;
    // One request per pause, not one per keystroke: each request runs the
    // activity aggregate plus a count on the daemon's single SQLite
    // connection, and the generation counter only discards stale replies
    // client-side.
    if (searchTimer) clearTimeout(searchTimer);
    searchTimer = window.setTimeout(searchProjectsNow, PROJECT_SEARCH_DEBOUNCE_MS);
  });
  input.addEventListener("keydown", (event) => {
    if (event.key === "Escape") {
      event.preventDefault();
      input.value = "";
      projectsQuery.value = "";
      searchProjectsNow();
    }
    if (event.key === "Enter") {
      event.preventDefault();
      searchProjectsNow();
    }
  });
}

export async function loadMoreProjects(): Promise<void> {
  const list = dashProjectList();
  if (
    !canLoadMoreProjects({
      loadingMore: !!list.loadingMore.value || list.replaceInFlight,
      hasMore: !!list.hasMore.value,
      cursor: list.nextCursor.value,
    })
  ) {
    return;
  }
  await loadProjects({ append: true });
  renderDashProjects();
}

/**
 * The example CTA whose first status read may start a run. A CTA replaced by a
 * repaint, or stopped with the dashboard, loses it: its late replies can
 * neither start an interval nothing would stop nor reload a dashboard that is
 * not on screen.
 */
let exampleOwner: object | null = null;
/** Bumped whenever the example poll stops; a reply from an older poll is dropped. */
let examplePollEpoch = 0;


/**
 * The example run this page started (or found running), until dismissed.
 * The CTA used to vanish the moment the session existed -- a second after the
 * click -- and nothing said when the six cells finished or that two failed.
 */
type ExampleRun = {
  phase: "running" | "ended" | "error";
  frameId: string;
  projectId: string;
  cells: number;
  failed: number | null;
  /** Steps that failed inside cells that still completed (CHAT-1). */
  failedSteps: number;
  error: string;
  listed: boolean;
};
let exampleRun: ExampleRun | null = null;

function stopExamplePoll(): void {
  exampleOwner = null;
  examplePollEpoch += 1;
  if (exampleTimer) {
    clearInterval(exampleTimer);
    exampleTimer = 0;
  }
}

/** Fold one `/example/session` answer into the run on screen. */
function applyExampleStatus(st: ExampleStatus): void {
  const run = exampleRun;
  if (!run) return;
  const before = run.phase;
  if (st.frame_id) run.frameId = String(st.frame_id);
  if (st.project_id) run.projectId = String(st.project_id);
  if (!st.running) {
    stopExamplePoll();
    if (st.error) {
      run.phase = "error";
      run.error = String(st.error);
    } else {
      run.phase = "ended";
      const result = st.result;
      if (result && Number.isFinite(Number(result.cells))) {
        run.cells = Number(result.cells);
        run.failed = Math.max(0, Number(result.failed) || 0);
        run.failedSteps = Math.max(0, Number(result.failed_steps) || 0);
      }
    }
  }
  // The lists learn about the new session once, and again when it ends.
  if ((run.frameId && !run.listed) || before !== run.phase) {
    run.listed = !!run.frameId;
    void loadDashboard();
  } else {
    renderDashRecent(_dashFrames);
  }
}

function startExamplePoll(): void {
  if (exampleTimer) return;
  const epoch = examplePollEpoch;
  exampleTimer = window.setInterval(() => {
    api("/example/session")
      .then((st) => {
        if (epoch === examplePollEpoch) applyExampleStatus(st as ExampleStatus);
      })
      .catch(() => {
        if (epoch === examplePollEpoch) stopExamplePoll();
      });
  }, 1500) as unknown as number;
}

/** Tests: forget the example run this page followed. */
export function resetExampleRun(): void {
  stopExamplePoll();
  exampleRun = null;
}

function beginExampleRun(st: ExampleStatus): void {
  exampleRun = {
    phase: "running",
    frameId: "",
    projectId: "proj_example",
    cells: 0,
    failed: null,
    failedSteps: 0,
    error: "",
    listed: false,
  };
  if (st.running) startExamplePoll();
  applyExampleStatus(st);
}

/** The example run's notice: running, finished, or how many cells did not complete. */
function exampleStatusBox(run: ExampleRun): HTMLElement {
  const box = el("div", "dash-example dash-example-status");
  box.setAttribute("role", "status");
  box.setAttribute("data-phase", run.phase);
  const text =
    run.phase === "running"
      ? dashCopy("dash.example.runningNote")
      : run.phase === "error"
        ? t("dash.example.failed") + run.error
        : run.failed == null
          ? dashCopy("dash.example.ended")
          : run.failed > 0
            ? dashCopy("dash.example.doneFailed", run.failed, run.cells)
            : run.failedSteps > 0
              ? dashCopy("dash.example.doneStepFailed", run.cells, run.failedSteps)
              : dashCopy("dash.example.done", run.cells);
  box.appendChild(el("div", "dash-example-msg", text));
  const actions = el("div", "dash-example-actions");
  if (run.frameId) {
    const open = el("button", "solid-btn", dashCopy("dash.example.open"));
    open.type = "button";
    open.onclick = () => {
      void binds.openConversation(run.frameId, run.projectId);
    };
    actions.appendChild(open);
  }
  if (run.phase !== "running") {
    const dismiss = el("button", "outline-btn", dashCopy("dash.example.dismiss"));
    dismiss.type = "button";
    dismiss.onclick = () => {
      exampleRun = null;
      renderDashRecent(_dashFrames);
    };
    actions.appendChild(dismiss);
  }
  box.appendChild(actions);
  return box;
}

export function paintDashSkeleton(): void {
  const skel = (n: number) => {
    const frag = document.createDocumentFragment();
    for (let i = 0; i < n; i++) {
      const row = el("div", "d-row skeleton-row");
      const main = el("div", "d-main");
      main.appendChild(el("div", "d-name", "·"));
      main.appendChild(el("div", "d-sub", "·"));
      row.appendChild(main);
      row.appendChild(el("div", "d-meta", "·"));
      frag.appendChild(row);
    }
    return frag;
  };
  const pc = $("#dash-projects");
  if (pc && !pc.childElementCount) pc.appendChild(skel(3));
  const sc = $("#dash-sessions");
  if (sc && !sc.childElementCount) sc.appendChild(skel(4));
}

/** The root frames the last history read (`/frames?limit=50`) returned: Recent. */
let _dashFrames: SessionLike[] = [];
/**
 * The last `/frames` read failed. An unread list is not an empty one: the
 * lists keep the rows last confirmed and say so, instead of painting "no
 * sessions yet" and offering the example over sessions that exist.
 */
let dashFramesFailed = false;
/** A `/frames` read has answered (either way) since the page loaded. */
let dashFramesRead = false;

/**
 * The running sessions, read on their own (`/frames?running=1`, P1-1). They
 * used to be filtered out of the history page, so 50 sessions created later
 * pushed an older running one off the home page, its count and its project's
 * badge. Once a running read has succeeded this list alone says what runs
 * (Running, the count, the project badges, Recent's exclusions): the two
 * reads are separate snapshots, and trusting both flags let a session that
 * started or ended between them vanish from both lists or show in both.
 */
let _dashRunning: SessionLike[] = [];
/** A running read has succeeded since the page loaded. */
let dashRunningRead = false;
/** The last running read failed or timed out; Running shows what was last confirmed. */
let dashRunningFailed = false;
/** When the running list on screen was confirmed (ms since the epoch). */
let dashRunningConfirmedAt = 0;
/** The bounded walk stopped with pages left: the count says "N+". */
let dashRunningOverflow = false;

/** A dashboard read's deadline: `api()` has none, and a read that never settles is never a failure. */
export const DASH_READ_TIMEOUT_MS = 10_000;
/** The running walk reads pages of 50, at most four per refresh (an old daemon ignores `running=1`). */
const RUNNING_PAGE_SIZE = 50;
const RUNNING_MAX_PAGES = 4;

type DashRead = { seq: number; controller: AbortController | null };
const runningRead: DashRead = { seq: 0, controller: null };
const historyRead: DashRead = { seq: 0, controller: null };
/** Bumped by every `loadDashboard`; only the newest one paints. */
let dashLoadSeq = 0;
/** What a read did: took effect, failed, found one in flight, or answered for a view that is gone. */
type ReadOutcome = "applied" | "failed" | "skipped" | "dropped";

function dashboardShown(): boolean {
  const dash = $("#dashboard");
  return !!dash && !dash.classList.contains("hidden");
}

/** A `/frames` page, or a throw: a reply without its rows is not an empty list. */
function framePage(data: unknown): FramePage {
  const page = data as FramePage | null;
  if (
    !page ||
    typeof page !== "object" ||
    !Array.isArray(page.frames) ||
    (page.has_more && (typeof page.next_cursor !== "string" || !page.next_cursor))
  ) {
    throw new Error("invalid sessions response");
  }
  return page;
}

/**
 * One read with its own AbortController and deadline. A newer load or a
 * Retry aborts the read in flight; a poll tick (`supersede` false) leaves it
 * alone, so a slow daemon gets one request rather than one per 4 s tick. The
 * reply takes effect only if it is still the newest read and the dashboard it
 * was asked for is still on screen (`_openGen` and the view itself).
 */
async function dashRead<T>(
  slot: DashRead,
  supersede: boolean,
  read: (signal: AbortSignal) => Promise<T>,
  apply: (value: T) => void,
  fail: () => void,
): Promise<ReadOutcome> {
  if (slot.controller) {
    if (!supersede) return "skipped";
    slot.controller.abort();
  }
  const seq = ++slot.seq;
  const gen = _openGen.value;
  const controller = new AbortController();
  slot.controller = controller;
  const current = () => seq === slot.seq && gen === _openGen.value && dashboardShown();
  let timer: ReturnType<typeof setTimeout> | undefined;
  const deadline = new Promise<never>((_resolve, reject) => {
    timer = setTimeout(() => {
      controller.abort();
      reject(new Error("dashboard read timed out"));
    }, DASH_READ_TIMEOUT_MS);
  });
  try {
    const value = await Promise.race([read(controller.signal), deadline]);
    if (!current()) return "dropped";
    apply(value);
    return "applied";
  } catch {
    if (!current()) return "dropped";
    fail();
    return "failed";
  } finally {
    clearTimeout(timer);
    if (slot.controller === controller) slot.controller = null;
  }
}

function readDashHistory(supersede: boolean): Promise<ReadOutcome> {
  return dashRead(
    historyRead,
    supersede,
    async (signal) => framePage(await api("/frames?limit=50", { signal })),
    (page) => {
      _dashFrames = filterRootFrames(page.frames || []);
      dashFramesFailed = false;
      dashFramesRead = true;
    },
    () => {
      dashFramesFailed = true;
      dashFramesRead = true;
    },
  );
}

function readDashRunning(supersede: boolean): Promise<ReadOutcome> {
  return dashRead(
    runningRead,
    supersede,
    async (signal) => {
      const walk = emptySessionWalk();
      let cursor: string | null = null;
      while (walk.walked < RUNNING_MAX_PAGES) {
        const path =
          `/frames?running=1&limit=${RUNNING_PAGE_SIZE}` +
          (cursor ? `&cursor=${encodeURIComponent(cursor)}` : "");
        const step = absorbSessionPage(walk, framePage(await api(path, { signal })));
        if (step.stop) break;
        cursor = step.cursor;
      }
      return walk;
    },
    (walk) => {
      // The row's own flag still filters: an older daemon ignores
      // `running=1` and answers with history pages.
      _dashRunning = runningDashboardFrames(walk.rows);
      dashRunningOverflow = walk.hasMore;
      dashRunningRead = true;
      dashRunningFailed = false;
      dashRunningConfirmedAt = Date.now();
    },
    () => {
      dashRunningFailed = true;
    },
  );
}

/** What runs: the running read once one has succeeded, the history rows' flag before that. */
function dashRunningRows(frames: SessionLike[]): SessionLike[] {
  return dashRunningRead ? _dashRunning : runningDashboardFrames(frames);
}

/**
 * The running set as a comparable key, or null while no running read has
 * succeeded. Unread is not empty: the first read that answers replaces the
 * history rows' own flag, so it is a change even when it lists nothing --
 * keyed "" both ways, a session the fallback showed as running kept its
 * project badge and stayed out of Recent after it ended.
 */
function runningKey(): string | null {
  return dashRunningRead
    ? _dashRunning
        .map((f) => f.id || "")
        .sort()
        .join("\u0000")
    : null;
}

/** Tests: forget what the dashboard's reads returned. */
export function resetDashboardReads(): void {
  for (const slot of [runningRead, historyRead]) {
    slot.controller?.abort();
    slot.controller = null;
    slot.seq += 1;
  }
  dashLoadSeq += 1;
  _dashFrames = [];
  dashFramesFailed = false;
  dashFramesRead = false;
  _dashRunning = [];
  dashRunningRead = false;
  dashRunningFailed = false;
  dashRunningConfirmedAt = 0;
  dashRunningOverflow = false;
}

export async function loadDashboard(): Promise<void> {
  bindProjectSearch();
  paintDashSkeleton();
  // G-36: start folded when this browser last saw sessions; the lists confirm it.
  if (!dashFramesRead) applyDashHero(storedHasSessions());
  const mine = ++dashLoadSeq;
  const gen = _openGen.value;
  // The search box persists across dashboard visits; the card must match it.
  // While it holds a query the directory is read too: the Running and Recent
  // rows, and the attention cards, name their projects from it.
  const q = normalizeProjectQuery(String(projectsQuery.value || ""));
  await Promise.all([
    Promise.all([loadProjects({ q }), q ? loadProjects() : null]),
    readDashHistory(true),
    readDashRunning(true),
  ]);
  // A newer load paints its own reads; a dashboard left meanwhile paints nothing.
  if (mine !== dashLoadSeq || gen !== _openGen.value || !dashboardShown()) return;
  repaintDashboard();
}

/** Paint the lists again from what the last reads returned; a language switch needs no new reads. */
export function repaintDashboard(): void {
  renderDashProjects();
  renderDashRunning(_dashFrames);
  // Until a history read answers, Recent keeps its skeleton: painting an
  // unread list would say "no sessions yet" and offer the example.
  if (dashFramesRead) renderDashRecent(_dashFrames);
}

export function renderDashProjects(): void {
  const pc = $("#dash-projects");
  if (!pc) return;
  pc.innerHTML = "";
  const shown = dashProjectList();
  const list = shown.rows.value as ProjectLike[];
  // From the running list, not the history page: a running session created
  // before the 50 newest still counts. A search or Load-more repaint uses
  // fresh server rows (no `running_count`), so the badge is annotated here.
  annotateRunningCounts(list, dashRunningRows(_dashFrames));
  const view = projectDashView({
    error: !!shown.loadError.value,
    count: list.length,
    query: String(projectsQuery.value || ""),
    hasMore: !!shown.hasMore.value,
    loadingMore: !!shown.loadingMore.value,
  });
  if (view.kind === "error") {
    const box = el("div", "dash-empty", projectCopy("error"));
    const retry = el("button", "outline-btn small", projectCopy("retry"));
    retry.type = "button";
    retry.id = "dash-projects-retry";
    // The same request the box would issue: a failed *filtered* load retried
    // without `q` painted the whole directory under a box still showing the
    // filter, and Load-more then walked the unfiltered set.
    retry.onclick = () => searchProjectsNow();
    pc.appendChild(box);
    pc.appendChild(retry);
    return;
  }
  if (view.kind === "empty") {
    pc.appendChild(el("div", "dash-empty", t("dash.projects.empty")));
    return;
  }
  if (view.kind === "no-match") {
    pc.appendChild(el("div", "dash-empty", projectCopy("no-match")));
    return;
  }
  list.forEach((p) => {
    const row = el("div", "d-row");
    const main = el("div", "d-main");
    main.appendChild(el("div", "d-name", displayProjectName(p) || t("dash.project.untitled")));
    if ((p.project_id || p.id) === "proj_example" || /example/i.test(p.name || ""))
      main.appendChild(el("span", "d-tag", dashCopy("dash.example.tag")));
    if (p.running_count) {
      const b = el("span", "d-run");
      b.appendChild(el("span", "d-run-dot"));
      b.appendChild(el("span", null, String(p.running_count)));
      b.title = t("dash.project.runningCount", p.running_count);
      main.appendChild(b);
    }
    row.appendChild(main);
    const n = p.conversation_count || 0;
    row.appendChild(el("div", "d-meta", t(n === 1 ? "dash.meta.session" : "dash.meta.sessions", n)));
    row.appendChild(el("div", "d-meta", ago(p.last_active_at || p.updated_at)));
    const open = () => {
      const id = p.project_id || p.id;
      if (id) openProject(id).catch(reportFailure);
    };
    row.onclick = open;
    ensureActivateKeys(row);
    pc.appendChild(row);
  });
  if (view.showMore) {
    const more = el(
      "button",
      "outline-btn small",
      view.loadingMore ? t("common.loading") : projectCopy("more"),
    );
    more.type = "button";
    more.id = "dash-projects-more";
    (more as HTMLButtonElement).disabled = view.loadingMore;
    more.onclick = () => {
      void loadMoreProjects();
    };
    pc.appendChild(more);
  }
}

function exampleSeedCta(): HTMLElement {
  stopExamplePoll();
  const owner = {};
  exampleOwner = owner;
  const live = () => exampleOwner === owner;
  const box = el("div", "dash-example");
  // A styled primary button: it was an unstyled native one (`.btn`).
  const btn = el("button", "solid-btn", t("dash.example.cta"));
  btn.type = "button";
  const note = el("div", "dash-example-hint", t("dash.example.hint"));
  box.appendChild(btn);
  box.appendChild(note);
  btn.onclick = () => {
    btn.disabled = true;
    btn.textContent = t("dash.example.running");
    requestExampleSeed()
      .then((st) => {
        if (live()) beginExampleRun(st);
      })
      .catch((e) => {
        btn.disabled = false;
        btn.textContent = t("dash.example.cta");
        note.textContent = t("dash.example.failed") + apiErrorText(e);
      });
  };
  readExampleSeed()
    .then((st) => {
      if (!live()) return;
      // Started from another tab: follow it here too.
      if (st.running) beginExampleRun(st);
      else if (st.seeded) box.remove();
      else if (st.error) note.textContent = t("dash.example.failed") + st.error;
    })
    .catch(() => box.remove());
  return box;
}

/** Sessions "Needs attention" already shows: the home page lists each session once. */
function attentionFrameIds(): Set<string> {
  return new Set(
    (attentionCards.value || []).map((card) => card.frameId).filter((id): id is string => !!id),
  );
}

/**
 * H-88/H-89: the sessions whose card waits on a decision. A card that only
 * reports how a turn ended (failed, stopped, finished) still keeps its session
 * out of Running and Recent, but is not "waiting on you".
 */
function decisionFrameIds(): Set<string> {
  return new Set(
    (attentionCards.value || [])
      .filter((card) => !isUnreadEnding(card))
      .map((card) => card.frameId)
      .filter((id): id is string => !!id),
  );
}

export function renderDashRecent(frames: SessionLike[]): void {
  const all = recentDashboardSessions(frames);
  const attention = attentionFrameIds();
  const running = dashRunningRows(frames);
  const runningIds = new Set(running.map((f) => f.id).filter(Boolean));
  // One place per session: a running one has its Running card, one waiting
  // for a decision its "Needs attention" card. Recent repeated both. What
  // runs is the running list's answer, not the history row's own flag.
  const recent = recentDashboardSessions(
    frames.filter((f) => !(f.id && (runningIds.has(f.id) || attention.has(f.id)))),
  );
  // G-36: a confirmed read with any session folds the welcome hero.
  if (dashFramesRead && !dashFramesFailed) noteDashSessions(all.length > 0 || running.length > 0 || attention.size > 0);
  const sc = $("#dash-sessions");
  if (!sc) return;
  sc.innerHTML = "";
  if (exampleRun) {
    sc.appendChild(exampleStatusBox(exampleRun));
    // Back on the dashboard while it still runs: keep following it.
    if (exampleRun.phase === "running") startExamplePoll();
  }
  if (dashFramesFailed) {
    const notice = el("div", "dash-empty", sessionCopy("sessionsError"));
    notice.setAttribute("role", "alert");
    const retry = el("button", "outline-btn small", sessionCopy("retry"));
    retry.type = "button";
    retry.id = "dash-sessions-retry";
    retry.onclick = () => {
      void loadDashboard().catch(() => undefined);
    };
    sc.appendChild(notice);
    sc.appendChild(retry);
  } else if (!all.length && !running.length) {
    // No session at all: the empty state and the example, unless the
    // example's own notice is already on screen.
    if (!exampleRun) {
      sc.appendChild(el("div", "dash-empty", t("dash.sessions.empty")));
      sc.appendChild(exampleSeedCta());
    }
  } else if (!recent.length) {
    // Every session is above (Running / Needs attention): not "no sessions yet".
    sc.appendChild(el("div", "dash-empty", dashCopy("dash.sessions.allAbove")));
  }
  recent.forEach((f) => {
    const row = el("div", "d-row");
    // Nothing here runs (that is Running's), whatever this older snapshot's
    // row says. A finished session and one whose last turn failed looked the
    // same here.
    // R2-21: a turn the app's restart ended is stored `failed` but is no
    // failure; its tag says "Interrupted", and the dot does not say "Failed".
    const outcome = lastTurnOutcome(f.status, f.status_reason);
    const cut = outcome?.kind === "interrupted";
    const ended = !cut && (f.status === "failed" || f.status === "done") ? f.status : "";
    const dot = el("div", ended ? "d-dot " + ended : "d-dot");
    if (ended) dot.title = dashCopy("dash.status." + ended);
    row.appendChild(dot);
    const main = el("div", "d-main");
    main.appendChild(el("div", "d-name", f.name || f.task_summary || t("session.untitled")));
    const pj = (projects.value as ProjectLike[]).find(
      (p) => (p.project_id || p.id) === f.project_id,
    );
    if (pj) main.appendChild(el("div", "d-sub", displayProjectName(pj)));
    row.appendChild(main);
    // SYNC-28: failed, stopped and blocked each say so, with an icon.
    if (outcome) {
      const tag = el("span", "d-status " + outcome.kind);
      tag.appendChild(iconEl(outcome.icon, 11));
      tag.appendChild(el("span", null, outcome.label));
      tag.title = outcome.tip;
      row.appendChild(tag);
    }
    row.appendChild(el("div", "d-meta", ago(f.updated_at)));
    const open = () => {
      if (f.id) void binds.openConversation(f.id, f.project_id);
    };
    row.onclick = open;
    ensureActivateKeys(row);
    sc.appendChild(row);
  });
}

/**
 * Under a Running card's title: the project, and the task summary when it
 * says more than the title. A session's name is often made from its summary,
 * so "summary unless equal to the name" put the session's name on the card
 * twice.
 */
export function runCardSubtitle(f: SessionLike, project?: ProjectLike | null): string {
  const name = String(f.name || "").trim();
  const summary = String(f.task_summary || "").trim();
  const repeats =
    !summary || !name || summary === name || summary.startsWith(name) || name.startsWith(summary);
  return [displayProjectName(project), repeats ? "" : summary].filter(Boolean).join(" · ");
}

/**
 * Above the Running cards when the last running read failed: what is shown is
 * the list last confirmed (and when), or, before any read succeeded, that the
 * list could not be read at all. A hidden section would say "nothing runs".
 * A status, not an alert: every failed 4 s tick paints it again, and an alert
 * would be announced again each time.
 */
function runningNotice(): HTMLElement {
  const box = el("div", "dash-empty");
  box.setAttribute("role", "status");
  box.appendChild(
    el(
      "div",
      null,
      dashRunningRead
        ? dashCopy("dash.running.stale", ago(new Date(dashRunningConfirmedAt).toISOString()))
        : dashCopy("dash.running.error"),
    ),
  );
  const retry = el("button", "outline-btn small", sessionCopy("retry"));
  retry.type = "button";
  retry.id = "dash-running-retry";
  retry.onclick = () => {
    void syncDashRunning(true);
  };
  box.appendChild(retry);
  return box;
}

/**
 * G-35: the sessions that wait on the person -- every "Needs attention" card's
 * session, and a running one waiting for approval that the attention stream
 * (newest sessions only) did not list -- each counted once.
 */
export function waitingFrameIds(attention: ReadonlySet<string>, running: readonly SessionLike[]): Set<string> {
  const ids = new Set(attention);
  for (const f of running) if (f.id && (f.awaiting_approval || f.awaiting_answer)) ids.add(f.id);
  return ids;
}

/** The header's "N waiting on you", hidden at zero. */
function paintWaitingCount(ids: ReadonlySet<string>): void {
  const node = $("#dash-waiting-count");
  if (!node) return;
  if (ids.size) {
    node.textContent = dashCopy("dash.count.waiting", ids.size);
    node.title = dashCopy("dash.count.waitingTip");
    node.classList.remove("hidden");
  } else node.classList.add("hidden");
}

export function renderDashRunning(frames: SessionLike[]): void {
  // A running session waiting for a decision is listed under "Needs
  // attention" (approve / restore), not here as well.
  const attention = attentionFrameIds();
  const running = dashRunningRows(frames).filter((f) => !(f.id && attention.has(f.id)));
  const cnt = $("#dash-running-count");
  if (cnt) {
    if (running.length) {
      cnt.textContent = dashRunningOverflow
        ? dashCopy("dash.running.countMore", running.length)
        : t("dash.running.count", running.length);
      cnt.classList.remove("hidden");
    } else cnt.classList.add("hidden");
  }
  paintWaitingCount(waitingFrameIds(decisionFrameIds(), dashRunningRows(frames)));
  const sec = $("#dash-running");
  if (!sec) return;
  sec.innerHTML = "";
  if (!running.length && !dashRunningFailed) {
    sec.classList.add("hidden");
    return;
  }
  sec.classList.remove("hidden");
  if (dashRunningFailed) sec.appendChild(runningNotice());
  running.forEach((f) => {
    // Waiting for approval with no "Needs attention" card (that stream reads
    // only the newest sessions): the card says so, as the sidebar row does.
    const awaiting = !!f.awaiting_approval || !!f.awaiting_answer;
    // H-80: the words follow what the turn waits on.
    const waitKey = f.awaiting_approval ? "" : "question.";
    const card = el("div", "run-card");
    const body = el("div", "run-body");
    const runTitle = el("div", "run-title", f.name || f.task_summary || t("session.untitled"));
    // G-36: drawn on one line; the full title stays readable on hover.
    runTitle.title = String(f.name || f.task_summary || "");
    body.appendChild(runTitle);
    // H-87: the second line is what the session is doing now -- its current
    // step, or what it waits for -- where a fixed "active now" used to be.
    const doing = runCardActivity(f);
    const step = el("div", "run-step", doing);
    step.title = doing;
    body.appendChild(step);
    const pj = (projects.value as ProjectLike[]).find(
      (p) => (p.project_id || p.id) === f.project_id,
    );
    const sub = runCardSubtitle(f, pj);
    if (sub) body.appendChild(el("div", "run-sub", sub));
    card.appendChild(body);
    const foot = el("div", "run-foot");
    const badge = el("span", awaiting ? "run-badge approval" : "run-badge");
    badge.appendChild(el("span", "run-dot"));
    badge.appendChild(el("span", null, awaiting ? approvalCopy(waitKey + "badge") : t("dash.badge.running")));
    foot.appendChild(badge);
    card.appendChild(foot);
    card.title = awaiting ? approvalCopy(waitKey + "badgeTip") : t("session.badge.runningTip");
    const open = () => {
      if (f.id) void binds.openConversation(f.id, f.project_id);
    };
    card.onclick = open;
    ensureActivateKeys(card);
    sec.appendChild(card);
  });
}

/**
 * Read the running list and repaint what depends on it. The history is the
 * expensive read (51 rows, each with its counts), so it is read again only
 * when the set of running sessions changed -- a turn that ended belongs in
 * Recent again -- or while its own last read stands failed.
 */
async function syncDashRunning(supersede: boolean): Promise<void> {
  const before = runningKey();
  const outcome = await readDashRunning(supersede);
  if (outcome === "skipped" || outcome === "dropped") return;
  const changed = outcome === "applied" && runningKey() !== before;
  renderDashRunning(_dashFrames);
  if (changed) {
    // One place per session, at once: Recent and the project badges follow
    // the new running set before the history read below lands.
    if (dashFramesRead) renderDashRecent(_dashFrames);
    renderDashProjects();
  }
  if (!changed && !(outcome === "applied" && dashFramesFailed)) return;
  const history = await readDashHistory(changed);
  if (history === "applied" || history === "failed") renderDashRecent(_dashFrames);
}

export async function refreshDashRunning(): Promise<void> {
  if (!dashboardShown()) {
    stopDashPoll();
    return;
  }
  if (typeof document.hidden === "boolean" && document.hidden) return;
  await syncDashRunning(false);
}

export function stopDashPoll(): void {
  if (_dashPoll.value) {
    clearInterval(_dashPoll.value as ReturnType<typeof setInterval>);
    _dashPoll.value = null;
  }
  stopExamplePoll();
}

/**
 * Refreshes that ride the dashboard's 4s poll besides its Running card (the
 * attention stream): one interval and one visibility listener for all of
 * them, started and stopped with the dashboard, where each feature used to
 * keep its own interval, listener and class observer.
 */
const dashPollers = new Set<() => void>();

export function onDashPoll(refresh: () => void): () => void {
  dashPollers.add(refresh);
  return () => {
    dashPollers.delete(refresh);
  };
}

function pollDashboard(): void {
  void refreshDashRunning();
  dashPollers.forEach((refresh) => refresh());
}

export function startDashPoll(): void {
  stopDashPoll();
  // loadDashboard reads the lists; the riders read now, not a tick from now.
  dashPollers.forEach((refresh) => refresh());
  _dashPoll.value = setInterval(pollDashboard, 4000);
  if (!visBound && typeof document !== "undefined") {
    visBound = true;
    document.addEventListener("visibilitychange", () => {
      if (!document.hidden && !$("#dashboard")?.classList.contains("hidden")) {
        pollDashboard();
      }
    });
  }
}

export function showDashboard(): void {
  navURL("/");
  // app.js:2695 bumps here too. Going Home was the one navigation that left
  // every parked continuation believing it still owned the view: an
  // openConversation mid-load would paint into the hidden workspace and arm a
  // resume watchdog that then exits stale on its first tick, stranding the
  // composer disabled behind a spinner nothing clears.
  beginNavigation();
  $("#workspace")?.classList.add("hidden");
  $("#dashboard")?.classList.remove("hidden");
  // Leaving a conversation releases its subscription, as switching to another
  // one does. Kept subscribed, a running session's events went on advancing
  // its resume cursor with nothing showing them; reopening it from here then
  // read a history that moved under it (deferred, so no Stop, an unlocked
  // composer and no watchdog) and resubscribed past everything it had missed.
  const leaving = currentId.value;
  if (leaving) unsub(leaving);
  currentId.value = null;
  void loadDashboard();
  startDashPoll();
}

export function showWorkspace(): void {
  stopDashPoll();
  // A debounced search still pending must not fire after navigation: it
  // would supersede the workspace's unfiltered load and paint the filtered
  // page into the hidden card.
  if (searchTimer) {
    clearTimeout(searchTimer);
    searchTimer = 0;
  }
  $("#dashboard")?.classList.add("hidden");
  $("#workspace")?.classList.remove("hidden");
  const view = $("#conv-view");
  if (view) view.classList.remove("hidden");
  syncMobileChrome(false);
}

binds.loadDashboard = loadDashboard;
binds.renderDashProjects = renderDashProjects;

/**
 * The attention stream is read on the same poll, separately: when the set of
 * sessions it lists changes, Running and Recent repaint so each session stays
 * in one place. Only a change of that set repaints (the stream assigns a new
 * array on every 4 s read).
 */
let attentionKey = "";
attentionCards.subscribe((cards) => {
  const key = (cards || [])
    .map((card) => card.frameId)
    .sort()
    .join("\u0000");
  if (key === attentionKey) return;
  attentionKey = key;
  if (!dashboardShown()) return;
  renderDashRunning(_dashFrames);
  // Before the first /frames read Recent holds the skeleton: repainting it
  // from an empty list would flash "no sessions yet" and the example.
  if (dashFramesRead) renderDashRecent(_dashFrames);
});
