"""Property tests for how an API key is resolved from its sources.

| bug class | property | fixes |
|---|---|---|
| a template stub from .env.example was taken for a key, or shadowed a real key further down the chain | `test_an_api_key_is_the_first_real_value_along_its_chain` | 484f4d892, cf76e6eca |
"""

from __future__ import annotations

import os
import unittest.mock

from hypothesis import example, given
from hypothesis import strategies as st

from openai4s import config
from openai4s.server.model_profiles import clean_api_key, resolve_profile_key

# The stubs the two fixes name: what a .env copied from .env.example holds.
_STUBS = ("your-api-key-here", "your_api_key", "changeme", "placeholder")


@st.composite
def _value(draw: st.DrawFn) -> str | None:
    """One source's value: unset, blank, a stub in any case, or a key."""
    pad = st.sampled_from(("", " ", "\t", "  \n"))
    kind = draw(st.sampled_from(("unset", "blank", "stub", "key")))
    if kind == "unset":
        return None
    if kind == "blank":
        return draw(pad)
    if kind == "stub":
        stub = draw(st.sampled_from(_STUBS))
        flips = draw(st.lists(st.booleans(), min_size=len(stub), max_size=len(stub)))
        body = "".join(c.upper() if up else c for c, up in zip(stub, flips))
    else:
        body = draw(st.from_regex(r"sk-[A-Za-z0-9]{4,10}", fullmatch=True))
    return draw(pad) + body + draw(pad)


def _first_real(values: list[str | None]) -> str:
    for raw in values:
        value = (raw or "").strip()
        if value and value.lower() not in config._PLACEHOLDER_API_KEYS:
            return value
    return ""


@given(
    provider=st.sampled_from(sorted(config._NATIVE_KEY_ENV)),
    chain=st.lists(_value(), min_size=5, max_size=5),
)
@example(provider="ark", chain=[None, "your-api-key-here", "sk-real1", None, None])
@example(provider="claude", chain=[None, None, None, "ChangeMe", "sk-real2"])
def test_an_api_key_is_the_first_real_value_along_its_chain(
    provider: str, chain: list[str | None]
) -> None:
    """Every reader of an API key takes the first source whose trimmed value
    is neither empty nor a template stub, and never hands a stub on.

    Generalises: 484f4d892, cf76e6eca.
    """
    field, specific, generic, *native = chain
    natives = config._NATIVE_KEY_ENV[provider]
    env_name = provider.upper().replace("-", "_")
    with unittest.mock.patch.dict(os.environ):
        for name in [n for n in os.environ if n.endswith("_API_KEY")]:
            del os.environ[name]
        sources = {
            f"OPENAI4S_{env_name}_API_KEY": specific,
            "OPENAI4S_LLM_API_KEY": generic,
            **dict(zip(natives, native)),
        }
        for name, value in sources.items():
            if value is not None:
                os.environ[name] = value
        present = list(native[: len(natives)])

        resolved = config.LLMConfig(provider=provider, api_key=field or "")
        assert resolved.api_key == _first_real([field, specific, generic, *present]), (
            provider,
            chain,
        )
        assert config.provider_env_api_key(provider) == _first_real(
            [specific, *present]
        ), (provider, chain)

    assert clean_api_key(field) == _first_real([field]), field
    assert resolve_profile_key(None, {"api_key": field}) == _first_real([field])
    assert config.is_placeholder_api_key(field) == (_first_real([field]) == "")
