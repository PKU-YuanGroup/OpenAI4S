"""R7-LEAD-7: the connection test sends a provider's key to that provider only.

Settings -> Compute's "Test connection" sent its two requests with
``urllib.request.urlopen``. ``urlopen`` follows a redirect, and what it sends
on carries every header that does not describe a body. So when the request
that carries the key was answered ``301``, ``302`` or ``303``, the next thing
on the wire was a ``GET`` with ``Authorization: Bearer <key>`` to whichever
host the answer named: a host the network rules were never asked about
(``egress.check_url`` saw the first URL only), and not the one the key was
saved for. The model list, read first and without the key, was followed the
same way, so the list the test acted on could come from another host.

Now neither request is followed. A redirect is the service not answering the
question, and is reported as the HTTP status it is.

The opener is also built through ``tls_trust`` like every other HTTPS client
in the tree; ``urlopen`` was named here and never called, so the check that
finds such clients did not see it.

Offline: both services are on loopback.
"""

from __future__ import annotations

import http.server
import json
import threading

import pytest

from openai4s.compute import credentials
from openai4s.store import get_store

KEY = "nvapi-canary-r7-lead-7"
_MODELS = json.dumps({"data": [{"id": "acme/chat-small"}]}).encode()


class _Service(http.server.ThreadingHTTPServer):
    """One loopback HTTP service that records what it was sent."""

    def __init__(self):
        self.seen: list[tuple[str, str, str | None]] = []
        #: ``(method, path) -> (status, location or None, body)``
        self.answers: dict[tuple[str, str], tuple[int, str | None, bytes]] = {}
        service = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def _answer(self):
                length = int(self.headers.get("Content-Length") or 0)
                if length:
                    self.rfile.read(length)
                service.seen.append(
                    (self.command, self.path, self.headers.get("Authorization"))
                )
                status, location, body = service.answers.get(
                    (self.command, self.path), (404, None, b"")
                )
                self.send_response(status)
                if location:
                    self.send_header("Location", location)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            do_GET = _answer  # noqa: N815 - stdlib name
            do_POST = _answer  # noqa: N815 - stdlib name

            def log_message(self, *_args):
                return

        super().__init__(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server_address[1]}"
        self._thread = threading.Thread(
            target=self.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True
        )
        self._thread.start()

    def stop(self):
        self.shutdown()
        self.server_close()
        self._thread.join(5)


@pytest.fixture
def store(tmp_path):
    db = get_store(tmp_path / "db.sqlite")
    yield db
    db.close()


@pytest.fixture
def services(monkeypatch):
    """The provider's API, and a host that is not the provider."""

    provider, elsewhere = _Service(), _Service()
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.lower(), raising=False)
    monkeypatch.setenv("NO_PROXY", "*")
    monkeypatch.setenv("OPENAI4S_EGRESS", "off")
    monkeypatch.setitem(
        credentials.CONNECTIVITY_TESTS,
        "nvidia",
        (provider.url + "/v1", "NVIDIA_API_KEY"),
    )
    provider.answers[("GET", "/v1/models")] = (200, None, _MODELS)
    provider.answers[("POST", "/v1/chat/completions")] = (200, None, b"{}")
    # Whatever reaches the other host is answered as a service would.
    elsewhere.answers[("GET", "/v1/models")] = (200, None, _MODELS)
    elsewhere.answers[("GET", "/v1/chat/completions")] = (200, None, b"{}")
    elsewhere.answers[("POST", "/v1/chat/completions")] = (200, None, b"{}")
    try:
        yield provider, elsewhere
    finally:
        provider.stop()
        elsewhere.stop()


def _test(store):
    return credentials.connectivity_test(
        "nvidia", store, environ={"NVIDIA_API_KEY": KEY}
    )


def test_the_key_reaches_the_service_it_was_saved_for(services, store):
    provider, elsewhere = services

    result = _test(store)

    assert result == {"ok": True, "code": "ok", "status": 200, "source": "environment"}
    assert provider.seen == [
        ("GET", "/v1/models", None),
        ("POST", "/v1/chat/completions", "Bearer " + KEY),
    ]
    assert elsewhere.seen == []


@pytest.mark.parametrize("status", [301, 302, 303])
def test_a_redirected_key_request_does_not_take_the_key_elsewhere(
    services, store, status
):
    """urllib re-sends a redirected POST as a GET, with ``Authorization``."""

    provider, elsewhere = services
    provider.answers[("POST", "/v1/chat/completions")] = (
        status,
        elsewhere.url + "/v1/chat/completions",
        b"",
    )

    result = _test(store)

    assert elsewhere.seen == []
    assert result == {
        "ok": False,
        "code": "http_error",
        "status": status,
        "source": "environment",
    }
    assert KEY not in json.dumps(result)


@pytest.mark.parametrize("status", [307, 308])
def test_a_redirect_urllib_never_followed_for_a_post_is_reported_the_same(
    services, store, status
):
    """Held as it was: urllib refuses to re-send a POST on these two."""

    provider, elsewhere = services
    provider.answers[("POST", "/v1/chat/completions")] = (
        status,
        elsewhere.url + "/v1/chat/completions",
        b"",
    )

    result = _test(store)

    assert elsewhere.seen == []
    assert (result["ok"], result["code"], result["status"]) == (
        False,
        "http_error",
        status,
    )


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
def test_a_redirected_model_list_is_not_read_from_another_host(services, store, status):
    """The list decides what is asked next; it is the provider's or nothing."""

    provider, elsewhere = services
    provider.answers[("GET", "/v1/models")] = (
        status,
        elsewhere.url + "/v1/models",
        b"",
    )

    result = _test(store)

    assert elsewhere.seen == []
    # Nothing to ask, so the key was never sent anywhere.
    assert provider.seen == [("GET", "/v1/models", None)]
    assert result == {
        "ok": False,
        "code": "http_error",
        "status": status,
        "source": "environment",
    }


def test_a_redirect_within_the_service_is_not_followed_either(services, store):
    """One rule, not a comparison of hosts: the key is sent once, where asked."""

    provider, elsewhere = services
    provider.answers[("POST", "/v1/chat/completions")] = (
        302,
        provider.url + "/v1/moved",
        b"",
    )
    provider.answers[("GET", "/v1/moved")] = (200, None, b"{}")

    result = _test(store)

    assert [seen[:2] for seen in provider.seen] == [
        ("GET", "/v1/models"),
        ("POST", "/v1/chat/completions"),
    ]
    assert elsewhere.seen == []
    assert (result["ok"], result["status"]) == (False, 302)


def test_a_refused_key_is_still_told_apart_from_a_redirect(services, store):
    provider, _elsewhere = services
    provider.answers[("POST", "/v1/chat/completions")] = (403, None, b"")

    result = _test(store)

    assert result == {
        "ok": False,
        "code": "key_refused",
        "status": 403,
        "source": "environment",
    }
