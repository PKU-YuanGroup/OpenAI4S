"""Backup web-search engines: the stored order, the setup choice, the
Doubao-quota fallback confirmation, and the settings route.

Everything here is offline. The search engines themselves are stubbed at
`webtools.web_search`; the Doubao provider at its service object.
"""

from __future__ import annotations

import json
import threading
import time

import pytest

from openai4s import search_settings, webtools
from openai4s.config import Config, LLMConfig
from openai4s.doubao_search import DoubaoSearchQuotaError
from openai4s.host.search import FALLBACK_PERMISSION, confirm_quota_fallback
from openai4s.permissions import PermissionBroker
from openai4s.server.errors import GatewayError
from openai4s.store import get_store

_KEY_ENVS = ("OPENAI4S_TAVILY_API_KEY", "YDC_API_KEY", "SPECSTREAM_API_KEY")


@pytest.fixture(autouse=True)
def _clean_search_env(monkeypatch):
    # `set_key` writes os.environ itself. setenv first so teardown removes a
    # value the code under test set, then delenv for an empty starting point.
    for name in _KEY_ENVS:
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name)
    # Nor may one test's record of what it mirrored decide another's clear.
    monkeypatch.setattr(search_settings, "_MIRRORED", {}, raising=False)


def _store(tmp_path):
    cfg = Config(data_dir=tmp_path, llm=LLMConfig(provider="deepseek", api_key="k"))
    st = get_store(cfg.db_path)
    st.seed_default_permission_rules()
    return st


# --------------------------------------------------------------------------- #
#  stored order and switches
# --------------------------------------------------------------------------- #
def test_a_fresh_install_keeps_the_pre_setting_chain(tmp_path):
    st = _store(tmp_path)
    assert search_settings.load(st) == {
        "order": [
            "tavily",
            "you",
            "builtin",
            "parallel",
            "specstream",
            "tinyfish",
            "searchapi",
        ],
        "enabled": {
            "tavily": True,
            "you": True,
            "builtin": True,
            "parallel": False,
            "specstream": False,
            "tinyfish": False,
            "searchapi": False,
        },
    }
    assert search_settings.engine_chain(st) == webtools.SEARCH_ENGINES


def test_order_and_switches_round_trip(tmp_path):
    st = _store(tmp_path)
    search_settings.save(
        st,
        order=["builtin", "you", "tavily"],
        enabled={"tavily": True, "you": False, "builtin": True},
    )
    assert search_settings.engine_chain(st) == ("builtin", "tavily")


def test_a_row_from_another_version_is_repaired(tmp_path):
    st = _store(tmp_path)
    st.set_setting(
        search_settings.SETTING_KEY,
        json.dumps({"order": ["gone", "you", "you"], "enabled": {"you": False}}),
    )
    assert search_settings.load(st) == {
        "order": [
            "you",
            "tavily",
            "builtin",
            "parallel",
            "specstream",
            "tinyfish",
            "searchapi",
        ],
        "enabled": {
            "tavily": True,
            "you": False,
            "builtin": True,
            "parallel": False,
            "specstream": False,
            "tinyfish": False,
            "searchapi": False,
        },
    }


@pytest.mark.parametrize(
    "order, enabled",
    [
        (["tavily", "you"], {"tavily": True, "you": True, "builtin": True}),
        (["tavily", 1, "you"], {"tavily": True, "you": True, "builtin": True}),
        (["tavily", "you", "you"], {"tavily": True, "you": True, "builtin": True}),
        (["tavily", "you", "builtin"], {"tavily": True, "you": True}),
        (["tavily", "you", "builtin"], {"tavily": 1, "you": True, "builtin": True}),
    ],
)
def test_a_malformed_configuration_is_refused(tmp_path, order, enabled):
    st = _store(tmp_path)
    with pytest.raises(search_settings.SearchSettingsError):
        search_settings.save(st, order=order, enabled=enabled)


def test_nothing_usable_is_refused_and_keyless_tavily_does_not_count(tmp_path):
    st = _store(tmp_path)
    only_tavily = {"tavily": True, "you": False, "builtin": False}
    with pytest.raises(search_settings.SearchSettingsError, match="usable"):
        search_settings.save(
            st, order=list(webtools.SEARCH_ENGINES), enabled=only_tavily
        )
    search_settings.set_key(st, "tavily", "tvly-test")
    search_settings.save(st, order=list(webtools.SEARCH_ENGINES), enabled=only_tavily)
    assert search_settings.engine_chain(st) == ("tavily",)


def test_setup_choice_moves_an_engine_first(tmp_path):
    st = _store(tmp_path)
    search_settings.apply_setup_choice(st, "you")
    assert search_settings.load(st)["order"][0] == "you"
    search_settings.apply_setup_choice(st, "builtin")
    assert search_settings.engine_chain(st) == ("builtin",)


def test_setup_choice_for_tavily_needs_a_key_and_mirrors_it(tmp_path):
    import os

    st = _store(tmp_path)
    with pytest.raises(search_settings.SearchSettingsError, match="Tavily"):
        search_settings.apply_setup_choice(st, "tavily")
    view = search_settings.apply_setup_choice(st, "tavily", "tvly-secret-value")
    assert os.environ["OPENAI4S_TAVILY_API_KEY"] == "tvly-secret-value"
    assert view["order"][0] == "tavily"
    assert "tvly-secret-value" not in json.dumps(view)


def test_specstream_counts_only_with_a_key_and_mirrors_it(tmp_path):
    import os

    st = _store(tmp_path)
    only_specstream = {
        "tavily": False,
        "you": False,
        "builtin": False,
        "parallel": False,
        "specstream": True,
        "tinyfish": False,
        "searchapi": False,
    }
    order = list(webtools.AVAILABLE_SEARCH_ENGINES)
    with pytest.raises(search_settings.SearchSettingsError, match="SpecStream"):
        search_settings.save(st, order=order, enabled=only_specstream)
    # Not a first-run choice, as in the wizard and `openai4s init --search`:
    # it is set up from Settings → Network, and nothing is stored here.
    assert "specstream" not in search_settings.SETUP_CHOICES
    with pytest.raises(search_settings.SearchSettingsError, match="must be one of"):
        search_settings.apply_setup_choice(st, "specstream", "ss-secret-value")
    assert not search_settings.has_key(st, "specstream")
    search_settings.set_key(st, "specstream", "ss-secret-value")
    assert os.environ["SPECSTREAM_API_KEY"] == "ss-secret-value"
    search_settings.choose_primary(st, "specstream")
    view = search_settings.project(st)
    assert view["order"][0] == "specstream"
    assert "ss-secret-value" not in json.dumps(view)
    engine = next(e for e in view["engines"] if e["id"] == "specstream")
    assert engine["needs_key"] is True
    assert engine["usable"] is True
    assert engine["endpoint"] == "https://api.specstream.ai/v1/web-search"
    search_settings.save(st, order=order, enabled=only_specstream)
    assert search_settings.engine_chain(st) == ("specstream",)


def test_a_client_without_specstream_keeps_it_behind_the_engines_above_it(tmp_path):
    st = _store(tmp_path)
    search_settings.set_key(st, "specstream", "ss-test")
    every_on = {
        "tavily": True,
        "you": True,
        "builtin": True,
        "parallel": False,
        "specstream": True,
        "tinyfish": False,
        "searchapi": False,
    }
    legacy_on = {"tavily": True, "you": True, "builtin": True, "parallel": False}
    search_settings.save(
        st,
        order=[
            "specstream",
            "you",
            "tavily",
            "builtin",
            "parallel",
            "tinyfish",
            "searchapi",
        ],
        enabled=every_on,
    )
    stored = search_settings.save(
        st, order=["builtin", "you", "tavily", "parallel"], enabled=legacy_on
    )
    assert stored["order"] == [
        "specstream",
        "builtin",
        "you",
        "tavily",
        "parallel",
        "tinyfish",
        "searchapi",
    ]
    assert stored["enabled"]["specstream"] is True
    # Not its old index: behind every engine that outranked it, and no further.
    search_settings.save(
        st,
        order=[
            "tavily",
            "specstream",
            "you",
            "builtin",
            "parallel",
            "tinyfish",
            "searchapi",
        ],
        enabled=every_on,
    )
    stored = search_settings.save(
        st, order=["you", "builtin", "tavily", "parallel"], enabled=legacy_on
    )
    assert stored["order"] == [
        "you",
        "builtin",
        "tavily",
        "specstream",
        "parallel",
        "tinyfish",
        "searchapi",
    ]


def test_a_search_key_with_a_line_break_is_refused_before_it_is_stored(tmp_path):
    import os

    st = _store(tmp_path)
    for bad in ("ss-A\nB", "ss-A\rB", "ss-A\x00B"):
        with pytest.raises(search_settings.SearchSettingsError, match="line break"):
            search_settings.set_key(st, "specstream", bad)
    assert not search_settings.has_key(st, "specstream")
    assert "SPECSTREAM_API_KEY" not in os.environ


def test_setup_choice_for_doubao_needs_the_agent_plan_key(tmp_path):
    st = _store(tmp_path)
    with pytest.raises(search_settings.SearchSettingsError, match="Agent Plan"):
        search_settings.apply_setup_choice(st, "doubao")
    with pytest.raises(search_settings.SearchSettingsError):
        search_settings.apply_setup_choice(st, "bing")


def test_you_key_switches_the_reported_endpoint(tmp_path):
    st = _store(tmp_path)

    def you():
        return next(
            e for e in search_settings.project(st)["engines"] if e["id"] == "you"
        )

    assert you()["endpoint"] == "https://api.you.com/v1/agents/search"
    assert you()["api_key_configured"] is False
    search_settings.set_key(st, "you", "ydc-test")
    assert you()["endpoint"] == "https://ydc-index.io/v1/search"
    assert you()["api_key_configured"] is True


def test_a_blank_key_variable_does_not_hide_a_stored_key(tmp_path, monkeypatch):
    # `has_key` strips the variable and falls back to the broker; the mirror
    # took " " for a key already set, so Tavily counted as usable while
    # `webtools` saw no key and skipped it.
    st = _store(tmp_path)
    st.set_secret_setting("tavily_api_key", "tvly-stored", scope="search")
    monkeypatch.setenv("OPENAI4S_TAVILY_API_KEY", " ")
    search_settings.load_keys_into_env(st)
    assert webtools._tavily_key() == "tvly-stored"


# --------------------------------------------------------------------------- #
#  the fallback confirmation
# --------------------------------------------------------------------------- #
class _Broker:
    """Records gate calls; answers with a scripted choice."""

    def __init__(self, *, reachable=True, answer=None):
        self.reachable = reachable
        self.answer = answer
        self.gates = []

    def human_reachable(self, **_kwargs):
        return self.reachable

    def gate(self, **kwargs):
        self.gates.append(kwargs)
        return self.answer or {"allow": False, "message": "denied by user"}


def _confirm(st, broker, *, engines=("tavily", "you", "builtin"), delegated=False):
    return confirm_quota_fallback(
        store=st,
        frame_id="root-search",
        engines=engines,
        query="crispr",
        delegated=delegated,
        action_context={},
        permission_broker=broker,
    )


def _rule(st, engine, decision):
    st.set_permission_rule(
        scope="global",
        scope_id="",
        tool=FALLBACK_PERMISSION,
        pattern=engine,
        decision=decision,
    )


def test_the_user_picks_from_the_usable_switched_on_engines(tmp_path):
    st = _store(tmp_path)
    broker = _Broker(answer={"allow": True, "decision_id": "d", "choice": "builtin"})
    assert _confirm(st, broker) == ["builtin"]
    (gate,) = broker.gates
    assert gate["method"] == FALLBACK_PERMISSION
    assert gate["approvals_reviewer"] == "user"
    # Tavily has no key, so it cannot answer and is not offered.
    assert [c["id"] for c in gate["choices"]] == ["you", "builtin"]


def test_a_keyless_specstream_is_not_offered_on_the_quota_card(tmp_path):
    st = _store(tmp_path)
    broker = _Broker()
    assert _confirm(st, broker, engines=("specstream", "builtin")) is None
    assert [c["id"] for c in broker.gates[0]["choices"]] == ["builtin"]
    search_settings.set_key(st, "specstream", "ss-test")
    broker = _Broker()
    _confirm(st, broker, engines=("specstream", "builtin"))
    assert [c["id"] for c in broker.gates[0]["choices"]] == ["specstream", "builtin"]


def test_a_denied_prompt_means_no_fallback(tmp_path):
    st = _store(tmp_path)
    assert _confirm(st, _Broker()) is None


def test_a_remembered_allow_decides_without_asking_even_unattended(tmp_path):
    st = _store(tmp_path)
    _rule(st, "builtin", "allow")
    broker = _Broker(reachable=False)
    assert _confirm(st, broker, delegated=True) == ["builtin"]
    assert broker.gates == []


def test_a_remembered_deny_removes_that_engine_from_the_offer(tmp_path):
    st = _store(tmp_path)
    _rule(st, "you", "deny")
    broker = _Broker(answer={"allow": True, "choice": "builtin"})
    assert _confirm(st, broker, engines=("builtin", "you", "parallel")) == ["builtin"]
    assert [c["id"] for c in broker.gates[0]["choices"]] == ["builtin", "parallel"]


def test_the_chain_after_the_pick_needs_its_own_approval(tmp_path):
    st = _store(tmp_path)
    broker = _Broker(answer={"allow": True, "choice": "builtin"})
    # Parallel sits behind the pick with no rule of its own: approving builtin
    # must not also send the query to mcp.parallel.ai.
    assert _confirm(st, broker, engines=("you", "builtin", "parallel")) == ["builtin"]
    assert [c["id"] for c in broker.gates[0]["choices"]] == [
        "you",
        "builtin",
        "parallel",
    ]


def test_a_remembered_allow_carries_only_later_allowed_engines(tmp_path):
    st = _store(tmp_path)
    _rule(st, "you", "allow")
    _rule(st, "builtin", "allow")
    broker = _Broker(reachable=False)
    assert _confirm(st, broker, engines=("you", "parallel", "builtin")) == [
        "you",
        "builtin",
    ]
    assert broker.gates == []


@pytest.mark.parametrize("delegated, reachable", [(True, True), (False, False)])
def test_nobody_to_ask_means_no_fallback_and_no_prompt(tmp_path, delegated, reachable):
    st = _store(tmp_path)
    broker = _Broker(reachable=reachable)
    assert _confirm(st, broker, delegated=delegated) is None
    assert broker.gates == []


def test_nothing_switched_on_means_nothing_to_offer(tmp_path):
    st = _store(tmp_path)
    broker = _Broker()
    assert _confirm(st, broker, engines=("tavily",)) is None
    assert broker.gates == []


def test_the_card_carries_choices_and_returns_the_pick(tmp_path):
    st = _store(tmp_path)
    broker = PermissionBroker()
    events = []
    broker.register_channel("root-choice", events.append)
    out = {}

    def run():
        out["res"] = broker.gate(
            store=st,
            frame_id="root-choice",
            method=FALLBACK_PERMISSION,
            target="you",
            approvals_reviewer="user",
            choices=[{"id": "you", "label": "You.com"}, {"id": "builtin"}],
        )

    thread = threading.Thread(target=run)
    thread.start()
    for _ in range(200):
        if any(e.get("type") == "await_permission" for e in events):
            break
        time.sleep(0.01)
    ask = next(e for e in events if e.get("type") == "await_permission")
    assert ask["choices"] == [
        {"id": "you", "label": "You.com"},
        {"id": "builtin", "label": "builtin"},
    ]
    broker.resolve_result(
        ask["decision_id"],
        allow=True,
        scope="project",
        pattern="builtin",
        store=st,
        root_frame_id="root-choice",
    )
    thread.join(timeout=5)
    assert out["res"]["allow"] is True and out["res"]["choice"] == "builtin"
    # The pick is the remembered rule's pattern.
    assert (
        st.resolve_permission(
            root_frame_id="root-choice",
            project_id="default",
            tool=FALLBACK_PERMISSION,
            pattern_input="builtin",
        )
        == "allow"
    )


def test_an_allow_naming_no_offered_option_is_a_denial(tmp_path):
    st = _store(tmp_path)
    broker = PermissionBroker()
    events = []
    broker.register_channel("root-bad", events.append)
    out = {}

    def run():
        out["res"] = broker.gate(
            store=st,
            frame_id="root-bad",
            method=FALLBACK_PERMISSION,
            target="you",
            approvals_reviewer="user",
            choices=[{"id": "you"}],
        )

    thread = threading.Thread(target=run)
    thread.start()
    for _ in range(200):
        if any(e.get("type") == "await_permission" for e in events):
            break
        time.sleep(0.01)
    ask = next(e for e in events if e.get("type") == "await_permission")
    broker.resolve_result(
        ask["decision_id"],
        allow=True,
        scope="global",
        pattern="*",
        store=st,
        root_frame_id="root-bad",
    )
    thread.join(timeout=5)
    assert out["res"]["allow"] is False
    # No rule was left behind by the refused pick.
    assert st.resolve_permission(tool=FALLBACK_PERMISSION, pattern_input="you") == "ask"


# --------------------------------------------------------------------------- #
#  the dispatcher: settings in, fallback only on approval
# --------------------------------------------------------------------------- #
class _QuotaDoubao:
    def search_primary(self, query, *, num_results, timeout, fallback):
        raise DoubaoSearchQuotaError("Doubao search quota or rate limit is spent")


class _NoDoubao:
    def search_primary(self, query, *, num_results, timeout, fallback):
        return fallback(query, num_results=num_results, timeout=timeout)


def _dispatcher(tmp_path):
    from openai4s.host_dispatch import HostDispatcher

    return HostDispatcher(Config(data_dir=tmp_path), frame_id="search-frame")


def _record_searches(monkeypatch):
    calls = []

    def fake(query, num_results=8, timeout=20.0, engines=webtools.SEARCH_ENGINES):
        calls.append(tuple(engines))
        return {"query": query, "count": 0, "results": []}

    monkeypatch.setattr(webtools, "web_search", fake)
    return calls


def test_the_backups_follow_the_stored_order(tmp_path, monkeypatch):
    calls = _record_searches(monkeypatch)
    dispatcher = _dispatcher(tmp_path)
    try:
        search_settings.save(
            dispatcher.store,
            order=["builtin", "you", "tavily"],
            enabled={"tavily": True, "you": False, "builtin": True},
        )
        dispatcher._doubao_search_service = _NoDoubao()
        dispatcher._search_web("q")
    finally:
        dispatcher.store.close()
    assert calls == [("builtin", "tavily")]


_ONLY_TAVILY = {
    "tavily": True,
    "you": False,
    "builtin": False,
    "parallel": False,
    "specstream": False,
    "tinyfish": False,
    "searchapi": False,
}


def _answer_from_tavily(monkeypatch):
    """Stub Tavily's request; record the key it would have sent."""
    import os

    keys = []

    def tavily(query, num_results, timeout):
        keys.append(os.environ.get("OPENAI4S_TAVILY_API_KEY"))
        return [{"title": "T", "url": "https://hit.example/t", "snippet": ""}]

    monkeypatch.setattr(webtools, "_tavily_search", tavily)
    return keys


def test_a_stored_key_reaches_a_process_that_never_mirrored_it(tmp_path, monkeypatch):
    # `openai4s run` builds its dispatcher in-process, and only the daemon's
    # start-up mirrored stored keys: Tavily was reported usable -- and accepted
    # as the only engine on -- while every search here skipped it.
    keys = _answer_from_tavily(monkeypatch)
    dispatcher = _dispatcher(tmp_path)
    try:
        st = dispatcher.store
        st.set_secret_setting("tavily_api_key", "tvly-stored", scope="search")
        order = list(webtools.AVAILABLE_SEARCH_ENGINES)
        search_settings.save(st, order=order, enabled=_ONLY_TAVILY)
        dispatcher._doubao_search_service = _NoDoubao()
        result = dispatcher._search_web("q")
    finally:
        dispatcher.store.close()
    assert keys == ["tvly-stored"]
    assert result["source"] == "tavily"


def test_a_clear_removes_a_saved_key_and_its_mirror(tmp_path):
    import os

    st = _store(tmp_path)
    search_settings.set_key(st, "tavily", "tvly-saved")
    search_settings.update(st, engine="tavily", clear_api_key=True)
    assert "OPENAI4S_TAVILY_API_KEY" not in os.environ
    assert search_settings.has_key(st, "tavily") is False
    assert search_settings.project(st)["engines"][0]["api_key_from_env"] is False


@pytest.mark.parametrize(
    "engine, env, value",
    [
        ("tavily", "OPENAI4S_TAVILY_API_KEY", "tvly-exported"),
        ("you", "YDC_API_KEY", "ydc-exported"),
        ("specstream", "SPECSTREAM_API_KEY", "ss-exported"),
    ],
)
def test_a_clear_does_not_unset_an_exported_key(
    tmp_path, monkeypatch, engine, env, value
):
    # The variable is the operator's, not a mirror of a stored secret. Popping
    # it dropped the key for the rest of the process and the UI reported a
    # normal removal.
    import os

    st = _store(tmp_path)
    monkeypatch.setenv(env, value)
    search_settings.update(st, engine=engine, clear_api_key=True)
    assert os.environ[env] == value
    assert search_settings.has_key(st, engine) is True
    row = next(e for e in search_settings.project(st)["engines"] if e["id"] == engine)
    assert row["api_key_configured"] is True
    assert row["api_key_from_env"] is True


def test_a_clear_keeps_an_export_and_drops_a_different_stored_key(
    tmp_path, monkeypatch
):
    import os

    st = _store(tmp_path)
    search_settings.set_key(st, "tavily", "tvly-saved")
    monkeypatch.setenv("OPENAI4S_TAVILY_API_KEY", "tvly-exported")
    search_settings.update(st, engine="tavily", clear_api_key=True)
    assert os.environ["OPENAI4S_TAVILY_API_KEY"] == "tvly-exported"
    assert (st.get_secret_setting("tavily_api_key") or "") == ""
    assert search_settings.has_key(st, "tavily") is True


def test_a_clear_drops_its_mirror_even_when_the_store_cannot_be_read(
    tmp_path, monkeypatch
):
    # Told apart by comparing the variable with the stored key, the mirror
    # passed for an export whenever that read failed (a locked keychain): the
    # removed key kept being sent, and Settings blamed the server's environment.
    import os

    st = _store(tmp_path)
    search_settings.set_key(st, "tavily", "tvly-saved")

    def unreadable(*_args, **_kwargs):
        raise RuntimeError("keychain locked")

    with monkeypatch.context() as patch:
        patch.setattr(st, "get_secret_setting", unreadable)
        search_settings.update(st, engine="tavily", clear_api_key=True)
    assert "OPENAI4S_TAVILY_API_KEY" not in os.environ
    assert search_settings.has_key(st, "tavily") is False
    assert search_settings.project(st)["engines"][0]["api_key_from_env"] is False


def test_a_clear_puts_back_an_export_a_saved_key_overrode(tmp_path, monkeypatch):
    # A saved key overrides an export only until a restart, where the export
    # wins again; a clear leaves what that restart would find.
    import os

    monkeypatch.setenv("OPENAI4S_TAVILY_API_KEY", "tvly-exported")
    st = _store(tmp_path)
    search_settings.set_key(st, "tavily", "tvly-saved")
    assert os.environ["OPENAI4S_TAVILY_API_KEY"] == "tvly-saved"
    search_settings.update(st, engine="tavily", clear_api_key=True)
    assert os.environ["OPENAI4S_TAVILY_API_KEY"] == "tvly-exported"
    tavily = search_settings.project(st)["engines"][0]
    assert tavily["api_key_configured"] is True
    assert tavily["api_key_from_env"] is True


def test_a_clear_keeps_an_export_equal_to_the_stored_key(tmp_path, monkeypatch):
    import os

    monkeypatch.setenv("OPENAI4S_TAVILY_API_KEY", "tvly-same")
    st = _store(tmp_path)
    st.set_secret_setting("tavily_api_key", "tvly-same", scope="search")
    search_settings.load_keys_into_env(st)  # the export wins: nothing mirrored
    search_settings.update(st, engine="tavily", clear_api_key=True)
    assert os.environ["OPENAI4S_TAVILY_API_KEY"] == "tvly-same"
    assert (st.get_secret_setting("tavily_api_key") or "") == ""


def test_clearing_an_injected_key_is_allowed_when_it_is_the_only_engine(
    tmp_path, monkeypatch
):
    # The one-usable-engine rule predicted the clear would make Tavily keyless.
    # Env-broker delete is a no-op, so Tavily would have stayed usable and the
    # refusal hid the "change it on the server" result.
    import os

    from openai4s.security.secret_broker import EnvInjectionBackend, SecretBroker

    monkeypatch.setenv("OPENAI4S_SECRET_ENV", "1")
    monkeypatch.setenv("OPENAI4S_SECRET_SEARCH_TAVILY_API_KEY", "tvly-injected")
    st = _store(tmp_path)
    st._secret_broker = SecretBroker(st, mode="env", backends=[EnvInjectionBackend()])
    search_settings.load_keys_into_env(st)
    search_settings.save(
        st, order=list(webtools.AVAILABLE_SEARCH_ENGINES), enabled=_ONLY_TAVILY
    )
    search_settings.update(st, engine="tavily", clear_api_key=True)
    assert os.environ["OPENAI4S_TAVILY_API_KEY"] == "tvly-injected"
    assert search_settings.has_key(st, "tavily") is True
    assert search_settings.engine_chain(st) == ("tavily",)


def test_an_injected_key_a_clear_cannot_unset_keeps_running(tmp_path, monkeypatch):
    # A clear cannot unset an operator-injected credential (see
    # `Store.set_secret_setting`), so `has_key` keeps finding it; the next
    # search must send it too rather than skip an engine reported usable.
    from openai4s.security.secret_broker import EnvInjectionBackend, SecretBroker

    keys = _answer_from_tavily(monkeypatch)
    monkeypatch.setenv("OPENAI4S_SECRET_ENV", "1")
    monkeypatch.setenv("OPENAI4S_SECRET_SEARCH_TAVILY_API_KEY", "tvly-injected")
    dispatcher = _dispatcher(tmp_path)
    try:
        st = dispatcher.store
        st._secret_broker = SecretBroker(
            st, mode="env", backends=[EnvInjectionBackend()]
        )
        search_settings.load_keys_into_env(st)  # the daemon's start-up
        search_settings.update(st, engine="tavily", clear_api_key=True)
        assert search_settings.has_key(st, "tavily")
        order = list(webtools.AVAILABLE_SEARCH_ENGINES)
        search_settings.save(st, order=order, enabled=_ONLY_TAVILY)
        dispatcher._doubao_search_service = _NoDoubao()
        result = dispatcher._search_web("q")
    finally:
        dispatcher.store.close()
    assert keys == ["tvly-injected"]
    assert result["source"] == "tavily"


def test_an_approved_fallback_starts_at_the_picked_engine(tmp_path, monkeypatch):
    from openai4s.host import search as host_search

    calls = _record_searches(monkeypatch)
    seen = {}

    def confirm(**kwargs):
        seen.update(kwargs)
        return ["you", "builtin"]

    monkeypatch.setattr(host_search, "confirm_quota_fallback", confirm)
    dispatcher = _dispatcher(tmp_path)
    try:
        dispatcher._doubao_search_service = _QuotaDoubao()
        dispatcher._search_web("q")
    finally:
        dispatcher.store.close()
    assert calls == [("you", "builtin")]
    assert seen["delegated"] is False and seen["engines"] == webtools.SEARCH_ENGINES


def test_without_approval_the_quota_error_reaches_the_agent(tmp_path, monkeypatch):
    calls = _record_searches(monkeypatch)
    dispatcher = _dispatcher(tmp_path)
    try:
        dispatcher._doubao_search_service = _QuotaDoubao()
        # No UI channel is attached, so nobody can be asked.
        result = dispatcher("web_search", [{"query": "quota", "num_results": 1}])
    finally:
        dispatcher.store.close()
    assert calls == []
    assert "quota" in result["error"]


# --------------------------------------------------------------------------- #
#  the settings route
# --------------------------------------------------------------------------- #
class _Hub:
    def emitter(self, root_frame_id):
        return lambda event: None

    def broadcast(self, root_frame_id, event):
        return None


@pytest.fixture
def route(tmp_path):
    from openai4s.server import gateway as gateway_mod

    cfg = Config(data_dir=tmp_path, llm=LLMConfig(provider="deepseek", api_key="k"))
    runner = gateway_mod.SessionRunner(cfg, _Hub())
    replies = []
    state = {"body": {}}
    handler = object.__new__(gateway_mod.make_handler(cfg, _Hub(), runner))
    handler._query = lambda: {}
    handler._body = lambda: state["body"]
    handler._json = lambda obj, code=200: replies.append((code, obj))

    def call(method, body=None):
        state["body"] = body or {}
        try:
            handler._api(method, "/search/config")
        except GatewayError as error:
            return error.code, {"error": str(error)}
        return replies[-1]

    try:
        yield call
    finally:
        runner.close()


def test_route_reports_the_list_and_keeps_the_tavily_fields(route):
    status, body = route("GET")
    assert status == 200
    assert body["endpoint"] == "https://api.tavily.com/search"
    assert body["api_key_configured"] is False
    assert body["order"] == [
        "tavily",
        "you",
        "builtin",
        "parallel",
        "specstream",
        "tinyfish",
        "searchapi",
    ]
    assert [e["id"] for e in body["engines"]] == [
        "tavily",
        "you",
        "builtin",
        "parallel",
        "specstream",
        "tinyfish",
        "searchapi",
    ]
    assert body["doubao_configured"] is False


def test_route_saves_a_specstream_key_and_the_engine_becomes_usable(route):
    status, body = route("POST", {"engine": "specstream", "api_key": "ss-route-secret"})
    assert status == 200
    engine = next(e for e in body["engines"] if e["id"] == "specstream")
    assert engine["api_key_configured"] is True
    assert engine["needs_key"] is True
    assert engine["usable"] is False  # saved, but still switched off
    assert "ss-route-secret" not in json.dumps(body)
    status, body = route(
        "PUT",
        {
            "order": [
                "specstream",
                "tavily",
                "you",
                "builtin",
                "parallel",
                "tinyfish",
                "searchapi",
            ],
            "enabled": {
                "tavily": True,
                "you": True,
                "builtin": True,
                "parallel": False,
                "specstream": True,
                "tinyfish": False,
                "searchapi": False,
            },
        },
    )
    assert status == 200 and body["order"][0] == "specstream"
    engine = next(e for e in body["engines"] if e["id"] == "specstream")
    assert engine["usable"] is True


def test_route_refuses_a_search_key_with_a_line_break(route):
    # The broker's own refusal used to escape the route as an unhandled error.
    status, body = route("POST", {"engine": "specstream", "api_key": "ss-A\nB"})
    assert status == 400
    assert "line break" in body["error"]
    assert "ss-A" not in body["error"]


def test_route_saves_order_switches_and_a_you_key(route):
    status, body = route(
        "PUT",
        {
            "order": ["you", "builtin", "tavily"],
            "enabled": {"tavily": False, "you": True, "builtin": True},
        },
    )
    assert status == 200 and body["order"] == [
        "you",
        "builtin",
        "tavily",
        "parallel",
        "specstream",
        "tinyfish",
        "searchapi",
    ]
    status, body = route("POST", {"engine": "you", "api_key": "ydc-route-secret"})
    assert status == 200
    you = next(e for e in body["engines"] if e["id"] == "you")
    assert you["api_key_configured"] is True
    assert "ydc-route-secret" not in json.dumps(body)


def test_route_refuses_switching_everything_off(route):
    status, body = route(
        "PUT",
        {
            "order": ["tavily", "you", "builtin"],
            "enabled": {"tavily": False, "you": False, "builtin": False},
        },
    )
    assert status == 400 and "usable" in body["error"]
    status, body = route("POST", {"engine": "bing", "api_key": "x"})
    assert status == 400


def test_route_primary_is_the_setup_choice(route):
    status, body = route("POST", {"primary": "builtin"})
    assert status == 200
    assert [e["id"] for e in body["engines"] if e["enabled"]] == ["builtin"]


_ORDER = ["tavily", "you", "builtin", "parallel"]


def test_route_an_exported_last_key_is_not_a_refused_removal(route, monkeypatch):
    import os

    monkeypatch.setenv("OPENAI4S_TAVILY_API_KEY", "tvly-exported")
    status, _ = route("PUT", {"order": _ORDER, "enabled": _ONLY_TAVILY})
    assert status == 200
    status, body = route("POST", {"engine": "tavily", "clear_api_key": True})
    assert status == 200
    tavily = next(e for e in body["engines"] if e["id"] == "tavily")
    assert tavily["api_key_configured"] is True
    assert tavily["api_key_from_env"] is True
    assert os.environ["OPENAI4S_TAVILY_API_KEY"] == "tvly-exported"


def test_route_refuses_removing_the_key_the_last_usable_engine_needs(route):
    route("POST", {"engine": "tavily", "api_key": "tvly-route"})
    status, _ = route("PUT", {"order": _ORDER, "enabled": _ONLY_TAVILY})
    assert status == 200
    # Held to the rule that keeps Tavily's switch on: the user switches
    # another engine on first, rather than every search coming back empty.
    status, body = route("POST", {"engine": "tavily", "clear_api_key": True})
    assert status == 400 and "switch another engine on first" in body["error"]
    _, body = route("GET")
    assert body["api_key_configured"] is True
    status, _ = route(
        "PUT", {"order": _ORDER, "enabled": {**_ONLY_TAVILY, "builtin": True}}
    )
    assert status == 200
    status, body = route("POST", {"engine": "tavily", "clear_api_key": True})
    assert status == 200 and body["api_key_configured"] is False


def test_route_refuses_removing_specstreams_key_as_the_last_usable_engine(route):
    # SpecStream needs its key as Tavily does, so removing it while it is the
    # only usable engine is refused the same way.
    only_specstream = {**_ONLY_TAVILY, "tavily": False, "specstream": True}
    order = list(webtools.AVAILABLE_SEARCH_ENGINES)
    route("POST", {"engine": "specstream", "api_key": "ss-route"})
    status, _ = route("PUT", {"order": order, "enabled": only_specstream})
    assert status == 200
    status, body = route("POST", {"engine": "specstream", "clear_api_key": True})
    assert status == 400 and "switch another engine on first" in body["error"]
    _, body = route("GET")
    specstream = next(e for e in body["engines"] if e["id"] == "specstream")
    assert specstream["api_key_configured"] is True


def test_route_a_refused_write_changes_nothing(route):
    import os

    route("POST", {"engine": "tavily", "api_key": "tvly-route"})
    _, before = route("GET")
    bad_order = {"order": ["tavily"], "enabled": {"tavily": True}}
    # The key used to be cleared, or stored, before the order was refused.
    status, _ = route("POST", {"engine": "tavily", "clear_api_key": True, **bad_order})
    assert status == 400
    status, _ = route("POST", {"engine": "you", "api_key": "ydc-new", **bad_order})
    assert status == 400
    _, after = route("GET")
    assert after == before
    assert "YDC_API_KEY" not in os.environ


def test_route_refuses_a_key_that_is_not_one_line_of_text(route):
    import os

    # The broker's refusal of a line break, and `.strip()` on a number, used to
    # escape the route as unhandled errors instead of a 400.
    for bad in ("tvly-A\nB", "tvly-A\rB", "tvly-A\x00B", 12345):
        status, body = route("POST", {"engine": "tavily", "api_key": bad})
        assert status == 400, bad
        assert "tvly-A" not in body["error"]
    _, body = route("GET")
    assert body["api_key_configured"] is False
    assert "OPENAI4S_TAVILY_API_KEY" not in os.environ


# --------------------------------------------------------------------------- #
#  openai4s init
# --------------------------------------------------------------------------- #
def _init(tmp_path, monkeypatch, stdin, **flags):
    import importlib
    import io
    from types import SimpleNamespace

    from openai4s.llm import PROVIDERS
    from openai4s.onboarding import OnboardingService

    main = importlib.import_module("openai4s.cli.main")
    cfg = Config(
        data_dir=tmp_path, llm=LLMConfig(provider="openai_responses", api_key="k")
    )
    st = get_store(cfg.db_path)
    monkeypatch.setattr(
        main, "_onboarding_service", lambda: (OnboardingService(cfg, st, PROVIDERS), st)
    )
    monkeypatch.setattr(main.sys, "stdin", io.StringIO(stdin))
    args = SimpleNamespace(
        provider="openai_responses",
        model=None,
        base_url=None,
        non_interactive=True,
        api_key_stdin=False,
        clear_api_key=False,
        search=None,
        search_key_stdin=False,
        json=True,
    )
    for name, value in flags.items():
        setattr(args, name, value)
    return main.cmd_init(args)


def test_init_makes_the_search_choice_without_echoing_the_key(
    tmp_path, monkeypatch, capsys
):
    code = _init(
        tmp_path,
        monkeypatch,
        "tvly-cli-secret\n",
        search="tavily",
        search_key_stdin=True,
    )
    captured = capsys.readouterr()
    assert code == 0, captured.err
    payload = json.loads(captured.out)
    assert payload["search"]["order"][0] == "tavily"
    assert payload["search"]["engines"][0]["usable"] is True
    assert "tvly-cli-secret" not in captured.out + captured.err


def test_init_refuses_two_keys_on_one_stdin(tmp_path, monkeypatch, capsys):
    code = _init(
        tmp_path,
        monkeypatch,
        "a\nb\n",
        api_key_stdin=True,
        search="you",
        search_key_stdin=True,
    )
    assert code == 1
    assert "one key per run" in capsys.readouterr().err


def test_tinyfish_counts_only_with_a_key_and_mirrors_it(tmp_path):
    import os

    st = _store(tmp_path)
    only_tinyfish = {
        "tavily": False,
        "you": False,
        "builtin": False,
        "parallel": False,
        "specstream": False,
        "tinyfish": True,
        "searchapi": False,
    }
    order = list(webtools.AVAILABLE_SEARCH_ENGINES)
    with pytest.raises(search_settings.SearchSettingsError, match="TinyFish"):
        search_settings.save(st, order=order, enabled=only_tinyfish)
    # Not a first-run choice, as in the wizard and `openai4s init --search`:
    # it is set up from Settings → Network, and nothing is stored here.
    assert "tinyfish" not in search_settings.SETUP_CHOICES
    with pytest.raises(search_settings.SearchSettingsError, match="must be one of"):
        search_settings.apply_setup_choice(st, "tinyfish", "tf-secret-value")
    assert not search_settings.has_key(st, "tinyfish")
    search_settings.set_key(st, "tinyfish", "tf-secret-value")
    assert os.environ["TINYFISH_API_KEY"] == "tf-secret-value"
    search_settings.choose_primary(st, "tinyfish")
    view = search_settings.project(st)
    assert view["order"][0] == "tinyfish"
    assert "tf-secret-value" not in json.dumps(view)
    engine = next(e for e in view["engines"] if e["id"] == "tinyfish")
    assert engine["needs_key"] is True
    assert engine["usable"] is True
    assert engine["endpoint"] == "https://api.search.tinyfish.ai"
    search_settings.save(st, order=order, enabled=only_tinyfish)
    assert search_settings.engine_chain(st) == ("tinyfish",)


def test_a_keyless_tinyfish_is_not_offered_on_the_quota_card(tmp_path):
    st = _store(tmp_path)
    broker = _Broker()
    assert _confirm(st, broker, engines=("tinyfish", "builtin")) is None
    assert [c["id"] for c in broker.gates[0]["choices"]] == ["builtin"]
    search_settings.set_key(st, "tinyfish", "tf-test")
    broker = _Broker()
    _confirm(st, broker, engines=("tinyfish", "builtin"))
    assert [c["id"] for c in broker.gates[0]["choices"]] == ["tinyfish", "builtin"]


def test_route_saves_a_tinyfish_key_and_the_engine_becomes_usable(route):
    status, body = route("POST", {"engine": "tinyfish", "api_key": "tf-route-secret"})
    assert status == 200
    engine = next(e for e in body["engines"] if e["id"] == "tinyfish")
    assert engine["api_key_configured"] is True
    assert engine["needs_key"] is True
    assert engine["usable"] is False  # saved, but still switched off
    assert "tf-route-secret" not in json.dumps(body)
    status, body = route(
        "PUT",
        {
            "order": [
                "tinyfish",
                "tavily",
                "you",
                "builtin",
                "parallel",
                "specstream",
                "searchapi",
            ],
            "enabled": {
                "tavily": True,
                "you": True,
                "builtin": True,
                "parallel": False,
                "specstream": False,
                "tinyfish": True,
                "searchapi": False,
            },
        },
    )
    assert status == 200 and body["order"][0] == "tinyfish"
    engine = next(e for e in body["engines"] if e["id"] == "tinyfish")
    assert engine["usable"] is True


def test_route_refuses_removing_tinyfish_key_as_the_last_usable_engine(route):
    # TinyFish needs its key as Tavily does, so removing it while it is the
    # only usable engine is refused the same way.
    only_tinyfish = {**_ONLY_TAVILY, "tavily": False, "tinyfish": True}
    order = list(webtools.AVAILABLE_SEARCH_ENGINES)
    route("POST", {"engine": "tinyfish", "api_key": "tf-route"})
    status, _ = route("PUT", {"order": order, "enabled": only_tinyfish})
    assert status == 200
    status, body = route("POST", {"engine": "tinyfish", "clear_api_key": True})
    assert status == 400 and "switch another engine on first" in body["error"]
    _, body = route("GET")
    tinyfish = next(e for e in body["engines"] if e["id"] == "tinyfish")
    assert tinyfish["api_key_configured"] is True


def test_searchapi_counts_only_with_a_key_and_mirrors_it(tmp_path):
    import os

    st = _store(tmp_path)
    only_searchapi = {
        "tavily": False,
        "you": False,
        "builtin": False,
        "parallel": False,
        "specstream": False,
        "tinyfish": False,
        "searchapi": True,
    }
    order = list(webtools.AVAILABLE_SEARCH_ENGINES)
    with pytest.raises(search_settings.SearchSettingsError, match="SearchApi"):
        search_settings.save(st, order=order, enabled=only_searchapi)
    # Not a first-run choice, as in the wizard and `openai4s init --search`:
    # it is set up from Settings → Network, and nothing is stored here.
    assert "searchapi" not in search_settings.SETUP_CHOICES
    with pytest.raises(search_settings.SearchSettingsError, match="must be one of"):
        search_settings.apply_setup_choice(st, "searchapi", "sa-secret-value")
    assert not search_settings.has_key(st, "searchapi")
    search_settings.set_key(st, "searchapi", "sa-secret-value")
    assert os.environ["SEARCHAPI_API_KEY"] == "sa-secret-value"
    search_settings.choose_primary(st, "searchapi")
    view = search_settings.project(st)
    assert view["order"][0] == "searchapi"
    assert "sa-secret-value" not in json.dumps(view)
    engine = next(e for e in view["engines"] if e["id"] == "searchapi")
    assert engine["needs_key"] is True
    assert engine["usable"] is True
    assert engine["endpoint"] == "https://www.searchapi.io/api/v1/search"
    search_settings.save(st, order=order, enabled=only_searchapi)
    assert search_settings.engine_chain(st) == ("searchapi",)


def test_a_keyless_searchapi_is_not_offered_on_the_quota_card(tmp_path):
    st = _store(tmp_path)
    broker = _Broker()
    assert _confirm(st, broker, engines=("searchapi", "builtin")) is None
    assert [c["id"] for c in broker.gates[0]["choices"]] == ["builtin"]
    search_settings.set_key(st, "searchapi", "sa-test")
    broker = _Broker()
    _confirm(st, broker, engines=("searchapi", "builtin"))
    assert [c["id"] for c in broker.gates[0]["choices"]] == ["searchapi", "builtin"]


def test_route_saves_a_searchapi_key_and_the_engine_becomes_usable(route):
    status, body = route("POST", {"engine": "searchapi", "api_key": "sa-route-secret"})
    assert status == 200
    engine = next(e for e in body["engines"] if e["id"] == "searchapi")
    assert engine["api_key_configured"] is True
    assert engine["needs_key"] is True
    assert engine["usable"] is False  # saved, but still switched off
    assert "sa-route-secret" not in json.dumps(body)
    status, body = route(
        "PUT",
        {
            "order": [
                "searchapi",
                "tavily",
                "you",
                "builtin",
                "parallel",
                "specstream",
                "tinyfish",
            ],
            "enabled": {
                "tavily": True,
                "you": True,
                "builtin": True,
                "parallel": False,
                "specstream": False,
                "tinyfish": False,
                "searchapi": True,
            },
        },
    )
    assert status == 200 and body["order"][0] == "searchapi"
    engine = next(e for e in body["engines"] if e["id"] == "searchapi")
    assert engine["usable"] is True


def test_route_refuses_removing_searchapi_key_as_the_last_usable_engine(route):
    # SearchApi needs its key as Tavily does, so removing it while it is the
    # only usable engine is refused the same way.
    only_searchapi = {**_ONLY_TAVILY, "tavily": False, "searchapi": True}
    order = list(webtools.AVAILABLE_SEARCH_ENGINES)
    route("POST", {"engine": "searchapi", "api_key": "sa-route"})
    status, _ = route("PUT", {"order": order, "enabled": only_searchapi})
    assert status == 200
    status, body = route("POST", {"engine": "searchapi", "clear_api_key": True})
    assert status == 400 and "switch another engine on first" in body["error"]
    _, body = route("GET")
    searchapi = next(e for e in body["engines"] if e["id"] == "searchapi")
    assert searchapi["api_key_configured"] is True
