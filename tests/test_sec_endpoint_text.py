"""A printed model endpoint carries none of the userinfo, query, fragment or
path parameters of what was configured, whatever text that was.

| rule | where | cases |
|---|---|---|
| the shown endpoint holds no secret part of the input | `doctor._sanitize_endpoint` (the `openai4s doctor` model line) | Hypothesis over scheme x userinfo x host x port x path x params x query x fragment spellings, plus the pinned malformed spellings |
| the shown endpoint is a clean http(s) URL or fixed text, and never raises | `doctor._sanitize_endpoint` | Hypothesis over URL-shaped and arbitrary text |
| the identity spelling drops path parameters | `endpoint_identity.normalize_endpoint` | parametrized `;key=` forms |
| the same rule at each printing surface | `doctor.report(--network)`, onboarding `web_status`, `openai4s run`'s failure message | pinned malformed spellings through real Config / Store rows |

Printed endpoints fell back to the text as typed whenever the parser found
no host: `https:/user:pass@host` came back with the slash doubled and the
password in it, `user:pass@host` came back whole, a port that is not a
number raised, and `;key=` path parameters were kept. Each surface now
prints `endpoint_identity.display_endpoint`: the normalised form of an
absolute http(s) URL, or fixed text.
"""

from __future__ import annotations

import json
from urllib.parse import urlsplit

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from openai4s import doctor
from openai4s.config import Config, LLMConfig
from openai4s.endpoint_identity import normalize_endpoint

#: Assembled at run time, and spelled so no scheme, host, port or path below
#: can contain it. Compared case-insensitively: a host is printed lower-cased.
MARK = "Zq" + "7" + "Kv"
#: The fixed text a printing surface shows for a value it cannot take apart.
UNPARSEABLE = "<unparseable endpoint>"
REDACTED_SUFFIX = " (credentials redacted)"

_SCHEMES = (
    "https://",
    "http://",
    "HTTPS://",
    "Http://",
    "https:/",
    "https:",
    "https:///",
    "//",
    "",
    "ftp://",
    "file://",
    "ws://",
    " https://",
    "https://\t",
)
_USERINFO = (
    "",
    "{m}@",
    "user:{m}@",
    ":{m}@",
    "{m}:@",
    "user%3A{m}@",
    "user:{m}@decoy.example@",
    "user:{m}\\@",
)
_HOSTS = ("api.example.org", "API.Example.org", "127.0.0.1", "[::1]", "localhost", "")
_PORTS = ("", ":8000", ":443", ":0", ":", ":99999", ":abc", ":{m}")
_PATHS = ("", "/", "/v1", "/v1/", "/api/v3")
_PARAMS = ("", ";{m}", ";key={m}", ";a=1;key={m}")
_TAILS = ("", "/chat")
_QUERIES = ("", "?", "?key={m}", "?{m}", "?a=1&key={m}")
_FRAGMENTS = ("", "#", "#{m}")
_TRAILERS = ("", " ", "\n", "\t")

#: Every spelling the finding was measured with, the secret part marked.
PINNED = (
    "https://user:{m}@api.example.org/v1",
    "https://{m}@api.example.org/v1",
    "https://api.example.org/v1?key={m}",
    "https://api.example.org/v1#{m}",
    "https://api.example.org/v1;key={m}",
    "user:{m}@api.example.org/v1",
    "api.example.org:{m}@x/v1",
    "//user:{m}@api.example.org/v1",
    "https://user:{m}@/v1",
    "https://user:{m}@api.example.org:99999/v1",
    "https://user:{m}@api.example.org:abc/v1",
    "https://user:{m}@[::1]:8000/v1",
    "HTTPS://user:{m}@API.example.org/v1",
    "http://user:{m}@127.0.0.1:8000",
    " https://user:{m}@api.example.org/v1 ",
    "https://user%3A{m}@api.example.org/v1",
    "https://api.example.org\\@user:{m}/v1",
    "ftp://user:{m}@api.example.org/v1",
    "https:user:{m}@api.example.org/v1",
    "https:/user:{m}@api.example.org/v1",
    "https://user:{m}@api.example.org@other.org/v1",
    "https://user:{m}@api.example.org\t/v1",
    "https://user:{m}@api.example.org/v1\n",
    "https://api.example.org;key={m}",
    "https://api.example.org;{m}/v1",
    "https://api.example.org&key={m}/v1",
)

#: Spellings with no host the parser can find: each must print as fixed text.
MALFORMED = (
    "https:/user:{m}@127.0.0.1:11434/v1",
    "user:{m}@127.0.0.1:11434/v1",
    "https:user:{m}@127.0.0.1/v1",
    "https://user:{m}@127.0.0.1:abc/v1",
    "https://127.0.0.1;key={m}",
    "https://127.0.0.1;key={m}/v1",
)


def _marked(template: str) -> str:
    return template.replace("{m}", MARK)


def _holds_mark(text: str) -> bool:
    return MARK.lower() in text.lower()


def _shown(text: str) -> str:
    """What the doctor line prints, without its trailing redaction notice."""
    shown = doctor._sanitize_endpoint(text)
    return shown[: -len(REDACTED_SUFFIX)] if shown.endswith(REDACTED_SUFFIX) else shown


def _assert_clean_or_fixed(shown: str) -> None:
    if shown in ("", UNPARSEABLE):
        return
    parts = urlsplit(shown)
    assert parts.scheme in ("http", "https"), shown
    assert parts.hostname, shown
    assert parts.username is None and parts.password is None, shown
    assert parts.query == "" and parts.fragment == "", shown
    assert ";" not in parts.path, shown
    assert "?" not in shown and "#" not in shown, shown


# --------------------------------------------------------------------------
# the doctor line
# --------------------------------------------------------------------------


@pytest.mark.parametrize("template", PINNED)
def test_a_pinned_spelling_prints_no_secret_part(template):
    shown = doctor._sanitize_endpoint(_marked(template))
    assert not _holds_mark(shown), shown
    _assert_clean_or_fixed(_shown(_marked(template)))


@given(
    st.tuples(
        st.sampled_from(_SCHEMES),
        st.sampled_from(_USERINFO),
        st.sampled_from(_HOSTS),
        st.sampled_from(_PORTS),
        st.sampled_from(_PATHS),
        st.sampled_from(_PARAMS),
        st.sampled_from(_TAILS),
        st.sampled_from(_QUERIES),
        st.sampled_from(_FRAGMENTS),
        st.sampled_from(_TRAILERS),
    )
)
@example(("https:/", "user:{m}@", "api.example.org", "", "/v1", "", "", "", "", ""))
@example(("", "user:{m}@", "api.example.org", "", "/v1", "", "", "", "", ""))
@example(("https://", "", "api.example.org", "", "/v1", ";key={m}", "", "", "", ""))
@example(("https://", "", "api.example.org", "", "", ";{m}", "", "", "", ""))
@example(
    ("https://", "user:{m}@", "api.example.org", ":abc", "/v1", "", "", "", "", "")
)
def test_no_secret_part_of_a_configured_url_is_printed(pieces):
    text = _marked("".join(pieces))
    shown = doctor._sanitize_endpoint(text)
    assert not _holds_mark(shown), (text, shown)
    _assert_clean_or_fixed(_shown(text))


_URLISH = st.text(alphabet=st.sampled_from(list("htpsHTP:/@;?#[]%.:-_aZ09\\ \t=")))


@given(st.one_of(st.text(), st.tuples(st.sampled_from(_SCHEMES), _URLISH).map("".join)))
@example("https:/user:x@h/v1")
@example("https://h:99999/v1")
@example("https://[::1/v1")
@example("http://a\\@b:c/v1")
def test_whatever_text_is_given_the_line_is_a_clean_url_or_fixed_text(text):
    _assert_clean_or_fixed(_shown(text))


def test_the_routing_detail_of_a_well_formed_url_is_still_printed():
    shown = doctor._sanitize_endpoint(_marked("https://user:{m}@[::1]:8000/v1;k={m}"))
    assert shown == "https://[::1]:8000/v1" + REDACTED_SUFFIX
    assert doctor._sanitize_endpoint("http://127.0.0.1:11434/v1") == (
        "http://127.0.0.1:11434/v1"
    )


# --------------------------------------------------------------------------
# the identity spelling
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "template",
    [
        "https://api.example.org/v1;key={m}",
        "https://api.example.org/v1;{m}",
        "https://api.example.org/v1;a=1;key={m}",
        "https://api.example.org/v1;key={m}/chat",
        "https://user:{m}@api.example.org/v1;key={m}?q={m}#{m}",
    ],
)
def test_the_identity_spelling_drops_path_parameters(template):
    normal = normalize_endpoint(_marked(template))
    assert not _holds_mark(normal), normal
    assert normal == "https://api.example.org/v1"


# --------------------------------------------------------------------------
# each surface that prints a configured endpoint
# --------------------------------------------------------------------------


@pytest.fixture
def cfg(tmp_path):
    (tmp_path / "skills").mkdir()
    return Config(
        data_dir=tmp_path / "data",
        llm=LLMConfig(provider="chatgpt", api_key="test-key", model="test-model"),
    )


def _refusing(status):
    from openai4s.llm.models import TransportError

    def send(_llm):
        raise TransportError("LLM HTTP error", provider="chatgpt", status=status)

    return send


@pytest.mark.parametrize("status", [401, 404, None])
@pytest.mark.parametrize("template", MALFORMED)
def test_the_doctor_network_check_prints_no_secret_part(cfg, template, status):
    from openai4s.store import get_store

    get_store(cfg.db_path).set_setting("llm_base_url", _marked(template))
    result = doctor.report(cfg, live_model=_refusing(status))
    blob = json.dumps(result) + doctor.render(result)
    assert not _holds_mark(blob)
    check = next(item for item in result["checks"] if item["name"] == "model")
    assert UNPARSEABLE in check["detail"]


@pytest.mark.parametrize("template", MALFORMED + PINNED)
def test_the_onboarding_status_prints_no_secret_part(cfg, template):
    from openai4s.llm.registry import provider_specs
    from openai4s.onboarding import OnboardingService
    from openai4s.store import get_store

    store = get_store(cfg.db_path)
    store.set_setting("llm_base_url", _marked(template))
    payload = OnboardingService(cfg, store, provider_specs()).web_status()
    assert not _holds_mark(json.dumps(payload)), payload["base_url"]
    _assert_clean_or_fixed(payload["base_url"])


def test_the_onboarding_status_keeps_the_identity_spelling_of_a_good_url(cfg):
    from openai4s.llm.registry import provider_specs
    from openai4s.onboarding import OnboardingService
    from openai4s.store import get_store

    store = get_store(cfg.db_path)
    typed = _marked("HTTPS://user:{m}@API.example.org:443/v1/?k={m}")
    store.set_setting("llm_base_url", typed)
    payload = OnboardingService(cfg, store, provider_specs()).web_status()
    assert (
        payload["base_url"]
        == normalize_endpoint(typed)
        == ("https://api.example.org/v1")
    )


@pytest.mark.parametrize("status", [404, None])
@pytest.mark.parametrize("template", MALFORMED)
def test_a_failed_run_prints_no_secret_part(tmp_path, template, status):
    from openai4s.cli.main import _run_llm_failure
    from openai4s.llm.models import TransportError

    cfg = Config(
        data_dir=tmp_path / "data",
        llm=LLMConfig(
            provider="chatgpt",
            api_key="test-key",
            model="test-model",
            base_url=_marked(template),
        ),
    )
    payload = _run_llm_failure(TransportError("LLM error", status=status), cfg)
    assert not _holds_mark(json.dumps(payload)), payload["error"]
    assert UNPARSEABLE in payload["error"]
