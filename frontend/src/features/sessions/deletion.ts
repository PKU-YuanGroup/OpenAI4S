/**
 * Deleting a session, a branch or a project in which remote jobs may still run.
 *
 * A deletion does not stop a remote job, and afterwards nothing in the app reaches it:
 * an ssh job goes on, and a rented sandbox goes on billing. The server refuses such a
 * deletion and says how many jobs there are and where, also on branches that are not
 * open. The person is asked once more then, and only a yes sends the deletion that
 * leaves the jobs.
 */

import { t } from "../../i18n";
import { LANG } from "../../i18n/runtime";
import { copyLookup } from "../../i18n/copy";
import { currentId, projects, sessions } from "../../stores/session";
import { askConfirm } from "../chrome/dialog";
import { branchDisplayName } from "../execution/branch";
import { workbenchT } from "../timeline/copy";
import { ApiError, api, apiErrorText } from "./api";
import { hint, hintLine } from "./chrome";
import { jobsLeftCopy, projectFilesCopy } from "./copy";
import { expectOwnDeletion, forgetOwnDeletion } from "./deleted";
import { clipTitle } from "./dom";
import type { SessionLike } from "./paging";

export type DeletedKind = "session" | "branch" | "project";

type JobPlace = {
  frame_id?: string;
  frame_name?: string | null;
  branch_id?: string;
  branch_name?: string | null;
  live_jobs?: number;
  providers?: string[];
};

/** "• Branch “longer”: 2 (ssh:lab)", with the session's name when a project goes. */
function placeLine(place: JobPlace, kind: DeletedKind): string {
  const named = { branch_id: place.branch_id, name: place.branch_name };
  const branch = clipTitle(branchDisplayName(named, place.frame_id));
  const session = clipTitle(place.frame_name || t("session.untitled"));
  const onMainLine = place.branch_id === place.frame_id;
  let where = onMainLine ? branch : jobsLeftCopy("jobsLeft.branch", branch);
  if (kind === "project")
    where = onMainLine
      ? jobsLeftCopy("jobsLeft.session", session)
      : jobsLeftCopy("jobsLeft.sessionBranch", session, branch);
  const providers = (place.providers || []).join(LANG === "zh" ? "、" : ", ");
  return jobsLeftCopy("jobsLeft.line", where, place.live_jobs, providers);
}

/** The second question, or null for a refusal that has nothing to do with jobs. */
function questionAfter(error: unknown, kind: DeletedKind): { title: string; text: string } | null {
  if (!(error instanceof ApiError)) return null;
  // The record of jobs could not be read: there may be some, and nobody can say where.
  const unread = error.code === "compute_record_unavailable";
  if (!unread && error.code !== "remote_jobs_running") return null;
  const body = (error.body || {}) as { live_jobs?: number; places?: JobPlace[] };
  const live = body.live_jobs || 0;
  const places = body.places || [];
  const lines = places.map((place) => placeLine(place, kind));
  // Sessions of other people, which only the server may count, or a very long list.
  const unlisted = live - places.reduce((sum, place) => sum + (place.live_jobs || 0), 0);
  if (unlisted > 0) lines.push(jobsLeftCopy("jobsLeft.unlisted", unlisted));
  const panel = [t("dock.tab.timeline"), workbenchT("wb.details"), t("timeline.panel.compute")];
  return {
    title: unread
      ? jobsLeftCopy("jobsLeft.unread")
      : jobsLeftCopy(live === 1 ? "jobsLeft.one" : "jobsLeft.many", live),
    text: [
      jobsLeftCopy("jobsLeft.goesOn." + kind),
      lines.join("\n"),
      jobsLeftCopy("jobsLeft.stop." + kind, panel.join(" → ")),
    ]
      .filter(Boolean)
      .join("\n\n"),
  };
}

/**
 * Before it deletes a linked project, or a session of one, the server saves the
 * local history into the folder once more, and keeps both when it cannot.
 * Unlinking the folder drops that save. A project with no folder can get the same
 * refusal, while another project's folder does not answer: it has nothing to unlink.
 */
export function deletionRefusalText(kind: "project" | "session", projectId: string | null, error: unknown): string {
  const detail = apiErrorText(error);
  const unsaved = (error as { code?: unknown } | null)?.code === "project_history_save_failed";
  const linked = (projects.value as Array<{ project_id?: string; id?: string; folder_path?: string | null }>).some(
    (p) => (p.project_id || p.id) === projectId && p.folder_path,
  );
  const words = kind === "project" ? "deleteHistoryUnsaved" : "deleteSessionHistoryUnsaved";
  return t("toast.deleteFailed", unsaved && linked ? projectFilesCopy(words, detail) : detail);
}

const deletingT = copyLookup({
  zh: { deleting: "正在删除会话「{0}」…" },
  en: { deleting: "Deleting the session “{0}”…" },
});

/** Most deletions are answered sooner, and a line that comes and goes at once is noise. */
export const DELETING_HINT_MS = 1000;

/** Say that `fid` is being deleted, if that takes a while; the function that it returns takes the line away. */
function sayWhileDeleting(fid: string): () => void {
  const open = currentId.value;
  let line: ChildNode | null = null;
  const timer = setTimeout(() => {
    // Not over what is said in a session that was opened meanwhile.
    if (currentId.value !== open) return;
    const row = (sessions.value as SessionLike[]).find((f) => f.id === fid);
    hint(deletingT("deleting", clipTitle(row?.name || row?.task_summary || t("session.untitled"))), false, true);
    line = hintLine();
  }, DELETING_HINT_MS);
  return () => {
    clearTimeout(timer);
    if (line && hintLine() === line) hint("");
  };
}

/**
 * Send the deletion at `path`. False when the person chose to keep it; any other
 * refusal is thrown. `own` is the session or project this tab deletes, whose events
 * are not those of another window -- but only while a request is out, not while the
 * question is.
 */
export async function sendDeletion(path: string, kind: DeletedKind, own = ""): Promise<boolean> {
  const send = async (query: string): Promise<void> => {
    if (own) expectOwnDeletion(own);
    // A project is deleted from a dialog, whose button waits meanwhile.
    const answered = kind === "session" ? sayWhileDeleting(own) : null;
    try {
      await api(path + query, { method: "DELETE" });
    } catch (error) {
      if (own) forgetOwnDeletion(own);
      throw error;
    } finally {
      answered?.();
    }
  };
  try {
    await send("");
  } catch (error) {
    const question = questionAfter(error, kind);
    if (!question) throw error;
    const leave = await askConfirm(question.text, {
      title: question.title,
      danger: true,
      okLabel: jobsLeftCopy("jobsLeft.delete"),
      cancelLabel: jobsLeftCopy("jobsLeft.keep." + kind),
    });
    if (!leave) return false;
    await send("?leave_remote_jobs=1");
  }
  return true;
}
