# Remote GPU compute

Model-weight-bound work runs its heavy step on a remote GPU, not the local kernel. There are two paths.

> **Where this fits.** `host.compute` is the **ComputeProvider** surface (jobs:
> stage → run → harvest). It is one of several platform-integration kinds —
> ComputeProvider, ModelEndpointProvider, LabProvider, Worker Runtime, and
> Transport — whose boundaries and implementation status are defined in
> [`docs/package-architecture.md`](package-architecture.md). Only the compute
> providers below (`byoc:*`, `ssh:*`) are implemented today (model endpoints
> are partial: the registry exists, the scoped inference kernel is not yet
> wired); Kubernetes/lab providers are **future** and must not be assumed
> available. The bundled Modal provider (`byoc:modal`, below) exists but has
> **not been exercised against the live Modal service**: it was written from
> Modal's public SDK reference and is tested offline against a stand-in.
> `host.compute` has no `slurm:` provider either; Slurm batch
> scheduling exists separately, through Team Server orchestration and
> `openai4s cluster submit|list|cancel|logs|profiles`
> ([Team Server](team-server.md)).

## 1 · `host.compute` — general BYOC / SSH job dispatcher

A job is dispatched non-blocking (`create → submit_job → poll result()`): the daemon stages inputs, runs the job on the remote provider, and harvests `out.tar.gz` back into the workspace under `hpc/<job_id>/`. `result()` is what drives that forward — it probes the remote and harvests once the work is terminal; there is no background poller, so a job nobody polls is never harvested. The harvest is bounded — the archive is rejected outright on path traversal, absolute paths, symlink/hardlink or device members, or a decompression bomb, because remote bytes are untrusted input even on the happy path. Two provider families are built in:

- **`ssh:<alias>`** — run jobs over an SSH connection to a machine you already have ([`skills/remote-compute-ssh`](../skills/remote-compute-ssh)).
- **`byoc:<id>`** — a bring-your-own-compute provider discovered from `skills/remote-compute-<id>/` (`provider.json` + `provider.py`).

The bundled **NVIDIA NIM** provider ([`skills/remote-compute-nvidia`](../skills/remote-compute-nvidia)) uses only the `docker` CLI (no SDK):

| form | needs | where the job runs |
|---|---|---|
| `self_hosted` | Docker + NVIDIA Container Toolkit + `NGC_API_KEY` | an `nvcr.io` NIM container on a local GPU (`--gpus all`) |
| `hosted` | Docker + an `nvapi-…` `NVIDIA_API_KEY` | the managed `integrate.api.nvidia.com` gateway (no local GPU) |

```python
c   = host.compute.create("byoc:nvidia", provider_params={"nvidia": {"mode": "hosted"}})
job = c.submit_job(intent="run esmfold2 on 1 seq", command="python run_esmfold.py ./seq.fasta",
                   inputs=[{"src": "seq.fasta"}], outputs=["*.pdb"], timeout_seconds=3600)
result = job.result()   # one non-blocking poll — call it again from a later cell
                        # until result['status'] is terminal
```

The bundled **Modal** provider ([`skills/remote-compute-modal`](../skills/remote-compute-modal)) runs jobs in a Modal Sandbox on your own Modal account, with or without a GPU. It needs two things, both yours to set up: the `modal` Python package in the interpreter the daemon runs (for a source install, `uv pip install modal` in its environment; a later `uv sync` removes it again, because the lockfile does not list it), and a Modal token pair, `MODAL_TOKEN_ID` and `MODAL_TOKEN_SECRET`, saved in **Settings → Compute** or set in the daemon's environment. Missing either is a structured `provider_degraded` or `unauthorized` failure before any sandbox exists. The token reaches the helper over its stdin channel and goes straight to `modal.Client.from_credentials`; it is never placed in an environment variable, and `provider.py` is the only file that imports the SDK, after both scrubs.

```python
c   = host.compute.create("byoc:modal", provider_params={"modal": {"gpu": "A10G", "timeout": 7200}})
job = c.submit_job(intent="score variants on a Modal A10G", command="bash run.sh",
                   inputs=[{"src": "run.sh"}, {"src": "variants.csv"}], outputs=["out/*.csv"],
                   timeout_seconds=3600)
```

`provider_params["modal"]` accepts `timeout` (the sandbox lifetime, at most 86400 s), `gpu`, `cpu`, `memory` (MiB), `image` (a registry image with `bash` and `tar`) and `add_python`; any other key is refused. Modal ends a sandbox when its lifetime runs out, so declare `timeout`: the host then arms the job watchdog from it (see below). With none declared the sandbox lives 3600 s and the watchdog stays unarmed. The default image is Debian slim with Python 3.11. Ownership rides the sandbox's tags, with the install-id tag merged last. **This provider has not been run against the live Modal service.** The SDK calls it relies on are listed at the top of its `provider.py`; the offline tests ([`tests/test_compute_modal.py`](../tests/test_compute_modal.py)) drive it, and one job through the real helper entrypoint, against a stand-in `modal` package that implements only those calls. Two behaviours could not be checked offline: that a process an `exec` starts in the background (the job wrapper, under `setsid`) outlives the `exec` session, and which hosts besides `api.modal.com` the SDK's exec streams use.

### Optional resource admission

Callers that configure a durable resource-admission controller on the session
may attach a provider-neutral request to the SDK call. The model-facing
`compute_submit` tool does not offer it, because no production dispatcher
wires a controller:

```python
job = c.submit_job(
    intent="run esmfold2 on 1 seq",
    command="python run_esmfold.py ./seq.fasta",
    resource_request={
        "cpu_cores": 4,
        "gpu_count": 1,
        "gpu_memory_gb": 40,
        "max_wall_time_ms": 1_800_000,
        "priority": "normal",
        "budget_group": "protein-folding",
    },
)
```

The request is optional and ordinary compute calls keep their existing
behavior when no controller is configured. With a controller, the manager
claims the durable compute row first, reserves capacity before calling the
provider, and binds the provider receipt before reporting `running`. A request
that is waiting for capacity (`resource_admission_waiting`), or whose admission
fails (`resource_admission_error`), is refused before the provider is called;
its staging row is dropped, so a retry with the same idempotency key is not
refused as a duplicate. Definite provider rejection releases an unstarted
reservation. Terminal result, cancellation, and confirmed close finish a
started reservation. Provider outcomes that are indeterminate retain the
reservation until the job resolves, so a restart or later reconciliation
cannot oversubscribe the declared capacity; a reservation that never bound a
receipt is then released, as restart reconciliation does.

`max_wall_time_ms` is recorded as part of the admission contract. The remote
deadline is still enforced by the existing `timeout_seconds` job option; the
admission layer does not infer provider cost or GPU time from wall-clock
duration. Durable admissions are restored from the Store and reconciled with
terminal compute rows when a manager starts.

The daemon forwards **only** the keys a provider declares in its `provider.json` `secret_env` into the job (over the helper's stdin) — never your whole environment. The helper process itself is exec'd with an exact allowlist of the daemon's environment (`PATH`, `HOME`, locale and time zone, temporary directories, the TLS trust-store and proxy variables, the docker CLI's `DOCKER_*` settings including content trust but not its signing passphrases, podman's `CONTAINER_HOST`, and the session-bus, display, gpg and WSL interop variables its credential helpers use). So no credential a provider declares in `secret_env` is ever in it, and no other variable you set reaches it either. The proxy variables, `CONTAINER_HOST` and `DOCKER_CONTENT_TRUST_SERVER` are passed whole, userinfo included: with a user name and password in one of those URLs, they are in the helper's environment and in that of every program it starts, because the proxy, the podman service or the notary has no other channel to its credential. On macOS the helper cannot read `~/.docker`. The NVIDIA provider is told where the `docker` command is and which Docker context is in use, and gets no password or key from there. Docker can mount your home folder for whoever talks to it, so no other provider can use the Docker of your Mac from behind the boundary, unless you have it listen on TCP. [`docs/security.md`](security.md#byoc-provider-import-time-secret-scrubbing) lists the names and says where a custom provider's other settings belong.

`outputs` is a promise, not a hint: a pattern that matches nothing when the
harvest is reconciled makes the job `failed` even if it exited 0. Every harvest
records `{path, size, sha256}` per file plus a digest over the set, which is
also what makes a transfer truncated at rc==0 visible. A path alone is not
evidence — a harvested file that could not be read carries no hash, is never
counted as discharging the pattern that named it, and comes back in
`unverified_files`.

Both transports harvest the same way. On `ssh:*` the job's work directory is
staged into one archive on the host and pulled back through the same
hostile-input-safe extractor the `byoc:*` archive goes through; files over
~100 MB, and any output declared `{glob, residency:'remote'}`, stay on the
cluster and come back named in `left_on_remote_files` with a URI the next job
can chain from.

On `byoc:*`, `provider_params[<id>]["timeout"]` is the **container's**
lifetime, which is a different clock from the job's. The host stamps when the
sandbox was created and sends the resulting absolute deadline with each
submit, so the wrapper's watchdog stops the job with a harvest margin to spare
rather than letting the container be reclaimed mid-run and take the outputs
with it. That margin is the last ten minutes of the lifetime. A reused warm
container therefore inherits the time it has already spent — the second job into
a one-hour sandbox created forty minutes ago gets ten minutes, not another hour.
Declare no lifetime and the watchdog stays unarmed, because a guessed deadline
would kill jobs early.

A job that this clock stopped is `timed_out` with `termination_reason:
sandbox_deadline`, and its `reason` says that the command did not fail. Its files
are harvested as usual, and the `reason` goes on with what is missing. A longer
`timeout_seconds` would not have helped it, a longer lifetime would.

A job that its sandbox has no time for is not started. A lifetime that leaves a
job less than a minute beside the margin, or less than its `timeout_seconds` if
that is shorter, is refused with `invalid_request` before a sandbox is created.
A warm sandbox that has less than that left is replaced: the submit destroys it
and, once the provider has confirmed that, creates a new one, so there are never
two to pay for. `system_note` in the answer says so. While a job in there has not
been collected, its files would be lost with the sandbox. The submit is then
refused and names that job, with `reuse_window_exhausted`; poll the job until it
has ended, or cancel it, and submit again. Without the provider's confirmation
the submit is refused the same way. Nothing goes on record in either case. If it
is the upload that uses up the time, the job is not launched (`submit_rejected`).
A sandbox that was created for that job is destroyed at once, because no job has
time to run in it. If the provider does not confirm that, the job stays `unknown`,
and a cancel tries again.

`timeout_seconds` is enforced on the remote, by wrapping the job body in
`timeout(1)` (or `gtimeout`). A host with neither refuses the submit rather
than running an unbounded job while you believe a limit applies. On expiry the
job reports `timed_out` with exit code 124, or 137 if it had to be killed. The
state comes from a marker that the job's wrapper leaves, never from the exit
code: a command that exits with 124 by itself is `failed`. A poll, a `cancel` and
a `close` read the same marker.

An `ssh:*` submit waits until the host has said that it is ready, and only then
sends the job. So whatever goes wrong before that has started nothing: the submit
raises `transient` with `indeterminate: false`, and the job is `failed`
(`submit_rejected`). If the connection is lost later, or no answer comes within 60
seconds, only the host knows whether the job runs. The submit then raises
`unknown_state` with `indeterminate: true`, and the job stays `unknown` and keeps
its slot. Poll it before you submit it again. The poll finds the job running or
ended, or says that nothing on the host shows that it was ever started. A `cancel`
or `close` ends what is there. If nothing has arrived yet, it leaves a file there
that keeps the job from starting later. All this holds as well when the daemon ended
in the middle of a submit. The record then says `staging`, and a stop is refused
until the submit is two minutes old, because it could still be under way.

On the `ssh:*` path, `cancel` and `close` stop every process of the job:
`run.sh` and everything it started, whatever process groups these are in. The
group recorded at submit is not the whole job, because `timeout(1)` makes one of
its own. Each stop sends the work SIGTERM once, and SIGKILL ten seconds later if
any of it is left. The job is reported as cancelled only when the host's own
process list shows none of it and nothing answers in its process groups, because
a host may keep some processes off that list; otherwise the stop is unconfirmed
and the job stays live. What the job runs with `sudo` cannot be signalled by your
account, so it has to end by itself before a stop is confirmed. A process that
detached itself from the job, as a daemon does, is not found. Neither is one that
another service runs for it, such as a container, nor one that the list has never
shown and that has a process group of its own.

Process numbers are used again. So the shell that runs `run.sh` names its job in
its command line, and one that names another job is left alone. That of a job from
1.0.4 or earlier names none. A Linux host tells whose it is by the directory that it
works in; on macOS it is taken for this job's. Once the shell has gone, a Linux host
is asked about all processes that have the job's numbers. If one of them works or
writes in the job's directory, or has its path in its environment, they are the
job's. If none does, they are somebody else's and are left alone. If the host does
not show such a process, or does not let the account read more about it, because
`sudo` has started it for instance, or `sg` has changed its group, nobody can tell.
It is then left alone as well, and the stop is unconfirmed unless the job has left
an exit code. macOS does not tell at all: there a number counts as the job's if no
process has it as its own and no other job is at work in the process group with that
number.

One host name can lead to several login nodes, which share the home directory but
not the processes. So a job notes the machine that it was started on, by its name and
its boot id. When nothing of it is found, and the machine that looked has another name
and another boot id, that proves nothing: a poll answers `unknown`, a stop is
unconfirmed, and both name the job's machine. Make the host name lead to that one, in
`~/.ssh/config`, and ask again. If the machine is gone for good, delete the file that
the message names, and stop the job again. Two containers on one machine count as two
machines, because each has a process list of its own. Under another boot id, after a
restart or on another machine, the job's numbers no longer count: what has one of them
there is somebody else's. A job from 1.0.4 or earlier has no such note: on another
machine it is taken for one that is gone, and after a restart its numbers still count.

The host keeps track of a job with a few files in
`~/.openai4s-jobs/.state/<job_id>/`, for instance `rc` with the exit code. The job
itself works in `~/.openai4s-jobs/<job_id>/`. So a command that copies the whole
directory of an earlier job into its own does not bring the exit code of that one
along. A job from 1.0.4 or earlier has these files beside its results, as `.rc` and
so on, and nobody can tell who wrote them. Nothing deletes a job's two directories on
the host. Once the job is over and you have its files, you can.

A job's row says `running` until something contacts the remote, so `cancel`
and `close` first find out whether the job had already ended. If it had, it is
not cancelled: its files are harvested as a poll would harvest them, its own
outcome is recorded, and that is what the call reports. If the files
cannot be fetched, the stop counts as not confirmed and the job stays open.
Poll it again, or stop it a second time: that tries once more and then records
the outcome without them (`outputs_unverified`), also when the host does not
answer any more. On `ssh:*` they stay in the job's directory on the host. On
`byoc:*` they go with the sandbox, so the job stays open until the provider has
confirmed that this is destroyed.

The jobs that an agent submits to a `byoc:*` provider share one sandbox, whichever
handle they came from. Each has a directory of its own in there, `/work/<job_id>`:
its inputs are in it, its command starts in it, and only what is in it is
collected. So a command writes to `out/` and not to `/work/out/`. What later jobs
are to find, such as an environment or weights, goes beside these directories, for
instance into `/work/cache`, and stays as long as the sandbox does. Once a job is
over on record, the next submit removes its directory.

It does not if there may be work in it that nobody has got: nothing of the job
arrived, for instance because its archive had a link in it and was refused; or a
time limit stopped it, and what it had saved to go on from may lie beside `out/`; or
its command exited with 0 and a declared output did not come; or it left no exit
code. Such a directory stays as long as the sandbox does. `hint` in the answer of
`.result()` names it and says how to get at the files. As long as the next job goes
to the same sandbox, that one can copy what is needed, with
`cp -rL ../<job_id>/out/. out/` for instance, but not the whole directory: its logs
would take the place of the new ones. After a restart of OpenAI4S it does not go
there, nor to a sandbox that was stopped, and if the sandbox has no time left for a
job, the next submit destroys it. Then only the provider's own tools can still fetch
them, such as `docker cp`. If the download itself breaks off, or the files find no
room on the computer that runs OpenAI4S, the job stays open and the next poll tries
again.

If such directories fill the disk of the sandbox, every later submit is refused, and
the error says so. Fetch what is still wanted with the provider's tools and close the
handle. That destroys the sandbox, and the next job gets a new one.

A job can be submitted before the one ahead of it has been collected, or while
that one still runs. Then both run at the same time and share the GPU, the memory
and whatever is installed there. If a job needs these for itself, poll the other
one until it has ended, and submit it then.

A poll also finds out when a job in a sandbox will never report its end. The job is
then recorded as `failed` and holds no slot. If its processes are gone and left no
exit code, or its directory was deleted and no process works in there any more, or
the provider says that the sandbox has ended for good, that is with
`termination_reason: no_exit_code`. If only its files were missing, because an
earlier poll or stop had read its exit code, it ends with that exit code and
`outputs_unverified`. If its submit had failed and it never started, it is with
`submit_rejected`. When the poll cannot tell, it answers `running`. One such job
stays open as `unknown`: one whose submit failed, and whose sandbox no other job has
got into. That sandbox bills until a `cancel` destroys it. The next job of the same
session goes there, if there is time left for one and OpenAI4S has not been
restarted since.

In two cases an exit code and files may still be there although nobody can ask for
them now. The poll then answers `unknown`, the job stays open, and `reason` on its
record says which case it is:

- The sandbox was stopped with everything still in it, as a container is when Docker
  or the computer is restarted. Start it again (`docker start <id>`). The next poll
  then collects a job that had finished, and records one that had not as `failed`.
- The provider does not know the sandbox. It may have been removed. But it looks the
  same when the provider is asked with other credentials than the ones that created
  the sandbox, or when `docker` leads to another Docker by now. The job may still be
  running there, and the sandbox billing. Go back to the former credentials, or to
  that Docker, and poll again.

All jobs of the sandbox have this on their records, whichever of them was polled, and
the next poll of any of them that gets an answer takes it back from all.

These jobs hold their slots until somebody gives them up, and only a `cancel` does
that. It ends every job in that sandbox on record, by the same rules, if their
records said which case it is before it began, from a poll or an earlier stop. If
they did not, it writes that on them, says so and ends nothing. A `close` never ends
them, because it comes at the end of every handle, whatever became of the jobs, nor
does it destroy a sandbox that was stopped and gives no answer now. A
`cancel` that gives them up also destroys a sandbox that was only stopped. One that
the provider does not know cannot be destroyed from here: its jobs are then over on
record only, and the answer of `cancel` names it under `sandbox_unconfirmed`.

A poll also answers `unknown` when a stop has destroyed the sandbox but could not
write down what became of the job, because the disk was full for instance. `hint` then
says to cancel the job once more, and that ends it on record.

A sub-agent rents a sandbox of its own. When it closes a handle, it releases that
one, and the one of a job that it attached to, unless another job is in there by
now: then nothing in there is stopped, and the answer has `sandbox_released: false`.
The other sandboxes of its parent and of other sub-agents stay. The session's own
agent does the same with the sandbox of a sub-agent, until that one has ended. So
each agent has to close its own handle: what a sub-agent has not released when it
ends may go on billing.

`cancel` destroys the sandbox, and the other jobs on record there end with it. Those
that had finished are collected first, by the rules above, and so are those that
finish while the stop waits for files. It waits up to 45 seconds for an answer about
one job, and asks once more, after the others, if none came. It spends no more than
90 seconds in all on questions without an answer. Answers that are only slow do not
count, so a cancel can take minutes. The `reason` of a job that it could not ask
about says so. The rest become `cancelled` with
`termination_reason: sandbox_destroyed`. The answer names them under
`already_terminal` and `released`. What was collected is recorded before the
provider is asked to destroy the sandbox, which can take minutes. Its files are
registered then as well. If a Cell stopped the job, they are registered when that
Cell ends. If another request is still at work on the job or its sandbox after 45
seconds, such as a poll that fetches large files, the cancel says so and ends
nothing.

The next submit creates a new sandbox, from its own `provider_params`, whoever
cancelled: the agent, or a person on the page. So does a submit that finds the
sandbox stopped or ended, or not known to the provider, and one that finds it near
its end (see above). That takes the provider's word, given before the job was
launched, so no job is sent twice. Unless the agent itself had cancelled,
`system_note` in the answer says that the sandbox is new. It also says when the old
one may still be running and billing, and that the earlier jobs are to be polled
before any of them is submitted again. If the provider did not confirm the
destruction, the sandbox is used again, since it may still be billing. It is also
used again when an upload failed for any other reason, and only that job is refused.

A submit waits while the sandbox is being stopped, because only the end of that
tells whether it is still there, and while another job is being sent to it. It is
refused after 45 seconds. Until the wait is over the job is on no record, and a
Stop of the turn, or of the background Cell that it comes from, refuses it too.
So it does where there is nothing to wait for, also over `ssh:*`: a Cell that
catches the interrupt of a Stop can submit no job after it, and neither can a
sub-agent that was stopped. A refused one leaves nothing to end, and its
`idempotency_key` can be used again.
The same holds for a job with an input that cannot be read: the inputs are packed
first.

Up to 1.0.4 all jobs worked in `/work` itself, and each submit cleared it. A job
from then that is still open is given only what is certainly its own. If a later
job had cleared its results, it is recorded as `failed` with `termination_reason:
no_exit_code`, and `reason` names that job. If a submit got no answer, nobody can
tell whose results are in there. Then a poll of either job collects nothing and
answers `unknown`, and both stay open until a cancel destroys the sandbox.

A `byoc:*` job that is on record and certainly did not start is `failed` with
`termination_reason: submit_rejected` and holds no slot: the provider refused it,
or could not be reached. If a sandbox had just been created for that job and is
still there, the record stays open as `unknown` instead and names the sandbox,
which is billing until `cancel` or `close`. The record also stays open when a
sandbox was asked for, or the job launched, and no answer came: either may be
there. If the record names a sandbox, a poll can settle it, as described above.

### Job states

The first four states below are terminal, mutually exclusive and never
optimistic. `unknown` is not terminal: the record stays open, holds its slot and
is picked up again after a restart, until a later poll, a cancel or `close`
settles it.

| state | meaning |
|---|---|
| `succeeded` | the exit code was read and was 0, **and** every declared output was harvested and hashed |
| `failed` | the exit code was read and was non-zero, or it was 0 but the outputs could not be accounted for (`termination_reason: outputs_unverified`), or no exit code can be read any more (`termination_reason: no_exit_code`), because a cancel or `close` found the job gone without one, or a cancel gave up a sandbox that nobody could ask, or a poll found that nothing of it is left in its sandbox, or, for a job from 1.0.4 or earlier, a later job in the same sandbox had cleared it: its outcome is then not known |
| `timed_out` | the job reached its own `timeout_seconds`, or its sandbox was near the end of its lifetime (`termination_reason: sandbox_deadline`) |
| `cancelled` | a cancel was delivered and confirmed, or the handle was closed over live work (`termination_reason: handle_closed`), or the job's sandbox was destroyed to stop another job in it (`termination_reason: sandbox_destroyed`) |
| `unknown` | **the outcome could not be established** |

`succeeded` is the only state that requires evidence on both halves. A job that
exits 0 while a pattern it declared in `outputs` matched nothing is `failed`
with `termination_reason: outputs_unverified` — the promise is part of the
contract, not a hint. Every harvest records a manifest of `{path, size,
sha256}` plus one digest over the whole set, which is also the only way to see
a transfer that stopped halfway while its exit code stayed 0.

`incomplete` and `done` were earlier spellings. Migration 2 renamed `done` to
`succeeded` and folded `incomplete` into `failed` with the reason above.

`unknown` is not a synonym for failure — the job may well have succeeded. It means there is no evidence either way (the host was unreachable, the remote process was killed without writing an exit code, a helper blew its deadline, a `.phase` marker was unparseable, the job's sandbox was stopped or its provider does not know it, or, for a job from 1.0.4 or earlier, what lies in its sandbox may be another job's). Reconcile it against the remote before re-submitting; a blind retry may duplicate work that already completed. Nothing resolves `unknown` to success by default. However often an `ssh:*` job that vanished without an exit code is polled, the answer is `unknown` and its record stays open. Once none of the job's processes is found on the host, by the same search that a stop makes, the poll notes that on the record, together with where the job's files are. A record that says that a stop was not confirmed keeps saying so instead. The poll does not judge, because the job may have finished its work. Cancelling a job that vanished settles its record as `failed` with `no_exit_code`, or as `cancelled` if an earlier cancel had stopped it without being confirmed, and frees its slot. A sandbox is one place, so for a job in there a poll does judge, as described above.

A poll over ssh can also learn nothing at all: the host cannot be reached, it refuses the sign-in, or something other than the probe runs there. The reply is then `unknown` with `host_answered: false`, and a live record that carries no other note gets one, which goes once the host answers. What `ssh` itself printed is only in the reply, because it can name users, hosts and local paths. Text that the account prints at sign-in is not an answer either: the scripts that submit, poll, stop and collect a job mark their answers with a tag, and the archive follows a line that gives its size. Without that answer a stop is not confirmed and files are asked for again, even when `ssh` itself exits 0.

### Durability

A remote job outlives the daemon — an `ssh:*` job keeps running under `nohup`, a
`byoc:*` sandbox keeps billing — so jobs are recorded in SQLite, not in process
memory. Each job's row is written **before** the submit is attempted; a row
written only on success would be missing for exactly the case that matters, when
the provider took the work and the response never came back. On acknowledgement
the provider's receipt (remote pid / sandbox id) is stored: evidence the job
exists out there, independent of anything this process chose to believe. Every
transition appends to a sequenced `compute_job_events` stream — a status says
where a job is, the stream says how it got there, which is what tells "never
submitted" from "submitted, response lost".

A restart rehydrates whatever was still live, so a recovered job can still be
polled, harvested, and cancelled, and still occupies its concurrency slot rather
than letting the session oversubscribe a provider that is still busy.

A job belongs to the session whose workspace it was submitted from. The record
names that workspace by its path with links resolved, and a lookup asks whether
two paths lead to the same directory today and end in the same name. So a data
directory that is reached through a symbolic link keeps its jobs, and so does one
that has moved, as long as the old place leads to the new one
(`ln -s <new> <old>`). Where it does not, the jobs recorded under the old path
stay in the database, but the page does not list them and a restart does not
load them.

Deleting a session, a branch or a project does not stop its jobs. They go on, a
rented sandbox goes on billing, and nothing in the app lists or reaches them
afterwards; their records stay as they were. So a deletion is refused while a job
may still be running there, on whichever branch, and says how many there are and
where. The page then asks once more. A script that means to leave them sends the
request again with `?leave_remote_jobs=1`. Only jobs count. The sandbox that an
agent keeps for its next job goes on without one, and may bill: on Modal until its
lifetime ends, a container until somebody removes it. To end it, let a Cell
`close()` its handle before the deletion.

`host.compute.reconcile()` reports what came back:

```python
host.compute.reconcile()
# {'recovered': [{'job_id': 'job-…', 'provider': 'ssh:lab',
#                 'status': 'running', 'receipt': '31337', 'hint': …}], 'count': 1}
host.compute.job_history('job-…')   # the sequenced event stream
```

**Nothing is resubmitted automatically.** A job in `submitted` may or may not be
running remotely, and guessing wrong costs either a duplicate charge or a lost
result — so reconcile surfaces the job with its receipt and lets a poll resolve
it. Pass `idempotency_key` to `submit_job` to make a retry of the same logical
work safe: a second submit under a key that already has a job is refused with
`duplicate_request` rather than becoming a second remote job, and the key
survives a restart, which is precisely when a client retries. A job that was
refused after it was put on record (`submit_rejected`) keeps its key as well. The
refusal then says that this job was never started, so take another key.

BYOC sandboxes carry an owner tag, the install id, and the helper refuses to
poll, cancel or reuse a sandbox whose tag is not this install's. The id is kept
in `<data dir>/install-id`. Earlier builds kept it at
`~/.openai4s/install-id` whatever `OPENAI4S_DATA_DIR` said. An id found there is
copied into the data dir on first use, so sandboxes it already tagged stay
reachable, and the old file is left in place. `OPENAI4S_INSTALL_ID` overrides
both.

Concurrent publishers coordinate through `<data dir>/.install-id.lock` and
re-read the stored id before publishing. This also covers repairing an empty
or undecodable file and filesystems without hard links. The lock file stays
in place; the OS releases its lock when the process exits. A read-permission
or other I/O error does not authorize replacing an existing id. If the id
cannot be read or persisted, the manager retains the historical in-memory
fallback, which cannot guarantee ownership across restarts; restore access to
the data dir or set `OPENAI4S_INSTALL_ID` to a stable value before using BYOC.

### Confinement status (Prototype)

`openai4s_compute_provider` ships a confinement probe and an `expect_confined` mode, and the host now supplies the boundary that probe looks for: [`security/byoc_confinement.py`](../openai4s/security/byoc_confinement.py) builds a Seatbelt profile on macOS and a bubblewrap invocation on Linux, and [`compute/manager.py`](../openai4s/compute/manager.py) wraps the helper in it. The two travel together — whenever the host wraps, it also passes `expect_confined=1` and the anchor the probe compares against (`OPENAI4S_HOST_HOME_DEV`, the real home's device id; the netns anchor this replaces is now only a fallback for a host a release behind). The host synthesizes that anchor after its environment allowlist is applied, and only for the wrapped spawn; every spawn otherwise gets the same allowlisted environment, so the degraded `auto` paths are no wider than the confined one. Still do not read "the helper ran" as "the helper was confined" — read `confinement_status()`, which answers from the same self-test every other surface uses.

The boundary is the **filesystem** one: `$HOME` is replaced, writes are confined to the job's stage directory, and on macOS the keychain services are denied as well, since `security find-generic-password` asks securityd rather than reading a file. So is the way to Docker, which can mount the home folder: on Linux its default socket is hidden, and on macOS every helper but the NVIDIA provider's can connect to no unix socket but its own and the system's for looking up addresses. The host makes that directory anew for each operation, where the daemon keeps its temporary files, and the packed inputs and outputs of a `byoc:*` job pass through it: `TMPDIR` decides which disk needs room for them. **Network isolation is a separate capability and is not enabled** (`network_isolated: false`): a helper whose job is calling a provider's REST API cannot live in an empty netns without a host egress proxy. `host.compute` remains **Prototype** — but for the reason in [`docs/v02-decisions.md`](v02-decisions.md), that no specific cloud GPU provider has been named production-grade, not because the boundary is unbuilt.

`OPENAI4S_COMPUTE_CONFINEMENT` mirrors `OPENAI4S_KERNEL_SANDBOX`'s vocabulary:

- `auto` (default) — wrap the helper wherever a boundary can be established; where none can, run unconfined and report that degradation rather than implying a boundary.
- `enforce` — refuse `byoc:*` ops on a host that cannot establish a verified boundary (no `bwrap`/`sandbox-exec`, a failing self-test, or an unsupported platform), and refuse on every op rather than only at submit. Fail closed rather than pretend.
- `off` — skip the wrapping entirely, by explicit configuration. This is **no longer the same as `auto`**: `auto` confines wherever it can.

The confined helper that stages, runs, and harvests each job is the **worker runtime** package [`openai4s_compute_provider`](../openai4s_compute_provider) — shared by every `byoc:*` provider. Despite its name it is a worker runtime, not a provider registry; it is kept under that legacy name for import compatibility (see [`docs/package-architecture.md`](package-architecture.md)). Its import-time secret-scrubbing guarantees are documented in [`docs/security.md`](security.md).

## 2 · `host.fold` / `host.score_mutations` — purpose-built science services over SSH

- **`host.fold(seq)`** invokes the registered folding service over SSH (the in-repo reference runner is [`scripts/fold_remote.sh`](../scripts/fold_remote.sh)). A successful response contains a validated PDB structure and per-residue pLDDT; method, model and hardware metadata come from the actual response or registry, and remain null when absent.
- **`host.score_mutations(...)`** invokes the registered mutation-scoring service. Both existing CSV contracts (`mutation,score` and `position,wt,mut,mutation,esm_score`) retain their original names and bytes.

Both calls accept only the 20 canonical ASCII amino-acid letters, normalizing case and whitespace. Empty inputs, FASTA headers and unsupported residues (including X/U/O) fail before SSH; errors identify the normalized 1-based position without echoing the sequence. Folding retains the 1200-residue cap and scoring the 1024-residue cap. GPU indices are nonnegative integers, bounded by a positive registered device count; zero registered devices means the count is unknown. Cycles/steps are positive integers. Position lists, tuples and comma-separated integer strings use 1-based in-sequence indices; booleans, fractions, empty items and nonfinite values are rejected.

Zero SSH exit status is required even when all output markers are present. JSON objects, strict base64/UTF-8, finite coordinates/scores, sequence/modelled-residue counts, mutation identities and CSV column agreement are validated before success provenance is recorded. Invalid or incomplete payloads return the single-key Host error contract, raised as `RuntimeError` in Python Cells. Every requested position must appear in at least one CSV row; no fixed candidate count per position is assumed. Optional `top5` entries must match those validated rows. Because the service does not declare an aggregate statistic rule, the top-level `mean_score` is null; `summary.mean_score` is null when provided and remains omitted when absent. These structural checks do not establish prediction accuracy; failures never automatically rerun the remote job.

Both are governed by a strict **no-fabrication policy** — when no host is configured they *refuse and error* rather than invent a structure or scores — and each result records a reproducibility-provenance snapshot into the files that the calling Cell wrote, and into no others. This holds for a background Cell and for a Cell of a sub-agent's, too; the files of a background Cell that a sub-agent started get none. A file gets it when the Cell is known to have written it: the Cell opened it itself (the first 256 files count), or wrote it through `host`. What a thread, a compiled library (RDKit's `SDWriter` and `torch.save` are two) or another program wrote, and a file that the Cell wrote under another name and then renamed, get it only in a foreground Cell that ran with no other Cell beside it. A file that two Cells wrote at the same time gets none. A kernel reports which files its Cell opened when the Cell ends, so nothing is known of them if the kernel died.

### Auto-provisioning

You don't have to hand-configure model services. Register an SSH GPU host in **Settings → Compute**; when a GPU/protein task needs a service that isn't set up yet, the agent calls the built-in **`REMOTE_GPU_PROVISIONER`** specialist, which SSHes in, installs the real wrappers, **verifies** them, and only then **registers** the capability (no fake registration — registration only succeeds after the remote service is confirmed). Inspect the registry with `host.remote_gpu_status()`. Prefer **project-scoped** permission rules for remote work (e.g. `ssh my-gpu-host *`).

### Config

| env var | for |
|---|---|
| `MODAL_TOKEN_ID` / `MODAL_TOKEN_SECRET` | Modal (`byoc:modal`). Saved the same way in **Settings → Compute**; a value in the daemon's environment wins. There is no connection test: Modal's API is not a single authenticated HTTP read. |
| `NVIDIA_API_KEY` / `NGC_API_KEY` | NVIDIA NIM (`hosted` / `self_hosted`). Either can instead be saved in **Settings → Compute**, through the credentials broker (keychain or environment injection, never returned to the browser), with a connection test; a value in the daemon's environment wins over a saved one. The test reads NVIDIA's public model list without the key, then sends the key on a one-token chat request, which the service refuses with 403 when it does not know the key (a valid key spends one token). It used to judge the key on the model list, which NVIDIA serves to anyone, so every string read as connected; a made-up key is now refused by the live service. The offline suite injects the transport and never calls out. |
| `OPENAI4S_FOLD_SSH` · `OPENAI4S_FOLD_SCRIPT` · `OPENAI4S_FOLD_JOBS_DIR` | `host.fold` over SSH |
| `OPENAI4S_ESM_JOBS_DIR` | `host.score_mutations` scratch dir |

SSH auth stays in your `~/.ssh/config` / ssh-agent — the registry stores no secrets.
