"""A moved data directory leaves a session package relabelled wherever it starts a path.

EXP-1 re-roots a path recorded under the data directory the data was moved
from (on a migrated machine, the previous account's home), because the
prefix rules only know this machine's directories. `_DATA_DIR_PATH` found
such a path only when nothing but a space, quote, bracket, comma or
semicolon came before it, so the second entry of a PATH-style list
(`/usr/bin:/Users/bob/.openai4s/...`), a `file:` URL and a glued option
(`-v/Users/bob/...`) shipped the previous account's home as written, and
the "local paths left" note (`_note_local_paths_left`, same pattern) did
not count them. A path now also starts after a `:` (list separator, URL
scheme), after `file://`'s empty authority and after a one-letter option
(`-v`, `-I`, `-L`). A URL authority (`https://host/...`, `//host/...`) is
still another machine's path and is left alone, as is a relative path
(after `.`, `~`, or a word) and a label (`<data_dir>/...`).

Oracle: the text as exported equals the text with every occurrence in the
"relabel" contexts re-rooted to `<data_dir>`, and with the ones in the
"left" contexts unchanged; and the note counts exactly the occurrences the
exporter rewrites.
"""

from __future__ import annotations

import itertools
import json
from pathlib import Path
from unittest import mock

from hypothesis import given
from hypothesis import strategies as st

from openai4s.server import session_package
from openai4s.server.session_package import _DATA_DIR_SEGMENTS, SessionPackageService

_HOME = "/Users/alice"
_DATA = "/Users/alice/.openai4s"
_OLD = ("/Users/bob/.openai4s", "C:\\Users\\bob\\.openai4s", "/srv/bob/oai4s-data")

#: What may come right before a moved data directory, and is relabelled.
_RELABEL = (
    "",
    " ",
    "=",
    "PATH=/usr/bin:",
    "ab:",
    "/opt/bin:/usr/bin:",
    "file:",
    "file://",
    "-v",
    "-I",
    "-L",
    '"-I',
    "--prefix=",
    "(",
    ",",
    ";",
    '"',
    "'",
    "\n",
)
#: What comes before a path that is not this machine's: a URL authority, a
#: relative path, a home-relative path, a label.
_LEFT = (
    "https://host",
    "//host",
    "http://h:80",
    ".",
    "..",
    "~",
    "cohort-A",
    "abc",
    "<x>",
    "-",
    "x-v",
    "--v",
)
_RESTS = ("/r9/x.json", "", ":/usr/bin")


def _exporter() -> SessionPackageService:
    service = object.__new__(SessionPackageService)
    service.data_dir = Path(_DATA)
    service._workspace = lambda _root, _branch: _DATA + "/agent-workspaces/root1"  # type: ignore[method-assign]
    return service


def _patched():
    return (
        mock.patch.object(Path, "home", return_value=Path(_HOME)),
        mock.patch.object(session_package.tempfile, "gettempdir", return_value="/tmp"),
    )


def _exported(text: str) -> str:
    files = {"environment.json": json.dumps({"value": text}).encode()}
    home, temp = _patched()
    with home, temp:
        out = _exporter()._redact_local_paths(files, "root1", branches=("main",))
    return json.loads(out["environment.json"])["value"]


def _counted(text: str) -> int:
    """How many local paths the note says a byte-exact document keeps."""

    files = {"messages.json": json.dumps({"content": text}).encode()}
    home, temp = _patched()
    with home, temp:
        return _exporter()._note_local_paths_left(files)


def _old_path(old: str, segment: str, rest: str) -> tuple[str, str]:
    sep = "\\" if old.startswith("C:") else "/"
    tail = (
        sep + segment + rest.replace("/", sep)
        if rest.startswith("/")
        else (sep + segment + rest)
    )
    return old + tail, "<data_dir>" + tail


def test_repro_a_moved_data_dir_after_a_colon_or_an_option_is_relabelled():
    for value in (
        "/usr/bin:/Users/bob/.openai4s/agent-workspaces/x/bin",
        "PATH=/Users/bob/.openai4s/agent-workspaces/x/bin",
        "-v/Users/bob/.openai4s/tool-results/a.json",
        "file:/Users/bob/.openai4s/tool-results/a.json",
        "file:///Users/bob/.openai4s/tool-results/a.json",
    ):
        carried = _exported(value)
        assert "bob" not in carried, (value, carried)
        assert "<data_dir>/" in carried, (value, carried)
        assert _counted(value) == 1, value


def test_sweep_every_context_old_directory_segment_and_rest():
    """19 relabel contexts x 3 old directories x 5 segments x 3 rests (855),
    and 12 left contexts x the POSIX old directory x 5 x 3 (180)."""

    runs = 0
    for before, old, segment, rest in itertools.product(
        _RELABEL, _OLD, _DATA_DIR_SEGMENTS, _RESTS
    ):
        recorded, relabelled = _old_path(old, segment, rest)
        value = before + recorded
        assert _exported(value) == before + relabelled, value
        assert _counted(value) == 1, value
        runs += 1
    for before, segment, rest in itertools.product(_LEFT, _DATA_DIR_SEGMENTS, _RESTS):
        recorded, _relabelled = _old_path(_OLD[0], segment, rest)
        value = before + recorded
        assert _exported(value) == value, value
        assert _counted(value) == 0, value
        runs += 1
    assert runs == 19 * 3 * 5 * 3 + 12 * 5 * 3


_WORDS = st.sampled_from(("fit", "x = 1", "R 4.3", "ok", "cohort-A", "/usr/bin", ""))


@given(
    parts=st.lists(
        st.tuples(
            st.sampled_from(_RELABEL),
            st.one_of(
                st.tuples(
                    st.sampled_from(_OLD),
                    st.sampled_from(_DATA_DIR_SEGMENTS),
                    st.sampled_from(("/r9/x.json", "")),
                ),
                _WORDS,
            ),
        ),
        min_size=1,
        max_size=4,
    )
)
def test_property_every_occurrence_is_relabelled_and_counted(parts):
    recorded = relabelled = ""
    occurrences = 0
    for before, piece in parts:
        if isinstance(piece, tuple):
            raw, out = _old_path(*piece)
            occurrences += 1
        else:
            raw = out = piece
        # A separator keeps one piece's path from running into the next.
        recorded += " " + before + raw
        relabelled += " " + before + out

    assert _exported(recorded) == relabelled
    assert _counted(recorded) == occurrences
