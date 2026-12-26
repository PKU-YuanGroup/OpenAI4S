# Remote-job shell templates

[中文说明](README_zh.md)

[`ComputeManager`](../manager.py) copies these two templates into the staging tree it builds for each job, and they run inside a BYOC provider sandbox. They are not daemon startup scripts, and the direct SSH compatibility path never touches them.

## Files

| File | Responsibility |
| --- | --- |
| [`run.sh.tmpl`](run.sh.tmpl) | The job entry point, kept deliberately small: strict Bash mode, a change into the staged work directory, then the submitted command substituted at `{{COMMAND}}`. |
| [`wrapper.sh.tmpl`](wrapper.sh.tmpl) | Supervises `run.sh` in a process group of its own. It keeps stdout and stderr apart, enforces both the job timeout and the sandbox deadline, reaps surviving descendants, writes the phase and deadline markers, and always tries to archive `out/` plus the logs as `out.tar.gz`. |

## Runtime contract

- Results have to be written under `./out/`. An empty `out/` is only a warning.
- The deadline-control environment values (`OPENAI4S_JOB_TIMEOUT_S`, `OPENAI4S_HARVEST_MARGIN_S`, `OPENAI4S_TERM_GRACE_S`, and either `OPENAI4S_SANDBOX_REMAINING_S` or `OPENAI4S_SANDBOX_DEADLINE_EPOCH`) are read and made read-only before `.job_env` is sourced, so a job cannot widen those limits through its own variables. The sandbox deadline exists only when the host supplies one: with no value the watchdog is simply not armed, which is the honest behaviour but not the same thing as "a deadline is always in force". The manager stamps the container's expiry when it creates the sandbox, so a later job reusing a warm container inherits the time already spent.
- The workload gets its own session and process group. TERM, then a grace period, then KILL, and the wrapper tries to stop the descendants before results are staged.
- `.launched/` lets a poll find out whether the job can still end. The launch creates it and writes the process id of the wrapper to `.launched/pid.<job>`, with what tells which process list and which boot that id belongs to. The wrapper adds the id of the command (`.launched/command.<job>`), and goes on if it cannot. Both are only hints: a job can delete them, and is then taken to be running.
- `.phase` records either `done:<rc>:<wall>:<job>` or `harvest_failed:<rc>:<wall>:<job>`. If the archive cannot be made, what there is of it is deleted first, so that this line still fits on a full disk. The order in which the deadline and job-timeout sentinels are written is part of the contract the host and provider use to classify how a job ended.
- `<job>` is the name of the directory that the job works in. A command may copy the whole directory of an earlier job into its own, these marks included, and the end of that job is not the end of this one. For the same reason the shell reads all of `run.sh` before it starts (`. ./run.sh`). `bash run.sh` would read it bit by bit, and go on in the middle of the other job's script.
- Output staging is attempted even after a timeout or a non-zero workload exit, so logs and partial results can still be harvested.

## Security and portability boundaries

- `{{COMMAND}}` is executable job content on purpose, not shell-escaped data. What keeps it safe is the provider sandbox and the authority granted at submission.
- The wrapper assumes a Linux/GNU-style environment with Bash, `setsid`, `timeout`, `tar`, process groups, and `/proc/<pid>/stat`. It is not a portable local shell wrapper.
- `.job_env` is sourced inside a sandbox that is already authorized. The control variables are protected, but every other job environment value stays available to the workload.
- Marker files are defensive coordination signals, not cryptographic attestations. The wrapper narrows the window in which they could be forged; the host still has to treat remote output as untrusted.
- All the template produces is one per-job archive. Extraction on the host, path validation, durable registration, Artifact versioning, and scientific validation are separate responsibilities and can each fail on their own.

## Related documentation

- [Compute backend](../README.md)
- [Remote compute](../../../docs/compute.md)
- [Worker runtime](../../../openai4s_compute_provider/README.md)
