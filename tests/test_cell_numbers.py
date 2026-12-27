"""A Cell stays in the Notebook when another one starts or ends at the same moment.

The Cells of a session share one count. A Cell that a person or the agent runs gets
its number when it starts. A job of ``host.exec_background`` becomes a Cell when it
ends, on a thread of its own, which can be at any moment of another Cell. Both used
to take their number first and to write it down some milliseconds later. If the
other one came in between, the execution log refused one of the two:

* The Cell that had been started ran to its end and then answered ``internal error``.
  The Notebook went from Cell 1 to Cell 3. If it was the agent's Cell, the whole turn
  failed.
* The other way round it was the background Cell that was missing. Only the daemon's
  log said so.

The Store now gives a Cell its number in the step that writes it down. The first
tests let the other Cell in between the two old steps. The next ones let it in at
every moment at which the first one does not have the database, because that is when
another thread can.
"""

from __future__ import annotations

import contextlib
import json
import threading
from types import SimpleNamespace

import pytest

from openai4s import store as store_mod
from openai4s.config import Config, LLMConfig
from openai4s.server import gateway as gateway_mod
from openai4s.server.cell_run import CellRequest

#: How long one Cell waits for the other before the test calls it stuck. Two that do
#: not wait for each other need milliseconds.
STUCK_AFTER_S = 20.0

PROJECT = "proj_cells"


class _Hub:
    def __init__(self):
        self.events: list[dict] = []

    def emitter(self, root_frame_id):
        return self.events.append

    def broadcast(self, root_frame_id, event):
        pass

    def has_subscriber(self, root_frame_id):
        return False

    def drop_frame(self, root_frame_id):
        pass


class _Kernel:
    """A worker that runs nothing. It keeps the number that a traceback would show."""

    def __init__(self, labels: dict[str, str | None]):
        self.labels, self.live = labels, True

    def is_alive(self):
        return self.live

    def execute(
        self, code, origin="agent", on_chunk=None, *, cell_id=None, cell_label=None
    ):
        if cell_id is not None:  # else it is the daemon's own code, not a Cell
            self.labels[cell_id] = cell_label
        return {"id": cell_id, "stdout": "", "stderr": "", "error": None, "usage": {}}

    def interrupt(self):
        pass

    def shutdown(self):
        self.live = False


class _DatabaseLock:
    """The Store's own lock, which also calls ``free`` when a thread is without it.

    That is right before a thread takes the lock and right after it gave it back. In
    between no other thread can read or write a number.
    """

    def __init__(self):
        self._lock = threading.RLock()
        self._mine = threading.local()
        self.free = lambda: None

    def acquire(self, blocking=True, timeout=-1):
        depth = getattr(self._mine, "depth", 0)
        if not depth:
            self.free()
        taken = self._lock.acquire(blocking, timeout)
        if taken:
            self._mine.depth = depth + 1
        return taken

    def release(self):
        self._lock.release()
        self._mine.depth -= 1
        if not self._mine.depth:
            self.free()

    def __enter__(self):
        return self.acquire()

    def __exit__(self, *exc_info):
        self.release()


def _on_a_thread(work) -> None:
    """Do ``work`` on another thread and wait for it, but not for good."""

    failed: list[BaseException] = []

    def run():
        try:
            work()
        except BaseException as error:  # noqa: BLE001 - raised again below
            failed.append(error)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join(STUCK_AFTER_S)
    assert not thread.is_alive(), "it waits for something that the other Cell holds"
    if failed:
        raise failed[0]


class _Session:
    """One session, and the ways in which it gets its Cells."""

    def __init__(self, runner, lock, labels):
        self.runner, self.lock, self.labels = runner, lock, labels
        self.frame_id = runner.create_session(PROJECT)
        self.state = runner._state(self.frame_id, PROJECT)
        # Building the real prompt takes half a second, and no Cell here needs it.
        self.state.messages = [{"role": "system", "content": "a prompt"}]
        self.jobs: list[str] = []

    def run(self, code: str = "1") -> dict:
        """A Cell that a person runs in the Notebook, from its start to its end."""

        cell = self.runner.run_repl(self.frame_id, PROJECT, code)["cell"]
        assert cell["status"] == "ok"
        return cell

    def job(self, code: str = "2", origin: str = "agent"):
        """A background job that has done its work. Call the answer to end it."""

        self.runner._ensure_runtime(self.state)
        exec_id = f"exec-{len(self.jobs) + 1}"
        self.jobs.append(exec_id)
        # What `BackgroundExecutor` holds from the job's start until its end.
        lease = self.state.dispatcher.background_execution_lease()
        lease.__enter__()
        lease.bind_background_exec(exec_id)
        lease.record_background_outcome(
            {"code": code, "stdout": "two", "origin": origin, "status": "done"}
        )
        return lambda: lease.__exit__(None, None, None)

    @contextlib.contextmanager
    def coming_in(self, other, *, at: int):
        """Let ``other`` in at one moment of the calling thread, counted from 0.

        ``other`` is over before the calling thread goes on. The answer is a list, and
        it is empty when the calling thread was done before that moment came.
        """

        me, came, failed = threading.get_ident(), [], []
        moments = iter(range(at + 1))

        def free():
            if came or threading.get_ident() != me or next(moments) < at:
                return
            came.append(at)
            try:
                _on_a_thread(other)
            except BaseException as error:  # noqa: BLE001 - the Cell may swallow it
                failed.append(error)

        self.lock.free = free
        try:
            yield came
        finally:
            self.lock.free = lambda: None
            if failed:
                raise AssertionError(f"at moment {at}: {failed[0]!r}") from failed[0]

    def check(self, cells: int) -> dict[str, int]:
        """All the Cells are on record, and everybody was told the same numbers."""

        rows = self.runner.store.list_cells(self.frame_id)
        number = {row["producing_cell_id"]: row["state_revision"] for row in rows}
        assert set(self.jobs) <= set(number), "a background Cell is missing"
        assert len(rows) == cells, "a Cell is missing"
        assert list(number.values()) == list(range(1, cells + 1))
        assert [row["cell_index"] for row in rows] == list(number.values())
        assert self.labels == {
            cell: str(number[cell]) for cell in number if cell not in self.jobs
        }
        told = [
            (event["producing_cell_id"], event["cell_index"], event["state_revision"])
            for event in self.runner.hub.events
            if event["type"] in ("notebook_cell_start", "notebook_cell_finished")
        ]
        assert {cell for cell, _, _ in told} == set(number)
        assert told == [(cell, number[cell], number[cell]) for cell, _, _ in told]
        assert self.runner.kernel_status(self.frame_id)["cell_count"] == cells
        return number


@pytest.fixture
def session(tmp_path, monkeypatch):
    lock, labels = _DatabaseLock(), {}
    cfg = Config(
        data_dir=tmp_path / "data",
        llm=LLMConfig(provider="deepseek", api_key="test-key"),
    )
    with monkeypatch.context() as patch:
        patch.setattr(store_mod, "threading", SimpleNamespace(RLock=lambda: lock))
        runner = gateway_mod.SessionRunner(cfg, _Hub(), start_idle_sweeper=False)
    assert runner.store._lock is lock
    monkeypatch.setattr(
        gateway_mod, "Kernel", lambda dispatcher, **options: _Kernel(labels)
    )
    monkeypatch.setattr(runner, "_run_bootstrap", lambda *_, **__: {"status": "active"})
    runner.store.create_project(name="Cells", project_id=PROJECT)
    yield _Session(runner, lock, labels)
    runner.close()


# --- between the two old steps


def _a_person(session, monkeypatch):
    session.run()


def _a_person_in_r(session, monkeypatch):
    session.state.kernels.ensure("r", None, lambda: _Kernel(session.labels))
    session.runner.run_repl(session.frame_id, PROJECT, "1", language="r")


def _the_agent(session, monkeypatch):
    done = {"summary": "It is 1.", "completion_bullets": ["Ran one Cell"]}
    call = {
        "id": "call-1",
        "wire_id": "call-1",
        "name": "finalize_response",
        "ordinal": 0,
        "raw_arguments": json.dumps(done),
        "arguments": done,
        "parse_error": None,
        "provider_meta": {},
    }
    replies = [{"content": "```python\n1\n```"}, {"content": "", "tool_calls": [call]}]
    monkeypatch.setattr(gateway_mod, "chat", lambda *_, **__: replies.pop(0))
    monkeypatch.setattr(session.runner, "_spawn_title_summary", lambda *_, **__: None)
    turn = session.runner.run_message(session.frame_id, PROJECT, "How much is it?")
    assert turn["status"] == "completed", turn


@pytest.mark.parametrize("starts", [_a_person, _a_person_in_r, _the_agent])
def test_a_background_cell_ends_while_another_one_starts(session, monkeypatch, starts):
    session.run()
    end = session.job()
    new_id = session.runner.cells.id_factory

    def id_factory():
        # The Cell has counted itself, and nothing of it is on record yet.
        _on_a_thread(end)
        return new_id()

    monkeypatch.setattr(session.runner.cells, "id_factory", id_factory)
    starts(session, monkeypatch)

    session.check(cells=3)


def test_another_cell_runs_while_a_background_cell_is_written(session, monkeypatch):
    session.run()
    end = session.job()
    store = session.runner.store
    log_cell = store.log_cell

    def write(**cell):
        if cell["result"]["id"] in session.jobs:
            _on_a_thread(session.run)
        return log_cell(**cell)

    monkeypatch.setattr(store, "log_cell", write)
    end()

    session.check(cells=3)


def test_a_traceback_names_its_own_cell(session, monkeypatch):
    end = session.job()

    def start_kernel(dispatcher, **options):
        # The Cell has its number and waits for the worker it will run on.
        _on_a_thread(end)
        return _Kernel(session.labels)

    monkeypatch.setattr(gateway_mod, "Kernel", start_kernel)
    cell = session.run()

    assert cell["cell_index"] == 1
    assert list(session.labels.values()) == ["1"]
    session.check(cells=2)


def test_the_first_cell_of_an_opened_session_keeps_its_label(session, monkeypatch):
    """Its prompt is built after it got its number, and a job can end meanwhile."""

    session.state.messages = []
    end = session.job()
    read = gateway_mod.restore_action_history

    def restore(*args, **kwargs):
        history = read(*args, **kwargs)
        _on_a_thread(end)
        return history

    monkeypatch.setattr(gateway_mod, "restore_action_history", restore)
    cell = session.run()

    assert cell["cell_index"] == 1
    assert list(session.labels.values()) == ["1"]
    session.check(cells=2)


# --- at every moment


def test_a_background_cell_ends_at_any_moment_of_another_one(session, monkeypatch):
    # The checkpoint after a Cell reads every Cell there is. With it each Cell would
    # have more moments than the one before, and the loop would not end.
    monkeypatch.setattr(
        session.runner, "_capture_cursor_checkpoint_best_effort", lambda *_, **__: None
    )
    session.run()
    cells = []
    for moment in range(1_000):
        end = session.job()
        with session.coming_in(end, at=moment) as came:
            cells.append(session.run()["cell_index"])
        if not came:
            end()
            break

    number = session.check(cells=1 + 2 * (moment + 1))
    # Some moments came before the Cell had its number, and some came after.
    before = [number[job] < cell for job, cell in zip(session.jobs, cells)]
    assert set(before) == {True, False}


@pytest.mark.parametrize("other", ["a cell", "a background cell"])
def test_another_cell_comes_in_at_any_moment_of_a_background_end(session, other):
    session.run()
    for moment in range(10_000):
        comes = session.run if other == "a cell" else session.job()
        end = session.job()
        with session.coming_in(comes, at=moment) as came:
            end()
        if not came:
            comes()
            break

    assert moment >= 2
    session.check(cells=1 + 2 * (moment + 1))


# --- and what waits for what


def test_a_cell_gets_its_number_while_the_locks_of_its_session_are_taken(session):
    """Whoever numbers a Cell has the database, and may not want a second lock.

    Requests that open, stop or delete a session hold one of these locks and then use
    the database. If the step that numbers a Cell asked for one of them, each could
    wait for the other for good. So all of them are taken here, by a thread that goes
    on to use the database, and the step has to finish all the same.
    """

    runner, state = session.runner, session.state
    end = session.job()

    def start():
        state.cell_index += 1
        runner._allocate_cell_attempt(state, CellRequest("1", "user"), "c-1", None)

    locks = (runner._lock, state.turn_lock, state.stop_lock, state.admission_lock)
    with contextlib.ExitStack() as taken:
        for lock in locks:
            assert lock.acquire(timeout=STUCK_AFTER_S)
            taken.callback(lock.release)
        for number, step in enumerate((start, end), start=1):
            _on_a_thread(step)
            assert runner.store.latest_state_revision(session.frame_id) == number


def test_many_cells_start_and_end_at_once(session):
    ends = [[session.job() for _ in range(25)] for _ in range(4)]
    together = threading.Barrier(len(ends) + 1, timeout=STUCK_AFTER_S)

    def end_all(mine):
        together.wait()
        for end in mine:
            end()

    threads = [
        threading.Thread(target=end_all, args=(mine,), daemon=True) for mine in ends
    ]
    for thread in threads:
        thread.start()
    together.wait()
    for _ in range(25):
        session.run()
    for thread in threads:
        thread.join(STUCK_AFTER_S)
        assert not thread.is_alive()

    session.check(cells=125)


# --- the Store


def _attempt(store, frame_id, cell_id, **number):
    group = store.append_action_group(
        root_frame_id=frame_id, turn_id=cell_id, kind="execution"
    )
    return store.allocate_execution_attempt(
        group_id=group["group_id"], producing_cell_id=cell_id, **number
    )["state_revision"]


def _logged(store, frame_id, cell_id, **number):
    store.log_cell(
        frame_id=frame_id,
        root_frame_id=frame_id,
        code="1",
        result={"id": cell_id},
        **number,
    )
    cell = store.cell_detail(cell_id)
    return cell["cell_seq"], cell["cell_index"], cell["state_revision"]


def test_the_next_number_follows_every_number_on_record(session):
    store = session.runner.store
    mine, another = session.frame_id, session.runner.create_session(PROJECT)

    assert _attempt(store, mine, "c-1", next_revision=True) == 1
    assert _logged(store, mine, "c-2", next_revision=True) == (2, 2, 2)
    # A Cell that an attempt has numbered keeps that number, whatever came after it.
    assert _logged(store, mine, "c-1", next_revision=True) == (1, 1, 1)
    # An attempt that never ran, and one without a number.
    assert _attempt(store, mine, "c-9", state_revision=9) == 9
    assert _attempt(store, mine, "c-none") is None
    assert _logged(store, mine, "c-10", next_revision=True) == (10, 10, 10)
    assert _attempt(store, mine, "c-11", next_revision=True) == 11
    # Another session has its own count.
    assert _attempt(store, another, "d-1", next_revision=True) == 1


def test_the_next_number_is_not_for_a_cell_that_brings_one(session):
    store, frame_id = session.runner.store, session.frame_id

    with pytest.raises(ValueError, match="numbers the attempt itself"):
        _attempt(store, frame_id, "c-1", state_revision=1, next_revision=True)
    for number in ("cell_seq", "cell_index", "state_revision"):
        with pytest.raises(ValueError, match="numbers the Cell itself"):
            _logged(store, frame_id, "c-1", next_revision=True, **{number: 1})
    with pytest.raises(ValueError, match="needs a root_frame_id"):
        store.log_cell(frame_id=frame_id, code="1", result={}, next_revision=True)

    assert store.latest_state_revision(frame_id) == 0
