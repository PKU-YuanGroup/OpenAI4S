"""G-103: review findings go back to the agent as one follow-up turn.

An automatic review that found problems used to end as a card. Now, when it
reports findings at or above a severity threshold, they become the input of
one follow-up turn -- queued once the review ends, after the answer's turn,
and only while the session is where that turn left it (``session_moved_on``);
labelled in the transcript as review findings -- asking the agent to verify
each, fix what is real (saving the corrected file as a new version) and say
which did not reproduce. The agent reports per finding through ``review_outcomes`` in its
completion (``finalize_response`` or ``host.submit_output``), and the review
card ends as Fixed, Not reproduced or Unresolved.

Bounded by construction: at most ``MAX_REVIEW_ROUNDS`` review calls per user
turn. A follow-up turn gets no full review; it gets one light re-check of the
findings it was given (H-15), and a re-check's findings are handed back only
while rounds remain (with the default 2, never). The follow-up is an ordinary
metered turn, and it is switchable off per session (``review:followup:<root>``) or for
the instance (``review_followup_min_severity`` = ``off``). The Stage 5
text-only repair switches are separate and unchanged.
"""

from __future__ import annotations

import copy
import json
import re
import threading
from typing import Any, Callable, Mapping

from openai4s.server.completions import response_language

#: Instance setting: the lowest severity handed back (`low`/`medium`/`high`),
#: or `off`.
MIN_SEVERITY_SETTING = "review_followup_min_severity"
DEFAULT_MIN_SEVERITY = "medium"
SEVERITY_RANK = {"low": 1, "medium": 2, "high": 3}
OUTCOMES = ("fixed", "not_reproduced", "unresolved")
_OFF = frozenset({"0", "false", "no", "off"})
_MAX_FINDINGS = 12
#: H-15: review calls one user turn may cause, the full review included. With
#: 2: the review, one follow-up turn, then one light re-check of the findings
#: it was given; a re-check's findings are shown, not handed back again.
MAX_REVIEW_ROUNDS = 2


def session_switch_key(root_frame_id: str) -> str:
    return f"review:followup:{root_frame_id}"


def followup_enabled(store: Any, root_frame_id: str) -> bool:
    """Whether this session hands review findings back (default on)."""

    raw = store.get_setting(session_switch_key(root_frame_id))
    if raw is not None and str(raw).strip().lower() in _OFF:
        return False
    return min_severity(store) is not None


def min_severity(store: Any) -> str | None:
    """The instance's threshold, or None when follow-ups are off."""

    raw = str(store.get_setting(MIN_SEVERITY_SETTING) or "").strip().lower()
    if raw in _OFF:
        return None
    return raw if raw in SEVERITY_RANK else DEFAULT_MIN_SEVERITY


def _clip(value: Any, limit: int) -> str:
    text = " ".join(str(value or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def qualifying_findings(review: Any, minimum: str) -> list[dict[str, Any]]:
    """The review's findings at or above ``minimum``, numbered as listed."""

    if not isinstance(review, Mapping) or review.get("verdict") != "issues":
        return []
    issues = review.get("issues")
    if not isinstance(issues, list):
        return []
    floor = SEVERITY_RANK.get(minimum, SEVERITY_RANK[DEFAULT_MIN_SEVERITY])
    found: list[dict[str, Any]] = []
    for number, issue in enumerate(issues, 1):
        if not isinstance(issue, Mapping):
            continue
        if str(issue.get("kind") or "").strip().lower() == "unverified":
            # H-12: "could not verify" is shown on the card, not handed back.
            continue
        severity = str(issue.get("severity") or "medium").strip().lower()
        severity = severity if severity in SEVERITY_RANK else "medium"
        if SEVERITY_RANK[severity] < floor:
            continue
        found.append(
            {
                "id": number,
                "severity": severity,
                "title": _clip(issue.get("title"), 200),
                "detail": _clip(issue.get("detail"), 1_200),
                "evidence": _clip(issue.get("evidence"), 600),
            }
        )
        if len(found) >= _MAX_FINDINGS:
            break
    return found


_COPY = {
    "en": {
        "lead": (
            "Review findings on your last answer. An automatic review checked "
            "it against the recorded code, outputs and files and reported the "
            "findings below. For each one: verify it against the data. If it "
            "is real, fix it -- recompute what is wrong, correct the report, "
            "table or figure, and save the corrected file under the same name "
            "so it becomes a new version. If it does not reproduce, say why. "
            "Check against the recorded outputs and files, and run only the new "
            "checks a finding needs: a Cell that already ran is not run again in "
            "this turn, its recorded result comes back instead. Leave work the "
            "findings do not touch as it is. The completion's claims are "
            "checked against what this turn itself ran: give `metrics` or "
            "files only for what this turn recomputed or rewrote, and none "
            "when a fix changes no number. Then finish with "
            "finalize_response and include `review_outcomes`: one entry per "
            "finding with its `finding` number, `outcome` (`fixed`, "
            "`not_reproduced` or `unresolved`) and a one-line `note`."
        ),
        "finding": "Finding {id} ({severity}): {title}",
        "evidence": "Evidence: {evidence}",
    },
    "zh": {
        "lead": (
            "关于你上一个回答的审核发现。自动审核对照已记录的代码、输出和文件检查了"
            "这个回答，报告了下面这些发现。请逐条对照数据核实：属实的就修正——重新"
            "计算出错的部分，改正报告、表格或图，并用同一个文件名保存修正后的文件，"
            "使它成为新版本；无法复现的，说明原因。请对照已记录的输出和文件核实，只运行"
            "某条发现需要的新检查：已经运行过的单元在本轮不会再运行，会直接返回它记录"
            "的结果。发现没有涉及的工作保持原样。完成结果里的说法会对照本轮自己"
            "运行的内容核对：只有本轮重新计算或重写的内容才写进 `metrics` 或文件"
            "列表，修正不改变任何数值时两者都不要给。最后"
            "用 finalize_response 结束，并给出 `review_outcomes`：每条发现一项，写明"
            "`finding` 编号、`outcome`（`fixed`、`not_reproduced` 或 "
            "`unresolved`）和一句 `note`。"
        ),
        "finding": "发现 {id}（{severity}）：{title}",
        "evidence": "证据：{evidence}",
    },
}


def followup_text(meta: Mapping[str, Any]) -> str:
    """The follow-up turn's input: the instruction, then each finding."""

    copy_ = _COPY.get(str(meta.get("language") or "en"), _COPY["en"])
    parts = [copy_["lead"]]
    for finding in meta.get("findings") or []:
        lines = [copy_["finding"].format(**finding)]
        if finding.get("detail"):
            lines.append(str(finding["detail"]))
        if finding.get("evidence"):
            lines.append(copy_["evidence"].format(**finding))
        parts.append("\n".join(lines))
    return "\n\n".join(parts)


def _label_items(findings: Any) -> list[dict[str, Any]]:
    """H-10: what the conversation lists for each handed-back finding.

    Number, severity, title and detail: the words a reader needs, never the
    follow-up's protocol instructions.
    """

    items = []
    for finding in findings if isinstance(findings, list) else []:
        if not isinstance(finding, Mapping):
            continue
        number = finding.get("id")
        if not isinstance(number, int) or isinstance(number, bool):
            continue
        if not 0 < number < 100:
            continue
        severity = str(finding.get("severity") or "").strip().lower()
        items.append(
            {
                "id": number,
                "severity": severity if severity in SEVERITY_RANK else "medium",
                "title": _clip(finding.get("title"), 200),
                "detail": _clip(finding.get("detail"), 1_200),
            }
        )
        if len(items) >= _MAX_FINDINGS:
            break
    return items


def message_label(meta: Mapping[str, Any]) -> dict[str, Any]:
    """What the stored user row keeps, so the transcript labels it.

    H-10: the conversation shows this label and its findings in place of the
    follow-up prompt, whose protocol words are for the agent only.
    """

    return {
        "review_step_id": str(meta.get("review_step_id") or ""),
        "findings": len(meta.get("findings") or []),
        "items": _label_items(meta.get("findings")),
    }


#: H-10: the first sentence of each language's follow-up prompt (`_COPY`'s
#: ``lead``; tests/test_h10_review_followup_views.py pins them together).
_OPENINGS = {
    "en": "Review findings on your last answer.",
    "zh": "关于你上一个回答的审核发现。",
}
_FINDING_HEAD = re.compile(r"^(?:Finding (\d+) \(|发现 (\d+)（)", re.MULTILINE)


def _opening_language(text: Any) -> str | None:
    """The language whose follow-up prompt ``text`` opens with, or None."""

    value = str(text or "").lstrip()
    for language, opening in _OPENINGS.items():
        if value.startswith(opening):
            return language
    return None


def _unlabelled_followup(message: Mapping[str, Any]) -> dict[str, Any] | None:
    """H-10: the label a follow-up prompt stored without one reads back as.

    A share snapshot exported before H-10 dropped every message's metadata,
    so its imported follow-up row is the prompt alone. It is known by the
    prompt's own opening plus a protocol field no person types, and shows the
    label line alone: its count, never the prompt.
    """

    if str(message.get("role") or "user") != "user":
        return None
    text = str(message.get("content") or "")
    if _opening_language(text) is None or "review_outcomes" not in text:
        return None
    numbers = {a or b for a, b in _FINDING_HEAD.findall(text)}
    return {"review_step_id": "", "findings": min(len(numbers), 99), "items": []}


def stored_label(message: Mapping[str, Any]) -> dict[str, Any] | None:
    """The label a stored message carries, re-typed for the REST projection.

    H-10: a follow-up prompt stored without its label (an old share snapshot,
    imported) reads back as the label line alone rather than as the prompt.
    """

    metadata = message.get("metadata")
    if isinstance(metadata, str):
        try:
            metadata = json.loads(metadata or "{}")
        except (TypeError, ValueError):
            metadata = None
    raw = metadata.get("review_followup") if isinstance(metadata, Mapping) else None
    if not isinstance(raw, Mapping):
        return _unlabelled_followup(message)
    count = raw.get("findings")
    return {
        "review_step_id": _clip(raw.get("review_step_id"), 64),
        "findings": count if isinstance(count, int) and 0 <= count <= 99 else 0,
        # Rows stored before H-10 carry no items: the label alone.
        "items": _label_items(raw.get("items")),
    }


#: H-10: a review follow-up row as a reader of a conversation sees it, outside
#: the workbench. The label line is the workbench's ("review.followup.label"
#: in frontend/src/features/send/review-copy.ts; a test pins the two).
_READER_COPY = {
    "en": {
        "label": "Review findings · {0} to check",
        "bare": "Review findings",
        "finding": "Finding {id} ({severity}): {title}",
    },
    "zh": {
        "label": "审核发现 · 待核实 {0} 条",
        "bare": "审核发现",
        "finding": "发现 {id}（{severity}）：{title}",
    },
}


def followup_preview(meta: Mapping[str, Any]) -> str:
    """R1-REV-7: what the queue shows for a waiting follow-up.

    The label line the conversation shows for it ("Review findings · N to
    check"), never the instruction text the agent is sent.
    """

    language = str(meta.get("language") or "en")
    return label_text({"findings": len(meta.get("findings") or [])}, language)


def reader_label(message: Mapping[str, Any]) -> dict[str, Any] | None:
    """H-10: the follow-up label a reader is shown in place of this row's
    text, or None for any row that is not a review follow-up."""

    if str(message.get("role") or "user") != "user":
        return None
    return stored_label(message)


def label_text(label: Mapping[str, Any], language: str = "en") -> str:
    """H-10: the label line, then one line per handed-back finding.

    Number, severity, title and detail: what the workbench's row lists. The
    follow-up prompt and its protocol words are never part of it.
    """

    copy_ = _READER_COPY.get(language, _READER_COPY["en"])
    items = _label_items(label.get("items"))
    count = label.get("findings")
    count = count if isinstance(count, int) and 0 < count < 100 else len(items)
    head = copy_["label"].format(count) if count else copy_["bare"]
    rows = [
        "- "
        + copy_["finding"].format(**item)
        + (f" — {item['detail']}" if item["detail"] else "")
        for item in items
    ]
    return head + ("\n\n" + "\n".join(rows) if rows else "")


def reader_text(message: Mapping[str, Any], language: str | None = None) -> str:
    """H-10: the text a reader of a conversation is shown for a message row.

    A review follow-up shows ``label_text`` in ``language`` (by default the
    language its prompt was written in); every other row, its content as
    stored. The stored row and what the model was sent are unchanged.
    """

    content = str(message.get("content") or "")
    label = reader_label(message)
    if label is None:
        return content
    if language not in _READER_COPY:
        language = _opening_language(content) or "en"
    return label_text(label, language)


def _outcomes(completion: Any) -> dict[int, dict[str, str]]:
    output = completion.get("output") if isinstance(completion, Mapping) else None
    raw = output.get("review_outcomes") if isinstance(output, Mapping) else None
    if not isinstance(raw, list):
        return {}
    found: dict[int, dict[str, str]] = {}
    for item in raw[:50]:
        if not isinstance(item, Mapping):
            continue
        number = item.get("finding")
        outcome = str(item.get("outcome") or "").strip().lower()
        if isinstance(number, int) and outcome in OUTCOMES:
            found[number] = {"outcome": outcome, "note": _clip(item.get("note"), 500)}
    return found


def resolution(
    meta: Mapping[str, Any], completion: Any, turn_status: str
) -> dict[str, Any]:
    """Each finding's outcome and the card's: any unresolved finding makes the
    card Unresolved, else any fix makes it Fixed, else Not reproduced. A
    follow-up turn that did not complete leaves every finding unresolved."""

    reported = _outcomes(completion) if turn_status == "completed" else {}
    items = []
    for finding in meta.get("findings") or []:
        given = reported.get(int(finding.get("id") or 0)) or {}
        items.append(
            {
                "finding": finding.get("id"),
                "outcome": given.get("outcome") or "unresolved",
                "note": given.get("note") or "",
            }
        )
    outcomes = {item["outcome"] for item in items}
    if not items or "unresolved" in outcomes:
        status = "unresolved"
    elif "fixed" in outcomes:
        status = "fixed"
    else:
        status = "not_reproduced"
    return {"status": status, "items": items, "turn_status": turn_status}


def recheck_request(
    meta: Mapping[str, Any], completion: Any, turn_status: str
) -> list[dict[str, Any]] | None:
    """H-15: the findings a follow-up's light re-check is about, or None.

    None when the follow-up did not complete or the user turn's review rounds
    are spent. Each finding carries the outcome the agent reported for it.
    """

    review_round = meta.get("round")
    review_round = review_round if isinstance(review_round, int) else 1
    if turn_status != "completed" or review_round + 1 > MAX_REVIEW_ROUNDS:
        return None
    reported = _outcomes(completion)
    found = []
    for finding in meta.get("findings") or []:
        given = reported.get(int(finding.get("id") or 0)) or {}
        found.append(
            {
                **{k: finding.get(k) for k in ("id", "severity", "title", "detail")},
                "evidence": finding.get("evidence") or "",
                "outcome": given.get("outcome") or "unresolved",
                "note": given.get("note") or "",
            }
        )
    return found or None


def newest_request_seq(store: Any, root_frame_id: str) -> int:
    """The newest message sent to the agent in a session, on any branch."""

    try:
        newest = store.list_messages(root_frame_id, newest_first=True, limit=50)
    except Exception:  # noqa: BLE001 - unreadable: nothing newer is known
        return 0
    return max(
        (
            int(message.get("seq") or 0)
            for message in newest
            if message.get("role") == "user"
        ),
        default=0,
    )


def session_moved_on(
    store: Any,
    root_frame_id: str,
    queue: Mapping[str, Any],
    *,
    execution_id: str,
    since_seq: int,
) -> bool:
    """Whether a session went on after a reviewed turn ended.

    The review finishes after its turn now. Its findings are handed back only
    while the session is where that turn left it: ``queue`` (the execution
    coordinator's snapshot) shows no other turn running or waiting, and no
    message newer than ``since_seq`` arrived. Otherwise a follow-up would
    answer findings about an answer the person has already moved past, so
    they stay on the card.
    """

    if queue.get("closed") or int(queue.get("queued_count") or 0):
        return True
    owner = queue.get("owner")
    if isinstance(owner, Mapping) and str(owner.get("execution_id") or "") != (
        execution_id
    ):
        return True
    return newest_request_seq(store, root_frame_id) > since_seq


class ReviewFollowups:
    """Plans, hands over and settles review follow-up turns."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._pending: dict[str, dict[str, Any]] = {}

    def plan(
        self,
        store: Any,
        root_frame_id: str,
        review: Any,
        user_text: str,
        *,
        is_followup_turn: bool,
        review_round: int = 1,
    ) -> dict[str, Any] | None:
        """The follow-up a finished review asks for, or None.

        ``review_round`` is which review of the user turn this is (1 for the
        full review); none is handed back once ``MAX_REVIEW_ROUNDS`` is reached.
        """

        if is_followup_turn or not isinstance(review, Mapping):
            return None
        if review_round >= MAX_REVIEW_ROUNDS:
            return None
        step_id = review.get("step_id")
        if not step_id or not followup_enabled(store, root_frame_id):
            return None
        minimum = min_severity(store) or DEFAULT_MIN_SEVERITY
        findings = qualifying_findings(review, minimum)
        if not findings:
            return None
        output = {k: copy.deepcopy(v) for k, v in review.items() if k != "step_id"}
        return {
            "review_step_id": str(step_id),
            "findings": findings,
            "language": response_language(user_text),
            "review_output": output,
            "round": review_round,
        }

    def register(self, request_id: str, meta: dict[str, Any]) -> None:
        with self._lock:
            self._pending[str(request_id)] = meta

    def take(self, request_id: str | None) -> dict[str, Any] | None:
        if not request_id:
            return None
        with self._lock:
            return self._pending.pop(str(request_id), None)

    @staticmethod
    def publish(
        store: Any,
        emit: Callable[[dict], None],
        root_frame_id: str,
        meta: Mapping[str, Any],
        state: Mapping[str, Any],
    ) -> None:
        """Write the card's resolution onto its review step and stream it."""

        output = dict(meta.get("review_output") or {})
        output["resolution"] = dict(state)
        step_id = str(meta.get("review_step_id") or "")
        store.update_step(step_id, output=output)
        emit(
            {
                "type": "step_update",
                "frame_id": root_frame_id,
                "step_id": step_id,
                "status": "done",
                "output": output,
            }
        )

    def started(
        self,
        store: Any,
        emit: Callable[[dict], None],
        root_frame_id: str,
        meta: Mapping[str, Any],
    ) -> None:
        self.publish(
            store,
            emit,
            root_frame_id,
            meta,
            {
                "status": "in_progress",
                "items": [
                    {"finding": f.get("id"), "outcome": None, "note": ""}
                    for f in meta.get("findings") or []
                ],
            },
        )

    def settle(
        self,
        store: Any,
        emit: Callable[[dict], None],
        root_frame_id: str,
        meta: Mapping[str, Any],
        completion: Any,
        turn_status: str,
    ) -> dict[str, Any]:
        state = resolution(meta, completion, turn_status)
        self.publish(store, emit, root_frame_id, meta, state)
        return state

    def settle_unrun(
        self,
        store: Any,
        emit: Callable[[dict], None],
        root_frame_id: str,
        request_id: str | None,
    ) -> dict[str, Any] | None:
        """R1-REV-1: a follow-up that left the queue without running.

        Its card read "being checked" for good: only the turn settled it.
        Whoever takes the meta settles it, so a turn that did start (and took
        it) is untouched.
        """

        meta = self.take(request_id)
        if meta is None:
            return None
        return self.settle(store, emit, root_frame_id, meta, None, "cancelled")


__all__ = [
    "DEFAULT_MIN_SEVERITY",
    "MAX_REVIEW_ROUNDS",
    "MIN_SEVERITY_SETTING",
    "OUTCOMES",
    "ReviewFollowups",
    "followup_enabled",
    "followup_preview",
    "followup_text",
    "label_text",
    "message_label",
    "min_severity",
    "newest_request_seq",
    "qualifying_findings",
    "reader_label",
    "reader_text",
    "recheck_request",
    "resolution",
    "session_moved_on",
    "session_switch_key",
    "stored_label",
]
