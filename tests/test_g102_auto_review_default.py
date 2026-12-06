"""G-102: auto-review is on unless the user turned it off.

`auto_review_enabled` defaulted to "0", so the session menu's Auto-review was
unchecked and no answer was ever reviewed unless someone found the switch.
Now the effective switch is the session's setting, else the instance's, else
on (new and existing data directories alike). An explicit off -- per session
or for the instance -- still wins. The first automatic review of a data
directory carries a one-time notice: what it does, which model, where to turn
it off. The offline suite pins the old default through
`OPENAI4S_AUTO_REVIEW_DEFAULT=off`; these tests delete it.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from openai4s import llm
from openai4s.server import gateway as gateway_mod
from openai4s.server.reviews import (
    AUTO_REVIEW_DEFAULT_ENV,
    AUTO_REVIEW_NOTICE_SETTING,
    auto_review_default,
    auto_review_setting,
)
from tests.test_review import _Hub, _review_context


@pytest.fixture
def product_default(monkeypatch):
    monkeypatch.delenv(AUTO_REVIEW_DEFAULT_ENV, raising=False)


class _Settings:
    def __init__(self, **values: str) -> None:
        self.values = dict(values)

    def get_setting(self, key, default=None):
        return self.values.get(key, default)


def test_the_product_default_is_on(product_default):
    assert auto_review_default() is True
    assert auto_review_setting(_Settings(), "f") is True


def test_the_suite_pin_and_explicit_settings_still_turn_it_off(
    monkeypatch, product_default
):
    monkeypatch.setenv(AUTO_REVIEW_DEFAULT_ENV, "off")
    assert auto_review_setting(_Settings(), "f") is False
    monkeypatch.delenv(AUTO_REVIEW_DEFAULT_ENV)
    # The user's own off, per session or for the instance, wins.
    assert auto_review_setting(_Settings(**{"review:auto:f": "0"}), "f") is False
    assert auto_review_setting(_Settings(auto_review_enabled="0"), "f") is False
    # A session's own on beats an instance off.
    assert (
        auto_review_setting(
            _Settings(auto_review_enabled="0", **{"review:auto:f": "1"}), "f"
        )
        is True
    )


def test_a_new_session_reports_auto_review_on(tmp_path, product_default):
    cfg, _hub, runner, store, fid, _st = _review_context(tmp_path)
    handler = object.__new__(gateway_mod.make_handler(cfg, _Hub(), runner))
    replies: list[tuple[int, dict]] = []
    handler._query = lambda: {}
    handler._body = lambda: {}
    handler._json = lambda obj, code=200: replies.append((code, obj))

    handler._api("GET", f"/frames/{fid}/review-settings")
    assert replies[-1][1]["auto_review"] is True
    assert replies[-1][1]["inherits_auto_review"] is True

    handler._body = lambda: {"auto_review": False}
    handler._api("PATCH", f"/frames/{fid}/review-settings")
    assert replies[-1][1]["auto_review"] is False
    assert runner._auto_review_enabled(fid) is False


def test_a_completed_turn_is_reviewed_with_nothing_set(
    monkeypatch, tmp_path, product_default
):
    _cfg, hub, runner, store, fid, _st = _review_context(tmp_path)
    store.update_frame(fid, name="Existing session")
    assert store.get_setting(f"review:auto:{fid}") is None
    assert store.get_setting("auto_review_enabled") is None

    def ensure_kernel(st):
        st.dispatcher = SimpleNamespace(last_output={"ok": True})

    monkeypatch.setattr(runner, "_ensure_kernel", ensure_kernel)
    monkeypatch.setattr(runner, "_wire_delegation", lambda _st: None)

    def finish_loop(_st, _emit, visible):
        visible.append({"at": 1, "text": "Final answer"})
        return "submitted"

    monkeypatch.setattr(runner, "_loop", finish_loop)
    calls: list[dict] = []
    monkeypatch.setattr(
        gateway_mod,
        "review_evidence",
        lambda evidence, _cfg: calls.append(evidence) or {"verdict": "pass"},
    )
    result = runner.run_message(fid, "default", "Do the research")
    assert result["status"] == "completed"
    assert runner.reviews.join_background(fid)
    assert len(calls) == 1


def test_only_the_first_automatic_review_carries_the_notice(
    monkeypatch, tmp_path, product_default
):
    _cfg, hub, runner, store, fid, st = _review_context(tmp_path)

    def fake_review_evidence(evidence, cfg):
        return {
            "verdict": "pass",
            "summary": "No issues found",
            "issues": [],
            "usage": llm.normalize_usage(
                {"prompt_tokens": 3, "completion_tokens": 1}, "chatgpt"
            ),
            "model": cfg.model,
        }

    monkeypatch.setattr(gateway_mod, "review_evidence", fake_review_evidence)

    def review(mode: str) -> dict:
        runner._run_reviewer(
            st,
            hub.emitter(fid),
            user_text="q",
            assistant_text="a",
            artifact_versions_before={},
            cell_count_before=0,
            mode=mode,
        )
        return [s for s in store.list_steps(fid) if s.get("kind") == "review"][-1]

    # A manual review is asked for: it never spends the notice.
    assert "first_run_notice" not in review("manual")["input"]
    first = review("auto")
    assert first["input"]["first_run_notice"] is True
    assert "model" in first["input"]
    started = [
        e
        for e in hub.events
        if e.get("kind") == "review" and e.get("status") == "running"
    ]
    assert started[-1]["input"]["first_run_notice"] is True
    assert store.get_setting(AUTO_REVIEW_NOTICE_SETTING) == "1"
    assert "first_run_notice" not in review("auto")["input"]


def test_someone_who_switched_it_on_gets_no_notice(
    monkeypatch, tmp_path, product_default
):
    _cfg, hub, runner, store, fid, st = _review_context(tmp_path)
    store.set_setting(f"review:auto:{fid}", "1")
    monkeypatch.setattr(
        gateway_mod,
        "review_evidence",
        lambda evidence, cfg: {"verdict": "pass", "issues": [], "model": cfg.model},
    )
    runner._run_reviewer(
        st,
        hub.emitter(fid),
        user_text="q",
        assistant_text="a",
        artifact_versions_before={},
        cell_count_before=0,
        mode="auto",
    )
    [step] = [s for s in store.list_steps(fid) if s.get("kind") == "review"]
    assert "first_run_notice" not in step["input"]
    assert store.get_setting(AUTO_REVIEW_NOTICE_SETTING) is None


def test_the_host_review_status_reports_the_new_default(tmp_path, product_default):
    from openai4s.host.progress import ProgressService

    _cfg, _hub, _runner, store, fid, _st = _review_context(tmp_path)
    service = ProgressService(
        store, get_frame_id=lambda: fid, get_plan_sink=lambda: None
    )
    assert service.review_status()["enabled"] is True
    store.set_setting(f"review:auto:{fid}", "0")
    assert service.review_status()["enabled"] is False


def test_an_automatic_review_waits_as_long_as_a_turn_call_may():
    """The Reviewer's request is not streamed, so a reasoning model answers its
    headers only when it has finished. A real default-on review gave up at 45 s
    and showed "Review unavailable"; the same session's own calls took 54 s."""
    from openai4s.server.reviews import REVIEW_TIMEOUT_S

    assert REVIEW_TIMEOUT_S >= 120.0
