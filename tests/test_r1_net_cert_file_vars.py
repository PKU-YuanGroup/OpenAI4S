"""R1-NET-14: ``SSL_CERT_FILE`` / ``SSL_CERT_DIR`` naming something unreadable is said by name.

OpenSSL reads both variables itself and skips a location it cannot load
without a word, so a typo in either left the Host's HTTPS with no trust store
at all: every request failed with a bare "certificate verify failed: unable
to get local issuer certificate" that named neither the variable nor the
path. Now the Host checks the location first and refuses with the sentence
R1-NET-11 gives for ``REQUESTS_CA_BUNDLE`` / ``CURL_CA_BUNDLE``: the
variable, the path, what to do (same exception type,
``tls_trust.CABundleUnreadable``). A readable location is used as before,
an empty value names nothing, and verification is never relaxed.

Offline, over the R1-NET-11 fixture: a throwaway CA signs ``public.example``,
served on loopback behind a stub name.
"""

from __future__ import annotations

import pytest

from openai4s import tls_trust, webtools
from tests import test_r1_net_ca_bundle_vars as _bundles

pytestmark = _bundles.pytestmark
server = _bundles.server


def _unreadable(variable, directory):
    """Paths the variable cannot be loaded from, by what is wrong with them."""

    garbage = directory / "not-a-bundle.pem"
    garbage.write_text("not a certificate\n", encoding="utf-8")
    missing = directory / "absent"
    if variable == "SSL_CERT_FILE":
        return {"missing": missing, "not a bundle": garbage, "a directory": directory}
    return {"missing": missing, "a file": garbage}


@pytest.mark.parametrize("variable", ["SSL_CERT_FILE", "SSL_CERT_DIR"])
def test_an_unreadable_location_is_refused_by_name(server, variable):
    monkeypatch, pki, url = server
    for what, path in _unreadable(variable, pki["ca"].parent).items():
        monkeypatch.setenv(variable, str(path))
        with pytest.raises(tls_trust.CABundleUnreadable) as caught:
            webtools.web_fetch(url, timeout=10)
        message = str(caught.value)
        assert message.startswith(f"{variable} names {str(path)!r}"), (what, message)
        assert "unset it" in message and "restart OpenAI4S" in message, message


def test_a_readable_cert_file_is_used_and_a_list_of_dirs_is_read_as_one(server):
    monkeypatch, pki, url = server
    monkeypatch.setenv("SSL_CERT_FILE", str(pki["ca"]))
    result = webtools.web_fetch(url, fmt="text", timeout=10)
    assert result["content"] == "verified-ok"
    # OpenSSL reads SSL_CERT_DIR as a path list; every entry must exist.
    monkeypatch.delenv("SSL_CERT_FILE")
    directory = pki["ca"].parent
    monkeypatch.setenv("SSL_CERT_DIR", f"{directory}:{directory / 'absent'}")
    with pytest.raises(tls_trust.CABundleUnreadable) as caught:
        tls_trust.https_context()
    assert repr(str(directory / "absent")) in str(caught.value)
    monkeypatch.setenv("SSL_CERT_DIR", str(directory))
    assert tls_trust.https_context().verify_mode is not None


@pytest.mark.parametrize("variable", ["SSL_CERT_FILE", "SSL_CERT_DIR"])
def test_an_empty_value_names_nothing(server, variable):
    monkeypatch, _pki, url = server
    monkeypatch.setenv(variable, "")
    with pytest.raises(Exception) as caught:
        webtools.web_fetch(url, timeout=10)
    assert tls_trust.certificate_failure(caught.value) is not None, caught.value
