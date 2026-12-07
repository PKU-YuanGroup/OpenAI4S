"""Property tests for what a shared diagnostics bundle may carry.

| bug class | property | fixes |
|---|---|---|
| caller text left the archive by its shape, its type or inside a URL | `test_a_shared_diagnostic_carries_no_caller_text` | 02e219517, 41910b881, 852ec0b49 |
"""

from __future__ import annotations

import json

from hypothesis import example, given
from hypothesis import strategies as st

from openai4s import diagnostics
from openai4s.observability import redact_text

#: Values a person never chose to share. Hex ones have the shape of an id or a
#: fingerprint; the rest are a phrase, a path and a command.
_CANARIES = (
    "a1b2c3d4e5f60718",
    "1" * 32,
    "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
    "privatecohortalpha",
    "/srv/lab/patient-42",
    "rm -rf ~/Datasets",
)


class _Alias(str):
    """A string whose own methods claim to be an allowed literal."""

    claim = "error"

    def __eq__(self, other):  # noqa: D105 - the point is to lie
        return True

    def __hash__(self):
        return hash(self.claim)

    def lower(self):
        return self.claim


def _alias(text: str, claim: str) -> _Alias:
    value = _Alias(text)
    value.claim = claim
    return value


_LITERALS = ("error", "warning", "web", "ok", "unhandled_exception", "3.12.1")
_KEYS = (*diagnostics._ARCHIVE_FIELDS, "msg", "path", "cmd")


@st.composite
def _value(draw):
    canary = draw(st.sampled_from(_CANARIES))
    return draw(
        st.sampled_from(
            (
                canary,
                _alias(canary, draw(st.sampled_from(_LITERALS))),
                [canary],
                {"nested": canary},
                f"{draw(st.sampled_from(_LITERALS))} {canary}",
                draw(st.sampled_from(_LITERALS)),
                draw(st.integers(-5, 5)),
                True,
            )
        )
    )


def _strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for key, item in value.items():
            yield from _strings(key)
            yield from _strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)


@given(
    record=st.dictionaries(st.sampled_from(_KEYS), _value(), max_size=8),
    lines=st.lists(
        st.tuples(
            st.sampled_from(("Traceback (most recent call last)", "warn", "x")),
            st.sampled_from(_CANARIES),
        ),
        max_size=4,
    ),
    token=st.text(
        alphabet="ABCDEFGHJKMNPQRSTUVWXYZabcdefghjkmnpqrstuvwxyz23456789",
        min_size=32,
        max_size=40,
    ),
)
@example(
    record={
        "surface": _alias("privatecohortalpha", "web"),
        "event": _alias("/srv/lab/patient-42", "unhandled_exception"),
        "level": _alias("rm -rf ~/Datasets", "error"),
        "status": _alias("a1b2c3d4e5f60718", "ok"),
    },
    lines=[],
    token="A" * 32,
)
def test_a_shared_diagnostic_carries_no_caller_text(record, lines, token):
    """A structured log line, a plain one and the daemon's banner URL reach
    the archive without a single caller-chosen string: closed-set literals are
    this module's own, every other value is a fingerprint, a count or gone.

    Generalises: 02e219517, 41910b881, 852ec0b49.
    """

    structured = diagnostics._archive_structured(record)
    plain = diagnostics._archive_plain([f"{head} {canary}" for head, canary in lines])
    banner = redact_text(
        f"openai4s listening at http://127.0.0.1:8760/?token={token} (model=m)"
    )
    shared = json.dumps([structured, plain], ensure_ascii=False)
    for canary in _CANARIES:
        assert canary not in shared
    assert token not in banner
    for text in _strings(structured):
        assert type(text) is str
