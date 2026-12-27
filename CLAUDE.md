# CLAUDE.md / AGENTS.md

OpenAI4S is a scientific research agent: provider-native JSON tool calls are the control plane, persistent Python/R kernels the execution plane, and a Python cell calls the in-kernel `host` synchronously. The core (engine, LLM client, web daemon) is stdlib-only; `tests/test_codebase_rules.py` enforces that.

## Checking a change

- `uv run python scripts/check_changes.py` runs the offline CI gates your diff needs: pre-commit (format, lint, strict mypy, the bilingual README pair every directory keeps), the credential scan, the parallel pytest suite, and the response captures, harness tier, frontend build or wheel build when you touched their inputs. `--dry-run` prints the plan.
- While iterating, scope it: `uv run pytest tests/test_x.py -k name`.

## Judgment no check makes

- The default suite is offline: a test that needs a live service, model or network carries one of the markers `pyproject.toml` deselects.
- A test that stubs a backend service carries `@pytest.mark.stubbed_backend`; otherwise the response-shape capture publishes the stub's shape as the route's contract.
- Edit the compatibility facades surgically (`server/gateway.py`, `host_dispatch.py`, `store.py`, `sdk/host.py`, `kernel/worker.py`, `kernel/manager.py`); new logic belongs in the owning service, repository or tool.
- Kernel I/O is deadlock-sensitive: keep the single frame reader, the id-routed `host_response` and `_HOST_CALL_LOCK`, and rerun `tests/test_kernel.py`.
- CI is Linux (bubblewrap, `sh` execs where macOS forks): force the Linux branch locally when you change sandbox, subprocess or platform code.
- Never run a daemon or test against the real `~/.openai4s` or the system keychain: point `OPENAI4S_DATA_DIR` at a scratch directory and set `OPENAI4S_SKIP_DOTENV=1` and `OPENAI4S_SECRET_STORE=plaintext`.
- A route or service existing is not a feature finished: check its UI call site, and drive kernel, streaming and UI changes end to end against a running `openai4s serve`.
