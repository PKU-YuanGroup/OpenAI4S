"""G-79: the Web prompt's networking paragraph follows the sandbox posture.

The Web prompt said "this is a real, networked execution kernel -- NOT an
offline sandbox" and pointed the model at ``host.bash("curl ...")`` for data
files, while the default sandbox gives Cells and host.bash no network at all.
"""

from __future__ import annotations

from openai4s.prompts import (
    WEB_NETWORK_HOST_ONLY,
    WEB_NETWORK_OPEN,
    web_networking_paragraph,
)
from openai4s.server import gateway as gateway_mod

_ENFORCED = {"mode": "auto", "backend": "macOS Seatbelt", "raw_network": False}
_RAW_ALLOWED = {"mode": "enforce", "backend": "bubblewrap", "raw_network": True}
_OFF = {"mode": "off", "backend": None, "raw_network": False}
_NO_BACKEND = {"mode": "auto", "backend": None, "raw_network": False}


def test_an_enforcing_sandbox_without_raw_network_gets_the_host_only_paragraph():
    text = web_networking_paragraph(_ENFORCED)

    assert text == WEB_NETWORK_HOST_ONLY
    assert "Networking is AVAILABLE" not in text
    assert "NOT an offline sandbox" not in text
    assert 'host.bash("curl' not in text
    assert "Cells and `host.bash` run inside the OS kernel sandbox with NO" in text
    for host_path in (
        "`host.web_fetch(url)`",
        "`science_search`",
        "`request_network_access`",
        "`host.web_download(url, path)`",
    ):
        assert host_path in text


def test_raw_network_or_no_sandbox_keeps_todays_paragraph():
    for posture in (_RAW_ALLOWED, _OFF, _NO_BACKEND):
        text = web_networking_paragraph(posture)
        assert text == WEB_NETWORK_OPEN
        assert "Networking is AVAILABLE" in text
        assert "NOT an offline sandbox" in text


def test_the_composed_web_prompt_carries_the_posture_paragraph_once():
    enforced = gateway_mod._gateway_prompt_extra(_ENFORCED)
    open_ = gateway_mod._gateway_prompt_extra(_OFF)

    assert gateway_mod._WEB_NETWORKING_SLOT not in enforced
    assert gateway_mod._WEB_NETWORKING_SLOT not in open_
    assert enforced.count(WEB_NETWORK_HOST_ONLY) == 1
    assert "Networking is AVAILABLE" not in enforced
    assert open_.count(WEB_NETWORK_OPEN) == 1


def test_the_seeded_web_session_reads_the_configured_posture(tmp_path, monkeypatch):
    """The session's system prompt is built from the posture, not the text."""

    from openai4s.config import Config, LLMConfig
    from openai4s.server.gateway import SessionRunner, SessionState

    class _Hub:
        def broadcast(self, *_args):
            return None

        def emitter(self, _root):
            return lambda _event: None

    monkeypatch.setattr(
        "openai4s.kernel.constraints.expected_posture",
        lambda **_kwargs: dict(_ENFORCED),
    )
    runner = SessionRunner(
        Config(data_dir=tmp_path, llm=LLMConfig(provider="deepseek", api_key="test")),
        _Hub(),
        start_idle_sweeper=False,
    )
    try:
        frame_id = runner.store.new_frame(
            kind="turn", project_id="science", status="ready"
        )
        state = SessionState(frame_id, "science", runner.workspace_for(frame_id))
        runner._seed_messages(state)
        system = state.messages[0]["content"]
        assert WEB_NETWORK_HOST_ONLY in system
        assert "Networking is AVAILABLE" not in system
        assert gateway_mod._WEB_NETWORKING_SLOT not in system
    finally:
        runner.store.close()
