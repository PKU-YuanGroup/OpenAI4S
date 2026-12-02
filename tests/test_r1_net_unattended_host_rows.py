"""R1-NET-9: an unattended session's Host network asks to one host leave one row.

Under egress mode ``ask`` with no one attending, the agent's ``web_fetch`` /
``web_download`` to a host outside the allowlist is refused at once through
the permission broker (G-87), which records a durable ``permission_requests``
row. Each call asked again, so a Cell that looped over a list of URLs on one
host -- ``host.web_fetch`` 50 times -- left 50 rows in the session's
Permissions history, one per call (R1-NET-6 had bounded the same thing for
the kernel egress proxy only).

The broker now remembers an unattended ``request_network_access`` refusal
for (session, host, reason) while no one is attending: a later ask for that
host is refused with the same decision instead of a new row. A standing rule
is still read first, and once someone attends, the next ask raises the card.
Every call is still refused with its own error naming the host. Offline:
nothing is fetched, the gate refuses before any request is made.
"""

from __future__ import annotations

import threading
import time

import pytest

from openai4s import egress
from openai4s.config import Config, LLMConfig
from openai4s.host_dispatch import build_dispatcher
from openai4s.permissions import broker


@pytest.fixture
def dispatcher(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI4S_EGRESS", "ask")
    monkeypatch.setenv("OPENAI4S_UNATTENDED_APPROVAL", "deny")
    egress.reset_grants()
    egress.attach_settings_store(None)
    cfg = Config(data_dir=tmp_path, llm=LLMConfig(provider="deepseek", api_key="k"))
    disp = build_dispatcher(cfg)
    disp.frame_id = "root-host"
    attended: list[str] = []
    try:
        yield disp, attended
    finally:
        for root in attended:
            broker().unregister_channel(root)
        egress.reset_grants()


def _rows(disp, target: str | None = None) -> list[dict]:
    rows = disp.store.list_permission_requests(root_frame_id="root-host")
    return [r for r in rows if target is None or r["target"] == target]


def test_fifty_unattended_fetches_of_one_host_leave_one_row(dispatcher):
    disp, _ = dispatcher
    errors = [
        disp("web_fetch", [{"url": f"https://unlisted.example/page/{n}"}])
        for n in range(50)
    ]
    assert all("unlisted.example" in str(e.get("error")) for e in errors), errors[:2]
    rows = _rows(disp)
    assert [(r["tool"], r["target"], r["state"]) for r in rows] == [
        ("request_network_access", "unlisted.example", "denied")
    ]
    assert rows[0]["resolution_context"] == "unattended"


def test_each_host_keeps_its_own_row_and_downloads_share_the_host(dispatcher):
    disp, _ = dispatcher
    for _ in range(3):
        assert "error" in disp("web_fetch", [{"url": "https://a.example/x"}])
        assert "error" in disp("web_fetch", [{"url": "https://b.example/x"}])
        assert "error" in disp(
            "web_download", [{"url": "https://a.example/file.csv", "dest": "f.csv"}]
        )
    targets = sorted(
        r["target"] for r in _rows(disp, None) if r["tool"] == "request_network_access"
    )
    assert targets == ["a.example", "b.example"]


def test_a_rule_still_wins_and_an_attended_session_gets_the_card(dispatcher):
    disp, attended = dispatcher
    assert "error" in disp("web_fetch", [{"url": "https://later.example/x"}])
    assert len(_rows(disp, "later.example")) == 1

    # Someone comes back: the next ask raises the card instead of being
    # answered from the unattended refusal.
    events: list[dict] = []
    cancel = threading.Event()
    broker().register_channel(
        "root-host", events.append, cancel_event=cancel, store=disp.store
    )
    attended.append("root-host")
    out: list[dict] = []
    asking = threading.Thread(
        target=lambda: out.append(
            disp("web_fetch", [{"url": "https://later.example/y"}])
        )
    )
    asking.start()
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and not any(
        e.get("type") == "await_permission" for e in events
    ):
        time.sleep(0.02)
    cancel.set()  # the turn is stopped once the card is up
    asking.join(10)
    assert out and "error" in out[0]
    assert [e["target"] for e in events if e.get("type") == "await_permission"] == [
        "later.example"
    ]
    assert len(_rows(disp, "later.example")) == 2
