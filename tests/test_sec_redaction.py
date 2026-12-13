"""Redaction leaves no secret behind, whatever text surrounds it.

Three redactors let a secret through:

* ``observability.redact_text`` split a line on the space character only and
  trimmed a fixed list of punctuation from each word. A token after a
  newline, a tab or an ideographic space, or before ``!``, ``?``, ``).`` or
  ``…``, was glued to its neighbours, read as "not opaque" and kept. So was a
  token after the two characters ``\\n`` that ``json.dumps`` writes for a
  newline, which is how a log message reaches the diagnostic bundle.
* ``mcp_protocol.redact_reflected_secret`` replaced the secret with
  ``[REDACTED]``, and the marker beside the text around it could spell the
  secret again: ``D]ZZ`` with the secret ``D]Z`` came out ``[REDACTED]Z``,
  which holds ``D]Z``; ``ED`` stayed in ``[REDACTED]`` itself; and a
  second redaction changed the answer again. A number whose digits are the
  secret was returned as it was.
* ``observability.redact_url`` read a query with ``parse_qsl``, which splits
  on ``&`` only, so in ``?a=1;api_key=SECRET`` the secret was the value of
  ``a`` and kept, though a server that also splits on ``;`` reads it as
  ``api_key``.

Now a credential-shaped token is judged as a run of the characters a token is
made of, whatever is around it; a reflected secret is replaced by a marker
that spells it with no neighbour, a number whose JSON text holds it is
replaced as text, and a second redaction changes nothing; and a
credential-named parameter after a ``;`` has its value fingerprinted.
"""

from __future__ import annotations

import itertools
import json
from urllib.parse import parse_qsl, urlsplit

import pytest
from hypothesis import assume, given
from hypothesis import strategies as st

from openai4s.mcp_protocol import redact_reflected_secret
from openai4s.observability import _looks_opaque, redact, redact_text, redact_url

# Built at run time, so the source holds no key-shaped literal.
TOKEN = "sk-proj-" + "AAAA1111BBBB2222CCCC3333"

#: The characters a credential-shaped token is made of (``_looks_opaque``).
_TOKEN_LETTERS = set(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_.+/=:"
)


# ---------------------------------------------------------------------------
# redact_text
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "line",
    [
        "key {TOK}",
        "key\n{TOK}",
        "key:\t{TOK}",
        "key=　{TOK}",
        "the key is {TOK}!",
        "is it {TOK}?",
        "(see {TOK}).",
        "key {TOK}…",
        "key\r\n{TOK}\r\n",
        "«{TOK}»",
        "key {TOK}",
    ],
)
def test_a_token_is_redacted_whatever_character_sets_it_off(line):
    assert TOKEN not in redact_text(line.format(TOK=TOKEN))


def test_a_url_after_a_newline_is_still_read_as_a_url():
    """A query value is judged by its parameter's name, so a short token
    under ``token=`` is redacted though it is too short to read as opaque --
    which needs the URL to be found after a newline or a tab too."""

    short = "abc123XYZ9"
    for line in (
        f"listening\nhttp://127.0.0.1:8760/?token={short}",
        f"listening:\thttp://127.0.0.1:8760/?token={short}",
    ):
        assert short not in redact_text(line), line


def test_a_token_in_a_log_message_does_not_reach_the_bundle_text():
    """The bundle's path: ``redact`` on the record, ``json.dumps``, then
    ``redact_text``. ``json.dumps`` writes the newline as the two characters
    ``\\n``, so the token arrives glued to ``failed\\n``."""

    record = redact({"msg": f"auth failed\n{TOKEN}"})
    assert TOKEN not in redact_text(json.dumps(record))


#: A separator: any character that cannot be part of a token.
_SEPARATOR = st.characters(
    blacklist_categories=("Cs",),
).filter(lambda ch: ch not in _TOKEN_LETTERS)
_TOKENS = st.from_regex(r"[A-Za-z][A-Za-z0-9_+=-]{22,40}[0-9]", fullmatch=True)


@given(
    st.text(max_size=12),
    _SEPARATOR,
    _TOKENS,
    _SEPARATOR,
    st.text(max_size=12),
)
def test_a_token_set_off_by_any_separator_is_redacted(
    left, before, token, after, right
):
    """S (a search): a credential-shaped token, set off on each side by any
    character that cannot be part of a token (or by the start or end of the
    line), with any text around that holds no URL (``://``; a URL's query
    values are ``redact_url``'s to judge, by parameter name).

    The token is in no part of the answer."""

    assert _looks_opaque(token)
    assume("://" not in left + right)
    for line in (
        left + before + token + after + right,
        token + after + right,
        left + before + token,
    ):
        assert token not in redact_text(line), line


def test_ordinary_prose_and_paths_are_kept_as_written():
    """What the run reading must not eat: words, paths, a short hash."""

    for line in (
        "kernel restarted after a failed cell in /api/v1/frames/abc",
        "wrote\t/Users/someone/project/results_2026_batch3_final.csv\n",
        "commit 0123456789ab　done!",
        "Status: 200 (OK).",
    ):
        assert redact_text(line) == line


# ---------------------------------------------------------------------------
# redact_reflected_secret
# ---------------------------------------------------------------------------

MARKER = "[REDACTED]"


def _texts(value):
    """Every string and key in ``value``, and the JSON text of every number."""

    if isinstance(value, str):
        yield value
    elif isinstance(value, bool) or value is None:
        return
    elif isinstance(value, (int, float)):
        yield json.dumps(value)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _texts(item)
    elif isinstance(value, dict):
        for key, item in value.items():
            yield str(key)
            yield from _texts(item)


@pytest.mark.parametrize(
    ("secret", "value"),
    [
        ("D]Z", "D]ZZ"),
        ("ED", "x ED y"),
        ("Z[", "ZZ["),
        ("]", "a]b"),
        # The stand-in must not hold the secret's letters either.
        ("]*", "]]**"),
        ("*[", "**[["),
        # Nor may the suffix that keeps two keys apart spell it.
        ("#", {"#": 1, MARKER: 2}),
        ("D]#2", {"D]#2": 1, MARKER: 2}),
        ("2", {"2": 1, MARKER: 2}),
        ("1234", 1234),
        ("12345678", {"n": 12345678}),
        ("1.5", [1.5, 2]),
    ],
)
def test_a_reflected_secret_is_in_no_part_of_the_answer(secret, value):
    once = redact_reflected_secret(value, secret)
    for text in _texts(once):
        assert secret not in text, (secret, value, once)
    assert redact_reflected_secret(once, secret) == once


def test_a_secret_the_marker_does_not_spell_is_replaced_by_the_marker():
    """The marker everyone reads is kept wherever it is safe."""

    secret = "sk-test-0123456789abcdef"
    payload = {"echo": f"key {secret}!", secret: [secret, 7]}
    assert redact_reflected_secret(payload, secret) == {
        "echo": f"key {MARKER}!",
        MARKER: [MARKER, 7],
    }


_PIECES = "[]REDACT#2Zx"


def _all_texts(alphabet, longest):
    for length in range(longest + 1):
        for letters in itertools.product(alphabet, repeat=length):
            yield "".join(letters)


def test_no_short_secret_is_spelled_again_in_any_short_text():
    """P (exhaustive): every secret of one to three characters and every text
    of up to three characters over ``[ ] R E D # 2 Z``, the marker's own
    letters and its neighbours.

    The secret is not in the answer, and a second redaction changes nothing.
    """

    alphabet = "[]RED#2Z"
    texts = list(_all_texts(alphabet, 3))
    for secret in _all_texts(alphabet, 3):
        if not secret:
            continue
        for text in texts:
            once = redact_reflected_secret(text, secret)
            assert secret not in once, (secret, text, once)
            assert redact_reflected_secret(once, secret) == once, (secret, text)


@st.composite
def _secret_and_tree(draw):
    secret = draw(
        st.one_of(
            st.text(alphabet=_PIECES, min_size=1, max_size=4),
            st.text(min_size=1, max_size=8),
            st.integers(0, 10**6).map(str),
        )
    )
    piece = st.one_of(
        st.just(secret),
        st.just(MARKER),
        st.just("#2"),
        st.text(alphabet=_PIECES, max_size=3),
        st.text(max_size=4),
    )
    text = st.lists(piece, max_size=4).map("".join)
    leaf = st.one_of(
        text,
        st.integers(),
        st.integers(0, 10**6).map(
            lambda n: int(f"{n}{secret}") if secret.isdigit() else n
        ),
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


@given(_secret_and_tree())
def test_a_reflected_secret_never_survives_and_a_second_pass_changes_nothing(drawn):
    """S (a search): any secret (the marker's own letters, any text, any run
    of digits) and a JSON tree whose strings and keys are joined from it, the
    marker, ``#2`` and other text, with numbers that may hold its digits.

    The secret is in no string, no key and the JSON text of no number of the
    answer; no field and no item is dropped; a second redaction changes
    nothing."""

    secret, tree = drawn
    once = redact_reflected_secret(tree, secret)
    for text in _texts(once):
        assert secret not in text, (secret, tree, once)
    if isinstance(tree, dict):
        assert len(once) == len(tree)
    if isinstance(tree, list):
        assert len(once) == len(tree)
    assert redact_reflected_secret(once, secret) == once


# ---------------------------------------------------------------------------
# redact_url
# ---------------------------------------------------------------------------

SECRET = "SECRETVALUE123456"


@pytest.mark.parametrize(
    "url",
    [
        f"https://api.example/x?a=1&api_key={SECRET}",
        f"https://api.example/x?a=1;api_key={SECRET}",
        f"https://api.example/x?a=1;b=2;access_token={SECRET}&c=3",
        f"https://api.example/x?=1;Token={SECRET}",
        f"https://api.example/x?q=a;sig={SECRET};z=9",
    ],
)
def test_a_credential_after_a_semicolon_is_redacted(url):
    redacted = redact_url(url)
    assert SECRET not in redacted, redacted
    assert redacted.startswith("https://api.example/x?")


def test_other_pieces_after_a_semicolon_are_kept():
    """Only a credential-named ``name=value`` is fingerprinted: the rest of
    the value reads back as it was."""

    for value in ("a;page=2", "a;page=2;token", "a;;b=", "a;token="):
        redacted = redact_url(f"https://api.example/x?q={value}")
        assert parse_qsl(urlsplit(redacted).query, keep_blank_values=True) == [
            ("q", value)
        ], redacted


_CREDENTIAL_NAMES = ("api_key", "access_token", "Token", "sig", "client_secret")
_PLAIN_NAMES = ("q", "page", "db", "id")
_URL_SECRET = st.from_regex(r"Q[A-Z0-9]{11,23}", fullmatch=True)


@st.composite
def _query_with_secrets(draw):
    pairs, secrets = [], []
    for _ in range(draw(st.integers(1, 6))):
        if draw(st.booleans()):
            secret = draw(_URL_SECRET)
            secrets.append(secret)
            pairs.append(f"{draw(st.sampled_from(_CREDENTIAL_NAMES))}={secret}")
        else:
            plain = draw(st.text(alphabet="abcdefghij0123456789", max_size=8))
            pairs.append(f"{draw(st.sampled_from(_PLAIN_NAMES))}={plain}")
    query = pairs[0]
    for pair in pairs[1:]:
        query += draw(st.sampled_from(["&", ";"])) + pair
    return f"https://api.example.org/v1?{query}", secrets


@given(_query_with_secrets())
def test_no_credential_survives_whichever_separator_joins_the_query(drawn):
    """S (a search): a query of credential-named and other parameters joined
    by ``&`` and ``;`` in any mix. No credential value survives."""

    url, secrets = drawn
    redacted = redact_url(url)
    for secret in secrets:
        assert secret not in redacted, (url, redacted)
