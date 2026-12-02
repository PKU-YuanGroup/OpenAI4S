"""G-8: `openai4s url` hands out a single-use, three-minute sign-in link.

It printed `/?token=<access token>`: the daemon's long-lived credential, the
same after every restart, traded by a browser for a 30-day cookie. Now the CLI
asks the running daemon for a code over an authenticated local call and prints
`/signin?code=<code>`. The landing page consumes the code only on an explicit
Sign in POST. The long-lived token keeps working for API clients and the
`/?token=` bootstrap (`openai4s url --token`).

Threats covered here, each with its own test: replay, prefetch, brute force,
timing, cross-origin redemption, minting without the token.
"""

from __future__ import annotations

import http.client
import importlib
import json
import socket
import threading
from types import SimpleNamespace

import pytest

from openai4s.config import Config
from openai4s.server import local_auth, signin_codes
from openai4s.server.signin_codes import INVALID, OK, THROTTLED, SignInCodes


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


# --------------------------------------------------------------------------
# the code store
# --------------------------------------------------------------------------


def test_a_code_works_once():  # replay
    store = SignInCodes()
    code = store.mint()["code"]
    assert signin_codes.well_formed(code)
    assert store.redeem(code) == OK
    assert store.redeem(code) == INVALID


def test_a_code_expires_after_three_minutes():
    clock = _Clock()
    store = SignInCodes(clock=clock)
    minted = store.mint()
    assert minted["expires_in"] == 180
    clock.now += 179
    late = store.mint()["code"]
    assert store.redeem(minted["code"]) == OK
    clock.now += 181
    assert store.redeem(late) == INVALID
    assert store.outstanding() == 0


def test_brute_force_is_throttled_even_for_a_valid_code():
    clock = _Clock()
    store = SignInCodes(clock=clock)
    good = store.mint()["code"]
    for index in range(signin_codes.MAX_FAILURES):
        assert store.redeem("x" * 43 + str(index)[:1]) == INVALID
    assert store.redeem(good) == THROTTLED


def test_throttle_lifts_after_the_window():
    clock = _Clock()
    store = SignInCodes(clock=clock, ttl_s=600)
    good = store.mint()["code"]
    for _ in range(signin_codes.MAX_FAILURES):
        store.redeem("bad")
    assert store.redeem(good) == THROTTLED
    clock.now += signin_codes.FAILURE_WINDOW_S + 1
    assert store.redeem(good) == OK


def test_codes_are_kept_only_as_digests():  # timing / memory disclosure
    store = SignInCodes()
    code = store.mint()["code"]
    assert code not in repr(store._codes)
    assert all(len(key) == 64 for key in store._codes)


@pytest.mark.parametrize("bad", ["", "short", "a" * 43 + "!", None, 123, "a" * 65])
def test_a_malformed_code_is_refused_by_shape(bad):
    assert SignInCodes().redeem(bad) == INVALID


def test_outstanding_codes_are_bounded():
    store = SignInCodes()
    first = store.mint()["code"]
    for _ in range(signin_codes.MAX_OUTSTANDING):
        store.mint()
    assert store.outstanding() == signin_codes.MAX_OUTSTANDING
    assert store.redeem(first) == INVALID  # the oldest was dropped


def test_team_mode_mints_nothing():
    sent = {}
    handler = SimpleNamespace(
        _json=lambda body, status=200: sent.update(body=body, status=status)
    )
    signin_codes.respond_mint(handler, method="POST", team_mode=True)
    assert sent["status"] == 409 and sent["body"]["code"] == "team_mode"


# --------------------------------------------------------------------------
# over the wire, against a real gateway
# --------------------------------------------------------------------------


@pytest.fixture
def daemon(tmp_path, monkeypatch):
    from openai4s.server import gateway

    monkeypatch.setattr(gateway, "_seed_demo_session", lambda *a, **k: None)
    monkeypatch.setattr(signin_codes, "_CODES", SignInCodes())
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    cfg = Config(data_dir=tmp_path, host="127.0.0.1", port=port)
    httpd = gateway.build_app_server(cfg)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    token = local_auth.read_token(tmp_path)
    try:
        yield SimpleNamespace(cfg=cfg, port=port, token=token)
    finally:
        httpd.shutdown()
        httpd.server_close()


def _request(daemon, method, path, *, body=None, headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", daemon.port, timeout=10)
    try:
        conn.request(
            method,
            path,
            body=body,
            headers={"Host": f"127.0.0.1:{daemon.port}", **(headers or {})},
        )
        response = conn.getresponse()
        return response.status, dict(response.getheaders()), response.read()
    finally:
        conn.close()


def _mint(daemon) -> str:
    status, _h, body = _request(
        daemon,
        "POST",
        "/api/v1/auth/signin-code",
        body=b"{}",
        headers={
            local_auth.TOKEN_HEADER: daemon.token,
            "Content-Type": "application/json",
        },
    )
    assert status == 200, body
    payload = json.loads(body)
    assert payload["path"] == f"/signin?code={payload['code']}"
    assert payload["expires_in"] == 180
    return payload["code"]


def _post_code(daemon, code, **headers):
    return _request(
        daemon,
        "POST",
        "/signin",
        body=f"code={code}".encode(),
        headers={"Content-Type": "application/x-www-form-urlencoded", **headers},
    )


def test_minting_needs_the_access_token(daemon):
    status, _h, _b = _request(daemon, "POST", "/api/v1/auth/signin-code", body=b"{}")
    assert status == 401


def test_prefetch_cannot_burn_the_code(daemon):
    code = _mint(daemon)
    for _ in range(3):  # a chat preview, a mail scanner, a preloader
        status, headers, body = _request(daemon, "GET", f"/signin?code={code}")
        assert status == 200
        assert b"<form method=post action=/signin>" in body
        assert b"Set-Cookie" not in json.dumps(headers).encode()
    status, headers, _b = _post_code(daemon, code)
    assert status == 303 and headers["Location"] == "/"


def test_the_post_signs_the_browser_in_once(daemon):
    code = _mint(daemon)
    status, headers, _b = _post_code(daemon, code)
    assert status == 303
    cookie = headers["Set-Cookie"]
    assert cookie.startswith(f"os_token={daemon.token};") and "HttpOnly" in cookie
    signed_in, _h, _b = _request(
        daemon, "GET", "/api/v1/frames", headers={"Cookie": cookie.split(";")[0]}
    )
    assert signed_in == 200
    replay, _h, body = _post_code(daemon, code)
    assert replay == 400 and b"no longer works" in body


def test_the_page_lets_a_browser_send_its_real_origin(daemon):
    """Under `Referrer-Policy: no-referrer` a browser sends `Origin: null` on
    the form's own POST, and the cross-origin check refused every real
    sign-in (found by clicking the button in a browser; header-level tests
    without an Origin passed)."""
    code = _mint(daemon)
    _status, headers, body = _request(daemon, "GET", f"/signin?code={code}")
    assert "no-referrer" not in headers.get("Referrer-Policy", "")
    assert b"no-referrer" not in body
    origin = f"http://127.0.0.1:{daemon.port}"
    assert _post_code(daemon, code, Origin=origin)[0] == 303
    assert _post_code(daemon, _mint(daemon), Origin="null")[0] == 403


def test_a_cross_origin_post_is_refused_and_does_not_spend_the_code(daemon):
    code = _mint(daemon)
    status, headers, _b = _post_code(daemon, code, Origin="http://evil.example")
    assert status == 403 and "Set-Cookie" not in headers
    assert _post_code(daemon, code)[0] == 303


def test_brute_force_over_the_wire_is_throttled(daemon):
    code = _mint(daemon)
    for _ in range(signin_codes.MAX_FAILURES):
        assert _post_code(daemon, "A" * 43)[0] == 400
    assert _post_code(daemon, code)[0] == 429


def test_the_long_lived_bootstrap_still_works(daemon):
    status, headers, _b = _request(daemon, "GET", f"/?token={daemon.token}")
    assert status == 303 and headers["Set-Cookie"].startswith("os_token=")


def test_openai4s_url_prints_a_single_use_link_from_the_daemon(
    daemon, monkeypatch, capsys
):
    cli = importlib.import_module("openai4s.cli.main")
    monkeypatch.setattr(cli, "get_config", lambda **_: daemon.cfg)
    monkeypatch.setattr(cli, "_read_pid", lambda _cfg: 4321)
    monkeypatch.setattr(cli, "_daemon_alive", lambda _cfg, _pid: True)
    monkeypatch.setattr(cli, "_live_endpoint", lambda _cfg: ("127.0.0.1", daemon.port))
    monkeypatch.setattr(cli, "_live_team_mode", lambda _cfg: False)

    assert cli.main(["url"]) == 0
    out = capsys.readouterr()
    link = out.out.strip()
    prefix = f"http://127.0.0.1:{daemon.port}/signin?code="
    assert link.startswith(prefix)
    assert daemon.token not in out.out + out.err
    assert "one sign-in, within 3 minutes" in " ".join(out.err.split())
    assert _post_code(daemon, link[len(prefix) :])[0] == 303

    assert cli.main(["url", "--token"]) == 0
    assert capsys.readouterr().out.strip().endswith(f"/?token={daemon.token}")
