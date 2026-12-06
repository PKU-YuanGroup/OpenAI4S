"""Property tests for Skill discovery, the sidecar gate and Skill search.

| bug class | property | fixes |
|---|---|---|
| the gate judged a kernel.py differently from the import it stands for | `test_the_sidecar_gate_answers_what_the_kernels_import_would` | 6d5f17b9f, 11a74d149, e1e4d9c7d |
| one odd entry under user-skills cost the whole catalogue | `test_an_odd_skill_entry_costs_that_skill_only` | 2a0504c19, b01965bd9 |
| search ranking followed discovery order or the caller's allowlist | `test_search_ranks_the_same_whatever_order_discovery_walked` | 602b92d4a |
"""

from __future__ import annotations

import os
import tempfile
import threading
import unittest.mock
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from openai4s.config import Config
from openai4s.skills_loader import SkillLoader
from openai4s.skills_loader import loader as loader_mod
from openai4s.store import get_store

_HEADERS = ("", "﻿", "# -*- coding: latin-1 -*-\n", "# coding: utf-8\n")
_FUNCTIONS = ("fit", "plot", "_hidden", "Model")


@st.composite
def _sidecar(draw) -> tuple[bytes, list[str]]:
    header = draw(st.sampled_from(_HEADERS))
    chosen = draw(st.lists(st.sampled_from(_FUNCTIONS), unique=True, max_size=3))
    lines: list[str] = []
    for name in chosen:
        depth = draw(st.sampled_from((1, 40, 1_500)))
        default = "+".join(["1"] * depth)
        if name == "Model":
            lines.append(
                f"class Model:\n    def __init__(self, k={default}):\n        pass\n"
            )
        else:
            lines.append(
                f'def {name}(x, label="é", k={default}):\n    """Do {name}."""\n'
            )
    exported = None
    if draw(st.booleans()) and chosen:
        exported = draw(st.lists(st.sampled_from(chosen), unique=True))
        lines.append(f"__all__ = {exported!r}\n")
    if draw(st.booleans()):
        lines.append(draw(st.sampled_from(("def broken(:\n", "x = (\n", "pass\n"))))
    source = header + "".join(lines)
    encoding = "latin-1" if "latin-1" in header else "utf-8"
    payload = source.encode(encoding)
    if draw(st.booleans()):
        payload += draw(st.sampled_from((b"# \xff\xfe\n", b"\x00", b"y = 1\n")))
    public = [
        name
        for name in chosen
        if not name.startswith("_") and (exported is None or name in exported)
    ]
    return payload, public


def _compiles(payload: bytes) -> bool:
    try:
        compile(payload, "kernel.py", "exec")
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return False
    return True


@given(sidecar=_sidecar(), limit=st.sampled_from((300, 2_000_000)))
def test_the_sidecar_gate_answers_what_the_kernels_import_would(sidecar, limit):
    """The gate passes a kernel.py exactly when the kernel would import it --
    its bytes compile, coding line and byte-order mark honoured, and it is no
    larger than the import limit -- and the helper list never stops a Skill
    loading: empty when the gate refuses, every public helper named when not.

    Generalises: 6d5f17b9f, 11a74d149, e1e4d9c7d.
    """

    payload, public = sidecar
    with (
        unittest.mock.patch.object(loader_mod, "_SIDECAR_MAX_BYTES", limit),
        tempfile.TemporaryDirectory() as tmp,
    ):
        (Path(tmp) / "kernel.py").write_bytes(payload)
        skill = loader_mod.Skill(name="s", root=Path(tmp), doc="", has_kernel=True)
        expected = len(payload) <= limit and _compiles(payload)
        gate = skill.sidecar_gate()
        assert gate["ok"] is expected, gate
        helpers = skill.helper_signatures()
        if not expected:
            assert helpers == []
        else:
            assert [line.split("(", 1)[0] for line in helpers] == public


_ODDITIES = (
    "fine",
    "fifo_document",
    "directory_document",
    "not_utf8_document",
    "fifo_sidecar",
    "directory_sidecar",
    "no_document",
    "closed_directory",
)


def _within(fn, seconds: float = 20.0):
    box: dict = {}

    def run() -> None:
        try:
            box["value"] = fn()
        except BaseException as error:  # noqa: BLE001 - re-raised below
            box["error"] = error

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join(seconds)
    assert not thread.is_alive(), "discovery did not answer"
    if "error" in box:
        raise box["error"]
    return box.get("value")


def _document(name: str) -> str:
    return f"---\nname: {name}\ndescription: probe {name}\n---\nBody of {name}.\n"


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs POSIX FIFOs")
@given(
    entries=st.lists(
        st.sampled_from(
            _ODDITIES if os.geteuid() != 0 else _ODDITIES[:-1]  # root enters anything
        ),
        min_size=1,
        max_size=5,
    )
)
def test_an_odd_skill_entry_costs_that_skill_only(entries):
    """Whatever sits under user-skills, discovery answers: every well-formed
    Skill is listed with a passing gate, and an odd one is either left out or
    listed with a gate that says it cannot be used.

    Generalises: 2a0504c19, b01965bd9.
    """

    with tempfile.TemporaryDirectory() as tmp:
        top = Path(tmp)
        bundled = top / "skills" / "good"
        bundled.mkdir(parents=True)
        (bundled / "SKILL.md").write_text(_document("good"), encoding="utf-8")
        users = top / "data" / "user-skills"
        closed: list[Path] = []
        fifos: list[Path] = []
        for number, oddity in enumerate(entries):
            name = f"u{number}"
            skill = users / name
            skill.mkdir(parents=True)
            document = skill / "SKILL.md"
            if oddity == "fifo_document":
                os.mkfifo(document)
                fifos.append(document)
            elif oddity == "directory_document":
                document.mkdir()
            elif oddity == "not_utf8_document":
                document.write_bytes(_document(name).encode() + b"\xff\xfe\n")
            elif oddity != "no_document":
                document.write_text(_document(name), encoding="utf-8")
            if oddity == "fifo_sidecar":
                os.mkfifo(skill / "kernel.py")
                fifos.append(skill / "kernel.py")
            elif oddity == "directory_sidecar":
                (skill / "kernel.py").mkdir()
            elif oddity == "fine":
                (skill / "kernel.py").write_text("def ok():\n    return 1\n", "utf-8")
            elif oddity == "closed_directory":
                skill.chmod(0)
                closed.append(skill)
        config = Config(data_dir=top / "data", skills_dir=top / "skills")
        try:
            found = _within(SkillLoader(cfg=config).discover)
            by_name = {skill.name: skill for skill in found.values()}
            assert _within(by_name["good"].sidecar_gate)["ok"] is True
            for number, oddity in enumerate(entries):
                skill = by_name.get(f"u{number}")
                if oddity == "fine":
                    assert skill is not None
                    assert _within(skill.sidecar_gate) == {"ok": True, "error": None}
                    assert _within(skill.helper_signatures) == ["ok()"]
                elif skill is not None and oddity != "no_document":
                    assert _within(skill.sidecar_gate)["ok"] is False
                    assert _within(skill.helper_signatures) == []
        finally:
            for path in closed:
                path.chmod(0o755)
            for fifo in fifos:
                try:
                    os.close(os.open(fifo, os.O_WRONLY | os.O_NONBLOCK))
                except OSError:
                    pass
            get_store(config.db_path).close()


_WORDS = ("align", "reads", "plot", "cell", "count", "dose")


@given(
    skills=st.lists(
        st.tuples(
            st.lists(st.sampled_from(_WORDS), min_size=1, max_size=3),
            st.lists(st.sampled_from(_WORDS), max_size=3),
        ),
        min_size=1,
        max_size=6,
    ),
    query=st.lists(st.sampled_from(_WORDS), min_size=1, max_size=3),
    permitted=st.sets(st.integers(0, 5)),
    limit=st.integers(1, 4),
    data=st.data(),
)
def test_search_ranks_the_same_whatever_order_discovery_walked(
    skills, query, permitted, limit, data
):
    """A search answers the same ranked list whichever order discovery walked
    the Skills in, and an allowlist only removes the Skills it does not permit
    from that ranking before the limit is applied.

    Generalises: 602b92d4a.
    """

    with tempfile.TemporaryDirectory() as tmp:
        top = Path(tmp)
        for number, (described, body) in enumerate(skills):
            folder = top / "skills" / f"s{number}"
            folder.mkdir(parents=True)
            (folder / "SKILL.md").write_text(
                f"---\nname: s{number}\ndescription: {' '.join(described)}\n---\n"
                f"{' '.join(body)}\n",
                encoding="utf-8",
            )
        config = Config(data_dir=top / "data", skills_dir=top / "skills")
        try:
            loader = SkillLoader(cfg=config)
            discovered = dict(loader.discover())
            text = " ".join(query)
            first = [hit["name"] for hit in loader.search(text, limit=limit)]
            full = [hit["name"] for hit in loader.search(text, limit=99)]
            walked = data.draw(st.permutations(list(discovered)))
            loader._skills = {key: discovered[key] for key in walked}
            assert [hit["name"] for hit in loader.search(text, limit=limit)] == first
            assert first == full[:limit]
            allowed = {f"s{number}" for number in permitted}
            narrowed = loader.search(text, limit=limit, permits=allowed.__contains__)
            assert [hit["name"] for hit in narrowed] == [
                name for name in full if name in allowed
            ][:limit]
        finally:
            get_store(config.db_path).close()
