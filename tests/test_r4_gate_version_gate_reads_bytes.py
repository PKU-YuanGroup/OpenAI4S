"""R4-GATE-1: the Skill version store's sidecar gate compiles the file's bytes.

R3-CMP-7 made ``Skill.sidecar_gate`` compile a ``kernel.py`` the way the
kernel's sidecar loader does, from its bytes, and left the version store's
own gate (``SkillVersionService._manifest``) as it was: it decoded the file
as UTF-8 and compiled the text. That is not what ``import`` reads:

* a UTF-8 byte-order mark (what some Windows editors write) stayed in the
  text as U+FEFF, "invalid non-printable character", so Publish and a GitHub
  import refused a sidecar the kernel imports and the loader's gate passes;
* a coding line is ignored in a ``str``, so a sidecar whose coding line the
  kernel refuses (an unknown codec, ``utf-16``) passed, was published, and
  failed at its first import;
* a source too deep to compile raised RecursionError out of the install
  instead of being recorded as a gate that failed.

Each case is checked against what ``exec(compile(bytes))`` does, which is
what the kernel's tracked sidecar loader runs.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from openai4s.config import Config
from openai4s.skills_loader.loader import Skill
from openai4s.skills_loader.versions import SkillVersionService

MEAN = b"def mean(values):\n    return sum(values) / len(values)\n"
BOM = b"\xef\xbb\xbf" + 'NAME = "均值"\n'.encode("utf-8") + MEAN

#: Valid UTF-8 that the kernel cannot import, and a word of why.
REFUSED_BY_ITS_CODING_LINE = {
    "an unknown codec": (b"# -*- coding: no-such-codec -*-\n" + MEAN, "encoding"),
    "utf-16": (b"# -*- coding: utf-16 -*-\n" + MEAN, ""),
}

DEEP = ("x = " + "+".join(["1"] * 200_000) + "\n").encode() + MEAN


def _imports(payload: bytes) -> bool:
    """What the kernel's sidecar loader does with the same bytes."""

    namespace: dict = {}
    try:
        exec(compile(payload, "kernel.py", "exec"), namespace)  # noqa: S102
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return False
    return namespace["mean"]([1, 3]) == 2


def _service(tmp_path: Path) -> SkillVersionService:
    skills = tmp_path / "skills"
    skills.mkdir(exist_ok=True)
    return SkillVersionService(Config(data_dir=tmp_path / "data", skills_dir=skills))


def _package(name: str, sidecar: bytes) -> dict[str, bytes]:
    return {
        "SKILL.md": f"---\nname: {name}\n---\nUse mean().\n".encode(),
        "kernel.py": sidecar,
    }


def _loader_gate(tmp_path: Path, sidecar: bytes) -> dict:
    root = tmp_path / "loader-view"
    root.mkdir()
    (root / "kernel.py").write_bytes(sidecar)
    return Skill(name="view", root=root, doc="", has_kernel=True).sidecar_gate()


def test_a_sidecar_with_a_byte_order_mark_is_published(tmp_path):
    assert _imports(BOM)
    assert _loader_gate(tmp_path, BOM) == {"ok": True, "error": None}
    service = _service(tmp_path)
    # Written to the personal Skill directory, then published: Publish reads
    # the package from disk and requires the gate.
    root = service.scope_root() / "bom-stats"
    root.mkdir(parents=True)
    for relative, content in _package("bom-stats", BOM).items():
        (root / relative).write_bytes(content)

    published = service.publish("bom-stats")

    assert published["ok"] is True
    assert published["manifest"]["sidecar"]["gate"] == {"ok": True, "error": None}
    assert (root / "kernel.py").read_bytes() == BOM


@pytest.mark.parametrize("what", sorted(REFUSED_BY_ITS_CODING_LINE))
def test_a_coding_line_the_kernel_refuses_is_refused(tmp_path, what):
    payload, named = REFUSED_BY_ITS_CODING_LINE[what]
    payload.decode("utf-8")  # valid UTF-8: only the coding line is wrong
    assert not _imports(payload)
    assert _loader_gate(tmp_path, payload)["ok"] is False
    service = _service(tmp_path)

    with pytest.raises(ValueError, match="kernel.py failed compile gate") as refused:
        service.install("cookie-stats", _package("cookie-stats", payload))
    assert named in str(refused.value)

    # Saved without the gate required (a Web or Host edit), it is recorded
    # as failing, as the loader reports it.
    saved = service.install(
        "cookie-stats",
        _package("cookie-stats", payload),
        require_sidecar_gate=False,
    )
    assert saved["manifest"]["sidecar"]["gate"]["ok"] is False


def test_a_source_too_deep_to_compile_is_a_gate_that_failed(tmp_path):
    assert not _imports(DEEP)
    service = _service(tmp_path)

    saved = service.install(
        "deep-stats", _package("deep-stats", DEEP), require_sidecar_gate=False
    )
    gate = saved["manifest"]["sidecar"]["gate"]
    assert gate["ok"] is False and gate["error"].startswith("RecursionError")

    with pytest.raises(ValueError, match="kernel.py failed compile gate"):
        service.upgrade("deep-stats", _package("deep-stats", DEEP))


def test_a_sidecar_that_is_not_utf8_is_still_refused(tmp_path):
    # Unchanged: a package's kernel.py is UTF-8 text, coding line or not.
    gbk = b"# -*- coding: gbk -*-\n" + 'NAME = "均值"\n'.encode("gbk") + MEAN
    with pytest.raises(ValueError, match="kernel.py must be valid UTF-8"):
        _service(tmp_path).install(
            "gbk-stats", _package("gbk-stats", gbk), require_sidecar_gate=False
        )
