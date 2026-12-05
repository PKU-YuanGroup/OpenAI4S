"""IDNA 2003 and 2008 disagree; the difference fails closed (R1 NET batch 4, item 3).

``straße.example`` is ``strasse.example`` under IDNA 2003 -- the
standard-library codec ``egress._norm`` uses since R1-NET-12, and the one
``urllib``/``http.client`` dial with -- and ``xn--strae-oqa.example`` under
IDNA 2008 (UTS 46 non-transitional), which the ``idna`` package behind
``requests`` and ``urllib3`` gives a Cell. They are different names, and
under IDNA 2008 different domains.

Pinned, offline: a grant made under one spelling never admits the other
name at the kernel egress proxy, in either direction, and the approval card
names the ASCII host that will actually be admitted (its target and the rule
it offers to remember), not the Unicode spelling the agent asked with.
Nothing needed changing at f28febfc + R1-NET-13.
"""

from __future__ import annotations

import threading
import time

import pytest

from openai4s import egress
from openai4s.config import Config, LLMConfig
from openai4s.permissions import broker
from openai4s.security import egress_proxy

UNICODE = "straße.example"
IDNA2003 = "strasse.example"
IDNA2008 = "xn--strae-oqa.example"


@pytest.fixture
def session(tmp_path, monkeypatch):
    from openai4s.host_dispatch import build_dispatcher

    monkeypatch.setenv("OPENAI4S_EGRESS", "ask")
    cfg = Config(data_dir=tmp_path, llm=LLMConfig(provider="deepseek", api_key="k"))
    disp = build_dispatcher(cfg)
    disp.frame_id = disp.store.new_frame(kind="turn")
    egress.attach_settings_store(disp.store)
    egress.reset_grants()
    try:
        yield disp
    finally:
        broker().unregister_channel(disp.frame_id)
        egress.reset_grants()
        egress.attach_settings_store(None)


def test_the_two_standards_give_two_names():
    assert egress.domain_of(UNICODE) == IDNA2003
    assert egress.domain_of(f"https://{UNICODE.upper()}:443/x") == IDNA2003
    try:
        import idna
    except ImportError:
        return
    assert idna.encode(UNICODE, uts46=True).decode() == IDNA2008


def _approve_on_the_card(disp, domain):
    events: list[dict] = []
    broker().register_channel(disp.frame_id, events.append)
    out: dict = {}
    asking = threading.Thread(
        target=lambda: out.setdefault(
            "result", disp("request_network_access", [{"domain": domain}])
        )
    )
    asking.start()
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        asks = [e for e in events if e.get("type") == "await_permission"]
        if asks:
            break
        time.sleep(0.01)
    else:
        raise AssertionError("no card was raised")
    broker().resolve(asks[0]["decision_id"], allow=True, scope="once")
    asking.join(10)
    assert out["result"].get("ok") is True, out
    return asks[0]


def test_a_unicode_request_is_carded_and_granted_as_the_name_admitted(session):
    card = _approve_on_the_card(session, UNICODE)
    assert card["target"] == IDNA2003
    assert card["suggested_patterns"][0] == IDNA2003
    decide = egress_proxy.policy_decision
    assert decide(IDNA2003, 443, frame_id=session.frame_id).allowed
    # A `requests` client in the Cell dials the IDNA 2008 name: not admitted.
    refused = decide(IDNA2008, 443, frame_id=session.frame_id)
    assert (refused.allowed, refused.code) == (False, "not_allowlisted")


def test_a_grant_of_the_2008_name_does_not_admit_the_2003_one(session):
    card = _approve_on_the_card(session, IDNA2008)
    assert card["target"] == IDNA2008
    decide = egress_proxy.policy_decision
    assert decide(IDNA2008, 443, frame_id=session.frame_id).allowed
    assert not decide(IDNA2003, 443, frame_id=session.frame_id).allowed
    # The Unicode spelling itself never reaches the allowlist comparison.
    assert decide(UNICODE, 443, frame_id=session.frame_id).code == "bad_host"
