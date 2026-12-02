"""R1-ART-22: an exact-version read carries a strong validator.

`GET /artifacts/versions/{id}` serves only bytes whose SHA-256 it has just
verified against the version row, so that hash names the representation
exactly. The route sent no validator, so `If-None-Match` was ignored (every
revisit re-sent the body) and `If-Range` could never be confirmed: a resumed
download or a PDF viewer's range request got the whole file. The route now
sends `ETag: "sha256-<hex>"`, answers a matching `If-None-Match` with 304,
and keeps a `Range` whose `If-Range` is exactly that tag (a weak or another
tag, or a date, still gets the whole body). The current-Artifact route, whose
bytes have no such hash, is unchanged.
"""

from __future__ import annotations

import hashlib

import pytest

from openai4s.server import gateway as gateway_mod
from tests.test_r1_art_byte_ranges import _BODY, _get, _routes, served  # noqa: F401

_TAG = f'"sha256-{hashlib.sha256(_BODY).hexdigest()}"'


@pytest.mark.parametrize("staged", [False, True], ids=["in_memory", "staged_stream"])
def test_the_exact_read_honours_its_validator(
    served, monkeypatch, staged  # noqa: F811
):
    cfg, runner, record = served
    if staged:
        monkeypatch.setattr(gateway_mod, "_STATIC_STREAM_BYTES", 4)
    route = _routes(record)[0]

    status, headers, body = _get(cfg, runner, route)
    assert (status, body) == (200, _BODY)
    assert headers["ETag"] == _TAG

    for tag in (_TAG, f"W/{_TAG}", f'"other", {_TAG}', "*"):
        status, headers, body = _get(cfg, runner, route, {"If-None-Match": tag})
        assert (status, body) == (304, b""), tag
        assert headers["ETag"] == _TAG
        assert headers["X-Content-Type-Options"] == "nosniff"
    status, _headers, body = _get(cfg, runner, route, {"If-None-Match": '"other"'})
    assert (status, body) == (200, _BODY)

    status, headers, body = _get(
        cfg, runner, route, {"Range": "bytes=2-5", "If-Range": _TAG}
    )
    assert (status, body) == (206, _BODY[2:6])
    assert headers["Content-Range"] == "bytes 2-5/30"
    for validator in ('"other"', f"W/{_TAG}", "Wed, 21 Oct 2026 07:28:00 GMT"):
        status, _headers, body = _get(
            cfg, runner, route, {"Range": "bytes=2-5", "If-Range": validator}
        )
        assert (status, body) == (200, _BODY), validator


def test_the_current_artifact_read_has_no_validator(served):  # noqa: F811
    cfg, runner, record = served
    route = _routes(record)[1]

    status, headers, body = _get(cfg, runner, route, {"If-None-Match": _TAG})
    assert (status, body) == (200, _BODY)
    assert "ETag" not in headers
    status, _headers, body = _get(
        cfg, runner, route, {"Range": "bytes=2-5", "If-Range": _TAG}
    )
    assert (status, body) == (200, _BODY)
