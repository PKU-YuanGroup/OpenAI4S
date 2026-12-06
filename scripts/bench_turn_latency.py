"""Time real agent turns against a real model, end to end.

Not a test and not run by any gate: every number here is a live provider's
latency. It starts its own daemon in a scratch data directory (never the real
``~/.openai4s``), sends each task as a message to a new session, and reports
per task, in seconds from the moment the message was sent:

- ``ready_s``: the answer was written (its Reviewer card opened then);
- ``answer_s``: the turn returned (``POST /message`` with ``wait: true``),
  which is when the composer is free again; ``held_s`` is the difference,
  what the turn did after its answer was ready;
- ``review_s``: the turn's Reviewer card settled (``review_call_s`` after the
  answer was ready);
- ``idle_s``: nothing of the session runs or waits any more (a review
  follow-up turn and its re-check included);

and the model calls the daemon made meanwhile, from its event log: the turn's
own (``agent_calls``, ``agent_model_s``, up to ``ready_s``) and all of them,
the title, memory and Reviewer calls included. The Reviewer's reasoning tokens
come from the usage it recorded. The model and its key come from the
environment, as for ``openai4s serve``, e.g. ``OPENAI4S_LLM_PROVIDER=ark
OPENAI4S_LLM_MODEL=... ARK_API_KEY=...``; nothing here reads or prints a key.

``--source DIR`` runs the daemon from another checkout (``PYTHONPATH`` and the
working directory point at it) with this interpreter's packages, to time two
trees under the same model, hour and network. The report names the
``openai4s`` package the daemon imported.

    uv run python scripts/bench_turn_latency.py --repeat 2 --json out.json
"""

from __future__ import annotations

import argparse
import json
import os
import socket
import sqlite3
import statistics
import subprocess
import sys
import tempfile
import time
import urllib.request
from contextlib import closing
from pathlib import Path
from typing import Any

#: Two shapes of work: an answer from knowledge (no tools, so no review), and
#: a small analysis that runs Cells, saves a figure and is reviewed.
DEFAULT_TASKS = {
    "qa": "In two sentences: what does the Michaelis constant Km measure?",
    "histogram": (
        "Draw 1000 samples from a standard normal distribution with numpy "
        "(seed 0), plot their histogram with matplotlib, save it as hist.png, "
        "and report the sample mean and standard deviation."
    ),
}


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


class Daemon:
    """An ``openai4s serve`` in a scratch data directory, stopped on exit."""

    def __init__(self, data_dir: Path, source: Path | None, port: int) -> None:
        self.data_dir = data_dir
        self.port = port
        self.env = {
            **os.environ,
            "OPENAI4S_DATA_DIR": str(data_dir),
            "OPENAI4S_SKIP_DOTENV": "1",
            "OPENAI4S_NO_OPEN": "1",
        }
        self.cwd = str(source) if source else None
        if source:
            self.env["PYTHONPATH"] = os.pathsep.join(
                [str(source), *filter(None, [os.environ.get("PYTHONPATH")])]
            )
        self.proc: subprocess.Popen[bytes] | None = None
        self.token = ""

    def package(self) -> str:
        probe = subprocess.run(
            [sys.executable, "-c", "import openai4s; print(openai4s.__file__)"],
            env=self.env,
            cwd=self.cwd,
            capture_output=True,
            text=True,
            check=True,
        )
        return probe.stdout.strip()

    def __enter__(self) -> Daemon:
        with open(self.data_dir / "bench-daemon.log", "wb") as log:
            self.proc = subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "openai4s",
                    "serve",
                    "--no-open",
                    "--port",
                    str(self.port),
                ],
                env=self.env,
                cwd=self.cwd,
                stdout=log,
                stderr=subprocess.STDOUT,
            )
        try:
            self._wait_until_up()
        except BaseException:
            self.__exit__()
            raise
        return self

    def _wait_until_up(self) -> None:
        assert self.proc is not None
        token = self.data_dir / "access-token"
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                raise RuntimeError(
                    f"daemon exited ({self.proc.returncode}); see "
                    f"{self.data_dir / 'bench-daemon.log'}"
                )
            try:
                with urllib.request.urlopen(
                    f"http://127.0.0.1:{self.port}/health", timeout=2
                ) as reply:
                    healthy = reply.status == 200
            except OSError:
                healthy = False
            if healthy and token.is_file():
                self.token = token.read_text().strip()
                return
            time.sleep(0.25)
        raise RuntimeError("daemon did not answer /health within 120 s")

    def __exit__(self, *_exc: object) -> None:
        if self.proc is None or self.proc.poll() is not None:
            return
        self.proc.terminate()
        try:
            self.proc.wait(timeout=30)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait(timeout=10)

    def call(
        self, method: str, path: str, body: Any = None, timeout: float = 30
    ) -> Any:
        request = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/api/v1{path}",
            data=None if body is None else json.dumps(body).encode(),
            method=method,
            headers={
                "Authorization": f"Bearer {self.token}",
                "Content-Type": "application/json",
            },
        )
        with urllib.request.urlopen(request, timeout=timeout) as reply:
            return json.loads(reply.read().decode() or "null")

    def model_calls(
        self, since: float, until: float
    ) -> list[tuple[float, float, bool]]:
        """``(ended, seconds, agent)`` of each model call ended in the window.

        ``agent``: made on the turn's own request (its log line carries the
        request's correlation id); the title, memory and Reviewer calls run
        on threads of their own and carry none.
        """

        calls: list[tuple[float, float, bool]] = []
        log = self.data_dir / "logs" / "events.log"
        if not log.is_file():
            return calls
        with log.open(encoding="utf-8") as lines:
            for line in lines:
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                if event.get("event") not in {"llm.call.end", "llm.call.error"}:
                    continue
                ended = float(event.get("ts") or 0)
                if since <= ended <= until:
                    seconds = float(event.get("duration_ms") or 0) / 1000
                    calls.append((ended, seconds, bool(event.get("correlation_id"))))
        return calls

    def review_tokens(self, frame_id: str) -> list[dict]:
        """The usage the Reviewer calls of a session recorded, oldest first."""

        database = self.data_dir / "openai4s.db"
        try:
            with closing(
                sqlite3.connect(f"file:{database}?mode=ro", uri=True, timeout=5)
            ) as db:
                rows = db.execute(
                    "SELECT usage FROM llm_usage_calls WHERE root_frame_id = ? "
                    "AND purpose = 'review' ORDER BY call_id",
                    (frame_id,),
                ).fetchall()
        except sqlite3.Error:
            return []
        usage = []
        for (raw,) in rows:
            try:
                usage.append(json.loads(raw or "{}"))
            except ValueError:
                continue
        return usage


def _reviews(daemon: Daemon, frame_id: str) -> list[dict]:
    """The session's Reviewer cards, oldest first."""

    steps = daemon.call("GET", f"/frames/{frame_id}/steps").get("steps") or []
    return [step for step in steps if step.get("kind") == "review"]


def _busy(daemon: Daemon, frame_id: str, cards: list[dict]) -> bool:
    queue = daemon.call("GET", f"/frames/{frame_id}/execution-queue") or {}
    if queue.get("owner") or int(queue.get("queued_count") or 0):
        return True
    return any(card.get("status") == "running" for card in cards)


def run_task(daemon: Daemon, project_id: str, text: str, limit_s: float) -> dict:
    frame = daemon.call("POST", "/frames", {"project_id": project_id})
    frame_id = str(frame.get("frame_id") or frame.get("id"))
    wall0, clock0 = time.time(), time.monotonic()
    result = daemon.call(
        "POST",
        f"/frames/{frame_id}/message",
        {"request": text, "wait": True},
        timeout=limit_s,
    )
    answer_s = time.monotonic() - clock0
    review_s = idle_s = None
    deadline = clock0 + limit_s
    while time.monotonic() < deadline:
        now = time.monotonic() - clock0
        cards = _reviews(daemon, frame_id)
        # No card at all: the turn did no work (H-14) or review is off.
        if review_s is None and cards and cards[0].get("status") != "running":
            review_s = now
        if not _busy(daemon, frame_id, cards):
            # A finished review queues its follow-up turn just after its card
            # settles; idle only if it still is a moment later.
            time.sleep(2.0)
            cards = _reviews(daemon, frame_id)
            if not _busy(daemon, frame_id, cards):
                idle_s = now
                break
        time.sleep(0.5)
    cards = _reviews(daemon, frame_id)
    calls = daemon.model_calls(wall0, time.time())
    # The Reviewer's card opens once the answer is written, in either tree: the
    # moment the answer was ready, whatever the turn did after it.
    ready_s = answer_s
    if cards and cards[0].get("created_at"):
        opened = float(cards[0]["created_at"])
        opened = opened / 1000 if opened > 1e11 else opened  # ms or s
        ready_s = min(answer_s, opened - wall0)
    agent = [
        seconds for ended, seconds, own in calls if own and ended <= wall0 + ready_s + 1
    ]
    tokens = daemon.review_tokens(frame_id)
    return {
        "frame_id": frame_id,
        "status": result.get("status"),
        "ready_s": round(ready_s, 2),
        "answer_s": round(answer_s, 2),
        # How long the composer stayed locked after the answer was ready.
        "held_s": round(answer_s - ready_s, 2),
        "review_s": None if review_s is None else round(review_s, 2),
        "review_call_s": (
            None if review_s is None else round(max(review_s, answer_s) - ready_s, 2)
        ),
        "idle_s": None if idle_s is None else round(idle_s, 2),
        "reviews": [
            {
                "status": card.get("status"),
                "verdict": (card.get("output") or {}).get("verdict"),
                "mode": (card.get("input") or {}).get("mode"),
            }
            for card in cards
        ],
        "review_reasoning_tokens": [
            int(usage.get("reasoning_tokens") or 0) for usage in tokens
        ],
        "agent_calls": len(agent),
        "agent_model_s": round(sum(agent), 2),
        "model_calls": len(calls),
        "model_s": round(sum(seconds for _ended, seconds, _own in calls), 2),
    }


_MEDIANS = (
    "ready_s",
    "answer_s",
    "held_s",
    "review_call_s",
    "idle_s",
    "agent_calls",
    "agent_model_s",
    "model_s",
)


def _summary(rows: list[dict]) -> dict:
    def median(key: str) -> float | None:
        values = [row[key] for row in rows if row.get(key) is not None]
        return round(statistics.median(values), 2) if values else None

    return {key: median(key) for key in _MEDIANS}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--task",
        action="append",
        metavar="NAME=TEXT",
        help="a task to time (repeatable); default: the built-in qa and histogram",
    )
    parser.add_argument("--repeat", type=int, default=1, help="runs per task")
    parser.add_argument("--source", type=Path, help="checkout the daemon runs from")
    parser.add_argument("--data-dir", type=Path, help="scratch data directory")
    parser.add_argument("--limit", type=float, default=900.0, help="seconds per task")
    parser.add_argument("--json", type=Path, help="also write the report here")
    args = parser.parse_args(argv)

    tasks = dict(DEFAULT_TASKS)
    if args.task:
        tasks = {}
        for item in args.task:
            name, _, text = item.partition("=")
            if not text:
                parser.error(f"--task wants NAME=TEXT, got {item!r}")
            tasks[name] = text
    home = Path.home() / ".openai4s"
    with tempfile.TemporaryDirectory(prefix="openai4s-bench-") as scratch:
        data_dir = (args.data_dir or Path(scratch) / "data").resolve()
        if data_dir == home.resolve():
            parser.error("refusing to run against the real ~/.openai4s")
        data_dir.mkdir(parents=True, exist_ok=True)
        with Daemon(data_dir, args.source, _free_port()) as daemon:
            report: dict[str, Any] = {
                "package": daemon.package(),
                "provider": os.environ.get("OPENAI4S_LLM_PROVIDER", ""),
                "model": os.environ.get("OPENAI4S_LLM_MODEL", ""),
                "tasks": {},
            }
            print(f"daemon code: {report['package']}", flush=True)
            projects = daemon.call("GET", "/projects").get("projects") or []
            project_id = str(projects[0]["project_id"])
            for name, text in tasks.items():
                rows = []
                for run in range(1, args.repeat + 1):
                    row = run_task(daemon, project_id, text, args.limit)
                    rows.append(row)
                    print(
                        f"{name} #{run}: ready {row['ready_s']} s, composer free "
                        f"{row['answer_s']} s (held {row['held_s']} s), review "
                        f"{row['review_s']} s ({row['review_call_s']} s, reasoning "
                        f"tokens {row['review_reasoning_tokens']}), idle "
                        f"{row['idle_s']} s; agent {row['agent_calls']} calls "
                        f"({row['agent_model_s']} s), all {row['model_calls']} "
                        f"calls ({row['model_s']} s) {row['status']}",
                        flush=True,
                    )
                report["tasks"][name] = {"runs": rows, "median": _summary(rows)}
    print(json.dumps({k: v["median"] for k, v in report["tasks"].items()}, indent=2))
    if args.json:
        args.json.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
