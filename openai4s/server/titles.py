"""Background session-title generation for the web gateway."""

from __future__ import annotations

import dataclasses
import os
import re
import threading
from typing import Any, Callable, Protocol


class SessionTitleStore(Protocol):
    """Persistence surface needed by :class:`SessionTitleService`."""

    def get_frame(self, frame_id: str) -> dict | None: ...

    def update_frame(self, frame_id: str, **fields: Any) -> None: ...


ChatCall = Callable[..., dict]
Broadcast = Callable[[str, dict], None]
ThreadFactory = Callable[..., Any]
StoreProvider = Callable[[], SessionTitleStore]
SummarizeCall = Callable[[str, Any, str], str | None]

#: Output room for the title call. It was 64: a reasoning model that cannot
#: turn thinking off spent all of it thinking, ended on `length` with no text,
#: and the 80-character prompt slice stayed the session's name for good (G-33).
TITLE_MAX_TOKENS = 1024
#: The one retry after an empty or length-stopped reply gets more room still.
TITLE_RETRY_MAX_TOKENS = 4096
#: An optional cheaper model for titles, on the session's own provider,
#: endpoint and key. The setting wins over the environment variable.
TITLE_MODEL_SETTING = "title_model"
TITLE_MODEL_ENV = "OPENAI4S_TITLE_MODEL"
#: Sessions whose title is the fallback, remembered for one regeneration
#: after their next completed turn. In memory: after a restart the short
#: fallback simply stays, which is a title, not a prompt slice.
_MAX_PENDING = 256

_SENTENCE_END = re.compile(r"[。！？!?；;\n]|\.(?=\s|$)")
_CJK = re.compile(r"[぀-ヿ㐀-䶿一-鿿가-힯]")
_EDGE_NOISE = " \t,，、:：-—*#>`\"'“”‘’"


#: H-34: the lowest reasoning effort, which turns Ark's thinking off and asks
#: the other reasoning wires for their least.
TITLE_REASONING_EFFORT = "low"
#: The one mapping where "low" would switch thinking ON for a model that
#: does not think by default (an older Claude's fixed budget): left alone.
_RAISES_THINKING = frozenset({"thinking.budget_tokens"})


def _thinking_can_be_lowered(llm_cfg: Any, model: str = "") -> bool:
    """Whether the title call can ask this model to think less (H-34)."""
    try:
        from openai4s.llm.reasoning import effort_support

        support = effort_support(
            str(getattr(llm_cfg, "provider", "") or ""),
            model or str(getattr(llm_cfg, "model", "") or ""),
            str(getattr(llm_cfg, "base_url", "") or ""),
        )
    except Exception:  # noqa: BLE001 - a title never refuses on capabilities
        return False
    return bool(support.get("supported")) and (
        support.get("parameter") not in _RAISES_THINKING
    )


def _discard_delta(*_args: Any, **_kwargs: Any) -> None:
    """A title is read whole; the stream only keeps the request answering."""


def heuristic_title(text: str) -> str:
    """A short title from the message's first sentence.

    Used when the model gives no title, so a session is never left named by
    the first 80 characters of its prompt: at most 20 characters of a mostly
    CJK sentence, or 8 words (60 characters) of any other.
    """
    raw = (text or "").strip()
    first = ""
    for piece in _SENTENCE_END.split(raw):
        piece = re.sub(r"\s+", " ", piece).strip(_EDGE_NOISE)
        if piece:
            first = piece
            break
    if not first:
        return ""
    letters = first.replace(" ", "")
    cjk = len(_CJK.findall(first))
    # A sentence written in Chinese that names methods or files in Latin
    # letters ("做一个小型模拟研究：比较 Bonferroni、Benjamini–Hochberg…") is
    # still a CJK sentence: counting letters called it English, and its
    # "first 8 words" were the first 60 characters of the prompt again.
    if 2 * cjk >= len(letters) or (cjk >= 4 and _CJK.match(first)):
        # A long CJK sentence reads best cut at its first clause.
        clause = re.split(r"[，,、：:；;]", first, maxsplit=1)[0].strip(_EDGE_NOISE)
        if len(first) > 20 and len(clause) >= 4:
            first = clause
        if len(first) > 20:
            first = first[:20].rstrip(_EDGE_NOISE) + "…"
        return first
    words = first.split(" ")
    if len(words) > 8:
        first = " ".join(words[:8]).rstrip(_EDGE_NOISE) + "…"
    if len(first) > 60:
        first = first[:60].rstrip(_EDGE_NOISE) + "…"
    return first


class SessionTitleService:
    """Summarize a first message and conditionally replace its placeholder."""

    def __init__(
        self,
        *,
        store: SessionTitleStore | StoreProvider,
        broadcast: Broadcast,
        chat_call: ChatCall | None = None,
        thread_factory: ThreadFactory | None = None,
        summarize_call: SummarizeCall | None = None,
        usage_sink: Callable[[str, Any], None] | None = None,
    ) -> None:
        self._store_source = store
        self.broadcast = broadcast
        self._chat_call = chat_call
        self._thread_factory = thread_factory
        self._summarize_call = summarize_call
        # Titling is real billed spend on ordinary user traffic. It reached no
        # meter at all, so a session's first message was free in the ledger.
        self._usage_sink = usage_sink
        self._pending: dict[str, tuple[str, str]] = {}
        self._pending_lock = threading.Lock()

    def _store(self) -> SessionTitleStore:
        source = self._store_source
        return source() if callable(source) else source

    def _title_config(self, llm_cfg):
        """The session's config, with the title model when one is named.

        H-34: and with as little thinking as the provider allows, since a
        title is a few words and a reasoning model spent tens of seconds on it.
        """
        model = ""
        getter = getattr(self._store(), "get_setting", None)
        if callable(getter):
            try:
                model = str(getter(TITLE_MODEL_SETTING) or "").strip()
            except Exception:  # noqa: BLE001 - a title never refuses on settings
                model = ""
        model = model or os.environ.get(TITLE_MODEL_ENV, "").strip()
        if not dataclasses.is_dataclass(llm_cfg):
            return llm_cfg
        changes: dict[str, Any] = {}
        if model:
            changes["model"] = model
        if _thinking_can_be_lowered(llm_cfg, model):
            changes["reasoning_effort"] = TITLE_REASONING_EFFORT
        if not changes:
            return llm_cfg
        try:
            titled = dataclasses.replace(llm_cfg, **changes)
        except Exception:  # noqa: BLE001 - keep the session's own model
            return llm_cfg
        # `__post_init__` refills an empty key from the environment; the
        # destination is unchanged, so the session's own key is the right one.
        titled.api_key = getattr(llm_cfg, "api_key", "")
        return titled

    def _chat(self, messages: list[dict], llm_cfg, **kwargs) -> dict:
        if self._chat_call is not None:
            return self._chat_call(messages, llm_cfg, **kwargs)
        # Resolve the wire client at call time.  Besides avoiding eager provider
        # work, this preserves the gateway's late-monkeypatch behavior.
        from openai4s import llm

        return llm.chat(messages, llm_cfg, **kwargs)

    def summarize(self, user_text: str, llm_cfg, root_frame_id: str = "") -> str | None:
        """Return a cleaned short title, or ``None`` for an unusable reply."""
        source = re.sub(r"\s+", " ", user_text or "").strip()[:2000]
        if not source:
            return None
        messages = [
            {
                "role": "system",
                "content": (
                    "You name chat sessions. Read the user's first message and reply "
                    "with a short title capturing its intent — at most 16 characters "
                    "for Chinese/CJK, or 6 words for English. Reply in the SAME "
                    "language as the message. Output the title only: no surrounding "
                    "quotes, no trailing punctuation, no label like '标题:' or 'Title:'."
                ),
            },
            {"role": "user", "content": source},
        ]
        cfg = self._title_config(llm_cfg)
        # A reasoning model spends output on thinking first; an empty or
        # length-stopped reply is asked once more with more room.
        for budget in (TITLE_MAX_TOKENS, TITLE_RETRY_MAX_TOKENS):
            title = self._ask_title(messages, cfg, budget, root_frame_id)
            if title:
                return title
        return None

    def _ask_title(
        self, messages: list[dict], llm_cfg, max_tokens: int, root_frame_id: str
    ) -> str | None:
        from openai4s.llm.usage import charge_call

        sink = (
            (lambda usage: self._usage_sink(root_frame_id, usage))
            if self._usage_sink is not None
            else None
        )
        try:
            result = self._chat(
                messages,
                llm_cfg,
                max_tokens=max_tokens,
                temperature=0.3,
                # Streamed with the chunks dropped: a reasoning model can think for
                # minutes, and a request that is not streamed has no header to send
                # until it has finished (a real title call waited out its whole timeout).
                on_delta=_discard_delta,
            )
        except BaseException as error:
            charge_call(sink, error)
            raise
        charge_call(sink, result)
        if str(result.get("finish_reason") or "").lower() in (
            "length",
            "max_tokens",
        ):
            return None
        title = (result.get("content") or "").strip()
        if not title:
            return None
        title = title.splitlines()[0].strip()
        title = re.sub(
            r"^(标题|title)\s*[:：]\s*",
            "",
            title,
            flags=re.IGNORECASE,
        )
        title = title.strip().strip("\"“”'`*").strip()
        for opening, closing in (
            ("《", "》"),
            ("「", "」"),
            ("『", "』"),
            ("【", "】"),
            ("（", "）"),
            ("(", ")"),
        ):
            if (
                len(title) >= 2
                and title[0] == opening
                and title[-1] == closing
                and title.count(opening) == 1
                and title.count(closing) == 1
            ):
                title = title[1:-1].strip()
                break
        return title[:80] or None

    def spawn(
        self,
        root_frame_id: str,
        user_text: str,
        llm_cfg,
        placeholder: str,
    ) -> None:
        """Generate and conditionally persist a title on a daemon thread.

        When the model gives no title the placeholder (a prompt slice) is
        replaced by :func:`heuristic_title`, and the session is remembered so
        its next completed turn asks the model once more.
        """

        def target() -> None:
            title = self._model_title(user_text, llm_cfg, root_frame_id)
            if title:
                if title != placeholder:
                    self._replace_title(root_frame_id, placeholder, title)
                return
            shown = heuristic_title(user_text) or placeholder
            if shown != placeholder and not self._replace_title(
                root_frame_id, placeholder, shown
            ):
                return
            self._remember_fallback(root_frame_id, user_text, shown)

        self._start(target, root_frame_id)

    def regenerate_after_turn(
        self, root_frame_id: str, llm_cfg: Any | Callable[[], Any]
    ) -> None:
        """Ask the model once more for a session whose title is the fallback.

        Called when a turn completes. Does nothing for a session the model
        already titled, and asks at most once; the title is replaced only
        while it is still the fallback (a rename wins).
        """
        with self._pending_lock:
            pending = self._pending.pop(root_frame_id, None)
        if pending is None:
            return
        user_text, shown = pending

        def target() -> None:
            try:
                cfg = llm_cfg() if callable(llm_cfg) else llm_cfg
            except Exception:  # noqa: BLE001 - titling must never break a turn
                return
            title = self._model_title(user_text, cfg, root_frame_id)
            if title and title != shown:
                self._replace_title(root_frame_id, shown, title)

        self._start(target, root_frame_id)

    def _model_title(self, user_text: str, llm_cfg, root_frame_id: str) -> str | None:
        try:
            summarize = self._summarize_call or self.summarize
            # The frame travels to whatever is installed here: the gateway
            # overrides `summarize_call`, so a meter that only hooked the
            # default method would never fire on the real path.
            return summarize(user_text, llm_cfg, root_frame_id)
        except Exception:  # noqa: BLE001 - titling must never break a turn
            return None

    def _remember_fallback(
        self, root_frame_id: str, user_text: str, shown: str
    ) -> None:
        with self._pending_lock:
            if len(self._pending) >= _MAX_PENDING:
                self._pending.pop(next(iter(self._pending)))
            self._pending[root_frame_id] = (user_text, shown)

    def _replace_title(self, root_frame_id: str, expected: str, title: str) -> bool:
        """Persist and announce ``title`` while the session still shows ``expected``."""
        store = self._store()
        current = store.get_frame(root_frame_id) or {}
        if current.get("name") or current.get("task_summary") != expected:
            return False
        store.update_frame(root_frame_id, task_summary=title)
        self.broadcast(
            root_frame_id,
            {
                "type": "frame_update",
                "frame_id": root_frame_id,
                "status": "titled",
                "task_summary": title,
            },
        )
        return True

    def _start(self, target: Callable[[], None], root_frame_id: str) -> None:
        factory = self._thread_factory or threading.Thread
        factory(
            target=target,
            name=f"os-title-{root_frame_id}",
            daemon=True,
        ).start()


__all__ = ["SessionTitleService", "heuristic_title"]
