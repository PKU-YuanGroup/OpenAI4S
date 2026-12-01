"""G-26: proxy, conda channel alias and PyPI index set on Settings -> Network.

Package installs only passed through ``HTTP(S)_PROXY`` and ``PIP_*`` /
``UV_*`` from the server's environment, and there was no conda mirror at
all. The page now saves three validated URLs that installs receive; a URL
with credentials is refused, and a variable the server already sets wins.
"""

from __future__ import annotations

import pytest

from openai4s import egress, network_prefs
from openai4s.config import Config, LLMConfig
from openai4s.kernel import preinstall
from openai4s.server import gateway as gateway_mod
from openai4s.server.errors import GatewayError
from openai4s.store import get_store

_NAMES = (
    "HTTPS_PROXY",
    "HTTP_PROXY",
    "https_proxy",
    "http_proxy",
    "PIP_INDEX_URL",
    "UV_INDEX_URL",
    "UV_DEFAULT_INDEX",
    "CONDA_CHANNEL_ALIAS",
)


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for name in _NAMES:
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def store(tmp_path):
    st = get_store(Config(data_dir=tmp_path).db_path)
    egress.attach_settings_store(st)
    yield st
    egress.attach_settings_store(None)


@pytest.mark.parametrize(
    "value",
    [
        "https://pypi.tuna.tsinghua.edu.cn/simple",
        "http://proxy.lab.example:3128",
        "https://[2001:db8::1]:8443/anaconda",
    ],
)
def test_an_http_url_with_a_host_is_accepted(value):
    assert network_prefs.validate_url("proxy_url", value) == value


@pytest.mark.parametrize(
    "value, code",
    [
        ("http://user:secret@proxy.example:3128", "credentials_in_url"),
        ("https://token@mirror.example/simple", "credentials_in_url"),
        ("https://:pw@mirror.example/simple", "credentials_in_url"),
        ("socks5://proxy.example:1080", "invalid_network_url"),
        ("file:///etc/passwd", "invalid_network_url"),
        ("ftp://mirror.example/", "invalid_network_url"),
        ("https://", "invalid_network_url"),
        ("mirror.example/simple", "invalid_network_url"),
        ("https://mirror.example/a b", "invalid_network_url"),
        ("https://mirror.example/\nx", "invalid_network_url"),
        ("https://mirror.example:99999/", "invalid_network_url"),
        ("https://mirror.example/" + "a" * 2100, "invalid_network_url"),
        (42, "invalid_network_url"),
    ],
)
def test_a_url_that_is_not_plain_http_or_carries_credentials_is_refused(value, code):
    with pytest.raises(network_prefs.NetworkPrefError) as refused:
        network_prefs.validate_url("proxy_url", value)
    assert refused.value.code == code
    if code == "credentials_in_url":
        assert "secret store" in str(refused.value)
        # The refusal never repeats the credential.
        assert "secret@" not in str(refused.value)


def test_installs_receive_the_saved_values(store):
    network_prefs.update(
        store,
        {
            "proxy_url": "http://proxy.lab.example:3128",
            "pypi_index_url": "https://pypi.mirror.example/simple",
            "conda_channel_alias": "https://conda.mirror.example/anaconda",
        },
    )
    env, workdir = preinstall._install_environment(None)
    try:
        assert (
            env["HTTPS_PROXY"] == env["http_proxy"] == "http://proxy.lab.example:3128"
        )
        assert env["PIP_INDEX_URL"] == "https://pypi.mirror.example/simple"
        assert env["UV_INDEX_URL"] == "https://pypi.mirror.example/simple"
        assert env["CONDA_CHANNEL_ALIAS"] == "https://conda.mirror.example/anaconda"
    finally:
        import shutil

        shutil.rmtree(workdir, ignore_errors=True)


def test_a_server_variable_wins_and_is_reported(store, monkeypatch):
    network_prefs.update(
        store, {"pypi_index_url": "https://pypi.mirror.example/simple"}
    )
    monkeypatch.setenv("PIP_INDEX_URL", "https://operator.example/simple")
    overrides = network_prefs.install_env_overrides()
    assert "PIP_INDEX_URL" not in overrides and "UV_INDEX_URL" not in overrides
    assert network_prefs.state()["env_overrides"] == {"pypi_index_url": "PIP_INDEX_URL"}
    env, workdir = preinstall._install_environment(None)
    try:
        assert env["PIP_INDEX_URL"] == "https://operator.example/simple"
    finally:
        import shutil

        shutil.rmtree(workdir, ignore_errors=True)


def test_nothing_saved_adds_nothing(store):
    assert network_prefs.install_env_overrides() == {}
    # A value written behind the page's back that it would refuse is not used.
    store.set_setting(network_prefs.PROXY_URL, "http://u:p@proxy.example:1")
    assert network_prefs.install_env_overrides() == {}
    assert network_prefs.read()["proxy_url"] == ""


def test_an_empty_value_clears_the_setting(store):
    network_prefs.update(store, {"proxy_url": "http://proxy.example:3128"})
    network_prefs.update(store, {"proxy_url": ""})
    assert store.get_setting(network_prefs.PROXY_URL) is None
    assert network_prefs.install_env_overrides() == {}


def _handler(tmp_path):
    config = Config(
        data_dir=tmp_path, llm=LLMConfig(provider="deepseek", api_key="test-key")
    )

    class _Hub:
        def emitter(self, root_frame_id):
            return lambda event: None

        def broadcast(self, root_frame_id, event):
            return None

        def has_subscriber(self, root_frame_id):
            return False

        def drop_frame(self, root_frame_id):
            return None

    hub = _Hub()
    runner = gateway_mod.SessionRunner(config, hub, start_idle_sweeper=False)
    return runner, object.__new__(gateway_mod.make_handler(config, hub, runner))


def _call(handler, method, path, *, body=None):
    replies: list[tuple] = []
    handler._query = lambda: {}
    handler._body = lambda: body if body is not None else {}
    handler._json = lambda value, code=200: replies.append((code, value))
    handler._api(method, path)
    return replies[-1]


def test_the_route_saves_and_reports_them(tmp_path, monkeypatch):
    monkeypatch.delenv("OPENAI4S_EGRESS", raising=False)
    runner, handler = _handler(tmp_path)
    code, body = _call(
        handler,
        "PUT",
        "/network/settings",
        body={"pypi_index_url": "https://pypi.mirror.example/simple"},
    )
    assert code == 200
    assert body["install"]["pypi_index_url"] == "https://pypi.mirror.example/simple"
    assert body["install"]["proxy_url"] == ""
    assert body["install"]["env_overrides"] == {}
    assert runner.store.get_setting(network_prefs.PYPI_INDEX_URL) == (
        "https://pypi.mirror.example/simple"
    )


def test_the_route_saves_nothing_when_one_field_is_refused(tmp_path, monkeypatch):
    monkeypatch.delenv("OPENAI4S_EGRESS", raising=False)
    runner, handler = _handler(tmp_path)
    with pytest.raises(GatewayError) as refused:
        _call(
            handler,
            "PUT",
            "/network/settings",
            body={
                "egress_mode": "allowlist",
                "pypi_index_url": "https://pypi.mirror.example/simple",
                "proxy_url": "http://me:pw@proxy.example:3128",
            },
        )
    assert refused.value.code == 400
    assert refused.value.error_code == "credentials_in_url"
    assert "pw@" not in refused.value.message
    assert runner.store.get_setting(network_prefs.PYPI_INDEX_URL) is None
    assert runner.store.get_setting(egress.EGRESS_MODE_SETTING) is None
