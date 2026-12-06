"""Property tests for the search engine settings and their keys.

Each property states a rule a past fix established and searches it over
generated inputs; the fixes it generalises are named in its docstring. The
settings row and the keys are a real Store's (the suite's plaintext secret
broker); the environment variable ``webtools`` sends is the process's own,
saved and restored around every example. A locked keychain is the broker's
read raising.

| bug class | property | fixes |
|-----------|----------|-------|
| a clear took back an export or left its own write behind, depending on whether the keychain could be read | `test_a_cleared_key_leaves_the_variable_as_a_restart_would_find_it` | dfc859413 |
| a refused settings write still cleared or saved a key, or a write left no usable engine | `test_a_settings_write_is_all_or_nothing_and_leaves_an_engine_usable` | b82452d94 |
"""

from __future__ import annotations

import json
import os
from contextlib import contextmanager
from unittest import mock

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from openai4s import search_settings
from openai4s.search_settings import SearchSettingsError
from openai4s.store import Store

_ENVS = tuple(env for _setting, env in search_settings.ENGINE_KEYS.values())
_ENGINE = "tavily"
_SETTING, _ENV = search_settings.ENGINE_KEYS[_ENGINE]


@pytest.fixture(scope="module")
def store(tmp_path_factory):
    base = tmp_path_factory.mktemp("search_settings")
    opened = Store(base / "search.db")
    try:
        yield opened
    finally:
        opened.close()


@contextmanager
def _isolated(store):
    """Every example starts with no keys, no exports and the default chain."""
    saved = {env: os.environ.pop(env, None) for env in _ENVS}
    mirrored = dict(search_settings._MIRRORED)
    search_settings._MIRRORED.clear()
    for setting, _env in search_settings.ENGINE_KEYS.values():
        store.set_secret_setting(setting, "", scope=search_settings.SECRET_SCOPE)
    store.set_setting(
        search_settings.SETTING_KEY, json.dumps(search_settings._default())
    )
    try:
        yield
    finally:
        for env, value in saved.items():
            if value is None:
                os.environ.pop(env, None)
            else:
                os.environ[env] = value
        search_settings._MIRRORED.clear()
        search_settings._MIRRORED.update(mirrored)


@contextmanager
def _locked(store, locked):
    if not locked:
        yield
        return

    def refuse(*_args, **_kwargs):
        raise RuntimeError("the keychain is locked")

    with mock.patch.object(store, "get_secret_setting", side_effect=refuse):
        yield


_KEY_STEP = st.one_of(
    st.tuples(st.just("restart"), st.sampled_from(["", "ops-export", "same-key"])),
    st.tuples(st.just("save"), st.sampled_from(["user-key", "same-key"])),
    st.tuples(st.just("clear"), st.booleans()),
    st.tuples(st.just("search"), st.booleans()),
)


@given(steps=st.lists(_KEY_STEP, min_size=1, max_size=8))
@example(steps=[("restart", ""), ("save", "user-key"), ("clear", True)])
@example(steps=[("restart", "same-key"), ("save", "same-key"), ("clear", False)])
@example(steps=[("restart", "ops-export"), ("save", "user-key"), ("clear", True)])
def test_a_cleared_key_leaves_the_variable_as_a_restart_would_find_it(store, steps):
    """Whatever order a server's exports, saved keys, clears and searches come
    in -- the keychain readable or locked -- a save puts its key in the
    variable a search sends, a clear leaves that variable exactly as the
    server's environment exported it (never the cleared key, never without
    the export), and a search fills an empty variable only with the key that
    is saved.

    Generalises: dfc859413.
    """
    with _isolated(store):
        export, saved = "", ""
        for action, arg in steps:
            if action == "restart":
                # A new process: the environment it starts with, no mirror yet.
                export = arg
                search_settings._MIRRORED.clear()
                if export:
                    os.environ[_ENV] = export
                else:
                    os.environ.pop(_ENV, None)
                expected = export
            elif action == "save":
                search_settings.set_key(store, _ENGINE, arg)
                saved = arg
                expected = arg
            elif action == "clear":
                with _locked(store, arg):
                    search_settings.set_key(store, _ENGINE, "")
                saved = ""
                expected = export
            else:
                before = (os.environ.get(_ENV) or "").strip()
                with _locked(store, arg):
                    search_settings.load_keys_into_env(store)
                expected = before or ("" if arg else saved)
            assert (os.environ.get(_ENV) or "") == expected, (steps, action, arg)


_ENGINES = search_settings.AVAILABLE_SEARCH_ENGINES


@st.composite
def _writes(draw):
    order = draw(st.permutations(_ENGINES))
    if draw(st.booleans()):
        order = order[:-1]  # a client that predates an engine, or a bad one
    write = {
        "engine": draw(st.sampled_from(sorted(search_settings.ENGINE_KEYS))),
        "api_key": draw(st.sampled_from([None, "", "k-1", " k-2 ", "bad\nkey", 7])),
        "clear_api_key": draw(st.booleans()),
        "primary": draw(st.sampled_from([None, *_ENGINES])),
        "reorder": draw(st.booleans()),
        "order": list(order),
        "enabled": {e: draw(st.booleans()) for e in _ENGINES},
    }
    return write


def _state(store):
    return (
        search_settings.load(store),
        {
            engine: search_settings.has_key(store, engine)
            for engine in search_settings.ENGINE_KEYS
        },
        {env: os.environ.get(env) for env in _ENVS},
    )


@given(
    keys=st.dictionaries(
        st.sampled_from(sorted(search_settings.ENGINE_KEYS)),
        st.just("held"),
        max_size=2,
    ),
    disabled=st.lists(st.sampled_from(_ENGINES), unique=True, max_size=4),
    write=_writes(),
)
@example(
    keys={"tavily": "held"},
    disabled=["you", "builtin"],
    write={
        "engine": "tavily",
        "api_key": None,
        "clear_api_key": True,
        "primary": None,
        "reorder": False,
        "order": list(_ENGINES),
        "enabled": {e: e == "tavily" for e in _ENGINES},
    },
)
@example(
    keys={},
    disabled=[],
    write={
        "engine": "tavily",
        "api_key": "k-1",
        "clear_api_key": False,
        "primary": None,
        "reorder": True,
        "order": ["tavily"],
        "enabled": {e: False for e in _ENGINES},
    },
)
def test_a_settings_write_is_all_or_nothing_and_leaves_an_engine_usable(
    store, keys, disabled, write
):
    """A settings write -- a key set or cleared, a primary chosen, a new order
    and switches -- either takes effect and leaves at least one engine on and
    able to answer, or is refused as a settings error having changed nothing:
    not the order, not a switch, not a key, not the variable a search sends.

    Generalises: b82452d94.
    """
    with _isolated(store):
        for engine in keys:
            search_settings.set_key(store, engine, f"{engine}-held")
        config = search_settings.load(store)
        enabled = {e: e not in disabled for e in _ENGINES}
        if any(search_settings.usable(store, e, enabled) for e in _ENGINES):
            config["enabled"] = enabled
        store.set_setting(search_settings.SETTING_KEY, json.dumps(config))
        before = _state(store)
        try:
            search_settings.update(store, **write)
        except SearchSettingsError:
            assert _state(store) == before, write
            return
        after = search_settings.load(store)
        assert any(
            search_settings.usable(store, e, after["enabled"]) for e in _ENGINES
        ), (write, after)
