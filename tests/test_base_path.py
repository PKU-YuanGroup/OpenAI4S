"""G-10 (server half): serving under a sub-path with ``OPENAI4S_BASE_PATH``.

Unset, nothing changes: the same requests answer byte-for-byte as before (the
default path is tested as hard as the prefixed one). Set, the prefix comes off
*before* the Host allowlist, the Origin/CSRF guard and the token gate, cookies
are scoped to the base, redirects carry it, and the bare base redirects to
``<base>/``. Nothing here may loosen a Host or Origin check.
"""

from __future__ import annotations

import io
import json

import pytest

from openai4s.config import Config, LLMConfig
from openai4s.server import base_path
from openai4s.server import gateway as gateway_mod
from openai4s.server import local_auth

# --------------------------------------------------------------- unit level


@pytest.mark.parametrize(
    "raw,expected",
    [
        (None, ""),
        ("", ""),
        ("/", ""),
        ("/bio", "/bio"),
        ("/bio/", "/bio"),
        (" /lab/openai4s/ ", "/lab/openai4s"),
        ("/a.b_c~d-e", "/a.b_c~d-e"),
    ],
)
def test_normalize_accepts_plain_prefixes(raw, expected):
    assert base_path.normalize(raw) == expected


@pytest.mark.parametrize(
    "raw",
    ["bio", "/bio/../etc", "/./bio", "/bio//x", "/bi o", "/bio%2f", "/bio?x", "/bio#x"],
)
def test_normalize_refuses_anything_else(raw):
    with pytest.raises(ValueError):
        base_path.normalize(raw)


def test_strip_and_redirect():
    assert base_path.strip("/bio/api/v1/x", "/bio") == ("/api/v1/x", False)
    assert base_path.strip("/bio/", "/bio") == ("/", False)
    assert base_path.strip("/bio", "/bio") == ("/bio", True)
    # A proxy that stripped the prefix itself, and a look-alike prefix.
    assert base_path.strip("/api/v1/x", "/bio") == ("/api/v1/x", False)
    assert base_path.strip("/biology/x", "/bio") == ("/biology/x", False)
    assert base_path.strip("/bio/x", "") == ("/bio/x", False)


def test_cookies_and_locations_are_scoped_only_when_set():
    cookie = "os_token=t; Path=/; HttpOnly; SameSite=Strict; Max-Age=60"
    assert base_path.scope_cookie(cookie, "") == cookie
    assert base_path.scope_cookie(cookie, "/bio") == (
        "os_token=t; Path=/bio; HttpOnly; SameSite=Strict; Max-Age=60"
    )
    assert base_path.prefix_location("/", "") == "/"
    assert base_path.prefix_location("/", "/bio") == "/bio/"
    assert base_path.prefix_location("/login?next=/x", "/bio") == "/bio/login?next=/x"
    assert base_path.prefix_location("/bio/x", "/bio") == "/bio/x"
    # Never rewrites a network-path or absolute URL.
    assert base_path.prefix_location("//evil.example/", "/bio") == "//evil.example/"
    assert base_path.prefix_location("https://x/", "/bio") == "https://x/"
    assert base_path.scope_headers(
        {"Set-Cookie": cookie, "Location": "/", "X": "/"}, "/bio"
    ) == {
        "Set-Cookie": cookie.replace("Path=/;", "Path=/bio;"),
        "Location": "/bio/",
        "X": "/",
    }


# ------------------------------------------------------------ through the gateway


class _Hub:
    def emitter(self, root_frame_id):
        return lambda event: None

    def broadcast(self, root_frame_id, event):
        return None

    def has_subscriber(self, root_frame_id):
        return False

    def drop_frame(self, root_frame_id):
        return None


def _handler_factory(tmp_path, monkeypatch, base: str | None):
    if base is None:
        monkeypatch.delenv(base_path.ENV, raising=False)
    else:
        monkeypatch.setenv(base_path.ENV, base)
    cfg = Config(
        data_dir=tmp_path,
        llm=LLMConfig(provider="deepseek", api_key="test-key"),
        max_turns=1,
    )
    runner = gateway_mod.SessionRunner(cfg, _Hub(), start_idle_sweeper=False)
    handler_class = gateway_mod.make_handler(cfg, _Hub(), runner)
    token = local_auth.read_token(tmp_path) or ""
    host = f"127.0.0.1:{cfg.port}"

    def call(method, path, *, headers=None, auth=True):
        handler = object.__new__(handler_class)
        status: dict = {"headers": []}
        handler.send_response = lambda code, message=None: status.update(code=code)
        handler.send_header = lambda k, v: status["headers"].append((k, v))
        handler.end_headers = lambda: None
        handler.wfile = io.BytesIO()
        handler.rfile = io.BytesIO(b"")
        handler.command = method
        handler.path = path
        handler.request_version = "HTTP/1.1"
        sent = {"Host": host, "Content-Length": "0"}
        if auth:
            sent[local_auth.TOKEN_HEADER] = token
        sent.update(headers or {})
        handler.headers = sent
        handler._route(method)
        raw = handler.wfile.getvalue()
        try:
            status["body"] = json.loads(raw) if raw else None
        except ValueError:
            status["body"] = raw
        status["h"] = {k.lower(): v for k, v in status["headers"]}
        return status

    return call, runner, token


def _frames(sent: dict) -> bool:
    """The API's own session list answered (not the SPA shell)."""
    body = sent.get("body")
    return sent["code"] == 200 and isinstance(body, dict) and "frames" in body


@pytest.fixture
def default_api(tmp_path, monkeypatch):
    call, runner, token = _handler_factory(tmp_path, monkeypatch, None)
    yield call, token
    runner.close()


@pytest.fixture
def bio_api(tmp_path, monkeypatch):
    call, runner, token = _handler_factory(tmp_path, monkeypatch, "/bio")
    yield call, token
    runner.close()


def test_unset_changes_nothing(default_api):
    call, token = default_api
    assert _frames(call("GET", "/api/v1/frames?limit=1"))
    # A prefixed path is just another page path (the shell), not the API.
    assert not _frames(call("GET", "/bio/api/v1/frames?limit=1"))
    boot = call("GET", f"/?token={token}", auth=False)
    assert boot["code"] == 303
    assert boot["h"]["location"] == "/"
    assert "Path=/;" in boot["h"]["set-cookie"]


def test_the_prefix_comes_off_and_the_stripped_form_still_works(bio_api):
    call, _token = bio_api
    assert _frames(call("GET", "/bio/api/v1/frames?limit=1"))
    # A proxy that already stripped /bio forwards the bare path.
    assert _frames(call("GET", "/api/v1/frames?limit=1"))
    # A look-alike prefix is not the base.
    assert not _frames(call("GET", "/biology/api/v1/frames?limit=1"))


def test_the_bare_base_redirects_without_echoing_a_credential(bio_api):
    call, token = bio_api
    sent = call("GET", f"/bio?token={token}")
    assert sent["code"] == 308
    assert sent["h"]["location"] == "/bio/"


def test_sign_in_cookie_and_redirect_carry_the_base(bio_api):
    call, token = bio_api
    boot = call("GET", f"/bio/?token={token}", auth=False)
    assert boot["code"] == 303
    assert boot["h"]["location"] == "/bio/"
    assert "Path=/bio;" in boot["h"]["set-cookie"]
    assert "Path=/;" not in boot["h"]["set-cookie"]


def test_the_host_allowlist_still_applies_under_the_base(bio_api):
    call, _token = bio_api
    sent = call("GET", "/bio/api/v1/frames", headers={"Host": "rebound.example:8760"})
    assert sent["code"] == 403
    assert sent["body"]["error"] == "host not allowed"


def test_the_origin_guard_still_applies_under_the_base(bio_api):
    call, _token = bio_api
    foreign = {"Origin": "http://evil.example"}
    post = call("POST", "/bio/api/v1/frames", headers=foreign)
    assert post["code"] == 403
    assert post["body"]["error"] == "cross-origin request refused"
    # The WebSocket upgrade under the base is the API socket and is guarded too.
    ws = call("GET", "/bio/api/v1/ws", headers=foreign)
    assert ws["code"] == 403
    assert ws["body"]["error"] == "cross-origin request refused"


def test_the_token_gate_still_applies_under_the_base(bio_api):
    call, _token = bio_api
    sent = call("GET", "/bio/api/v1/frames", auth=False)
    assert sent["code"] == 401


def test_a_bad_base_path_stops_the_daemon_at_start(tmp_path, monkeypatch):
    with pytest.raises(ValueError):
        _handler_factory(tmp_path, monkeypatch, "/bio/../x")
