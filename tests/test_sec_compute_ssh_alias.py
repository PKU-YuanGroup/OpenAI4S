"""An ssh alias whose user part starts with ``-`` is refused.

`_safe_alias` is the shape check every ssh and scp argv in
`compute/manager.py` goes through, and it exists so a destination cannot be
read as an option. Its pattern required the *host* part to start with a
letter or digit but let the optional *user* part start with ``-``:
``-Fcfg@host`` passed and became ``['ssh', '-Fcfg@host', 'true']``, which
ssh reads as ``-F cfg@host`` (another config file) with the next argument as
the destination; ``-E``, ``-o`` and ``-J`` and the ``scp`` forms behave the
same. Reach was low -- the alias must also exactly match a registry or
``~/.ssh/config`` Host entry -- but the guard did not hold what it says.

Now neither part can start with ``-``; the user part keeps the POSIX portable
user name shape (letters, digits, ``.``, ``_``, then ``-`` too).

Oracle: over every string of up to four characters from an alphabet of
letters, digits, ``-``, ``.``, ``_``, ``@``, ``:``, ``=`` and ``/``, the
accepted set is exactly the old one minus the aliases whose user part starts
with ``-``; and no accepted alias of any text yields an ssh or scp argv whose
destination starts with ``-``.
"""

from __future__ import annotations

import itertools
import re

import pytest
from hypothesis import given
from hypothesis import strategies as st

from openai4s.compute import manager
from openai4s.compute.manager import ComputeError, ComputeManager

_OLD = re.compile(r"^(?:[A-Za-z0-9._-]+@)?[A-Za-z0-9][A-Za-z0-9._-]*$")
_OPTION_ALIASES = ("-Fcfg@host", "-Elog@host", "-oX@host", "-Jjump@host", "-@h")


def _accepted(text: str) -> bool:
    try:
        manager._safe_alias(text)
    except ComputeError:
        return False
    return True


@pytest.mark.parametrize("alias", _OPTION_ALIASES)
def test_repro_a_user_part_starting_with_a_dash_is_refused(alias):
    with pytest.raises(ComputeError) as caught:
        manager._safe_alias(alias)
    assert caught.value.error_kind == "invalid_request"
    with pytest.raises(ComputeError):
        ComputeManager._ssh_argv(None, alias, "true")  # type: ignore[arg-type]
    with pytest.raises(ComputeError):
        ComputeManager._scp_argv(  # type: ignore[arg-type]
            None, alias, remote="r", local="/l", upload=False
        )
    with pytest.raises(ComputeError):
        ComputeManager._split(None, f"ssh:{alias}")  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "alias",
    ["lab", "user@lab.example.org", "a-b@c-d", "_svc@host", "first.last@h1", "0@0"],
)
def test_a_plain_alias_is_still_accepted(alias):
    assert manager._safe_alias(alias) == alias
    assert ComputeManager._ssh_argv(None, alias, "true") == [  # type: ignore[arg-type]
        "ssh",
        alias,
        "true",
    ]


def test_sweep_exactly_the_dash_led_user_parts_are_newly_refused():
    """9 + 81 + 729 + 6561 = 7380 strings."""

    alphabet = "a0-._@:=/"
    seen = refused_now = 0
    for size in range(1, 5):
        for chars in itertools.product(alphabet, repeat=size):
            text = "".join(chars)
            old = bool(_OLD.fullmatch(text))
            dash_user = "@" in text and text.startswith("-")
            assert _accepted(text) == (old and not dash_user), text
            refused_now += old and dash_user
            seen += 1
    assert seen == 7380, seen
    assert refused_now > 0


_PART = st.text(alphabet="aZ0-._", min_size=1, max_size=5)


@given(
    st.one_of(
        st.builds("{}@{}".format, _PART, _PART),
        st.text(alphabet="aZ09-._@:=/ \t", max_size=12),
        st.text(max_size=24),
    )
)
def test_no_accepted_alias_puts_an_option_where_ssh_wants_a_destination(text):
    if not _accepted(text):
        return
    destination = ComputeManager._ssh_argv(None, text, "true")[1]  # type: ignore[arg-type]
    target = ComputeManager._scp_argv(  # type: ignore[arg-type]
        None, text, remote="r", local="/l", upload=True
    )[-1]
    for word in (destination, target):
        assert not word.startswith("-"), word
        assert not word.partition("@")[2].startswith("-"), word
        assert word.split() == [word], word
