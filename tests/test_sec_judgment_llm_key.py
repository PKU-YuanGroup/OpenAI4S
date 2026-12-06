"""A judgment call sends the session's key, and no key where the session has none.

The LLM judgment provider copies the session's model config to set the
call's timeout. Copying a dataclass re-runs its ``__post_init__``, which fills
an empty key from the daemon's environment: a session on a keyless local
endpoint then sent the daemon's cloud key there as a Bearer token.

| rule | where | cases |
|------|-------|-------|
| the config a judgment call uses has the session's key, the empty key included | ``_llm_cfg_for_call`` | 4 providers x 3 endpoints x (empty key, the session's own key) x 3 timeouts, with both environment keys set |
| the request that leaves carries no ``Authorization`` for a keyless session, and the session's key for a keyed one; a keyless session on an endpoint that is not local sends no request at all | ``LlmBackend.evaluate`` through the real ``chat()`` adapter | 3 endpoints x 2 keys |

The environment keys are assembled at run time and name no real credential.
"""

from __future__ import annotations

import itertools
from typing import Any

import pytest

from openai4s.config import Config, LLMConfig
from openai4s.judgment.llm_backend import LlmBackend, _llm_cfg_for_call
from openai4s.judgment.types import Noul
from openai4s.llm import client

_DAEMON_GENERIC = "daemon-" + "generic" * 3
_DAEMON_SPECIFIC = "daemon-" + "specific" * 3
_SESSION_KEY = "session-" + "own" * 5

_PROVIDERS = ["chatgpt", "ark", "stepfun", "claude"]
_REMOTE = "https://api.example.org/v1"
_ENDPOINTS = [
    "http://192.168.1.50:8000/v1",
    "http://gpu-box.local:8000/v1",
    _REMOTE,
]


@pytest.fixture(autouse=True)
def _daemon_keys_in_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENAI4S_LLM_API_KEY", _DAEMON_GENERIC)
    for provider in _PROVIDERS:
        monkeypatch.setenv(f"OPENAI4S_{provider.upper()}_API_KEY", _DAEMON_SPECIFIC)


def _session_config(provider: str, base_url: str, key: str) -> LLMConfig:
    """The config a session holds: built, then its key set to the credential's."""

    config = LLMConfig(provider=provider, model="local-model", base_url=base_url)
    config.api_key = key
    return config


@pytest.mark.parametrize(
    ("provider", "base_url", "key", "timeout"),
    list(
        itertools.product(
            _PROVIDERS, _ENDPOINTS, ["", _SESSION_KEY], [0.5, 30.0, 7200.0]
        )
    ),
)
def test_the_call_config_keeps_the_sessions_key(
    provider: str, base_url: str, key: str, timeout: float
) -> None:
    session = _session_config(provider, base_url, key)

    derived = _llm_cfg_for_call(session, timeout)

    assert derived.api_key == key
    assert session.api_key == key
    assert (derived.provider, derived.base_url, derived.model) == (
        session.provider,
        session.base_url,
        session.model,
    )
    assert derived.timeout_s == timeout


@pytest.mark.parametrize(
    ("base_url", "key"), list(itertools.product(_ENDPOINTS, ["", _SESSION_KEY]))
)
def test_the_request_carries_the_sessions_key_or_none(base_url: str, key: str) -> None:
    sent: list[dict[str, str]] = []

    def post_json(
        url: str, payload: Any, headers: dict[str, str], timeout: Any
    ) -> dict:
        del url, payload, timeout
        sent.append(dict(headers))
        return {
            "choices": [
                {
                    "message": {"role": "assistant", "content": '{"answers": {}}'},
                    "finish_reason": "stop",
                }
            ],
            "usage": {},
        }

    def chat_call(messages: list[dict], llm_cfg: LLMConfig, **options: Any) -> dict:
        return client.chat(
            messages, llm_cfg, post_json=post_json, post_sse=None, **options
        )

    config = Config()
    object.__setattr__(config, "llm", _session_config("chatgpt", base_url, key))
    backend = LlmBackend(lambda: config, chat_call=chat_call)
    try:
        backend.evaluate(
            state={"request": "x"},
            questions={"q": Noul(instructions="Is this a test?")},
            model="",
            timeout=30.0,
        )
    except Exception:  # noqa: BLE001 - the reply's shape is not what is tested
        pass

    if not key and base_url == _REMOTE:
        # A remote endpoint without a key is refused before anything is sent.
        assert sent == []
        return
    assert sent, "no request left"
    for headers in sent:
        values = " ".join(str(value) for value in headers.values())
        assert _DAEMON_GENERIC not in values and _DAEMON_SPECIFIC not in values
        authorization = {k.lower(): v for k, v in headers.items()}.get("authorization")
        if key:
            assert authorization == f"Bearer {key}"
        else:
            assert not authorization
