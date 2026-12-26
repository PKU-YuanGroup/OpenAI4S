---
name: remote-compute-modal
title: Modal remote compute
description: Run jobs in Modal Sandboxes on the user's own Modal account via host.compute.create('byoc:modal', ...), with or without a GPU, through the same submit→poll .result()→harvest flow as every byoc provider. Load once you've decided to dispatch to Modal.
license: Apache-2.0
origin: openai4s
category: platform
capabilities:
  network:
    mode: host_only
    domains: []

---

You're dispatching to **Modal**: the jobs run in one Modal Sandbox, a
container on the user's own Modal account, created on the first `submit_job()`
and torn down by `c.close()`. Inputs are untarred into the job's own
directory, `/work/<jobId>`, the job wrapper runs there, and its `out.tar.gz`
is harvested back into the workspace under `hpc/<jobId>/`, the same as every
other `byoc:` provider. Every submit puts an approval card in front of the
user and, once approved, spends their Modal credit.

**This provider has not been exercised against the live Modal service yet.**
It was built from Modal's public SDK reference and tested offline against a
stand-in. If something fails in a way the error does not explain, report the
`kind` and message to the user exactly; do not guess at a workaround and do
not present a result you did not harvest.

## Before the first submit

Two things must be in place, and both are the user's to set up:

| needs | where | if missing, the submit fails with |
|---|---|---|
| the `modal` Python package | the interpreter the OpenAI4S daemon runs (for a source install, `uv pip install modal` in its environment) | `provider_degraded` naming that interpreter |
| a Modal token: `MODAL_TOKEN_ID` (`ak-…`) and `MODAL_TOKEN_SECRET` (`as-…`) | Settings → Compute → Modal, or the daemon's environment (which wins) | `unauthorized` naming the missing half |

The token reaches the confined helper over its credential channel only. It is
never placed in an environment variable, never visible to your cells, and both
halves are scrubbed from every log tail that leaves the sandbox. Never ask the
user to paste a token into the chat or a cell.

A `uv sync` of the OpenAI4S environment removes packages its lockfile does not
list, `modal` included. If a provider that worked yesterday now fails with
`provider_degraded`, that is the likely reason.

## `provider_params={'modal': {...}}`

| key | meaning | default |
|---|---|---|
| `timeout` | the sandbox's lifetime in seconds, 660 to 86400; the last 600 are kept for the harvest | 3600 |
| `gpu` | a Modal GPU string such as `'T4'`, `'A10G'`, `'A100'`, `'H100:2'`, or a list of fallbacks | none (CPU only) |
| `cpu` | CPU cores to reserve (a number) | Modal's default |
| `memory` | memory to reserve, in MiB (an int) | Modal's default |
| `image` | a registry image such as `'python:3.11-slim'`; it must have `bash` and `tar` | Debian slim with Python 3.11 |
| `add_python` | a Python version to add to an `image` that has none | none |

Any other key is refused, so a misspelt `gpu` fails at create instead of
running your job on a CPU.

**Always pass `timeout`.** Modal ends a sandbox when its lifetime runs out,
whatever is running in it. When you declare the lifetime, the host stops a job
that still runs 600 s before the end, so its outputs survive. That job is
`timed_out` with `termination_reason: 'sandbox_deadline'`: a longer
`timeout_seconds` does not help it, a longer `timeout` does. Without one the
sandbox lives 3600 s and nothing stops the job before Modal reclaims the
container and its outputs with it. Size it for every job you will run through
the handle, not for one: later jobs reuse the warm sandbox and inherit the time
it has already spent. A GPU sandbox bills for its GPU until it ends, so do not
inflate it either.

## Workflow

Run `host.compute` from a Python cell (`run_cell`). Submit, print the job id,
and let the cell return: the kernel never blocks on compute. Poll `.result()`
from a later cell until the status is terminal, then read the harvested
`hpc/<jobId>/` files.

```python
# cell 1: create the handle and submit; the cell RETURNS
c = host.compute.create('byoc:modal', provider_params={'modal': {
    'gpu': 'A10G',
    'timeout': 2 * 3600,
}})
job = c.submit_job(
    intent='score 2,000 variants with the fine-tuned model on a Modal A10G',
    command='bash run.sh',
    inputs=[{'src': 'run.sh', 'dst_filename': 'run.sh'},
            {'src': 'variants.csv', 'dst_filename': 'variants.csv'}],
    outputs=[{'glob': 'out/*.csv', 'visibility': 'featured'},
             {'glob': '*.log', 'visibility': 'hidden'}],
    timeout_seconds=3600)
print('JOB_ID:', job.job_id)
```

`.result()` is non-blocking and is what drives the job forward: each call
probes the sandbox and, once the job is terminal, harvests `out.tar.gz`.
Nothing polls in the background, so a job you never poll is never harvested.

```python
# cell 2: one probe; re-run this cell until the status is terminal
r = c.attach_job('<JOB_ID>').result()
print(r['status'], r.get('exit_code'))
if r['status'] == 'succeeded':
    for path in r['featured_files']:
        host.save_artifact(path)
    c.close()
# `unknown` is not a finished job: poll again rather than closing over it.
```

`command=` is interpolated into a `run.sh`, which `bash` runs. For
anything beyond one program with arguments, ship a script through `inputs=`
and run it. `inputs=` stage flat into the directory in which the command
starts; only `./out/` plus `stdout.log`/`stderr.log` in there is harvested, so
end the script by copying results into `out/`, not into `/work/out`. Keep
`out/` small: the harvest runs in a bounded window.

The default image is Debian slim with Python 3.11 and nothing else. Install
what the job needs at the top of `run.sh` (`pip install -q …`), or pass an
`image` that already has it, which is faster for repeated jobs.

## When the job fails

Read `r['exit_code']`, `r['stdout_tail']` and `r['stderr_tail']` first. A
non-zero exit code with logs is the job failing on its inputs. Errors that come
back as `kind` instead:

- `provider_degraded`: the `modal` package is missing from the daemon's
  interpreter, or it does not accept the calls this provider makes. Tell the
  user which; it is not something a resubmit fixes.
- `unauthorized`: Modal refused the token, or half of it is missing. The user
  fixes it in Settings → Compute; resubmit on a fresh handle.
- `invalid_request`: a `provider_params` value Modal or this provider refused.
  The message names it.
- `image_build_failed`: Modal could not build or pull the `image`.
- `quota_exhausted` / `rate_limited`: the workspace is out of credit, at a
  concurrency limit, or throttled. Tell the user; do not loop on resubmits.

A job that is `failed` without an `exit_code` will never report one, and
`r['reason']` says why. If its sandbox has ended, usually because its lifetime
ran out, the outputs are gone with it: resubmit with a longer `timeout`.

If a job is `unknown` and `r['reason']` says that the provider does not know its
sandbox, it may still run and bill: Modal answers the same to a token of another
workspace. Tell the user, and do not cancel just to free the slot: `job.cancel()`
then ends every job in that sandbox, on record only. `c.close()` does not.

## Warm reuse and `close()`

The first `submit_job()` creates a sandbox, later ones reuse it, from another
handle too, and a harvest does not stop it: it runs, and bills, until
`c.close()` or its lifetime ends. Call `c.close()` after the last job; whatever
still runs in there ends. A second handle does not get a sandbox of its own.
`host.compute.set_concurrency_limit(k)` holds the whole session, sub-agents
included, to the user's ceiling; this provider's own ceiling is 8 live jobs.

Every job starts in a fresh directory of its own, `/work/<jobId>`, so a second
one can be submitted before the first is harvested. **Jobs that overlap run at
the same time** and share the GPU, the memory and the installed packages, so do
not let two of them run `pip install` at once. If a job needs the sandbox to
itself, submit it after `.result()` has reported the last one terminal. Leave
what later jobs should find, such as a venv or weights, in `/work/cache`: a job's
own directory is removed by the next submit once the job has been harvested.
If its files did not arrive, for instance because a link in `out/` made the
harvest refuse all of it, or if a time limit stopped the job, the directory stays.
`r['hint']` names it and says how to fetch what is in there. Mostly another job
can: `cp -rL ../<jobId>/out/. out/`. Do not copy the whole directory, because its
logs would take the place of the new ones. Read the hint first, because sometimes
the next job would destroy it.

`job.cancel()` destroys the sandbox as well, and every job in it ends. The next
`submit_job()` creates a new one, as it does when the lifetime of the old one ran
out, or has under a minute left beside the 600 s. Nothing that earlier jobs
installed is in it. Unless you cancelled yourself, a `[note]` says so. A sandbox
near its end that holds a job you have not polled to its end is not replaced: the
submit fails with `reuse_window_exhausted` and names the job. Poll or cancel
that, then resubmit.
