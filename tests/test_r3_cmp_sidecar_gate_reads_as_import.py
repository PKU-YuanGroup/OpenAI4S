"""R3-CMP-7: the sidecar gate reads a kernel.py the way the kernel imports it.

``Skill.sidecar_gate`` is the check that reports a broken sidecar before the
agent imports it. It read the file as UTF-8 text and compiled the string,
while the kernel's sidecar loader compiles the file's bytes, as ``import``
does. Two things followed.

It raised instead of reporting. A kernel.py holding bytes that are not UTF-8
(saved as GBK or Latin-1 by an editor, or as UTF-16) raised
``UnicodeDecodeError``, and one with a very long expression raised
``RecursionError``. The gate runs for every Skill, enabled or not, when a
kernel's bootstrap is built, and for every hit of a Skill search, so one such
file in ``user-skills`` stopped the bootstrap of every session's kernel and
failed the searches that ranked it, with an error that did not name the file.

It disagreed with ``import``. A file with a UTF-8 byte-order mark (what some
Windows editors write), with a coding line (``# -*- coding: gbk -*-``), or
with such bytes only in a comment imports, in the kernel too; the gate called
the first broken and raised on the others.

Now the gate compiles the bytes: what imports passes, and a source that does
not compile is reported as ``{"ok": False, "error": ...}``. The helper list
is read the same way.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from openai4s.config import Config
from openai4s.skills_loader.loader import Skill, SkillLoader

MEAN = "def mean(values):\n    return sum(values) / len(values)\n"
COMMENTED = "# 计算均值\n" + MEAN
NAMED = 'NAME = "均值"\n' + MEAN

#: Sources ``import`` refuses, and why.
BROKEN = {
    "gbk text with no coding line": (NAMED.encode("gbk"), "utf-8"),
    "latin-1 text with no coding line": (
        b'NAME = "caf\xe9"\n' + MEAN.encode(),
        "utf-8",
    ),
    "utf-16": (MEAN.encode("utf-16"), ""),
    "an expression too deep to compile": (
        ("x = " + "+".join(["1"] * 200000) + "\n").encode(),
        "RecursionError",
    ),
}

#: Sources ``import`` accepts.
IMPORTABLE = {
    "utf-8 byte-order mark": b"\xef\xbb\xbf" + NAMED.encode("utf-8"),
    "gbk with a coding line": b"# -*- coding: gbk -*-\n" + NAMED.encode("gbk"),
    "gbk in a comment only": COMMENTED.encode("gbk"),
    "latin-1 in a comment only": b"# caf\xe9\n" + MEAN.encode(),
}


def _skill(tmp_path: Path, sidecar: bytes) -> Skill:
    root = tmp_path / "demo-skill"
    root.mkdir()
    (root / "SKILL.md").write_text("---\nname: demo-skill\n---\nUse mean().\n")
    (root / "kernel.py").write_bytes(sidecar)
    return Skill(name="demo-skill", root=root, doc="Use mean().", has_kernel=True)


def _imports(payload: bytes) -> bool:
    """What the kernel's sidecar loader does with the same bytes."""

    namespace: dict = {}
    try:
        exec(compile(payload, "kernel.py", "exec"), namespace)  # noqa: S102
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return False
    return namespace["mean"]([1, 3]) == 2


@pytest.mark.parametrize("what", sorted(BROKEN))
def test_a_source_that_does_not_compile_is_reported_not_raised(tmp_path, what):
    payload, named_in_error = BROKEN[what]
    assert not _imports(payload)

    skill = _skill(tmp_path, payload)
    gate = skill.sidecar_gate()

    assert gate["ok"] is False
    assert isinstance(gate["error"], str) and named_in_error in gate["error"]
    assert skill.helper_signatures() == []


@pytest.mark.parametrize("what", sorted(IMPORTABLE))
def test_a_source_import_accepts_passes_the_gate(tmp_path, what):
    payload = IMPORTABLE[what]
    assert _imports(payload)

    skill = _skill(tmp_path, payload)

    assert skill.sidecar_gate() == {"ok": True, "error": None}
    assert skill.helper_signatures() == ["mean(values)"]


def test_one_broken_user_sidecar_does_not_stop_a_kernel_bootstrap(tmp_path):
    data_dir = tmp_path / "data"
    skills_dir = tmp_path / "skills"
    skills_dir.mkdir()
    for name, sidecar in (
        ("my-stats", BROKEN["gbk text with no coding line"][0]),
        ("my-notes", IMPORTABLE["gbk in a comment only"]),
        ("my-means", MEAN.encode()),
    ):
        root = data_dir / "user-skills" / name
        root.mkdir(parents=True)
        (root / "SKILL.md").write_text(
            f"---\nname: {name}\ndescription: the mean of a list\n---\nUse mean().\n",
            encoding="utf-8",
        )
        (root / "kernel.py").write_bytes(sidecar)
    loader = SkillLoader(cfg=Config(data_dir=data_dir, skills_dir=skills_dir))
    loader.discover()

    manifest = loader.bootstrap_manifest(persist=False)
    gates = {
        entry["name"]: entry["sidecar"]["gate"]
        for entry in manifest["entries"]
        if entry["name"].startswith("my-")
    }
    # The broken one is named as broken; the others are untouched by it.
    assert gates["my-means"] == gates["my-notes"] == {"ok": True, "error": None}
    assert gates["my-stats"]["ok"] is False
    assert "utf-8" in gates["my-stats"]["error"]

    assert isinstance(loader.bootstrap_code(), str)
    assert {hit["name"] for hit in loader.search("mean of a list")} == set(gates)
