"""Start an isolated OpenAI4S daemon for the evaluation, and stop it again.

The daemon gets its own data directory, a free loopback port and this
process's environment. So the model and its key are the ones ``openai4s
serve`` always reads: the OPENAI4S_* variables, or the repository's
git-ignored ``.env``. Nothing here reads, prints or passes a key.

`mock_environment` is the one exception: a dry run removes every model
variable and every variable named like a credential, and points the daemon at
the scripted provider in ``mock_dump``.
"""

from __future__ import annotations

import os
import re
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path

#: Requests to the daemon go straight to loopback, never through a proxy an
#: operator has configured for the outside world.
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))

#: The model endpoint, model and key variables, matched as tests/conftest.py
#: matches them: per provider (OPENAI4S_ARK_MODEL, ...) and every OPENAI4S_LLM_*.
_MODEL_VARIABLE = re.compile(
    r"^OPENAI4S_(?:LLM_[A-Z0-9_]+|[A-Z0-9_]*(?:BASE_URL|MODEL|API_KEY))$"
)
#: Every name a credential travels under, whoever reads it: a provider's key
#: (CLAUDE_API_KEY, STEP_API_KEY, ...), a search or compute key (YDC_API_KEY,
#: NVIDIA_API_KEY), the access, share and relay tokens, and the secret store's
#: environment backend (OPENAI4S_SECRET_*).
_CREDENTIAL_SUFFIXES = ("_API_KEY", "_TOKEN", "_SECRET")
_CREDENTIAL_PREFIX = "OPENAI4S_SECRET_"


def _credential(name: str) -> bool:
    upper = name.upper()
    return upper.endswith(_CREDENTIAL_SUFFIXES) or upper.startswith(_CREDENTIAL_PREFIX)


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def mock_environment(environ: Mapping[str, str], mock_port: int) -> dict[str, str]:
    """`environ` with no model or key of its own, pointed at the scripted provider."""
    env = {
        key: value
        for key, value in environ.items()
        if not _MODEL_VARIABLE.match(key) and not _credential(key)
    }
    env.update(
        # The repository's .env would put a real key back.
        OPENAI4S_SKIP_DOTENV="1",
        OPENAI4S_SECRET_STORE="plaintext",
        OPENAI4S_LLM_PROVIDER="ark",
        # A loopback base URL makes the provider's capabilities conservative,
        # and then no tools are sent. localtest.me is public DNS for 127.0.0.1.
        OPENAI4S_LLM_BASE_URL=f"http://localtest.me:{mock_port}/v1",
        OPENAI4S_LLM_API_KEY="mock",
    )
    return env


def _healthy(port: int) -> bool:
    try:
        with OPENER.open(f"http://127.0.0.1:{port}/health", timeout=2) as reply:
            return reply.status == 200
    except (urllib.error.URLError, OSError):
        return False


@contextmanager
def isolated_daemon(
    run_dir: Path,
    *,
    environ: Mapping[str, str] | None = None,
    timeout: float = 120.0,
) -> Iterator[tuple[int, Path]]:
    """Run ``openai4s serve`` on 127.0.0.1 with ``run_dir/data`` as its data.

    Yields the port and the data directory once ``/health`` answers. The log
    is ``run_dir/daemon.out``. The default port 8760 and ``~/.openai4s`` are
    never used, whatever the environment says.
    """
    run_dir = Path(run_dir)
    data_dir = run_dir / "data"
    workdir = run_dir / "cwd"
    data_dir.mkdir(parents=True, exist_ok=True)
    workdir.mkdir(parents=True, exist_ok=True)
    port = free_port()
    env = dict(os.environ if environ is None else environ)
    env.update(
        OPENAI4S_DATA_DIR=str(data_dir),
        OPENAI4S_HOST="127.0.0.1",
        OPENAI4S_PORT=str(port),
        OPENAI4S_NO_OPEN="1",
    )
    log_path = run_dir / "daemon.out"
    with open(log_path, "ab") as log:
        proc = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "openai4s",
                "serve",
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
                "--no-open",
            ],
            cwd=workdir,
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
        )
        try:
            deadline = time.monotonic() + timeout
            while not _healthy(port):
                if proc.poll() is not None:
                    tail = log_path.read_text("utf-8", "replace")[-2000:]
                    raise RuntimeError(f"the daemon exited before answering:\n{tail}")
                if time.monotonic() > deadline:
                    raise RuntimeError(f"the daemon did not answer within {timeout}s")
                time.sleep(0.25)
            yield port, data_dir
        finally:
            proc.terminate()
            try:
                proc.wait(30)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(10)
