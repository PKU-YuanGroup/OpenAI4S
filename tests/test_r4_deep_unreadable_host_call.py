"""R4-DEEP-1: a host call the daemon cannot decode does not wedge the kernel.

A Cell hands ``host.*`` a value; the worker encodes the frame and the
manager's one reader decodes it. ``json.loads`` raises ``RecursionError``
(not ``ValueError``) on a frame nested past the daemon interpreter's limit:
about 1,000 levels on Python 3.10 and 3.11, about 10,000 on 3.12 and 3.13.
The worker's encoder may follow deeper than that: a kernel on another
interpreter than the daemon (the bundled ``python`` env pins 3.11, ``struct``
pins 3.13), or a Cell that raised ``sys.setrecursionlimit`` on 3.10 / 3.11, a
common idiom for recursive tree code.

The manager's read then raised out of ``Kernel.execute`` while the worker sat
inside the host-call transaction waiting for an answer that never came. The
Cell was recorded as a kernel failure, and the NEXT Cell hung until the cell
timeout (900 s by default): its request went to a worker still waiting for
that answer.

Reproduced first with a real 3.11 kernel under a 3.13 daemon, no shim: a Cell
raised its recursion limit and passed a 20,000-level tree to
``host.submit_output``; the first ``execute`` raised RecursionError and the
next Cell was still running 15 s later.

Now the manager answers such a call with an error the Cell raises, and the
kernel stays usable.
"""

from __future__ import annotations

import sys
import threading
import time

import pytest

from openai4s.kernel import Kernel

# Past the decoder of every interpreter CI runs (measured on 3.10 to 3.14).
DECODABLE_BY_NO_ONE = 1_000_000

CALLS: list[str] = []


def _dispatcher(method, args):
    CALLS.append(method)
    return "pong"


# The worker's encoder replaced by one that writes the frame as text, as an
# interpreter whose encoder follows deeper than the daemon's decoder does.
# Only the bytes on the wire are emulated; the worker's transaction, the
# manager and its reader are the real ones.
_FOREIGN_ENCODER_CELL = r"""
import json as _real_json, sys as _sys
_worker = next(
    m for m in list(_sys.modules.values())
    if getattr(m, "host_call", None) is not None
    and hasattr(m, "_HOST_CALL_WIRE_CAP")
)
class _DeeperEncoder:
    JSONDecodeError = _real_json.JSONDecodeError
    loads = staticmethod(_real_json.loads)
    @staticmethod
    def dumps(obj, **kw):
        if isinstance(obj, dict) and obj.get("type") == "host_call":
            head = _real_json.dumps({k: v for k, v in obj.items() if k != "args"}, **kw)
            return head[:-1] + ', "args": [' + "[" * DEPTH + "]" * DEPTH + "]}"
        return _real_json.dumps(obj, **kw)
_worker.json = _DeeperEncoder
try:
    _worker.host_call("ping", [])
except RuntimeError as exc:
    print("REFUSED", exc)
finally:
    _worker.json = _real_json
"""


def _next_cell_runs(
    kernel: Kernel, timeout: float = 30.0, code: str = "print('next cell ran')"
) -> dict:
    """Run a plain Cell; fail (not hang) when the kernel is wedged."""

    out: dict = {}

    def run() -> None:
        try:
            out["result"] = kernel.execute(code)
        except BaseException as exc:  # noqa: BLE001 - reported below
            out["error"] = exc

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join(timeout)
    assert not thread.is_alive(), "the next Cell hung: the kernel is wedged"
    assert "error" not in out, out
    return out["result"]


def test_a_host_call_too_deep_to_decode_is_answered_and_the_kernel_goes_on():
    CALLS.clear()
    code = _FOREIGN_ENCODER_CELL.replace("DEPTH", str(DECODABLE_BY_NO_ONE))
    with Kernel(dispatcher=_dispatcher) as kernel:
        result = kernel.execute(code)
        assert result["error"] is None, result["error"]
        assert "REFUSED host.ping error:" in result["stdout"]
        assert "nest too deep" in result["stdout"]
        # Never dispatched: nothing could read its arguments.
        assert "ping" not in CALLS
        assert _next_cell_runs(kernel)["stdout"] == "next cell ran\n"


def test_a_call_too_deep_to_decode_that_a_thread_began_between_cells(tmp_path):
    """The worker marks such a call. The host has to know it by its first keys all
    the same: unanswered, it keeps every later call of the kernel waiting."""

    encoder, _ = _FOREIGN_ENCODER_CELL.replace("DEPTH", str(DECODABLE_BY_NO_ONE)).split(
        "_worker.json = _DeeperEncoder\n"
    )
    later = (
        "import os, threading, time\n"
        "def _later():\n"
        "    while not os.path.exists('go'):\n"
        "        time.sleep(0.01)\n"
        "    _worker.json = _DeeperEncoder\n"
        "    open('calling', 'w').close()\n"
        "    try:\n"
        "        _worker.host_call('ping', [])\n"
        "    except RuntimeError as exc:\n"
        "        answers.append(str(exc))\n"
        "    finally:\n"
        "        _worker.json = _real_json\n"
        "answers = []\n"
        "_thread = threading.Thread(target=_later, daemon=True)\n"
        "_thread.start()\n"
    )
    CALLS.clear()
    with Kernel(dispatcher=_dispatcher, cwd=str(tmp_path)) as kernel:
        assert kernel.execute(encoder + later)["error"] is None
        (tmp_path / "go").touch()
        deadline = time.monotonic() + 20
        while not (tmp_path / "calling").exists():
            assert time.monotonic() < deadline, "the thread never got to its call"
            time.sleep(0.01)
        time.sleep(0.2)
        cell = _next_cell_runs(
            kernel,
            code="_thread.join(20)\n_worker.host_call('ping', [])\nprint(answers)",
        )
        assert cell["error"] is None and "nest too deep" in cell["stdout"]
        assert CALLS.count("ping") == 1  # The Cell's own.


@pytest.mark.skipif(
    sys.version_info >= (3, 12),
    reason="from 3.12 json's C recursion limit ignores sys.setrecursionlimit, "
    "so the worker's own encoder refuses the value before anything is sent",
)
def test_a_cell_that_raised_its_recursion_limit_does_not_wedge_the_kernel():
    """No emulation: the worker and the daemon run this one interpreter."""

    cell = (
        "import sys\n"
        "sys.setrecursionlimit(100000)\n"
        "tree = node = []\n"
        "for _ in range(5000):\n"
        "    node.append([])\n"
        "    node = node[0]\n"
        "try:\n"
        "    host.submit_output({'tree': tree}, ['Built a tree'])\n"
        "except RuntimeError as exc:\n"
        "    print('REFUSED', exc)\n"
    )
    with Kernel(dispatcher=_dispatcher) as kernel:
        result = kernel.execute(cell)
        assert result["error"] is None, result["error"]
        assert "nest too deep" in result["stdout"]
        assert _next_cell_runs(kernel)["stdout"] == "next cell ran\n"


def test_the_id_is_read_from_the_head_the_worker_writes():
    import json

    from openai4s.kernel.protocol import unreadable_host_call

    head = json.dumps(
        {"type": "host_call", "id": 'hc-1-"2', "method": "ping"},
        ensure_ascii=False,
    )
    line = head[:-1] + ', "args": [' + "[" * 50 + "]" * 50 + "]}"
    assert unreadable_host_call(line) == 'hc-1-"2'
    # Any other frame, or a head in another order, is not answered.
    assert unreadable_host_call('{"type": "response", "id": "c1", "x": [[]]}') is None
    assert unreadable_host_call('{"id": "hc-1", "type": "host_call"}') is None
    assert unreadable_host_call('{"type": "host_call", "id": 7}') is None
