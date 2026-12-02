"""When an automatic review runs, of what, and how many rounds a turn gets.

* H-14: a turn that ran no Cell, called no tool and changed no file is not
  reviewed. A formula answer and a plan-only reply each paid about a minute of
  review while the composer still showed the turn running.
"""

from __future__ import annotations

from typing import Any, Mapping


def turn_did_work(evidence: Any, cells_added: int, artifacts_changed: bool) -> bool:
    """H-14: whether the turn ran a Cell, called a tool or changed a file.

    ``evidence`` is the run's execution ledger (``execution_evidence``); a
    turn without one (an embedder's own loop) is assumed to have worked, so
    only a ledger that says "nothing ran" skips the review.
    """

    if cells_added > 0 or artifacts_changed:
        return True
    if not isinstance(evidence, Mapping):
        return True
    for key in ("cells", "tool_calls"):
        value = evidence.get(key)
        if isinstance(value, int) and not isinstance(value, bool) and value > 0:
            return True
    return False


__all__ = ["turn_did_work"]
