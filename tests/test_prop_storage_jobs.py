"""Property tests for local jobs: their log, their end state, their registry, their cwd.

| bug class | property | fixes |
|---|---|---|
| a job log dropped output silently or misreported how much | `test_a_job_log_keeps_a_marked_tail_and_counts_every_byte` | 3e30c3e99, 198cc6780 |
| a second writer replaced the terminal state the first one published | `test_a_job_ends_once_and_the_first_end_is_the_one_reported` | fe5e0d3ca, 6c182fa09 |
| pruning forgot a running job or reordered the list | `test_pruning_forgets_only_the_oldest_finished_jobs` | 3e30c3e99 |
| a job working directory escaped the jobs root | `test_a_job_cwd_is_inside_the_root_or_refused_without_side_effects` | b27f3835b, 1e5bf7ba6, f5e9b09fc, 203dff665 |
"""

from __future__ import annotations

import os
import tempfile
import unittest.mock
from pathlib import Path

from hypothesis import given
from hypothesis import strategies as st

from openai4s import jobs as jobs_mod
from openai4s.jobs import Job, JobManager

_PIECES = st.sampled_from(("a", "é", "中", "\U0001f600", "\n"))


@given(
    pieces=st.lists(st.tuples(_PIECES, st.integers(1, 40_000)), max_size=8),
    cuts=st.lists(st.integers(1, 150_000), max_size=12),
    tail=st.integers(0, 3),
)
def test_a_job_log_keeps_a_marked_tail_and_counts_every_byte(pieces, cuts, tail):
    """Whatever the reads, the log keeps a tail of at most the cap, counts every
    byte it saw, says so when it dropped any, and starts its kept text on a
    character of the job's own output.

    Generalises: 3e30c3e99, 198cc6780.
    """

    text = "".join(piece * count for piece, count in pieces) + "end" * tail
    stream = text.encode("utf-8")
    job = Job("bash", "true", "/")
    start = 0
    for size in [*cuts, len(stream)]:
        job.append_bytes(stream[start : start + size])
        start += size
        if start >= len(stream):
            break

    counts = job.to_dict()
    retained = b"".join(job._out)
    assert counts["seen_bytes"] == len(stream)
    assert counts["retained_bytes"] == len(retained) <= jobs_mod._MAX_OUTPUT_BYTES
    assert counts["dropped_bytes"] == len(stream) - len(retained)
    assert stream.endswith(retained)
    shown = job.output()
    if counts["dropped_bytes"] == 0:
        assert shown == text
    else:
        assert shown.startswith(jobs_mod._TRUNCATION_NOTICE)
        kept = shown[len(jobs_mod._TRUNCATION_NOTICE) :]
        assert "�" not in kept
        assert text.endswith(kept)
        assert len(kept.encode("utf-8")) >= len(retained) - 3


_TERMINAL = sorted(jobs_mod.TERMINAL_STATUSES)


@given(
    ops=st.lists(
        st.one_of(
            st.tuples(
                st.just("finish"),
                st.sampled_from(_TERMINAL),
                st.none() | st.integers(-9, 9),
            ),
            st.tuples(st.just("claim"), st.sampled_from(("timeout", "cancelled"))),
            st.tuples(st.just("cancel")),
        ),
        max_size=8,
    ),
    close=st.booleans(),
)
def test_a_job_ends_once_and_the_first_end_is_the_one_reported(ops, close):
    """The first terminal state a job publishes is the one every later finish,
    cancel and close keeps and reports, with its exit code and end time; a stop
    can be claimed once, and only before the job ends.

    Generalises: fe5e0d3ca, 6c182fa09.
    """

    with tempfile.TemporaryDirectory() as tmp:
        manager = JobManager(Path(tmp) / "jobs")
        job = Job("bash", "true", tmp)
        manager._jobs[job.id] = job
        manager._order.append(job.id)
        published: str | None = None
        exit_code: int | None = None
        finished_at: float | None = None
        claimed = False
        for op in ops:
            if op[0] == "finish":
                reported = job.finish(op[1], exit_code=op[2])
                if published is None:
                    published, exit_code = op[1], op[2]
                assert reported == published
            elif op[0] == "claim":
                assert job.claim_stop(op[1]) is (published is None and not claimed)
                claimed = claimed or published is None
            else:
                answer = manager.cancel(job.id)
                if published is None:
                    published = "cancelled"
                assert answer == {"ok": True, "status": published}
            if published is not None:
                finished_at = finished_at or job.finished_at
                assert job.finished_at == finished_at
            assert job.status == (published or "queued")
            assert job.exit_code == exit_code
        if close:
            manager.close()
            assert job.status == (published or "cancelled")
            assert job.exit_code == exit_code
        manager.close()


@given(
    ops=st.lists(
        st.one_of(
            st.tuples(st.just("add"), st.booleans()),
            st.tuples(st.just("end"), st.integers(0, 9)),
        ),
        max_size=16,
    )
)
def test_pruning_forgets_only_the_oldest_finished_jobs(ops):
    """Past the cap the registry forgets the oldest finished job and nothing
    else: a running job is never forgotten and never moves, and the list stays
    newest first.

    Generalises: 3e30c3e99.
    """

    cap = 3
    with (
        unittest.mock.patch.object(jobs_mod, "_MAX_JOBS", cap),
        tempfile.TemporaryDirectory() as tmp,
    ):
        manager = JobManager(Path(tmp) / "jobs")
        order: list[str] = []
        ended: set[str] = set()
        for op in ops:
            if op[0] == "add":
                job = Job("bash", "true", tmp)
                if op[1]:
                    job.finish("done", exit_code=0)
                    ended.add(job.id)
                with manager._lock:
                    manager._jobs[job.id] = job
                    manager._order.append(job.id)
                    manager._prune_locked()
                order.append(job.id)
                while len(order) > cap:
                    oldest = next((jid for jid in order if jid in ended), None)
                    if oldest is None:
                        break
                    order.remove(oldest)
            elif order:
                job_id = order[op[1] % len(order)]
                manager._jobs[job_id].finish("failed", exit_code=1)
                ended.add(job_id)
            assert [row["id"] for row in manager.list()] == order[::-1]
        manager.close()


_CWD_SEGMENTS = ("in", "out", "loop", "..", ".", "new", "root-evil", "")


def _tree(top: Path) -> set[str]:
    found = set()
    for base, dirs, files in os.walk(top):
        for name in dirs + files:
            found.add(os.path.relpath(os.path.join(base, name), top))
    return found


@given(
    parts=st.lists(st.sampled_from(_CWD_SEGMENTS), min_size=1, max_size=4),
    absolute=st.booleans(),
)
def test_a_job_cwd_is_inside_the_root_or_refused_without_side_effects(parts, absolute):
    """A job's working directory resolves inside the jobs root, links followed,
    or the submit is refused and creates nothing anywhere; an accepted one
    creates nothing outside the root.

    Generalises: b27f3835b, 1e5bf7ba6, f5e9b09fc, 203dff665.
    """

    with tempfile.TemporaryDirectory() as tmp:
        top = Path(tmp).resolve()
        root = top / "root"
        (root / "in").mkdir(parents=True)
        (top / "root-evil").mkdir()
        (top / "outside").mkdir()
        (root / "out").symlink_to(top / "outside")
        (root / "loop").symlink_to(root / "in")
        manager = JobManager(root)
        manager.close()  # refuse to spawn: the cwd decision comes first
        cwd = "/".join(parts)
        if absolute:
            cwd = str(top / cwd)
        before = _tree(top)
        answer = manager.submit("true", cwd=cwd)
        after = _tree(top)
        target = Path(os.path.realpath(os.path.join(root, cwd))) if cwd else root
        inside = target == root or target.is_relative_to(root)
        if answer.get("code") == "job_cwd_escape":
            assert not inside
            assert after == before
        else:
            assert answer.get("code") == "job_manager_closed", answer
            assert inside
            assert {
                path for path in after - before if not path.startswith("root")
            } == set()
            assert target.is_dir()
