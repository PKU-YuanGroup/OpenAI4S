"""Property tests for what a shared diagnostics bundle keeps, by bug class.

Each property states a rule a past fix established and searches it over
generated inputs; the fixes it generalises are named in its docstring. The
values come from the modules that accept them (the vocabulary each knob is
validated against), and the bundle is the real projection
(``diagnostics.archive_safe`` over ``passive_security_posture``).

| bug class | property | fixes |
|-----------|----------|-------|
| an egress mode the daemon accepts and runs in is dropped from a shared bundle | `test_every_egress_mode_the_daemon_accepts_reaches_a_shared_bundle` | 76d994618 |
| another posture knob's accepted value is dropped from a shared bundle | `test_every_other_posture_the_daemon_accepts_reaches_a_shared_bundle` (strict xfail, open) | 76d994618 |
"""

from __future__ import annotations

import os

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from openai4s import diagnostics, egress
from openai4s.config import Config
from openai4s.security import sandbox, secret_broker

#: Each knob, and the values the module that reads it accepts.
_KNOBS = {
    ("egress", "OPENAI4S_EGRESS"): tuple(egress.EGRESS_MODES),
    ("kernel_sandbox", "OPENAI4S_KERNEL_SANDBOX"): tuple(sorted(sandbox._VALID_MODES)),
    ("compute_confinement", "OPENAI4S_COMPUTE_CONFINEMENT"): tuple(
        sorted(sandbox._VALID_MODES)
    ),
    ("secret_store_mode", "OPENAI4S_SECRET_STORE"): tuple(
        sorted(secret_broker._VALID_MODES)
    ),
}
_VARIABLES = [variable for _name, variable in _KNOBS]


@pytest.fixture(scope="module")
def cfg(tmp_path_factory):
    base = tmp_path_factory.mktemp("diagnostics")
    (base / "skills").mkdir()
    return Config(data_dir=base / "data", skills_dir=base / "skills")


def _shared_posture(cfg, variable: str, value: str) -> tuple[dict, str]:
    """The bundle's security section with ``variable`` set to ``value``."""

    saved = {key: os.environ.get(key) for key in _VARIABLES}
    try:
        for key in _VARIABLES:
            os.environ.pop(key, None)
        os.environ[variable] = value
        report = {"security": diagnostics.passive_security_posture(cfg)}
        resolved = egress.egress_mode()
    finally:
        for key, old in saved.items():
            if old is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = old
    return diagnostics.archive_safe(report).get("security", {}), resolved


@given(mode=st.sampled_from(egress.EGRESS_MODES))
@example(mode="ask")
def test_every_egress_mode_the_daemon_accepts_reaches_a_shared_bundle(cfg, mode):
    """Every mode application egress is accepted with appears in a shared
    diagnostics bundle as it is set, and the mode it resolves to as resolved.

    Generalises: 76d994618.
    """
    shared, resolved = _shared_posture(cfg, "OPENAI4S_EGRESS", mode)

    assert shared.get("egress") == mode, (mode, shared.get("egress"))
    kept = shared.get("resolved", {}).get("egress", {}).get("mode")
    assert kept == resolved, ("resolved egress", resolved, kept)


@pytest.mark.xfail(
    strict=True,
    reason=(
        "open: OPENAI4S_SECRET_STORE=env is accepted by the secret broker and "
        "dropped from a shared bundle: `env` is not in diagnostics._POSTURE_MODES"
    ),
)
@given(
    knob=st.sampled_from(sorted(k for k in _KNOBS if k[0] != "egress")),
    data=st.data(),
)
@example(knob=("secret_store_mode", "OPENAI4S_SECRET_STORE"), data=None)
def test_every_other_posture_the_daemon_accepts_reaches_a_shared_bundle(
    cfg, knob, data
):
    """Every value the kernel sandbox, compute confinement and secret store
    knobs are accepted with appears in a shared diagnostics bundle as set.

    Generalises: 76d994618.
    """
    name, variable = knob
    value = "env" if data is None else data.draw(st.sampled_from(_KNOBS[knob]))
    shared, _resolved = _shared_posture(cfg, variable, value)

    assert shared.get(name) == value, (name, value, shared.get(name))
