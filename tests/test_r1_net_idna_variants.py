"""IDNA 2003 and 2008 disagree; the difference fails closed (R1 NET batch 4, item 3).

``straße.example`` is ``strasse.example`` under IDNA 2003 -- the
standard-library codec ``egress._norm`` uses since R1-NET-12, and the one
``urllib``/``http.client`` dial with -- and ``xn--strae-oqa.example`` under
IDNA 2008 (UTS 46 non-transitional), which the ``idna`` package behind
``requests`` and ``urllib3`` gives a Cell. They are different names, and
under IDNA 2008 different domains.

Pinned, offline: a grant made under one spelling, through the approval card
of ``request_network_access``, never admits the other name to the egress
allowlist, in either direction.
"""

from __future__ import annotations

import threading
import time

import pytest

from openai4s import egress
from openai4s.config import Config, LLMConfig
from openai4s.permissions import broker

UNICODE = "straße.example"
IDNA2003 = "strasse.example"
IDNA2008 = "xn--strae-oqa.example"


@pytest.fixture
def session(tmp_path, monkeypatch):
    from openai4s.host_dispatch import build_dispatcher

    monkeypatch.setenv("OPENAI4S_EGRESS", "allowlist")
    cfg = Config(data_dir=tmp_path, llm=LLMConfig(provider="deepseek", api_key="k"))
    disp = build_dispatcher(cfg)
    disp.frame_id = disp.store.new_frame(kind="turn")
    egress.reset_grants()
    try:
        yield disp
    finally:
        broker().unregister_channel(disp.frame_id)
        egress.reset_grants()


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
    _approve_on_the_card(session, UNICODE)
    assert egress.check_url(f"https://{IDNA2003}/x") is None
    # A `requests` client dials the IDNA 2008 name: not admitted.
    with pytest.raises(egress.EgressBlocked):
        egress.check_url(f"https://{IDNA2008}/x")


def test_a_grant_of_the_2008_name_does_not_admit_the_2003_one(session):
    card = _approve_on_the_card(session, IDNA2008)
    assert card["target"] == IDNA2008
    assert egress.check_url(f"https://{IDNA2008}/x") is None
    with pytest.raises(egress.EgressBlocked):
        egress.check_url(f"https://{IDNA2003}/x")
    # The Unicode spelling is the 2003 name to the allowlist: not admitted.
    with pytest.raises(egress.EgressBlocked):
        egress.check_url(f"https://{UNICODE}/x")
