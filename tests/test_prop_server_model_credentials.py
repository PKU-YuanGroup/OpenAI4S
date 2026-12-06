"""Property test for where a model credential may be sent.

| Bug class | Property | Fixes |
| --- | --- | --- |
| A key went to an endpoint it was not entered for: a pinned revision's old endpoint, a proxy an empty base URL resolved to, a local server, a member's key to a pinned proxy | ``test_a_key_goes_only_to_the_provider_and_endpoint_it_was_entered_for`` | efc506dee, 5076d6725, f7c35d5a7, f062a0515 |
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest import mock
from urllib.parse import urlsplit

from hypothesis import example, given
from hypothesis import strategies as st

from openai4s.config import Config, LLMConfig
from openai4s.endpoint_identity import normalize_endpoint
from openai4s.llm import provider_specs
from openai4s.server.model_profiles import ModelProfileService

_PROVIDERS = ("ark", "chatgpt", "openai_responses", "claude")
_PROFILE_KEY = "k-profile-0123456789abcdef"
_DAEMON_KEY = "k-daemon-0123456789abcdef"
#: Never created: the credential rule reads no file.
_DATA_DIR = Path(tempfile.gettempdir()) / "prop-credentials-unused"


def _env_key(provider: str) -> str:
    return f"k-env-{provider}-0123456789abcdef"


#: Where a profile or revision can point: nothing (the provider's endpoint,
#: as the environment resolves it), a provider's own endpoint, a proxy, and a
#: local server by loopback or private address.
def _urls() -> st.SearchStrategy[str]:
    official = [str(provider_specs()[p]["base_url"]) for p in _PROVIDERS]
    return st.sampled_from(
        [
            "",
            *official,
            "https://proxy.example/v1",
            "http://127.0.0.1:11434/v1",
            "http://192.168.1.5:8000/v1",
        ]
    )


_LOCAL_HOSTS = {"127.0.0.1", "192.168.1.5"}


def _relevant(name: str) -> bool:
    return "API_KEY" in name or "BASE_URL" in name or name.startswith("OPENAI4S_LLM_")


@st.composite
def _setting(draw: st.DrawFn) -> dict[str, Any]:
    environment = {}
    for provider in _PROVIDERS:
        upper = provider.upper()
        if draw(st.booleans()):
            environment[f"OPENAI4S_{upper}_API_KEY"] = _env_key(provider)
        if draw(st.integers(0, 3)) == 0:
            environment[f"OPENAI4S_{upper}_BASE_URL"] = (
                f"https://proxy-{provider}.example/v1"
            )
    profile = {
        "profile_id": "mp-1",
        "provider": draw(st.sampled_from(_PROVIDERS)),
        "base_url": draw(_urls()),
        "model": "m",
        "api_key": draw(st.sampled_from(["", _PROFILE_KEY])),
    }
    revision = None
    if draw(st.booleans()):
        revision = {
            "provider": draw(st.sampled_from([profile["provider"], *_PROVIDERS])),
            "base_url": draw(st.sampled_from([profile["base_url"], draw(_urls())])),
            "model": draw(st.sampled_from(["m", "m2"])),
        }
    return {"environment": environment, "profile": profile, "revision": revision}


@given(_setting())
# A keyless profile Customize's local discovery adds, while its provider's
# cloud key is exported.
@example(
    setting={
        "environment": {"OPENAI4S_CHATGPT_API_KEY": _env_key("chatgpt")},
        "profile": {
            "profile_id": "mp-1",
            "provider": "chatgpt",
            "base_url": "http://127.0.0.1:11434/v1",
            "model": "m",
            "api_key": "",
        },
        "revision": None,
    }
)
def test_a_key_goes_only_to_the_provider_and_endpoint_it_was_entered_for(
    setting: dict[str, Any],
) -> None:
    """A model request carries a profile's key only to the provider and
    endpoint the profile names now (an empty base URL meaning the endpoint
    the environment resolves for its provider), a provider's environment key
    only to that provider's own endpoint, the daemon's key only to the
    daemon's, nothing inherited to a local server, and a member's own key
    only to its provider's https endpoint; a profile's own key does reach
    its own endpoint.

    Generalises: efc506dee, 5076d6725, f7c35d5a7, f062a0515
    """
    kept = {name: value for name, value in os.environ.items() if not _relevant(name)}
    with mock.patch.dict(os.environ, {**kept, **setting["environment"]}, clear=True):
        cfg = Config(
            data_dir=_DATA_DIR, llm=LLMConfig(provider="ark", api_key=_DAEMON_KEY)
        )
        service = ModelProfileService(
            SimpleNamespace(secrets=None), cfg, providers=provider_specs
        )
        profile, revision = setting["profile"], setting["revision"]

        def endpoint(provider: str, base_url: str) -> str:
            if base_url:
                return normalize_endpoint(base_url)
            override = setting["environment"].get(
                f"OPENAI4S_{provider.upper()}_BASE_URL"
            )
            return normalize_endpoint(
                override or str(provider_specs()[provider]["base_url"])
            )

        destination = revision or profile
        to = (
            destination["provider"],
            endpoint(destination["provider"], destination["base_url"]),
        )
        local = urlsplit(to[1]).hostname in _LOCAL_HOSTS

        key = service.credential(profile, revision).api_key

        if key == _PROFILE_KEY:
            assert to == (
                profile["provider"],
                endpoint(profile["provider"], profile["base_url"]),
            )
        elif key == _DAEMON_KEY:
            assert to == ("ark", endpoint("ark", ""))
        elif key:
            assert key == _env_key(to[0])
            assert to[1] == endpoint(to[0], "") and not local
        if local and not profile["api_key"]:
            assert key == ""
        if profile["api_key"] and (
            revision is None
            or to
            == (profile["provider"], endpoint(profile["provider"], profile["base_url"]))
        ):
            assert key == _PROFILE_KEY

        member = LLMConfig(
            provider=destination["provider"],
            base_url=destination["base_url"],
            model="m",
            api_key="k-member-0123456789abcdef",
        )
        if service.user_key_applies(member):
            sent_to = normalize_endpoint(member.base_url or "")
            assert sent_to == normalize_endpoint(
                str(provider_specs()[to[0]]["base_url"])
            )
            assert urlsplit(sent_to).scheme == "https" and not local
