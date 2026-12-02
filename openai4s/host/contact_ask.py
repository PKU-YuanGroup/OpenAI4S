"""Ask once per session for the contact e-mail scholarly APIs request (H-60).

NCBI E-utilities, Crossref, OpenAlex and Europe PMC ask each caller for a
contact address (G-96 adds the one saved on Settings -> Network on the wire).
With none saved, a literature task sent dozens of requests without one and
nobody was told the setting existed. Now the first request in a session that
would carry it, with none saved, puts one question to the user on the
existing question card (``openai4s.questions``): type an address or skip.

What it keeps true:

* **One card per session.** Requests that need the address while the card is
  open (parallel tool calls, a batch fetch's threads, delegated children)
  wait on that card and get its answer; the session is the root conversation.
* **Asked once.** An address, a skip, an answer that is not one address and
  no answer before the timeout are all remembered for the session until the
  daemon stops, so it is not asked again. A stopped turn is not an answer and
  is not remembered.
* **Nothing invented.** Only text that is exactly one address is saved, as
  the ``network_contact_email`` setting; "let the agent decide" is a skip,
  and nothing is guessed from other words.
* **Nobody to ask, no question.** No UI attached, an Auto Mode run, a stopped
  turn and team mode (where only an administrator changes the Network page)
  skip at once; the request goes without an address, as before.
* **Not a model input.** The question and its answer never pass through the
  model: the card carries fixed text, and the address goes only to the
  setting and to the request (from whose returned URL and errors G-96
  strips it).

Stdlib only.
"""

from __future__ import annotations

import re
import threading
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any

from openai4s import network_prefs
from openai4s.host.questions import mark_frame_waiting, validated_answers
from openai4s.questions import ANSWERED, QuestionBroker, question_broker

#: How long the card waits before the requests go without an address.
ASK_TIMEOUT_S = 300.0
#: Sessions remembered as asked; the oldest is forgotten past this.
_MAX_REMEMBERED = 4096
#: Backstop for a request waiting on another request's card.
_WAITER_GRACE_S = 30.0
_CJK = re.compile(r"[㐀-鿿豈-﫿]")

#: The question's fixed text, by language. Options: skip first, then save.
COPY: dict[str, dict[str, Any]] = {
    "en": {
        "header": "Contact e-mail",
        "question": (
            "Crossref, OpenAlex, Europe PMC and NCBI ask each caller for a "
            "contact e-mail, and this session is about to call them. Type yours "
            "below to save it in Settings → Network: it is sent only to those "
            "services, never to the model. Or skip: the requests go without it, "
            "and you will not be asked again in this session."
        ),
        "options": [
            {"label": "Skip", "description": "Send these requests without an address"},
            {
                "label": "Save the address I type",
                "description": "Type it in the box below; it is kept in Settings → Network",
            },
        ],
    },
    "zh": {
        "header": "联系邮箱",
        "question": (
            "Crossref、OpenAlex、Europe PMC 和 NCBI 希望每个调用方提供联系邮箱，"
            "本会话即将访问它们。在下方输入你的邮箱即可保存到 设置 → 网络："
            "它只发给这些服务，不会发给模型。也可以跳过：请求不带邮箱发出，"
            "本会话不会再问。"
        ),
        "options": [
            {"label": "跳过", "description": "不带邮箱发出这些请求"},
            {
                "label": "保存我输入的邮箱",
                "description": "在下方输入框填写，保存到 设置 → 网络",
            },
        ],
    },
}
QUESTION_ID = "contact_email"


def question(language: str) -> dict[str, Any]:
    """The one question the card asks, in ``language`` (``en`` or ``zh``)."""

    copy = COPY["zh" if language == "zh" else "en"]
    return {
        "id": QUESTION_ID,
        "header": copy["header"],
        "question": copy["question"],
        "options": [{**option, "recommended": False} for option in copy["options"]],
    }


def answered_address(asked: dict[str, Any], raw: Any) -> str:
    """The address a card's answer gives, or ``""`` (skipped or not one address)."""

    answers = validated_answers([asked], raw)
    if not answers:
        return ""
    answer = answers[0]
    if answer.get("decided_by") != "user":
        return ""
    if answer.get("choice") == asked["options"][0]["label"]:
        return ""
    try:
        return network_prefs.validate_email(answer.get("text") or "")
    except network_prefs.NetworkPrefError:
        return ""


def session_language(store: Any, root_frame_id: str) -> str:
    """``zh`` when the session's newest user message has Chinese, else ``en``."""

    try:
        messages = store.list_messages(root_frame_id, limit=20, newest_first=True)
    except Exception:  # noqa: BLE001 - an unreadable history asks in English
        return "en"
    for message in messages or []:
        if isinstance(message, dict) and message.get("role") == "user":
            return "zh" if _CJK.search(str(message.get("content") or "")) else "en"
    return "en"


@dataclass
class _Card:
    done: threading.Event = field(default_factory=threading.Event)
    address: str = ""


class ContactAsks:
    """The contact-address question, at most one card and one ask per session."""

    def __init__(
        self,
        *,
        broker: QuestionBroker | None = None,
        timeout: float = ASK_TIMEOUT_S,
    ) -> None:
        self._broker = broker
        self._timeout = float(timeout)
        self._lock = threading.Lock()
        self._asked: OrderedDict[str, None] = OrderedDict()
        self._open: dict[str, _Card] = {}

    def ask(self, *, store: Any, frame_id: str | None) -> str:
        """The address to send now: the one the user just gave, or ``""``."""

        from openai4s.execution_principal import team_mode_active
        from openai4s.permissions import broker as permission_broker

        if team_mode_active():
            return ""
        channel = permission_broker().attended_channel(store=store, frame_id=frame_id)
        if channel is None:
            return ""
        root, emit, cancel_event = channel
        if cancel_event is not None and cancel_event.is_set():
            return ""
        with self._lock:
            if root in self._asked:
                return network_prefs.contact_email()
            card = self._open.get(root)
            owner = card is None
            if card is None:
                card = self._open[root] = _Card()
        if not owner:
            card.done.wait(self._timeout + _WAITER_GRACE_S)
            return card.address
        remember = True
        try:
            asked = question(session_language(store, root))
            mark_frame_waiting(store, root, True)
            try:
                outcome, raw = (self._broker or question_broker()).ask(
                    root,
                    [asked],
                    emit=emit,
                    cancel_event=cancel_event,
                    timeout=self._timeout,
                    # The broker's reminder says the agent will decide; here a
                    # silence only sends the requests without an address.
                    remind_before=0,
                    # R1-REV-8: the card says the app asked, not the model.
                    asked_by_app=True,
                )
            finally:
                mark_frame_waiting(store, root, False)
            remember = outcome != "cancelled"
            address = answered_address(asked, raw) if outcome == ANSWERED else ""
            if address:
                _save(store, address)
            card.address = address
        finally:
            with self._lock:
                self._open.pop(root, None)
                if remember:
                    self._asked[root] = None
                    while len(self._asked) > _MAX_REMEMBERED:
                        self._asked.popitem(last=False)
            card.done.set()
        return card.address

    def asked(self, root_frame_id: str) -> bool:
        with self._lock:
            return root_frame_id in self._asked


def _save(store: Any, address: str) -> None:
    """Keep ``address`` as the Network page's contact e-mail setting."""

    from openai4s import egress

    target = egress.settings_store() or store
    try:
        network_prefs.save(target, {network_prefs.CONTACT_EMAIL: address})
    except Exception:  # noqa: BLE001 - this request still carries it
        pass


_ASKS = ContactAsks()


def contact_asks() -> ContactAsks:
    """The process-wide coordinator (one daemon, many sessions)."""

    return _ASKS


__all__ = [
    "ASK_TIMEOUT_S",
    "COPY",
    "ContactAsks",
    "QUESTION_ID",
    "answered_address",
    "contact_asks",
    "question",
    "session_language",
]
