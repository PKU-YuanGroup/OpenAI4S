"""Property tests for what a shared diagnostics bundle keeps, by bug class.

Each property states a rule a past fix established and searches it over
generated inputs; the fixes it generalises are named in its docstring. The
values come from the modules that accept them (the vocabulary each knob is
validated against), and the bundle is the real projection
(``diagnostics.archive_safe`` over ``passive_security_posture``).

| bug class | property | fixes |
|-----------|----------|-------|
| an egress mode the daemon accepts and runs in is dropped from a shared bundle | `test_every_egress_mode_the_daemon_accepts_reaches_a_shared_bundle` | 76d994618 |
| another posture knob's accepted value is dropped from a shared bundle | `test_every_other_posture_the_daemon_accepts_reaches_a_shared_bundle` (strict xfail, open) | rule of 76d994618 |
| a crash record reaches a bundle with its surface omitted | `test_every_crash_surface_reaches_a_shared_bundle` (strict xfail, open) | rule of c39d846a1 |
"""

from __future__ import annotations

import ast
import os
from pathlib import Path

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


def _recorded_surfaces() -> list[str]:
    """Each surface a crash record is written under, read from the source:
    ``record_diagnostic(..., surface="...")`` and the CLI's own record."""

    root = Path(diagnostics.__file__).parent
    found: set[str] = set()
    for path in sorted(root.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                name = getattr(node.func, "id", getattr(node.func, "attr", ""))
                if name != "record_diagnostic":
                    continue
                for keyword in node.keywords:
                    value = keyword.value
                    if keyword.arg == "surface" and isinstance(value, ast.Constant):
                        found.add(str(value.value))
            elif isinstance(node, ast.Dict) and path.parent.name == "cli":
                for key, value in zip(node.keys, node.values):
                    if (
                        isinstance(key, ast.Constant)
                        and key.value == "surface"
                        and isinstance(value, ast.Constant)
                    ):
                        found.add(str(value.value))
    return sorted(found)


_SURFACES = _recorded_surfaces()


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

    Open on today's code; the rule is 76d994618's, for the other knobs.
    """
    name, variable = knob
    value = "env" if data is None else data.draw(st.sampled_from(_KNOBS[knob]))
    shared, _resolved = _shared_posture(cfg, variable, value)

    assert shared.get(name) == value, (name, value, shared.get(name))


@pytest.mark.xfail(
    strict=True,
    reason=(
        "open: most surfaces `record_diagnostic` is called with are not in "
        "diagnostics._ARCHIVE_SURFACES, so their records reach a bundle as "
        "<omitted:...> (c39d846a1 added one, cli:run)"
    ),
)
@given(surface=st.sampled_from(_SURFACES))
@example(surface="completion:review_gate")
def test_every_crash_surface_reaches_a_shared_bundle(surface):
    """A crash record keeps, in a shared bundle, the surface it was written
    under -- for every surface the source writes one under.

    Open on today's code; the rule is c39d846a1's, for every surface.
    """
    record = {"event": "unhandled_exception", "level": "error", "surface": surface}
    shared = diagnostics._archive_structured(record)

    assert shared.get("surface") == surface, (surface, shared.get("surface"))
