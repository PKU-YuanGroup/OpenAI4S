"""A model profile stores an absolute http(s) endpoint, or refuses the text.

A profile's base URL is normalised when it is stored, which drops the places
a credential is typed into: userinfo, query, fragment and path parameters.
The normaliser leaves a text it cannot parse as typed, so a mistyped URL was
stored whole, returned by the profile list and sealed into the profile's
revision history.

| rule | where | cases |
|------|-------|-------|
| a base URL that is not an absolute http(s) URL with a host and a numeric port is refused with a 400, and nothing is stored or changed | ``ModelProfileService.create`` and ``edit`` on a real Store | 11 malformed shapes x 2 doors |
| an accepted base URL is stored normalised, and what was typed into its userinfo, query, fragment or path parameters is in no stored row, revision or returned profile | the same two doors | 6 well-formed shapes x 2 doors |
| for any text, the stored endpoint is empty or an absolute http(s) URL with none of those parts | ``ModelProfileService._endpoint`` | Hypothesis, URL-shaped and arbitrary text |

The marker is assembled at run time and names no real credential.
"""

from __future__ import annotations

import json
from typing import Any
from urllib.parse import urlsplit

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from openai4s.config import Config
from openai4s.endpoint_identity import normalize_endpoint
from openai4s.llm import PROVIDERS
from openai4s.server.model_profiles import ModelProfileError, ModelProfileService
from openai4s.store import get_store

_MARKER = "S3" + "CR3T" + "-9f3a"
_GOOD = "https://api.example.org/v1"

_MALFORMED = [
    "https:/user:{m}@api.example.org/v1",
    "https:user:{m}@api.example.org",
    "user:{m}@api.example.org/v1",
    "api.example.org/v1?key={m}",
    "//user:{m}@api.example.org/v1",
    "ftp://user:{m}@api.example.org/v1",
    "file:///srv/{m}",
    "javascript:{m}",
    "https://user:{m}@api.example.org:abc/v1",
    "https://user:{m}@:8443/v1",
    "https://[::1/v1?key={m}",
    "https://api.example.org;key={m}",
    "https://api.example.org;key={m}/v1",
]
_WELL_FORMED = [
    "https://user:{m}@api.example.org/v1",
    "https://api.example.org/v1?api_key={m}",
    "https://api.example.org/v1#{m}",
    "https://api.example.org/v1;key={m}",
    "HTTP://user:{m}@192.168.1.5:8000/v1/",
    "https://{m}@[::1]:8443/v1",
]
_DOORS = ["create", "edit"]


@pytest.fixture
def service(tmp_path) -> ModelProfileService:
    store = get_store(Config(data_dir=tmp_path).db_path)
    return ModelProfileService(
        store, Config(data_dir=tmp_path), providers=lambda: PROVIDERS
    )


def _body(base_url: str) -> dict[str, Any]:
    return {"name": "lab", "provider": "chatgpt", "model": "m", "base_url": base_url}


def _stored(service: ModelProfileService) -> str:
    return json.dumps(service.store.list_model_profiles(), sort_keys=True)


def _send(service: ModelProfileService, door: str, base_url: str) -> dict[str, Any]:
    """Give ``base_url`` to one door; the public profile it answers with."""

    if door == "create":
        return service.create(_body(base_url))
    profile_id = service.create(_body(_GOOD))["id"]
    return service.edit(profile_id, {"base_url": base_url})[0]


@pytest.mark.parametrize("door", _DOORS)
@pytest.mark.parametrize("shape", _MALFORMED)
def test_a_text_that_is_not_an_absolute_http_url_is_refused(
    service: ModelProfileService, door: str, shape: str
) -> None:
    base_url = shape.format(m=_MARKER)
    if door == "edit":
        profile_id = service.create(_body(_GOOD))["id"]
    before = _stored(service)

    with pytest.raises(ModelProfileError) as refused:
        if door == "create":
            service.create(_body(base_url))
        else:
            service.edit(profile_id, {"name": "renamed", "base_url": base_url})

    assert refused.value.status_code == 400
    assert _MARKER not in str(refused.value)
    # Nothing was stored, and a refused edit left the row as it was: the
    # name sent beside the refused URL included.
    assert _stored(service) == before


@pytest.mark.parametrize("door", _DOORS)
@pytest.mark.parametrize("shape", _WELL_FORMED)
def test_an_accepted_url_is_stored_without_what_was_typed_around_it(
    service: ModelProfileService, door: str, shape: str
) -> None:
    base_url = shape.format(m=_MARKER)

    public = _send(service, door, base_url)

    assert public["base_url"] == normalize_endpoint(base_url)
    assert urlsplit(public["base_url"]).scheme in {"http", "https"}
    assert _MARKER not in json.dumps(public, sort_keys=True)
    # The stored rows hold every revision the profile ever had.
    assert _MARKER not in _stored(service)


@pytest.mark.parametrize("door", _DOORS)
def test_an_empty_base_url_stays_empty(service: ModelProfileService, door: str) -> None:
    assert _send(service, door, "")["base_url"] == ""


_URL_PARTS = st.sampled_from(
    [
        "https://",
        "http://",
        "https:/",
        "https:",
        "ftp://",
        "//",
        "",
        "user:" + _MARKER + "@",
        _MARKER + "@",
        "api.example.org",
        "192.168.1.5",
        "[::1]",
        "[::1",
        ":8443",
        ":abc",
        ":",
        "/v1",
        "/",
        ";key=" + _MARKER,
        "?api_key=" + _MARKER,
        "#" + _MARKER,
        " ",
    ]
)
_URL_SHAPED = st.lists(_URL_PARTS, min_size=0, max_size=7).map("".join)


@given(text=st.one_of(_URL_SHAPED, st.text(max_size=60)))
@example(text="https:/user:" + _MARKER + "@api.example.org/v1")
@example(text="user:" + _MARKER + "@api.example.org/v1")
@example(text="https://user:" + _MARKER + "@api.example.org:abc/v1")
@example(text="https://api.example.org/v1;key=" + _MARKER)
@example(text="https://api.example.org;key=" + _MARKER)
@example(text="   ")
def test_the_stored_endpoint_is_empty_or_an_absolute_http_url(text: str) -> None:
    try:
        stored = ModelProfileService._endpoint(text)
    except ModelProfileError as refused:
        assert refused.status_code == 400
        return

    if not text.strip():
        assert stored == ""
        return
    parts = urlsplit(stored)
    assert parts.scheme in {"http", "https"}, stored
    assert parts.hostname, stored
    assert parts.port is None or 0 <= parts.port <= 65535
    assert parts.username is None and parts.password is None, stored
    assert not parts.query and not parts.fragment and ";" not in parts.path, stored
    # A marker typed as a host or a path is routing detail and is kept; the
    # shapes above put it only where a credential goes.
    typed_as_routing = _MARKER in (parts.hostname or "") or _MARKER in parts.path
    assert typed_as_routing or _MARKER not in stored, stored
