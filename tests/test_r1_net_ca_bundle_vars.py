"""R1-NET-11: a CA bundle named for requests or curl is the Host's trust store too.

``REQUESTS_CA_BUNDLE`` / ``CURL_CA_BUNDLE`` are how an operator behind a
TLS-inspecting proxy points Python tooling at the proxy's root. OpenSSL reads
neither; only ``requests`` does. Since R1-NET-4 every guarded fetch takes the
standard-library transport, so a bundle set there was silently ignored and
the fetch failed with "unable to get local issuer certificate".

Now ``tls_trust`` reads them (``REQUESTS_CA_BUNDLE`` first, as ``requests``
does) when ``SSL_CERT_FILE`` / ``SSL_CERT_DIR`` are unset, and the named
bundle is the whole trust store, as ``SSL_CERT_FILE``'s is. A variable that
names something unreadable is refused by name. Verification is never relaxed.

End to end, offline: a throwaway CA minted with the openssl CLI signs a
certificate for ``public.example``; an HTTPS server on loopback presents it.
``public.example`` resolves (by stub) to a public address, and the pinned
dial to that address is redirected to the loopback server, so the guarded
fetch really verifies the chain against the store under test.
"""

from __future__ import annotations

import http.server
import os
import shutil
import socket
import ssl
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from openai4s import tls_trust, webtools

pytestmark = pytest.mark.skipif(
    shutil.which("openssl") is None,
    reason="mints its throwaway CA with the openssl CLI",
)

_REAL_GETADDRINFO = socket.getaddrinfo
_REAL_CREATE_CONNECTION = socket.create_connection
_PUBLIC = "1.1.1.1"

# The extensions Python's default context insists on since 3.13
# (VERIFY_X509_STRICT), as in tests/test_byoc_confinement.py.
_CA_CNF = """[req]
distinguished_name = dn
x509_extensions = ca
prompt = no
[dn]
CN = openai4s R1-NET-11 throwaway CA
[ca]
basicConstraints = critical, CA:TRUE
keyUsage = critical, keyCertSign, cRLSign
subjectKeyIdentifier = hash
authorityKeyIdentifier = keyid:always
"""

_LEAF_CNF = """[req]
distinguished_name = dn
prompt = no
[dn]
CN = public.example
[leaf]
basicConstraints = critical, CA:FALSE
keyUsage = critical, digitalSignature, keyEncipherment
extendedKeyUsage = serverAuth
subjectAltName = DNS:public.example
subjectKeyIdentifier = hash
authorityKeyIdentifier = keyid, issuer
"""


def _mint(directory: Path) -> dict[str, Path]:
    (directory / "ca.cnf").write_text(_CA_CNF, encoding="utf-8")
    (directory / "leaf.cnf").write_text(_LEAF_CNF, encoding="utf-8")

    def run(*args: str) -> None:
        subprocess.run(
            ["openssl", *args],
            check=True,
            capture_output=True,
            cwd=directory,
            timeout=60,
        )

    run(
        *("req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2"),
        *("-config", "ca.cnf", "-keyout", "ca-key.pem", "-out", "ca.pem"),
    )
    run(
        *("req", "-new", "-newkey", "rsa:2048", "-nodes", "-config", "leaf.cnf"),
        *("-keyout", "leaf-key.pem", "-out", "leaf.csr"),
    )
    run(
        *("x509", "-req", "-in", "leaf.csr", "-CA", "ca.pem", "-CAkey", "ca-key.pem"),
        *("-set_serial", "2", "-days", "2", "-extfile", "leaf.cnf"),
        *("-extensions", "leaf", "-out", "leaf.pem"),
    )
    return {
        "ca": directory / "ca.pem",
        "cert": directory / "leaf.pem",
        "key": directory / "leaf-key.pem",
    }


@pytest.fixture
def server(tmp_path, monkeypatch):
    pki = _mint(tmp_path)

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 - stdlib name
            body = b"verified-ok"
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args):
            return

    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(pki["cert"], pki["key"])
    httpd.socket = context.wrap_socket(httpd.socket, server_side=True)
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()

    for name in list(os.environ):
        if name.lower().endswith("_proxy") or name in (
            "SSL_CERT_FILE",
            "SSL_CERT_DIR",
            *tls_trust.BUNDLE_VARIABLES,
        ):
            monkeypatch.delenv(name)
    monkeypatch.setenv("OPENAI4S_EGRESS", "off")
    monkeypatch.setenv("OPENAI4S_ALLOW_NETWORK", "1")
    monkeypatch.setenv("OPENAI4S_ALLOW_PRIVATE_FETCH", "0")
    monkeypatch.setitem(sys.modules, "requests", None)
    # The CA must come from the variable under test, not from a cached
    # macOS export that happens to be loaded into every default context.
    monkeypatch.setattr(tls_trust, "_apple_roots", "")

    def resolve(host, port_, *args, **kwargs):
        if host == "public.example":
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (_PUBLIC, port_))]
        return _REAL_GETADDRINFO(host, port_, *args, **kwargs)

    def dial(address, *args, **kwargs):
        if address[0] == _PUBLIC and address[1] == port:
            address = ("127.0.0.1", port)
        elif address[0] != "127.0.0.1":
            raise ConnectionRefusedError("test: never dial off loopback")
        return _REAL_CREATE_CONNECTION(address, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    monkeypatch.setattr(socket, "create_connection", dial)
    try:
        yield monkeypatch, pki, f"https://public.example:{port}/x"
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(5)


def test_without_a_bundle_the_private_ca_is_not_trusted(server):
    _monkeypatch, _pki, url = server
    with pytest.raises(Exception) as caught:
        webtools.web_fetch(url, timeout=10)
    assert tls_trust.certificate_failure(caught.value) is not None, caught.value


@pytest.mark.parametrize("variable", tls_trust.BUNDLE_VARIABLES)
def test_a_bundle_named_for_requests_or_curl_is_trusted(server, variable):
    monkeypatch, pki, url = server
    monkeypatch.setenv(variable, str(pki["ca"]))
    result = webtools.web_fetch(url, fmt="text", timeout=10)
    assert result["content"] == "verified-ok"


def test_ssl_cert_file_still_works_and_wins(server):
    monkeypatch, pki, url = server
    monkeypatch.setenv("SSL_CERT_FILE", str(pki["ca"]))
    # Not read at all while SSL_CERT_FILE is set, so not refused either.
    monkeypatch.setenv("REQUESTS_CA_BUNDLE", str(pki["ca"].parent / "absent.pem"))
    result = webtools.web_fetch(url, fmt="text", timeout=10)
    assert result["content"] == "verified-ok"


def test_the_named_bundle_is_the_whole_store(server):
    """Like SSL_CERT_FILE: the operator's bundle replaces the default roots,
    it does not add a floor under them."""

    monkeypatch, pki, _url = server
    monkeypatch.setenv("REQUESTS_CA_BUNDLE", str(pki["ca"]))
    context = tls_trust.https_context()
    subjects = [dict(x[0] for x in c["subject"]) for c in context.get_ca_certs()]
    assert subjects == [{"commonName": "openai4s R1-NET-11 throwaway CA"}]
    assert context.verify_mode == ssl.CERT_REQUIRED
    assert context.check_hostname is True


@pytest.mark.parametrize("variable", tls_trust.BUNDLE_VARIABLES)
def test_an_unreadable_bundle_is_refused_by_name(server, variable):
    monkeypatch, pki, url = server
    bogus = pki["ca"].parent / "not-a-bundle.pem"
    bogus.write_text("not a certificate\n", encoding="utf-8")
    monkeypatch.setenv(variable, str(bogus))
    with pytest.raises(tls_trust.CABundleUnreadable) as caught:
        webtools.web_fetch(url, timeout=10)
    assert str(caught.value).startswith(f"{variable} names {str(bogus)!r}")


def test_an_empty_value_names_nothing(server):
    monkeypatch, _pki, url = server
    monkeypatch.setenv("CURL_CA_BUNDLE", "")
    with pytest.raises(Exception) as caught:
        webtools.web_fetch(url, timeout=10)
    # Verification still ran, and still failed: nothing was relaxed.
    assert tls_trust.certificate_failure(caught.value) is not None, caught.value
