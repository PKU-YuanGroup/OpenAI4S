"""H-79: "Continue in a new session".

``POST /frames/{id}/continuation`` (``continuation_routes.py``) starts a new
session in the same project from the composer's draft, carrying a summary of
this one and references to its files, so a long or tangled session can be
left behind without losing what it established:

* the summary is one model call (metered as ``continuation``, streamed with
  the chunks dropped) over the session's own messages -- what the person
  typed (``message_origin.person_messages``; prompts the harness composed are
  left out) and the agent's answers -- using the compaction handoff prompt
  (``prompts.SUMMARY_FORK``) and its headings;
* nothing is created until that call succeeds; then the new session gets a
  note row linking back to its origin (``metadata["continuation"]``), the
  link itself (setting ``continuation:<new root>``), and the draft as its
  first message. The summary and file references reach the model in that
  first turn's model copy only (``first_turn_context``); the stored user row
  is the person's draft;
* the new session is a plain new session: no plan, no pending question, no
  review follow-up, no session switches are copied from the origin.
"""

from __future__ import annotations

import json
import re
import threading
import time
from typing import Any, Callable, Mapping

from openai4s.agent.compaction import HANDOFF_FIELDS
from openai4s.server import message_origin
from openai4s.server.errors import GatewayError

#: Setting key prefix: ``continuation:<new root>`` -> the carried record.
SETTING_PREFIX = "continuation"
#: The message-row metadata key of the new session's link-back note.
NOTE_KEY = "continuation"
#: The model call's purpose on the Usage page (H-57).
PURPOSE = "continuation"
#: How much of the origin's history the summary call sees.
CONTEXT_CHARS = 60_000
#: How many stored messages are read for it (newest kept).
MAX_MESSAGES = 400
#: The summary is a handoff, not a report.
SUMMARY_MAX_TOKENS = 2_048
#: File references carried at most.
MAX_ARTIFACTS = 40
#: The longest draft accepted (the turn's own limit, checked before any spend).
MAX_DRAFT_CHARS = 200_000

#: The handoff's runtime heading always states the host's fact, never the
#: model's guess: the new session starts a new kernel.
_KERNEL_FACT = (
    "None -- this is a new session with a new kernel; no variable from the "
    "earlier session exists here. Files are reached through the references "
    "below."
)
_KERNEL_HEADING = re.compile(
    r"(?ims)^#{0,3}\s*Active Kernel Generation\b.*?(?=^#{1,3}\s*(?:"
    + "|".join(re.escape(field) for field in HANDOFF_FIELDS[:-1])
    + r")\b|\Z)"
)

_BUSY: set[str] = set()
_BUSY_LOCK = threading.Lock()


def setting_key(root_frame_id: str) -> str:
    return f"{SETTING_PREFIX}:{root_frame_id}"


def _transcript_rows(store: Any, root: str) -> list[dict]:
    try:
        branch = store.active_session_branch(root)
    except Exception:  # noqa: BLE001 - an unbranched session reads all
        branch = None
    rows = list(
        store.list_messages(
            root, branch_id=branch, limit=MAX_MESSAGES, newest_first=True
        )
    )
    rows.reverse()
    people = {id(row) for row in message_origin.person_messages(rows)}
    out: list[dict] = []
    for row in rows:
        role = str(row.get("role") or "")
        if role == "user":
            if id(row) not in people:
                continue  # composed by the harness: not one word is theirs
            text = message_origin.person_text(row)
        elif role == "assistant":
            text = str(row.get("content") or "")
        else:
            continue
        if text.strip():
            out.append({"role": role, "content": text})
    return out


def _artifacts(store: Any, root: str) -> list[dict]:
    try:
        rows = store.list_artifacts({"root_frame_id": root})
    except Exception:  # noqa: BLE001 - a session without files carries none
        return []
    out = []
    for row in rows:
        version = str(row.get("latest_version_id") or "")
        name = str(row.get("filename") or "")
        if not version or not name:
            continue
        out.append(
            {
                "artifact_id": str(row.get("artifact_id") or ""),
                "filename": name,
                "version_id": version,
            }
        )
    return out[:MAX_ARTIFACTS]


def _listing(artifacts: list[dict]) -> str:
    return "\n".join(
        f"- {a['filename']} (version {a['version_id']})" for a in artifacts
    )


def request_messages(
    title: str, transcript: list[dict], artifacts: list[dict]
) -> list[dict]:
    from openai4s.prompts import SUMMARY_FORK
    from openai4s.server.side_question import render_transcript

    body = (
        "Session title: "
        + (title or "(untitled)")
        + "\n\nTranscript (the person's own messages and the agent's answers):\n\n"
        + (render_transcript(transcript, CONTEXT_CHARS) or "(no messages)")
        + "\n\nFiles this session produced:\n"
        + (_listing(artifacts) or "None recorded")
        + "\n\nHost fact -- Active Kernel Generation: "
        + _KERNEL_FACT
    )
    return [
        {"role": "system", "content": SUMMARY_FORK},
        {"role": "user", "content": body},
    ]


def normalize_summary(text: str) -> str:
    """The model's handoff with the host's kernel fact as its last heading."""

    summary = _KERNEL_HEADING.sub("", str(text or "").strip()).strip()
    if not summary:
        return ""
    return summary + "\n\n## Active Kernel Generation\n" + _KERNEL_FACT


def _draft(body: Any) -> str:
    message = body.get("message") if isinstance(body, Mapping) else None
    if not isinstance(message, str) or not message.strip():
        raise GatewayError(
            400, "message is required: what to do in the new session", "bad_request"
        )
    if len(message) > MAX_DRAFT_CHARS:
        raise GatewayError(
            413,
            f"this message is {len(message):,} characters; the limit is "
            f"{MAX_DRAFT_CHARS:,}",
            "message_too_large",
        )
    return message


def _summarize(
    runner: Any, origin: Mapping[str, Any], chat_fn: Callable[..., Any]
) -> tuple[str, list[dict]]:
    from openai4s.llm.client import credential_missing
    from openai4s.llm.models import LLMError, MissingCredentialError

    root = str(origin["frame_id"])
    project_id = str(origin.get("project_id") or "default")
    state = runner._existing_state(root)  # noqa: SLF001
    if state is None:
        state = runner._state(root, project_id)  # noqa: SLF001
    no_model = GatewayError(409, "no model is configured for this session", "no_model")
    try:
        llm_cfg = runner._llm_cfg(state)  # noqa: SLF001
        missing = credential_missing(llm_cfg)
    except GatewayError:
        raise
    except Exception as error:  # noqa: BLE001 - no usable model
        raise no_model from error
    if missing:
        raise no_model
    runner.enforce_llm_quota(root)
    store = runner.store
    artifacts = _artifacts(store, root)
    title = str(origin.get("name") or origin.get("task_summary") or "")
    try:
        reply = chat_fn(
            request_messages(title, _transcript_rows(store, root), artifacts),
            llm_cfg,
            max_tokens=SUMMARY_MAX_TOKENS,
            # Streamed with the chunks dropped, so a reasoning model that
            # thinks for minutes is not timed out waiting for a header.
            on_delta=lambda *_args, **_kwargs: None,
        )
    except MissingCredentialError as error:
        raise no_model from error
    except LLMError as error:
        usage = getattr(error, "usage", None)
        if usage:
            runner._record_overhead_usage(root, usage, PURPOSE)  # noqa: SLF001
        # Fixed words: the provider's own text is never forwarded.
        raise GatewayError(
            502,
            "the model could not summarise this session; try again",
            "continuation_failed",
        ) from error
    usage = reply.get("usage") if isinstance(reply, Mapping) else None
    if usage:
        runner._record_overhead_usage(root, usage, PURPOSE)  # noqa: SLF001
    summary = normalize_summary(str((reply or {}).get("content") or ""))
    if not summary:
        raise GatewayError(
            502,
            "the model returned no summary of this session; try again",
            "continuation_failed",
        )
    return summary, artifacts


def start(
    runner: Any,
    origin: Mapping[str, Any],
    body: Any,
    *,
    chat_fn: Callable[..., Any],
    owner_user_id: str | None = None,
) -> dict[str, Any]:
    """Summarise ``origin``, open the new session and send it the draft."""

    draft = _draft(body)
    root = str(origin["frame_id"])
    project_id = str(origin.get("project_id") or "default")
    with _BUSY_LOCK:
        if root in _BUSY:
            raise GatewayError(
                409,
                "this session is already being continued in a new one",
                "continuation_busy",
            )
        _BUSY.add(root)
    try:
        summary, artifacts = _summarize(runner, origin, chat_fn)
        store = runner.store
        new_root = runner.create_session(
            project_id,
            model=origin.get("model") or None,
            owner_user_id=owner_user_id,
        )
        title = str(origin.get("name") or origin.get("task_summary") or "")
        record = {
            "from_frame_id": root,
            "from_title": title,
            "summary": summary,
            "artifacts": artifacts,
            "created_at": int(time.time() * 1000),
        }
        store.set_setting(setting_key(new_root), json.dumps(record))
        store.add_message(
            root_frame_id=new_root,
            role="assistant",
            content=f'Continued from "{title or root}".',
            frame_id=new_root,
            metadata={NOTE_KEY: _note(record)},
        )
        result: dict[str, Any] = {
            "ok": True,
            "frame_id": new_root,
            "project_id": project_id,
            "from_frame_id": root,
            "artifacts": len(artifacts),
            "sent": True,
        }
        try:
            job = runner.submit_message(new_root, project_id, draft)
            result["job_id"] = getattr(job, "job_id", None)
        except GatewayError as error:
            # The new session exists and links back; only the draft was not
            # sent. Said, so the client keeps the draft and opens the session.
            result.update(sent=False, error=error.message, code=error.error_code or "")
        return result
    finally:
        with _BUSY_LOCK:
            _BUSY.discard(root)


def _note(record: Mapping[str, Any]) -> dict:
    return {
        "from_frame_id": str(record.get("from_frame_id") or ""),
        "from_title": str(record.get("from_title") or ""),
        "summary": str(record.get("summary") or ""),
        "artifacts": [
            {"filename": a.get("filename"), "version_id": a.get("version_id")}
            for a in record.get("artifacts") or []
            if isinstance(a, Mapping)
        ],
    }


def stored(message: Mapping[str, Any]) -> dict | None:
    """The link-back note a message row carries, for the messages route."""

    note = message_origin.metadata_of(message).get(NOTE_KEY)
    if not isinstance(note, Mapping) or not note.get("from_frame_id"):
        return None
    return _note(note)


def _record(store: Any, root: str) -> dict | None:
    try:
        raw = store.get_setting(setting_key(root))
    except Exception:  # noqa: BLE001
        return None
    try:
        record = json.loads(raw) if raw else None
    except (TypeError, ValueError):
        return None
    return record if isinstance(record, dict) else None


def first_turn_context(store: Any, root: str, history: list) -> str:
    """The carried block for a continued session's first turn, else ``""``.

    Only while the provider history holds no user message yet: once the first
    turn's model copy (which carries the block) is in the history, later turns
    read it from there.
    """

    if any(isinstance(m, Mapping) and m.get("role") == "user" for m in history or ()):
        return ""
    record = _record(store, root)
    if not record or not record.get("summary"):
        return ""
    title = str(record.get("from_title") or record.get("from_frame_id") or "")
    lines = [
        f'[Continued from the session "{title}" in this project. This is a '
        "summary of that session for context; the person's request follows "
        "after it.]",
        str(record["summary"]),
    ]
    artifacts = [a for a in record.get("artifacts") or [] if isinstance(a, Mapping)]
    if artifacts:
        lines.append(
            "Files from that session. To use one here, bring it into this "
            "session first with host.materialise_artifact(version_id), which "
            "copies it with a lineage edge back:\n" + _listing(artifacts)
        )
    lines.append("[End of the carried context.]")
    return "\n\n".join(lines)


__all__ = [
    "NOTE_KEY",
    "PURPOSE",
    "first_turn_context",
    "normalize_summary",
    "request_messages",
    "setting_key",
    "start",
    "stored",
]
