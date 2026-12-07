"""Property tests for what a delegated child may reach, one per bug class.

Each property states a rule a past fix established and searches it over
generated inputs; the fixes it generalises are named in its docstring. A
chain of delegations is built the way the runtime builds it: each level's
call is merged with its stored Specialist row (``_with_profile_overrides``)
and then held under its parent's effective spec
(``_apply_parent_execution_ceiling``); what the child may reach is read back
through ``child_execution_policy``, the object the dispatcher enforces.

| bug class | property | fixes |
|-----------|----------|-------|
| a child, a grandchild or a call site widened a Skill or connector allowlist, a capability set or a permission it inherited | `test_no_chain_of_delegations_reaches_more_than_every_level_above_it` | 0d0fc5071, 4355b2fa6 |
"""

from __future__ import annotations

from hypothesis import example, given
from hypothesis import strategies as st

from openai4s.agent.delegation import DelegationError, _apply_parent_execution_ceiling
from openai4s.host import resource_allowlist
from openai4s.host.delegation import _with_profile_overrides
from openai4s.host.delegation_policy import (
    DelegationPolicyError,
    child_execution_policy,
)

_SKILLS = ("a", "b", "c")
_CONNECTORS = ("x", "y", "z")
_CAPABILITIES = ("read_file", "list_dir", "web", "web_fetch", "web_download", "python")
_PERMISSIONS = ("web_fetch", "python", "background")
_SEVERITY = {"allow": 0, "ask": 1, "deny": 2}


def _allowlist(pool):
    return st.one_of(
        st.none(), st.just([]), st.lists(st.sampled_from(pool), max_size=3, unique=True)
    )


def _optional(key, strategy):
    return st.one_of(st.just({}), strategy.map(lambda value: {key: value}))


def _spec(*, row: bool):
    parts = [
        _optional("skill_names", _allowlist(_SKILLS)),
        _optional("connectors", _allowlist(_CONNECTORS)),
        _optional("unrestricted", st.booleans()),
        _optional(
            "capabilities",
            st.lists(
                st.sampled_from(_CAPABILITIES), min_size=1, max_size=3, unique=True
            ),
        ),
        _optional(
            "permissions",
            st.dictionaries(
                st.sampled_from(_PERMISSIONS),
                st.sampled_from(sorted(_SEVERITY)),
                max_size=2,
            ),
        ),
    ]
    if row:
        parts.append(_optional("skills", _allowlist(_SKILLS)))
    return st.tuples(*parts).map(
        lambda dicts: {k: v for d in dicts for k, v in d.items()}
    )


_LEVEL = st.tuples(st.one_of(st.none(), _spec(row=True)), _spec(row=False))


def _row_skills(row):
    skills = row.get("skill_names")
    if row.get("skills") is not None:
        skills = resource_allowlist.narrow(skills, row.get("skills"))
    return skills


def _reaches(allowlist, name):
    return allowlist is None or name in allowlist


@given(chain=st.lists(_LEVEL, min_size=1, max_size=3))
@example(
    # A child limited to one Skill and connector delegates a grandchild that
    # names three of each.
    chain=[
        (None, {"skill_names": ["a"], "connectors": ["x"]}),
        (None, {"skill_names": ["a", "b"], "connectors": ["x", "y"]}),
    ]
)
@example(
    # A stored row the call tries to overwrite.
    chain=[
        (
            {"skill_names": ["a"], "connectors": [], "unrestricted": False},
            {"skill_names": ["a", "b", "c"], "connectors": ["x"], "unrestricted": True},
        )
    ]
)
def test_no_chain_of_delegations_reaches_more_than_every_level_above_it(chain):
    """However a chain of delegations is written -- each call with or without
    a stored Specialist row, naming allowlists, capabilities, permissions or
    ``unrestricted`` -- every child that is created reaches a Skill or a
    connector only if its row, its own call and its parent all reach it, is
    restricted wherever its row or its parent is, holds only capabilities its
    parent and its row permit, and decides every permission at least as
    strictly as its parent; a widening that cannot be narrowed is refused.

    Generalises: 0d0fc5071, 4355b2fa6.
    """
    parent = None
    for row, call in chain:
        try:
            spec = _with_profile_overrides(dict(call), row) if row else dict(call)
            if parent is not None:
                spec = _apply_parent_execution_ceiling(spec, parent)
            policy = child_execution_policy(spec)
        except (DelegationError, DelegationPolicyError):
            return  # refused: nothing was created
        said = (row, call, parent, spec)
        bounds = [child_execution_policy(call)]
        if parent is not None:
            bounds.append(child_execution_policy(parent))
        for skill in _SKILLS:
            if _reaches(policy.skill_names, skill):
                assert all(_reaches(b.skill_names, skill) for b in bounds), said
                if row:
                    assert resource_allowlist.permits(_row_skills(row), skill), said
        for connector in _CONNECTORS:
            if _reaches(policy.connector_names, connector):
                assert all(_reaches(b.connector_names, connector) for b in bounds), said
                if row:
                    assert resource_allowlist.permits(
                        row.get("connectors"), connector
                    ), said
        if row and row.get("unrestricted") is False:
            assert policy.restricted, said
        if parent is not None:
            parent_policy = child_execution_policy(parent)
            if parent_policy.restricted:
                assert policy.restricted, said
                for capability in policy.allowed:
                    assert parent_policy.permits_capability(capability), said
            for key in _PERMISSIONS:
                above = parent_policy.decision(key)
                if above is not None:
                    here = policy.decision(key)
                    assert (
                        here is not None and _SEVERITY[here] >= _SEVERITY[above]
                    ), said
        if row and row.get("capabilities") is not None:
            row_policy = child_execution_policy(
                {"capabilities": row["capabilities"], "unrestricted": False}
            )
            for capability in policy.allowed:
                assert row_policy.permits_capability(capability), said
        parent = spec
