"""H-9: a review follow-up turn does not silently re-run recorded Cells.

A follow-up turn answers an automatic review's findings. In a real run one
decided to "re-run A1-A20 in order for a complete evidence chain": it executed
a 75-second Cell again and a Cell that SIGKILLs the kernel, the kernel died a
second time, and a session that already had a complete answer ended Failed. A
sentence in the follow-up prompt was the only thing in the way.

The executor now enforces it. In a follow-up turn, before a Code Cell runs:

* code that never ran in this session (a NEW check) runs as usual;
* code that already ran -- the same ``execution_log.code_hash``, or the same
  code once comments and layout are set aside -- is not run again: the model
  gets the recorded result with a note saying so;
* such a Cell runs again only when the model says why, with a first line
  ``# rerun: <reason>`` (``RERUN_MARKER``);
* and never when the recorded Cell is destructive (kills a process, exits the
  interpreter, deletes or overwrites files: the kernel recovery's static replay
  classification, ``kernel.recovery.replay_safety_error``, plus the explicit
  signatures below) or ran for ``LONG_CELL_SECONDS`` or more.

A model that wants something recomputed writes a new check that does only
that; changing the code is then a different Cell, which is the point: what is
stopped is a blind replay of recorded work.
"""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Mapping

from openai4s.agent.actions import CodeCell, is_completion_only_cell
from openai4s.agent.runtime import format_observation
from openai4s.kernel.recovery import replay_safety_error

#: A recorded Cell that ran at least this long is never re-run in a follow-up.
LONG_CELL_SECONDS = 30.0

#: The explicit way to re-run a recorded Cell: its first non-blank line.
RERUN_MARKER = re.compile(r"^\s*#\s*rerun\s*:\s*(?P<reason>\S.{2,})$", re.IGNORECASE)

#: What a destructive Cell does, by signature, in the words the note uses.
#: Checked before the generic replay classification so the reason is specific.
_DESTRUCTIVE: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(
            r"\bos\.kill(?:pg)?\s*\(|\bSIGKILL\b|\.kill\s*\(|\.terminate\s*\("
            r"|\bpkill\b|\bkillall\b|\bkill\s+-\d|\bos\.abort\s*\(|\bpskill\s*\("
        ),
        "kills a process",
    ),
    (
        re.compile(
            r"\bsys\.exit\s*\(|\bos\._exit\s*\(|^\s*(?:exit|quit)\s*\(\s*\d*\s*\)"
            r"|^\s*q\s*\(\s*(?:save\s*=|\)|\"no\")",
            re.MULTILINE,
        ),
        "exits the interpreter",
    ),
    (
        re.compile(
            r"\brmtree\s*\(|\bos\.remove\s*\(|\.unlink\s*\(|\bunlink\s*\("
            r"|\.rmdir\s*\(|\bsend2trash\b|\bfile\.remove\s*\(|\brm\s+-[a-zA-Z]*[rf]"
        ),
        "deletes files",
    ),
)

#: What the user reads in the turn where the Cell would have run.
_NARRATION = {
    "en": {
        "reused": (
            "This step already ran earlier in this session, so its recorded "
            "result was used instead of running it again."
        ),
        "never": (
            "This step already ran earlier in this session and is not run again "
            "while answering review findings ({reason}); its recorded result was "
            "used."
        ),
        "kills a process": "it ends a process",
        "exits the interpreter": "it exits the interpreter",
        "deletes files": "it deletes files",
        "changes": "it may change files or processes",
        "long": "it ran for a long time",
    },
    "zh": {
        "reused": "这一步在本会话中已经运行过，这次直接沿用记录的结果，没有重新运行。",
        "never": "这一步在本会话中已经运行过，处理审核发现时不会再运行它（{reason}），这次沿用记录的结果。",
        "kills a process": "它会结束进程",
        "exits the interpreter": "它会退出解释器",
        "deletes files": "它会删除文件",
        "changes": "它可能改动文件或进程",
        "long": "它运行时间较长",
    },
}


@dataclass(frozen=True)
class HeldCell:
    """A recorded Cell handed back instead of run: what the model and user read."""

    observation: str
    narration: str
    cell_index: Any
    rerunnable: bool


def _namespace(language: Any) -> str:
    value = str(language or "python").strip().lower()
    return "r" if value == "r" or value.startswith("r ") else "python"


def normal_form(code: str, language: str) -> str:
    """The code with comments and layout set aside, for "the same Cell"."""

    source = str(code or "")
    if _namespace(language) == "python":
        try:
            return "py:" + ast.dump(ast.parse(source, mode="exec"))
        except (SyntaxError, ValueError, TypeError, MemoryError, RecursionError):
            pass
    lines = []
    for line in source.splitlines():
        text = " ".join(line.split())
        if text and not text.startswith("#"):
            lines.append(text)
    return "txt:" + "\n".join(lines)


def rerun_reason(code: str) -> str | None:
    """The reason a ``# rerun: <reason>`` first line gives, or None."""

    for line in str(code or "").splitlines():
        if not line.strip():
            continue
        match = RERUN_MARKER.match(line)
        return match.group("reason").strip() if match else None
    return None


def destructive_reason(code: str, language: str) -> str | None:
    """Why re-running this Cell could do harm, or None."""

    for pattern, reason in _DESTRUCTIVE:
        if pattern.search(code or ""):
            return reason
    lang = "r" if _namespace(language) == "r" else "python"
    replay = replay_safety_error(str(code or ""), language=lang)
    if replay is None:
        return None
    return f"may change files, processes or the network ({replay})"


def _wall(cell: Mapping[str, Any]) -> float:
    value = cell.get("wall_s")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0.0
    return float(value) if value == value and value >= 0 else 0.0


def _never_ran(cell: Mapping[str, Any]) -> bool:
    error = str(cell.get("error") or "")
    return error.startswith("the cell was cancelled before it started")


class RecordedCellGuard:
    """Hold back a follow-up turn's re-run of a Cell this session recorded."""

    def __init__(
        self,
        load_cells: Callable[[], Iterable[Mapping[str, Any]]],
        *,
        workspace: str | None = None,
        language: str = "en",
    ) -> None:
        self._load = load_cells
        self._workspace = workspace
        self._language = language if language in _NARRATION else "en"
        #: (namespace, normal form) -> (latest recorded Cell, longest wall_s).
        self._index: dict[tuple[str, str], tuple[Mapping[str, Any], float]] | None
        self._index = None

    def _recorded(self, action: CodeCell) -> tuple[Mapping[str, Any], float] | None:
        if self._index is None:
            # Read once, at the turn's first Cell: the Cells recorded before it.
            self._index = {}
            try:
                cells = list(self._load() or [])
            except Exception:  # noqa: BLE001 - an unreadable log holds nothing back
                cells = []
            for cell in cells:
                if not isinstance(cell, Mapping) or _never_ran(cell):
                    continue
                if str(cell.get("visibility") or "") in {"system", "recovery"}:
                    continue
                code = str(cell.get("code") or "")
                if not code.strip():
                    continue
                namespace = _namespace(cell.get("language") or cell.get("kernel_id"))
                key = (namespace, normal_form(code, namespace))
                earlier = self._index.get(key)
                longest = max(_wall(cell), earlier[1] if earlier else 0.0)
                self._index[key] = (cell, longest)
        namespace = _namespace(action.language)
        # Equal source (an equal `execution_log.code_hash`) has an equal normal
        # form, so this one lookup covers the exact repeat as well.
        return self._index.get((namespace, normal_form(action.code, namespace)))

    def check(self, action: CodeCell) -> HeldCell | None:
        """The recorded result to hand back, or None to run the Cell."""

        if not isinstance(action, CodeCell) or is_completion_only_cell(action):
            return None
        found = self._recorded(action)
        if found is None:
            return None
        cell, wall = found
        never = destructive_reason(str(cell.get("code") or ""), action.language)
        long_run = never is None and wall >= LONG_CELL_SECONDS
        if long_run:
            never = (
                f"ran for {wall:.0f} s, and a Cell that ran "
                f"{LONG_CELL_SECONDS:.0f} s or more is not re-run"
            )
        if never is None and rerun_reason(action.code):
            return None
        copy = _NARRATION[self._language]
        if never is None:
            narration = copy["reused"]
        else:
            key = "long" if long_run else never if never in copy else "changes"
            narration = copy["never"].format(reason=copy[key])
        return HeldCell(
            observation=self._observation(cell, wall, never),
            narration=narration,
            cell_index=cell.get("cell_index"),
            rerunnable=never is None,
        )

    def _observation(
        self, cell: Mapping[str, Any], wall: float, never: str | None
    ) -> str:
        status = str(cell.get("status") or "recorded")
        timing = f", {wall:.1f} s" if wall else ""
        head = (
            "[Recorded result -- not re-run] This code already ran in this "
            f"session as cell {cell.get('cell_index')} ({status}{timing}). This "
            "is a review follow-up turn: a Cell that already ran is not run "
            "again, and its recorded result is below."
        )
        if never is not None:
            note = (
                f" It is never re-run in a review follow-up because it {never}. "
                "Use the recorded result or read the files it wrote; if a "
                "finding needs something recomputed, write a new check that "
                "does only that."
            )
        else:
            note = (
                " Use it, read the files it wrote, or write a NEW check that "
                "answers the finding. Only if this exact Cell must run again "
                "(for example, a new check needs a variable the kernel lost), "
                "resend it with the first line `# rerun: <why it must run "
                "again>`."
            )
        recorded = {
            "stdout": cell.get("stdout") or "",
            "stderr": cell.get("stderr") or "",
            "error": cell.get("error") or None,
            "cwd": self._workspace,
        }
        return head + note + "\n\n" + format_observation(recorded)


__all__ = [
    "HeldCell",
    "LONG_CELL_SECONDS",
    "RERUN_MARKER",
    "RecordedCellGuard",
    "destructive_reason",
    "normal_form",
    "rerun_reason",
]
