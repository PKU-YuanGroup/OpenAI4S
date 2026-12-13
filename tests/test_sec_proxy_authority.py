"""The kernel egress proxy reads a host whole, and forwards no control character.

``valid_host`` matched the host against ``^...$``, and ``$`` also matches
before a final newline: ``pypi.org\\n`` was a valid host. ``_parse_head``
split the head at ``\\r\\n`` only, so a bare ``\\n`` stayed inside the request
line: ``CONNECT pypi.org\\n.:443`` (a dot after the newline keeps
``strip()`` from taking it) was checked as ``pypi.org``, and an absolute-form
``GET http://pypi.org\\n./simple`` was dialled and forwarded upstream with the
newline in its request line, where the origin reads it as the end of a line.
A ``\\n`` inside a header value reached the origin the same way, as a header
line the proxy never read.

Now a host is matched whole, and a head with a control character anywhere
(C0, DEL or C1; a tab is kept only inside a header value) is refused before
anything is decided or dialled.
"""

from __future__ import annotations

import base64

import pytest

from openai4s import egress
from openai4s.security import egress_proxy as ep
from tests.test_g76_egress_proxy import PUBLIC, _raw
from tests.test_g76_egress_proxy import harness as harness  # noqa: F401

#: Every control character: C0, DEL and C1.
CONTROLS = [chr(code) for code in (*range(0x20), 0x7F, *range(0x80, 0xA0))]


@pytest.fixture(autouse=True)
def _ask_mode(monkeypatch):
    monkeypatch.setenv("OPENAI4S_EGRESS", "ask")
    monkeypatch.delenv("OPENAI4S_ALLOW_NETWORK", raising=False)
    egress.reset_grants()
    egress.attach_settings_store(None)
    yield
    egress.reset_grants()
    egress.attach_settings_store(None)


def _auth(token: str) -> str:
    return base64.b64encode(f"openai4s:{token}".encode()).decode()


def test_a_host_with_a_newline_at_its_end_is_no_host():
    assert ep.valid_host("pypi.org\n") is False
    with pytest.raises(ep.ProxyRequestError):
        ep.parse_authority("pypi.org\n.:443")
    with pytest.raises(ep.ProxyRequestError):
        ep.parse_absolute_url("http://pypi.org\n./simple")


@pytest.mark.parametrize("control", CONTROLS)
def test_no_host_with_a_control_character_is_valid(control):
    """P (exhaustive): every control character, at the start, inside and at
    the end of a name and of its last label, with and without a final dot."""

    for host in (
        f"{control}pypi.org",
        f"py{control}pi.org",
        f"pypi.org{control}",
        f"pypi.org{control}.",
        f"pypi{control}.org",
    ):
        assert ep.valid_host(host) is False, repr(host)
        with pytest.raises(ep.ProxyRequestError):
            ep.parse_authority(f"{host}:443")


def test_a_port_with_a_newline_in_it_is_no_port():
    with pytest.raises(ep.ProxyRequestError):
        ep.parse_authority("pypi.org:44\n3")


@pytest.mark.parametrize("port", ["44٣", "443x", "4۴3"])
def test_a_port_is_ascii_digits_and_nothing_after_them(port):
    """``int`` reads other scripts' digits, so ``44\\u0663`` was port 443."""

    with pytest.raises(ep.ProxyRequestError):
        ep.parse_authority(f"pypi.org:{port}")


def _heads(control):
    yield f"CONNECT pypi.org{control}.:443 HTTP/1.1\r\n\r\n"
    yield f"GET http://pypi.org{control}./simple HTTP/1.1\r\n\r\n"
    yield f"GET http://pypi.org/sim{control}ple HTTP/1.1\r\n\r\n"
    yield f"G{control}ET http://pypi.org/ HTTP/1.1\r\n\r\n"
    yield f"GET http://pypi.org/ HTTP/1.1{control}\r\n\r\n"
    yield f"GET http://pypi.org/ HTTP/1.1\r\nAccept: a{control}b\r\n\r\n"
    yield f"GET http://pypi.org/ HTTP/1.1\r\nAc{control}cept: ab\r\n\r\n"


@pytest.mark.parametrize("control", CONTROLS)
def test_no_control_character_reaches_the_forwarded_head(control):
    """P (exhaustive): every control character in the method, the target,
    the version, a header's name and a header's value.

    The head is refused, or the head forwarded upstream holds no control
    character but the line breaks and a tab inside a header value."""

    for head in _heads(control):
        try:
            method, target, version, headers = ep._parse_head(head.encode("latin-1"))
        except ep.ProxyRequestError:
            continue
        forwarded = ep._forward_head(method, target, version, headers).decode("latin-1")
        lines = forwarded.split("\r\n")
        assert lines[-2:] == ["", ""], repr(forwarded)
        for index, line in enumerate(lines[:-2]):
            allowed = "\t" if index else ""
            assert not any(ch in CONTROLS and ch not in allowed for ch in line), repr(
                forwarded
            )


def test_a_tab_inside_a_header_value_is_still_forwarded():
    head = b"GET http://pypi.org/ HTTP/1.1\r\nAccept: a\tb\r\n\r\n"
    assert ep._parse_head(head)[3] == [("Accept", "a\tb")]


def test_a_newline_in_an_absolute_target_is_refused_and_nothing_is_dialled(harness):
    lease = harness["lease"]
    reply = _raw(
        lease.port,
        (
            "GET http://pypi.org\n./simple HTTP/1.1\r\n"
            f"Proxy-Authorization: Basic {_auth(lease.token)}\r\n\r\n"
        ).encode(),
    )
    assert reply.startswith(b"HTTP/1.1 400"), reply[:80]
    assert harness["dialled"] == []
    assert harness["upstream"].requests == []


def test_a_newline_in_a_header_value_is_refused_and_nothing_is_dialled(harness):
    lease = harness["lease"]
    reply = _raw(
        lease.port,
        (
            "GET http://pypi.org/simple/ HTTP/1.1\r\nHost: pypi.org\r\n"
            "Accept: */*\nX-Smuggled: 1\r\n"
            f"Proxy-Authorization: Basic {_auth(lease.token)}\r\n\r\n"
        ).encode(),
    )
    assert reply.startswith(b"HTTP/1.1 400"), reply[:80]
    assert harness["dialled"] == []
    assert harness["upstream"].requests == []


def test_a_plain_request_is_still_forwarded(harness):
    lease = harness["lease"]
    reply = _raw(
        lease.port,
        (
            "GET http://pypi.org/simple/ HTTP/1.1\r\nHost: pypi.org\r\n"
            "Accept: */*\r\n"
            f"Proxy-Authorization: Basic {_auth(lease.token)}\r\n\r\n"
        ).encode(),
    )
    assert reply.split(b"\r\n", 1)[0].split(b" ")[1] == b"200", reply[:80]
    assert harness["dialled"] == [(PUBLIC, 80)]
