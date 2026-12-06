"""Property tests: what a runtime grant and a saved rule open for a session.

Each property states a rule that a run of fixes established for one input
and that holds for every input of its kind. The fixes it generalises are
named in its docstring.

| Bug class | Property | Fixes |
|---|---|---|
| a grant reaches other hosts, other sessions, or outlives its revoke or a deny | `test_a_grant_opens_the_names_its_card_named_for_its_session_alone` | 4f9f4227e, e400a5047, d46adae6c, 3f47a050d, ec8ccbf9a, 9cf48e6c4, b3cd6ac59, 198b1f715, d21dc0fa6 |
| a saved allow opens a host no allow names, or one a deny matches | `test_a_saved_allow_opens_only_a_host_an_allow_names` | e10c71a05, 3f47a050d, b3cd6ac59 |

Offline and hermetic: the network policy reads a stand-in for the Store
(frames, and rules held in an in-memory SQLite table per example); nothing
is resolved or dialled, and every grant is taken back after each example.
"""

from __future__ import annotations

import contextlib
import ipaddress
import itertools
import sqlite3
import threading
from collections.abc import Iterator
from typing import Any

import pytest
from hypothesis import assume, given
from hypothesis import strategies as st

from openai4s import egress
from openai4s.storage.permissions import PermissionRuleRepository

NET = "request_network_access"

_SCHEMA = """
CREATE TABLE permission_rules (
    rule_id TEXT PRIMARY KEY, scope TEXT NOT NULL,
    scope_id TEXT NOT NULL DEFAULT '', tool TEXT NOT NULL DEFAULT '*',
    pattern TEXT NOT NULL DEFAULT '*', decision TEXT NOT NULL,
    created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL);
CREATE UNIQUE INDEX ux_perm ON permission_rules(scope, scope_id, tool, pattern);
"""

#: Two sessions, each a root frame with a child frame.
_FRAMES = {
    "r1": {"frame_id": "r1", "root_frame_id": "r1", "project_id": "p"},
    "f1": {"frame_id": "f1", "root_frame_id": "r1", "project_id": "p"},
    "r2": {"frame_id": "r2", "root_frame_id": "r2", "project_id": "p"},
    "f2": {"frame_id": "f2", "root_frame_id": "r2", "project_id": "p"},
}


class _Store:
    """What the network policy reads of the Store: frames and saved rules."""

    _closed = False

    def __init__(self) -> None:
        conn = sqlite3.connect(":memory:", check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.executescript(_SCHEMA)
        ticks = itertools.count(1000)
        settings: dict[str, str] = {}
        self.rules = PermissionRuleRepository(
            conn,
            threading.RLock(),
            clock_ms=lambda: next(ticks),
            get_setting=lambda key, default=None: settings.get(key, default),
            set_setting=settings.__setitem__,
        )

    def get_frame(self, frame_id: str) -> dict | None:
        return _FRAMES.get(frame_id)

    def get_setting(self, key: str, default: Any = None) -> Any:
        return default

    def get_permission_rules(self, *, scope: str, scope_id: str = "") -> list[dict]:
        return self.rules.get_rules(scope=scope, scope_id=scope_id)

    def resolve_permission(self, **asked: Any) -> str:
        return self.rules.resolve(**asked)


@contextlib.contextmanager
def _policy() -> Iterator[_Store]:
    """A Store of its own and no grant, for one example; both undone after."""
    store = _Store()
    egress.reset_grants()
    egress.attach_settings_store(store)
    try:
        yield store
    finally:
        egress.attach_settings_store(None)
        egress.reset_grants()


# --------------------------------------------------------------------------- #
# hosts, and the ways a card or a person spells one
# --------------------------------------------------------------------------- #

_LDH = "abcdefghijklmnopqrstuvwxyz0123456789"


@st.composite
def _granted(draw) -> tuple[str, list[str]]:
    """``(host, spellings)``: a host as a request names it, and ways a card
    or a revoke may spell it."""
    kind = draw(st.sampled_from(["dns", "dns", "idn", "shared", "top", "ipv4", "ipv6"]))
    if kind in ("dns", "idn"):
        labels = draw(
            st.lists(st.text(_LDH, min_size=1, max_size=6), min_size=1, max_size=2)
        )
        if kind == "idn":
            labels[0] = "b\u00fccher" + labels[0]
        name = ".".join(
            [*labels, draw(st.sampled_from(["example", "test", "invalid"]))]
        )
        host = name.encode("idna").decode("ascii")
        return host, [
            host,
            name,
            name.upper() if kind == "dns" else name,
            host + ".",
            " " + host,
        ]
    if kind == "shared":
        host = draw(st.sampled_from(sorted(egress.SHARED_SUFFIXES)))
        return host, [host, host.upper(), host + "."]
    if kind == "top":
        host = draw(st.sampled_from(["example", "test", "invalid"]))
        return host, [host, host.upper()]
    if kind == "ipv4":
        host = "192.0.2." + str(draw(st.integers(1, 254)))
        return host, [host]
    address = ipaddress.IPv6Address(0x20010DB8 << 96 | draw(st.integers(1, 0xFFFF)))
    exploded = address.exploded
    return address.compressed, [
        address.compressed,
        f"[{address.compressed}]",
        exploded,
        exploded.upper(),
        f"[{exploded}]",
    ]


def _is_address(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return True


def _around(host: str) -> list[str]:
    """Hosts at, below, above and beside ``host``."""
    if _is_address(host):
        address = ipaddress.ip_address(host)
        return [host, str(address + 1), str(address - 1)]
    out = [host, "x." + host, "a.x." + host, "x" + host]
    if "." in host:
        out.append(host.split(".", 1)[1])
    return out


def _chain(host: str, granted: str) -> list[str]:
    """The names from ``host`` up to ``granted``, both included."""
    labels = host.split(".")
    names = [".".join(labels[i:]) for i in range(len(labels))]
    return names[: names.index(granted) + 1] if granted in names else [host]


def _reaches(granted: str, host: str) -> bool:
    """A grant's reach: its name, and a name below it where it is a name of
    two labels or more and no shared suffix -- an address only whole."""
    if host == granted:
        return True
    return (
        not _is_address(granted)
        and "." in granted
        and granted not in egress.SHARED_SUFFIXES
        and host.endswith("." + granted)
    )


# --------------------------------------------------------------------------- #
# properties
# --------------------------------------------------------------------------- #

_OPERATIONS = st.sampled_from(
    ["grant r1", "grant r2", "grant all", "revoke r1", "revoke all"]
)


@pytest.mark.stubbed_backend
@given(
    _granted(),
    st.lists(st.tuples(_OPERATIONS, st.integers(0, 4)), min_size=1, max_size=4),
    st.data(),
)
def test_a_grant_opens_the_names_its_card_named_for_its_session_alone(
    granted: tuple[str, list[str]],
    operations: list[tuple[str, int]],
    data: st.DataObject,
) -> None:
    """A host granted at runtime, however its card spelled it, opens that host
    and the names below it -- an address and a shared suffix only themselves,
    a top label nothing below it -- to the session it was granted to (or to
    every session), until it is revoked in any spelling; a saved deny on a
    name between still closes it, and a host listed as closed by a deny is
    not opened.

    Generalises: 4f9f4227e, e400a5047, d46adae6c, 3f47a050d, ec8ccbf9a,
    9cf48e6c4, b3cd6ac59, 198b1f715, d21dc0fa6.
    """
    host, spellings = granted
    asked = _around(host)
    catalog = sorted(egress.exact_builtin_domains())[:1]
    denied = data.draw(st.sets(st.sampled_from(asked[1:] or asked), max_size=1))
    with _policy() as store:
        for name in denied:
            store.rules.set_rule(
                scope="global", tool=NET, pattern=name, decision="deny"
            )
        for name in catalog:
            store.rules.set_rule(
                scope="global", tool=NET, pattern=name, decision="deny"
            )
        sessions: set[str] = set()  # "*" for every session
        for operation, which in operations:
            spelled = spellings[which % len(spellings)]
            if operation == "grant all":
                egress.grant_domain(spelled)
                sessions.add("*")
            elif operation.startswith("grant"):
                root = operation[-2:]
                egress.grant_domain(
                    spelled, origin={"root_frame_id": root, "frame_id": "f" + root[1]}
                )
                sessions.add(root)
            elif operation == "revoke r1":
                egress.revoke_session_grant("r1", spelled)
                sessions.discard("r1")
            else:
                egress.revoke_domain(spelled)
                sessions.clear()
        for frame, root in (("f1", "r1"), ("f2", "r2")):
            for asked_host in asked:
                expected = (
                    ("*" in sessions or root in sessions)
                    and _reaches(host, asked_host)
                    and not any(name in denied for name in _chain(asked_host, host))
                )
                opened = egress.domain_in_allowlist(asked_host, frame_id=frame)
                assert opened == expected, (host, operations, denied, frame, asked_host)
            for asked_host in [*asked, *catalog]:
                if egress.closed_by_deny(asked_host, root_frame_id=root):
                    assert not egress.domain_in_allowlist(
                        asked_host, frame_id=frame
                    ), asked_host


@pytest.mark.stubbed_backend
@given(
    _granted(),
    st.lists(
        st.tuples(
            st.sampled_from(["global", "project", "conversation"]),
            st.sampled_from(["allow", "allow", "deny"]),
            st.integers(0, 6),
        ),
        min_size=1,
        max_size=4,
    ),
)
def test_a_saved_allow_opens_only_a_host_an_allow_names(
    granted: tuple[str, list[str]], rules: list[tuple[str, str, int]]
) -> None:
    """A saved allow rule opens a host to a session's tools only where an
    allow of that session names the host, or a name above it that is no
    shared suffix and no top label, and no deny matches the host: a
    wildcard rule alone opens nothing.

    Generalises: e10c71a05, 3f47a050d, b3cd6ac59.
    """
    host, _spellings = granted
    asked = _around(host)
    near = asked + [
        "*",
        "*." + host,
        "*" + host[-3:],
        "?" + host[1:] if len(host) > 1 else "?",
    ]
    with _policy() as store:
        named: set[str] = set()
        denies: list[str] = []
        for scope, decision, which in rules:
            pattern = near[which % len(near)]
            scope_id = {"global": "", "project": "p", "conversation": "r1"}[scope]
            with contextlib.suppress(ValueError):
                store.rules.set_rule(
                    scope=scope,
                    scope_id=scope_id,
                    tool=NET,
                    pattern=pattern,
                    decision=decision,
                )
                if decision == "allow":
                    named.add(pattern)
                else:
                    denies.append(pattern)
        for asked_host in asked:
            assume(not egress._catalog_answers(asked_host))
            if not egress.domain_in_allowlist(asked_host, frame_id="f1"):
                continue
            labels = asked_host.split(".")
            above = {".".join(labels[i:]) for i in range(1, len(labels) - 1)}
            assert asked_host in named or any(
                name in named and name not in egress.SHARED_SUFFIXES for name in above
            ), (asked_host, rules)
            decided = store.rules.resolve(
                root_frame_id="r1", project_id="p", tool=NET, pattern_input=asked_host
            )
            assert decided != "deny", (asked_host, rules)
