"""G-22: the install approval card says when packages go into OpenAI4S's own venv.

Installs keep going into the kernel's interpreter (owner rule). With no
managed environment that interpreter is the daemon's own virtualenv, where a
dependency upgrade can stop the app from starting, and the card did not say
so. The approval payload now carries ``target_env_name``,
``target_is_app_env`` and ``affects_all_sessions`` (lane VH renders them).
"""

from __future__ import annotations

import sys
import types
from pathlib import Path
from unittest.mock import Mock

import pytest

from openai4s.host_dispatch import _step_begin, _with_install_target


def _view():
    view = _step_begin("env_setup", [{"packages": ["lifelines"]}])
    assert view is not None
    return view


def test_no_selected_environment_is_the_app_s_own_interpreter():
    _kind, title, data = _with_install_target(_view(), None)
    assert title == "Installing lifelines into base"
    assert data["target_env_name"] == "base"
    assert data["target_is_app_env"] is True
    assert data["affects_all_sessions"] is True
    assert data["interpreter"] == sys.executable


def test_a_conda_environment_is_not_the_app_env(tmp_path):
    bindir = tmp_path / "lab-env" / "bin"
    bindir.mkdir(parents=True)
    (bindir / "python").write_text("")
    _kind, _title, data = _with_install_target(_view(), str(bindir))
    assert data["target_env_name"] == "lab-env"
    assert data["target_is_app_env"] is False
    assert data["affects_all_sessions"] is True


def test_the_daemon_venv_named_by_its_bin_is_still_the_app_env():
    bindir = Path(sys.prefix) / "bin"
    _kind, _title, data = _with_install_target(_view(), str(bindir))
    assert data["target_is_app_env"] is True


def test_an_environment_made_for_one_task_affects_only_that_task(tmp_path):
    bindir = (
        (tmp_path / "environments" / "task-survival" / "generations" / "env-1")
        / "prefix"
        / "bin"
    )
    bindir.mkdir(parents=True)
    (bindir / "python").write_text("")
    _kind, _title, data = _with_install_target(_view(), str(bindir))
    assert data["target_env_name"] == "task-survival"
    assert data["target_is_app_env"] is False
    assert data["affects_all_sessions"] is False


def test_the_tool_result_carries_the_same_fields(monkeypatch):
    from openai4s.kernel import preinstall
    from openai4s.tools.env_create import EnvCreateTool

    monkeypatch.setattr(
        preinstall,
        "install",
        lambda packages, **kwargs: {"ok": True, "installed": list(packages)},
    )
    result = EnvCreateTool().execute(
        types.SimpleNamespace(active_env_bin=None), {"packages": ["lifelines"]}
    )
    assert result["target_env_name"] == "base"
    assert result["target_is_app_env"] is True
    assert result["affects_all_sessions"] is True


@pytest.mark.stubbed_backend
def test_the_approval_card_receives_the_fields(tmp_path, monkeypatch):
    """Through the real dispatcher: what the permission broker is handed."""
    from openai4s.config import Config, LLMConfig
    from openai4s.host_dispatch import build_dispatcher
    from openai4s.kernel import preinstall
    from openai4s.permissions import broker

    monkeypatch.setattr(
        preinstall,
        "install",
        lambda *a, **k: pytest.fail("installed without approval"),
    )
    cfg = Config(
        data_dir=tmp_path, llm=LLMConfig(provider="deepseek", api_key="test-key")
    )
    dispatcher = build_dispatcher(cfg=cfg, workspace=tmp_path)
    dispatcher.on_step = lambda event: None
    gate = Mock(return_value={"allow": False, "message": "denied"})
    monkeypatch.setattr(broker(), "gate", gate)
    result = dispatcher("env_setup", [{"packages": ["lifelines"]}])
    assert "denied" in str(result.get("error"))
    gate.assert_called_once()
    view = gate.call_args.kwargs["view"]
    assert view[2]["target_env_name"] == "base"
    assert view[2]["target_is_app_env"] is True
    assert view[2]["affects_all_sessions"] is True
