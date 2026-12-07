"""Property test for a daemon credential carried in a URL's query string.

A URL with ``?token=`` in it is a shareable credential: it lands in browser
history, proxy logs and the next Referer. The one place it is accepted is the
sign-in link ``serve`` opens, the root page, which trades it for a cookie and
redirects to the same page without it. The property sends requests through the
real handler's ``_route`` with no cookie and no header, only the query token.
Marked ``stubbed_backend`` like the other route properties: the generated
requests must not widen the captured contract.

| Bug class | Property | Fixes |
| --- | --- | --- |
| A ``?token=`` was honoured on any path | ``test_a_url_token_signs_in_only_on_the_root_page`` | 4f5348ae2 |
"""

from __future__ import annotations

import shutil
import tempfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from openai4s.config import Config, LLMConfig
from openai4s.server import gateway as gateway_mod
from openai4s.server import local_auth

pytestmark = pytest.mark.stubbed_backend


class _Hub:
    def emitter(self, root_frame_id):
        return lambda event: None

    def broadcast(self, root_frame_id, event):
        return None


_DAEMON: dict[str, Any] = {}


@pytest.fixture(autouse=True)
def _daemon() -> Iterator[None]:
    scratch = tempfile.mkdtemp(prefix="prop-url-token-")
    cfg = Config(
        data_dir=Path(scratch),
        llm=LLMConfig(provider="deepseek", api_key="test-key"),
        max_turns=1,
    )
    runner = gateway_mod.SessionRunner(cfg, _Hub(), start_idle_sweeper=False)
    _DAEMON["handler"] = gateway_mod.make_handler(cfg, _Hub(), runner)
    _DAEMON["token"] = local_auth.read_token(Path(scratch)) or ""
    yield
    _DAEMON.clear()
    runner.close()
    shutil.rmtree(scratch, ignore_errors=True)


def _request(method: str, target: str) -> tuple[int, dict[str, str]]:
    """The status and headers one request with only a query credential gets."""

    handler = object.__new__(_DAEMON["handler"])
    handler._correlation_id = "req-prop"
    sent: dict[str, Any] = {"headers": {}}

    def _send(code, payload, ctype, extra=None, security=None):
        sent.setdefault("code", code)

    handler._send = _send
    handler.send_response = lambda code, message=None: sent.setdefault("code", code)
    handler.send_header = lambda name, value: sent["headers"].__setitem__(name, value)
    handler.end_headers = lambda: None
    handler.command = method
    handler.path = target
    handler.headers = {"Content-Length": "0", "X-Request-Id": "req-prop"}
    handler._body = lambda: {}
    handler._route(method)
    return sent["code"], sent["headers"]


_PATHS = (
    "/",
    "/index.html",
    "/api/v1/frames",
    "/api/v1/settings",
    "/api/v1/projects",
    "/api/v1/skills",
    "/api/v1/memory",
)


@given(
    path=st.sampled_from(_PATHS),
    method=st.sampled_from(("GET", "POST", "PUT", "DELETE")),
    extra=st.sampled_from(("", "project_id=all", "a=1&b=2")),
    first=st.booleans(),
)
@example(path="/api/v1/frames", method="GET", extra="", first=True)
@example(path="/", method="GET", extra="", first=True)
def test_a_url_token_signs_in_only_on_the_root_page(path, method, extra, first):
    """A credential in the query string signs in only a GET of the root page,
    which redirects to the same page without it; any other path or method
    carrying only that credential is refused 401, never served.

    Generalises: 4f5348ae2
    """

    token = f"token={_DAEMON['token']}"
    query = "&".join(
        part for part in ((token, extra) if first else (extra, token)) if part
    )
    status, headers = _request(method, f"{path}?{query}")
    if method == "GET" and path in ("/", "/index.html"):
        assert status == 303, (method, path, status)
        assert "token=" not in headers.get("Location", ""), headers
    else:
        assert status == 401, (method, path, status)
