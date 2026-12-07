"""Property tests for remote compute records and the compute boundary.

| bug class | property | fixes |
|---|---|---|
| a job row, key or live slot answered for another session | `test_a_compute_job_is_reachable_only_by_its_owner` | e49edb6db, ed10ebe35, e38dd2390 |
| a later status write spoke over the one that decided a job | `test_a_terminal_compute_job_is_written_once_evidence_and_all` | b6809f4aa, 87fb04d7a, 3e2614cd9 |
| the provider helper inherited names it should not, or lost ones it needs | `test_the_provider_helper_sees_only_allowlisted_names` | 1461d3b16, fb15a7153, 0d4fcc8bb |
| a direct-transfer path or staged name landed outside where it was aimed | `test_a_transfer_path_stays_where_it_was_aimed` | 094840bd8 |
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from openai4s.compute import manager as compute_manager
from openai4s.compute import states
from openai4s.store import Store

_OWNERS = (None, "/work/a", "/work/b")
_KEYS = (None, "k1", "k2")


def _tick_clock(store: Store, steps: list[int]):
    """Replace the job clock with one that advances by the drawn steps (0 = tie)."""

    now = [1_000]
    remaining = list(steps)

    def clock() -> int:
        now[0] += remaining.pop(0) if remaining else 1
        return now[0]

    store._compute_jobs._clock_ms = clock


@given(
    made=st.lists(
        st.tuples(
            st.sampled_from(_OWNERS),
            st.sampled_from(_KEYS),
            st.sampled_from(("queued", "staging", "cancelled", "failed")),
        ),
        max_size=8,
    ),
    steps=st.lists(st.integers(0, 2), max_size=40),
    page=st.integers(1, 3),
)
def test_a_compute_job_is_reachable_only_by_its_owner(made, steps, page):
    """Every read scoped to an owner -- history, live slots, an idempotency
    key, one job, a keyset page and its live total -- names exactly that
    owner's rows; a key is unique per owner, the CLI's NULL owner included,
    and a refused duplicate leaves no transaction open.

    Generalises: e49edb6db, ed10ebe35, e38dd2390.
    """

    with tempfile.TemporaryDirectory() as tmp:
        store = Store(Path(tmp) / "openai4s.db")
        _tick_clock(store, steps)
        repo = store._compute_jobs
        rows: dict[str, dict] = {}
        for number, (owner, key, status) in enumerate(made):
            job_id = f"cj{number}"
            clash = key is not None and any(
                row["owner"] == owner and row["key"] == key for row in rows.values()
            )
            if clash:
                with pytest.raises(Exception, match="UNIQUE"):
                    store.create_compute_job(
                        job_id=job_id,
                        provider="ssh:h",
                        idempotency_key=key,
                        owner_key=owner,
                    )
                assert not store._conn.in_transaction
                continue
            store.create_compute_job(
                job_id=job_id, provider="ssh:h", idempotency_key=key, owner_key=owner
            )
            if status != "queued":
                store.update_compute_job(job_id, status=status)
            rows[job_id] = {"owner": owner, "key": key, "status": status}

        for owner in _OWNERS:
            mine = {jid for jid, row in rows.items() if row["owner"] == owner}
            live = {jid for jid in mine if states.is_live(rows[jid]["status"])}
            assert {job["job_id"] for job in repo.for_owner(owner)} == mine
            assert {job["job_id"] for job in repo.live(owner, scoped=True)} == live
            for key in _KEYS[1:]:
                holder = [jid for jid in mine if rows[jid]["key"] == key]
                found = repo.by_idempotency_key(key, owner)
                assert (found and found["job_id"]) == (holder[0] if holder else None)
            for job_id in rows:
                found = repo.get_for_owner(owner, job_id)
                assert (found is not None) is (job_id in mine)
            seen: list[str] = []
            after = None
            while True:
                tasks, total_live, more = repo.page_for_owner(
                    owner, limit=page, state="all", after=after
                )
                assert total_live == len(live)
                seen.extend(task["job_id"] for task in tasks)
                if not more:
                    break
                after = (tasks[-1]["created_at"], tasks[-1]["job_id"])
            assert sorted(seen) == sorted(mine) and len(seen) == len(set(seen))
        store.close()


_LIVE_RANK = {"queued": 0, "staging": 1, "submitted": 2, "running": 3}
_REQUESTS = (*states.ALL_STATES, "done", "Succeeded", "")


def _allowed(current: str, requested: str) -> bool:
    """The vocabulary's rules, stated from the proposal rather than the table."""

    if requested not in states.ALL_STATES or current in states.TERMINAL_STATES:
        return False
    if requested == current:
        return True
    if requested in states.TERMINAL_STATES:
        # A queued job was never staged, so it cannot have run to an end.
        return current != "queued" or requested in ("failed", "cancelled")
    if requested == "unknown":
        return True
    if requested == "queued":
        return False
    if current == "unknown":
        return requested == "running"
    if current == "queued":
        return requested == "staging"
    return _LIVE_RANK[requested] > _LIVE_RANK[current]


@given(
    writes=st.lists(
        st.tuples(st.sampled_from(_REQUESTS), st.integers(0, 3)), max_size=10
    ),
    start=st.sampled_from(("queued", "staging", "running", "unknown")),
)
def test_a_terminal_compute_job_is_written_once_evidence_and_all(writes, start):
    """A status write lands exactly when the vocabulary allows it; a refused
    one changes nothing, and once a job is terminal no later write -- the same
    status included -- touches its status, manifest, reason or end time.

    Generalises: b6809f4aa, 87fb04d7a, 3e2614cd9.
    """

    with tempfile.TemporaryDirectory() as tmp:
        store = Store(Path(tmp) / "openai4s.db")
        store.create_compute_job(job_id="cj", provider="ssh:h", status=start)
        current = start
        for requested, evidence in writes:
            before = store.get_compute_job("cj")
            fields = {
                "status": requested,
                "artifact_manifest": [{"path": f"out{evidence}", "size": evidence}],
                "termination_reason": f"reason-{evidence}",
                "terminal_at": 5_000 + evidence,
            }
            if _allowed(current, requested):
                after = store.update_compute_job("cj", **fields)
                assert after is not None and after["status"] == requested
                assert after["termination_reason"] == f"reason-{evidence}"
                current = requested
            else:
                with pytest.raises(states.IllegalTransition):
                    store.update_compute_job("cj", **fields)
                after = store.get_compute_job("cj")
                assert after == before
            live = {job["job_id"] for job in store._compute_jobs.live()}
            assert ("cj" in live) is states.is_live(current)
        store.close()


#: Names a fix said the helper needs: each carries a location, a switch or a
#: URL, never a credential.
_REQUIRED = (
    "PATH",
    "HOME",
    "TZ",
    "HTTPS_PROXY",
    "https_proxy",
    "SSL_CERT_FILE",
    "DOCKER_HOST",
    "DOCKER_CONFIG",
    "DOCKER_CONTENT_TRUST",
    "DOCKER_CONTENT_TRUST_SERVER",
    "CONTAINER_HOST",
    "XAUTHORITY",
    "XDG_RUNTIME_DIR",
    "DBUS_SESSION_BUS_ADDRESS",
    "GNUPGHOME",
)
#: Names that must never reach a process with the network.
_FORBIDDEN = (
    "OPENAI_API_KEY",
    "ANTHROPIC_API_KEY",
    "AWS_SECRET_ACCESS_KEY",
    "NGC_API_KEY",
    "HF_TOKEN",
    "PGPASSWORD",
    "DATABASE_URL",
    "LD_PRELOAD",
    "DYLD_INSERT_LIBRARIES",
    "PYTHONPATH",
    "BASH_ENV",
    "DOCKER_CONTENT_TRUST_ROOT_PASSPHRASE",
    "DOCKER_CONTENT_TRUST_REPOSITORY_PASSPHRASE",
    "OPENAI4S_DATA_DIR",
    "GITHUB_TOKEN",
)
_ENV_NAMES = st.sampled_from(
    sorted({*compute_manager._HELPER_ENV_ALLOWLIST, *_REQUIRED, *_FORBIDDEN})
) | st.from_regex(r"[A-Za-z_][A-Za-z0-9_]{0,12}", fullmatch=True)


@given(
    environ=st.dictionaries(_ENV_NAMES, st.text(max_size=4), max_size=24),
    declared=st.lists(st.sampled_from(_REQUIRED), max_size=2),
)
@example(environ={name: "v" for name in (*_REQUIRED, *_FORBIDDEN)}, declared=[])
def test_the_provider_helper_sees_only_allowlisted_names(environ, declared):
    """The helper's environment is a sub-mapping of the daemon's, by exact
    allowlisted name: a credential, a loader or interpreter hook, a provider's
    declared secret and every other name stays behind, while each required
    location, switch or URL arrives unchanged.

    Generalises: 1461d3b16, fb15a7153, 0d4fcc8bb.
    """

    out = compute_manager._helper_exec_env(dict(environ), declared)
    assert set(out) <= compute_manager._HELPER_ENV_ALLOWLIST
    assert all(environ[name] == value for name, value in out.items())
    for name in _FORBIDDEN:
        assert name not in out
    for name in declared:
        assert name not in out
    for name in _REQUIRED:
        if name in environ and name not in declared:
            assert out.get(name) == environ[name]


_SEGMENTS = ("in", "out", "loop", "..", ".", "new", "work-evil", "", "a b")


@given(
    parts=st.lists(st.sampled_from(_SEGMENTS), min_size=1, max_size=4),
    absolute=st.booleans(),
    name=st.text(alphabet=st.sampled_from("ab./\\-\x00 "), min_size=0, max_size=6),
)
def test_a_transfer_path_stays_where_it_was_aimed(parts, absolute, name):
    """A direct-transfer local path resolves inside the workspace (links
    followed) or is refused, a remote path never walks up with `..`, and a
    staged input name is a bare file name or is refused.

    Generalises: 094840bd8.
    """

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        work = root / "work"
        (work / "in").mkdir(parents=True)
        (root / "work-evil").mkdir()
        (root / "outside").mkdir()
        (work / "out").symlink_to(root / "outside")
        (work / "loop").symlink_to(work / "in")
        text = "/".join(parts)
        if absolute:
            text = str(root / text)
        owner = SimpleNamespace(_workspace=str(work))
        try:
            resolved = compute_manager.ComputeManager._safe_local_path(
                owner, text, label="local path"
            )
        except compute_manager.ComputeError:
            target = (work / text).resolve() if text.strip() else work
            assert text.strip() == "" or not target.is_relative_to(work)
        else:
            assert resolved == work or resolved.is_relative_to(work)
            assert os.path.realpath(resolved) == str(resolved)

        try:
            remote = compute_manager._safe_remote_path(text, label="remote path")
        except compute_manager.ComputeError:
            pass
        else:
            assert ".." not in Path(remote).parts

        try:
            staged = compute_manager._safe_stage_name(name, label="input name")
        except compute_manager.ComputeError:
            pass
        else:
            assert staged not in (".", "..") and "\x00" not in staged
            assert "/" not in staged and not os.path.isabs(staged)
            assert (work / staged).parent == work
