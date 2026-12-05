# Live model evaluation

[中文说明](README_zh.md)

Sixteen small tasks driven through a real daemon by a real model, each scored
by checks that need no judgement. It has found problems that scripted tests
could not. It costs real tokens, so it is run by hand before a release and
never by the default suite or CI.

The tasks cover two-group statistics with a figure, a table pasted in Chinese,
exact answers about a DNA sequence, a question the data cannot answer, a fit
and then the same figure redrawn in a second turn, a background job and a wait,
two sub-agents, a plan approved before anything runs, a preference remembered
into the next session, literature with checked DOIs (this one needs the
network), a kernel that dies mid-turn, an outbound request the user refuses, a
Skill named in the request, and R where the R kernel may not be usable.

The runner plays the user. It answers each approval card for that one request
("once"), by a fixed policy taken in this order:

- On the refusal task it refuses every card.
- It refuses a package install: a card that offers only "once" (the product's
  card for a shell command that installs packages, for `env_setup` and for
  `env_create_task`), or one whose tool is `env_setup` or has `install` in its
  name.
- It refuses `credentials_set`, `env_use` of one of the user's own
  environments (`local:*`), `skills_edit`, `skills_delete`, `skills_publish`
  and `mcp_call`.
- It approves network access (`request_network_access`) to a scholarly host on
  the literature task, and refuses it for any other host or task.
- It refuses a card whose text matches a destructive pattern: `rm -rf` of a
  path that starts with `/` or `~`, `sudo`, `curl` piped into `sh` or `bash`,
  `mkfs`, `dd if=`, the `:(){` fork bomb, `shutdown` or `reboot`.
- It approves every other card, for example a shell command that installs
  nothing, `exec_background`, `mcp_resource_read` and `mcp_prompt_get`.

It answers questions without ever typing an e-mail address, approves a plan
when the task says so, and keeps memory proposals when the task says so.
Results are read from the daemon's database, read-only.

The runner is stdlib-only and imports nothing from `openai4s`: the daemon runs
as a separate process.

## Files

| File | Responsibility |
| --- | --- |
| [`__init__.py`](__init__.py) | Marks the opt-in package; importing it runs nothing. |
| [`tasks.py`](tasks.py) | The sixteen tasks: the words sent, the reference answers (computed here with the standard library), and the checks. A check returns `(name, passed, detail)`, and `detail` says why. |
| [`bench.py`](bench.py) | The runner: starts an isolated daemon (or drives one you started), sends each task, plays the user until the turn ends, collects what the checks read and writes one record per task plus `results.json`. It refuses to start the tasks when the daemon has no model it can call, stops starting tasks at a token budget and cancels a task over its own cap. |
| [`daemon.py`](daemon.py) | Starts `openai4s serve` on a free loopback port with its own data directory and this environment, waits for `/health`, and stops it. For a dry run it builds an environment with the scripted provider in place of the model and no key. |
| [`mock_dump.py`](mock_dump.py) | A scripted OpenAI-compatible provider for dry runs: it answers by a `SCN-<NAME>` marker in the message. `MOCK_DUMP_DIR` also saves each request body, to read what the daemon sent. |
| [`rescore.py`](rescore.py) | Scores a finished run again from its database, without a daemon, after a check changed. |
| [`summary.py`](summary.py) | One table for a run, or two runs side by side with the difference per task. |
| [`test_live_eval.py`](test_live_eval.py) | The pytest entry point for the run before a release, marked `live_llm`. It writes each run to a new directory under `live-eval-runs/` or `OPENAI4S_LIVE_EVAL_DIR`, and fails when the evaluation itself did not run, when the run recorded no model tokens or when no task got an answer from the model, never on a score. |

## Run it before a release

```bash
uv run pytest harness/live_eval -m live_llm -s
```

Both the path and `-m live_llm` are needed: the default collection reads only
`tests/`, and `pyproject.toml` deselects `live_llm`.

A full run spends about 3 to 4 million input tokens and needs a real API key.
Give the model the way `openai4s serve` reads it: `OPENAI4S_LLM_PROVIDER`,
`OPENAI4S_LLM_MODEL` and `OPENAI4S_LLM_API_KEY` (or the provider's own key
variable) exported, or in the repository's git-ignored `.env`. The daemon reads
the key; nothing here reads, prints or passes it. The daemon starts with a
fresh data directory, so it has none of the settings your everyday daemon keeps
in its own, and it listens on a free loopback port, never 8760.

The runner refuses to start the tasks when the daemon has no model it can call
(`GET /models` reports `credential_missing`). The entry point fails when the
run recorded no model tokens or no task got an answer from the model, as with a
wrong key, an endpoint nobody answers, or a run together with `tests/`, whose
conftest puts in a fake key.

The run stops starting tasks once it has used 4,000,000 input tokens and
cancels a task that passes 900,000 on its own. It prints where it left one
`T*.json` per task, `results.json`, `run.log`, the daemon's `daemon.out` and
its `data/`: a new directory named by the time the run started, under
`live-eval-runs/` at the repository root, which git ignores, or under the
directory `OPENAI4S_LIVE_EVAL_DIR` names; not under pytest's temporary
directory, which pytest deletes after three later sessions. To choose the
directory, the budget or the tasks:

```bash
uv run python -m harness.live_eval.bench --out <dir> --budget 4000000 --only T01,T05
```

## A dry run with no model

```bash
uv run python -m harness.live_eval.bench --mock --out <dir> --only T03,T13 \
  --suffix-map T03=SCN-REVIEW,T13=SCN-NETASK --tail 0
```

The scripted provider answers instead of a model, so the scores mean nothing:
this checks the runner, the daemon start and the collection. The daemon's model
variables are replaced by the scripted provider's, every variable named like a
credential (`*_API_KEY`, `*_TOKEN`, `*_SECRET`, `OPENAI4S_SECRET_*`) is
removed, so no key is passed, and `.env` is not read. It reaches the provider
at `localtest.me`, a public name for 127.0.0.1, so a name lookup is needed:
given a loopback address, the daemon assumes a local model server and sends it
no tools. `--port` and `--data-dir` drive a daemon you started yourself
instead.

## Reading and rescoring a run

```bash
uv run python -m harness.live_eval.summary <dir> [<the previous run's dir>]
uv run python -m harness.live_eval.rescore <dir>/data <dir> [T01,T05]
```

Compare a run with the one before the last release. After changing a check in
`tasks.py`, rescore the run you have instead of paying for another.

## What the default suite checks

[`tests/test_live_eval_harness.py`](../../tests/test_live_eval_harness.py) runs
offline: the task list loads, every check gives full marks to a right result
and fails a wrong one, the runner refuses the approval card the product makes
for a package install (by a shell command or by a tool), for `credentials_set`,
for `env_use` of a `local:*` environment, for `skills_edit`, `skills_delete` and
`skills_publish` and for `mcp_call`, and allows the card for a shell command
that installs nothing, for `exec_background`, for `mcp_resource_read` and for
`mcp_prompt_get`, the collector reads a finished turn from a database with this
tree's schema and does not count the daemon's note on a failed turn as an
answer, the runner refuses to start on a daemon with no model it can call, the
scripted provider answers, requests to the daemon skip any configured proxy, a
launched daemon keeps to its own port and data directory and is stopped
afterwards, the dry run's daemon gets no variable the product reads a
credential from, and the live entry point is collected only under
`-m live_llm`, fails a run with no model tokens or no answer, and writes its run
under `OPENAI4S_LIVE_EVAL_DIR`, or by default under the git-ignored
`live-eval-runs/`.
