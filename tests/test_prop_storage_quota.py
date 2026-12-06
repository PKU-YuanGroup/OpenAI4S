"""Property tests for the pre-spend LLM quota gate, one per bug class.

Each property states a rule a past fix established and searches it over
generated inputs; the fixes it generalises are named in its docstring. The
sessions, owners, quotas and ledger rows are real Store rows; the gate is
``reserve_session_llm_spend`` exactly as ``host.llm`` and the delegation
dispatcher call it, and the only stand-in is the monotonic clock the gate
ages its promises by.

| bug class | property | fixes |
|-----------|----------|-------|
| a fan-out outruns the quota: promises held by another worker, another child's dispatcher, or a call still inside its deadline are not seen | `test_the_gate_sees_every_live_promise_of_the_owner_and_no_other` | c110ca4ee, a85cd9cda, 4942733e2 |
"""

from __future__ import annotations

import time
import uuid
from types import SimpleNamespace
from unittest import mock

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from openai4s.storage import governance
from openai4s.storage.governance import (
    KIND_LLM_INPUT_TOKENS,
    QuotaExceeded,
    reserve_session_llm_spend,
)
from openai4s.store import Store

#: The call deadlines a caller hands the gate: ``None`` is a caller that does
#: not know its own (the default ``total_timeout_s`` then applies), and 3600 is
#: the largest ``LLMConfig.total_timeout_s`` validates.
_TTLS = (None, 60, 600, 900, 1800, 3600)
_DEFAULT_CALL_DEADLINE_S = 600.0
_ADVANCES = (1, 119, 600, 899, 901, 1500, 3000, 3700)

_STEP = st.one_of(
    st.tuples(
        st.just("reserve"),
        st.integers(0, 1),  # owner
        st.integers(0, 2),  # frame: the root, or one of two delegated children
        st.integers(1, 130),  # projected input tokens
        st.sampled_from(_TTLS),
    ),
    st.tuples(st.just("release"), st.integers(0, 7)),
    st.tuples(st.just("advance"), st.sampled_from(_ADVANCES)),
    st.tuples(st.just("record"), st.integers(0, 1), st.integers(1, 40)),
)


@pytest.fixture(scope="module")
def store(tmp_path_factory):
    # One store for the module: every example makes its own owners, sessions
    # and quotas under fresh ids, so nothing one example writes is seen by the
    # next.
    opened = Store(tmp_path_factory.mktemp("quota") / "quota.db")
    try:
        yield opened
    finally:
        opened.close()


@given(
    limit=st.integers(30, 120),
    steps=st.lists(_STEP, min_size=1, max_size=12),
)
@example(
    # Two delegated children of one session, each its own dispatcher.
    limit=100,
    steps=[("reserve", 0, 1, 100, 600), ("reserve", 0, 2, 10, 600)],
)
@example(
    # A promise for a call allowed an hour, checked after twenty-five minutes.
    limit=50,
    steps=[("reserve", 0, 0, 60, 3600), ("advance", 1500), ("reserve", 0, 1, 10, 3600)],
)
@example(
    limit=100,
    steps=[("reserve", 0, 0, 100, 600), ("reserve", 0, 0, 10, 600)],
)
def test_the_gate_sees_every_live_promise_of_the_owner_and_no_other(
    store, limit, steps
):
    """Whichever frame of a session asks, the pre-spend gate admits a call
    only while the owner's recorded spend plus every promise the owner still
    holds for a call inside its deadline stays under the quota; and it refuses
    only when recorded spend plus the owner's unreleased promises -- never a
    released one, never another owner's -- reach it.

    Generalises: c110ca4ee, a85cd9cda, 4942733e2.
    """
    clock = [10_000.0]
    owners = []
    for _ in range(2):
        user_id = f"user-{uuid.uuid4().hex}"
        root = store.new_frame(kind="turn", project_id="p")
        children = [
            store.new_frame(parent_id=root, kind="subagent", project_id="p", depth=1)
            for _ in range(2)
        ]
        store.team.set_session_owner(root, user_id, project_id="p")
        store.governance.set_quota(
            scope="user",
            scope_id=user_id,
            kind=KIND_LLM_INPUT_TOKENS,
            limit_amount=limit,
            window="day",
        )
        owners.append(
            SimpleNamespace(user_id=user_id, frames=[root, *children], recorded=0)
        )
    # Every promise ever admitted: owner, amount, the moment its call's
    # deadline passes, the release, and whether it has run.
    promises: list[dict] = []
    fake_time = SimpleNamespace(
        monotonic=lambda: clock[0], strftime=time.strftime, gmtime=time.gmtime
    )
    try:
        with mock.patch.object(governance, "time", fake_time):
            for step in steps:
                if step[0] == "advance":
                    clock[0] += step[1]
                elif step[0] == "record":
                    owner = owners[step[1]]
                    store.governance.record_usage(
                        user_id=owner.user_id,
                        project_id="p",
                        kind=KIND_LLM_INPUT_TOKENS,
                        amount=step[2],
                    )
                    owner.recorded += step[2]
                elif step[0] == "release":
                    if promises:
                        promise = promises[step[1] % len(promises)]
                        promise["release"]()
                        promise["released"] = True
                else:
                    _, index, frame, amount, ttl = step
                    owner = owners[index]
                    held = [
                        p for p in promises if p["owner"] == index and not p["released"]
                    ]
                    running = sum(
                        p["amount"] for p in held if clock[0] < p["call_deadline"]
                    )
                    unreleased = sum(p["amount"] for p in held)
                    try:
                        release = reserve_session_llm_spend(
                            store,
                            owner.frames[frame],
                            projected_input=amount,
                            ttl_s=ttl,
                        )
                    except QuotaExceeded:
                        assert owner.recorded + unreleased >= limit, (
                            "refused with room left",
                            owner.recorded,
                            unreleased,
                            limit,
                        )
                        continue
                    assert owner.recorded + running < limit, (
                        "admitted over the quota",
                        owner.recorded,
                        running,
                        limit,
                    )
                    deadline_s = _DEFAULT_CALL_DEADLINE_S if ttl is None else ttl
                    promises.append(
                        {
                            "owner": index,
                            "amount": amount,
                            "call_deadline": clock[0] + deadline_s,
                            "release": release,
                            "released": False,
                        }
                    )
    finally:
        for promise in promises:
            promise["release"]()
