"""Property tests for what telemetry may put on the wire, one per bug class.

Each property states a rule a past fix established and searches it over
generated inputs; the fixes it generalises are named in its docstring. The
consent row is a real Store setting, the payloads come from ``wire.seal``,
and ``sender.send`` runs every refusal it runs in production against a
transport that records instead of opening a socket.

| bug class | property | fixes |
|-----------|----------|-------|
| a payload sealed under one consent goes out under another, or under none | `test_a_payload_goes_out_only_under_the_identity_it_was_sealed_under` | de747e790 |
"""

from __future__ import annotations

import os

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from openai4s.config import Config
from openai4s.store import get_store
from openai4s.telemetry import consent, sender, wire

_STEP = st.one_of(
    st.just(("grant",)),
    st.just(("revoke",)),
    st.just(("seal",)),
    st.tuples(st.just("send"), st.integers(0, 3)),
)
_RECORD = {"event": "session_start"}


@pytest.fixture(scope="module")
def cfg(tmp_path_factory):
    base = tmp_path_factory.mktemp("telemetry")
    (base / "skills").mkdir()
    return Config(data_dir=base / "data", skills_dir=base / "skills")


@given(steps=st.lists(_STEP, min_size=1, max_size=10))
@example(
    steps=[("grant",), ("seal",), ("revoke",), ("grant",), ("send", 0)],
)
@example(steps=[("grant",), ("seal",), ("revoke",), ("send", 0)])
def test_a_payload_goes_out_only_under_the_identity_it_was_sealed_under(cfg, steps):
    """Whatever order grants, revokes, seals and sends come in, a sealed
    payload reaches the transport only while consent is recorded and carries
    the very install id it was sealed under; one sealed under the current
    consent goes out.

    Generalises: de747e790.
    """
    store = get_store(cfg.db_path)
    saved = {
        key: os.environ.pop(key, None) for key in (consent.ENV_VAR, sender.ENDPOINT_VAR)
    }
    sent: list[bytes] = []

    def transport(request) -> int:
        sent.append(request.data)
        return 200

    try:
        consent.revoke(store)
        sealed: list[wire.SealedPayload] = []
        for step in steps:
            current = consent.read(store)
            if step[0] == "grant":
                consent.grant(store)
            elif step[0] == "revoke":
                consent.revoke(store)
            elif step[0] == "seal":
                if current is not None:
                    payload = wire.seal(current.install_id, [dict(_RECORD)])
                    assert payload is not None
                    sealed.append(payload)
            elif sealed:
                payload = sealed[step[1] % len(sealed)]
                before = len(sent)
                went = sender.send(store, payload, transport=transport)
                allowed = (
                    current is not None and payload.install_id == current.install_id
                )
                assert went == allowed, (went, allowed)
                assert len(sent) - before == int(allowed)
                if allowed:
                    assert payload.install_id.encode() in sent[-1]
    finally:
        consent.revoke(store)
        for key, value in saved.items():
            if value is not None:
                os.environ[key] = value
