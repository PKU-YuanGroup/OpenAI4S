"""G-10: under a base path, the cookie scoped to the base is the one read.

Found by hand in a browser: signing in under ``/bio/`` answered 401 because
the browser also held an ``os_token`` scoped to ``/`` from an earlier run at
the root of the same host (cookies ignore the port). A browser sends the
longer path first and ``SimpleCookie`` keeps the last pair of a repeated
name, so the stale root cookie hid the fresh one. Under a base the first
pair now wins. Exactly one presented credential is still compared, and at
the root nothing changes.
"""

from __future__ import annotations

import http.client
import io

from openai4s.server import base_path
from tests.test_base_path import _handler_factory


def test_first_cookies_keeps_the_first_pair_of_each_name():
    assert base_path.first_cookies("os_token=new; os_token=old") == "os_token=new"
    assert (
        base_path.first_cookies("a=1; os_token=new; b=2; os_token=old; a=3")
        == "a=1; os_token=new; b=2"
    )


def test_first_cookies_leaves_a_header_without_repeats_alone():
    for raw in ("os_token=x", "a=1;b=2", 'a="unterminated; os_token=x', "", "a=1;"):
        assert base_path.first_cookies(raw) is raw


def test_keep_scoped_cookies_rewrites_a_real_header_object_in_place():
    message = http.client.parse_headers(
        io.BytesIO(b"Host: 127.0.0.1\r\nCookie: os_token=new; os_token=old\r\n\r\n")
    )
    base_path.keep_scoped_cookies(message)
    assert message.get_all("Cookie") == ["os_token=new"]
    plain = {"Cookie": "os_token=new; os_token=old"}
    base_path.keep_scoped_cookies(plain)
    assert plain["Cookie"] == "os_token=new"
    empty: dict = {}
    base_path.keep_scoped_cookies(empty)
    assert empty == {}


def test_under_the_base_the_cookie_scoped_to_it_wins(tmp_path, monkeypatch):
    call, runner, token = _handler_factory(tmp_path, monkeypatch, "/bio")
    try:
        # What a browser sends: the /bio cookie first, a stale / one after it.
        fresh_first = {"Cookie": f"os_token={token}; os_token=stale-root-cookie"}
        assert (
            call("GET", "/bio/api/v1/frames?limit=1", headers=fresh_first, auth=False)[
                "code"
            ]
            == 200
        )
        # Still exactly one credential is compared: a stale cookie scoped to
        # the base is not rescued by a valid one further down.
        stale_first = {"Cookie": f"os_token=stale-bio-cookie; os_token={token}"}
        assert (
            call("GET", "/bio/api/v1/frames?limit=1", headers=stale_first, auth=False)[
                "code"
            ]
            == 401
        )
        assert (
            call(
                "GET",
                "/bio/api/v1/frames?limit=1",
                headers={"Cookie": "os_token=nope"},
                auth=False,
            )["code"]
            == 401
        )
    finally:
        runner.close()


def test_at_the_root_cookie_handling_is_unchanged(tmp_path, monkeypatch):
    call, runner, token = _handler_factory(tmp_path, monkeypatch, None)
    try:
        sent = {"Cookie": f"os_token={token}; os_token=stale"}
        # SimpleCookie's last-wins, exactly as before this change.
        assert (
            call("GET", "/api/v1/frames?limit=1", headers=sent, auth=False)["code"]
            == 401
        )
        assert (
            call(
                "GET",
                "/api/v1/frames?limit=1",
                headers={"Cookie": f"os_token={token}"},
                auth=False,
            )["code"]
            == 200
        )
    finally:
        runner.close()
