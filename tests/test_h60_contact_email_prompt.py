"""H-60: the contact e-mail scholarly APIs ask for is asked for once per session.

The address was only an optional field on Settings -> Network: a literature
task sent dozens of Crossref and Europe PMC requests without one, and nothing
said the setting existed. Now the first request in a session that would carry
it, with none saved, asks the user on the question card: type an address
(kept as the Network setting) or skip. Parallel requests share one card; a
skip is not asked again in that session; nobody is asked when nobody can
answer; nothing is guessed from words that are not one address.

Requests go out through the real ``HostDispatcher`` -> ``web_fetch`` ->
``webtools`` chain to a fake stdlib opener that records each URL sent.
"""

from __future__ import annotations

import io
import sys
import threading
import time

import pytest

from openai4s import egress, network_prefs, webtools
from openai4s.config import Config, LLMConfig
from openai4s.host import contact_ask
from openai4s.host.contact_ask import ContactAsks
from openai4s.host_dispatch import HostDispatcher
from openai4s.permissions import broker
from openai4s.server import question_routes
from openai4s.store import get_store

pytestmark = pytest.mark.stubbed_backend

EMAIL = "pi.lab@example.org"
CROSSREF = "https://api.crossref.org/works?query.bibliographic=prime+editing"
EUTILS = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi?db=gds&term=x"
EPMC = "https://www.ebi.ac.uk/europepmc/webservices/rest/search?query=x"


class _Response(io.BytesIO):
    def __init__(self, url: str):
        super().__init__(b'{"ok": true}')
        self._url = url
        self.headers = {"Content-Type": "application/json"}

    def geturl(self):
        return self._url

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


@pytest.fixture
def sent(monkeypatch):
    """Every URL a request went out with (stdlib branch, no network)."""

    monkeypatch.setitem(sys.modules, "requests", None)
    monkeypatch.setattr(egress, "check_url", lambda url: None)
    monkeypatch.setattr(webtools, "_guard_url", lambda url: None)
    monkeypatch.setattr(webtools, "network_allowed", lambda: True)
    urls: list[str] = []
    lock = threading.Lock()

    class _Opener:
        def open(self, req, timeout=None):
            with lock:
                urls.append(req.full_url)
            return _Response(req.full_url)

    monkeypatch.setattr(webtools, "_no_redirect_opener", lambda: _Opener())
    return urls


class _Session:
    """A root conversation with a UI channel attached, as the Web daemon has."""

    def __init__(self, cfg: Config, store, text: str = "Find papers on prime editing."):
        self.cfg = cfg
        self.store = store
        self.root = store.new_frame(project_id="default", status="processing")
        store.add_message(
            root_frame_id=self.root, frame_id=self.root, role="user", content=text
        )
        self.events: list[dict] = []
        self.cancel = threading.Event()
        broker().register_channel(
            self.root, self.events.append, cancel_event=self.cancel, store=store
        )

    def cards(self) -> list[dict]:
        return [e for e in self.events if e.get("type") == "question_request"]

    def fetch(self, url: str, frame_id: str | None = None) -> dict:
        dispatcher = HostDispatcher(cfg=self.cfg, frame_id=frame_id or self.root)
        return dispatcher("web_fetch", [{"url": url}])

    def answer_when_asked(self, answers: list[dict]) -> threading.Thread:
        """Answer the next card this session shows, from another thread."""

        seen = len(self.cards())

        def run():
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                cards = self.cards()
                if len(cards) > seen:
                    question_routes.answer(
                        self.store, self.root, cards[seen]["question_id"], answers
                    )
                    return
                time.sleep(0.02)

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        return thread

    def close(self):
        broker().unregister_channel(self.root)


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.delenv("OPENAI4S_TEAM_MODE", raising=False)
    cfg = Config(
        data_dir=tmp_path / "data", llm=LLMConfig(provider="deepseek", api_key="k")
    )
    store = get_store(cfg.db_path)
    egress.attach_settings_store(store)
    asks = ContactAsks(timeout=5)
    monkeypatch.setattr(contact_ask, "_ASKS", asks)
    sessions: list[_Session] = []

    def session(text: str = "Find papers on prime editing.") -> _Session:
        opened = _Session(cfg, store, text)
        sessions.append(opened)
        return opened

    yield cfg, store, session
    for opened in sessions:
        opened.close()
    egress.attach_settings_store(None)


def _carries(url: str) -> bool:
    return "pi.lab%40example.org" in url


def test_parallel_requests_share_one_card_and_the_typed_address_is_kept(env, sent):
    _cfg, store, session = env
    s = session()
    child = store.new_frame(parent_id=s.root, kind="delegate", depth=1)
    answering = s.answer_when_asked([{"id": "contact_email", "text": EMAIL}])
    urls = [CROSSREF, EUTILS, EPMC, CROSSREF + "&rows=5", EUTILS + "&retmax=3"]
    results: list[dict] = []
    threads = [
        threading.Thread(target=lambda u=u: results.append(s.fetch(u)), daemon=True)
        for u in urls
    ] + [
        threading.Thread(
            target=lambda: results.append(s.fetch(CROSSREF, child)), daemon=True
        )
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(15)
    answering.join(15)

    (card,) = s.cards()
    (asked,) = card["questions"]
    assert asked["header"] == "Contact e-mail"
    assert [o["label"] for o in asked["options"]] == ["Skip", "Save the address I type"]
    assert len(sent) == 6 and all(_carries(url) for url in sent), sent
    assert network_prefs.contact_email() == EMAIL
    # Not in what the agent sees, nor in any event the session published.
    assert len(results) == 6
    assert all(EMAIL not in str(r) and "pi.lab%40" not in str(r) for r in results)
    assert all(EMAIL not in str(event) for event in s.events)
    assert store.get_frame(s.root)["status"] == "processing"

    # Later requests use the saved setting, with no second card.
    s.fetch(EPMC)
    assert len(s.cards()) == 1 and _carries(sent[-1])


def test_a_skip_sends_without_it_and_is_not_asked_again_in_that_session(env, sent):
    _cfg, _store, session = env
    s = session()
    s.answer_when_asked([{"id": "contact_email", "choice": "Skip", "text": EMAIL}])
    s.fetch(CROSSREF)
    s.fetch(EUTILS)
    assert len(s.cards()) == 1
    assert sent == [CROSSREF, EUTILS]
    assert network_prefs.contact_email() == ""

    other = session()
    other.answer_when_asked([{"id": "contact_email", "choice": "Skip"}])
    other.fetch(CROSSREF)
    assert len(other.cards()) == 1


@pytest.mark.parametrize(
    "answers",
    [
        [],  # "let the agent decide": the agent cannot pick an address
        [{"id": "contact_email", "text": f"my address is {EMAIL}"}],
        [{"id": "contact_email", "choice": "Save the address I type"}],
    ],
)
def test_nothing_is_guessed_from_an_answer_that_is_not_one_address(env, sent, answers):
    _cfg, _store, session = env
    s = session()
    s.answer_when_asked(answers)
    s.fetch(CROSSREF)
    s.fetch(CROSSREF)
    assert len(s.cards()) == 1
    assert sent == [CROSSREF, CROSSREF]
    assert network_prefs.contact_email() == ""


def test_nobody_is_asked_when_nobody_can_answer(env, sent, monkeypatch):
    cfg, store, session = env
    # No UI channel (the CLI, a headless or unattended run).
    HostDispatcher(cfg=cfg, frame_id=None)("web_fetch", [{"url": CROSSREF}])
    detached = store.new_frame(project_id="default")
    HostDispatcher(cfg=cfg, frame_id=detached)("web_fetch", [{"url": CROSSREF}])
    assert sent == [CROSSREF, CROSSREF]

    # Team mode: only an administrator changes the Network page.
    s = session()
    monkeypatch.setenv("OPENAI4S_TEAM_MODE", "1")
    s.fetch(CROSSREF)
    assert s.cards() == [] and not _carries(sent[-1])


def test_no_card_for_a_request_that_would_not_carry_it_or_not_go_out(
    env, sent, monkeypatch
):
    _cfg, _store, session = env
    s = session()
    s.fetch("https://example.org/data.json")
    s.fetch("https://api.crossref.org.evil.example/works")
    assert s.cards() == []
    monkeypatch.setattr(webtools, "network_allowed", lambda: False)
    result = s.fetch(CROSSREF)
    assert "networking is disabled" in str(result)
    assert s.cards() == []


def test_no_card_for_a_request_refused_for_a_header_of_more_than_one_line(env, sent):
    """R10-REV-5: a ``user_agent`` folded over two lines is refused before
    anything is sent, and nobody is asked for an address for it."""
    cfg, _store, session = env
    s = session()
    result = HostDispatcher(cfg=cfg, frame_id=s.root)(
        "web_fetch", [{"url": EUTILS, "user_agent": "agent\r\n\tX-Injected: 1"}]
    )
    assert "line break" in str(result)
    assert s.cards() == []
    assert sent == []


def test_a_saved_address_is_used_without_asking(env, sent):
    _cfg, store, session = env
    network_prefs.update(store, {"contact_email": EMAIL})
    s = session()
    s.fetch(CROSSREF)
    assert s.cards() == [] and _carries(sent[0])


def test_no_answer_in_time_is_remembered_a_stopped_turn_is_not(env, sent, monkeypatch):
    _cfg, _store, session = env
    monkeypatch.setattr(contact_ask, "_ASKS", ContactAsks(timeout=0.3))
    s = session()
    s.fetch(CROSSREF)
    s.fetch(CROSSREF)
    assert len(s.cards()) == 1 and sent == [CROSSREF, CROSSREF]
    resolved = [e for e in s.events if e.get("type") == "question_resolved"]
    assert resolved[-1]["outcome"] == "timed_out"
    assert not [e for e in s.events if e.get("type") == "question_reminder"]

    stopped = session()
    monkeypatch.setattr(contact_ask, "_ASKS", ContactAsks(timeout=5))
    threading.Timer(0.2, stopped.cancel.set).start()
    stopped.fetch(CROSSREF)
    assert len(stopped.cards()) == 1
    stopped.cancel.clear()
    stopped.answer_when_asked([{"id": "contact_email", "choice": "Skip"}])
    stopped.fetch(CROSSREF)
    assert len(stopped.cards()) == 2


def test_a_cells_host_call_asks_too(env, sent):
    # A Cell's `host.science.search` / `host.web_fetch` reach the same
    # envelope; the Cell waits on the card like it waits on an approval.
    cfg, _store, session = env
    s = session()
    s.answer_when_asked([{"id": "contact_email", "text": EMAIL}])
    dispatcher = HostDispatcher(cfg=cfg, frame_id=s.root)
    with dispatcher.bind_bash_generation("gen-1"):
        dispatcher("web_fetch", [{"url": EUTILS}])
    assert len(s.cards()) == 1 and _carries(sent[0])
    assert "tool=openai4s" in sent[0]


def test_the_card_speaks_the_sessions_language(env, sent):
    _cfg, _store, session = env
    s = session("帮我找 prime editing 的论文")
    s.answer_when_asked([{"id": "contact_email", "choice": "跳过"}])
    s.fetch(CROSSREF)
    (card,) = s.cards()
    (asked,) = card["questions"]
    assert asked["header"] == "联系邮箱"
    assert asked["options"][0]["label"] == "跳过"
    assert network_prefs.contact_email() == ""


# -- R9-IDN-4: a host typed out of ASCII ---------------------------------------

#: ``api`` in full-width letters, and an input method's full stop.
FULL_WIDTH_API = "".join(chr(0xFEE0 + ord(letter)) for letter in "api")
IDEOGRAPHIC_STOP = chr(0x3002)


@pytest.mark.parametrize(
    "host",
    [
        f"{FULL_WIDTH_API}.crossref.org",
        f"api{IDEOGRAPHIC_STOP}crossref{IDEOGRAPHIC_STOP}org",
    ],
)
def test_a_host_typed_out_of_ascii_is_asked_about_as_it_is_requested(
    sent, monkeypatch, host
):
    """R9-IDN-4: the request goes to ``api.crossref.org`` (R9-IDN-1), and a
    saved address is added to it. With none saved, the question is about
    that request too: as it was typed the host named no service that takes
    an address, and nobody was asked."""

    asked: list[int] = []

    def prompt() -> str:
        asked.append(1)
        return EMAIL

    monkeypatch.setattr(network_prefs, "contact_email", lambda store=None: "")
    with network_prefs.contact_prompt_bound(prompt):
        webtools._http_get(f"https://{host}/works?query=x", timeout=5)

    assert asked == [1]
    assert len(sent) == 1
    assert sent[0].startswith("https://api.crossref.org/works?query=x")
    assert _carries(sent[0])


def test_a_saved_address_goes_with_such_a_request(sent, monkeypatch):
    """What the question above is about: this was so before R9-IDN-4."""

    monkeypatch.setattr(network_prefs, "contact_email", lambda store=None: EMAIL)

    webtools._http_get(
        f"https://{FULL_WIDTH_API}.crossref.org/works?query=x", timeout=5
    )

    assert len(sent) == 1
    assert sent[0].startswith("https://api.crossref.org/works?query=x")
    assert _carries(sent[0])
