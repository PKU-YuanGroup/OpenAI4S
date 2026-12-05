"""R1-LIT-23: "the registry does not hold this DOI" is read from the status.

``_datacite_record`` (R1-LIT-21) and ``_crossref_single`` (which it copied)
took any failure whose text contained "404" as "this registry does not hold
the DOI". A time-out or a 5xx whose message carries the URL of a DOI such as
10.5281/zenodo.404123, or a proxy's reason naming port 4040, then put "held
by neither Crossref nor DataCite" on a row whose record was simply not read.

What the Host fetch raises for a 404 was found against a loopback server
(the stdlib transport, as a core install has it): ``urllib.error.HTTPError``
with ``code`` 404, read back as "HTTPError: HTTP Error 404: Not Found". The
status is now taken from the failure's own fields, never from its text.
"""

from __future__ import annotations

import http.server
import json
import sys
import threading
import urllib.error

import pytest

from openai4s import webtools
from openai4s.host import literature
from openai4s.tools.literature import _fixed_host_fetch
from tests.literature_recorded import not_found

pytestmark = pytest.mark.stubbed_backend

_HELD_BY_NEITHER = "held by neither Crossref nor DataCite"
_NOT_READ = "its DataCite record could not be read"


class _Registries:
    """Crossref, DataCite and doi.org on one loopback server."""

    def __init__(self) -> None:
        class Handler(http.server.BaseHTTPRequestHandler):
            def _send(self, status: int, reason: str, body: dict) -> None:
                data = json.dumps(body).encode()
                self.send_response(status, reason)
                self.send_header("Content-Type", "application/vnd.api+json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(data)

            def do_GET(self):  # noqa: N802 - stdlib name
                if self.path.startswith("/works?"):
                    self._send(200, "OK", {"message": {"items": []}})
                elif self.path == "/dois/10.5281/zenodo.1":
                    self._send(404, "Not Found", {"errors": [{"status": "404"}]})
                else:
                    # A gateway whose reason phrase names an upstream port.
                    self._send(502, "Bad Gateway (upstream 127.0.0.1:4040)", {})

            def do_HEAD(self):  # noqa: N802 - stdlib name
                self.send_response(302)
                self.send_header("Location", "https://zenodo.org/record/1")
                self.end_headers()

            def log_message(self, *_args):
                return

        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


class _Runtime:
    def fetch_web(self, url: str, **options):
        return webtools.web_fetch(url, **options)


@pytest.fixture
def registries(monkeypatch):
    monkeypatch.setenv("OPENAI4S_ALLOW_PRIVATE_FETCH", "1")
    monkeypatch.setenv("OPENAI4S_ALLOW_NETWORK", "1")
    monkeypatch.setenv("OPENAI4S_EGRESS", "off")
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("NO_PROXY", "*")
    monkeypatch.setenv("no_proxy", "*")
    monkeypatch.setitem(sys.modules, "requests", None)
    running = _Registries()
    monkeypatch.setattr(literature, "CROSSREF_WORKS", running.base + "/works")
    monkeypatch.setattr(literature, "DATACITE_DOIS", running.base + "/dois/")
    monkeypatch.setattr(literature, "DOI_RESOLVER", running.base + "/")
    try:
        yield running
    finally:
        running.close()


def test_the_host_fetch_reports_a_404_as_an_http_error_with_its_code(registries):
    fetch = _fixed_host_fetch(_Runtime())
    with pytest.raises(urllib.error.HTTPError) as raised:
        fetch(registries.base + "/dois/10.5281/zenodo.1", fmt="json", timeout=5)
    assert raised.value.code == 404
    # The stand-in the other tests raise is the same kind and text.
    stand_in = not_found(registries.base + "/dois/10.5281/zenodo.1")
    assert (type(stand_in), stand_in.code, str(stand_in)) == (
        type(raised.value),
        404,
        str(raised.value),
    )


def test_a_real_404_is_not_held_and_a_502_naming_4040_is_not_read(registries):
    result = literature.verify_dois(
        ["10.5281/zenodo.1", "10.5281/zenodo.2"],
        fetch=_fixed_host_fetch(_Runtime()),
        timeout=5,
    )
    held, gateway = result["results"]
    assert held["registered"] is True and _HELD_BY_NEITHER in held["note"]
    assert "datacite_error" not in held
    assert _NOT_READ in gateway["note"] and _HELD_BY_NEITHER not in gateway["note"]
    assert "HTTP Error 502" in gateway["datacite_error"]


_DOI_404 = "10.5281/zenodo.404123"


class _Failing:
    """Crossref answers without the DOIs; the next request fails as given."""

    def __init__(self, failure: BaseException) -> None:
        self.failure = failure

    def __call__(self, url: str, **options):
        if options.get("method") == "HEAD":
            return {"url": url, "status": 302, "location": "https://zenodo.org/"}
        if url.startswith(literature.CROSSREF_WORKS + "?filter="):
            return {"url": url, "json": {"message": {"items": []}}}
        raise self.failure


@pytest.mark.parametrize(
    "failure",
    [
        TimeoutError(f"read timed out: {literature.DATACITE_DOIS}{_DOI_404}"),
        # How `requests` words a 5xx: the URL, with the DOI, is in the text.
        RuntimeError(
            "500 Server Error: Internal Server Error for url: "
            f"{literature.DATACITE_DOIS}{_DOI_404}"
        ),
        OSError("Tunnel connection failed: 502 proxy.example:4040"),
    ],
    ids=["timeout", "5xx", "proxy"],
)
def test_a_failure_whose_text_contains_404_is_not_read_not_absent(failure):
    row = literature.verify_dois([_DOI_404], fetch=_Failing(failure))["results"][0]
    assert _NOT_READ in row["note"] and _HELD_BY_NEITHER not in row["note"]
    assert row["datacite_error"]


def test_crossref_by_doi_reads_its_404_from_the_status_too():
    # A DOI with a comma is read one at a time from /works/<doi>.
    comma = "10.5281/zenodo,404123"
    missing = not_found(f"{literature.CROSSREF_WORKS}/{comma}")
    assert literature._crossref_single(_Failing(missing), comma, 5) == (None, None)
    record, error = literature._crossref_single(
        _Failing(TimeoutError(f"timed out: /works/{comma}")), comma, 5
    )
    assert record is None and error == f"TimeoutError: timed out: /works/{comma}"
