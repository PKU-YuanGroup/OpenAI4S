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
Windows editors write) or with a coding line (``# -*- coding: gbk -*-``)
imports, in the kernel too; the gate called the first broken and raised on
the second.

Now the gate compiles the bytes: what imports passes, and a source that does
not compile is reported as ``{"ok": False, "error": ...}``. The helper list
is read the same way.

R3-CMP-8: the cases hold on every interpreter CI runs (3.10, 3.12, 3.13 and
3.14), which they did not. Bytes that are not UTF-8 inside a comment import
up to Python 3.13 and are a syntax error from 3.14, so those cases compare
the gate with what this interpreter's ``compile`` says rather than with one
fixed answer. And the helper list compiles a source before it parses it: on
3.10 ``ast.parse`` has no depth limit, and the long expression below took the
interpreter down there instead of raising.

The gate compiles with the daemon's interpreter. A kernel running another
Python version can differ at exactly these edges.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from openai4s.config import Config
from openai4s.skills_loader.loader import Skill, SkillLoader

MEAN = "def mean(values):\n    return sum(values) / len(values)\n"
COMMENTED = "# 计算均值\n" + MEAN
NAMED = 'NAME = "均值"\n' + MEAN

#: Sources no supported interpreter imports, and a word of why.
BROKEN = {
    "gbk text with no coding line": (NAMED.encode("gbk"), "utf-8"),
    "latin-1 text with no coding line": (
        b'NAME = "caf\xe9"\n' + MEAN.encode(),
        "utf-8",
    ),
    "utf-16": (MEAN.encode("utf-16"), "null bytes"),
    "an expression too deep to compile": (
        ("x = " + "+".join(["1"] * 200000) + "\n").encode(),
        "RecursionError",
    ),
    # Parses, and does not compile: the helper list follows the gate.
    "a statement only the compiler refuses": (
        MEAN.encode() + b"return 1\n",
        "outside function",
    ),
}

#: Sources every supported interpreter imports.
IMPORTABLE = {
    "utf-8 byte-order mark": b"\xef\xbb\xbf" + NAMED.encode("utf-8"),
    "gbk with a coding line": b"# -*- coding: gbk -*-\n" + NAMED.encode("gbk"),
}

#: Sources whose answer depends on the interpreter: imported up to Python
#: 3.13, a syntax error ("Non-UTF-8 code ... but no encoding declared") on 3.14.
BY_INTERPRETER = {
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
    assert isinstance(gate["error"], str)
    # 3.14 words the first two "Non-UTF-8 code ...", earlier ones "'utf-8' codec".
    assert named_in_error.lower() in gate["error"].lower()
    assert skill.helper_signatures() == []


@pytest.mark.parametrize("what", sorted(IMPORTABLE))
def test_a_source_import_accepts_passes_the_gate(tmp_path, what):
    payload = IMPORTABLE[what]
    assert _imports(payload)

    skill = _skill(tmp_path, payload)

    assert skill.sidecar_gate() == {"ok": True, "error": None}
    assert skill.helper_signatures() == ["mean(values)"]


@pytest.mark.parametrize("what", sorted(BY_INTERPRETER))
def test_the_gate_answers_as_this_interpreter_imports(tmp_path, what):
    payload = BY_INTERPRETER[what]
    imports = _imports(payload)

    skill = _skill(tmp_path, payload)
    gate = skill.sidecar_gate()

    assert gate["ok"] is imports
    assert (gate["error"] is None) is imports
    assert skill.helper_signatures() == (["mean(values)"] if imports else [])


def test_one_broken_user_sidecar_does_not_stop_a_kernel_bootstrap(tmp_path):
    data_dir = tmp_path / "data"
    skills_dir = tmp_path / "skills"
    skills_dir.mkdir()
    for name, sidecar in (
        ("my-stats", BROKEN["gbk text with no coding line"][0]),
        ("my-notes", IMPORTABLE["gbk with a coding line"]),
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
    assert "utf-8" in gates["my-stats"]["error"].lower()

    assert isinstance(loader.bootstrap_code(), str)
    assert {hit["name"] for hit in loader.search("mean of a list")} == set(gates)
