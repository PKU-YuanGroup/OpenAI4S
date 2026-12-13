"""Invariants of secret redaction and of the secret broker's references and
round trip, settled on stated domains.

P is a proof by exhaustive enumeration of the real code over the whole stated
finite domain; S is a Hypothesis search, which proves nothing; C pins a
counterexample under a strict xfail. ``OPENAI4S_INV_DEPTH=<n>`` raises the
P bound by ``n`` for a longer run than the gate's. Nothing here touches a
keychain, the network or the real data directory.

| id | class | domain |
|---|---|---|
| RED-REFLECTED-SECRET | S | JSON trees to depth 3 whose strings and keys are joined from a secret (8-16 hex digits), the redaction marker and other text |
| RED-URL-QUERY | S | http(s) URLs: an optional user and password, a path, a query of credential and other names, a query-shaped fragment |
| SEC-REF-ROUNDTRIP | P | scope x name, each every text of length <= 2 over `a A 0 - _ . space / :` (91 x 91 = 8 281 pairs), v1 and with 4 namespaces |
| SEC-SECRET-NO-NEWLINE | S | non-empty secrets without surrogates, through a broker over the plaintext Store and over the memory backend |
| SEC-SECRET-NO-NEWLINE | C | the empty secret through the plaintext Store |
"""

from __future__ import annotations

import itertools
import json
import os
import re
from urllib.parse import parse_qsl, urlsplit

import pytest
from hypothesis import given
from hypothesis import strategies as st

from openai4s.mcp_protocol import redact_reflected_secret
from openai4s.observability import redact_url
from openai4s.security.secret_broker import (
    MemoryBackend,
    SecretBroker,
    SecretBrokerError,
    make_ref,
    parse_ref,
)
from openai4s.store import Store

#: Added to every P bound for a longer run than the gate's.
DEPTH = int(os.environ.get("OPENAI4S_INV_DEPTH", "0") or 0)

MARKER = "[REDACTED]"


# ---------------------------------------------------------------------------
# RED-REFLECTED-SECRET
# ---------------------------------------------------------------------------


@st.composite
def _secret_and_tree(draw):
    secret = draw(st.text(alphabet="0123456789abcdef", min_size=8, max_size=16))
    piece = st.one_of(
        st.just(secret), st.just(MARKER), st.just("#2"), st.text(max_size=6)
    )
    text = st.lists(piece, max_size=4).map("".join)
    leaf = st.one_of(
        text,
        st.integers(),
        st.floats(allow_nan=False),
        st.booleans(),
        st.none(),
    )
    tree = st.recursive(
        leaf,
        lambda inner: st.one_of(
            st.lists(inner, max_size=4),
            st.dictionaries(text, inner, max_size=4),
        ),
        max_leaves=12,
    )
    return secret, draw(tree)


def _strings_and_keys(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, list):
        for item in value:
            yield from _strings_and_keys(item)
    elif isinstance(value, dict):
        for key, item in value.items():
            yield key
            yield from _strings_and_keys(item)


def _same_shape(before, after, secret):
    """Every list and object keeps its length, and each value that is not a
    string is kept as it was -- except a number whose JSON text holds the
    secret, which becomes a string."""

    if isinstance(before, str):
        return isinstance(after, str)
    if isinstance(before, list):
        return (
            isinstance(after, list)
            and len(after) == len(before)
            and all(_same_shape(a, b, secret) for a, b in zip(before, after))
        )
    if isinstance(before, dict):
        return (
            isinstance(after, dict)
            and len(after) == len(before)
            and all(
                _same_shape(a, b, secret)
                for a, b in zip(before.values(), after.values())
            )
        )
    if (
        isinstance(before, (int, float))
        and not isinstance(before, bool)
        and secret in json.dumps(before)
    ):
        return isinstance(after, str)
    return after == before and type(after) is type(before)


@given(_secret_and_tree())
def test_red_a_reflected_secret_is_scrubbed_from_every_string_and_key(drawn):
    """RED-REFLECTED-SECRET, S (a search, not a proof): a secret of 8 to 16
    hex digits, and a JSON tree (strings, numbers, booleans,
    null, lists and objects) whose strings and keys are joined from the
    secret, the redaction marker, ``#2`` and other text.

    The secret is in no string and no key of the answer; no field and no
    item is dropped (keys that redact alike are kept apart); a value that is
    not a string is kept, unless it is a number whose JSON text holds the
    secret, which is scrubbed as that text; and redacting the answer again
    changes nothing.
    """

    secret, tree = drawn
    once = redact_reflected_secret(tree, secret)
    for text in _strings_and_keys(once):
        assert secret not in text, (secret, text)
    assert _same_shape(tree, once, secret)
    assert redact_reflected_secret(once, secret) == once


# ---------------------------------------------------------------------------
# RED-URL-QUERY
# ---------------------------------------------------------------------------

_CREDENTIAL_NAMES = (
    "api_key",
    "apikey",
    "X-Api-Key",
    "access_token",
    "Token",
    "client_secret",
    "password",
    "Authorization",
    "sig",
    "X-Amz-Signature",
)
_PLAIN_NAMES = ("q", "page", "db", "retmode", "format", "id")
#: A secret: never all digits, never lower case, so no other part of the URL
#: and no fingerprint (lower-case hex) can hold it by chance.
_SECRET = st.from_regex(r"Q[A-Z0-9]{11,23}", fullmatch=True)


@st.composite
def _url_with_secrets(draw):
    secrets = []
    user = draw(st.sampled_from(["", "user@", "password"]))
    if user == "password":
        secret = draw(_SECRET)
        secrets.append(secret)
        user = f"user:{secret}@"
    path = draw(
        st.sampled_from(["", "/", "/v1/records", "/entrez/eutils/esearch.fcgi"])
    )
    params = []
    for _ in range(draw(st.integers(0, 5))):
        if draw(st.booleans()):
            secret = draw(_SECRET)
            secrets.append(secret)
            params.append((draw(st.sampled_from(_CREDENTIAL_NAMES)), secret))
        else:
            plain = draw(st.text(alphabet="abcdefghij0123456789", max_size=8))
            params.append((draw(st.sampled_from(_PLAIN_NAMES)), plain))
    fragment = []
    for _ in range(draw(st.integers(0, 2))):
        secret = draw(_SECRET)
        secrets.append(secret)
        fragment.append(
            (draw(st.sampled_from(["access_token", "state", "code"])), secret)
        )
    scheme = draw(st.sampled_from(["http", "https"]))
    url = f"{scheme}://{user}api.example.org{path}"
    if params:
        url += "?" + "&".join(f"{name}={value}" for name, value in params)
    if fragment:
        url += "#" + "&".join(f"{name}={value}" for name, value in fragment)
    return url, params, secrets


@given(_url_with_secrets())
def test_red_no_credential_in_a_url_survives_redaction(drawn):
    """RED-URL-QUERY, S (a search, not a proof): URLs with an optional user
    name and password, a path, a query mixing credential names (in both
    cases) and other names, and a query-shaped fragment.

    No password, no value of a credential-named parameter and no fragment
    value survives ``redact_url``; every parameter name is kept in order,
    and the value of every other parameter is kept as it was.
    """

    url, params, secrets = drawn
    redacted = redact_url(url)
    for secret in secrets:
        assert secret not in redacted, (url, redacted)
    kept = parse_qsl(urlsplit(redacted).query, keep_blank_values=True)
    assert [name for name, _ in kept] == [name for name, _ in params]
    for (name, value), (_, after) in zip(params, kept):
        if name in _PLAIN_NAMES:
            assert after == value, (url, redacted)


# ---------------------------------------------------------------------------
# SEC-REF-ROUNDTRIP
# ---------------------------------------------------------------------------

_REF_LETTERS = ("a", "A", "0", "-", "_", ".", " ", "/", ":")
_SANE = re.compile(r"[A-Za-z0-9._-]+")
_HEX32 = re.compile(r"[0-9a-f]{32}")
_NAMESPACES = (
    "0123456789abcdef" * 2,
    " 0123456789ABCDEF0123456789abcdef ",
    "0" * 31,
    "g" * 32,
)


def _strings(alphabet, longest):
    for length in range(longest + 1):
        for letters in itertools.product(alphabet, repeat=length):
            yield "".join(letters)


def _made(*args):
    try:
        return make_ref(*args)
    except SecretBrokerError:
        return None


def test_sec_a_reference_reads_back_as_the_parts_it_was_made_of():
    """SEC-REF-ROUNDTRIP, P: scope and name each every text of length
    <= ``2 + DEPTH`` over ``_REF_LETTERS`` (91 x 91 = 8 281 pairs), made
    into a v1 reference and a v2 one with each of ``_NAMESPACES`` (32 hex
    digits in lower case, in upper case between spaces, 31 digits, 32
    letters that are not hex).

    A part is kept when stripped it is letters, digits, ``.``, ``_`` and
    ``-`` only, and a namespace when stripped and in lower case it is 32 hex
    digits. ``make_ref`` makes a reference exactly when every part is kept;
    ``parse_ref`` of it gives back the version and the kept parts; and no
    two different kept tuples make the same reference.
    """

    parts = list(_strings(_REF_LETTERS, 2 + DEPTH))
    made = {}
    for scope, name in itertools.product(parts, parts):
        kept_scope, kept_name = scope.strip(), name.strip()
        sane = bool(_SANE.fullmatch(kept_scope) and _SANE.fullmatch(kept_name))
        ref = _made(scope, name)
        assert (ref is not None) == sane, (scope, name, ref)
        if ref is not None:
            parsed = parse_ref(ref)
            assert parsed == (1, None, kept_scope, kept_name), (scope, name, parsed)
            assert made.setdefault(ref, parsed) == parsed, ref
        for namespace in _NAMESPACES:
            kept_namespace = namespace.strip().lower()
            ref = _made(scope, name, namespace)
            expected = sane and bool(_HEX32.fullmatch(kept_namespace))
            assert (ref is not None) == expected, (scope, name, namespace, ref)
            if ref is not None:
                parsed = parse_ref(ref)
                assert parsed == (2, kept_namespace, kept_scope, kept_name), ref
                assert made.setdefault(ref, parsed) == parsed, ref
    assert len(made) > 1_000


# ---------------------------------------------------------------------------
# SEC-SECRET-NO-NEWLINE
# ---------------------------------------------------------------------------

_TEXT = st.text(st.characters(blacklist_categories=("Cs",)), max_size=24)
_SECRETS = st.one_of(
    _TEXT.filter(bool),
    st.tuples(_TEXT, st.sampled_from(["\n", "\r", "\r\n"]), _TEXT).map("".join),
)


def test_sec_a_stored_secret_reads_back_as_it_was_stored(tmp_path):
    """SEC-SECRET-NO-NEWLINE, S (a search, not a proof): non-empty secrets
    of any characters but surrogates, some with a line break in them, put
    through a ``SecretBroker`` over the plaintext Store (a real Store in a
    temporary directory) and over ``MemoryBackend``. The keychain backends
    are not searched: they need the machine's keychain.

    A secret with ``\\n`` or ``\\r`` in it is refused; any other reads back
    from its reference exactly as it was stored.
    """

    store = Store(tmp_path / "inv.db")
    brokers = {
        "plaintext": SecretBroker(store, mode="plaintext"),
        "memory": SecretBroker(store, mode="auto", backends=[MemoryBackend()]),
    }

    @given(_SECRETS, st.sampled_from(["n1", "n2"]))
    def round_trip(secret, name):
        for backend, broker in brokers.items():
            if "\n" in secret or "\r" in secret:
                with pytest.raises(SecretBrokerError):
                    broker.put("inv", name, secret)
                continue
            ref = broker.put("inv", name, secret)
            assert broker.get(ref) == secret, (backend, secret)

    try:
        round_trip()
    finally:
        store.close()


@pytest.mark.xfail(
    strict=True,
    reason=(
        "SEC-SECRET-NO-NEWLINE counterexample: the plaintext Store reads an "
        "empty secret back as no secret (None), not as the empty string"
    ),
)
def test_sec_an_empty_secret_reads_back_as_it_was_stored(tmp_path):
    """SEC-SECRET-NO-NEWLINE, C: pinned ``""`` through the plaintext Store."""

    store = Store(tmp_path / "inv.db")
    try:
        broker = SecretBroker(store, mode="plaintext")
        assert broker.get(broker.put("inv", "name", "")) == ""
    finally:
        store.close()
