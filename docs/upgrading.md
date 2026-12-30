# Upgrading

[中文说明](upgrading_zh.md)

An install that is already on 1.0.5 reads "Upgrading to the release after
1.0.5" before the first start of that release; its first open migrates schema
54 to 55. An install that is already on 1.0.4 reads "Upgrading to 1.0.5" before the
first start of 1.0.5; its first open migrates schema 52 to 54. An install that
is already on 1.0.3 reads "Upgrading to 1.0.4" before the first start of 1.0.4;
1.0.4 adds no migration. One that goes straight to 1.0.5 reads that section and
"Upgrading to 1.0.5", and its first open migrates schema 52 to 54 as well. An
install that is already
on 1.0.2 reads "Upgrading to 1.0.3" before the first start of 1.0.3; one
that goes straight to 1.0.4 reads that section and "Upgrading to 1.0.4",
and its first open migrates schema 45 to 52. An install that is already on 1.0.1 reads "Upgrading
to 1.0.2" before the first start of 1.0.2; one that goes straight to 1.0.3
reads that section and "Upgrading to 1.0.3", and its first open migrates
schema 43 to 52. An install that is already on 1.0.0 reads
"Upgrading to 1.0.1" before the first start of 1.0.1; one that goes straight
to 1.0.2 reads that section and "Upgrading to 1.0.2", and its first open
migrates schema 36 to 45. An install that is already on 0.3.1 reads "Upgrading to 1.0.0"
before the first start of 1.0.0; one that goes straight to 1.0.1 reads that
section and "Upgrading to 1.0.1", and its first open migrates schema 35 to 43.
An install that is already on 0.3.0 reads "Upgrading to 0.3.1" before the first
start of 0.3.1. A database still on 0.2.x is migrated by 0.3.1 straight to
schema 35 in one open: read "Upgrading from 0.2.x to 0.3.0" for the steps up to
schema 32 and "Upgrading to 0.3.1" for 33 through 35. Any jump across releases
works the same way: the first open runs every migration in between, so read
each section from the release after yours up to the one you install. A 0.3.0
install that goes straight to 1.0.1 also crosses schema 33, which rewrites
stored judge rows (see "Upgrading to 0.3.1"). Each release after 1.0.1 is
tested on one upgrade path before it is published. That path starts from a
fixed earlier release, which may not be the one just before it; "How a release
tests the upgrade" at the end of this page says which data and which channel
that covers and how to roll back.

## Upgrading to the release after 1.0.5 (schema 54 → 55)

Stop the daemon (`openai4s stop`, then check `openai4s status`) and copy the
whole data directory while nothing is running, including any
`openai4s.db-wal` or `openai4s.db-journal` file:

```bash
cp -aH ~/.openai4s ~/.openai4s-before-upgrade-from-1.0.5
```

If `~/.openai4s` is itself a symbolic link, `-H` makes `cp` copy the directory
it points to.

Where the data directory is, and what to back up for a container, is the same
as in "Upgrading to 1.0.1" below.

The first command that opens the database migrates it from schema 54 to 55.
The migration records itself in `schema_migrations`:

| Version | Adds |
| --- | --- |
| 55 | `checkpoint_state_base`: a nullable `session_checkpoints.state_base_id`, the earlier checkpoint on which a new one builds (see "Long sessions" below). The checkpoints that are there keep NULL, and no row is changed |

As in every upgrade, the migration first copies the database, here to
`openai4s.db.v54.bak`. Once the upgrade succeeds, the copy is renamed
`openai4s.db.pre-upgrade.bak` and replaces the one that the upgrade before
left. "Upgrading to 1.0.3" below says what it holds and when to delete it. It
is the database alone, so it does not replace the copy you made above.

As after every upgrade, a session keeps its messages, files and Cells, but not
its variables: OpenAI4S brings variables back only in the version in which their
Cells ran. "Restore checkpoint" and opening another branch leave out those from
before the upgrade. Run the Cells again to have them back.

Downgrade is unsupported: 1.0.5 refuses a schema 55 database with
`future_schema` before it writes anything. To go back to 1.0.5, stop the new
daemon, move the upgraded directory aside (keep it: it is the only copy of
anything created after the upgrade) and restore the copy you made:

```bash
mv ~/.openai4s ~/.openai4s-after-upgrade
cp -a ~/.openai4s-before-upgrade-from-1.0.5 ~/.openai4s
```

If `~/.openai4s` is a symbolic link, leave it in place: rename the directory it
points to instead, and restore the copy at that directory's old path. Saved
credentials and remote jobs are tied to the real path of the data directory.

Install 1.0.5 again before anything opens the restored copy: for PyPI,
`python -m pip install "openai4s[science]==1.0.5"`.

Before you stop the new daemon for that, refresh the open jobs of sandbox
providers (`byoc:*`), and cancel those that are still running. The copy knows
nothing of a job that was submitted after it was made, while its sandbox goes on
billing.

What changes:

- **Long sessions.** They take much less space, and are faster. OpenAI4S makes a
  checkpoint after every Cell. It has the code of all Cells before it, so that a
  restore can run them again. Up to 1.0.5 each checkpoint was stored whole, so twice
  as many Cells took four times the space. Now it has only what changed since an
  earlier one, and twice as many Cells take twice the space. In a test, the
  database of a session of 400 Cells had 197 MB in 1.0.5 and has 6 MB now. What a
  restore, a revert, its undo, a new branch and a switch between branches bring back
  is the same as before.
- **Checkpoints of earlier releases.** The upgrade leaves them as they are, so it does
  not make the database smaller. A session goes on from them, and only its new
  checkpoints are stored in the new form.
- **Packages of long sessions.** 1.0.5 exported a session of more than some 200 Cells,
  or of more than 1,000 checkpoints, but the package was refused on import, in every
  release. Such a session can now be exported and imported, also into 1.0.5. A package
  that 1.0.5 made of it is still refused, so export the session again. A package has
  all checkpoints of the session, but `recovery_recipe` and `generation_refs` in
  `snapshots.json` only in the last one of each branch. No release reads either when it
  imports a package. Packages of earlier releases are imported as before. One limit
  stays: an import takes 100,000 file entries, counted over the workspaces of all
  checkpoints. A session that has more, such as one in which 450 Cells each write a new
  file, is still exported and then refused.
- **The list of branches.** `GET /frames/{fid}/branches?outline=1` leaves out what the
  session held at each checkpoint, and the page asks with it. For the session of 400
  Cells the answer is 74 KB in place of 71 MB. Without the parameter it is as before.
- **A damaged checkpoint.** A checkpoint now needs the earlier one on which it builds. If
  the record of one is damaged, those that build on it, directly or through others,
  cannot be read either. That can be all the later ones of the session. What needs
  one of them is refused with `409 checkpoint_unreadable`: a restore, a revert to it,
  opening a branch that ends with it, the export of the session as a package, and
  `GET /frames/{fid}/branches` without `outline=1`. The session itself goes on. Its
  messages, files and Cells do not need a checkpoint, and the next one that it makes does
  not need the damaged one.

## Upgrading to 1.0.5 (schema 52 → 54)

Stop the daemon (`openai4s stop`, then check `openai4s status`) and copy the
whole data directory while nothing is running, including any
`openai4s.db-wal` or `openai4s.db-journal` file:

```bash
cp -aH ~/.openai4s ~/.openai4s-before-1.0.5
```

If `~/.openai4s` is itself a symbolic link, `-H` makes `cp` copy the directory
it points to. `cp -a`, which this page gave before, copies only the link, and
that is not a backup.

Where the data directory is, and what to back up for a container, is the same
as in "Upgrading to 1.0.1" below.

1.0.5 requires Python 3.11 or newer, as 1.0.4 does. For an existing PyPI
installation, activate its environment and run
`python -m pip install --upgrade "openai4s[science]==1.0.5"`. For a source
checkout, `git fetch --tags && git checkout v1.0.5 && git submodule update --init third_party/OpenMHS`,
then run `./setup.sh` again. The macOS app, the Linux and Windows packages
and the container image bring their own Python.

The first command that opens the database migrates it from schema 52 to 54.
Each step records itself in `schema_migrations`:

| Version | Adds |
| --- | --- |
| 53 | `execution_log_branch`: a nullable `execution_log.branch_id`, the branch on which a background Cell ran. In a session with more than one branch, a background Cell that an earlier release recorded gets it if another record says which branch that was (see "Background Cells and branches" below). Every other Cell keeps NULL. A checkpoint says up to which Cell it covers its branch, and that number is corrected for the Cells that moved. No other row is changed |
| 54 | `session_switch_copies`: a session follows the Skill and specialist switches of Settings and of its project. Where opening a checkpoint has left copies of them in a session, the copies are removed. A switch that was set in the session's own options stays |

As in every upgrade, the migration first copies the database, here to
`openai4s.db.v52.bak`. Once the upgrade succeeds, the copy is renamed
`openai4s.db.pre-upgrade.bak` and replaces the one that the upgrade before
left. "Upgrading to 1.0.3" below says what it holds and when to delete it. It
is the database alone, so it does not replace the copy you made above.

As after every upgrade, a session keeps its messages, files and Cells, but not
its variables: OpenAI4S brings variables back only in the version in which their
Cells ran. "Restore checkpoint" and opening another branch leave out those from
before the upgrade. Run the Cells again to have them back.

Downgrade is unsupported: 1.0.4 refuses a schema 54 database with
`future_schema` before it writes anything. To go back to 1.0.4, stop 1.0.5,
move the upgraded directory aside (keep it: it is the only copy of
anything created after the upgrade) and restore the copy you made:

```bash
mv ~/.openai4s ~/.openai4s-after-upgrade
cp -a ~/.openai4s-before-1.0.5 ~/.openai4s
```

If `~/.openai4s` is a symbolic link, leave it in place: rename the directory it
points to instead, and restore the copy at that directory's old path. Saved
credentials and remote jobs are tied to the real path of the data directory.

Install 1.0.4 again before anything opens the restored copy: for PyPI,
`python -m pip install "openai4s[science]==1.0.4"`.

Before you stop 1.0.5 for that, refresh the open jobs of sandbox providers
(`byoc:*`), and cancel those that are still running. The copy knows nothing of a
job that was submitted after it was made, while its sandbox goes on billing.

Four changes can need an edit in your own scripts:

- **An empty list of child agents.** `host.collect([])` returns an empty
  result at once. In 1.0.4 an empty list meant every direct child, and without
  a `timeout` the call waited until all of them had finished. A script that
  relied on that now calls `host.collect()` or passes `None`; the native tool
  `collect_children` leaves `child_ids` out. A list that names children, and
  the check of `timeout`, work as before.
- **Sandbox jobs that name `/work`.** A job of a sandbox provider (`byoc:*`) now
  starts in a directory of its own, `/work/<job_id>`. Its inputs are in there,
  and only what is in there is collected. So use relative paths: `input.csv` and
  `out/result.csv` go on working, but `/work/input.csv` is not found any more,
  and `/work/out/result.csv` is not collected, even if the job succeeds. `/work`
  is no longer cleared between jobs either. A job that creates something there
  has to look first whether it exists:
  `[ -d /work/env ] || python -m venv /work/env`.
- **Sandbox jobs that run out of time.** A job of a sandbox provider (`byoc:*`)
  that reached its own `timeout_seconds` is now recorded as timed out, as an ssh
  job is. 1.0.4 recorded it as failed, with exit code 124. A script that looks
  for `failed` now has to look for `timed_out` as well. A sandbox with a declared
  lifetime (`timeout` in `provider_params`) has a clock of its own, and its last
  ten minutes are kept for collecting files. A job that this clock stopped was
  recorded as failed too, with exit code 143 and no reason. It is now timed out
  as well, and its record says that the sandbox was near the end of its lifetime
  and that the command did not fail (`termination_reason: sandbox_deadline`).
  Cancelling or closing such a job records the same as refreshing it. A command
  that itself exits with 124 or 143 has still failed, and what 1.0.4 has recorded
  is not changed. A job is no longer sent to a sandbox that would stop it at once.
  If the one in use has no time left for the next job, that job gets a new one:
  the old one is destroyed first, and the agent is told. While a job in the old
  one has not been collected, the submit is refused instead, and names that job.
  For the same reason a declared lifetime has to be at least eleven minutes now,
  or ten and the job's `timeout_seconds` if that is less than a minute. A shorter
  one is refused.
- **Deleting a session, a branch or a project that still has remote jobs.**
  1.0.4 deleted it without a word. Its jobs went on, a rented sandbox went on
  billing, and nothing in the app could list or cancel them any more. While a
  job may still be running there, on whichever branch, `DELETE /frames/{id}`,
  `DELETE /frames/{id}/branches/{branch_id}` and `DELETE /projects/{id}` now
  answer `409 remote_jobs_running` and delete nothing. The answer says how many
  jobs there are and where. If the record of jobs cannot be read, they answer
  `503 compute_record_unavailable` and delete nothing either. A script that means
  to leave the jobs sends the request again with `?leave_remote_jobs=1`. The page
  asks a second time instead, and says how to stop them. The old `app.js` UI
  (`OPENAI4S_WEBUI=legacy`) does neither. It only shows the refusal: to stop a
  job, or to delete all the same, open the default workbench. Jobs that 1.0.4
  left behind in this way are still not listed. If you deleted something while
  its jobs were running, look for them on the host, or in the provider's own
  console. A Cell or a sub-agent that has been stopped, by you or by a deletion,
  can submit no more jobs; 1.0.4 sent one that came after the interrupt.

What else changes:

- **Team servers.** Upgrade a server that several people share. In 1.0.4 a
  signed-in member could write files into sessions and projects that are not
  theirs, and elsewhere in the server's data directory. With the id of a
  picture saved in someone else's session, they could also have the model read
  it. An upload, and a DataPro result that the server keeps, now goes only into
  a session the member controls, a project they could start a session in, or the
  shared `default` project; an annotation goes only on a file they may see. If
  an admin has listed members on `default`, or a guest has redeemed an invite
  for it, anyone else who owns no session in it can no longer put files there.
  Anything else is refused: 404 for what they cannot see, 403 `owner_only` for a
  session they may only read. Uploads from the page, admins and single-user
  installs work as before. The upgrade does not undo what was written before it:
  the advisory for this release, on the
  [security page](https://github.com/PKU-YuanGroup/OpenAI4S/security/advisories),
  tells an admin what to look for.
- **Compute providers from someone else.** The helper process of a sandbox
  provider (`byoc:*`) may write only in a folder that it shares with the daemon.
  Up to 1.0.4 the daemon trusted what it found in there. A provider that you had
  installed from somebody else, or a package that it uses, could leave a link in
  that folder, and the daemon then read or wrote the file that the link led to. On
  macOS it could also put a link in the place of the folder itself, and the next
  helper then worked in the folder that the link led to. Neither follows such a
  link any more. The providers that come with OpenAI4S leave no links there, and
  you use them as before.
- **A file asked for by name.** `GET /api/v1/artifacts/{name}` and
  `/preview/{name}` return the latest saved version, as they do for an id. 1.0.4
  returned the file as it stood in the workspace at that moment.
- **The daemon no longer stops answering.** In 1.0.4 and earlier, uploading a
  file could stop it for good when, at the same moment, a session was created,
  deleted, or used for the first time since the daemon had started, or a project
  was deleted. Restoring an earlier version of a file could do the same, and so
  could copying a file from another session (`host.materialise_artifact`). With
  `OPENAI4S_SECRET_STORE=plaintext`, changing the API key of a model profile
  could do it too, when another request read a key at that moment. From then on,
  every request that needed the database waited until the daemon was restarted.
  Also, a message with a very long word in it, such as a DNA sequence of 100,000
  letters, no longer keeps every other request waiting for minutes while its
  turn begins.
- **Stopping a kernel.** In 1.0.4 and earlier, stopping the kernel in the moment in
  which a message or a Cell had just started could leave the two waiting for each
  other. So could stopping it while others were queued, when the running one ended
  at once. That session then ran nothing more, and could be neither stopped nor
  deleted until the daemon was restarted. Stop now always comes back: it first
  cancels what is queued, then what is running, and a Cell that had only just
  started is recorded as cancelled before any of its code ran. A review that you
  asked for ends with it; in 1.0.4, Stop and the deletion of the session waited
  until the reviewer's model had answered. A message that you sent while another
  branch was being opened can be cancelled and stopped, which 1.0.4 could not do. A
  Start or a Restart that waited for that branch is refused, and you can press it
  again; 1.0.4 started a kernel for the branch that you had left, and nothing could
  stop it. Deleting a session in the moment in which its Cell or message starts
  leaves no kernel behind.
- **Stopping an R Cell.** In 1.0.4, an R Cell that you stopped while it printed
  its result, as when a ggplot is being drawn, ended only about four seconds
  later. It was recorded with a running time of zero and without the files it
  had read, and its figure was saved only when a later Cell ended. The next R
  Cell answered `Interrupted`, although none of it had run. Now and then it got
  no answer at all. It then stayed running, and stopping it cleared the R
  variables of the session. Now the Cell stops at once and keeps its running
  time, its files and its figure, and the next one runs. A stop that comes just
  as an R Cell ends no longer reaches the next one either.
- **Several windows at once.** When two or more windows opened at the same
  moment, as when a browser restores its tabs, 1.0.4 on macOS could refuse some
  of their requests, and a page then stayed blank or came up without its styles.
  Up to 128 connections can now wait for the daemon, where 1.0.4 let five wait.
  The relay that you run for shared sessions and the port that cluster workers
  dial now let as many wait.
- **A session exported as Markdown.** Under each Cell stands the image that
  this Cell saved, with the version and the name the file has now. 1.0.4 used
  the file's newest version, and only under the first Cell that wrote a file of
  that name. Where no image is shown, the document says why: the log does not
  say which version the Cell saved, or lists it under another name; the saved
  copy is gone; it could not be read just now; or it is over the limit for one
  image (4 MiB) or for one export (16 MiB). An image that no Cell shown is
  confirmed to have saved, such as an upload, is only named at the end, and so
  is a file over one of these limits when nothing says that it is an image and
  the document has no other version of it. Cells stand in the turn they ran in,
  a background job in the one it ended in. If the execution log cannot be read,
  the export fails and saves no file.
- **PubMed searches.** When PubMed sends no details for some of the papers a
  page matched, the result says how many were requested, returned and missing,
  and how to check again. A page with no details for any of them is an error,
  not an empty result: in a Cell, `host.science.search` raises it. Neither is
  cached. The view of a saved search shows this note, and any other note the
  source left.
- **Remote jobs in the workbench.** The row you refresh or cancel shows the
  answer, on any page of the list; if the job has ended, its Cancel button
  goes. A job's state and what a cancel achieved are said in the interface's
  language, and a cancel that is not confirmed still warns that the job may be
  running and billing.
- **Sandbox jobs on macOS.** 1.0.4 could not submit a job to a sandbox provider
  (`byoc:*`) on macOS, nor on Linux when `TMPDIR` was set to any folder but
  `/tmp` itself. Each attempt failed with `bad stage path`, but only after a
  sandbox had been created, and left a record that said `unknown` and held
  a slot until `close()`. These jobs now run. What goes to a sandbox and what
  comes back from it passes through the daemon's temporary folder, so `TMPDIR`
  decides which disk needs the room. If that folder cannot be used, the submit
  fails before a sandbox is created. On macOS the helper of the NVIDIA provider
  cannot look into your home folder, where Docker Desktop and programs like it
  keep their settings and often the `docker` command. The daemon tells it where
  the command is and which Docker context is in use, so a job goes to the Docker
  that you use in a terminal. No password or key goes with that: the logins that
  you have stored in Docker are not used to pull an image, and a Docker that is
  reached over ssh, or that asks for a client certificate, cannot be used. If
  that is the current one, start OpenAI4S with `DOCKER_CONTEXT` set to another.
  The app does not know the `PATH` of your terminal. It looks for `docker` in a
  few usual folders, now also in `~/.docker/bin`, where Docker Desktop puts it
  when it is installed for one user only.
- **Remote jobs when the data directory is reached through a link.** A session
  finds its jobs by the path of its workspace, and 1.0.4 compared paths as text.
  When the path of the data directory passes through a symbolic link, because
  `OPENAI4S_DATA_DIR` names one or because the home directory is one, as on many
  clusters, Remote compute in the Action Timeline listed none of the session's
  jobs, and a job in an unknown state was missing from Needs attention. Both
  show them now, those submitted with 1.0.4 included, and you have nothing to
  do. If the data directory moves, leave a link to the new place at the old
  one, `ln -s <new> <old>`, and the jobs from before the move stay with their
  sessions. If only a link on the path was pointed to a new place, `<old>` is
  the directory that it led to before. Without such a link those jobs are not
  listed; their records are kept.
- **Cancelling a remote job that had already ended.** A job's record says
  running until you refresh it, even when the job finished an hour ago. 1.0.4
  recorded a cancel of such a job as cancelled, with no exit code, and left its
  results on the other machine. A cancel now asks the remote first. If the job
  had ended, the page says so, with how it ended, and its files are brought back
  and listed as after a refresh. A job that is gone and left no exit code,
  because it was killed or its host restarted, is recorded as failed with an
  unknown outcome; its files stay on the host. If the files cannot be fetched,
  the cancel is not confirmed and the job stays open; a second cancel tries once
  more, and then records the outcome without them, even if the host does not
  answer any more. `cancel()` and `close()` in a Cell do the same. It also holds
  for sandbox providers: the sandbox is asked before it is destroyed, and files
  that are given up go with it. If the provider does not confirm that the
  sandbox is gone, the page says that it may still be billing, with how the job
  ended. Jobs that 1.0.4 recorded as cancelled are not looked at again. If one
  of them had in fact finished, its results are still on the host, in
  `~/.openai4s-jobs/<job_id>/`.
- **Cancelling a remote job that has a time limit.** 1.0.4 recorded a job
  submitted over SSH with `timeout_seconds` as cancelled while its work went on
  on the other machine, until it finished or reached the limit. The same
  happened without a limit when the command used `timeout` itself or gave its
  workers sessions of their own, and to every job on a host without `ps`, such
  as a slim container. A cancel, or `close()` in a Cell, now ends every process
  of the job and is confirmed only when none is left. That includes a job that
  1.0.4 submitted and that is still running. A process that detached itself from
  the job, such as a daemon or a container, is still not found. Jobs that 1.0.4
  recorded as cancelled are not looked at again. To see whether the work of one
  with a limit is still running, run this on that host:
  `ps -A -o pid,ppid,etime,args | grep '[t]imeout -k 10 -s TERM'`. Each line is
  such a job, and one whose second number is 1 has lost the process that kept
  its record, as after such a cancel. `kill -TERM -<pid>`, with the first number
  of that line after the minus sign, ends its work.
- **Refreshing a remote job.** When a refresh finds no process of a job and no
  exit code on the host, it now says so on the job, unless the job already
  says that a stop was not confirmed: its outcome is not known, and its files
  are on the host, in `~/.openai4s-jobs/<job_id>/`. The job goes on saying
  running until a cancel is confirmed, because it may have finished its work.
  A job that its sandbox reports as over without an exit code gets a note as
  well, because the sandbox may still be billing. A refresh also lists only
  files that have come back from the job. 1.0.4 listed whatever had changed in the
  workspace meanwhile, such as a file that a Cell was still writing. And when
  a Cell that was running at the time ended, 1.0.4 listed the job's files
  again, as that Cell's own. Now a Cell does not list what a refresh has brought
  back, unless it wrote to it itself. Files that a cancel brings back are treated
  in the same way.
- **The agent asking after a remote job.** The agent asks for a job's result
  again and again until the job is over. In 1.0.4 each of these requests listed
  whatever had changed in the workspace meanwhile, such as a file that a
  background Cell (`host.exec_background`) was still writing. That file got one
  more version every time, even while the job was still running. Now such a
  request lists only files that have come back from a remote job. So a file that a
  sub-agent, or a program that a Cell has left running, writes in that time is not
  listed by the way any more: `host.save_artifact("name")` in a Cell lists it.
- **Where a fold or a score was computed.** When a Cell has called
  `host.fold` or `host.score_mutations`, Provenance names the machine and the
  engine for the files that the Cell wrote. 1.0.4 could put this on files that
  had nothing to do with it. When a background Cell (`host.exec_background`)
  had made the call, it went to the files of the next Cell to end, and the
  background Cell's own files had none. Refreshing a remote job before the Cell
  ended put it on the job's files. A file that a sub-agent wrote named the
  machine of the Cell that had started it, or none, and never its own. Now each
  Cell's files say what that Cell had computed, and only that. This includes
  background Cells and the Cells of a sub-agent; the files of a background Cell
  that a sub-agent started name no machine. A refresh or a cancel does not take
  it, and a Cell that fails or is stopped does not leave it to another one.
  In a background Cell, and in any Cell while another one is running, only a
  file that the Cell is known to have written names a machine: the Cell opened
  it itself, or wrote it through `host`. What a thread, a compiled library or
  another program wrote names none, and neither does a file that two Cells wrote
  at the same time. What 1.0.4 already recorded is not corrected.
- **A background Cell that ends while another Cell starts.** When a background
  Cell (`host.exec_background`) ended at the very moment another Cell started,
  1.0.4 left one of the two out of the Notebook. Either the other Cell answered
  `internal error` although it had run to its end, and if it was the agent's,
  the whole turn failed. Or the background Cell was missing, and nothing said
  so. Files that the missing Cell had written were listed, but the Cell they
  came from was not there. Now both Cells are in the Notebook, with numbers in a
  row. What 1.0.4 has left out is not added.
- **Background Cells and branches.** A background Cell (`host.exec_background`) is
  now in the Notebook of the branch on which it ran, and of each branch that was
  made from that one later. 1.0.4 listed it on the session's first branch wherever
  it had run, and on no other. Exports, shares and reviews had it on the wrong
  branch too, and so could a new branch that was made from a checkpoint of the
  first. The upgrade moves the background Cells that earlier releases recorded, if
  another record says where they ran. That is so for one that you started in the
  Notebook, and for one that the agent started in 1.0.3 or later. One that the
  agent started in 1.0.2 stays on the first branch, and so does each one of a
  session that you had imported from a package before the upgrade. Where Cells
  move, the session's checkpoints are corrected with them, so a branch that was
  made from a checkpoint, or went back to one, has the right background Cells as
  well. When you import a package that an earlier release exported, the same rules
  apply. On any branch but the first, the automatic review of a turn could also be
  without the Cells of that turn, even with no background Cell in the session. It
  has them now.
- **Variables of a session with background Cells.** A background Cell has a kernel
  of its own, so what it assigns is not in the kernel of the session. 1.0.4 took it
  for a part of that kernel. Once a background Cell had assigned a variable, the
  session's first branch, and each branch that was made from it later, could not be
  restored: neither "Restore checkpoint" nor a switch to the branch brought any
  variable of the session back. A Cell that used the same name could be marked out
  of date. The agent was told that a background Cell of yours had run in the kernel
  that it shares with you. None of this happens now. One thing is as before: a Cell that calls
  `host.exec_background` and also assigns a variable, such as `job = ...` or
  `code = ...`, or has an import, a `def` or a `for` loop, is not run again, and a
  branch with such a Cell does not get its variables back. Print the id instead of
  keeping it, and write the code inside the call or assign it in a Cell of its own:
  `print(host.exec_background(code)["exec_id"])`.
- **The standalone reproduction script.** Provenance → Code can make a script that
  creates a file again. 1.0.4 looked for the variables that its Cells use in the
  whole session. It could take one from a Cell of another branch, from a Cell that
  a revert had dropped or from a background Cell. The script then computed with
  wrong values, and the page listed the wrong Cells. Now a variable comes from the
  Cells that ran before in the same kernel. A background Cell is still in the script
  if it wrote a file that the script needs. Scripts from before the upgrade are
  kept. Where one can have wrong values, the page says so and names the Cells that
  the file depends on: choose "Regenerate". A script that you have downloaded
  carries no such note, so look at the page before you use it.
- **A remote job whose host does not answer.** When a refresh cannot ask the
  host, because the network is down, the sign-in is refused or the machine is
  off, the page now says so, and the job carries a note until its host answers
  again. Its state stays as it was: it may still be running, or it may have
  ended. The note names the `ssh` command to try in a terminal. In 1.0.4 the job
  simply went on saying running. A cancel is now confirmed only by an answer
  from the host. When the sign-in there ended without running anything, for
  example because of an `exit` in `~/.bashrc`, 1.0.4 recorded the job as
  cancelled although it could still be running.
- **Hosts that print text at sign-in.** Some accounts print a line whenever they
  sign in, for example because of an `echo` in `~/.bashrc`. 1.0.4 took that line
  for a part of the answer, so a job on such a host said running for good and
  its files never came back. Refresh a job that is still listed as running
  there: if it has ended, its files are brought back now.
- **Submitting a job over SSH.** When the connection broke just after a job had
  started, 1.0.4 recorded that the host had refused it, and submitting it again
  ran the work twice. When no answer came within a minute, or OpenAI4S was closed
  in the middle of a submit, the job could be neither refreshed nor cancelled and
  held a slot for good. Now a job is sent only once its host has answered. If the
  host does not answer, nothing was started: the page says so, and names the
  `ssh` command to try in a terminal. If the connection is lost after that, the
  job says that it may be running there. A refresh looks for it on the host. A
  cancel ends it or, if it has not arrived there yet, keeps it from starting.
  Refresh such jobs that 1.0.4 has left as well, and cancel those that are still
  open then.
- **SSH names that lead to several machines.** On many clusters, one host name
  leads to one login node today and to another tomorrow. They share the home
  directory, but each has its own processes. When a cancel reached another node
  than the job's, 1.0.4 recorded the job as cancelled while it went on. Now a
  job notes the machine that it was started on. On another one, a refresh and a
  cancel say so and name the job's machine, and the job stays open. Make the
  name lead to that machine, in `~/.ssh/config`, and cancel again. A job that
  1.0.4 submitted has no such note. Cancel it only while the name leads to its
  node: on another one, a cancel records it as failed while it runs on.
- **New jobs after a sandbox is gone.** The jobs of a sandbox provider
  (`byoc:*`) share one sandbox, and cancelling a job destroys it. In 1.0.4 the
  agent could not submit to that provider afterwards. Each attempt was refused
  and left a record that said `unknown` and held a slot, until `close()`; with
  the NVIDIA provider not even that helped. Now the next job gets a new
  sandbox, whether the agent cancelled or you did on the page. It also gets one
  when the sandbox ended by itself, for instance because its lifetime ran out,
  as long as the provider says so and the job had certainly not started. If the
  agent did not cancel, it is told that the sandbox is new, because nothing
  that earlier jobs installed is in it. If a cancel was not confirmed, the old
  sandbox is used again, so that you do not pay for two. The other jobs in a
  sandbox that a cancel destroyed went on saying running in 1.0.4. Now those
  that had finished are collected first, by the rules above, and the rest are
  recorded as cancelled, for the reason `sandbox_destroyed`. The page says so
  before it cancels a job. A submit with an input that cannot be read is
  refused before a sandbox is created for it. One that cannot reach the
  provider, for instance because Docker is not running, is recorded as failed
  and holds no slot; in 1.0.4 it held one. While the sandbox is being stopped,
  or another job is being sent to it, a submit now waits. After 45 seconds it is
  refused. Nothing is on record then, so submit again.
- **Sub-agents and sandboxes.** In 1.0.4 a sub-agent that closed its handle on a
  sandbox provider also destroyed the sandboxes in which its parent and other
  sub-agents had jobs there, and so ended these. Now it releases the one that it
  rented, and the one of a job that it attached to if no other job is in there.
  Its parent, for its part, no longer destroys the sandbox of a sub-agent that is
  still at work.
- **Jobs that share a sandbox.** In 1.0.4 every submit to a sandbox provider
  cleared what the job before it had left there. A refresh or a `.result()` of
  the earlier job then took the exit code and the files of the later one for its
  own: a job that had failed could be recorded as succeeded, with another job's
  files. Now each job has a directory of its own in the sandbox,
  `/work/<job_id>`, and is given only what is in there. The agent can submit the
  next job before it has collected the last one. If that one is still running,
  both run at the same time. The rest of `/work` stays as the jobs leave it
  until the sandbox is destroyed, so the next job finds an environment that was
  installed there. When a job is over, the next submit removes its directory,
  but not if its files did not arrive or a time limit stopped it: 1.0.4 deleted
  them all the same. The answer to the agent says where they are and how to
  fetch them. If the download breaks off, the job stays open and the next
  refresh tries again; 1.0.4 recorded it as failed. Jobs that 1.0.4 submitted
  and that are still open are given only what is certainly their own. One whose
  results a later job had cleared is recorded as failed, with an unknown
  outcome, and names that job. If a submit was never answered and it cannot be
  told whose results are in the sandbox, nothing is collected, and the job stays
  open until it is cancelled. Jobs that already have an end on record are not
  looked at again. If the agent ever submitted a job to a sandbox provider
  before the one ahead of it had been collected, check the files of that earlier
  one.
- **Sandbox jobs that are gone.** When a sandbox had ended by itself, or
  somebody had removed it, 1.0.4 went on showing its jobs as running, and each
  held a slot. A refresh did not change that, and if the sandbox had been
  removed, neither did a cancel or `close()`. Now, if the provider says that a
  sandbox has ended for good, a refresh or a `.result()` records its jobs as
  failed, with an unknown outcome, and says why. It does the same for a job
  whose processes were killed before they left an exit code, and it ends one
  whose submit had failed and that never started. A container of the NVIDIA
  provider that was only stopped, for instance because Docker was restarted,
  still has its files. Its jobs say so. Start it again (`docker start`), and the
  next refresh collects what they had finished. If the provider does not know a
  sandbox, it may have been removed. Or it is asked with other credentials now,
  or `docker` leads to another Docker, and then the sandbox may still be running
  there. In both cases the jobs stay open until you cancel one of them. If its
  row does not say yet which case it is, the cancel only tells you and ends
  nothing, so that you can still get at the files. Closing a handle never ends
  these jobs.
- **NVIDIA jobs beside a server of their own.** With `mode: self_hosted`, a job
  runs beside a NIM server on your GPU. 1.0.4 started that server, but gave the
  job the address of NVIDIA's hosted service and your key for it, so the job sent
  its data there. `OPENAI4S_NIM_URL` is now `http://localhost:8000` in such a
  job, and it no longer gets that key. In a container that 1.0.4 started it is
  still the hosted address, so cancel the jobs in there and submit them again.
- **Changing a file while the session is busy.** While a turn, a Cell or a
  background job runs, the server refuses to save an edit of a session's file, and
  to restore, rename or delete one. In 1.0.4 the text editor locked the draft after
  such a refusal and did not say why. Save stayed off even when the run had
  finished, so the draft could only be copied or discarded. Now the editor says
  that the session was busy and stays open: go on editing, and press Save again when
  the run or the job has finished. The page does not save by itself. If the file has
  got a new version meanwhile, that save reports a conflict, as it did before.
  Restoring, renaming, deleting, uploading and importing files give this reason in
  the interface's language, and a refused restore gives it in the version history,
  which used to cover it.
- **Deleting a project from its settings.** Before it deletes a project that has a
  project folder, the server saves the local history into that folder, and keeps
  the project when it cannot, for example because the folder was moved. Project
  settings now gives this reason in the interface's language, with the way to
  delete the project all the same: remove the path of the project folder, press
  Save, then delete. The files in the folder are kept. In 1.0.4 the dialog covered
  the reason, so Delete seemed to do nothing.
- **A project folder that does not answer.** From 0.3.1 to 1.0.4, one project
  folder that did not answer, such as one on a network drive that was cut off, held
  up every project: nothing more was saved to the other folders, and each deletion
  of a session or a project waited ten seconds and was refused, also where no
  folder was linked. Removing the path of that folder did not help while another
  project had one. Now it holds up only its own project. Its sessions are still
  kept while they cannot be saved, and are deleted at once when the path has been
  removed. One limit is left: for the ten seconds that a deletion of that project
  waits for the folder, no other project can be deleted, because only one is
  deleted at a time. A crash, or a stop while a slow drive was being written to,
  could also leave a folder in a state in which nothing more was saved to it and
  nothing in its project could be deleted. A save that is cut off no longer does
  that, and a folder that 1.0.4 has left like this is saved to again. A session in
  such a project that you delete while OpenAI4S is stopping is now kept, and the
  page says why, if it can no longer be saved. 1.0.4 deleted it, and its last
  messages and files were missing from the folder.
- **What a stop cancels.** The question before it, in the Notebook and in the
  Compute panel, says that queued messages and Cells are cancelled too, and the
  message after it says how many were. If the answer is lost, the page says
  that the stop is not confirmed and does not send it again.
- **Why something was refused, and what a deletion does.** Starting, restarting or
  stopping a kernel, running a Cell by hand, opening, making or deleting a branch,
  an export and a share can be refused, because the session is busy, was just
  stopped or is opening another branch. The page now says in the interface's
  language that nothing was done, why, and what to do, and the line stays until
  there is something else to say or you try again. 1.0.4 showed the server's
  English sentence, and after a change of the branch it was gone at once. When you
  open or revert a branch, the line names the files that have been deleted: up to
  three of them, and how many there are. The branch panel names up to eight. While
  a session is being deleted, its row in the sidebar says so. A session whose
  history cannot be saved, because its project folder is gone, is still kept, but
  the page now says how to delete it all the same. When a session or its project is
  deleted in one window, the other ones leave it at once, also after a lost
  connection, and what was typed there stays in the message box. In 1.0.4 they went
  on showing the sessions of a deleted project. On a team server, the windows of
  everybody who could see a deleted session are told. In 1.0.4 only those of an
  administrator were.
- **Narrow windows.** Where the window is 900 px wide or less, the panel on the
  right covers the whole page. The status line under the composer, which says
  what a stop, a cancel or a refresh achieved, is now repeated at the foot of
  that panel. A file's version history opens over the panel; it used to open
  behind it.
- **The page of a shared session now takes clicks.** Since 0.2.0, the first
  release with this page, the closed preview covered it, so a mouse reached
  neither the files nor "Run locally" nor the language button. Escape closes the
  preview as well as its button. Sessions that are already shared get the new
  page when the daemon has been upgraded and restarted; a browser may keep the
  old one for up to an hour. In the preview of a CSV, a comma or a line break
  inside a quoted cell no longer splits it. A note says when only the first 200
  rows, or the first 200,000 characters of a text, are shown, and a file that
  loads slowly is no longer drawn below the one opened after it.
- **Tables and formulas.** A quote inside a cell is now text, as it is to
  Python's `csv`. 1.0.4 took the inch mark of `12" pipe` for the beginning of a
  quoted cell: it joined that row to the ones below, up to the next mark, and
  dropped the marks, so the viewer, the cards and the Notebook showed too few
  rows. A comma after such a mark now ends the cell, also in `say "a, b"`
  written without quoting the whole cell. A line break inside a column name no
  longer hides the columns after it, neither on the card of a table too large
  to read whole nor in the preview of a compressed table whose file name does
  not say what separates the columns. 1.0.4 could say of the second that it was
  not a table. The card of a table too large to read whole marks each column
  with its own type; in 1.0.4 it had its neighbour's when the first column had
  no name, as in a table that pandas writes with its index. The card of a large
  JSON table names its columns, where 1.0.4 listed pieces of the file's text. A
  CSV whose lines end with a carriage return alone, as Excel's "CSV (Macintosh)"
  writes them, is shown as a table. One with thousands of blank or equal column
  names no longer stops the page for seconds. The columns stand in the order of
  the file. 1.0.4 put names that are whole numbers first, in the viewer and, for
  JSON, on the card: `gene,0,24` was drawn as `0, 24, gene`, and a table with 100
  or more numbered samples opened without its `gene` column. The card of a JSON
  table counts every column, as the viewer does; 1.0.4 counted those of the first
  record. In Markdown, a code
  span inside a formula keeps its text; 1.0.4 drew a placeholder in its place,
  and a link with such a formula in its address led elsewhere.
- **Diagnostics.** The page shows what the app's network policy does with a
  request (`ask` included) and which network a new local kernel is expected to
  have. It says so when no Cell can run with the current settings and, until the
  server has seen the sandbox's self-test, what a failed one would change. The
  agent, too, is now told when no Cell can run; 1.0.4 could tell it that the
  network was open. Saving on Settings → Network marks the last check out of
  date until you run it again.
- **Notebook downloads.** In both `.ipynb` forms, each Cell that ran carries
  `metadata.openai4s.output_versions`: the file name, artifact id and version
  id of each file it left behind. An empty list means that no version is
  confirmed. Size and checksum of a download differ from 1.0.4's for this
  reason. A sub-agent's own notebook now lists the files its Cells wrote, and
  its clean form embeds the images among them whose names end in .png, .jpg,
  .jpeg, .gif or .svg, within the usual size limits; other files are listed by
  name. The Markdown form calls each Cell by its number in the Notebook; on a
  branch, 1.0.4 counted them from 1.
- **Check the permission rules of sessions in which you have switched branches.**
  Up to 1.0.4, opening another branch of a session, also with "Branch from this
  question", replaced the session's own permission rules with the ones saved in
  that branch's last checkpoint. An allow that you had revoked since was in force
  again, and a deny that you had added since was gone. Project and global rules
  were not affected. Switching branches now leaves the rules alone; only a revert
  to a checkpoint brings back the rules of that time. The upgrade does not correct
  rules that a switch has already replaced: open each such session and go through
  "This conversation" in Settings → Permissions.
- **Skills and specialists follow Settings in every session.** Up to 1.0.4,
  opening another branch of a session, or going back to a checkpoint, copied into
  the session the switches that the checkpoint had on record. From then on, turning
  one of those Skills or specialists on or off in Settings did not reach that
  session, and Settings did not show it. Only those whose switch had been used
  before were affected. Now a change of branch leaves every switch alone, and a
  revert brings back only what was set for the session itself. The upgrade removes
  the copies, in imported sessions too. It cannot bring back a choice from a
  session's own options that a change of branch had replaced: if you had turned a
  specialist off for one session, look at "Specialist" in its options.
- **Switching branches and back.** A branch that you come back to is now as you
  left it. In 1.0.4, opening a branch went back to its last Cell or message. Files
  that an upload, or a refresh or cancel of a remote job, had added after that were
  no longer listed, although they were still on disk. Once a file had been edited,
  replaced or renamed on the page after that, the branch could not be opened again;
  nor could one that had held a file deleted since. All of these open now, with the
  files that are in the branch's folder, and so do the branches that 1.0.4 could
  not open. The page names the files that were deleted. A deletion or a new name
  still goes for all branches of the session. A remote job's files that arrive
  after you have left its branch are listed when you open that branch again. A file
  that 1.0.4 had already dropped from the list may not come back by itself: it is
  still in the branch's folder, and `host.save_artifact("name")` in a Cell lists it
  again. Variables are restored by running Cells again, as before. But if one of
  these Cells read a file that was changed, renamed or deleted since, or opens
  other files than it did then, no variable is restored. In 1.0.4 one could come
  back with a value that it had never had, and it was reported as restored. A Cell
  opens other files when it takes the newest one or reads a whole folder, and there
  are more files now. On a new branch it can do so although nothing was changed:
  each file there is a new copy with a new time, and a full path leads to the folder
  of the old branch. The page names the variables, and the files that were changed,
  went or came. Run the Cells again to have them back, and once more after each
  later restart or switch: "Restore checkpoint" does not bring them back either.
  That is so also when you have corrected a data file and run the Cell that reads
  it again; 1.0.4 could restore the variables there. As
  before, a value can come back different when a Cell read something that OpenAI4S
  does not compare: a file outside the session's folder, one that a library opens
  without Python, as RDKit and `sqlite3` do, one that another thread of the Cell
  opens, or one over 64 MiB that is not listed in the session. So can a value that a
  Cell made of the names, sizes or times of files without opening them, and one that
  a library drew at random without a seed, as `df.sample(3)` does. An object comes
  back without a change that a Cell made only by a call, such as
  `graph.add_edge("a", "b")`: that Cell is not run again. A
  Cell that was running when OpenAI4S was stopped or crashed, or when its kernel
  was stopped or died, no longer keeps the variables of the session from being
  restored. Nor does a Cell with a syntax error, or one that deletes a helper
  variable of its own (`del tmp`). One that failed after it had set a variable
  still does. After a restart, "Restore checkpoint" no longer fails with
  `workspace recovery conflicts` when a file was edited, replaced, renamed or
  deleted after the last Cell. A review that had not ended when you left its branch
  no longer looks as if it ran for good when you come back. A review that you ask
  for right after a switch, before any new message, is shown on that branch; in
  1.0.4 no branch showed it.
- **Going back to a checkpoint with a file that you have deleted since.** In 1.0.4
  this failed with `internal error`, and the session then refused every message, Cell
  and upload (`423`), also after a restart. It works now, and the page names the file
  that is not there. A session that 1.0.4 left like this takes messages and Cells
  again after the upgrade.
- **Uploads that kept OpenAI4S from starting.** In 1.0.4 and earlier, OpenAI4S
  could refuse to start after a file had been uploaded or edited on the page. It
  said `artifact upload recovery could not be verified`. This was the end of an
  upload (`upload commit failed`) when another branch of the session had got a file
  of that name after the two had parted, or when a revert had taken the file back.
  It also came from a very long name, on Linux of about 75 Chinese characters or
  226 letters, from a program that was still writing to the file that was replaced,
  and from an upload that was interrupted when that file had been changed since its
  last version. Such uploads go through now, and another branch keeps its own file.
  If your OpenAI4S does not start for this reason, it starts after the upgrade: an
  upload that was interrupted is completed or taken back, and a file that a program
  has put there or written to meanwhile is kept. Should a damaged record still keep
  it from starting, `openai4s serve` names that file and says what to do. The file
  of an upload that failed was not kept: upload it again. On a Mac, uploading
  `Late.txt` where the session has a `late.txt` now makes a new version of it;
  1.0.4 listed two files for the one on the disk.
- **A thread that a Cell leaves behind.** When such a thread called `host` after its
  Cell had ended, the next Cell could wait for good. Only a stop ended it, and the
  variables were gone with the kernel. Now the call waits for the next Cell and is
  answered while that Cell runs. It does not count as a call of that Cell, and it
  cannot start a background Cell.
- **Stopping a Cell that calls `host`.** When the stop came while a long request or
  answer (more than about 64 KB) was on its way, the kernel was lost with all
  variables. On Python 3.14 this could also happen when the stop came just as a call
  began. Now only the Cell ends. A stop that came just as a thread of the Cell
  printed something was lost; it ends the Cell now.
- **A Cell with a `__del__` that prints.** Python can run it while the Cell prints
  something else, and then the kernel hung until a stop, which cost the variables.
  Its output now comes after the other line. If it calls `host` at such a moment, the
  call fails with a `RuntimeError`. The same goes for a signal handler.
- **Dataclasses in a Cell.** In a Python Cell, `@dataclass` on a class with a field
  such as `x: int` always failed with `AttributeError: 'NoneType' object has no
  attribute '__dict__'`. It works now. Annotations in a Cell are still text, as after
  `from __future__ import annotations`; `typing.get_type_hints` gives the types.
- **What an API client sees change.**
  `POST /frames/{fid}/compute/tasks/{job_id}/cancel` answers 409
  `already_terminal`, with how the job ended in `task`, for a job of this
  session that had already ended, and 503 `compute_record_unavailable` when the
  daemon could not load the job and its record cannot be read or does not show
  an end. 1.0.4 answered 404 `not_found` in both cases. It is also 409 when only
  the remote knew that the job had ended; 1.0.4 answered 200 `cancel_confirmed`.
  The files are fetched before that answer, so it can take as long as a refresh.
  And it is 409 when the job ends while a cancel is on its way that the remote
  then does not confirm; 1.0.4 answered 202. It is 202 with the new reason
  `sandbox_unconfirmed` when the job is over but the provider did not confirm
  that its sandbox is gone; `task` says how the job ended. That can also be a
  job that this cancel ended on record only, because the provider does not know
  its sandbox. `hint` is no longer one fixed sentence: it says why a cancel did
  not go through, if the record does. A job of another session, or one that does
  not exist, is still 404.
  A request that waits for its turn, such as `POST /frames/{fid}/kernel/start`
  behind a running Cell, answers 409 `execution_cancelled` when Stop cancels it
  there, and 409 `branch_changed` when the session has switched to another branch
  meanwhile. 1.0.4 answered 500 to the first, and could do the second for the
  branch that was left. A checkpoint, a revert or its undo with the `branch_id` of
  a branch that is not open answers 409 `branch_changed` too. 1.0.4 answered 500 to
  the last two, and to the first it saved the files and comments of the open branch
  as those of the named one.
  `POST /frames/{fid}/compute/tasks/{job_id}/refresh` answers `polled: false`
  when the job's host gave no usable answer; 1.0.4 answered `true` there as
  well. In `GET /diagnostics/status`,
  `security.resolved.kernel_network` answers `state` `no_cells`, with one of
  four new reasons, where a new kernel would not start or would refuse every
  Cell; 1.0.4 answered as if its Cells ran. It now always carries
  `if_self_test_fails`, the `state` if the sandbox fails the self-test that a
  new kernel runs.
  `POST /frames/{fid}/branches/{branch_id}/activate` no longer answers 500 when
  the files in the branch's folder were changed after its last checkpoint, or
  when one of them was deleted. `dimensions.workspace` counts the changed ones,
  and `dimensions.artifacts.missing` names the deleted ones. `checkpoint_id` can
  be a checkpoint that the switch has just taken.
  `dimensions.capabilities` and `dimensions.permissions` answer `applied: false`,
  because a switch changes neither. In `POST /frames/{fid}/revert/preview`,
  `capabilities` names only the Skills and specialists that were turned on or off
  for the session itself.
  `GET` and `POST /artifacts/{id}/reproduction` have a new field,
  `script_outdated`. It is `true` when the stored `script` can have wrong values
  because of the Cells it was made from; `cells` has the right ones.

## Upgrading to 1.0.4 (schema 52, no migration)

Stop the daemon (`openai4s stop`, then check `openai4s status`) and copy the
whole data directory while nothing is running, including any
`openai4s.db-wal` or `openai4s.db-journal` file:

```bash
cp -aH ~/.openai4s ~/.openai4s-before-1.0.4
```

Where the data directory is, and what to back up for a container, is the same
as in "Upgrading to 1.0.1" below.

1.0.4 requires Python 3.11 or newer, as 1.0.3 does. For an existing PyPI
installation, activate its environment and run
`python -m pip install --upgrade "openai4s[science]==1.0.4"`. For a source
checkout, `git fetch --tags && git checkout v1.0.4 && git submodule update --init third_party/OpenMHS`,
then run `./setup.sh` again. The macOS app, the Linux and Windows packages
and the container image bring their own Python.

1.0.4 adds no migration. Its database is schema 52, as 1.0.3's is, so the
first open of a 1.0.3 database runs no migration, adds no row to
`schema_migrations` and makes no `.bak` copy. An
`openai4s.db.pre-upgrade.bak` kept by the upgrade to 1.0.3 stays as it was.

For the same reason, 1.0.3 does not refuse a database that 1.0.4 has opened:
there is no `future_schema` refusal between them. Go back with the copy you
made all the same, so that 1.0.3 never reads what 1.0.4 stored. Stop 1.0.4,
move the upgraded directory aside (keep it: it is the only copy of anything
created after the upgrade) and restore the copy:

```bash
mv ~/.openai4s ~/.openai4s-after-upgrade
cp -a ~/.openai4s-before-1.0.4 ~/.openai4s
```

Install 1.0.3 again before anything opens the restored copy: for PyPI,
`python -m pip install "openai4s[science]==1.0.3"`.

What changes:

- **Network requests.** `request_network_access` refuses a domain that
  starts with a dot, such as `.example.org` (ask for `example.org`) or
  `.com`, before any card is shown: a card is raised only where each answer
  would remember the host it names. A deny typed as a URL with a wildcard
  port (`https://blocked.example:*`), or as a glob that ends in the root's
  dot, now denies the hosts it names under whichever tool name it is saved.
  Before, saving it for `request_network_access` was refused as matching
  nothing, and saved under `request_*` or `*` it denied nothing.
- **Command approvals.** A saved wildcard allow for bash, such as the
  `python3 -c *` the approval card offers, answers only a command that the
  shell runs as one simple command. A command with a comment after it
  (`python3 -c 1 # note`) or written with `$'…'` quoting now raises the card.
  A rule for one exact command is unchanged. A package install is recognised
  however its words are quoted (`pip "install" requests`), and it still asks
  every time. A command is treated as an install too when the shell may make
  its package manager or its verb from file names, a variable or a command's
  output (`pip insta* requests`, `$(echo pip) install requests`), may split
  one word into both (`pip$IFS'install' requests`), or when the verb ends the
  command inside its word (`(npm ci)`); so is a package manager's command in
  a string of code, however the code is given
  (`python3 -c"import os; os.system('pip install requests')"`, a
  here-document, a pipe into an interpreter), and one a variable holds
  (`x='pip install requests'; $x`). So is an install whose words code writes
  side by side, joins with `+`, `.` or `..`, or spells with escapes
  (`os.system('pi' 'p install requests')`,
  `os.system('pi'+'p install requests')`,
  `php -r 'system("pip"." install requests");'`,
  `os.system('pip\x20install requests')`), pip run by one of its
  modules or with `-m` glued to it (`python3 -m pip.__main__ install
  requests`, `python3 -mpip install requests`) or as `pip.exe`, and an install
  after an option and its value (`pip --index-url https://pypi.org/simple
  install requests`, `npm --prefix /tmp install left-pad`). An allow rule
  such as `pip *` can still be saved. The check reads the command's
  text, not what a script or code does as it runs: an allow rule for a
  command that runs code (`python3 *`) allows what that code does. The
  approval card no longer offers `source *` or `. *` to remember, as it
  offers no `bash *`; a rule saved before stays.
- **Remote compute.** An ssh alias whose user part starts with `-` is
  refused, also when a job saved before the upgrade names it. A job's output
  archive that cannot be extracted whole is refused, and nothing of it is
  extracted.
- **Sandbox.** Before it starts a bubblewrap Cell on Linux, the daemon
  creates any missing `shares` and `cluster-workspaces` folder in each data
  directory that exists (empty, owner only). The Cell sees each of those data
  directories through an empty layer with only its entries that hold no
  credential bound back, so it cannot read a credential written there after
  it started; an entry that first appears at the top of a data directory
  after the Cell started shows only once its kernel restarts. A data
  directory that does not exist when the Cell starts, such as `~/.openai4s`
  while `OPENAI4S_DATA_DIR` points elsewhere, is not created and has no
  masks, as in 1.0.3: until its kernel restarts, the Cell can read what a
  daemon started later on that directory writes there. A local kernel, R kernel, dynamic tool or package preinstall whose
  workspace is a data directory's `cluster-workspaces` or `shares` folder, or
  lies below one, is refused with `SandboxConfigurationError`, on macOS and
  Linux alike. In a session whose workspace is under `cluster-workspaces`
  (a session whose worker runs on a cluster) this refuses a dynamic tool,
  which 1.0.3 ran.
- **Model endpoints.** A model profile refuses a base URL that is not an
  absolute `http://` or `https://` URL. `openai4s doctor` and the other places
  that print a configured endpoint show `<unparseable endpoint>` for one they
  cannot read, and never print its user name, password, query, fragment or
  path parameters.
- **Skills under an allowlist.** For a child agent limited to some Skills,
  every Skill call that takes a name answers `no such skill` for a Skill
  outside its list, the version tools `skill_status`, `skill_history` and
  `rollback_skill_version` (`host.skills.status`, `.history` and `.rollback`
  in a Cell) included. `search_skills` no longer hands over the recipe or
  import line of a Skill whose load would be refused; the hit says why the
  load is refused.
- **Session packages.** A record that names a withheld file is exported
  without its payload, however deeply the name is nested and however long the
  text around it is. A workspace file whose name holds a backslash is left
  out of a package and listed in the tree's `skipped`; checkpoints and
  restores on macOS and Linux keep such a name as one file.
- **What an API client sees change.** `POST /frames/{fid}/decision` answers a
  decision of another conversation exactly as it answers an id that never
  existed. A token with a non-ASCII character, in a header, in `?token=` or
  in a cookie, is a mismatch (401) instead of an HTTP 500. In team mode, the
  member whose personal area a file-area path is in is decided by the folder
  the path reaches, not by its spelling; a path with a symlink loop or an
  unknown `~user` answers 400. An expired share stops serving at its expiry
  instead of at the next sweep, up to a minute later.
- **Python Cells.** `host.stop_child(child_id)` stops the child. In 1.0.3 it
  failed for every caller with
  `host.stop_child error: 'str' object has no attribute 'get'`.
- **Turns and review.** With automatic review on, a turn ends with its
  answer, so the composer is free again at once; the Reviewer's verdict
  settles the review card afterwards, and a daemon restart settles a card its
  turn left running. The Reviewer, the memory capture and the context
  summary ask the model for less thinking where its API has a setting that
  lowers it; the agent's own calls keep the session's choice. On Volcengine
  Ark, Medium effort works on doubao models (every call failed with
  HTTP 400), and Low and the title call work on GLM models.
- **Figures.** A kernel applies the figure style as matplotlib loads, so the
  agent no longer loads the figure-style Skill before each figure. A key that
  a loaded `matplotlibrc` names, or a value already changed from
  matplotlib's default, keeps its value, and one set afterwards wins.

## Upgrading to 1.0.3 (schema 45 → 52)

Stop the daemon (`openai4s stop`, then check `openai4s status`) and copy the
whole data directory while nothing is running, including any
`openai4s.db-wal` or `openai4s.db-journal` file:

```bash
cp -aH ~/.openai4s ~/.openai4s-before-1.0.3
```

Where the data directory is, and what to back up for a container, is the same
as in "Upgrading to 1.0.1" below.

1.0.3 requires Python 3.11 or newer; 1.0.2 also ran on 3.10. pip on
Python 3.10 does not install it, so a PyPI installation on 3.10 needs a new
virtual environment, made with Python 3.11 or newer, to install 1.0.3
into. On 3.10, `pip install --upgrade openai4s` does not install 1.0.3; it
goes no further than the newest release that still supports 3.10.
`openai4s --version` shows which release is installed. For an existing PyPI
installation on Python 3.11 or newer, activate its environment and run
`python -m pip install --upgrade "openai4s[science]==1.0.3"`. For a source
checkout, `git fetch --tags && git checkout v1.0.3 && git submodule update --init third_party/OpenMHS`,
then run `./setup.sh` again: it rebuilds `.venv` on Python 3.11 or newer. The macOS app, the Linux and Windows packages
and the container image bring their own Python (3.13, and 3.14 in the image),
so this does not change anything for them.

The first command that opens the database migrates it from schema 45 to 52.
Each migration records itself in `schema_migrations`. The first six (46 to
51) add tables, columns or an index: new tables start empty, nothing is
backfilled, and no row that 1.0.2 stored is rewritten or removed by them.
The seventh (52) rewrites saved network rules and is the one that changes
rows 1.0.2 stored:

| Version | Adds |
| --- | --- |
| 46 | `repl_admissions`: submission receipts for manual Notebook Cells, so a browser whose `POST /frames/{fid}/kernel/execute` answer was lost asks what happened instead of running the Cell a second time |
| 47 | `memory_review_state`: `status` and `evidence` on `memories`, and an index on them. Every memory 1.0.2 stored reads as `confirmed` and stays in effect; one that automatic capture proposes after the upgrade is `pending` until someone keeps or dismisses it |
| 48 | `session_seen_marks`: when each person last opened each session, and a nullable `frames.ended_at`. A session whose turn ended before the upgrade has no `ended_at`, so it is never listed as unread |
| 49 | `usage_purpose`: `llm_usage_calls` and `llm_turn_purposes`, which record what each metered model call was for. An agent call made before the upgrade reads as `unattributed` |
| 50 | `execution_log_egress_blocked`: a nullable `execution_log.egress_blocked`, how many of a Cell's requests the network policy refused. A Cell recorded before the upgrade keeps NULL |
| 51 | `memory_replaces`: a nullable `memories.replaces`, the memory a proposed correction would take the place of. Only a proposal that automatic capture makes from a correction carries it; every memory stored before the upgrade keeps NULL |
| 52 | `network_rules_stored_form`: each saved rule for `request_network_access` that an earlier release kept as it was typed (`Example.ORG:443`, a URL, `*.Example.ORG`) is rewritten the way a rule is stored today (`example.org`, `*.example.org`), by the code that stores one, keeping its id, scope, decision and times. Kept as it was, never dropped: a rule that names no host (`10.0.0.0/8`), an allow that would be stored as a glob with no text of a name in it (`＊` typed in full width, `* `, `*.*:*`: as typed it matched no host, and stored as `*` or `*.*` it would allow every request, or every request for a dotted name, with no card), a deny or an ask that would match less once rewritten, an ask that would then rank below an allow beside it, and a rule whose decision is none of allow, ask and deny. Rows of one scope that would hold one text become one rule with the strictest of their decisions (deny, then ask, then allow). What was done with each row is listed in the setting `network_rules_v52`, a global rule with the host and port of its texts alone (no user name, password, path, query or fragment it was pasted with), and the opening command prints how many were rewritten, merged and kept. A checkpoint taken before the upgrade holds its conversation's rules as they were typed; activating it (switching to its branch, a revert or its undo) stores each network rule among them the same way, rewritten, kept or made one rule as here |

As in every upgrade, the migration first copies the database to a file named
for the schema it is leaving (`openai4s.db.v45.bak` for a 1.0.2 database). Up
to 1.0.2 a successful upgrade deleted that copy; from 1.0.3 on it is
kept. Once the upgrade succeeds, the copy is renamed
`openai4s.db.pre-upgrade.bak`, beside `openai4s.db` in the data directory
(`~/.openai4s/openai4s.db.pre-upgrade.bak` by default), and the next
successful upgrade replaces it, so there is one at most. It is the database as
1.0.2 left it: it takes as much disk space as the database and holds
everything the database held, credentials stored in it included. Because it
holds what the database held before the upgrade, what you delete or revoke
after the upgrade stays in it until the next successful upgrade replaces it
or you delete it: sessions, memories, credentials stored in plaintext, and
the telemetry consent with its `install_id`. Restoring the copy brings them
back, telemetry consent included. As with the database, only your account
can read it and a Cell cannot; Settings → Storage counts it under Other.
Delete it once you no longer need it. It is the
database alone, not the rest of the data directory, so it does not replace
the copy you made above. An upgrade that fails keeps its `openai4s.db.v45.bak`
as before and leaves `openai4s.db.pre-upgrade.bak` as it was. An upgrade from
schema 32 or older (0.3.0 and earlier) keeps no copy and deletes the kept one,
because it rewrites stored `judge` rows that a copy would still hold (see
"Upgrading to 0.3.1").

Downgrade is unsupported: 1.0.2 refuses a schema 52 database with
`future_schema` before it writes anything. To go back to 1.0.2, stop 1.0.3, move the upgraded directory aside (keep it: it is the only copy of
anything created after the upgrade) and restore the copy you made:

```bash
mv ~/.openai4s ~/.openai4s-after-upgrade
cp -a ~/.openai4s-before-1.0.3 ~/.openai4s
```

Install 1.0.2 again before anything opens the restored copy: for PyPI,
`python -m pip install "openai4s[science]==1.0.2"`.

What an API client sees change:

- `POST /frames/{fid}/kernel/execute` accepts an optional `client_request_id`
  (32 lowercase hex characters; not together with `execution_id`, and not
  with `wait:true`). The server then assigns the execution id, and the 202
  also carries `admission_state`, `client_request_id` and `branch_id`.
  `GET /frames/{fid}/kernel/admissions/{client_request_id}` answers what
  became of it. A request without the field gets the 1.0.2 response unchanged.
- The workbench Notebook sends `client_request_id` and no longer supplies an
  `execution_id` of its own.
- Memory is reviewed before it takes effect. Every memory row carries
  `status`. What a person or the agent writes is `confirmed`, as before. What
  automatic capture extracts, and what a completion lists in `project_facts`,
  is `pending`, or `held` for a claim about the
  person that only one session has made, and is not put in a prompt until
  someone keeps it; `GET /memory` and `GET /memory/search` list only memories
  in effect. `GET /memory/pending` lists what awaits a decision.
  `POST /memory/{id}/confirm` and `POST /memory/{id}/dismiss` decide it, and
  answer 409 `memory_not_pending` for a row that is not awaiting review.
  `POST /memory/{id}/restore` puts a forgotten memory back in effect (409
  `memory_not_forgotten` for any other row), and `POST /memory/{id}/move`
  files one under another scope or category (400 `memory_no_change` when
  nothing would change). A session's stream carries a `memory_proposed` event
  when a turn proposed one.
- `GET /frames/{fid}/review-settings` and its `PATCH` carry `memory_enabled`
  (this session's memory switch), `memory_global` (whether memory is on in
  Settings at all; a `PATCH` cannot change it) and `specialists` (each
  specialist with whether this session may delegate to it).
- Each row of `GET /frames` carries `awaiting_answer` and `current_step`: the
  step a running turn is on as `{kind, title}`, or null while the model is
  choosing its next action and for a session that is not running.
  `GET /frames/{fid}/status` carries `awaiting_answer` as well.
- `GET /attention` lists three more kinds of card in `source_kind`:
  `question` for a turn waiting on an answer, and `failed` and `finished` for
  a session whose last turn ended and that the caller has not opened since.
  Their `action_hint` is `answer` or `open`, and `target.dock` has the new
  value `conversation` for the last two. `POST /frames/{fid}/seen` records
  that the caller has the session open, which takes such a card off the list,
  and answers `{frame_id, seen_at}`.
- `POST /frames/{fid}/continuation` with `{"message"}` starts a new session
  in the same project from a summary of this one, with the message as its
  first turn. It answers 409 `continuation_busy` while the session is already
  being continued and 502 `continuation_failed`, with no session created,
  when the summary call fails. The new session has a message row carrying
  `continuation`, the link back to the session it came from.
- `GET /frames/{fid}/subagent` answers a sub-agent's own record by its child
  frame (brief, result, cells, steps, files and token use), and 404
  `not_a_subagent_frame` for any other frame.
- A message row carries `background_exec` when it records the end of a job
  started with `exec_background` (`state` is `completed`, `failed` or
  `stopped`), and the stream carries `background_exec_finished` for the same
  record. Other rows do not have the field.
- Artifact rows say more. `GET /frames/{fid}/artifacts` rows carry `exists`,
  `version_number` and `version_count`; those rows and the rows of
  `GET /projects/{pid}/artifact-index` carry `kind` and, for a PDF whose
  first page was rendered, `page_preview`.
  `GET /artifacts/versions/{version_id}/page-preview` serves that page as a
  PNG, and answers 404 `page_preview_unavailable` for a version without one.
  `GET /artifacts/{id}/word-preview` describes a `.docx` (word count,
  excerpt, whether it was truncated) and
  `GET /artifacts/{id}/word-preview/document` serves it as read-only HTML
  under the inert artifact policy: no script and no requests.
- Each entry of `GET /frames/{fid}/execution-log` carries `egress_blocked`:
  how many of the Cell's requests the network policy refused, null for a
  Cell recorded before the upgrade.
- `GET /usage` carries `purposes`: the same calls and tokens split by what
  each model call was for.
- Each row of `GET /environments/status` carries `environment` and `source`:
  the environment a new session's kernel runs in, whose packages the row now
  lists, and where that list was read from.
- Network approvals are listed and can be taken back.
  `GET /network/settings` carries `grants`: one row for each approval in
  effect, with `host`, `scope`, `source`, `effect` and `revoke`, the row's
  own route. `scope` is `session` for an approval bound to the session that
  asked (the row names it in `root_frame_id`), `process` for a grant made
  with no session, `saved_rule` for a project or global rule and `once` for
  a running Cell's approval. `effect` is `grant` for a host that is
  reachable, and `auto_approve` for a saved rule whose pattern is a glob:
  such a rule approves a request without asking and opens no host by
  itself. A rule's row names its `tool`, and an allow rule written for
  every tool, or for a tool glob that `request_network_access` matches
  (`request_*`), is listed too, as `auto_approve`. A `grant` row whose host a
  saved deny rule closes carries `closed_by_deny`. A row bound to a session
  is taken back with `DELETE /frames/{fid}/network-grants/{host}`, by
  whoever controls that session and for that session alone; it answers 404
  `grant_not_found` when the session holds no such grant.
  `DELETE /network/grants/{host}` takes a grant back from every
  session (an administrator's route in team mode).
  `GET /preferences/builtin-allowlist` lists under `granted` only the
  grants made with no session.
- Artifact bytes can be read in part, and asked about without a body.
  `GET /artifacts/{id}` and `GET /artifacts/versions/{version_id}` send
  `Accept-Ranges: bytes`. A request for one range is answered 206 with
  `Content-Range`, and one that cannot be satisfied 416
  `range_not_satisfiable`. A read of an exact version carries `ETag` and
  answers a matching `If-None-Match` with 304. Those two routes and the two
  `/preview/` routes answer `HEAD` with the headers a `GET` would send and
  no body.
- Artifact rows say more again. `GET /frames/{fid}/artifacts` rows carry
  `version_created_at`, when the row's current version was saved.
  `GET /projects/{pid}/artifact-index` carries `total`, the files the
  filter matches across all pages, on its first page (the one requested
  without `cursor`); a later page leaves it out. A version row carries
  `vector_twin_omitted` (`reason`, `count`, `limit`) when a figure was too
  dense for its vector copy to be kept.
- `GET /frames/{fid}/execution-log` binds a sub-agent's files to Cells. The
  entry of a Cell that delegated lists the files its sub-agents wrote under
  `output_artifacts`. The entries of a sub-agent's own frame carry
  `files_written`, `output_artifacts` and `files_read`, which were empty
  there.
- A sub-agent's result carries `background_stopped` when background jobs
  it had started were still running as it ended: they are stopped with it,
  and the list names them.
- Steps say how they ended. A question that the person's Stop ended is
  stored `cancelled` with `reason: "turn_stopped"`; it was stored as
  `agent_decides`. A step that a restart cut short is stored `cancelled`
  with `reason: "daemon_restart"`, and a session that a killed daemon left
  `processing` reads `failed` after the restart. Its row (`GET /frames`,
  `GET /frames/{fid}`, and its row in `GET /session-pins` when it is
  pinned) then carries `status_reason: "daemon_restart"` until its next
  turn, so a list can say "interrupted" rather than "failed"; a turn that
  really failed carries no such field. Its card in `GET /attention` has
  `state: "interrupted"` and `severity: "medium"`, where a failed turn's
  has `failed` and `high`. The `question_request` event and the question
  card of `GET /attention` carry `asked_by_app` when the app itself is
  asking.
- A route that acts on a whole session answers a sub-agent's frame id with
  404 `not_a_session_root`. `DELETE /frames/{fid}` and the `POST` routes
  `/frames/{fid}/message`, `/checkpoints`, `/branches/checkpoints`,
  `/branches/{branch}/activate`, `/plan/revise`, `/kernel/install`,
  `/compute/tasks/{job}/refresh` and `/recovery/actions/{action}` answered
  500 for one.
- Stored step outputs carry `note` where a reader should know something
  the rows do not say: a page that was cut, a file that was not read whole,
  how a DOI check came out. A search step's output starts with `note` and
  `source` and carries `more_results`; a DOI check's step output also
  carries `not_registered`, every DOI it found not registered, when there
  is one. `GET /frames/{fid}/plan` and the `plan_ready` event carry
  `unmarked_steps` in `plan`.
- `GET /memory/auto` carries `refused_today`: today's refused memory
  lines, counted by reason. `GET /memory/pending` rows and the
  `memory_proposed` event carry `replaces`, and `POST /memory/{id}/confirm`
  answers `replaced` when the memory kept took another's place.
  `GET /memory/search` matches any word of the query and ranks what it
  finds, where every word had to match.
- `GET /frames/{fid}/session/export` leaves out the text of memories from
  outside the session's project (the global tier, another project, one
  since deleted), as a share does. The memory tool calls in `ledger.json`,
  the memories applied to a user message in `session.json`, the
  checkpoints' memory snapshots in `snapshots.json`, and the memory steps
  and host-call previews under `runtime/` keep their records and memory
  ids, with
  `[withheld: a memory from outside this session's project]` in place of
  the text; the memory step of such a memory has `undo: null` in
  `output.memory`, and a checkpoint state with text withheld has its
  `state_sha256` taken again over what the package carries. Text that
  begins with `{` or `[` but cannot be read as JSON, such as a tool result
  or a host-call preview cut at its length limit, is replaced by that line
  when it names the id of such a memory (a tool result keeps its
  `[Tool: …]` line). A cut `memory_update` or `memory_forget` host-call
  preview is replaced by that line unless the memory the call names is one
  of the project's; when the cut took the id, the row's `memory:` resource
  key names it. A word that only begins with `mem_`, such as `mem_mb`, is
  not a memory id.
  `?memories=all` keeps every memory's text, as 1.0.2 did, and a value
  other than `all` or `project` answers 400 `invalid_memories`.
  `memory.json` still lists only the project's own memories. In the
  workbench, the session menu's "Export session package with all memories"
  asks for `?memories=all`.
- An imported session offers no Undo for a memory change: the import
  restores each memory step with `undo: null` in `output.memory`. The
  memory ids those steps name are the exporting installation's; imported
  back into it, an Undo would change that installation's memory from a
  view-only copy.
- Tools. `verify_dois` takes `references` and no longer requires `dois`; a
  row may carry `verified_by`, `registry` and `datacite_error`, and the
  result carries `note`. `load_skill` answers `helpers`, one line for each
  public function of the Skill's sidecar. A PubMed search accepts
  `year_from` and `year_to`.
- The list of network approvals names only what is in effect. A saved
  allow rule that no network request can match is not a row of `grants` in
  `GET /network/settings`: a pattern of only spaces, a path with no scheme
  such as `10.0.0.0/8`, a spelling saved before the upgrade that is not
  the dialled form, or, in a rule written for every tool, a file path; so
  is a pattern of only characters a screen shows nothing for. A glob is
  left out where it is certain to match no host: one that asks literally
  for a `/`, `]`, `@`, `#` or `?`, for a capital letter or an ideographic
  full stop, for a bracket at its start or a dot at its end, such as
  `data/*.csv`, `data/[0-9]*.csv` or `*.Example.ORG`. What stands in a
  character class is not judged, and any other glob is listed.
  The Permissions page of Settings still lists a rule that is left out
  here, and removes it. A rule stored with an empty pattern approves every
  request, as `*` does, and is listed with the host `*`. A row whose host
  a switched-on category of the network lists answers never carries
  `closed_by_deny`: a deny rule does not close such a host, its category's
  switch does.
- `GET /skills/{name}` and `PUT|PATCH /skills/{name}` answer 409
  `skill_document_unreadable`, with the reason, for a Skill whose
  `SKILL.md` cannot be read: it is not a regular file, the daemon may not
  open it or may not enter the Skill's directory, or it is not UTF-8 text.
  So do `POST /skills` and
  `POST /skills/import` given `{name, description, body}` when they name
  such a Skill. Each of these rewrites the document it read, and writes
  nothing over one it could not read. `POST /skills/import` given a whole
  document in `content` reads nothing from disk: it replaces a `SKILL.md`
  that is not UTF-8, and answers `skill_write_failed` where the entry is
  not a file or the directory may not be entered. `DELETE /skills/{name}`
  still removes the Skill. Where a part of its directory cannot be listed
  or emptied, or the folder holding it does not allow the removal, it
  removes nothing and answers 500 `skill_write_failed` naming the part
  (`could not delete the Skill directory 'odd': 'odd/references' cannot be
  listed: Permission denied. Nothing was removed.`); `host.skills.delete`
  refuses the same way from a Cell. Such a delete used to answer `ok` with
  `SKILL.md` gone, the Skill gone from every list, and that part left
  behind: in the Skill's own directory, or for a Skill with a recorded
  version in a hidden `.<name>.delete-<id>` directory beside it. On Python
  3.14 a save over a directory the daemon may not enter used to answer 200
  and replace the directory with one holding the new `SKILL.md` alone;
  `host.skills.edit` did the same from a Cell, and is refused now.
- A save of a Skill with a subdirectory the daemon cannot list is refused
  and leaves the Skill as it was. `PUT|PATCH /skills/{name}`, `POST /skills`
  and `POST /skills/import` answer 500 `skill_write_failed` naming the part
  (`cannot read the Skill directory 'odd': 'odd/references' cannot be
  listed: Permission denied`), and `host.skills.edit` and
  `host.skills.publish` raise the same from a Cell. Each of these used to
  answer success and leave the Skill without that subdirectory's files,
  which stayed beside it in a hidden `.<name>.backup-<id>` directory. One
  left there by an earlier save may hold files a Skill lost, and the first
  start of 1.0.3 removes it once it is over a day old (see below):
  copy out anything you want to keep from such a directory before you
  upgrade.
- `openai4s doctor --json` and `POST /diagnostics/checks` carry a
  `skills` check, with `facts.leftover_copies`; see below.
- `GET /licensing` rows carry `digest`, the SHA-256 of the Skill's
  `SKILL.md` as read, and there is a row for each document: Skills that
  share a name but whose `SKILL.md` differ are a row each. `PUT /licensing`
  takes `{confirm: {name, digest, confirmed}}`, and answers 400 when
  `digest` is missing or is not 64 lowercase hexadecimal characters.

What changes with no route to show it:

- A network approval reaches only the session it was given to. Approving
  `request_network_access` once, or with no rule saved, used to open the
  host to every session of the daemon until it stopped. It now opens it to
  the session that asked, and to the sub-agents of that session. An
  approval saved for the session, the project or always is its rule: it
  covers what its scope says and goes when the rule is removed. A saved
  rule whose pattern is a glob keeps approving requests without a card,
  and no longer opens anything until a request is made.
- Proxy and certificate variables. `ALL_PROXY` is honoured where
  `HTTP_PROXY` or `HTTPS_PROXY` names no proxy for the scheme, by
  `web_fetch`, `web_download`, `web_probe`, `web_search` and the daemon's
  other requests through the same client (the search engines, Crossref and
  arXiv lookups, the science databases, dataset imports and the update
  check). 1.0.2 ignored it and connected directly wherever the standard
  library carried the request: everywhere without the optional `requests`
  package, and for `web_probe` and a keyed `web_search` POST with it. The
  model client, the endpoint probe, an HTTP MCP connector (and with it the
  Parallel search engine), the Ollama web tools, the Doubao search and
  `share import` do not read `ALL_PROXY`, as before. A SOCKS proxy in any of
  the three variables makes `web_fetch`, `web_download` and `web_probe`
  fail with a sentence naming the variable, and `web_search` come back with
  no results: set an `http://` proxy, or list the host in `NO_PROXY`.
  `REQUESTS_CA_BUNDLE` and `CURL_CA_BUNDLE` set the trust store for all
  Host HTTPS, the model client included. A path in one of them, or in
  `SSL_CERT_FILE` or `SSL_CERT_DIR`, that cannot be read fails every HTTPS
  request with a sentence naming it; such a path was skipped without a
  word. Check these variables in the daemon's environment before upgrading
  a machine behind a proxy.
- A proxy whose URL begins with `https://`. A request the address check is
  made for goes through the standard library, and through such a proxy one
  to an `https://` URL now starts with a `CONNECT` request in the clear,
  which carries the user name and password from the proxy's URL where that
  URL holds both. So does one to an `http://` URL where that proxy is named
  for `https://` URLs as well and `NO_PROXY` does not name the proxy's own
  host. Where the optional `requests` package is installed, 1.0.2 handed
  it the `GET` requests of `web_fetch`, `web_download` and the daemon's
  other requests through the same client, and `requests` spoke TLS to such
  a proxy first. Where `HTTP_PROXY` and `HTTPS_PROXY` name the proxy,
  1.0.2 sent that `CONNECT` in the clear as well wherever the standard
  library carried the request: on every install without `requests`, and
  for `web_probe` and a keyed `web_search` POST with it. Where `ALL_PROXY`
  names such a proxy and neither `HTTP_PROXY` nor `HTTPS_PROXY` names one
  for the scheme, the `CONNECT` in the clear is new on every install: 1.0.2
  connected directly wherever it used the standard library, and `requests`
  spoke TLS to that proxy. This is not fixed in 1.0.3.
- A proxy and the address check. Through a proxy, the address check is
  made on what this machine's resolver answers, and the proxy then looks
  the name up for itself. A name the two answer differently is fetched
  from where the proxy goes, and a name only the proxy can resolve is not
  checked at all (`share import` refuses that one). That is so in every
  release, this one included, and a proxy set in the system's network
  settings (macOS, Windows) counts as one. Where the daemon must not reach
  private addresses through its proxy, the proxy is the place to refuse
  them.
- Under the `ask` network mode a redirect to a host outside the lists asks,
  or is refused when nobody can answer; it was followed.
- `verify_dois` asks `api.datacite.org` about each DOI that Crossref does
  not hold, and the Literature category of the network lists gains
  `datacite.org`.
- A grant and a saved network rule are kept under the host as a client
  dials it: lower case, no port, an international name in its ASCII form.
  A card names such a host in that form. A rule for
  `request_network_access` typed by hand, on the card or through
  `POST /permissions`, is stored in that form from now on, and a URL or a
  name with a port as its host. Migration 52 rewrites a rule saved before
  the upgrade into that form; one it keeps as it was (see the table) and
  whose spelling is not the dialled form matches nothing as an allow, as it
  did. An IPv6 address is one host; it used to be cut at its first colon.
- A saved deny rule for `request_network_access` closes a host that was
  already approved. The approval used to stay in effect, for the Host tools
  and for code in the kernel, until the daemon stopped. An approval of a
  name with no dot in it opens that name alone; it used to open every name
  under it. So does an approval of a shared suffix on a short built-in list:
  two-level country suffixes such as `co.uk` and `ac.jp`, and hosting
  platforms such as `github.io` and `amazonaws.com`, under which unrelated
  parties each register a site. An approval of `github.io` used to open
  every GitHub Pages site; it now opens `github.io`, and a site below it
  (`lab.github.io`) is approved by its own name. The list is deliberately
  short, a few dozen names, and is not the Public Suffix List. An approval
  of any other name still covers the names below it.
- A Python worker whose daemon has died stops itself and the shell
  commands it started, instead of running on with nothing to read its
  output. A sub-agent's background jobs stop when the sub-agent ends.
- A completion is refused while its inline `main_table` has a row that
  does not fit its columns, and is sent back once when it cites a DOI that
  nothing in the turn checked, or one that every check of it found is not
  registered (doi.org has no such DOI: a typo or an invented one), to be
  corrected or dropped. A DOI the check found registered but whose record
  differs from the reference given passes as before. A run gets one such
  closing reminder in all (the pipeline script, the project's facts, a DOI), not
  one for each. The reminder to run the pipeline script once as a whole asks for
  that run as a background job when the turn itself used one, instead of a
  Cell that blocks until it ends; starting a background job is not that
  run.
- A file that a Cell promotes is written with mode 0600 every time. A
  figure with more than 10,000 scatter marks or mesh cells, or a line of
  more than 200,000 vertices, is kept without a vector copy; the limit was
  200,000 plotted points of any kind.
- A Skill's `kernel.py` is checked the way the kernel imports it. One with
  a UTF-8 byte-order mark or a coding line passes. One that does not
  compile -- bytes that are not UTF-8, an expression too deep -- is reported
  as broken for that Skill alone; it used to stop every session's Python
  kernel from starting, and every Skill search that ranked it, until the
  file was removed.
- A Cell nested too deep for the interpreter to read is refused by the
  kernel as that Cell's error, and the turn goes on. On the Web path it
  used to end the turn with "internal error".
- A tool call whose arguments nest more than 100 levels deep is answered
  with an error the model reads as that call's result, and the turn goes
  on. A provider reply whose own structure nests that deep is refused as a
  provider error. Either used to end the turn with "internal error".
- A host typed the way a Chinese or Japanese input method types it is
  kept under the host it names, in a network rule and in an approval. That
  covers an ideographic full stop (`。`, `．` or `｡`) at the end of a name,
  twice at its end or before it, at the end of a glob such as
  `*.example.org。`, and after a bracketed IPv6 address; and the full-width
  form of any ASCII character: `＊` or `？` typed for the wildcard, a
  full-width letter, digit, colon or bracket. A character a screen shows
  nothing for (a soft hyphen, a zero-width space, a direction mark, a
  byte-order mark) is dropped from a rule's pattern, so an address or a
  glob pasted with one is the address or the glob. A URL is stored as its
  host whatever path or query follows it. Each of these used to be kept as
  a name no request carries, so a deny typed that way denied nothing. What
  is stored is never wider than the ASCII spelling of what was typed: only
  an empty pattern or a star alone is `*`, and a dot is dropped from the
  end of a glob only after a letter or digit. A rule written for every
  tool, or for a tool name that covers the network card (`request_*`), is
  kept as typed, since its pattern may be a file path or a command, and so
  is a rule saved before the upgrade that migration 52 keeps as it was. For
  a network request such a rule is read both as it is stored and as it
  would be stored today. A deny or an ask applies where either reading
  matches: a deny saved as `Example.ORG`, as a URL or with a port used to
  deny no network request, and now denies that host without being saved
  again. An allow applies only where both readings match: one kept in a
  spelling no request carries still approves nothing, so save it again.
- A network rule that begins with a bracket group holding a colon is
  read as a bracketed IPv6 address. When it is not one, or other text
  follows the bracket, an allow rule reads `[::1]*` as `[[]::1]*`, with its
  bracket as a literal one, which matches no host, so such an allow is not
  saved (see the note on network rules that match no request, below). It
  used to be a character class, and `[::1]*` approved every host that
  begins with `1` or `:`, `10.0.0.5` among them. Write `::1`, `[::1]` or
  `[::1]:*` for the address. An allow saved that way before the upgrade,
  or written for a
  tool name that covers the network card (`request_*`, `*`), keeps its
  pattern as typed and approves no host either: an allow answers only a
  host that the pattern matches both as stored and as it would be stored
  today. Remove it on Settings -> Permissions. A deny or an ask typed
  with a character class keeps the class and what it denied: `[::1]*` as
  a deny still denies every host that begins with `1` or `:`, so write
  the address one of the three ways above to deny it alone. The zone id of an
  address is an interface's name or index (`fe80::1%eth0`): a request for
  an address with any other text after its `%` is checked, and granted, as
  the address without it.
- One odd file in a Skill's directory costs that Skill alone. A `SKILL.md`
  or `kernel.py` that is a FIFO, a `SKILL.md` that is a directory or is
  not UTF-8 text: the Skill stays listed, with an empty recipe and the
  reason, and `load_skill` answers with that reason and no recipe, also
  when the file turned unreadable after the Skill was listed. Such a file
  used to stop every Skill listing, the Skill block of every prompt and
  the Skill helpers of every kernel: a FIFO held them forever, the others
  emptied them. A Skill directory the daemon may not enter is listed the
  same way, with the system's reason. On Python 3.13 and earlier one such
  directory used to fail every Skill list, search and load, and
  `GET /licensing`; on 3.14 it was left out without a word. A Skill whose
  `SKILL.md` cannot be read is not ready in the catalogue
  (`GET /skills/catalog`, `host.skills.list()`): `readiness.blocked_on`
  holds `document_unreadable`, and Settings → Skills lists it with the
  Skills this machine cannot run. It used to be listed as ready, with an
  empty description; why it would not load was said only by the Skill's
  own answers (`GET /skills/{name}`, `load_skill`).
- A directory whose name starts with a dot is not a Skill. A save and a
  delete stage their own copies beside a Skill under such names
  (`.<name>.stage-<id>`, `.<name>.backup-<id>`, `.<name>.delete-<id>`), and
  each used to be taken for the Skill: during a save a reader could be
  handed the document being replaced, and a copy left behind by a daemon
  that stopped mid-save shadowed the Skill from then on -- `load_skill` and
  Settings showed the old document, a save from Settings was refused as an
  unsafe path, and a delete left the copy to come back as the Skill. A
  Skill kept by hand in a directory named that way is no longer listed;
  rename the directory.
- Settings → Licensing lists the restricted Skills installed for a project.
  Under a commercial use intent such a Skill was refused and sent the user
  to that page, which had no row for it; it could be confirmed only by a
  `PUT /licensing` naming it. In team mode a member reads the rows of their
  own projects, an administrator every project's. The same Skill installed
  in several places is one row.
- Under a commercial use intent a session's Python kernel does not import
  a Skill that is refused for its licence: not its `kernel.py`, and no
  other module in its directory, by any spelling. Such a Skill was already
  neither loaded nor read out, and its helper code could still be imported
  and run. Under that intent a Skill whose `SKILL.md` cannot be read is
  refused the same way, restricted or not. A kernel reads the licence when
  it starts, so a confirmation given
  or withdrawn on Settings → Licensing reaches a running kernel when it is
  restarted, respawned after a crash, or recovered. A recovery from a
  checkpoint judges the licence as it stands when the recovery runs; one
  that would install a refused Skill's frozen `kernel.py` fails and names
  the Skill. Under that intent a recovered kernel also refuses a Skill that
  its checkpoint imports from another directory than the Skill now
  installed under that name, which is the one whose licence was judged (a
  project Skill added after the checkpoint under a personal Skill's name,
  say), or that no Skill is now installed under; a restart imports the
  Skill installed now. Under that intent, too, a recovery from a checkpoint
  that names no directory for each Skill, as one taken by 0.1.0 does,
  fails. This licence gate is part of the Skill bootstrap the session's
  kernel runs: at its first start, a restart, a respawn and a recovery. A
  background kernel (`host.exec_background`) and a kernel the Jupyter
  bridge starts run no Skill bootstrap, and have no licence gate.
- A licence confirmation on Settings → Licensing names the Skill's
  `SKILL.md` as well as its name. Two different restricted Skills of one
  name, say one in each of two projects, used to be confirmed by one tick,
  and the page showed the note of one of them; a Skill whose `SKILL.md`
  changed after its confirmation stayed confirmed. Now each document is
  confirmed apart, and under a commercial use intent a changed one is
  refused until it is confirmed again. Confirmations recorded before the
  upgrade are not read: under a commercial use intent every restricted
  Skill is refused until someone confirms it again, once. A Skill whose
  `SKILL.md` cannot be read has no document to name, so it can no longer be
  confirmed: under a commercial use intent its files stay refused to
  `host.skills.read` and `read_skill_file`, where confirming its name used
  to let them out. A Skill whose
  frontmatter says `commercial_use: no` or `commercial_use: non-commercial`
  is restricted as one that says `restricted` is; such a Skill used to load
  with no notice under any intent.
- When the daemon starts it removes each `.<name>.backup-<id>` and
  `.<name>.delete-<id>` directory that is over a day old from the personal
  Skill directory and from each project's. A save and a delete move a
  Skill's directory aside under those names and then remove it; a daemon
  that stopped in between, or a removal that failed, left the copy there
  for good. Nothing else in those directories is touched: not a younger
  copy, not a `.<name>.stage-<id>` directory, not a symlink or a file, and
  not a symlinked project directory. Before removing a copy the daemon
  checks its permissions: that each directory in the copy can be listed,
  and that the copy, each directory in it and the directory holding it
  allow their entries to be removed. A copy that fails that check is left
  as it was. What the check does not see, such as a file with an
  immutable flag or a change made after the check, can stop a removal
  part way and leave the copy part removed. `openai4s doctor` reports a
  copy that is still there and over a day old under a new `skills` check
  as a warning, so the doctor exits 1 while it is there; Settings →
  Diagnostics shows it when you run the checks, and
  `openai4s diagnostics` carries the verdict. A removal that stopped part
  way after taking an entry out of the copy's own directory changed that
  directory, which the copy's age is read from, so the doctor lists that
  copy only a day later.
- A `kernel.py` larger than 2,000,000 bytes is reported as broken for its
  Skill, as the kernel refuses to import one. Publishing a Skill, and
  importing one from GitHub, accept a `kernel.py` that starts with a UTF-8
  byte-order mark and refuse one whose coding line the kernel cannot read.
- A reply from an MCP connector that nests more than 100 levels deep
  fails that call, with an error naming the limit. A reply that deep used
  to be handed on while the interpreter could still read it; past that,
  the connection was closed and the connector started again.
- `host.*` called with a value nested too deep for the daemon to read
  raises in that Cell, with a sentence saying so. The Cell used to be
  recorded as a kernel failure, and the next Cell waited until its
  timeout.
- A completion whose Python entry point is too deep to compile is refused
  as a file that does not compile, like one with a syntax error; it used
  to end the turn with "internal error". A planner reply with a fenced
  block too deep to decode keeps its plan from the next block or from its
  prose steps; the turn used to lose its plan.
- Printing the result of `host.delegate` adds `output keys` lines under
  the table: the keys of each sub-agent's `output`, one line for each
  distinct set. Sub-agents share a line only when every key is the same;
  a line that reads like one above it after its long parts were cut says
  that the two differ in what was cut.
- A call whose arguments or result nest too deep to encode still gets its
  `host_call_log` row: the argument preview reads `<unserializable>`, and
  a result that cannot be rendered has no digest. Such a call used to
  leave no row and a step that never ended.
- On the Network page of Settings the keyboard focus stays in the list
  after Revoke: on the next row, or, once no row is left, on the line
  that says nothing more is allowed.
- `web_fetch`, `web_download` and the other web requests the daemon makes
  follow a redirect only to an `http://` or `https://` URL. A redirect to
  `file:///...` used to be opened like any other hop, and the fetch
  returned that file of the daemon's machine as the page: to the model, the
  transcript and the model's provider. `data:` came back as a page,
  `ftp://` was dialled, and `Location: URL:http://127.0.0.1:8760/...`
  was followed to loopback. That was so wherever the standard library
  carried the request, which is every install without the optional
  `requests` package (the `science` extra installs none, `singlecell`
  brings it in), in every release from 0.2.0 to 1.0.2 that was tried
  (0.2.0, 0.3.0, 1.0.2). `file:` and the `URL:` form were followed under
  every egress mode; the allowlist stopped `data:` and asked about the host
  of an `ftp://` hop. `requests` has no adapter for another scheme: 1.0.2
  beside `requests` 2.34.2 stopped at such a redirect. An endpoint
  registered with a URL of another scheme is never ready.
- The check that keeps `web_fetch` away from loopback, private and
  metadata addresses is made for the host the request dials. A port
  written with an escaped colon (`http://127.0.0.1%3A8760/`) used to be
  checked as a name no resolver knows and then fetched from 127.0.0.1;
  0.2.0, 0.3.0 and 1.0.2 answer that way. A URL with a user name before
  the host (`http://a@host/`) was checked as `host` while urllib resolved
  `a@host`. A checked request now connects to the checked host only; a
  proxy set in the environment is dialled as before.
- A host written with percent-escapes is checked as the host it is.
  `http://gr%61nted.example/` used to be checked as `gr%61nted.example`
  and fetched from `granted.example`: a deny rule for that host did not
  apply to it where a wider rule allowed it, and the approval card named a
  host nobody dials. 0.2.0, 0.3.0 and 1.0.2 read the host the same way. A
  URL saved as a rule is read like a request for it, so a rule pasted with
  an escape in its host now names that host, and `%25` before an IPv6 zone
  id is the `%` it stands for (`http://[fe80::1%25eth0]/` is
  `fe80::1%eth0`); migration 52 rewrites a rule saved earlier under the
  escaped spelling as that host. A URL the rules and the client still read
  differently is not requested: one with a user name before the host
  (`http://user@host/`, `http://user:password@host/`; send credentials
  in a header), one whose escapes decode to a `/`, an `@` or a space in
  the host, one with no host. That holds with
  `OPENAI4S_ALLOW_PRIVATE_FETCH=1` too.
- Where `requests` is installed beside the daemon, a URL with a backslash
  in its authority was checked as one host and sent to another.
  `http://127.0.0.1:8760\@public.example/` passed the loopback check as
  `public.example`, and `requests`, which ends the authority at the
  backslash, fetched it from 127.0.0.1: 0.2.0 and 1.0.2 return the loopback
  page that way (tried with `requests` 2.34.2). A checked request now goes
  through the standard library, which dials the address that was checked,
  and a URL the rules and the client read differently is refused. With the
  check opted out (`OPENAI4S_ALLOW_PRIVATE_FETCH=1`) `requests` still
  carries a request, but only one whose authority is a plain name or a
  bracketed address with a port in digits; a host with an escape in it
  goes through the standard library, and an international name is
  written in its ASCII form first (below).
- Where `requests` is installed, what it read on its own is not read for a
  checked request, which now goes through the standard library: its own
  `certifi` bundle (with none of `SSL_CERT_FILE`, `SSL_CERT_DIR`,
  `REQUESTS_CA_BUNDLE` and `CURL_CA_BUNDLE` set, an `https://` URL is
  verified against the roots OpenSSL finds by default and, on macOS,
  Apple's, as on an install without `requests`), credentials for the host
  from a netrc file (the file `NETRC` names, else `~/.netrc`, else
  `~/_netrc`; its `default` entry where the host has none), and entries of
  `NO_PROXY` that only `requests` matched: an IPv4 network range such as
  `10.0.0.0/8`, and an IPv6 address written without brackets. Entries
  that only the standard library matches now take effect: an IPv6 address
  in brackets and, for a URL that writes its port, an IPv4 address written
  with that port. So list a host in `NO_PROXY` by name or by address, an
  IPv6 address in brackets (`[2001:db8::5]`); with the address check opted
  out keep the address without them too, since `requests` still carries
  such a request (above) and reads `NO_PROXY` its own way. Four more things
  read differently there: an `https://` URL whose host is written with a
  dot at its end fails to verify, a time-out is a `TimeoutError` and an
  error status a `urllib.error.HTTPError` whose text names no URL, the URL
  handed back keeps the case it was typed in, and a `%` that begins no
  escape is sent as typed, where `requests` wrote every `%` of such a URL
  as `%25`.
- A host written as numbers is fetched only as an address in dotted form.
  A resolver reads `16843009`, `0x01010101`, `1.1.257` and `01.01.01.01`
  as 1.1.1.1 (and `2130706433` or `127.1` as loopback) and dials that
  address, while the network rules read the text: a rule denying `1.1.1.1`
  did not apply to `http://16843009/`, and an approval for the number
  opened an address nobody was asked about. 0.2.0, 0.3.0 and 1.0.2 read
  and dial such a host the same way. The web tools now refuse a URL whose
  host is numbers in every part and is not written `a.b.c.d`, with
  `OPENAI4S_ALLOW_PRIVATE_FETCH=1` too, and the kernel's egress proxy
  answers a request for one as a malformed host. Write the address in
  dotted form; a name with digits in it (`3com.example`) is read as before.
- The address check of the web tools refuses 100.64.0.0/10, the shared
  address space of RFC 6598: what a carrier-grade NAT hands out, where one
  cloud keeps its metadata service (100.100.100.200) and where the peers
  of a mesh VPN such as Tailscale live. The check asked six `ipaddress`
  flags and none of them is set for that range, so a URL that named such
  an address, resolved to one or redirected to one was fetched and its
  body returned to the model; every release from 0.1.0 to 1.0.2 answers
  that way (all seven were tried), while the kernel's egress proxy
  already refused the same address to a cell. The check now also asks the
  proxy's question, so `web_fetch`, `web_download`, `web_probe`,
  `web_search` and the daemon's other requests through the same client,
  the endpoint probe, an HTTP MCP connector (and with it the Parallel
  search engine), the Ollama web tools and the Doubao search refuse
  whatever the proxy refuses, and so does `openai4s share import`. To reach
  an address there on purpose, set `OPENAI4S_ALLOW_PRIVATE_FETCH=1`, as for
  any other private address: an MCP server on a mesh VPN needs it, and so
  does an endpoint there with an `http://` URL for the probe to report it
  ready (one with an `https://` URL is reported ready without a probe, as
  before). `share import` has no such switch. The
  check, and the kernel's egress proxy whose question it asks, also refuse
  `fec0::/10`, the site-local IPv6 range that was retired in 2004 and that
  `ipaddress` still counts as global; 1.0.2 let it through.
- A checked request dials the address that was checked. The address check
  looks a host name up once, and the client that then opened the URL
  looked it up again: a name that answered a public address, or nothing,
  to the first lookup and 169.254.169.254 to the second passed the check
  and was fetched from the metadata address. `web_fetch` returned that
  page's body in every release from 0.1.0 to 1.0.2 (all seven were
  tried); in 0.2.0 to 1.0.2 the endpoint probe answered ready for such a
  name, and an HTTP MCP connector sent its `initialize` POST, with the
  headers configured for it, to that address. (0.1.0 has no such
  connector, and its probe makes no address check.) `web_fetch`, the
  endpoint probe and the connector now dial the addresses the check
  returned, and a name with no answer at check time is checked when it is
  dialled. HTTPS still verifies the certificate against the name. Through
  a proxy none of this applies: the proxy resolves the name, as before
  (above). The search
  tools that share the check call a fixed vendor address and are
  unchanged.
- An IPv6 address is one host in every spelling. `2606:4700:4700::1111`,
  `2606:4700:4700:0::1111`, the address with every zero written out and
  the one with its last 32 bits in dotted form are one address to a
  resolver, and the network rules read each as a host of its own: with a
  rule allowing every host, a deny for one spelling let a request for
  another through, to the denied address. An IPv4-mapped address
  (`[::ffff:1.1.1.1]`), which the system dials as the IPv4 address, was
  not covered by a deny for `1.1.1.1` either. Every release from 0.1.0 to
  1.0.2 read no IPv6 address at all: each was the text before its first
  colon, and one that begins with `::`, such as `[::ffff:1.1.1.1]`, was
  read as no host, which the egress allowlist let through without asking
  the list. With the allowlist on and 1.1.1.1 not on it, a `web_fetch` of
  `http://[::ffff:1.1.1.1]/` dialled `::ffff:1.1.1.1` on each of the seven
  release tags (tried on macOS, where such a connection goes out over
  IPv4). From 0.3.0 on, the domains a bound `host_only` Skill declares let
  such a host through as well, in every egress mode.
  A request, a rule, a grant and the kernel's egress proxy now read an
  address in one spelling, the compressed lower-case form, and a mapped
  one as its IPv4 address; a zone id stays only on a link-local or
  multicast address. A rule typed in any spelling is stored in that one.
  Migration 52 rewrites a rule saved earlier in another spelling into that
  one. NAT64 (`64:ff9b::/96`) and
  6to4 (`2002::/16`) addresses stay IPv6 destinations: a rule for the
  IPv4 address inside one does not apply to it.
- A glob typed with a port for a network rule is stored as the glob.
  `*.blocked.example:443` and `blocked.example:*` were kept as typed and
  asked for a colon after a name, which no request's host has: as a deny
  each denied nothing, and as an allow each opened nothing (the same in
  0.2.0, 0.3.0 and 1.0.2, tried at the rule store). They are now stored
  as `*.blocked.example` and `blocked.example`, as `example.org:443` is
  stored as `example.org`. A glob that may be an IPv6 address's
  (`2001:*`, `fe80*:1`, `*:443`) is kept as typed. A deny or an ask
  typed with a character class keeps the class as typed and is stored
  without its port as well: `[!:]*.evil.example:443` as
  `[!:]*.evil.example` (kept whole, and denying nothing, in the six
  releases from 0.2.0 to 1.0.2). Migration 52 rewrites a rule saved
  earlier with its port the way it is stored today. One it keeps as it was
  is read both ways: as a deny it now denies, and as an allow it answers
  nothing and is left out of Settings -> Network until it is saved again.
- A network rule typed as a glob with an international label is stored
  with that label in its ASCII form. `*.bücher.example` was kept as typed,
  and a request's host is asked about as `shop.xn--bcher-kva.example`: as
  a deny the rule denied nothing, and as an allow it opened nothing (the
  same in 0.2.0, 0.3.0 and 1.0.2, tried at the rule store). It is now
  stored as `*.xn--bcher-kva.example`. A label with a wildcard or a
  character class in it (`bü*.example`) has no ASCII form: it is kept as
  typed, matches no host a client dials, and is still listed, so name
  such a label in full. Migration 52 rewrites a rule saved earlier with
  the raw label into its ASCII form. One it keeps as it was is read both
  ways: as a deny it now denies; as an allow it answers nothing until it
  is saved again, and Settings -> Network leaves it out unless it has a
  wildcard at both ends (`*.bücher.*`).
- A URL typed for a network rule with a full stop after it is stored as
  its host: the stop of the sentence it was pasted from is dropped. That
  holds for an IPv6 host in its brackets
  (`https://[2606:4700:4700::1111]:443.`) and for a URL with a `*` before
  an `@` (`https://*@example.org:443.`) as it does for
  `https://example.org:443.`. Migration 52 rewrites a rule saved with
  such a text before the upgrade as that host.
- A character class in a network rule is not made wider by lower case.
  Every release to 1.0.2 kept a rule as typed and matched it against a
  host in lower case, so a class of capitals named nothing:
  `[A-C]x.example` opened no host as an allow and denied none as a deny.
  An allow is now stored in lower case, `[A-C]x.example` as
  `[a-c]x.example`, unless its class would then match a character it did
  not name in either case: `[0-Z]`, which as `[0-z]` takes in `_`, keeps
  its spelling and opens a host that begins with a digit, as it did. A
  negated class is put in lower case as well, and `[!A-Z]x.example`, now
  `[!a-z]x.example`, no longer opens `ax.example`. A deny or an ask keeps
  its spelling and denies what its class matches as typed or in lower
  case, in a name read in lower case: `[A-C]x.example` denies
  `ax.example`, `[0-Z]x.example` a host that begins with a digit, a
  letter or `_`, and `[!A-Z]*.Example.ORG` every host under
  `example.org`. Before the upgrade none of the three denied a host that
  begins with a letter.
- A deny for a name with a sharp s, a final sigma or a zero-width joiner
  in it covers the host a client of either IDNA standard dials. Such a
  name has two ASCII forms: `straße.de` is `strasse.de` by IDNA 2003,
  which the daemon's own tools follow, and `xn--strae-oqa.de` by IDNA
  2008, which `requests`, `httpx` and a curl built with libidn2 follow.
  Every release to 1.0.2 kept the rule as typed and denied neither host.
  A deny or an ask is now stored as `strasse.de` and applies to both, and
  so does one typed `strasse.de`, which used to apply to that host
  alone. An allow opens `strasse.de` alone: a Cell whose client dials
  `xn--strae-oqa.de` asks for that host. Type `xn--strae-oqa.de` to
  allow, or to deny, the 2008 name by itself.
- Changing the decision of a network rule in Settings -> Permissions
  stores the rule again as it would be typed with that decision. 1.0.2
  kept a rule's text as typed and changed the decision beside it. A rule
  kept from before the upgrade as `Example.ORG` (migration 52 rewrites
  such a rule first; this is how one it keeps is changed) and changed from a deny
  to an allow is now `example.org`, in the same rule. Changed back, it
  is a deny of `example.org`, the text as it is stored today, and denies
  what it did. A kept allow comes back that way too, and can then open a
  host it did not: kept as `Example.ORG` it matched no host, and after a
  change to a deny and back it is an allow of `example.org`. A rule this
  build stored comes back as the rule it was. No other rule is
  changed for it, and two changes are refused with a message that says
  why, leaving every rule as it was. One is where another rule already
  holds the text the changed rule would be stored as: change or delete
  that rule, or delete this one. The other is a deny or an ask typed
  with a character class that an allow stores another way: `[A-C]x.example`
  as an allow is `[a-c]x.example`, and `[!A-Z]*.Example.ORG`, which
  closes every host of example.org, is `[!a-z]*.example.org`, which
  opens the few that begin with no letter. Changed back, such a rule
  would be a deny of the allow's text and close less than it did, so it
  is not changed in place: delete it and add the rule you want.
  `POST /permissions` answers these with 409 `rule_change_refused`, and
  with 400 a field that is not a string or a `decision` other than
  `allow`, `ask` or `deny`. An approval card whose answer is remembered
  is not refused for either of these reasons: where the text typed on it
  would be one of these two changes, the answer is stored as a rule
  typed anew is, in the rule
  that holds the stored text or in a new one, and the rule that was not
  changed stays as it was.
- `web_fetch`, `web_download` and `web_probe` request a URL whose host is
  an international name under the name's ASCII form, the one the network
  rules read and the approval card shows: `https://例子.example/` is
  requested as
  `https://xn--fsqu00a.example/`, and that is the URL a fetch hands
  back. A `HEAD` (`web_fetch` with `method="HEAD"`, which is `web_probe`)
  is sent to that name too and hands back the URL it was asked about, as
  it was typed (after `https://` where it was typed with no scheme). A dot
  typed after such a name is not kept: `例子.example.` is
  resolved and requested as `xn--fsqu00a.example`, where a name in ASCII
  keeps its dot. `NO_PROXY` is read against the ASCII name, as 1.0.2 with
  `requests` read it: list `xn--fsqu00a.example` or a suffix of it to
  reach the host directly. An entry in the name's own characters does not
  match; 1.0.2 without `requests` read `NO_PROXY` against the name as
  typed. 1.0.2 reached such a host only where the optional `requests`
  package was installed. Without it, a name with a character outside
  Latin-1 failed before anything was sent (`UnicodeEncodeError`), and a
  name within Latin-1 (`bücher.example`) was sent with its `Host` header
  in raw bytes. A name with a sharp s is requested as IDNA 2003 spells
  it, `straße.de` as `strasse.de`, which is the host a rule typed for it
  names; 1.0.2 with `requests` requested `xn--strae-oqa.de`. Write the
  URL with that ASCII name to reach the 2008 host. A host typed in the
  percent-escapes of its UTF-8 bytes
  (`https://%E4%BE%8B%E5%AD%90.example/`) is requested under that ASCII
  name too, and so is a redirect whose `Location` names such a host, in
  raw UTF-8 or in those escapes. Of these, 1.0.2 reached only a name
  within Latin-1 written in escapes (`b%C3%BCcher.example`), typed or in
  a `Location`, and only without `requests`, with the `Host` header in
  raw bytes; the others failed, with `requests` or without it (measured
  for `例子.example` and `bücher.example`). The endpoint probe, an HTTP MCP
  connector and `share import` send a host as it is written: write theirs
  in ASCII.
- A URL whose host and port are not in ASCII, and cannot be written as
  the ASCII name above, is not requested. `web_fetch`, `web_download` and
  `web_probe` refuse it before the network rules are asked or anything is
  resolved, so no approval card comes up for it, and the refusal says to
  write the host in ASCII, an international name in its `xn--` form. A
  redirect to such a host is refused where it would have been followed.
  This is a host that is not a plain name: one with an escape beside the
  name (`https://bücher%65.example/`, which the client reads as
  `büchere.example`), with a no-break space or a character like `!` in
  it, written in escapes that are not UTF-8 (`https://b%FCcher.example/`),
  with a user name before it; and a port written in digits that are not
  ASCII or with a no-break space beside them. Until now such a URL was
  handed on as it was typed. Most were refused or failed further down
  (`UnicodeEncodeError`), after the rules and the resolver had been asked
  about them, and some within Latin-1 were sent with the `Host` header in
  raw bytes. Of 2,956 such authorities tried, every character of Latin-1
  typed and in escapes in five places, 134 were sent that way; 1.0.2 sent
  770 of them that way without `requests`. 1.0.2 with `requests` sent
  none that way: it requested `bücher%65.example` as
  `xn--bchere-3ya.example` and `例子%65.example` as
  `xn--e-kb7ap09a.example`. Write such a URL with that ASCII name.
- A tab or a line break inside a URL is dropped, as a browser and the
  network rules read it, where the URL is rewritten for the request: where
  it also holds a space, a character outside ASCII or one of
  ``"<>\^`{|}`` (below), where its host is an international name written
  in escapes (`b%C3%BCcher.example`), and in a redirect's `Location`.
  `http://pla<tab>in.example/a b` is requested as
  `http://plain.example/a%20b`. A URL rewritten this way is put together
  again from its parts, so its scheme is also sent in lower case and a `?`
  or a `#` with nothing after it is dropped; the port is kept as typed. In
  a URL that is plain ASCII with none of those, whose host is not
  rewritten, a tab or a line break is still refused, as 1.0.2 refused every
  URL with one in its host (`InvalidURL`).
- A URL whose port is not written in ASCII digits, or is above 65535, is
  not requested: `web_fetch`, `web_download` and `web_probe` refuse it as
  a URL that names no host and port, with nothing resolved or dialled, and
  an endpoint's readiness probe reports it as not ready. Until now the
  port was read with `int`, which takes white space around the digits, a
  sign and an underscore: `http://host:%208080/`, `http://host:+8080/` and
  `http://host:8_080/` were dialled on 8080 and named to the server by
  the text that was typed, `http://host:%0D%0A%098080/` in a `Host`
  header folded over two lines, and a line feed or a carriage return
  alone ended in a bare `ValueError`. A port above 65535 was dialled
  modulo 65536 on Linux (glibc), under a `Host` with the number written,
  and failed to resolve on macOS. 1.0.2 behaves the same from `web_probe`,
  and from `web_fetch` where `requests` is not installed; where it is,
  `requests` refuses such a URL itself. Write the port in digits.
- A `web_fetch` or `web_download` call whose URL is refused for the way it
  is written is refused before anyone is asked about it. That is a URL of
  the kinds above: a host and port that are not ASCII and cannot be
  written so, a user name before the host, a host the client and the
  network rules read differently, a host written as numbers that is not
  an address in `a.b.c.d` form, a port that is not one, and a URL that
  names no host. The tool refused such a URL after the Host had raised an
  approval card for the call: a download's own card, and under egress
  mode `ask` the domain card, which named the host the rules read in a URL
  that was never requested, so an approval "always" granted that host. Now
  no card is raised, and the call is refused in the words the tool uses.
  It is refused also where the fetch would have gone by the Ollama web
  tools, which read a URL their own way. A redirect to such a URL is
  refused where it would have been followed, and no card is raised for
  that hop either: under `ask` the domain card for the host the rules
  read in the `Location` came first, and an approval that was remembered
  stored a rule for that host. Under `allowlist` such a URL, typed or in
  a `Location`, is answered with this refusal; a user name, a port with
  a plus sign, a port above 65535 and a host in numbers were answered
  with the list's, which says to ask for that host to be approved.
- A permission rule for `web_fetch` or `web_download` is asked about the
  host the request goes to. It was asked about the URL as typed: what
  followed a lower-case `http://` or `https://` (and a `www.`), up to the
  first slash. So a deny of `plain.example` denied
  `https://plain.example/x` and let the same host through written with
  `:443`, in capitals, with a dot after it, with `?x` or `#x` and no
  slash, with an escaped letter, in full-width letters, or after
  `HTTPS://`. For a URL after `HTTPS://` the text was `HTTPS:`: that was
  the target on the approval card, an "always allow" stored it, and the
  rule then answered for every URL written that way, whatever its host.
  A query went into the text too, so the card of `https://host?*` stored
  a pattern. Every release through 1.0.2 asks its rules about the same
  text (`web_download` since 0.2.0). Now the text is the host as the
  network rules read it: in lower case and in ASCII, without `www.`, and
  with the port where the URL names one that is not its scheme's own
  (`plain.example`, `plain.example:8443`, `[::1]:8080`). The card shows
  it and a wider scope stores it. A deny or an ask is matched against
  that host in whatever spelling the rule holds, short of percent-escapes
  in a rule typed without a scheme and of numbers that are not an address
  in dotted form (a deny of `pl%61in.example` or of `16843009` still
  answers only for a URL written so), for every port where the rule names
  none and for its own where it names one; a rule typed with 80 or 443 is
  also one for a URL that names no port, and one typed with `www.` is one
  for the host without it (`www.plain.example` denies
  `https://plain.example/`). So that no deny or
  ask answers for less than it did, it is asked about two more texts: the
  host with the `www.` the request names, and the text every release
  asked by. A deny of `*.plain.example` therefore answers for
  `https://www.plain.example/`, which 1.0.2 denied only written as
  `WWW.` or with no scheme, and a deny kept from an earlier card
  (`pl%61in.example`, `plain.example?x`, `HTTP:`), or one with a pattern
  in its port (`plain.example:4*` for a URL typed with `:443`), still
  answers for the URL it answered for. A deny or an ask stored with a
  blank before or after it (`' *'`) is read without the blank. Neither the
  Permissions page nor an approval card stores one, since both trim what
  is typed: `POST /permissions` and `POST /frames/{fid}/decision` keep the
  text they are given, in 1.0.2 the latter, given none, stored the call's
  target as it was cut from the URL (`https:// plain.example/x` as
  `' plain.example'`), and an imported session brings its rules as they
  are. In 1.0.2 such a rule matched only where the text it was asked about
  had the same blank at the same end (`' *'` matched
  `https:// plain.example/x`); now it matches what its text does, every
  host for `' *'`. An allow answers for the text it holds, so one stored
  under another spelling stops answering for the URLs it was stored for:
  `Plain.Example` and `HTTPS:` answer for no request that is sent,
  `plain.example:443` only for a URL that names port 443 over `http://`,
  and an IPv6 address in brackets with no port (`[2606:4700:4700::1111]`,
  as an earlier card stored it) for none. Where no other allow answers,
  the call is asked about again, and refused where nobody is there to
  answer: that is `web_download`, and `web_fetch` where its shipped allow
  of `*` was removed. Delete such a rule in Settings → Permissions and
  allow the host again.
- An allow of `web_fetch` or `web_download` for an IPv6 address with a
  port answers for that address alone. The card of such a URL holds
  `[2001:db8::1]:8443`, and "always allow" stores it. A rule's text is a
  pattern, in which brackets hold a set of characters, so the allow also
  answered for a host named by one character of the address on that port
  (`http://d:8443/`, `http://b:8443/`), in every release through 1.0.2
  (`web_download` since 0.2.0). Now an allow whose text begins with an
  address in brackets must match with the brackets read as text as well.
  It is never wider than the pattern typed: with a pattern after the
  address (`[::1]:*`) it answered for no address before and answers for
  none now. To allow an address on every port a URL names, write the
  opening bracket as text, `[[]::1]:*`; on its scheme's own port the text
  is the address without brackets, `::1`: an allow stored as
  `[2606:4700:4700::1111]` by an earlier card, for a URL with no port,
  answers for nothing now. A deny or an ask still reads brackets as a set
  and is read as the address as well, so a deny of `[::1]:*` now answers
  for `http://[::1]:8080/` and for `http://[::1]/`.
- A redirect to a host that a deny of `web_fetch` or `web_download` names
  is not followed. The tool's rule was asked about the first URL of a call
  and about no other, so a server the rule let through could answer with a
  `Location` on a host it denies, and the request went there: with the
  network rules off nothing else is asked about a redirect, and under `ask`
  one to an approved host is followed. Now a deny is asked about every
  redirect too, by the same texts (the host, and its port where that is not
  the scheme's own; with its `www.`; and as every release read a URL),
  before any approval card for that host. An ask is for
  the call and is asked about the first URL alone. Fetches the daemon makes
  for another tool follow redirects as before. So does a page fetched by
  the Ollama web tools, where those are configured: that service follows
  a redirect on its own side, and neither the network rules nor the tool's
  deny is asked about it. That route is not taken under the egress mode
  `ask` or `allowlist`, or where a deny of `web_fetch` or of
  `request_network_access` applies (below).
- An endpoint's readiness probe follows a redirect only within the origin
  it was sent to: the same scheme, host and port. It used to follow any
  redirect, so an endpoint that answered its live route with
  `Location: http://127.0.0.1:<port>/...` made the probe report whether
  that loopback port answers, which is the scan the probe's address check
  exists to stop (0.3.0 and 1.0.2 answer that way). A live route that
  redirects to another host, port or scheme now reads as not ready: point
  `live` at the final URL. The three are compared as they are written, so
  a `Location` that spells out the scheme's own port (`https://host:443/...`)
  where the endpoint's URL does not, or the reverse, is another origin
  too. An endpoint whose URL is not `http://` or `https://` is never
  ready, the daemon's own included.
- `openai4s share import` checks every redirect of the download itself, and
  follows three at most. Until now the download was handed to a client that
  follows redirects on its own, so only the link that was typed was checked:
  a share server could answer with a `Location` on plain `http://`, on
  `ftp://`, or on a loopback, private or metadata address, and the import
  went there (every release that has the command, through 1.0.2). The
  import also dials the address it checked, so a name that answers a public
  address to the check and another one to the client is not followed there.
  The loopback exemption of `OPENAI4S_SHARE_ALLOW_INSECURE=1` is for the
  link that was typed and for a redirect a loopback server sends; a redirect
  from a public server into this machine is refused. A redirect keeps the
  path it names; one whose `Location` names a host outside ASCII is not
  followed, and one whose `Location` is no URL ends the import.
- A URL whose host is longer than a host's name can be, 253 characters, is
  not requested. `web_fetch`, `web_download` and `web_probe` refuse it
  before the network rules are asked or anything is resolved, a redirect
  to such a host is not followed, and an endpoint at one reads as not
  ready. 1.0.2 handed such a host to the resolver, which answers for none.
- A URL with a space, a character outside ASCII, or any of ``"<>\^`{|}``
  in its path or query is requested with those written as percent-escapes:
  `https://zh.wikipedia.org/wiki/蛋白质`, an old DOI
  (`...35:4<425::AID-JBM3>3.0.CO;2-G`), a query with `{a,b}` or `a|b`.
  `requests` sent all of them escaped. Where the standard library carried
  the request in 1.0.2, which is every install without `requests` and
  `web_probe` on every install, a space or a character outside ASCII
  failed before anything was sent, and the nine others went out as they
  are, which some servers answer with a 400.
- A response that ends before the length it declared is an error
  (`ResponseCutShort`), not a shorter page. The standard library hands back
  what arrived, so without `requests` 1.0.2 returned half a file as the
  whole of it, and `web_download` put it in place of the file that was
  there; with `requests` 1.0.2 failed on it, as every install does now. A
  body sent in chunks, or with no declared length, is read as before.
- A `user_agent` with a line break in it is refused before anything is
  sent, and so is a line break in any other header of these requests. The
  standard library refuses a bare line break and lets one followed by a
  space or a tab through, which goes out as a second line.
- `science_import_dataset` reads a deny of `web_download` the way the tool
  does before it starts: a deny of the repository's host written
  `ZENODO.ORG`, `zenodo.org:443`, `www.zenodo.org` or `zenodo.org.` now
  refuses the import. 1.0.2's check did not read such a deny as one for
  `zenodo.org`, and the import went on to its own permission check, which
  asks, or lets the import through where a rule for it allows it.
- A model request that got no byte of a response, not even a status
  line, within `OPENAI4S_LLM_TIMEOUT` (120 seconds by default) is sent
  once more, where it used to end the turn. Only that case is new: the
  request is sent again at most once per call for it, and
  `OPENAI4S_LLM_MAX_RETRIES=0` turns it off as it turns off every retry.
  The failures that were retried still are, as far as the retry policy
  allows: HTTP 408, 425, 429, 500, 502, 503 and 504; a rate-limit,
  overload or server error the provider sends inside a stream before any
  output; before the call wrote a byte of any request, a connect that
  was refused, dropped or timed out, a host name that did not resolve,
  or a TLS handshake that failed for a reason other than its
  certificate; and, once per call, a stream that opened and then sent
  nothing for the whole read timeout before its first event. Every other
  failure still ends the call, among them a response that stalls after
  its first byte in any other way, a connection reset after a request
  was written, any other HTTP status, and a second request that gets no
  byte of a response either. The provider may have worked on the first
  request as well, so it can bill both, and the first is recorded as a
  model call of its own whose usage is unknown: `GET /usage` counts it
  under `unknown_calls`, and in team mode it writes the same
  `llm_*_unknown` rows as a call whose usage the provider did not
  report, which a token quota refuses the rest of its window on. Auto
  Mode still charges such a call its whole token reservation, as when
  the timeout ended the call, although the answer reported its usage:
  that reservation covers every send the retry policy allows, and what
  the first request cost is unknown. The call's model reservation counts
  both requests. While the second request is out the turn says so: the
  status row reads "Retrying (attempt 2 of 3)" beside "the model service
  sent no response for too long", from a `model_wait` event whose
  `reason` is the new `header_timeout`, and a line in the turn's text
  says the request is being sent once more. The call's `model_call`
  record names it in `retried_after` (`header_timeout`), and a turn that
  the second request ends says that the one automatic retry got no
  response either. In `<data_dir>/logs/events.log` such a request's
  `llm.call.error` line has `reason` `timeout` and `error`
  `ResponseHeaderTimeoutError`, where it had `transport` and
  `TransportError`, and the `llm.call.retry` line before the second
  request has the same `reason`.
- A sub-agent given `output_schema` is told the fields it must return:
  its brief lists them, with the type and description `properties`
  gives each, and says how to return them. `finalize_response` takes an
  optional `fields` object for them, which the parent reads lifted into
  the child's `output`, as it reads the keys of a `host.submit_output`
  dict. What `fields` holds answers to the checks the top level does: a
  turn that ran no cell and no tool cannot report `metrics` or
  `artifacts` there either, and a `main_table` object there needs
  `columns` and `rows` or a `path`. A result missing a field is sent
  back to the child once, saying what is missing and how to return it,
  where it used to end the child as failed at once; the next result is
  accepted, or failed as before when it is still short. A child that
  stops before it sends another result, as when the reminder came on its
  last turn, is reported with the result that was sent back: failed,
  naming the missing field. An `output_schema` whose `type` is `array`,
  `string` or `number` is treated the same way: the brief says under
  "## Required output" that the result must be a list, a string or a
  number, a result of another kind is sent back once where it too used
  to fail the child at once, and a child that stops before it sends
  another result is reported failed with the one sent back. A child that
  declares its task `partial`, `blocked` or `failed` is not sent back.
  The system prompt, the `delegate_task` tool and `help(host.delegate)`
  describe the parameter.
- A network rule that would match no request is not saved. `10.0.0.0/8`,
  a text of only spaces, a name with a path (`example.org/data`), and an
  allow that begins with a bracket that opens no address (`[::1]*`, which
  was stored with a literal bracket no host begins with) were saved and
  matched nothing; Settings -> Network left them out of what is in effect,
  and nothing told whoever wrote them. Settings -> Permissions and
  `POST /permissions` now refuse such a rule with `400
  network_rule_refused` and a message naming the forms a network rule
  takes: a host (`example.org`, which covers the names below it), a glob
  of hosts (`*.example.org`), an IP address, or a URL, which is stored as
  its host. A rule is judged the way the gate reads its decision, so a
  deny typed with a character class that matches hosts (`[::1]*` denies
  every host that begins with `1` or `:`) is saved as before. An approval
  card answered for the session, the project or always, with such a text
  in its box, is not taken: `POST /frames/{fid}/decision` answers `400
  network_rule_refused`, nothing is recorded, and the card stays up to be
  answered again. A rule saved before the upgrade that matches nothing is
  kept by migration 52 and listed there as kept; changing its decision to
  one under which it would still match nothing is refused, and it can be
  deleted. A session package whose network rule matches nothing is
  imported without that rule.
- `request_network_access` asks about one host. A request whose domain has
  a wildcard in it (`*`, `*.example.org`) or names no host is refused
  before any card, through the model's tool and from a Cell alike,
  whatever rule stands, with a message saying to name the one host. The
  card used to read `*`, and "always allow" saved a rule that answered
  every later request without a card. A person can still write a wildcard
  rule in Settings -> Permissions. The domain is judged as a client dials
  it, in ASCII, and as the rule its card would remember is stored, so a
  name the IDNA codec cannot spell as a host in ASCII is refused the same
  way: `＊.com.` (a full-width star) with a soft hyphen after the last dot
  raised a card, and "always allow" saved the rule `*.com`.
- A `web_fetch` or `web_download` URL whose host has a `*` in it
  (`http://*.example/x`, `https://*/x`, or `%2A` in the host) is refused
  for the way it is written, before any card, as one with a user name
  before the host is: the first URL and a redirect alike, and whatever
  route the fetch would have gone by. No one host was ever requested for
  such a URL, but under `ask` the domain card, and a download's own card,
  named `*.example` or `*`, and "always allow" saved a rule for every host
  it matches. A `*` in a path or a query is sent as before.
- Where the egress mode is `ask` or `allowlist`, or a deny rule for
  `web_fetch` or for `request_network_access` applies to the session (in
  its conversation, its project or globally, a rule written for every tool
  included), `web_fetch` no longer hands a page to the Ollama web tools,
  even where those are configured: the daemon fetches the page itself, so
  that every redirect is checked as one of its own fetches is, against the
  `web_fetch` deny and, under `ask` or `allowlist`, against the network
  rules. Under the mode `off` nothing asks a deny for
  `request_network_access` about the page or its redirects: in that mode
  the network rules are asked about no fetch, and of each hop only the
  `web_fetch` deny is asked. There that deny changes only who fetches the
  page. `ask` is the default mode, so with the defaults the daemon fetches
  every such page itself. The cost is the conversion: such a page is turned
  into markdown by the daemon's own converter, not by that service, and its
  result carries no `source: "ollama"`. Under the mode `off` with no such
  deny, a markdown or text page is handed to the service as before.
- The data directory now keeps an empty `openai4s.db-journal` next to
  `openai4s.db`; 1.0.2 deleted it after each write. Copy it together with
  the database.
- On Linux, a team-mode kernel now starts under bubblewrap. Its sandbox
  hides the data directory behind an empty mount that it then makes
  read-only, and the masks for the database and the access token in that
  directory were added after that, where bubblewrap cannot place them. The
  database is always there, so the sandbox self-test failed and each team
  kernel was refused with `bwrap: Can't create file at
  <data directory>/openai4s.db: Read-only file system`. No Cell ran outside
  the sandbox: a team kernel does not start without it. 0.2.0 to 1.0.2
  build the command in the same order (read from the code, not run on
  those releases).

## Upgrading to 1.0.2 (schema 43 → 45)

Stop the daemon (`openai4s stop`, then check `openai4s status`) and copy the
whole data directory while nothing is running, including any
`openai4s.db-wal` or `openai4s.db-journal` file:

```bash
cp -aH ~/.openai4s ~/.openai4s-before-1.0.2
```

Where the data directory is, and what to back up for a container, is the same
as in "Upgrading to 1.0.1" below. For an existing PyPI installation, activate
its environment and run
`python -m pip install --upgrade "openai4s[science]==1.0.2"`. For a source
checkout, `git fetch --tags && git checkout v1.0.2 && git submodule update --init third_party/OpenMHS`,
then `./setup.sh`.

The first command that opens the database migrates it from schema 43 to 45.
Migration 44 adds one nullable column and migration 45 creates one table,
which starts empty; each records itself in `schema_migrations`, and no row
that 1.0.1 stored is rewritten or removed:

| Version | Adds |
| --- | --- |
| 44 | `execution_log_inlined_script`: the `inlined_script` column of `execution_log`. A Cell whose code only runs a workspace script (`exec(open("x.py").read())`, `runpy.run_path`, `%run`, R `source("x.R")`) keeps that script as it was when it ran, up to 256 KB, so the Notebook and both `.ipynb` exports still show and re-run it after the file is edited or deleted. Cells recorded before the upgrade keep NULL |
| 45 | `message_admissions`: submission receipts for plain messages, so a browser whose `POST /frames/{fid}/message` answer was lost asks what happened instead of sending the turn again |

This upgrade path — data written by the 1.0.1 Linux x86_64 bundle, migrated
and read back by the 1.0.2 bundle, then the pre-migration copy restored and
read by 1.0.1 again — is the one the release ran before it was published; see
"How a release tests the upgrade" at the end of this page.

As in every upgrade, the migration first copies the database to a file named
for the schema it is leaving (`openai4s.db.v43.bak` for a 1.0.1 database) and
deletes that copy once it succeeds, so it is not a way back. Downgrade is
unsupported: 1.0.1 refuses a schema 45 database with `future_schema` before it
writes anything. To go back to 1.0.1, stop 1.0.2 and restore the copy you
made:

```bash
mv ~/.openai4s ~/.openai4s-1.0.2
cp -a ~/.openai4s-before-1.0.2 ~/.openai4s
```

Install 1.0.1 again before anything opens the restored copy: for PyPI,
`python -m pip install "openai4s[science]==1.0.1"`. Anything created under
1.0.2 is absent from that copy.

What an API client sees change:

- Each entry of `GET /frames/{fid}/execution-log` and each
  `notebook_cell_finished` event carry `inlined_script`, which is null for
  every other Cell.
- `POST /frames/{fid}/message` accepts an optional `client_request_id`
  (32 lowercase hex characters, `wait:false`, no `annotation_ids`), and its
  202 then carries `admission_state`. `GET /frames/{fid}/message-admissions/{client_request_id}`
  answers what became of it. A request without the field gets the 1.0.1
  response unchanged.
- The public failure `code` of a model call that the provider refused is now
  named by what was proven: `llm_authentication_failed` (HTTP 401),
  `llm_access_denied` (403), `llm_model_unavailable` (404 with the provider
  code `model_not_found`), `llm_request_target_not_found` (any other 404) and
  `llm_endpoint_unreachable` (connection refused or host not resolved before
  a request was sent). In 1.0.1 a 401 or 403 read `llm_auth_rejected` and a
  404 read `llm_model_not_found`; those two codes remain only for the same
  provider codes on another status. Failures stored by 1.0.1 keep their codes.
- `GET /onboarding` adds `completed_explicitly`; `complete` keeps its meaning.
- A package install is approved one request at a time. A standing allow rule
  for an install that 1.0.1 stored is ignored, and `POST /permissions` refuses
  a new one with 400 `install_rule_refused`.

## Upgrading to 1.0.1 (schema 36 → 43)

Stop the daemon (`openai4s stop`, then check `openai4s status`) and copy the
whole data directory while nothing is running, including any
`openai4s.db-wal` or `openai4s.db-journal` file:

```bash
cp -aH ~/.openai4s ~/.openai4s-before-1.0.1
```

The data directory is `~/.openai4s` unless `OPENAI4S_DATA_DIR` names another
one. The container image keeps its data at `/data` (`OPENAI4S_DATA_DIR=/data`):
that is the `openai4s-data` named volume in `compose.yaml`, or the
`openai4s-data` PersistentVolumeClaim in `deploy/kubernetes.yaml`. Stop the
container, or scale the Deployment to zero, and back up the volume or the PVC
before you start the 1.0.1 image.

For an existing PyPI installation, activate its environment and run
`python -m pip install --upgrade "openai4s[science]==1.0.1"`. For a source
checkout, `git fetch --tags && git checkout v1.0.1 && git submodule update --init third_party/OpenMHS`,
then `./setup.sh`.

The first command that opens the database migrates it from schema 36 to 43.
`doctor` and `diagnostics` inspect the schema without upgrading it: `doctor`
reports the pending upgrade as a warning, and `diagnostics` records it in its
bundle. Migrations 37 through 43 belong to the agentic RL runtime (see
[rl/README.md](rl/README.md)). They create `rl_*` tables and indexes, which
start empty, and record themselves in `schema_migrations`; no table, index or
row that 1.0.0 stored is altered or removed. Each one adds:

| Version | Adds |
| --- | --- |
| 37 | `rl_runtime`: the trajectory tables (episodes, observations, decisions, segments, execution events, reward annotations, cost records) and the run receipts table |
| 38 | `rl_dataset_snapshots`: dataset snapshot metadata |
| 39 | `rl_segment_parent`: the `parent_segment_id` column of `rl_segments` and its index, only where they are missing; migration 37 already creates both, so on this upgrade it adds nothing |
| 40 | `rl_budget_ledger`: budget ledgers and their allocations |
| 41 | `rl_resource_admission`: resource admissions and their allocations |
| 42 | `rl_phase_bindings`: owner-fenced phase bindings |
| 43 | `rl_run_results`: run requests, frozen run results and step receipts |

The only `ALTER TABLE` among them is in migration 39, and it runs only when
`rl_segments` lacks `parent_segment_id`. Migration 37 creates `rl_segments`
with that column in the same upgrade, so the `ALTER TABLE` does not run. The
table definitions are in `openai4s/storage/rl.py` and
`openai4s/storage/rl_runs.py`.

Before it changes anything, the migration copies the database to a file named
for the schema it is leaving (`openai4s.db.v36.bak` for a 1.0.0 database). A
successful migration deletes that copy, so it is not a way back. If a step
fails, the database is rolled back to the schema it had (36 for a 1.0.0
database), the copy is kept, and the command stops with one `error:` line that
names it; `openai4s serve` and `openai4s run` then exit with status 2, and
re-running the upgrade is safe.
Until an upgrade succeeds, `doctor` fails its data check (exit 2) and names the
kept copy.

Downgrade is unsupported. A 1.0.0 daemon pointed at the upgraded database stops
before it writes and reports `future_schema` with both version numbers. That
stop does not restore the previous rows. Stop 1.0.1 first. The way back is the
directory copy you made before upgrading:

```bash
mv ~/.openai4s ~/.openai4s-1.0.1
cp -a ~/.openai4s-before-1.0.1 ~/.openai4s
```

Install 1.0.0 again before anything opens the restored copy: for PyPI,
`python -m pip install "openai4s[science]==1.0.0"`; for a source checkout, the
`v1.0.0` steps in the next section; for a container, the 1.0.0 image on the
restored volume. A 1.0.1 command that opens the copy migrates it to schema 43
again. Anything created under 1.0.1 is absent from that copy.

## Upgrading to 1.0.0 (schema 35 → 36)

Stop the daemon (`openai4s stop`, then check `openai4s status`) and copy the
whole data directory while nothing is running, including any
`openai4s.db-wal` or `openai4s.db-journal` file:

```bash
cp -aH ~/.openai4s ~/.openai4s-before-1.0.0
```

For an existing PyPI installation, activate its environment and run
`python -m pip install --upgrade "openai4s[science]==1.0.0"`. For a source
checkout, `git fetch --tags && git checkout v1.0.0 && git submodule update --init third_party/OpenMHS`,
then `./setup.sh`.

The first command that opens the database migrates it from schema 35 to 36.
Schema 36 adds the `dataset_verification_receipts` table: a dataset's
verification is shown only with a Host-owned receipt bound to the exact
version, source and bytes. Historical artifact sources are kept unchanged and
no receipt is inferred for them, so their verification status reads as
unknown. `doctor` and `diagnostics` inspect the schema without upgrading it.
Downgrade is unsupported: 0.3.1 refuses schema 36, and the copy you made is the
way back.

The OpenMHS lab is opt-in. An installation that never runs `openai4s lab`
changes nothing else; `OPENAI4S_OPENMHS=off` turns OpenMHS discovery off. See
[openmhs.md](openmhs.md).

## Upgrading to 0.3.1 (schema 32 → 35)

Schema 33 rewrites judge audit rows that are already stored, and a successful
migration then deletes its own pre-upgrade copy. That copy is not a way back
to the previous release. Copy the data directory yourself before you upgrade.

### Stop the daemon and copy the data directory

Stop the daemon before you install or start 0.3.1. Run
`openai4s stop`, or quit the app, and check with `openai4s status` that no
daemon is still running. A process still running a build that has
`host.judge` but not this release's audit projection, such as a source
checkout made during 0.3.1 development that still reported 0.3.0, can store a `judge`
row with the original arguments after this upgrade has committed, and step 33
does not run again. The published 0.3.0 package has no `host.judge` and writes
no `judge` rows. The committed `user_version` is 35.

Then copy the whole data directory while nothing is running. It holds
artifacts, logs, and the access token, as well as the database. Include any
`openai4s.db-wal` or `openai4s.db-journal` file beside `openai4s.db`:

```bash
cp -aH ~/.openai4s ~/.openai4s-before-0.3.1
```

The data directory is `~/.openai4s` unless `OPENAI4S_DATA_DIR` names another
one.

The container image keeps its data at `/data` (`OPENAI4S_DATA_DIR=/data`).
That is the `openai4s-data` named volume in `compose.yaml`, or the
`openai4s-data` PersistentVolumeClaim in `deploy/kubernetes.yaml`. Stop the
container, or scale the Deployment to zero, and back up the volume or the PVC
before you start the 0.3.1 image.

This release stops at schema 35. Later releases go further: 1.0.0 opens
schema **36** and 1.0.1 opens schema **43**. Migration 36 adds the
`dataset_verification_receipts` table (see the 1.0.0 section above); migrations
37 through 43 add the `rl_*` tables of the agentic RL runtime (see the 1.0.1
section above). All of them are additive after the 0.3.1 schema-35 boundary.

### Install 0.3.1 after the backup

For an existing PyPI installation, activate its virtual environment and install
the [0.3.1 package](https://pypi.org/project/openai4s/0.3.1/):

```bash
source ~/.venvs/openai4s/bin/activate   # use your existing environment's path
python -m pip install --upgrade "openai4s[science]==0.3.1"
openai4s --version
```

For a new environment or a move from an older macOS app, follow the
[startup guide](startup-guide.md). The core-only package is `openai4s==0.3.1`;
use `openai4s[science,chemistry]==0.3.1` if you also need RDKit.

Linux and Windows/WSL2 packages, `SHA256SUMS`, and the evidence archive are on
the [GitHub release](https://github.com/PKU-YuanGroup/OpenAI4S/releases/tag/v0.3.1).
Follow the [Linux instructions](../README.md#linux-app-no-toolchain-required)
or [Windows/WSL2 guide](windows-wsl.md#english) after stopping the old daemon.
The release ZIP is complete; no split-file restoration is needed.
macOS uses PyPI because 0.3.1 does not include a DMG.

Containers use the public
[`ghcr.io/pku-yuangroup/openai4s:0.3.1`](https://github.com/orgs/PKU-YuanGroup/packages/container/package/openai4s)
image (`linux/amd64`). Recreate the stopped container with the same backed-up
data volume; the [Docker guide](docker.md) covers the settings. Keep the tag
pinned to `0.3.1` instead of `latest` when you need a fixed version.

After installation, `openai4s --version` should report `0.3.1`. Start the new
daemon only after completing the backup; the first database open performs
the migration below.

### What schemas 33 through 35 change

The first command of 0.3.1 that opens the database migrates
`<data_dir>/openai4s.db` from schema 32 to schema **35**. Starting the daemon
or running `openai4s run` both do this. `openai4s doctor` and
`openai4s diagnostics` still only read the schema version. The upgrade
commits the new schema in one transaction. A failure rolls the database back
to the schema it had.

The copy beside the database is named for the schema being left. A database
at schema 32 is copied to `openai4s.db.v32.bak`. A successful migration
deletes `openai4s.db.v32.bak`. A database still below schema 32 uses the name
in the 0.2.x section (`openai4s.db.v27.bak` when it is leaving schema 27) and
is migrated through to the new schema in that same open. On failure the
database stays at the schema it had, the copy is kept, and the command stops
with one `error:` line that names the copy. `openai4s serve` and
`openai4s run` then exit status 2. Re-running the upgrade is safe.

The copy holds the original judge text. After a successful upgrade it is
gone. Keep the directory copy from the previous section if you may need the
old data.

| Version | Change |
| --- | --- |
| 33 | `redact_judge_host_call_args`: rewrite stored `judge` rows in `host_call_log` |
| 34 | `background_exec_receipts`: add the table; existing rows stay as they are |
| 35 | `project_source_folder`: add nullable `projects.folder_path`; existing projects have no folder attached |

During the rewrite the connection sets `PRAGMA secure_delete = ON`, then
restores the previous mode by name (`OFF`, `ON`, or `FAST`) before the
transaction commits. With `secure_delete` on, SQLite overwrites the bytes
that the `UPDATE` replaces with zeros.

A preview that is already byte for byte what a new write stores is left
unchanged, including `<invalid template>`, `<unknown template>`, and a params
marker. A preview that names a template id counts as one only while the
judgment registry still resolves that id; otherwise it is treated as raw,
becomes `<unknown template>`, and loses its params marker. A
raw preview that begins with a template id the judgment registry can resolve
keeps that id, replaces the state with `<redacted judge state>`, and drops
params. A raw preview that begins with an id matching
`^[A-Za-z0-9_.:-]{1,100}$` which the registry does not resolve becomes
`<unknown template>`. Every other raw preview becomes the state-only marker
`[{"state": "<redacted judge state>"}]`.

Bytes from a row deleted before the upgrade can remain in free pages. This
migration does not read those pages. Stop the daemon and run `VACUUM` when
those leftover bytes have to be gone:

```bash
sqlite3 ~/.openai4s/openai4s.db 'VACUUM'
```

The container image has no `sqlite3` command. With the service stopped, run
`VACUUM` on `/data/openai4s.db` through Python's `sqlite3` module from a
one-off container that mounts the same volume.

### Downgrade

Downgrade to the previous release is not supported.

A 0.3.0 daemon pointed at the upgraded database stops before it writes and
reports `future_schema` with both version numbers. That stop does not restore
the previous rows. 0.2.0 does not check the schema version, so pointed at
this database it opens it and writes. Stop 0.3.1 first. The way
back to the previous data is the directory copy you made before upgrading:

```bash
mv ~/.openai4s ~/.openai4s-0.3.1
cp -a ~/.openai4s-before-0.3.1 ~/.openai4s
```

Anything created under 0.3.1 is absent from that copy. A
`.v32.bak` kept after a failed migration is the pre-migration file for that
failed attempt. It is the wrong file to keep as your rollback copy: a
successful migration deletes it, and until then it holds the unredacted judge
text.

### Local project source folders

A standalone loopback daemon can now attach a local source folder to a project.
Existing projects remain unbound until you choose a folder. The grant is read-only:
browse and read its subfolders, then import selected files into the separate
session workspace for Python/R analysis. Source folders are not moved or deleted
when you delete a project. Team mode and remote deployments cannot attach host
folders. See [the workbench guide](webapp.md).

### Egress allowlist

`OPENAI4S_EGRESS=allowlist` still keeps host-side `web_fetch`, `web_search`,
and the authorized `host.bash` preflight on the domain allowlist. A new
Python or R Cell is admitted only when that Cell's kernel has measured a raw
network block: `enforced` is true, `self_test_passed` is true, and
`network_policy` is `blocked`. Otherwise the Cell ends with
`egress_boundary_unavailable`.

`OPENAI4S_KERNEL_SANDBOX=auto` admits the Cell when the self-test passes and
still reports `network_policy=blocked`. `enforce` refuses to start the kernel
instead of degrading. A remote kernel reports `network_policy` `unproven` and
is refused for as long as allowlist stays on. The default
`OPENAI4S_EGRESS=off` does not add this gate. A Cell that is already running
is left alone; the mode is read again at the next Cell.

In an unprivileged container, bubblewrap cannot create its namespaces, so
`auto` degrades and allowlist refuses every new Python and R Cell. Admitting
Cells there means `OPENAI4S_EGRESS=off`, or a container privileged enough for
`enforce` to establish the boundary. See [docker.md](docker.md).

A Web Agent Cell carries `egress_boundary` on its result. The Notebook REPL
route returns only an `error` that starts with
`egress_boundary_unavailable:`. Inside the daemon, a Python bootstrap that
fails before the worker is published raises an error that starts with
`kernel bootstrap failed: egress_boundary_unavailable:`, and a new R worker's
refusal reaches the Cell service as
`R kernel unavailable: R kernel bootstrap failed: egress_boundary_unavailable:`.
While allowlist is on, both end the Cell as `egress_boundary_refused`.

These limits match [security.md](security.md) and stay for a later version:

- Lifecycle entry points do not project `egress_boundary_refused`.
  `start_kernel` and `set_env` answer a boundary refusal with a generic
  HTTP 500. `restart_kernel` on a live worker reports success, and the next
  Cell is refused. A pending environment change applied at the start of an
  Agent turn fails that turn.
- Recovery replay, the Jupyter bridge, and benchmark steps let
  `EgressBoundaryUnavailable` propagate as an ordinary error.
- A cluster allocation is released the first time a Cell is refused for this
  boundary.
- A delegated sub-agent inside the Web daemon may write the refusal line to
  stderr.
- The gate runs once per Cell. Code the interpreter runs while the worker
  process starts, including `.pth` files and `sitecustomize`, is outside the
  Cell admission check.

### Access token in logs and launchers

Startup logs and container logs omit the access token. The listening line,
the already-running notice, and daemon logs print the plain origin. Under
that line, single-user mode tells you to run `openai4s url`, and team mode
prints `/login`.

In single-user mode, `openai4s url` prints the sign-in URL. That URL carries
`?token=`. Team mode prints `/login`. Inside a container, run
`docker exec <container> openai4s url`. A script that used to read the token
out of the log has to call `openai4s url` instead.

`openai4s serve` still opens a local browser unless `OPENAI4S_NO_OPEN` is
set or `--no-open` is passed. Single-user mode opens the token URL. Team mode
opens `/login`.

When the desktop app is opened again while something already listens on its
port, it opens the sign-in URL from `openai4s url` (the token URL in
single-user mode, `/login` in team mode) only when `openai4s status` verifies
this data directory's daemon (pidfile, process start token, and `/health`).
Otherwise it opens the bare origin.

### Judge audit rows

New `host_call_log` rows with `method="judge"` are projected by
`HostCallRepository.log` before they are stored. A template id is kept only
when the judgment registry resolves it. A string that matches
`^[A-Za-z0-9_.:-]{1,100}$` and is not registered is stored as
`<unknown template>`. Any other template value, including a missing one, is
stored as `<invalid template>`. State is always `<redacted judge state>`. When the
call carried params, those are `<redacted judge params>`. Arguments that are
not a one-element list of an object store only the state marker.

`result_preview` is unchanged. A soft-fail error result is stored with no
`result_digest`: the error text can repeat the caller's template id or
params, and a short id can be recovered by trying SHA-256 candidates. Other
results still store a digest.

The original text can remain outside that row. The places listed in
[security.md](security.md) are the rollback journal or a WAL file, free
pages, a backup you took yourself, `openai4s_tape.json` written while
`OPENAI4S_RECORD_TAPE` is set, a session package exported before the upgrade,
and `openai4s.db.v32.bak` until a successful migration deletes it. This build
leaves `journal_mode` on the rollback journal. Stop the daemon and run
`VACUUM`, as in the schema section, when free-page bytes have to be gone.

### Background-cell receipts

A Web session's background cell writes a row to `background_exec_receipts`
before the worker starts. The row keeps the code's SHA-256 and character
count. The submitted source is not stored. A failed cell's stored traceback,
and the output it printed, can still quote lines of that source.

Stdout kept for one job is a head of at most 256 KiB. While the job prints,
that head is written at least once a second.

A cleanup pass runs the first time a session runtime in a daemon process
uses background execution (`exec_background`, `exec_peek`, `exec_list`, or
`exec_interrupt`), and again after a terminal receipt is written, at most once
every ten minutes in that process. Each pass first stores `outcome_unknown` on
rows that another daemon process left unfinished, with `ended_at` set to the
time of that pass; from then on they are terminal rows like any other. It
then clears the output of each owner's oldest terminal rows until that
owner's stored output is within 128 MiB, and deletes terminal rows that ended
more than seven days ago. The output quota is per owner: in team mode one
member's background jobs never clear another member's stored output. A pass never deletes an unfinished row. Between passes the table can
run over either limit.

A row that had not finished reads as `outcome_unknown` when another daemon
recorded it, which is the case after a restart, and also when this process
no longer holds the job. The daemon does not replay it and does not reattach
a worker that is still running.

A CLI job and a sub-agent job are not stored. Their result has
`persistent: false`. Web `exec_*` results include `persistent`. A result
read from the receipt also has `source: "receipt"`, `output_truncated`,
`code_sha256`, and `created_at`. When the receipt write failed, `exec_peek`
includes `receipt_degraded: true`. That key is present only in that case.

When `exec_interrupt` finds only the receipt, `interrupt_undelivered` and
`reason` are set to the same sentence: `the daemon has restarted; delivery
cannot be confirmed` when another daemon process recorded the job;
`another session runtime in this process holds this job; this session cannot
deliver the stop` when the job is still running elsewhere in this process;
otherwise `this process no longer has a handle for this job; delivery cannot
be confirmed`. When a live worker did not receive
the stop, `interrupt_undelivered` is that delivery's reason, or
`the stop request did not reach the worker`.

The table is on `QUERY_DENYLIST`. Deleting the session removes the rows. The
data directory is mode `0700` and the database file is mode `0600`.

### REST clients

`GET /frames/{fid}/delegations` changes shape. The child objects omit the
`result` and `output` keys. The keys are absent, not `null`: a client that
reads `child["result"]` or compares it with `=== null` has to test whether the
key exists. `artifact_refs` omit `durable_path`, and they omit an
absolute `path` or `filename`. When the stored result has evidence, the child
carries `artifact_evidence`, including `checked_at`. The key is absent when
the result has none.

`POST /frames/{fid}/delegations/{child}/stop` and
`POST /frames/{fid}/delegations/{child}/continue` return that same
projection. Continue returns the stored child, not this run's result
envelope.

Delegate step cards keep their keys, on the `step_update` WebSocket event
and on `GET /frames/{fid}/steps`. Their `raw` string now drops host paths
before it is truncated: absolute paths inside `environment` (the
interpreter, `env_root`), every `durable_path`, and an absolute `path` or
`filename`. The child's output text, completion bullets, and conclusion stay
as the child wrote them, so text that names a host path still carries it.
Steps stored before the upgrade are not rewritten.

`docs/response-schemas.json` was captured again from real responses.

### Workbench

The control that branches from a user message is shown only when the session
capability `fork_from_message` is true. The workbench sets
`documentElement.dataset.forkFromMessage` to `on` or `off`, and the `.msg-fork`
rule shows the button from that flag. The request is
`POST /frames/{fid}/branches/fork` with exactly `{from_message_id}`. A message
with no checkpoint returns 409. The button stays unavailable and shows the
server's sentence; an empty message shows "Could not branch from this
question." The new branch has its own workspace and stays inactive until you
activate it.

`@` completion asks the project artifact index for one filename page (20
rows) and merges this session's files. Hidden artifacts, those with
`priority` below 0, stay out of the list. The popup shows at most 8. While
that search is in flight, Enter, Tab, and the send button wait for the page,
then complete the token that was in the composer when the key was pressed. A
request that runs past 8 seconds shows "Project file search failed. Showing
only this session's files." This session's files stay in the list.

The delegation evidence panel is a record-consistency check made when the
sub-agent finishes. It compares the version record, the checksum, the
snapshot file's presence and size, and the producing Cell. The host records
the producing Cell as the Cell it is executing when it reads the call,
provided the worker's own claim is absent or names that same Cell; a claim
that disagrees is recorded as `unattributed` and never verifies. It does not
authorize the child, and a later read shows the stored record (`checked_at`)
instead of running the check again while the panel is open. At most 12 items
are kept. When there are more, the panel says it is showing the first 12.

### Auto Mode

This release ships the specification only. The last section of
[auto-mode.md](auto-mode.md), "Workbench status surface (specification — not
shipped)", says: this section specifies how the default workbench will show
Auto Mode. It is not implemented. This version adds no control, no menu row,
and no call to `/auto-mode` or `/auto-audits`.

### Known limits left for a later version

- The Windows launcher warns that the URL carries no sign-in token when
  `openai4s url` has an empty query, which is what team mode's `/login`
  address looks like.
- The egress gate applies per Cell. `.pth` files and `sitecustomize` that run
  while the worker starts sit outside it, and `start_kernel`, `set_env`, and
  `restart_kernel` do not project `egress_boundary_refused`.
- Under `OPENAI4S_KERNEL_SANDBOX=enforce`, R has no automated test that can
  tell a raw-network block apart from the message an unsandboxed Rscript
  prints for a refused connection.

## Upgrading from 0.2.x to 0.3.0

Read this before the first 0.3.0 start. Two changes cannot be undone by
reinstalling the old version. 0.3.0 upgrades the database in place. It also
removes the switch that let a local daemon run without an access token.

### 1. Back up the database first

The first 0.3.0 command that opens the database migrates
`<data_dir>/openai4s.db` from schema **27** to schema **32**. Starting the
daemon or running `openai4s run` both do this. `openai4s doctor` does not: it
reads the schema version without opening the database for writing, reports
the pending upgrade as a warning (so it does not exit 0) and leaves the
database unchanged. `openai4s diagnostics` does not either: its bundle records
the pending upgrade in `report.json` and leaves the database unchanged.
The data directory is `~/.openai4s` unless `OPENAI4S_DATA_DIR` names another
one. A `pip` install, the Linux tarball and the macOS app all use that
default.

The migration copies the database to `openai4s.db.v27.bak` before it changes
anything. It keeps that copy if the migration fails, and **deletes it once the
migration succeeds**. After a normal upgrade, no copy of the 0.2.x database is
left.

If the migration fails, the database is rolled back and stays at schema 27, the
copy is kept, and the command stops with one `error:` line that names where the
copy is. `openai4s serve` (with or without `--detached`) and `openai4s run`
then exit with status 2. Until an upgrade succeeds, `openai4s doctor` fails its
data check (exit 2) and names the kept copy.

If you might want to go back to 0.2.x, make your own copy first:

1. Stop OpenAI4S: run `openai4s stop` or quit the app. Check with
   `openai4s status` that no daemon is still running.
2. Copy the whole data directory. It also holds your artifacts, logs and the
   access token, not only the database:

   ```bash
   cp -aH ~/.openai4s ~/.openai4s-0.2-backup
   ```

   If the directory is too large to copy, copy at least `openai4s.db` together
   with any `openai4s.db-wal` or `openai4s.db-journal` file next to it. Copy
   them while nothing is running.
3. Install 0.3.0 and start it.

The container image keeps its data directory at `/data`
(`OPENAI4S_DATA_DIR=/data`). That is the `openai4s-data` named volume in
`compose.yaml` or the `openai4s-data` PersistentVolumeClaim in
`deploy/kubernetes.yaml`. The 0.3.0 image migrates that database the same way.
For Docker or Kubernetes, stop the container (or scale the Deployment to zero)
and back up the volume or the PVC before you start the 0.3.0 image.

Migrations 28 to 32 add tables, columns and indexes and remove nothing:

| Version | Adds |
| --- | --- |
| 28 | the generation id on execution records and a task status on delegated children |
| 29 | Auto Mode budget admission |
| 30 | delegation requests and attempts |
| 31 | model capability receipts |
| 32 | an index for browsing artifacts |

### 2. Going back to 0.2.x is not supported

0.2.0 does not check the schema version of the database it opens: it skips
migration whenever the stored version is at or above the one it knows. Pointed
at a data directory that 0.3.0 has already upgraded, it starts without a warning
and writes to that database, but it does not maintain anything migrations 28 to
32 added. Those migrations only add tables, columns and indexes. That does not
make the combination supported: nothing checks that the two versions agree
about the rows they both write.

To go back, stop 0.3.0 and restore the copy you made before upgrading:

```bash
mv ~/.openai4s ~/.openai4s-0.3
cp -a ~/.openai4s-0.2-backup ~/.openai4s
```

Anything you created under 0.3.0 is not in that copy.

From 0.3.0 on, the refusal exists. A 0.3.x release that opens a database from a
newer schema stops before it writes anything and reports `future_schema` with
both version numbers.

### 3. The access token is always required

0.2.x let a loopback daemon run without a credential when
`OPENAI4S_REQUIRE_TOKEN=0` was set, and printed a warning that the switch would
be removed in the next minor release. 0.3.0 removes it. The variable is ignored,
and every daemon requires its access token, including one bound to
`127.0.0.1`.

* Open the workbench through the URL that `openai4s serve` opens and prints, or
  print it again with `openai4s url`. The bare `http://127.0.0.1:8760/` answers
  with the "access token required" page.
* `openai4s status` no longer prints the token-bearing URL. Use `openai4s url`.
* The token is stored in `<data_dir>/access-token` and survives restarts. Scripts
  send it as `Authorization: Bearer <token>` or `X-OpenAI4S-Token: <token>`.
  A `token` query parameter on a request that changes state is refused.

### 4. Other changes you may notice

* **The workbench is new.** The Preact/TypeScript workbench is the default UI.
  `OPENAI4S_WEBUI=legacy` still serves the old `app.js` UI, which receives no new
  features. Artifact links that 0.2.x wrote into chat messages
  (`/api/artifacts/<id>`) open only in the default workbench, which rewrites
  them to `/api/v1`. The legacy UI uses them as written, and the server answers
  them with 404.
* **Artifacts made by 0.2.x.** Their environment provenance now shows a Python
  kernel whose package list is unknown. 0.2.x recorded a Python kernel by its
  mode, `repl`, and did not read its packages. 0.3.0 corrects that label when it
  reads the record; it does not re-measure the environment or invent a package
  list.
* **`openai4s run` exit status.** The command exits `0` only when the run
  submitted a result. A run that stops for any other reason, such as the turn
  limit, no progress or cancellation, exits `3`. The `--json` output still
  carries `stop_reason`. A script that treated any finished run as success
  should check the exit status. A refusal before the run starts also exits
  `2`: an empty task, an invalid `--allow-test-command`, an explicit code mode
  whose test command nothing can authorize, or a database it will not open,
  one newer than this build (`future_schema`) or one whose upgrade failed
  (`migration_failed`, see section 1). With `--json` the error and its code
  are printed on stdout.
* **`openai4s stop` waits longer.** 0.2.x waited about 5s for the daemon to
  exit before it reported failure or, with `--force`, sent SIGKILL. 0.3.0 waits
  up to `--timeout`, 30s by default, first. A daemon still running after the
  first 5s gets a `shutting down…` line on stderr while the wait goes on; one
  that exits sooner prints only `daemon stopped`. A script that relied on the
  short wait can pass `--timeout 5` (with `--force` for the old SIGKILL).
* **Container image.** The image runs Python 3.14; the 0.2.0 image ran 3.12. If
  you extended the image or installed packages into a running container,
  rebuild or reinstall them for 3.14.
* **The macOS disk image is a preview.** v0.3.0 carries an ad-hoc-signed,
  un-notarized `.dmg` for Apple Silicon; on an Intel Mac, install from PyPI (see
  the [startup guide](startup-guide.md)). Replacing the v0.2.0 app with it
  upgrades the data directory on first launch, so back up first. The v0.2.0 app
  still opens a 0.2.x data directory, but section 2 applies to it: do not point
  it at a data directory that 0.3.0 has upgraded.
* **Skills installer.** The npm package `@pku-yuangroup/openai4s-skills@0.2.0`
  stays installable and contains 603 Skills. The repository and the 0.3.0 wheel
  carry 604.

## How a release tests the upgrade

Before a release after 1.0.1 is published, the release workflow opens data
written by one fixed earlier release, the baseline, with the new one. The
baseline is 1.0.2 (schema 45). It is not always the release just before the
new one: 1.0.3 and 1.0.4, both schema 52, were published after it. This runs
in the workflow's Linux x86_64 job, `linux-runtime-smoke`:

1. The baseline's Linux x86_64 bundle is pinned by file name, version and
   SHA-256 in `.github/workflows/release.yml`. The job downloads it into the
   runner's temporary directory, not into the directory that holds the
   release's own files. The smoke copies it into its own directory and checks
   the SHA-256 against the pin before it unpacks anything. The baseline bundle
   and the new one are unpacked into separate directories.
2. The baseline bundle starts on an empty data directory, with the same
   isolated `HOME`, environment and loopback port as the fresh-install check.
   It creates a project and a session, runs three Cells and writes two versions
   of one CSV file. It then stops through `openai4s stop`, and the check waits
   until none of its processes is left.
3. The whole data directory is copied. Nothing opens the copy.
4. The new bundle starts on the same data directory path and migrates it.
   `preflight_schema` reads the schema before and after. The project and
   session ids, the Cell records and both CSV versions must come back
   unchanged, byte for byte. The new bundle is restarted and must report the
   same execution history and the same bytes.
5. After the new bundle stops, the copy replaces the migrated directory at the
   same path, and the baseline bundle must read the same project, session,
   Cells and both CSV versions from it.

The result is stored as `upgrade_readback` in the Linux bundle's build receipt:
both bundles' names, versions and SHA-256s, both schemas, every check, and the
project, session, Cell, Artifact and CSV version ids with each version's raw
SHA-256. A Linux bundle whose receipt lacks it is not released. Neither is one
whose baseline bundle could not be downloaded, did not match the pinned
SHA-256, or failed a check, and each of these stops the release with its own
error.

Two upgrade paths matter to users, and the workflow tests the first one only:

| Upgrade path | Data written by | State |
| --- | --- | --- |
| Fixed baseline | 1.0.2, schema 45 | Tested before every release, as above |
| Adjacent release | The stable release just before the new one | To be verified; not part of the check |

A release that passes the check has read back what 1.0.2 wrote. That does not
show that data written by the release just before it reads back whole, so copy
the data directory before every upgrade, whichever release you come from.
[`release-validation.md`](release-validation.md#upgrade-paths-fixed-baseline-and-adjacent-release)
lists what has to be established before the second path can be tested too.

The tested channel is the Linux x86_64 bundle. This check does not cover the
PyPI wheel, the container image, the Windows/WSL2 package or the macOS app,
data written by any other release than the baseline, or a data directory moved
to another path. An upgrade across several releases runs every migration in
between; `tests/test_schema_migrations.py` tests those steps on their own.

To roll back a Linux bundle install the way the check does, stop the new
release, then put the copy you made before upgrading back at the same path:

```bash
openai4s stop                                       # then check `openai4s status`
mv ~/.openai4s ~/.openai4s-after-upgrade
cp -a ~/.openai4s-before-<new-version> ~/.openai4s
```

Use the path the data directory had (`~/.openai4s` unless `OPENAI4S_DATA_DIR`
names another one): the check restores to the original path only. Then start
the previous release with its own launcher, `bin/openai4s` in the directory you
unpacked it into, or run its `install.sh` again so that `openai4s` on your
`PATH` points back to it. Anything created after the upgrade is not in the
copy, and a newer release that opens the copy migrates it again.
