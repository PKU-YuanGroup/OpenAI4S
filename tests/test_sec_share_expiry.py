"""Security regression: an expired share stops serving at its expiry (B4).

``ShareService.acquire`` is the one gate every share request passes. It
checked only ``status == "ready"``, and an expired share is revoked by a
sweeper that runs once a minute, so for up to a minute past ``expires_at``
(and for as long as the sweeper was not running) the share kept serving.
Expiry is now checked at acquire, on the service's injected clock, by the
same rule the sweep uses (``expires_at <= now``).
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from openai4s.server.share_router import ShareRouter
from openai4s.server.share_service import ShareService
from openai4s.store import Store

_NOW_MS = 1_800_000_000_000


class _Clock:
    def __init__(self, ms: int) -> None:
        self.ms = ms

    def __call__(self) -> float:
        return self.ms / 1000


def _ready(store: Store, shares: Path, sid: str, expires_at: int | None) -> None:
    snapshot = f"snap-{sid}"
    snap_dir = shares / sid / "snapshots" / snapshot
    (snap_dir / "artifacts").mkdir(parents=True)
    (snap_dir / "meta.json").write_text("{}")
    (shares / sid / "current.json").write_text(json.dumps({"snapshot_id": snapshot}))
    store.begin_share_publish(
        share_id=sid,
        root_frame_id=f"frame-{sid}",
        title=None,
        pending_snapshot_id=snapshot,
        expires_at=expires_at,
    )
    store.mark_share_ready(
        sid,
        snapshot_id=snapshot,
        bundle_sha256=hashlib.sha256(b"").hexdigest(),
        bundle_size=0,
        projection_id="proj",
        counts={},
    )


@pytest.fixture()
def env(tmp_path):
    store = Store(tmp_path / "openai4s.db")
    clock = _Clock(_NOW_MS)
    service = ShareService(
        store,
        builder=None,  # type: ignore[arg-type]  # never publishes here
        shares_dir=tmp_path / "shares",
        public_url=str,
        active_branch=str,
        clock=clock,
    )
    try:
        yield store, service, clock, tmp_path / "shares"
    finally:
        store.close()


def test_a_share_expired_an_hour_ago_is_not_served(env):
    """The repro, through the router a visitor reaches."""
    store, service, _, shares = env
    _ready(store, shares, "s1", _NOW_MS - 3_600_000)
    assert service.acquire("s1") is None
    router = ShareRouter(service, {"share.html": b"<!doctype html>"})
    response = router.handle({"share_id": "s1", "method": "GET", "path": "/api/meta"})
    assert response["status"] == 404
    assert store.get_share("s1")["status"] == "ready", "no sweep has run"


_OFFSETS = [None, -(10**12), -3_600_000, -1, 0, 1, 3_600_000, 10**12]


def test_acquire_agrees_with_the_sweep_at_every_offset(env):
    """Sweep: expiry at 8 offsets from now (none, far past, an hour, a
    millisecond either side, exactly now, far future): a share is served
    exactly when the sweep would not revoke it."""
    store, service, _, shares = env
    for index, offset in enumerate(_OFFSETS):
        _ready(store, shares, f"s{index}", None if offset is None else _NOW_MS + offset)
    swept = {row["share_id"] for row in store.list_expired_shares(_NOW_MS)}
    served = set()
    for index, offset in enumerate(_OFFSETS):
        sid = f"s{index}"
        got = service.acquire(sid)
        if got is not None:
            served.add(sid)
            service.release(sid, got[0])
        live = offset is None or offset > 0
        assert (got is not None) is live, offset
    assert served.isdisjoint(swept) and len(served) + len(swept) == len(_OFFSETS)


_PROPERTY: dict[str, object] = {}


def _property_env(factory) -> tuple[Store, ShareService, _Clock, Path]:
    """One store for every example: building one per example is seconds."""
    if "env" not in _PROPERTY:
        tmp = factory.mktemp("exp")
        store = Store(tmp / "openai4s.db")
        clock = _Clock(_NOW_MS)
        service = ShareService(
            store,
            builder=None,  # type: ignore[arg-type]
            shares_dir=tmp / "shares",
            public_url=str,
            active_branch=str,
            clock=clock,
        )
        _PROPERTY["env"] = (store, service, clock, tmp / "shares")
        _PROPERTY["next"] = 0
    return _PROPERTY["env"]  # type: ignore[return-value]


@given(
    expires=st.one_of(st.none(), st.integers(min_value=0, max_value=2**53)),
    now=st.integers(min_value=0, max_value=2**53),
)
def test_a_share_is_served_only_before_its_expiry(tmp_path_factory, expires, now):
    """Property: at any clock reading, a share is served exactly when the
    sweep's own query would not list it as expired."""
    store, service, clock, shares = _property_env(tmp_path_factory)
    index = _PROPERTY["next"] = int(_PROPERTY["next"]) + 1  # type: ignore[call-overload]
    sid = f"p{index}"
    _ready(store, shares, sid, expires)
    clock.ms = now
    swept_at = int(clock() * 1000)  # how sweep_expired reads the same clock
    expired = sid in {r["share_id"] for r in store.list_expired_shares(swept_at)}
    got = service.acquire(sid)
    assert (got is None) is expired, (expires, now)
    if got is not None:
        service.release(sid, got[0])
