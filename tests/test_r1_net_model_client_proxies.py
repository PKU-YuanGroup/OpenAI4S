"""The model client and the guarded fetch read proxies by different rules (R1 NET batch 4, item 4).

docs/configuration.md describes them side by side so they are not read as
one rule; this pins what each does today, offline. Nothing here changes the
model client (``openai4s/llm/``, read only in this batch).

* The model client (``llm.transport`` over ``http_deadline``) uses urllib's
  own proxy discovery: ``HTTP_PROXY`` / ``HTTPS_PROXY`` are used as HTTP
  proxies, ``NO_PROXY`` sends a host directly, ``ALL_PROXY`` is ignored (the
  request goes out directly), and a ``socks5://`` ``HTTPS_PROXY`` is sent an
  HTTP ``CONNECT`` it cannot answer. Its trust store is ``tls_trust``'s, so a
  CA bundle variable that cannot be read is refused by name (R1-NET-11/14).
* The guarded fetch (``web_fetch``, ``web_download``, web search) uses
  ``ALL_PROXY`` for a scheme with no proxy of its own and refuses a SOCKS
  proxy by name before anything is sent (R1-NET-10).

The "proxy" is a loopback listener that records what it is sent; a direct
dial to the model host is recorded at name resolution and refused, so
nothing leaves the machine.
"""

from __future__ import annotations

import socket
import urllib.request

import pytest

from openai4s import tls_trust, webtools
from openai4s.http_deadline import HTTPExchangeDeadline
from openai4s.llm import transport
from tests import test_r1_net_proxy_vars as _proxies

world = _proxies.world
MODEL = "model.example"


@pytest.fixture
def model(world):
    """``world`` plus a model host whose every lookup is recorded and refused."""

    monkeypatch, proxy, _direct = world
    looked_up: list[str] = []
    resolve = socket.getaddrinfo

    def guarded(host, *args, **kwargs):
        if host == MODEL:
            looked_up.append(host)
            raise socket.gaierror(socket.EAI_NONAME, "test: no direct dial")
        return resolve(host, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", guarded)
    return monkeypatch, proxy, looked_up


def _model_request(url: str) -> BaseException:
    """One request the way the model client opens it."""

    with pytest.raises(Exception) as caught:
        with HTTPExchangeDeadline(5) as exchange:
            transport._urlopen(
                urllib.request.Request(url, data=b"{}", method="POST"),
                timeout=5,
                exchange=exchange,
            )
    return caught.value


def _asked_for(proxy) -> list[bytes]:
    """What each request asked the proxy for: the method and the target.

    Not the whole request line. The interpreter writes the tunnel request,
    as `HTTP/1.0` up to Python 3.11 and `HTTP/1.1` from 3.12.
    """
    return [seen.split(b"\r\n", 1)[0].rsplit(b" HTTP/", 1)[0] for seen in proxy.seen]


def test_the_model_client_uses_https_proxy_and_no_proxy(model):
    monkeypatch, proxy, looked_up = model
    monkeypatch.setenv("HTTPS_PROXY", f"http://127.0.0.1:{proxy.port}")
    _model_request(f"https://{MODEL}/v1/chat/completions")
    assert _asked_for(proxy) == [f"CONNECT {MODEL}:443".encode()]
    assert looked_up == []
    monkeypatch.setenv("NO_PROXY", MODEL)
    _model_request(f"https://{MODEL}/v1/chat/completions")
    assert len(proxy.seen) == 1 and looked_up == [MODEL]  # went direct


def test_all_proxy_is_ignored_by_the_model_client_and_used_by_the_fetch(model):
    monkeypatch, proxy, looked_up = model
    monkeypatch.setenv("ALL_PROXY", f"http://127.0.0.1:{proxy.port}")
    _model_request(f"https://{MODEL}/v1/chat/completions")
    assert proxy.seen == [] and looked_up == [MODEL]  # direct, proxy unused
    with pytest.raises(Exception):
        webtools.web_fetch("https://public.example/x", timeout=5)
    assert _asked_for(proxy) == [b"CONNECT public.example:443"]


def test_a_socks_proxy_is_mis_spoken_by_the_model_client_and_refused_by_the_fetch(
    model,
):
    monkeypatch, proxy, looked_up = model
    monkeypatch.setenv("HTTPS_PROXY", f"socks5://127.0.0.1:{proxy.port}")
    _model_request(f"https://{MODEL}/v1/chat/completions")
    # An HTTP CONNECT sent to a SOCKS port: not refused, not understood.
    assert _asked_for(proxy) == [f"CONNECT {MODEL}:443".encode()]
    with pytest.raises(webtools.ProxyUnsupported) as refused:
        webtools.web_fetch("https://public.example/x", timeout=5)
    assert str(refused.value).startswith("HTTPS_PROXY names a socks5:// proxy")
    assert len(proxy.seen) == 1  # the fetch sent nothing


def test_the_model_client_reads_the_ca_bundle_variables(model, tmp_path):
    monkeypatch, _proxy, _looked_up = model
    bogus = tmp_path / "not-a-bundle.pem"
    bogus.write_text("not a certificate\n", encoding="utf-8")
    monkeypatch.setenv("REQUESTS_CA_BUNDLE", str(bogus))
    refused = _model_request(f"https://{MODEL}/v1/chat/completions")
    assert isinstance(refused, tls_trust.CABundleUnreadable), refused
    assert str(refused).startswith("REQUESTS_CA_BUNDLE names")
