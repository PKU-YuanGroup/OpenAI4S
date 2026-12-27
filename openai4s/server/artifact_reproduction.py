"""G-108: a standalone reproduction script for one Artifact version, on demand.

Provenance -> Code showed the raw code of the Cell that wrote a file. That
code depends on the kernel state earlier Cells left behind (variables,
imports, intermediate files), so it does not run on its own. This module
builds a standalone script from the Cells the version actually depends on,
with one model call, only when the user asks:

* **Selection is deterministic and local.** The producing Cell; the Cells
  that produced the versions it read, recursively, through the recorded
  lineage edges; and, for each selected Cell, the latest earlier Cell that
  wrote a variable it reads (``variable_reads`` / ``variable_writes`` of the
  execution log), until nothing new is needed. "Earlier" is in the kernel that
  the Cell ran in: a branch has a state of its own, a revert goes back to an
  older one, and a background Cell shares files with the others but no variable.
  Only Cells of the target's language in the same session; at most
  :data:`MAX_CELLS`, the ones nearest the target kept.
* **What the model sees is code and names, never contents.** The selected
  Cells' code with credential-shaped string literals, secret-named
  assignments, key-bearing URL parts and home-directory paths redacted; the
  names of the input files; the name of the file to recreate. No file bytes,
  no outputs, no secrets.
* **One metered call, cached per version.** The call goes through the
  session's own model configuration, its quota gate and its usage sink (the
  gateway's enforcing overhead meter). The result is stored with the exact
  version in the settings table (``artifact_repro:<version_id>``, no
  migration) and served from there until the user asks again.
* **Clearly generated.** The cached record says which model wrote it, from
  which Cells, when, and that it was generated; the UI labels it so and keeps
  the raw Cell code beside it.
"""

from __future__ import annotations

import dataclasses
import functools
import json
import posixpath
import re
import threading
import time
from types import SimpleNamespace
from typing import Any, Callable, Iterable, Mapping, Sequence

from openai4s.execution.dependencies import ran_in_own_kernel, unsure_names
from openai4s.observability import _looks_opaque, redact_identities, redact_url
from openai4s.storage.branch_projection import project_branch_records

KEY_PREFIX = "artifact_repro:"
#: 2: the prompt says from which Cell a name comes when their order does not.
PROMPT_VERSION = 2
#: At most this many Cells go into one script.
MAX_CELLS = 16
#: Per-Cell and total code budgets for the prompt, in characters.
MAX_CELL_CHARS = 12_000
MAX_TOTAL_CHARS = 60_000
#: Output room: a reasoning model spends some of it thinking first.
MAX_TOKENS = 8192
#: The longest the user waits on the button.
TIMEOUT_S = 120.0
#: Lineage is followed this many versions deep.
MAX_DEPTH = 8

_LANGUAGES = {"python": ("Python", "python", ".py"), "r": ("R", "r", ".R")}
_FAILED = frozenset({"error", "failed", "interrupted", "cancelled"})
_HIDDEN = frozenset({"system", "recovery"})

#: For a Cell, the ones that ran before it on its branch, oldest first.
CellsBefore = Callable[[Mapping[str, Any]], Sequence[Mapping[str, Any]]]

_inflight: set[str] = set()
_inflight_lock = threading.Lock()


class ReproductionError(Exception):
    """A refusal or failure the route turns into ``{error, code}``."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


class HistoryDamaged(Exception):
    """A checkpoint that the branch of a Cell stands on is not there."""


# --------------------------------------------------------------------------
# Cell selection
# --------------------------------------------------------------------------


def _language(cell: Mapping[str, Any] | None) -> str:
    raw = str((cell or {}).get("language") or "python").strip().lower()
    return "r" if raw in {"r", "rscript"} else raw


def _key(cell: Mapping[str, Any]) -> str:
    return str(cell.get("producing_cell_id") or "")


def lineage_cells(
    store: Any, version_id: str, root_frame_id: str
) -> tuple[set[str], list[str]]:
    """The Cells behind ``version_id`` through recorded lineage, and the
    names of the inputs no Cell of this session produced."""

    producers: set[str] = set()
    external: list[str] = []
    seen: set[str] = set()
    frontier: list[tuple[str, int]] = [(version_id, 0)]
    while frontier:
        vid, depth = frontier.pop()
        if vid in seen or depth > MAX_DEPTH:
            continue
        seen.add(vid)
        meta = store.version_meta(vid) or {}
        name = _file_name(meta.get("filename"))
        cell_id = str(meta.get("producing_cell_id") or "")
        cell = store.cell_detail(cell_id) if cell_id else None
        if not cell or str(cell.get("root_frame_id") or "") != root_frame_id:
            if vid != version_id and name and name not in external:
                external.append(name)
            continue
        producers.add(cell_id)
        try:
            inputs = store.lineage_inputs(vid, producing_cell_id=cell_id)
        except TypeError:
            inputs = store.lineage_inputs(vid)
        for item in inputs:
            bound = str(item.get("version_id") or "")
            if bound:
                frontier.append((bound, depth + 1))
            elif item.get("filename") or item.get("path"):
                label = _file_name(item.get("filename") or item.get("path"))
                if label and label not in external:
                    external.append(label)
    return producers, external


def _position(cell: Mapping[str, Any]) -> int:
    return int(cell.get("state_revision") or cell.get("cell_index") or 0)


def cells_before(store: Any, root_frame_id: str) -> CellsBefore:
    """The history that each Cell of a session was added to.

    It begins with what the Cell's branch took over from its checkpoint, and what
    a revert had dropped is not in it. The open branch has no part in it, nor has
    a later revert or undo, so a version's Cells are always the same ones.
    """

    @functools.cache
    def on_branch(branch_id: str) -> list[Mapping[str, Any]]:
        return store.list_cells(root_frame_id, branch_id=branch_id)

    branches = {root_frame_id} | {
        branch["branch_id"] for branch in store.list_session_branches(root_frame_id)
    }
    ran_on = {_key(cell): b for b in branches for cell in on_branch(b)}
    checkpoints = SimpleNamespace(
        get_session_branch=store.get_session_branch,
        get_session_checkpoint=store.session_checkpoint_outlines(root_frame_id).get,
    )
    #: A history, and where in it a Cell stands. What comes before a Cell in one
    #: history is its own, so a history answers for all the Cells in it.
    known: dict[str, tuple[list[Mapping[str, Any]], int]] = {}

    def before(cell: Mapping[str, Any]) -> Sequence[Mapping[str, Any]]:
        key = _key(cell)
        if key not in known and key in ran_on:
            try:
                history = project_branch_records(
                    checkpoints,
                    root_frame_id,
                    ran_on[key],
                    list_local=on_branch,
                    record_position=_position,
                    cursor_key="cell_cursor",
                    as_of=_position(cell),
                )
            except ValueError as error:
                raise HistoryDamaged(str(error)) from error
            for place, row in enumerate(history):
                known.setdefault(_key(row), (history, place))
        history, place = known.get(key, ([], 0))
        return history[:place]

    return before


def _gives_variables(cell: Mapping[str, Any]) -> bool:
    """Whether a later Cell of its branch may have a variable from this one."""

    return (
        not ran_in_own_kernel(cell)
        and str(cell.get("status") or "").lower() not in _FAILED
    )


def select_cells(
    cells: list[Mapping[str, Any]],
    target_id: str,
    producers: Iterable[str] = (),
    before: CellsBefore | None = None,
) -> tuple[list[Mapping[str, Any]], bool]:
    """The Cells a standalone script for ``target_id``'s output needs, in
    execution order, and whether the :data:`MAX_CELLS` cap dropped any.

    Without ``before``, all of ``cells`` ran on one branch."""

    order = {_key(cell): i for i, cell in enumerate(cells) if _key(cell)}
    if target_id not in order:
        return [], False
    target = cells[order[target_id]]
    language = _language(target)
    usable = {
        _key(cell)
        for cell in cells
        if _key(cell)
        and _language(cell) == language
        and str(cell.get("visibility") or "scientific") not in _HIDDEN
    }
    if before is None:
        before = lambda cell: cells[: order[_key(cell)]]  # noqa: E731
    chosen = {target_id} | {p for p in producers if p in usable}
    # The newest one is taken first: its history has the older ones in it.
    pending = sorted(chosen, key=lambda cid: order[cid])
    while pending:
        reader = cells[order[pending.pop()]]
        if ran_in_own_kernel(reader):
            continue
        writers = [
            cell
            for cell in before(reader)
            if _key(cell) in usable and _gives_variables(cell)
        ]
        for name in reader.get("variable_reads") or []:
            for cell in reversed(writers):
                if name in (cell.get("variable_writes") or []):
                    if _key(cell) not in chosen:
                        chosen.add(_key(cell))
                        pending.append(_key(cell))
                    if name not in unsure_names(cell)[1]:
                        break  # Otherwise it may still be an earlier one.
    picked = sorted(chosen, key=lambda cid: order[cid])
    truncated = len(picked) > MAX_CELLS
    if truncated:
        # The target is last of its own dependencies; keep the nearest ones.
        picked = picked[-MAX_CELLS:]
        if target_id not in picked:
            picked = picked[1:] + [target_id]
    return [cells[order[cid]] for cid in picked], truncated


def kernel_notes(
    selected: Sequence[Mapping[str, Any]], before: CellsBefore
) -> list[str]:
    """Where the order of the selected Cells names the wrong source of a variable.

    Read from top to bottom, a name has the value that the last Cell above gave it.
    That is wrong when this Cell is here for a file that it wrote, and the reader
    did not share its kernel.
    """

    def writes(cell: Mapping[str, Any], name: str) -> bool:
        return name in (cell.get("variable_writes") or [])

    #: (reader, source or None, the last one above) -> names
    found: dict[tuple[Any, Any, Any], list[str]] = {}
    for place, reader in enumerate(selected):
        history = [] if ran_in_own_kernel(reader) else before(reader)
        shared = {_key(cell) for cell in history if not ran_in_own_kernel(cell)}
        for name in reader.get("variable_reads") or []:
            above = [cell for cell in reversed(selected[:place]) if writes(cell, name)]
            if not above or _key(above[0]) in shared:
                continue
            sources = [c for c in above if _key(c) in shared and _gives_variables(c)]
            numbers = tuple(
                cell and cell.get("cell_index")
                for cell in (reader, next(iter(sources), None), above[0])
            )
            found.setdefault(numbers, []).append(f"`{name}`")
    return [
        (
            f"Cell {reader} uses {', '.join(names)} from Cell {source}, not from Cell {last}."
            if source is not None
            else f"Cell {reader} does not use {', '.join(names)} from Cell {last}."
        )
        for (reader, source, last), names in found.items()
    ]


def _file_name(raw: Any) -> str:
    """A workspace-relative name, never an absolute path."""

    text = str(raw or "").strip().replace("\\", "/")
    if not text:
        return ""
    if text.startswith("/") or re.match(r"^[A-Za-z]:/", text):
        return posixpath.basename(text)
    return text[:240]


def input_files(
    selected: list[Mapping[str, Any]], external: Iterable[str]
) -> list[str]:
    """Files the script reads that none of its own Cells writes."""

    written = {
        _file_name(path)
        for cell in selected
        for path in (cell.get("files_written") or [])
    }
    found: list[str] = []
    for name in list(external) + [
        _file_name(path) for cell in selected for path in (cell.get("files_read") or [])
    ]:
        if name and name not in written and name not in found:
            found.append(name)
    return found[:64]


# --------------------------------------------------------------------------
# What the model is sent
# --------------------------------------------------------------------------

_STRING = re.compile(r"(?P<q>['\"])(?P<body>[^'\"\n]{8,})(?P=q)")
#: A secret-named variable, argument or header: `api_key = "…"`,
#: `token="…"`, `{"Authorization": "…"}`. Word-bounded so `tokenizer` and
#: `author` are not taken for one.
_SECRET_NAME = re.compile(
    r"(?i)(?:^|[^a-z])(?:api[_-]?key|apikey|access[_-]?key|token|secret|"
    r"passw(?:or)?d|passwd|credentials?|bearer|authorization)(?:[^a-z]|$)"
)
_KNOWN_PREFIX = ("sk-", "sk_", "ghp_", "gho_", "xox", "AKIA", "AIza", "hf_")


def scrub_code(code: str) -> str:
    """Cell code without the values a reproduction never needs: credential-
    shaped string literals, values assigned to secret-named variables or
    passed as secret-named arguments, credentials inside URLs, and the user
    part of home-directory paths."""

    out: list[str] = []
    for line in str(code or "").splitlines():

        def replace(match: re.Match[str], line: str = line) -> str:
            body = match.group("body")
            before = line[: match.start()]
            named = bool(_SECRET_NAME.search(before.rsplit("(", 1)[-1][-48:]))
            if (
                named
                or _looks_opaque(body)
                or body.startswith(_KNOWN_PREFIX)
                or body.lower().startswith("bearer ")
            ):
                return f"{match.group('q')}<redacted>{match.group('q')}"
            if body.startswith(("http://", "https://")):
                return f"{match.group('q')}{redact_url(body)}{match.group('q')}"
            return match.group(0)

        out.append(_STRING.sub(replace, line))
    return redact_identities("\n".join(out))


_SYSTEM = """You turn the notebook cells that produced one file into a single standalone {Language} script that recreates that file from its inputs.

You are given, in execution order, the cells this file depends on (chosen from its recorded lineage and the variables those cells read), the names of the input files they read, and the name of the file to recreate. Rules:
- Reply with the script only, in one fenced code block.
- Keep the computation exactly as the cells do it. Do not invent data, parameters, steps or results that are not in the cells.
- Leave out what does not contribute to the target file (exploratory prints, other figures, repeated checks).
- Read the inputs from the listed relative paths and write the target file to its relative path.
- Imports first, then the steps in order. No notebook magics.
- The cells may call `host.*`, a helper object that exists only inside OpenAI4S. Replace such a call with a plain {Language} equivalent when there is a direct one; otherwise keep a clearly marked TODO comment saying what it did.
- Values shown as <redacted> were removed before you saw them; keep them as placeholders for the reader to fill in.
- Begin with a short comment header: what the script recreates, that it was generated from the recorded cells, and that it should be checked before use."""


def build_messages(
    language: str,
    target: str,
    inputs: list[str],
    cells: list[Mapping[str, Any]],
    truncated: bool,
    notes: Sequence[str] = (),
) -> list[dict[str, str]]:
    """The two-message prompt: rules, then the cells (code and names only)."""

    label, fence, _ext = _LANGUAGES.get(language, _LANGUAGES["python"])
    parts = [
        f"Target file: {target}",
        f"Language: {label}",
        "Input files (names only): "
        + (", ".join(inputs) if inputs else "none recorded"),
    ]
    if truncated:
        parts.append(
            f"Only the {len(cells)} cells nearest the target are included; "
            "earlier ones were left out."
        )
    if notes:
        parts.append(
            "The cells did not all run in one kernel. They share files, not "
            "variables, so a name can have another value than the last cell above "
            "gave it. Keep those values apart in the script:\n"
            + "\n".join(f"- {note}" for note in notes)
        )
    budget = MAX_TOTAL_CHARS
    for cell in cells:
        code = scrub_code(str(cell.get("code") or ""))
        if len(code) > MAX_CELL_CHARS:
            code = code[:MAX_CELL_CHARS] + "\n# … (cell truncated)"
        if len(code) > budget:
            code = code[: max(0, budget)] + "\n# … (remaining code truncated)"
        budget -= len(code)
        index = cell.get("cell_index")
        parts.append(
            f"Cell {index if index is not None else '?'}:\n```{fence}\n{code}\n```"
        )
        if budget <= 0:
            break
    return [
        {"role": "system", "content": _SYSTEM.format(Language=label)},
        {"role": "user", "content": "\n\n".join(parts)},
    ]


_FENCE = re.compile(r"```[ \t]*([A-Za-z0-9_+-]*)[ \t]*\n(.*?)```", re.S)


def extract_script(content: str) -> str:
    """The fenced script in a reply (the longest block), else the reply."""

    blocks = [m.group(2) for m in _FENCE.finditer(str(content or ""))]
    text = max(blocks, key=len) if blocks else str(content or "")
    return text.strip("\n").rstrip() + "\n" if text.strip() else ""


# --------------------------------------------------------------------------
# The record, its status and the call
# --------------------------------------------------------------------------


def _cache_key(version_id: str) -> str:
    return KEY_PREFIX + str(version_id)


def cached(store: Any, version_id: str) -> dict[str, Any] | None:
    try:
        raw = store.get_setting(_cache_key(version_id))
    except Exception:  # noqa: BLE001 - a cache miss, never a failure
        return None
    if not raw:
        return None
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        return None
    if not isinstance(value, dict) or not isinstance(value.get("code"), str):
        return None
    return value


@dataclasses.dataclass
class Plan:
    """What one version's script would be built from."""

    artifact_id: str
    version_id: str
    filename: str
    root_frame_id: str
    project_id: str
    language: str | None
    cells: list[Mapping[str, Any]]
    inputs: list[str]
    truncated: bool
    notes: list[str] = dataclasses.field(default_factory=list)
    damaged: bool = False

    @property
    def reason(self) -> str | None:
        if self.damaged:
            return "history_damaged"
        if not self.cells:
            return "no_cell"
        if self.language not in _LANGUAGES:
            return "unsupported_language"
        return None


def plan(store: Any, artifact_id: str, version_id: str | None) -> Plan:
    """Select the Cells for a version. ``KeyError`` for an unknown or foreign one."""

    artifact = store.get_artifact(artifact_id)
    if not artifact:
        raise KeyError("artifact not found")
    vid = version_id or str(artifact.get("latest_version_id") or "")
    meta = store.version_meta(vid) if vid else None
    if not meta or str(meta.get("artifact_id") or "") != artifact_id:
        raise KeyError("artifact version not found")
    root = str(artifact.get("root_frame_id") or "")
    filename = _file_name(meta.get("filename") or artifact.get("filename")) or "output"
    target_id = str(meta.get("producing_cell_id") or "")
    target = store.cell_detail(target_id) if target_id else None
    if not target or not root or str(target.get("root_frame_id") or "") != root:
        return Plan(
            artifact_id,
            vid,
            filename,
            root,
            str(artifact.get("project_id") or ""),
            None,
            [],
            [],
            False,
        )
    producers, external = lineage_cells(store, vid, root)
    before = cells_before(store, root)
    damaged = False
    try:
        selected, truncated = select_cells(
            store.list_cells(root), target_id, producers, before
        )
        notes = kernel_notes(selected, before)
    except HistoryDamaged:
        # The order of the whole session gives Cells too, but maybe the wrong ones.
        selected, truncated, notes, damaged = [], False, [], True
    return Plan(
        artifact_id,
        vid,
        filename,
        root,
        str(artifact.get("project_id") or ""),
        _language(target),
        selected,
        input_files(selected, external),
        truncated,
        notes,
        damaged,
    )


def _outdated(store: Any, p: Plan, script: Mapping[str, Any] | None) -> bool:
    """Whether a stored script can have a variable from the wrong Cell.

    Up to 1.0.4 a variable was taken from the last Cell of the whole session that
    wrote it, whatever its kernel, and the prompt had no notes. The script's own
    Cells are judged, not whether they are those of ``p``: when an input file has
    been deleted, ``p`` no longer has the Cell that wrote it, and the script is as
    right as it was. Without Cells in ``p`` there are no right ones to name.
    """

    if p.reason or script is None or script.get("prompt_version") != 1:
        return False
    cells = store.list_cells(p.root_frame_id)
    numbers = script.get("cell_indices") or []
    used = [cell for cell in cells if cell.get("cell_index") in numbers]
    if not used:
        return False
    before = cells_before(store, p.root_frame_id)
    try:
        needed, _ = select_cells(cells, _key(used[-1]), map(_key, used), before)
        return needed != used or bool(kernel_notes(used, before))
    except HistoryDamaged:
        # Nothing shows that it is right, and ``p`` has the right Cells to name.
        return True


def view(store: Any, p: Plan, *, model_ready: bool) -> dict[str, Any]:
    """The Code tab's reproduction state for one version."""

    reason = p.reason or (None if model_ready else "no_model")
    script = cached(store, p.version_id)
    with _inflight_lock:
        busy = p.version_id in _inflight
    return {
        "artifact_id": p.artifact_id,
        "version_id": p.version_id,
        "filename": p.filename,
        "language": p.language,
        "available": reason is None,
        "reason": reason,
        "in_progress": busy,
        "cells": [
            {"cell_index": c.get("cell_index"), "producing_cell_id": _key(c)}
            for c in p.cells
        ],
        "input_files": p.inputs,
        "truncated": p.truncated,
        "script": script,
        "script_outdated": _outdated(store, p, script),
    }


def _script_name(filename: str, language: str) -> str:
    stem = posixpath.splitext(posixpath.basename(filename))[0] or "output"
    stem = re.sub(r"[^A-Za-z0-9._-]+", "_", stem).strip("._") or "output"
    return f"reproduce_{stem}{_LANGUAGES[language][2]}"


def generate(
    store: Any,
    p: Plan,
    *,
    llm_cfg: Any,
    chat_call: Callable[..., Mapping[str, Any]],
    usage_sink: Callable[[Any], None] | None = None,
    quota_gate: Callable[[], None] | None = None,
    now: Callable[[], float] = time.time,
) -> dict[str, Any]:
    """One metered model call; the result cached with the version."""

    if p.damaged:
        raise ReproductionError(
            409,
            "reproduction_history_damaged",
            "the branch records of this session are damaged, so it cannot be told "
            "which Cells this version depends on",
        )
    if p.reason:
        raise ReproductionError(
            409,
            "reproduction_unavailable",
            "this version was not written by a Python or R Cell of its session",
        )
    from openai4s.llm.client import credential_missing
    from openai4s.llm.usage import charge_call

    try:
        missing = credential_missing(llm_cfg)
    except Exception:  # noqa: BLE001 - an unresolvable config: the call says why
        missing = False
    if missing:
        raise ReproductionError(409, "reproduction_no_model", "no model is configured")
    with _inflight_lock:
        if p.version_id in _inflight:
            raise ReproductionError(
                409, "reproduction_in_progress", "a script is already being generated"
            )
        _inflight.add(p.version_id)
    try:
        if quota_gate is not None:
            quota_gate()
        cfg = llm_cfg
        if dataclasses.is_dataclass(llm_cfg):
            try:
                cfg = dataclasses.replace(
                    llm_cfg,
                    timeout_s=min(
                        float(getattr(llm_cfg, "timeout_s", TIMEOUT_S)), TIMEOUT_S
                    ),
                )
                # `replace` refills an empty key from the environment; the
                # destination is unchanged, so the session's own key is right.
                cfg.api_key = getattr(llm_cfg, "api_key", "")
            except Exception:  # noqa: BLE001 - keep the session's own config
                cfg = llm_cfg
        messages = build_messages(
            str(p.language), p.filename, p.inputs, p.cells, p.truncated, p.notes
        )
        try:
            reply = chat_call(
                messages,
                cfg,
                max_tokens=MAX_TOKENS,
                temperature=0.1,
                # Streamed with the chunks dropped, so a reasoning model that
                # thinks for minutes is not timed out waiting for a header.
                on_delta=lambda *_args, **_kwargs: None,
            )
        except BaseException as error:
            charge_call(usage_sink, error)
            raise ReproductionError(
                502,
                "reproduction_model_error",
                " ".join(str(error).split())[:300] or type(error).__name__,
            ) from error
        charge_call(usage_sink, reply)
        if str(reply.get("finish_reason") or "").lower() in {"length", "max_tokens"}:
            raise ReproductionError(
                502,
                "reproduction_too_long",
                "the model ran out of room before finishing",
            )
        code = extract_script(str(reply.get("content") or ""))
        if not code.strip():
            raise ReproductionError(
                502, "reproduction_empty", "the model returned no script"
            )
        record = {
            "code": code,
            "language": p.language,
            "filename": _script_name(p.filename, str(p.language)),
            "model": str(reply.get("model") or getattr(cfg, "model", "") or ""),
            "generated_at": int(now() * 1000),
            "cell_indices": [c.get("cell_index") for c in p.cells],
            "input_files": p.inputs,
            "truncated": p.truncated,
            "generated": True,
            "prompt_version": PROMPT_VERSION,
        }
        store.set_setting(
            _cache_key(p.version_id), json.dumps(record, ensure_ascii=False)
        )
        return record
    finally:
        with _inflight_lock:
            _inflight.discard(p.version_id)


__all__ = [
    "KEY_PREFIX",
    "MAX_CELLS",
    "Plan",
    "ReproductionError",
    "build_messages",
    "cached",
    "cells_before",
    "extract_script",
    "generate",
    "input_files",
    "kernel_notes",
    "lineage_cells",
    "plan",
    "scrub_code",
    "select_cells",
    "view",
]
