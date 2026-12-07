"""Property tests for what the server reads from outside and keeps as data.

An upload, a CLI's output and a captured response are all text the server
did not write. Each property states how one of them must be read, the rule a
class of past fixes broke.

| Bug class | Property | Fixes |
| --- | --- | --- |
| A corrupted base64 upload was stored as other bytes, or as its own text | ``test_an_upload_stores_exactly_its_bytes_or_is_refused`` | a4b592dab |
| An Ark CLI too old for ``profile apikey`` was not recognised in the shape it printed | ``test_a_cli_that_does_not_know_a_subcommand_falls_back_and_no_other_failure_does`` | bf460fea9, d812e895e |
| One run's map keys (file names, symbols) were published as contract fields | ``test_a_responses_map_keys_never_reach_its_inferred_shape`` | 59f7bbedd, 65391cd7e |
"""

from __future__ import annotations

import base64
import hashlib
import json
import shutil
import tempfile
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from openai4s.config import Config, LLMConfig
from openai4s.server.artifacts import ArtifactManager, ArtifactOperationError
from openai4s.server.response_schema import infer, merge
from openai4s.server.volcengine_arkcli import ArkCliBridge, ArkCliError, CommandResult
from openai4s.store import get_store

# ---------------------------------------------------------------------------
# Uploads
# ---------------------------------------------------------------------------


class _Uploads:
    """One artifact manager over a scratch data dir, shared by a test's examples."""

    def __init__(self) -> None:
        self.dir = tempfile.mkdtemp(prefix="prop-inputs-")
        cfg = Config(
            data_dir=Path(self.dir),
            llm=LLMConfig(provider="deepseek", api_key="test-key"),
        )
        self.store = get_store(cfg.db_path)
        self.frame_id = self.store.new_frame(
            kind="turn", project_id="default", status="ready"
        )
        self.workspace = Path(self.dir) / "workspaces" / self.frame_id
        self.workspace.mkdir(parents=True)
        self.manager = ArtifactManager(
            data_dir=cfg.data_dir,
            store=self.store,
            workspace_for=lambda frame_id: self.workspace,
            broadcast=lambda frame_id, event: None,
            guess_content_type=lambda name: "application/octet-stream",
            checksum=lambda path: hashlib.sha256(path.read_bytes()).hexdigest(),
        )
        self.count = 0

    def close(self) -> None:
        self.store.close()
        shutil.rmtree(self.dir, ignore_errors=True)


_UPLOADS: _Uploads | None = None


@pytest.fixture
def uploads():
    global _UPLOADS
    _UPLOADS = _Uploads()
    try:
        yield
    finally:
        _UPLOADS.close()
        _UPLOADS = None


#: Characters outside the base64 alphabet and outside whitespace (which the
#: upload strips as transport formatting, Unicode spaces included):
#: punctuation a transport mangles into, the URL-safe alphabet's two, a NUL,
#: non-ASCII, a zero-width space and a lone surrogate.
_FOREIGN = (
    "!",
    "*",
    "-",
    "_",
    ".",
    "%",
    "~",
    "#",
    "\x00",
    "\u00e9",
    "\u200b",
    "\ud800",
)


@st.composite
def _payload(draw: st.DrawFn) -> tuple[bytes, str, bool]:
    """Bytes, the base64 text sent for them, and whether that text is corrupt."""

    data = draw(st.binary(max_size=96))
    encoded = base64.b64encode(data).decode("ascii")
    corrupt = bool(encoded) and draw(st.booleans())
    if corrupt:
        at = draw(st.integers(0, len(encoded) - 1))
        foreign = draw(st.sampled_from(_FOREIGN))
        # Either the character is lost and replaced, or one arrives extra.
        replace = draw(st.booleans())
        encoded = encoded[:at] + foreign + encoded[at + (1 if replace else 0) :]
    width = draw(st.sampled_from((0, 4, 76)))
    if width:
        newline = draw(st.sampled_from(("\n", "\r\n", " ", "\t")))
        encoded = newline.join(
            encoded[i : i + width] for i in range(0, len(encoded), width)
        )
    return data, encoded, corrupt


@pytest.mark.usefixtures("uploads")
@given(_payload())
@example((b"beta", "YmV0YQ==!", True))
@example((b"beta", "YmV0\nYQ==\n", False))
@example((b"\x00\x01measurement\xff", "AAFtZWFzdXJlbWVudP8", True))
def test_an_upload_stores_exactly_its_bytes_or_is_refused(
    case: tuple[bytes, str, bool],
) -> None:
    """A base64 upload stores exactly the bytes its alphabet encodes (whitespace
    being transport formatting), and one carrying anything else is refused
    with a 400 -- never decoded to other bytes, never stored as its own text.

    Generalises: a4b592dab
    """
    assert _UPLOADS is not None
    data, encoded, corrupt = case
    _UPLOADS.count += 1
    filename = f"upload-{_UPLOADS.count}.bin"
    payload = {
        "filename": filename,
        "content_base64": encoded,
        "frame_id": _UPLOADS.frame_id,
    }
    if corrupt:
        with pytest.raises(ArtifactOperationError) as refused:
            _UPLOADS.manager.upload(payload)
        assert refused.value.code == 400
        assert not (_UPLOADS.workspace / filename).exists()
        return
    stored = _UPLOADS.manager.upload(payload)
    path = Path(_UPLOADS.store.resolve_artifact_path(stored["artifact_id"]))
    assert path.read_bytes() == data


# ---------------------------------------------------------------------------
# Ark CLI output
# ---------------------------------------------------------------------------

_MASK = "sk-****abcd"


def _refusal(draw: st.DrawFn, subcommand: str) -> str:
    """How some Ark CLI version prints "I do not know ``subcommand``"."""

    quote = draw(st.sampled_from(('"', "'")))
    word = draw(st.sampled_from(("command", "subcommand")))
    unknown = draw(st.sampled_from(("unknown", "Unknown", "UNKNOWN")))
    core = (
        f"{unknown} {word} {quote}{subcommand}{quote} for {quote}arkcli profile{quote}"
    )
    shape = draw(st.sampled_from(("plain", "error", "json", "leading", "trailing")))
    if shape == "error":
        return "Error: " + core
    if shape == "json":
        # A JSON string: a double quote inside it arrives escaped.
        return json.dumps({"error": core, "code": 1})
    if shape == "leading":
        return "Usage:\n  arkcli profile [command]\n\n" + core + "\n"
    if shape == "trailing":
        return core + "\nRun 'arkcli profile --help' for usage.\n"
    return core


#: Failures that are not "this CLI does not know ``apikey``": another word
#: refused, a word that only starts like it, a flag, and plain failures.
_OTHER_FAILURES = (
    'unknown command "keys" for "arkcli profile apikey"',
    'unknown command "apikeys" for "arkcli profile"',
    "unknown flag: --profile",
    'Error: permission denied for "apikey"',
    "Error: request timed out",
    json.dumps({"error": "AccessDenied: the API key cannot be listed"}),
    "",
)
_NOISE = ("", "Flag --format has been deprecated\n", "update available: 0.9.1\n")


#: Three Ark CLIs: one that lists keys with ``profile apikey`` and no longer
#: knows ``profile keys``, an older one that knows only ``profile keys``, and
#: one whose ``profile apikey`` fails for some other reason.
_CURRENT, _OLDER, _FAILING = "current", "older", "failing"


@st.composite
def _cli(draw: st.DrawFn) -> tuple[str, str, str]:
    """Which CLI, and the stdout and stderr of its ``profile apikey`` failure."""

    version = draw(st.sampled_from((_CURRENT, _OLDER, _FAILING)))
    if version == _CURRENT:
        return version, "", ""
    message = (
        _refusal(draw, "apikey")
        if version == _OLDER
        else draw(st.sampled_from(_OTHER_FAILURES))
    )
    noise = draw(st.sampled_from(_NOISE))
    if draw(st.booleans()):
        return version, message, noise
    return version, noise, message


def _ok(payload: object) -> CommandResult:
    return CommandResult(returncode=0, stdout=json.dumps(payload), stderr="")


@given(_cli())
@example(
    (
        _OLDER,
        json.dumps({"error": 'unknown command "apikey" for "arkcli profile"'}),
        "",
    )
)
@example((_OLDER, "", "Usage:\n\nunknown command 'apikey' for 'arkcli profile'\n"))
@example((_FAILING, "", 'unknown command "apikeys" for "arkcli profile"'))
@example((_CURRENT, "", ""))
def test_a_cli_that_does_not_know_a_subcommand_falls_back_and_no_other_failure_does(
    cli: tuple[str, str, str],
) -> None:
    """A profile's keys are listed with ``profile apikey``; an Ark CLI that
    refuses it as an unknown command -- on either stream, after other lines,
    as a JSON string with its quotes escaped, in any case -- has them listed
    through ``profile keys`` instead; any other failure of ``profile apikey``
    is reported as that failure, and the fallback is never tried for it.

    Generalises: bf460fea9, d812e895e
    """
    version, stdout, stderr = cli
    calls: list[tuple[str, ...]] = []

    def runner(argv: Sequence[str], timeout_s: float, cancel: Any) -> CommandResult:
        args = tuple(argv[1:])
        calls.append(args)
        if args[:2] == ("profile", "apikey"):
            if version == _CURRENT:
                return _ok({"default_api_key": _MASK})
            return CommandResult(returncode=1, stdout=stdout, stderr=stderr)
        if args[:2] == ("profile", "keys"):
            if version == _CURRENT:
                return CommandResult(
                    returncode=1,
                    stdout="",
                    stderr='Error: unknown command "keys" for "arkcli profile"',
                )
            return _ok({"default_api_key": _MASK})
        if args[:2] == ("api", "apikey.list"):
            return _ok(
                {"items": [{"id": 7, "key": _MASK, "name": "k", "status": "active"}]}
            )
        return CommandResult(returncode=1, stdout="", stderr="unexpected")

    bridge = ArkCliBridge(
        executable="arkcli-prop-not-a-file",
        which=lambda name: "/opt/prop/arkcli",
        runner=runner,
    )
    if version == _FAILING:
        with pytest.raises(ArkCliError) as failed:
            bridge.api_key_inventory("default")
        assert failed.value.code == "arkcli_failed"
        assert not any(args[:2] == ("profile", "keys") for args in calls)
        return
    inventory = bridge.api_key_inventory("default")
    assert [item["id"] for item in inventory] == [7]
    fell_back = any(args[:2] == ("profile", "keys") for args in calls)
    assert fell_back is (version == _OLDER)


# ---------------------------------------------------------------------------
# Captured response shapes
# ---------------------------------------------------------------------------

#: Keys a map holds: file names with and without a dot or a slash, symbols,
#: words that are also field names elsewhere, and non-ASCII.
_DATA_KEYS = (
    "Makefile",
    "patient_4471",
    "results/out.csv",
    "analysis.txt",
    "fit_model",
    "status",
    "ok",
    "error",
    "naïve.csv",
    "数据",
    "x",
)
_MAP_FIELDS = ("artifact_hashes", "required_symbols")


@st.composite
def _map(draw: st.DrawFn) -> dict[str, str]:
    keys = draw(st.lists(st.sampled_from(_DATA_KEYS), min_size=1, unique=True))
    return {key: hashlib.sha256(key.encode()).hexdigest() for key in keys}


def _wrap(path: tuple[str, ...], field: str, value: dict[str, str]) -> dict:
    """A response holding ``value`` under ``field``, nested under ``path``."""

    node: dict[str, Any] = {"ok": True, field: value}
    for name in reversed(path):
        node = {"ok": True, name: node}
    return node


def _property_names(shape: Any) -> set[str]:
    names: set[str] = set()
    if isinstance(shape, dict):
        for key, value in shape.items():
            if key == "properties" and isinstance(value, dict):
                names.update(value)
                for item in value.values():
                    names |= _property_names(item)
            else:
                names |= _property_names(value)
    elif isinstance(shape, list):
        for item in shape:
            names |= _property_names(item)
    return names


@given(
    st.sampled_from(_MAP_FIELDS),
    st.lists(st.sampled_from(("snapshot", "environment", "run")), max_size=2),
    _map(),
    _map(),
)
@example("artifact_hashes", [], {"Makefile": "0" * 64}, {"patient_4471": "1" * 64})
@example("required_symbols", ["snapshot"], {"fit_model": "f"}, {"status": "s"})
@example("artifact_hashes", [], {"results/out.csv": "0"}, {"analysis.txt": "1"})
def test_a_responses_map_keys_never_reach_its_inferred_shape(
    field: str, path: list[str], first: dict[str, str], second: dict[str, str]
) -> None:
    """Two responses that differ only in which keys a map field holds infer
    the same shape, merging them changes nothing, and no key of the map is
    published as a contract field -- whether or not it looks like a path.

    Generalises: 59f7bbedd, 65391cd7e
    """
    left = infer(_wrap(tuple(path), field, first))
    right = infer(_wrap(tuple(path), field, second))
    assert left == right
    assert merge(left, right) == left
    # The wrapper's own fields are fields; a map key spelt like one is not.
    published = _property_names(left) - {"ok", field, *path}
    leaked = sorted(repr(key) for key in (set(first) | set(second)) & published)
    assert not leaked, f"map keys published as fields: {leaked}"
