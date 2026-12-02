"""Long-term memory persistence on a Store-owned SQLite connection.

Reads are scoped by project, and the cross-project view has to be asked for by
name. It used to be the *fallback*: ``project_id`` of ``None`` meant "no WHERE
clause", so a caller that did not know its scope was handed every project's
memories. The gateway seeded system prompts with
``list_memories(project_id=st.project_id or "all")``, so any session whose
project was falsy silently injected the whole installation's remembered context
-- other people's projects included -- into the model.

Falling open is the wrong direction for a scope boundary: a missing memory is
visible and reported, a leaked one is neither. ``ALL_PROJECTS`` is therefore an
explicit token and ``None`` is refused.

Two tiers, not one flat column
------------------------------
``project_id`` also carries the reserved value ``GLOBAL_SCOPE``: a memory every
project inherits. Without it the column was flat, and the Memory pane -- which
offered no scope control -- wrote everything to the literal ``"default"``, a
project nothing on this installation creates, while injection reads the
session's real ``proj_*``. Saving a memory therefore succeeded, listed, and was
never once injected. A tier a project can inherit *and* override is what makes
"remember this everywhere" and "here, not there" expressible at all.

Override is per block, because a block is the unit a person names when they say
what a memory is *about*. A project that has said anything about ``style``
speaks for ``style`` there, and the global ``style`` entries stand down instead
of being merged into contradictory background. The counts come back from
``resolve`` so an inherited item that stopped arriving is visible, rather than
being discovered by noticing the agent forgot something.
"""

from __future__ import annotations

import json
import math
import re
import sqlite3
import uuid
from typing import Any, Callable, Iterable

from openai4s.memory_budget import (
    MAX_MEMORIES_PER_SCOPE,
    MAX_MEMORY_CHARS,
    MAX_STORED_PER_SCOPE,
    RETENTION_MS,
    search_tokens,
)

#: The explicit cross-project scope. Spelled out at the call site so that
#: reading every project's memories is always a visible decision.
ALL_PROJECTS = "all"

#: The tier every project inherits from. A reserved ``project_id`` rather than
#: a second column: the value has to travel unchanged through every existing
#: read, write and index, and a nullable scope column would have made "which
#: tier is this in" a two-field question that half the call sites get wrong.
GLOBAL_SCOPE = "global"


class MemoryLimitError(ValueError):
    """A write refused *before* it reached the table.

    Carries a stable ``code`` so the gateway can answer 400 with something a
    client may branch on, and so the kernel-side soft-fail message is the same
    sentence an HTTP client is given.
    """

    def __init__(self, message: str, *, code: str) -> None:
        super().__init__(message)
        self.code = code


def _scope(project_id: str | None) -> str:
    if not project_id:
        raise ValueError(
            "memory operations require an explicit project_id; pass "
            f"{ALL_PROJECTS!r} for the deliberate cross-project view, or "
            f"{GLOBAL_SCOPE!r} for the tier every project inherits. "
            "A missing scope used to mean 'every project', which is how "
            "one session's prompt came to carry another project's memories."
        )
    return project_id


def _block_of(row: dict) -> str:
    return str(row.get("block") or "general")


#: G-125: who wrote a memory -- the person on the Memory page, the agent
#: (`host.remember`), or the automatic capture after a turn.
MEMORY_SOURCES = ("user", "agent", "auto")

#: The source travels in the id's prefix rather than a new column: it is
#: fixed at write time, needs no migration, and a row written before sources
#: were recorded (``mem_<hex>``) honestly has none.
_SOURCE_PREFIX = {"user": "mem_u_", "agent": "mem_g_", "auto": "mem_a_"}


def source_of(memory_id: str) -> str | None:
    """The source a memory id records, or ``None`` for an older row."""

    text = str(memory_id or "")
    for source, prefix in _SOURCE_PREFIX.items():
        if text.startswith(prefix):
            return source
    return None


def _with_source(row: dict) -> dict:
    return {**row, "source": source_of(row.get("memory_id", ""))}


#: H-40: a memory's review state. ``confirmed`` is in effect: listed, searched
#: and injected. ``pending`` was proposed by automatic capture and waits for a
#: person's one-click confirmation; ``held`` is a claim about the person that
#: still needs a second, independent session before it is even proposed
#: (H-42). ``dismissed`` was turned down: kept, hidden everywhere, only so the
#: capture does not propose it again. ``forgotten`` is a memory the agent took
#: out of effect (H-45): hidden the same way, but kept so the Undo can put it
#: back. A row forgotten by an older build is ``dismissed``.
CONFIRMED = "confirmed"
PENDING = "pending"
HELD = "held"
DISMISSED = "dismissed"
FORGOTTEN = "forgotten"
MEMORY_STATUSES = (CONFIRMED, PENDING, HELD, DISMISSED, FORGOTTEN)
#: The states a person is asked about.
REVIEW_STATUSES = (PENDING, HELD)

#: How many dismissed rows one scope keeps for the capture to compare against.
#: Older ones are deleted when another is dismissed; they hold no one's words.
DISMISSED_KEEP = 100
#: How many forgotten rows one scope keeps for the Undo. Counted apart from
#: dismissals: a run of turned-down proposals used to push a forgotten memory
#: -- the person's own words -- out, and the Undo then found nothing.
FORGOTTEN_KEEP = 100

_COLUMNS = (
    "memory_id,project_id,block,content,created_at,updated_at,status,evidence,"
    "replaces"
)


def create_memory_review_schema(conn: sqlite3.Connection) -> None:
    """Migration 47: ``status`` and ``evidence`` on ``memories``.

    Additive. Every existing row becomes ``confirmed`` -- it was already in
    effect, and taking it out of prompts now would change what a person has
    been relying on -- and keeps a NULL ``evidence``.
    """
    from openai4s.storage.migrations import _is_duplicate_column

    for ddl in (
        "ALTER TABLE memories ADD COLUMN status TEXT NOT NULL DEFAULT 'confirmed'",
        "ALTER TABLE memories ADD COLUMN evidence TEXT",
    ):
        try:
            conn.execute(ddl)
        except sqlite3.OperationalError as error:
            if not _is_duplicate_column(error):
                raise
    conn.execute(
        "CREATE INDEX IF NOT EXISTS ix_memories_scope_status "
        "ON memories(project_id, status)"
    )


def create_memory_replaces_schema(conn: sqlite3.Connection) -> None:
    """Migration 51: ``replaces`` on ``memories`` (R1-MEM-12).

    The id of the confirmed memory a proposed correction would replace. NULL
    for every other row, so additive; a re-run finds the column there.
    """
    from openai4s.storage.migrations import _is_duplicate_column

    try:
        conn.execute("ALTER TABLE memories ADD COLUMN replaces TEXT")
    except sqlite3.OperationalError as error:
        if not _is_duplicate_column(error):
            raise


def _evidence_list(raw: Any) -> list[str]:
    if not raw:
        return []
    try:
        values = json.loads(raw) if isinstance(raw, (str, bytes)) else raw
    except (TypeError, ValueError):
        return []
    if not isinstance(values, list):
        return []
    return [str(value) for value in values if str(value or "").strip()]


def _row_dict(row: Any) -> dict:
    return _with_source(
        {
            "memory_id": row["memory_id"],
            "project_id": row["project_id"],
            "block": row["block"],
            "content": row["content"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "status": row["status"] or CONFIRMED,
        }
    )


def _review_dict(row: Any) -> dict:
    """A row as the review queue shows it: how many sessions proposed it."""

    return {**_row_dict(row), "sessions": len(set(_evidence_list(row["evidence"])))}


#: The most rows a memory search returns.
MAX_SEARCH_RESULTS = 20

#: Endings taken off an English word before two words are compared, longest
#: first, so "corrected" meets "correction" and "figures" meets "figure".
_SUFFIXES = (
    "ations",
    "ation",
    "ments",
    "ment",
    "ings",
    "ing",
    "ions",
    "ion",
    "ies",
    "ied",
    "es",
    "ed",
    "s",
    "e",
)


def _stem(word: str) -> str:
    if word.endswith("ss"):  # "mass", "class", "process"
        return word
    for suffix in _SUFFIXES:
        if word.endswith(suffix) and len(word) - len(suffix) >= 3:
            stem = word[: -len(suffix)]
            # "mapping" -> "map", "planned" -> "plan"; not "calling" or "seeded".
            if (
                suffix in ("ings", "ing", "ed")
                and stem[-1] == stem[-2]
                and stem[-1] not in "aeioulsz"
            ):
                stem = stem[:-1]
            return stem
    return word


#: R1-MEM-20: one spelling for forms the endings above cannot join. British
#: -ise/-isation/-yse and -our become -ize/-ization/-yze and -or, a noun in
#: -ification its verb in -ify, and a plural in -ies a plural in -ys. Each
#: needs a few letters before it, so short words keep apart ("four" / "for",
#: "scour" / "score", "advise", "flies" only meets "fly").
_SPELLINGS = (
    (
        re.compile(r"(?<=[a-z]{4})is(?=(?:e|es|ed|ing|er|ers|ation|ations)$)"),
        "iz",
    ),
    (re.compile(r"(?<=[a-z]{3})ys(?=(?:e|es|ed|ing|er|ers)$)"), "yz"),
    (re.compile(r"(?<=[a-z]{3})our(?=(?:s|ed|ing|al|ite|ites|ful|less)?$)"), "or"),
    (re.compile(r"(?<=[a-z]{3})ifications?$"), "ify"),
    (re.compile(r"(?<=[a-z]{2})ies$"), "ys"),
)


def _spelling(word: str) -> str:
    for pattern, replacement in _SPELLINGS:
        word = pattern.sub(replacement, word)
    return word


def _joined(term: str, word: str) -> bool:
    if term + "s" == word or word + "s" == term:  # "id" / "ids"
        return True
    short, long = sorted((_stem(term), _stem(word)), key=len)
    return short == long or (len(short) >= 4 and long.startswith(short))


def _same_word(term: str, word: str) -> bool:
    """``word`` is ``term`` in another form, or one starts the other.

    Only between words of letters: a value ("hg19", "0.05") and a CJK pair
    match exactly or not at all. R1-MEM-20: the forms one spelling joins
    ("normalise" / "normalization", "colour" / "color", "quantification" /
    "quantify", "copies" / "copy") are compared too, as well as -- never
    instead of -- the words as written.
    """

    if term == word:
        return True
    if not (term.isalpha() and word.isalpha()) or not (
        term.isascii() and word.isascii()
    ):
        return False
    if _joined(term, word):
        return True
    left, right = _spelling(term), _spelling(word)
    return (left, right) != (term, word) and _joined(left, right)


class MemoryRepository:
    """CRUD and category projections for the ``memories`` table."""

    def __init__(
        self,
        connection: sqlite3.Connection,
        lock: Any,
        *,
        clock_ms: Callable[[], int],
    ) -> None:
        self._connection = connection
        self._lock = lock
        self._clock_ms = clock_ms

    def add(
        self,
        *,
        content: str,
        block: str = "general",
        project_id: str = "default",
        source: str = "user",
        status: str = CONFIRMED,
        evidence: Iterable[str] | None = None,
        replaces: str | None = None,
    ) -> dict:
        """Insert one memory, or refuse before inserting anything.

        ``status`` is ``confirmed`` for what a person or the agent wrote;
        automatic capture writes ``pending`` (or ``held``) with the session it
        came from in ``evidence`` (H-40), and, for a correction, the id of the
        memory it would replace in ``replaces`` (R1-MEM-12).

        Both limits are checked ahead of the INSERT, and the count is checked
        inside the same lock that performs it. Pruning afterwards would mean
        the row briefly exists while its author is told it does not; counting
        outside the lock would let two concurrent writers both read
        ``limit - 1`` and both proceed.
        """
        scope = _scope(project_id)
        if scope == ALL_PROJECTS:
            raise MemoryLimitError(
                f"{ALL_PROJECTS!r} is a read-only view; write to "
                f"{GLOBAL_SCOPE!r} or to one project",
                code="memory_scope_invalid",
            )
        text = str(content or "").strip()
        if not text:
            raise MemoryLimitError("memory content is empty", code="memory_empty")
        if len(text) > MAX_MEMORY_CHARS:
            # Refused, not clipped -- the same reason injection skips an
            # over-long item rather than truncating it: half a protocol is a
            # different protocol, and nothing downstream can tell it was cut.
            raise MemoryLimitError(
                f"a memory may be at most {MAX_MEMORY_CHARS} characters "
                f"(this one is {len(text)}); keep the document as a file and "
                "remember where it is",
                code="memory_too_long",
            )
        if source not in _SOURCE_PREFIX:
            raise MemoryLimitError(
                f"unknown memory source {source!r}", code="memory_source_invalid"
            )
        if status not in (CONFIRMED, PENDING, HELD):
            raise MemoryLimitError(
                f"a new memory cannot start as {status!r}",
                code="memory_status_invalid",
            )
        replaces = str(replaces or "").strip() or None
        if replaces is not None and status == CONFIRMED:
            raise MemoryLimitError(
                "only a proposal can replace a memory",
                code="memory_status_invalid",
            )
        sessions = list(dict.fromkeys(str(s) for s in (evidence or ()) if s))
        now = self._clock_ms()
        memory_id = f"{_SOURCE_PREFIX[source]}{uuid.uuid4().hex[:12]}"
        cutoff = now - RETENTION_MS
        with self._lock:
            # A dismissed row is kept only for the capture to compare with; it
            # holds no slot. A proposal holds one only against other proposals.
            stored, live = self._occupied(scope, status, cutoff)
            # Live rows, not every row. Expiry withholds a memory from injection
            # and deliberately never deletes it, so a scope whose two hundred
            # entries are all older than the retention window occupied its
            # entire quota with rows that are never used -- every new write
            # refused with "delete one first", about memories the pane already
            # marks as omitted. Withholding has to release the slot too, or the
            # two halves of retention disagree.
            if live >= MAX_MEMORIES_PER_SCOPE:
                raise MemoryLimitError(
                    f"scope {scope!r} already holds {live} live memories "
                    f"(limit {MAX_MEMORIES_PER_SCOPE}); delete one first",
                    code="memory_scope_full",
                )
            # And a ceiling on what is *stored*, because the rule above alone
            # would let an expired scope grow without bound. Its own code, and
            # its own remedy: these rows can be deleted without losing anything
            # that is still being injected.
            if stored >= MAX_STORED_PER_SCOPE:
                raise MemoryLimitError(
                    f"scope {scope!r} stores {stored} memories, "
                    f"{stored - live} of them expired (ceiling "
                    f"{MAX_STORED_PER_SCOPE}); delete the expired ones first",
                    code="memory_scope_full_expired",
                )
            self._connection.execute(
                "INSERT INTO memories(memory_id,project_id,block,content,created_at,"
                "status,evidence,replaces) VALUES(?,?,?,?,?,?,?,?)",
                (
                    memory_id,
                    scope,
                    block,
                    text,
                    now,
                    status,
                    json.dumps(sessions) if sessions else None,
                    replaces,
                ),
            )
            self._connection.commit()
        return {
            "memory_id": memory_id,
            "project_id": scope,
            "block": block,
            "content": text,
            "created_at": now,
            "updated_at": None,
            "status": status,
            "source": source,
            **({"replaces": replaces} if replaces else {}),
        }

    def _occupied(self, scope: str, status: str, cutoff: int) -> tuple[int, int]:
        """The rows a write of ``status`` competes with: (stored, live).

        A memory in effect competes only with memories in effect. Proposals
        (``pending`` / ``held``) nobody asked for used to take the same slots,
        so a run of turns could fill a scope with them and every
        ``host.remember`` and Memory-page save was then refused. A proposal
        competes with everything not dismissed, so proposals stay bounded and
        never take room from what a person or the agent keeps on purpose.
        Called inside the lock that writes.
        """
        wanted = (CONFIRMED,) if status == CONFIRMED else (CONFIRMED, PENDING, HELD)
        marks = ",".join("?" for _ in wanted)
        counts = self._connection.execute(
            "SELECT COUNT(*) total, "
            "  SUM(CASE WHEN COALESCE(updated_at, created_at) >= ? "
            "      THEN 1 ELSE 0 END) live "
            f"FROM memories WHERE project_id=? AND status IN ({marks})",
            (cutoff, scope, *wanted),
        ).fetchone()
        return int(counts["total"] or 0), int(counts["live"] or 0)

    def _refuse_full(self, scope: str, status: str, cutoff: int) -> None:
        """``add``'s two limits for a row of ``status`` entering ``scope``."""
        stored, live = self._occupied(scope, status, cutoff)
        if live >= MAX_MEMORIES_PER_SCOPE:
            raise MemoryLimitError(
                f"scope {scope!r} already holds {live} live memories "
                f"(limit {MAX_MEMORIES_PER_SCOPE}); delete one first",
                code="memory_scope_full",
            )
        if stored >= MAX_STORED_PER_SCOPE:
            raise MemoryLimitError(
                f"scope {scope!r} stores {stored} memories (ceiling "
                f"{MAX_STORED_PER_SCOPE}); delete the expired ones first",
                code="memory_scope_full_expired",
            )

    def list(
        self,
        project_id: str | None = None,
        block: str | None = None,
    ) -> list[dict]:
        """The memories in effect for a scope -- what a prompt would carry."""
        return self.resolve(project_id, block)["memories"]

    def resolve(
        self,
        project_id: str | None = None,
        block: str | None = None,
    ) -> dict:
        """Effective memories for a scope, and what inheritance did to get there.

        ``inherited``/``overridden`` exist so the Memory pane can say *why* a
        global memory is absent from a project's context. Returning only the
        merged list would make an override indistinguishable from a memory that
        was never saved, which is the class of silence this feature already had
        one of.
        """
        scope = _scope(project_id)
        if scope == ALL_PROJECTS:
            return {
                "memories": self._rows(None, block),
                "inherited": 0,
                "overridden": 0,
            }
        if scope == GLOBAL_SCOPE:
            return {
                "memories": self._rows([GLOBAL_SCOPE], block),
                "inherited": 0,
                "overridden": 0,
            }
        rows = self._rows([scope, GLOBAL_SCOPE], block)
        own = [row for row in rows if row["project_id"] != GLOBAL_SCOPE]
        shared = [row for row in rows if row["project_id"] == GLOBAL_SCOPE]
        owned_blocks = {_block_of(row) for row in own}
        inherited = [row for row in shared if _block_of(row) not in owned_blocks]
        # Project first, then what it inherits. Order is priority here:
        # `memory_budget.select` truncates from the end, so a project's own
        # memories survive a full context and the global background is what
        # gets dropped -- the choice the user would make.
        return {
            "memories": own + inherited,
            "inherited": len(inherited),
            "overridden": len(shared) - len(inherited),
        }

    def update(
        self,
        memory_id: str,
        *,
        content: str | None = None,
        block: str | None = None,
        project_id: str | None = None,
    ) -> dict | None:
        """Correct one memory in a named scope; ``None`` when no row matched.

        A memory could be written and deleted but never corrected. Fixing a typo
        in standing context therefore meant delete-and-rewrite, which loses the
        row's place in the newest-first order both the pane and the injection
        use, and which is two round trips through a scope that may be at its cap
        -- so the second one can fail and leave the user with neither version.

        Scoped exactly like `delete`, and for the same reason: anything holding
        an id could otherwise rewrite a memory belonging to a project it is not
        in. The same length and emptiness refusals as `add`, checked before the
        UPDATE, because a correction that silently clipped its own text would be
        a worse instruction than the one it replaced.

        `updated_at` moves; `created_at` does not. Retention asks when a memory
        was last *touched*, and an edit is a touch -- without this, correcting a
        stale instruction left it expiring on the original clock.
        """
        scope = _scope(project_id)
        if scope == ALL_PROJECTS:
            raise MemoryLimitError(
                f"{ALL_PROJECTS!r} is a read-only view; name the project that "
                "owns this memory",
                code="memory_scope_invalid",
            )
        text: str | None = None
        if content is not None:
            text = str(content).strip()
            if not text:
                raise MemoryLimitError("memory content is empty", code="memory_empty")
            if len(text) > MAX_MEMORY_CHARS:
                raise MemoryLimitError(
                    f"a memory may be at most {MAX_MEMORY_CHARS} characters "
                    f"(this one is {len(text)}); keep the document as a file "
                    "and remember where it is",
                    code="memory_too_long",
                )
        new_block = str(block).strip() if block is not None else None
        if new_block == "":
            raise MemoryLimitError("memory block is empty", code="memory_empty")
        if text is None and new_block is None:
            raise MemoryLimitError(
                "nothing to update: send content, block, or both",
                code="memory_no_change",
            )
        now = self._clock_ms()
        assignments = ["updated_at=?"]
        params: list[Any] = [now]
        if text is not None:
            assignments.append("content=?")
            params.append(text)
        if new_block is not None:
            assignments.append("block=?")
            params.append(new_block)
        params.extend([memory_id, scope])
        with self._lock:
            cursor = self._connection.execute(
                f"UPDATE memories SET {', '.join(assignments)} "
                "WHERE memory_id=? AND project_id=?",
                params,
            )
            if not cursor.rowcount:
                self._connection.rollback()
                return None
            self._connection.commit()
            row = self._connection.execute(
                f"SELECT {_COLUMNS} FROM memories WHERE memory_id=?",
                (memory_id,),
            ).fetchone()
        if row is None:  # pragma: no cover - deleted between UPDATE and SELECT
            return None
        return _row_dict(row)

    def delete(self, memory_id: str, project_id: str | None = None) -> bool:
        """Delete one memory *from a named scope*; True when a row went.

        The scope is required and does not default. An id-only delete crosses
        every boundary this module exists to draw: anything holding an id -- a
        stale tab, a copied link, a future agent capability -- could remove a
        memory belonging to a project it is not in, and the answer came back as
        an indistinguishable ``{"ok": true}``.
        """
        scope = _scope(project_id)
        with self._lock:
            if scope == ALL_PROJECTS:
                cursor = self._connection.execute(
                    "DELETE FROM memories WHERE memory_id=?",
                    (memory_id,),
                )
            else:
                cursor = self._connection.execute(
                    "DELETE FROM memories WHERE memory_id=? AND project_id=?",
                    (memory_id, scope),
                )
            self._connection.commit()
            return bool(cursor.rowcount)

    def blocks(self, project_id: str | None = None) -> list[dict]:
        """Category counts over the *effective* memories for a scope.

        Counted from `resolve` rather than by a GROUP BY on the column, so the
        chips a project shows describe the memories it actually has -- its own
        plus what it inherits -- instead of a set that still counts globals its
        own blocks have overridden.
        """
        counts: dict[str, int] = {}
        for row in self.resolve(project_id)["memories"]:
            key = _block_of(row)
            counts[key] = counts.get(key, 0) + 1
        return [
            {"block": key, "count": count}
            for key, count in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
        ]

    def _select(
        self,
        scopes: list[str] | None,
        block: str | None,
        statuses: Iterable[str],
    ) -> list[Any]:
        wanted = list(statuses)
        sql = f"SELECT {_COLUMNS} FROM memories WHERE status IN ({','.join('?' for _ in wanted)})"
        params: list[Any] = list(wanted)
        if scopes is not None:
            placeholders = ",".join("?" for _ in scopes)
            sql += f" AND project_id IN ({placeholders})"
            params.extend(scopes)
        if block:
            sql += " AND block=?"
            params.append(block)
        # By the last touch, not by creation: an edited memory is current
        # standing context, and `memory_budget.select` truncates from the end.
        sql += " ORDER BY COALESCE(updated_at, created_at) DESC"
        with self._lock:
            return self._connection.execute(sql, params).fetchall()

    def _rows(self, scopes: list[str] | None, block: str | None) -> list[dict]:
        # H-40: only what is in effect. A pending capture is listed by
        # `review`, and is never injected, searched or exported until a
        # person confirms it.
        return [_row_dict(row) for row in self._select(scopes, block, (CONFIRMED,))]

    @staticmethod
    def _scopes_for(scope: str) -> list[str] | None:
        if scope == ALL_PROJECTS:
            return None
        if scope == GLOBAL_SCOPE:
            return [GLOBAL_SCOPE]
        return [scope, GLOBAL_SCOPE]

    def review(
        self, project_id: str | None, *, root_frame_id: str | None = None
    ) -> dict:
        """H-40: what automatic capture proposed and nobody has decided yet.

        ``pending`` waits for a one-click confirmation; ``held`` is a claim
        about the person still waiting for a second session (H-42). A project
        scope includes the global tier, as reads do. ``root_frame_id`` keeps
        only what that session proposed or corroborated.
        """
        scope = _scope(project_id)
        rows = self._select(self._scopes_for(scope), None, REVIEW_STATUSES)
        if root_frame_id:
            rows = [
                row for row in rows if root_frame_id in _evidence_list(row["evidence"])
            ]
        queue: dict[str, list[dict]] = {PENDING: [], HELD: []}
        for row in rows:
            item = _review_dict(row)
            replaced = self.replaced_memory(row["replaces"], row["project_id"])
            if replaced is not None:
                item["replaces"] = replaced
            queue[str(row["status"])].append(item)
        return queue

    def replaced_memory(self, memory_id: str | None, scope: str) -> dict | None:
        """R1-MEM-12: ``{"memory_id", "content"}`` of the memory a proposal in
        ``scope`` would replace, while it is still in effect there; else
        ``None`` (Keep then simply adds the proposal)."""

        if not memory_id:
            return None
        with self._lock:
            row = self._connection.execute(
                "SELECT memory_id,content FROM memories WHERE memory_id=? "
                "AND project_id=? AND status=?",
                (memory_id, scope, CONFIRMED),
            ).fetchone()
        if row is None:
            return None
        return {"memory_id": row["memory_id"], "content": row["content"]}

    def candidates(self, scopes: list[str]) -> list[dict]:
        """Every row in ``scopes`` the capture must not repeat, in any state.

        Each carries ``evidence`` (the sessions behind it) so a merge can add
        to it, and a proposed correction ``replaces`` (R1-MEM-12). Dismissed
        rows are included: proposing them again is the repetition a dismissal
        is meant to stop.
        """
        rows = self._select(list(scopes), None, MEMORY_STATUSES)
        return [
            {
                **_row_dict(row),
                "evidence": _evidence_list(row["evidence"]),
                **({"replaces": row["replaces"]} if row["replaces"] else {}),
            }
            for row in rows
        ]

    def set_status(self, memory_id: str, project_id: str | None, status: str) -> dict:
        """Confirm or dismiss one proposed memory in a named scope.

        Only ``pending`` and ``held`` rows move; anything else is refused with
        a code, so a stale card cannot resurrect a dismissed row or rewrite a
        confirmed one. Confirming touches ``updated_at``: retention counts from
        the moment a person said yes.

        R1-MEM-12: confirming a proposed correction takes the memory it
        ``replaces`` out of effect as :meth:`forget` does (``forgotten``,
        restorable), in the same transaction, and the answer names it under
        ``replaced``. One in, one out, so no limit is checked. A replaced
        memory no longer in effect leaves the confirmation a plain one.
        """
        scope = _scope(project_id)
        if scope == ALL_PROJECTS:
            raise MemoryLimitError(
                f"{ALL_PROJECTS!r} is a read-only view; name the project that "
                "owns this memory",
                code="memory_scope_invalid",
            )
        if status not in (CONFIRMED, DISMISSED):
            raise MemoryLimitError(
                f"a proposed memory can be confirmed or dismissed, not {status!r}",
                code="memory_status_invalid",
            )
        now = self._clock_ms()
        with self._lock:
            row = self._connection.execute(
                f"SELECT {_COLUMNS} FROM memories WHERE memory_id=? AND project_id=?",
                (memory_id, scope),
            ).fetchone()
            if row is None:
                raise MemoryLimitError(
                    f"no memory {memory_id!r} in scope {scope!r}",
                    code="memory_not_found",
                )
            if row["status"] not in REVIEW_STATUSES:
                raise MemoryLimitError(
                    f"memory {memory_id!r} is {row['status']}, not awaiting review",
                    code="memory_not_pending",
                )
            replaced = None
            if status == CONFIRMED and row["replaces"]:
                # Only in the proposal's own scope: a person deciding there
                # may not take a memory out of effect anywhere else.
                replaced = self._connection.execute(
                    "SELECT memory_id,project_id,content FROM memories "
                    "WHERE memory_id=? AND project_id=? AND status=?",
                    (row["replaces"], scope, CONFIRMED),
                ).fetchone()
            if status == CONFIRMED and replaced is None:
                # Kept, it competes with the memories in effect (`_occupied`).
                self._refuse_full(scope, CONFIRMED, now - RETENTION_MS)
            self._connection.execute(
                "UPDATE memories SET status=?, updated_at=? WHERE memory_id=?",
                (status, now, memory_id),
            )
            if replaced is not None:
                self._connection.execute(
                    "UPDATE memories SET status=?, updated_at=? WHERE memory_id=?",
                    (FORGOTTEN, now, replaced["memory_id"]),
                )
                self._prune(scope, FORGOTTEN, FORGOTTEN_KEEP)
            if status == DISMISSED:
                self._prune(scope, DISMISSED, DISMISSED_KEEP)
            self._connection.commit()
            fresh = self._connection.execute(
                f"SELECT {_COLUMNS} FROM memories WHERE memory_id=?", (memory_id,)
            ).fetchone()
        if fresh is None:
            return {}
        if replaced is None:
            return _row_dict(fresh)
        return {
            **_row_dict(fresh),
            "replaced": {
                "memory_id": replaced["memory_id"],
                "content": replaced["content"],
            },
        }

    def forget(self, memory_id: str, project_id: str | None) -> dict:
        """H-45: take a confirmed memory out of effect, undoably.

        The agent's ``memory_forget``. The row becomes ``forgotten``: hidden
        from lists, search and prompts, not proposed again by capture, and
        brought back by :meth:`restore` (the conversation line's undo). A
        person's Settings delete stays a real DELETE. Only a ``confirmed``
        row is forgotten; the prior row is returned for the change record.
        """
        scope = self._writable_scope(project_id)
        now = self._clock_ms()
        with self._lock:
            row = self._connection.execute(
                f"SELECT {_COLUMNS} FROM memories WHERE memory_id=? AND project_id=?",
                (memory_id, scope),
            ).fetchone()
            if row is None:
                raise MemoryLimitError(
                    f"no memory {memory_id!r} in scope {scope!r}",
                    code="memory_not_found",
                )
            if row["status"] != CONFIRMED:
                raise MemoryLimitError(
                    f"memory {memory_id!r} is {row['status']}, not in effect",
                    code="memory_not_confirmed",
                )
            self._connection.execute(
                "UPDATE memories SET status=?, updated_at=? WHERE memory_id=?",
                (FORGOTTEN, now, memory_id),
            )
            self._prune(scope, FORGOTTEN, FORGOTTEN_KEEP)
            self._connection.commit()
        return _row_dict(row)

    def restore(self, memory_id: str, project_id: str | None) -> dict:
        """H-45: undo :meth:`forget` -- a forgotten row is confirmed again.

        Refused when the row is not forgotten (``memory_not_forgotten``) or
        the scope already holds its live limit (``memory_scope_full``). A
        ``dismissed`` row is accepted too: an older build forgot into it.
        """
        scope = self._writable_scope(project_id)
        now = self._clock_ms()
        cutoff = now - RETENTION_MS
        with self._lock:
            row = self._connection.execute(
                f"SELECT {_COLUMNS} FROM memories WHERE memory_id=? AND project_id=?",
                (memory_id, scope),
            ).fetchone()
            if row is None:
                raise MemoryLimitError(
                    f"no memory {memory_id!r} in scope {scope!r}",
                    code="memory_not_found",
                )
            if row["status"] not in (FORGOTTEN, DISMISSED):
                raise MemoryLimitError(
                    f"memory {memory_id!r} is {row['status']}, not forgotten",
                    code="memory_not_forgotten",
                )
            _stored, live = self._occupied(scope, CONFIRMED, cutoff)
            if live >= MAX_MEMORIES_PER_SCOPE:
                raise MemoryLimitError(
                    f"scope {scope!r} already holds {live} live memories "
                    f"(limit {MAX_MEMORIES_PER_SCOPE}); delete one first",
                    code="memory_scope_full",
                )
            self._connection.execute(
                "UPDATE memories SET status=?, updated_at=? WHERE memory_id=?",
                (CONFIRMED, now, memory_id),
            )
            self._connection.commit()
            fresh = self._connection.execute(
                f"SELECT {_COLUMNS} FROM memories WHERE memory_id=?", (memory_id,)
            ).fetchone()
        return _row_dict(fresh)

    def move(
        self,
        memory_id: str,
        project_id: str | None,
        *,
        to_project_id: str | None = None,
        block: str | None = None,
    ) -> dict:
        """H-47: file one memory under another scope, another category, or both.

        One UPDATE, so a memory is never in two places and never in none.
        The row keeps its id, text, status and evidence; ``updated_at``
        moves, as an edit does. A dismissed or forgotten row is not found --
        it is hidden everywhere else too. The target scope's limits are those
        of :meth:`add`, checked inside the lock that writes.
        """
        scope = self._writable_scope(project_id)
        target = scope if to_project_id is None else self._writable_scope(to_project_id)
        new_block = str(block).strip() if block is not None else None
        if new_block == "":
            raise MemoryLimitError("memory block is empty", code="memory_empty")
        now = self._clock_ms()
        cutoff = now - RETENTION_MS
        with self._lock:
            row = self._connection.execute(
                f"SELECT {_COLUMNS} FROM memories WHERE memory_id=? AND project_id=?",
                (memory_id, scope),
            ).fetchone()
            if row is None or row["status"] in (DISMISSED, FORGOTTEN):
                raise MemoryLimitError(
                    f"no memory {memory_id!r} in scope {scope!r}",
                    code="memory_not_found",
                )
            if target == scope and new_block in (None, row["block"]):
                raise MemoryLimitError(
                    "nothing to move: name another project_id, block, or both",
                    code="memory_no_change",
                )
            if target != scope:
                self._refuse_full(target, str(row["status"]), cutoff)
            self._connection.execute(
                "UPDATE memories SET project_id=?, block=?, updated_at=? "
                "WHERE memory_id=?",
                (target, new_block or row["block"], now, memory_id),
            )
            self._connection.commit()
            fresh = self._connection.execute(
                f"SELECT {_COLUMNS} FROM memories WHERE memory_id=?", (memory_id,)
            ).fetchone()
        return _row_dict(fresh)

    def _writable_scope(self, project_id: str | None) -> str:
        scope = _scope(project_id)
        if scope == ALL_PROJECTS:
            raise MemoryLimitError(
                f"{ALL_PROJECTS!r} is a read-only view; name the project that "
                "owns this memory",
                code="memory_scope_invalid",
            )
        return scope

    def _prune(self, scope: str, status: str, keep: int) -> None:
        """Keep the newest ``keep`` rows of ``status`` in a scope."""
        self._connection.execute(
            "DELETE FROM memories WHERE project_id=? AND status=? AND "
            "memory_id NOT IN (SELECT memory_id FROM memories WHERE "
            "project_id=? AND status=? ORDER BY "
            "COALESCE(updated_at, created_at) DESC LIMIT ?)",
            (scope, status, scope, status, keep),
        )

    def revise_proposal(
        self,
        memory_id: str,
        *,
        content: str | None = None,
        evidence: Iterable[str] | None = None,
        status: str | None = None,
    ) -> dict | None:
        """Change a still-proposed memory: its wording, sessions or state.

        Only ``pending`` and ``held`` rows: automatic capture never rewrites
        what a person confirmed or dismissed. ``None`` when nothing matched.
        """
        assignments: list[str] = []
        params: list[Any] = []
        if content is not None:
            text = str(content).strip()
            if not text or len(text) > MAX_MEMORY_CHARS:
                return None
            assignments.append("content=?")
            params.append(text)
        if evidence is not None:
            sessions = list(dict.fromkeys(str(s) for s in evidence if s))
            assignments.append("evidence=?")
            params.append(json.dumps(sessions) if sessions else None)
        if status is not None:
            if status not in REVIEW_STATUSES:
                return None
            assignments.append("status=?")
            params.append(status)
        if not assignments:
            return None
        assignments.append("updated_at=?")
        params.append(self._clock_ms())
        params.extend([memory_id, *REVIEW_STATUSES])
        with self._lock:
            cursor = self._connection.execute(
                f"UPDATE memories SET {', '.join(assignments)} "
                "WHERE memory_id=? AND status IN (?,?)",
                params,
            )
            if not cursor.rowcount:
                self._connection.rollback()
                return None
            self._connection.commit()
            row = self._connection.execute(
                f"SELECT {_COLUMNS} FROM memories WHERE memory_id=?", (memory_id,)
            ).fetchone()
        return _review_dict(row) if row is not None else None

    def search(
        self,
        project_id: str | None,
        query: str,
        *,
        limit: int = MAX_SEARCH_RESULTS,
        live_only: bool = False,
    ) -> list[dict]:
        """The effective memories of a scope that match ``query``, best first.

        G-125 / G-126: the Memory page's search and the agent's
        ``memory_search`` read the same thing -- what a prompt in that scope
        would carry -- capped at ``MAX_SEARCH_RESULTS``. R1-MEM-13: a memory
        matching any word of the query is a candidate (requiring every word
        missed "reference genome build" for want of "build"), ranked by the
        words it matches, each weighted by how few memories have it. A word
        matches its other forms ("figures" / "figure", "corrected" /
        "correction") and a longer word it starts (four letters or more);
        Chinese is compared by character pairs, having no spaces. An empty
        query, one of stopwords only, or one no memory matches finds nothing.
        ``live_only`` leaves out what retention withholds from the prompt
        (the agent's search); the Memory page still finds it.
        """
        terms = sorted(search_tokens(query))
        if not terms:
            return []
        cap = max(1, min(int(limit or MAX_SEARCH_RESULTS), MAX_SEARCH_RESULTS))
        cutoff = self._clock_ms() - RETENTION_MS
        rows: list[tuple[dict, frozenset[str]]] = []
        for row in self.resolve(project_id)["memories"]:
            stamp = row.get("updated_at") or row.get("created_at")
            # No usable timestamp is not expired, as in `memory_budget.select`.
            if live_only and stamp and int(stamp) < cutoff:
                continue
            text = f"{row.get('content') or ''} {row.get('block') or ''}"
            rows.append((row, search_tokens(text, stored=True)))
        matched: list[list[str]] = [[] for _row in rows]
        weight: dict[str, float] = {}
        for term in terms:
            having = [
                index
                for index, (_row, words) in enumerate(rows)
                if term in words or any(_same_word(term, word) for word in words)
            ]
            if having:
                weight[term] = math.log(1 + len(rows) / len(having))
            for index in having:
                matched[index].append(term)
        scored = [
            (-sum(weight[term] for term in found), index, rows[index][0])
            for index, found in enumerate(matched)
            if found
        ]
        scored.sort(key=lambda item: (item[0], item[1]))
        return [row for _score, _index, row in scored[:cap]]

    def clear(self, project_id: str | None) -> int:
        """Delete every memory in a scope; the number deleted.

        G-125: a real ``DELETE``, not a hide. ``ALL_PROJECTS`` clears every
        scope, which is what the Memory page's "Clear all" over the
        all-projects view asks for after its confirmation step.
        """
        scope = _scope(project_id)
        with self._lock:
            if scope == ALL_PROJECTS:
                cursor = self._connection.execute("DELETE FROM memories")
            else:
                cursor = self._connection.execute(
                    "DELETE FROM memories WHERE project_id=?", (scope,)
                )
            self._connection.commit()
            return int(cursor.rowcount or 0)


__all__ = [
    "ALL_PROJECTS",
    "GLOBAL_SCOPE",
    "MAX_SEARCH_RESULTS",
    "MEMORY_SOURCES",
    "MemoryLimitError",
    "MemoryRepository",
    "source_of",
]
