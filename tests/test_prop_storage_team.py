"""Property tests for team accounts in the Store.

| bug class | property | fixes |
|---|---|---|
| a lookup or login matched one spelling while creation guarded the folded key | `test_a_username_names_one_account_in_any_spelling` | acdd70d73 |
| disabling could leave the instance with no enabled admin | `test_the_instance_never_loses_its_last_enabled_admin` | 8e385897f |

PBKDF2 runs at one round inside each property (the module constant, which
`hash_password` reads at call time, as the route tests do); the cost is not
what these properties check.
"""

from __future__ import annotations

import tempfile
import unittest.mock
from pathlib import Path

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from openai4s.storage import team as team_mod
from openai4s.store import Store

# One token per letter of a name; every spelling of a token folds to the same
# NFKC + casefold key, so two names built from the same tokens are one account.
_TOKENS: dict[str, tuple[str, ...]] = {
    "k": ("k", "K", "K", "Ｋ", "ｋ"),
    "s": ("s", "S", "ſ", "Ｓ"),
    "a": ("a", "A", "Ａ", "ａ"),
    "ss": ("ss", "SS", "Ss", "ß", "ẞ", "ſs"),
    "fi": ("fi", "FI", "ﬁ"),
    "1": ("1", "１", "¹"),
}
_PUNCT = ("-", "_", ".")


@st.composite
def _name(draw) -> list[str]:
    head = draw(st.sampled_from(sorted(_TOKENS)))
    tail = draw(st.lists(st.sampled_from(sorted(_TOKENS) + list(_PUNCT)), max_size=3))
    return [head, *tail]


def _spell(draw, tokens: list[str]) -> str:
    return "".join(
        draw(st.sampled_from(_TOKENS[token])) if token in _TOKENS else token
        for token in tokens
    )


@given(data=st.data(), attempts=st.lists(_name(), min_size=1, max_size=5))
def test_a_username_names_one_account_in_any_spelling(data, attempts):
    """Every spelling that folds to a stored account's key creates nothing new,
    finds that account and signs in as it; a spelling of no stored key finds
    nothing.

    Generalises: acdd70d73.
    """

    with (
        unittest.mock.patch.object(team_mod, "PBKDF2_ITERATIONS", 1),
        tempfile.TemporaryDirectory() as tmp,
    ):
        store = Store(Path(tmp) / "openai4s.db")
        team = store.team
        accounts: dict[str, tuple[str, str]] = {}
        for number, tokens in enumerate(attempts):
            spelled = _spell(data.draw, tokens)
            canonical = "".join(tokens)
            assert team_mod.username_key(spelled) == team_mod.username_key(canonical)
            key = team_mod.username_key(spelled)
            password = f"password-{number}"
            if key in accounts:
                with pytest.raises(ValueError, match="already exists"):
                    team.create_user(username=spelled, password=password)
            else:
                made = team.create_user(username=spelled, password=password)
                accounts[key] = (made["id"], password)
            assert team.count_users() == len(accounts)

        probes = data.draw(st.lists(_name(), min_size=1, max_size=4))
        for tokens in probes:
            typed = (
                data.draw(st.sampled_from(("", " ", "\t")))
                + _spell(data.draw, tokens)
                + data.draw(st.sampled_from(("", " ")))
            )
            owner = accounts.get(team_mod.username_key(typed))
            found = team.get_user_by_username(typed)
            if owner is None:
                assert found is None
                assert team.authenticate(typed, "password-0") == ("invalid", None)
                continue
            user_id, password = owner
            assert found is not None and found["id"] == user_id
            outcome, user = team.authenticate(typed, password)
            assert outcome == "ok" and user is not None and user["id"] == user_id
            assert team.authenticate(typed, password + "x") == ("invalid", None)
        store.close()


_OPS = st.lists(
    st.one_of(
        st.tuples(st.just("create"), st.sampled_from(("admin", "member", "guest"))),
        st.tuples(
            st.sampled_from(("disable", "enable", "login", "reset")),
            st.integers(0, 2),
        ),
    ),
    max_size=14,
)


@given(ops=_OPS)
@example(ops=[("create", "member"), ("login", 0), ("disable", 0), ("enable", 0)])
def test_the_instance_never_loses_its_last_enabled_admin(ops):
    """Once an enabled admin exists one always does: disabling the last is
    refused and changes nothing, while every other disable, enable or reset
    reports whether the account exists and leaves only the login sessions the
    model keeps alive.

    Generalises: 8e385897f.
    """

    with (
        unittest.mock.patch.object(team_mod, "PBKDF2_ITERATIONS", 1),
        tempfile.TemporaryDirectory() as tmp,
    ):
        store = Store(Path(tmp) / "openai4s.db")
        team = store.team
        users: list[dict] = []
        sessions: dict[str, str] = {}
        revoked: set[str] = set()
        had_admin = False

        def revoke(user_id: str) -> dict[str, str]:
            revoked.update(t for t, u in sessions.items() if u == user_id)
            return {t: u for t, u in sessions.items() if u != user_id}

        def enabled_admins(skip: str | None = None) -> int:
            return sum(
                1
                for user in users
                if user["role"] == "admin"
                and not user["disabled"]
                and user["id"] != skip
            )

        for op, arg in ops:
            if op == "create":
                made = team.create_user(
                    username=f"user{len(users)}", password="pw", role=arg
                )
                users.append({"id": made["id"], "role": arg, "disabled": False})
                continue
            target = users[arg] if arg < len(users) else None
            user_id = target["id"] if target else "user_unknown"
            if op == "disable":
                last = (
                    target is not None
                    and target["role"] == "admin"
                    and not target["disabled"]
                    and enabled_admins(skip=user_id) == 0
                )
                if last:
                    with pytest.raises(team_mod.LastAdminError):
                        team.set_disabled(user_id, True)
                else:
                    assert team.set_disabled(user_id, True) is (target is not None)
                    if target is not None:
                        target["disabled"] = True
                        sessions = revoke(user_id)
            elif op == "enable":
                assert team.set_disabled(user_id, False) is (target is not None)
                if target is not None:
                    target["disabled"] = False
            elif op == "reset":
                assert team.set_password(user_id, "pw2") is (target is not None)
                sessions = revoke(user_id)
            elif target is not None:
                sessions[team.create_auth_session(user_id)] = user_id

            for user in users:
                stored = team.get_user(user["id"])
                assert stored is not None and stored["disabled"] is user["disabled"]
            live = {
                t: u
                for t, u in sessions.items()
                if not next(x for x in users if x["id"] == u)["disabled"]
            }
            for token, owner in sessions.items():
                resolved = team.resolve_auth_session(token)
                if token in live:
                    assert resolved is not None and resolved["id"] == owner
                else:
                    assert resolved is None
            for token in revoked:
                assert team.resolve_auth_session(token) is None
            if had_admin:
                assert enabled_admins() >= 1
            had_admin = had_admin or enabled_admins() >= 1
        store.close()
