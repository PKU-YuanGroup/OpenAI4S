"""R9-LOG-1: a call whose arguments hold half a character is still recorded.

A string from JSON may hold a lone surrogate: ``"\\ud83d"`` is half of an
emoji, which a model cut off mid-character sends, and ``json.loads`` hands
it on as one code point. Python keeps it, and SQLite takes no such text.

``HostDispatcher.__call__`` writes the ``host_call_log`` row in its
``finally``. The row's preview of the arguments is JSON written with
``ensure_ascii=False``, so the surrogate reached the INSERT as it was and
the write raised ``UnicodeEncodeError`` out of that ``finally``: the call's
own answer was replaced by the error, and the call left no audit row,
whatever it had done. R5-ROB-4 was the same place with a value too deep to
encode.

A ``write_file`` with such a character in a key the tool does not read
wrote its file, raised, and is in no row.

The preview now carries a lone surrogate as the escape JSON has for it, so
the text is one SQLite stores and it still reads back as the arguments.

Found while testing R9-CARD-2 with a URL no codec writes.
"""

from __future__ import annotations

import json

from openai4s.config import Config
from openai4s.host_dispatch import HostDispatcher
from openai4s.store import get_store

HALF_AN_EMOJI = chr(0xD83D)
PROTEIN = chr(0x86CB) + chr(0x767D) + chr(0x8D28)


def _rows(store) -> list[dict]:
    rows = store._conn.execute(
        "SELECT method, args_preview, result_preview, result_digest, ok "
        "FROM host_call_log"
    ).fetchall()
    return [dict(row) for row in rows]


def test_the_writer_takes_an_argument_with_half_a_character(tmp_path):
    store = get_store(Config(data_dir=tmp_path).db_path)
    args = [{"query": "kinase " + HALF_AN_EMOJI}]

    store.log_host_call(
        method="web_search",
        args=args,
        ok=True,
        frame_id="frame-half",
        result={"results": []},
    )

    [row] = _rows(store)
    assert row["method"] == "web_search"
    assert row["args_preview"] == '[{"query": "kinase \\ud83d"}]'
    # What was kept reads back as what was sent.
    assert json.loads(row["args_preview"]) == args
    assert row["ok"] == 1


def test_the_preview_is_as_long_as_it_was_allowed_to_be(tmp_path):
    store = get_store(Config(data_dir=tmp_path).db_path)

    store.log_host_call(
        method="web_search",
        args=[{"query": HALF_AN_EMOJI * 400}],
        ok=True,
        frame_id="frame-half",
        result={"results": []},
    )

    [row] = _rows(store)
    assert len(row["args_preview"]) == 500
    assert row["args_preview"].startswith('[{"query": "\\ud83d\\ud83d')


def test_other_text_is_kept_as_it_was_written(tmp_path):
    """A character that is whole is not turned into an escape."""

    store = get_store(Config(data_dir=tmp_path).db_path)
    emoji = chr(0x1F600)

    store.log_host_call(
        method="web_search",
        args=[{"query": f"{PROTEIN} {emoji} back\\slash"}],
        ok=True,
        frame_id="frame-whole",
        result={"results": []},
    )

    [row] = _rows(store)
    assert row["args_preview"] == f'[{{"query": "{PROTEIN} {emoji} back\\\\slash"}}]'


def test_the_writer_takes_a_result_with_half_a_character(tmp_path):
    """It did already: the result is kept as a shape and a digest."""

    store = get_store(Config(data_dir=tmp_path).db_path)

    store.log_host_call(
        method="web_search",
        args=[{"query": "kinase"}],
        ok=True,
        frame_id="frame-half",
        result={HALF_AN_EMOJI: [HALF_AN_EMOJI]},
    )

    [row] = _rows(store)
    assert json.loads(row["result_preview"])["size"] == 1
    assert row["result_digest"]


def test_a_call_with_half_a_character_answers_and_is_recorded(tmp_path):
    steps: list[dict] = []
    dispatcher = HostDispatcher(Config(data_dir=tmp_path), frame_id="frame-half")
    dispatcher.on_step = steps.append
    spec = {"server": "absent", "name": "p " + HALF_AN_EMOJI, "arguments": {}}

    try:
        answer: object = dispatcher("mcp_prompt_get", [spec])
    except UnicodeEncodeError:
        raise
    except Exception as exc:  # noqa: BLE001 - the call's own refusal
        answer = exc

    # The answer is the call's own, not the audit writer's.
    assert "surrogates not allowed" not in str(answer), answer
    [row] = _rows(dispatcher.store)
    assert row["method"] == "mcp_prompt_get"
    assert json.loads(row["args_preview"]) == [spec]
    starts = [s["step_id"] for s in steps if s.get("phase") != "end"]
    ends = [s["step_id"] for s in steps if s.get("phase") == "end"]
    assert starts, "the call projected no step card; nothing to check"
    assert ends == starts


def test_a_call_that_took_effect_is_on_record(tmp_path):
    """The file was written before the row was: a write no row told of."""

    frame = "frame-half-write"
    dispatcher = HostDispatcher(Config(data_dir=tmp_path), frame_id=frame)
    dispatcher.store.set_permission_rule(
        scope="conversation",
        scope_id=frame,
        tool="write_file",
        pattern="*",
        decision="allow",
    )
    spec = {"path": "note.txt", "content": "kept", "comment": HALF_AN_EMOJI}

    answer = dispatcher("write_file", [spec])

    assert answer == {"path": "note.txt", "bytes": 4}
    [written] = list(tmp_path.rglob("note.txt"))
    assert written.read_text() == "kept"
    [row] = _rows(dispatcher.store)
    assert (row["method"], row["ok"]) == ("write_file", 1)
    assert json.loads(row["args_preview"]) == [spec]
