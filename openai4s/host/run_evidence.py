"""What the daemon learns about one run while it serves the run's ``host`` calls.

A run is a Cell, a background Cell, a Cell of a sub-agent's, or a call of the
agent's own tool that writes files. A session has one dispatcher, and several runs
can be calling it at once. So what a call leaves behind for the files of its run
is kept with that run, and never with the session, where the next one to look
would take it.

One thread reads a kernel's requests and serves them for as long as the run
takes. Evidence is bound to that thread: a call belongs to the run that made it,
also when the answer comes after somebody has given up on that run.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

#: Where the evidence travels on a Cell's result, from the thread that served the
#: Cell to whoever registers its files. Whoever owns the result takes it off
#: before it goes to the Notebook or to the model.
RUN_EVIDENCE = "_openai4s_run_evidence"


class RunEvidence:
    """Where one run's results were computed, and which files it surely wrote."""

    __slots__ = ("answer", "remote", "written")

    def __init__(self) -> None:
        #: One entry for every fold and mutation score that the run asked for.
        self.remote: list[dict[str, Any]] = []
        #: Paths in the workspace. A file that is missing here can still be the
        #: run's: a thread or another program may have written it.
        self.written: set[str] = set()
        #: What the last of the daemon's own tools that write files answered. The
        #: agent gets it as text, which does not say everything that is in it.
        self.answer: dict[str, Any] | None = None

    def accompany(self, result: dict[str, Any]) -> None:
        """Go with ``result``, which names the files its kernel saw it open."""
        opened = result.get("files_written")
        if isinstance(opened, list):
            self.written.update(path for path in opened if isinstance(path, str))
        result[RUN_EVIDENCE] = self


def run_evidence(result: object) -> RunEvidence | None:
    """The evidence that came with a result. A worker cannot send any itself."""
    found = result.get(RUN_EVIDENCE) if isinstance(result, dict) else None
    return found if isinstance(found, RunEvidence) else None


class RunEvidenceScope:
    """The run whose calls this thread is serving, if it is serving one."""

    def __init__(self) -> None:
        self._local = threading.local()

    def current(self) -> RunEvidence | None:
        return getattr(self._local, "evidence", None)

    @contextmanager
    def bind(self) -> Iterator[RunEvidence]:
        """Collect evidence for one run, for as long as this lasts."""
        previous = self.current()
        evidence = self._local.evidence = RunEvidence()
        try:
            yield evidence
        finally:
            self._local.evidence = previous

    def note_written(self, result: object) -> None:
        """Note what a tool of the daemon's that writes files did for the run.

        A tool that failed answers with an ``error``, and names no ``path``.
        """
        evidence = self.current()
        if evidence is None or not isinstance(result, dict):
            return
        evidence.answer = result
        path = result.get("path")
        if isinstance(path, str):
            evidence.written.add(path)


__all__ = ["RUN_EVIDENCE", "RunEvidence", "RunEvidenceScope", "run_evidence"]
