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
import { askConfirm } from "../chrome/dialog";
import { branchDisplayName } from "../execution/branch";
import { workbenchT } from "../timeline/copy";
import { ApiError, api } from "./api";
import { jobsLeftCopy } from "./copy";
import { expectOwnDeletion, forgetOwnDeletion } from "./deleted";
import { clipTitle } from "./dom";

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
 * Send the deletion at `path`. False when the person chose to keep it; any other
 * refusal is thrown. `ownFrame` is the session this tab deletes, whose event is not
 * one of another window -- but only while a request is out, not while the question is.
 */
export async function sendDeletion(path: string, kind: DeletedKind, ownFrame = ""): Promise<boolean> {
  const send = async (query: string): Promise<void> => {
    if (ownFrame) expectOwnDeletion(ownFrame);
    try {
      await api(path + query, { method: "DELETE" });
    } catch (error) {
      if (ownFrame) forgetOwnDeletion(ownFrame);
      throw error;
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
