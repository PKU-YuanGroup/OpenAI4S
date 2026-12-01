"""Automatic memory capture after a completed turn (G-125).

Memory only ever grew when someone typed into the Memory page or the agent
called ``host.remember``. After a completed Web turn this makes at most one
small model call that reads the user's own message -- never the agent's answer,
never a file, never tool output -- and asks for durable preferences or facts
about the person's work ("plots in English", "works on zebrafish"). What comes
back is filtered again here: one short line each, nothing credential-shaped,
nothing already remembered. Each is saved labelled ``auto``.

Bounds, all of them enforced before the call is made:

* memory on and the person's capture switch on (``memory_prefs``);
* a message long enough to say anything (``MIN_MESSAGE_CHARS``);
* the daily allowance (``memory_prefs.DAILY_CALL_CAP`` calls).

The call is metered like a title call (non-enforcing overhead row on the
session). It runs on a background thread, so it can never delay or fail the
turn. In team mode a capture is the session owner's and lands in the
session's project, never the global tier every member inherits.
"""

from __future__ import annotations

import json
import re
import threading
import time
from typing import Any, Callable

from openai4s import memory_prefs
from openai4s.storage.memories import GLOBAL_SCOPE, MemoryLimitError

#: A shorter message says nothing durable; no call is made for it.
MIN_MESSAGE_CHARS = 20

#: The most of the user's message the extractor reads.
MAX_SOURCE_CHARS = 2000

#: The most memories one capture saves, and how long each may be.
MAX_ITEMS = 3
MAX_ITEM_CHARS = 200

CAPTURE_MAX_TOKENS = 300

_SYSTEM = (
    "You maintain a research assistant's long-term memory about its user. "
    "Read the user's message and extract at most three DURABLE preferences or "
    "facts about the user or their research work that would still help in a "
    "future, unrelated session: preferred languages, tools or conventions, "
    "their field, organisms or systems they study, how they like results "
    "presented. Do NOT extract details of this one task, data values, file "
    "contents, paths, URLs, credentials, keys, passwords, or anyone's contact "
    "details. Write each as one short sentence in the message's language. "
    "Reply with a JSON array of strings only, or [] when nothing is durable."
)

#: Words that mark a line as being about a credential, whatever its shape.
_SECRET_WORDS = re.compile(
    r"(?i)\b(pass(word|wd)?|secret|token|api[\s_-]?key|private[\s_-]?key|"
    r"credential|ssh[\s_-]?key|密码|密钥|口令|令牌)\b"
)


def _today(clock: Callable[[], float]) -> str:
    return time.strftime("%Y-%m-%d", time.localtime(clock()))


def acceptable(item: Any) -> str | None:
    """One extracted line as it may be stored, or ``None``."""

    if not isinstance(item, str):
        return None
    text = " ".join(item.split())
    if not text or len(text) > MAX_ITEM_CHARS or "\n" in item.strip():
        return None
    if "```" in text or _SECRET_WORDS.search(text):
        return None
    from openai4s.observability import redact_text

    if redact_text(text) != text:  # a credential-shaped token inside it
        return None
    return text


def parse_items(content: str) -> list[str]:
    """The extractor's JSON array, filtered; [] for anything else."""

    raw = str(content or "").strip()
    start, end = raw.find("["), raw.rfind("]")
    if start < 0 or end <= start:
        return []
    try:
        values = json.loads(raw[start : end + 1])
    except (TypeError, ValueError):
        return []
    if not isinstance(values, list):
        return []
    kept: list[str] = []
    for value in values:
        text = acceptable(value)
        if text and text.casefold() not in {k.casefold() for k in kept}:
            kept.append(text)
        if len(kept) >= MAX_ITEMS:
            break
    return kept


class MemoryAutoCapture:
    """The post-turn capture, injected with its store, model call and meter."""

    def __init__(
        self,
        *,
        store: Callable[[], Any],
        chat_call: Callable[..., dict] | None = None,
        usage_sink: Callable[[str, Any], None] | None = None,
        team_mode: Callable[[], bool] = lambda: False,
        thread_factory: Callable[..., Any] | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._store = store
        self._chat_call = chat_call
        self._usage_sink = usage_sink
        self._team_mode = team_mode
        self._thread_factory = thread_factory
        self._clock = clock

    def _owner(self, store: Any, root_frame_id: str) -> str | None:
        if not self._team_mode():
            return None
        try:
            owner = store.team.session_owner(root_frame_id)
        except Exception:  # noqa: BLE001 - no owner, no per-person capture
            return None
        if not owner:
            return None
        return str(owner.get("user_id") or "") or None

    def after_turn(
        self,
        root_frame_id: str,
        project_id: str | None,
        user_text: str,
        llm_cfg: Any | Callable[[], Any],
    ) -> None:
        """Start a capture for a completed turn on a background thread."""

        if not memory_prefs.server_allows_auto():
            return  # no thread at all while the server switch is off

        def target() -> None:
            try:
                cfg = llm_cfg() if callable(llm_cfg) else llm_cfg
                self.capture(root_frame_id, project_id, user_text, cfg)
            except Exception:  # noqa: BLE001 - capture must never break a turn
                return

        factory = self._thread_factory or threading.Thread
        thread = factory(target=target, name="memory-auto-capture", daemon=True)
        thread.start()

    def capture(
        self,
        root_frame_id: str,
        project_id: str | None,
        user_text: str,
        llm_cfg: Any,
    ) -> list[dict]:
        """Run one capture now; the memories it saved."""

        store = self._store()
        user_id = self._owner(store, root_frame_id)
        if self._team_mode() and user_id is None:
            return []
        if not memory_prefs.auto_capture_enabled(store, user_id):
            return []
        source = re.sub(r"\s+", " ", user_text or "").strip()[:MAX_SOURCE_CHARS]
        if len(source) < MIN_MESSAGE_CHARS:
            return []
        if not memory_prefs.take_call(store, _today(self._clock), user_id):
            return []
        items = parse_items(self._ask(source, llm_cfg, root_frame_id))
        if not items:
            return []
        scope = (project_id or "default") if self._team_mode() else GLOBAL_SCOPE
        known = {
            str(row.get("content") or "").casefold()
            for row in store.list_memories(project_id=scope)
        }
        saved: list[dict] = []
        for item in items:
            if item.casefold() in known:
                continue
            try:
                saved.append(
                    store.add_memory(
                        content=item,
                        block="preference",
                        project_id=scope,
                        source="auto",
                    )
                )
            except MemoryLimitError:
                break
        return saved

    def _ask(self, source: str, llm_cfg: Any, root_frame_id: str) -> str:
        from openai4s.llm.usage import charge_call

        chat = self._chat_call
        if chat is None:
            from openai4s.llm import chat as default_chat

            chat = default_chat
        sink = (
            (lambda usage: self._usage_sink(root_frame_id, usage))
            if self._usage_sink is not None
            else None
        )
        messages = [
            {"role": "system", "content": _SYSTEM},
            {"role": "user", "content": source},
        ]
        try:
            result = chat(
                messages,
                llm_cfg,
                max_tokens=CAPTURE_MAX_TOKENS,
                temperature=0,
                # Streamed with the chunks dropped, so a reasoning model that
                # thinks for minutes is not timed out waiting for a header.
                on_delta=lambda *_args, **_kwargs: None,
            )
        except BaseException as error:
            charge_call(sink, error)
            raise
        charge_call(sink, result)
        return str(result.get("content") or "")


__all__ = [
    "MAX_ITEMS",
    "MAX_ITEM_CHARS",
    "MIN_MESSAGE_CHARS",
    "MemoryAutoCapture",
    "acceptable",
    "parse_items",
]
