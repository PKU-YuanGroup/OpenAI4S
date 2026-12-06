"""Security regressions in secret comparison (B2).

``hmac.compare_digest`` raises TypeError on a str holding anything but
ASCII. ``local_auth.matches`` handed it the presented token as text, so a
bearer header with one non-ASCII byte (``http.server`` decodes headers as
latin-1), an ``X-OpenAI4S-Token`` likewise, or a ``?token=`` / cookie value
was an HTTP 500 before authentication; the orchestration worker handshake
compared a worker's signature the same way; and the team invite digest
encoded an unauthenticated JSON token as strict UTF-8, which a lone
surrogate breaks. Every one of these now answers "no match".
"""

from __future__ import annotations

import json
from urllib.parse import quote

import pytest
from hypothesis import given
from hypothesis import strategies as st

from openai4s.orchestration.bootstrap import (
    BootstrapAuthority,
    BootstrapCredential,
    BootstrapError,
    load_or_mint_secret,
)
from openai4s.server import local_auth
from tests.test_team_auth_routes import (  # noqa: F401  (fixture reuse)
    _fast_pbkdf2,
    _speak,
    _TeamDaemon,
)

_TOKEN = "abcdef0123456789"

#: Values of every kind a header, query, cookie or JSON body can carry.
_ODD = [
    "\u00e9",
    "\u00c3\u00a9",
    "tok\u00e9n",
    _TOKEN + "\u00e9",
    "\u00e9" + _TOKEN[1:],
    "\ud800",
    _TOKEN[:-1] + "\udfff",
    "\U0001f600",
    "\x00",
    "\ufffd" * 16,
    "\u0430bcdef0123456789",  # Cyrillic a: a homoglyph of the token
]


@pytest.mark.parametrize("supplied", _ODD)
def test_matches_is_a_no_match_for_any_text(supplied):
    assert local_auth.matches(supplied, _TOKEN) is False
    assert local_auth.matches(_TOKEN, supplied) is False
    assert local_auth.matches(supplied, supplied) is True


def test_every_single_code_point_compares():
    """Sweep: every code point from U+0000 to U+FFFF (surrogates included),
    alone and spliced into the token's last position: 131,072 comparisons,
    none raises and only the token itself matches."""
    for cp in range(0x10000):
        ch = chr(cp)
        assert local_auth.matches(ch, _TOKEN) is False
        spliced = _TOKEN[:-1] + ch
        assert local_auth.matches(spliced, _TOKEN) is (spliced == _TOKEN)


@given(
    supplied=st.text(alphabet=st.characters(exclude_categories=()), max_size=24)
    | st.sampled_from(_ODD),
    expected=st.text(alphabet=st.characters(exclude_categories=()), max_size=24)
    | st.just(_TOKEN),
)
def test_matches_is_total_and_exact(supplied, expected):
    got = local_auth.matches(supplied, expected)
    assert got is (bool(supplied) and bool(expected) and supplied == expected)


@pytest.fixture()
def single_user(tmp_path):
    node = _TeamDaemon(tmp_path, team_mode=False)
    try:
        yield node
    finally:
        node.close()


def _raw_get(port: int, target: str, header: bytes = b"") -> int:
    request = (
        f"GET {target} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n".encode("ascii")
        + header
        + b"Connection: close\r\n\r\n"
    )
    return _speak(port, request)[0]


def test_a_non_ascii_credential_is_401_not_500(single_user):
    """Over a real socket, every place the daemon reads a credential from."""
    port = single_user.port
    route = "/api/v1/auth/me"
    assert (
        _raw_get(port, route, f"X-OpenAI4S-Token: {single_user.token}\r\n".encode())
        == 200
    )
    for value in (b"\xe9", b"tok\xc3\xa9n", single_user.token.encode() + b"\xff"):
        for header in (
            b"X-OpenAI4S-Token: " + value + b"\r\n",
            b"Authorization: Bearer " + value + b"\r\n",
            b"Cookie: os_token=" + value + b"\r\n",
        ):
            status = _raw_get(port, route, header)
            assert status == 401, (header, status)
    for query in ("\u00e9", "\ud800", single_user.token + "\u00e9"):
        target = f"/?token={quote(query, errors='surrogatepass')}"
        status = _raw_get(port, target)
        assert status != 500 and status < 500, (query, status)


def test_a_worker_signature_that_is_not_ascii_is_refused(tmp_path):
    authority = BootstrapAuthority(load_or_mint_secret(tmp_path))
    good = authority.issue(allocation_id="alloc-1", epoch=1)
    for signature in ("\u00e9" * 64, good.signature[:-1] + "\u00e9", "\ud800"):
        line = json.dumps({**good.payload(), "signature": signature})
        forged = BootstrapCredential.from_json(line)
        with pytest.raises(BootstrapError):
            authority.verify(forged)
        with pytest.raises(BootstrapError):
            authority.consume(forged)
    authority.consume(good)


@pytest.fixture()
def team(tmp_path):
    node = _TeamDaemon(tmp_path)
    try:
        yield node
    finally:
        node.close()


def test_an_invite_token_with_a_lone_surrogate_is_an_invalid_invite(team):
    """Unauthenticated: POST /auth/redeem-invite with a JSON token that
    spells a lone surrogate, which strict UTF-8 cannot encode."""
    assert team.store.governance.invite_is_live("\ud800") is False
    assert team.store.governance.redeem_invite("\ud800") is None
    for token in ("\\ud800", "\\udfffabc", "\\u00e9"):
        body = (
            '{"token": "'
            + token
            + '", "username": "newbie", "password": "pw-123456789"}'
        ).encode("ascii")
        request = (
            f"POST /api/v1/auth/redeem-invite HTTP/1.1\r\nHost: 127.0.0.1:{team.port}\r\n"
            f"Content-Type: application/json\r\nContent-Length: {len(body)}\r\n"
            "Connection: close\r\n\r\n"
        ).encode("ascii") + body
        status, raw = _speak(team.port, request)
        assert status == 403, (token, raw[:200])
        assert b"invalid_invite" in raw
