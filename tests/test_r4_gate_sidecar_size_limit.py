"""R4-GATE-3: the sidecar gate answers a sidecar too large to import as the kernel does.

R3-CMP-7's gate "answers one question, whether the kernel can import this
file, by doing what the kernel does". The kernel's tracked sidecar loader
refuses a source larger than 2,000,000 bytes before it compiles it
("Skill sidecar exceeds 2MB capture limit"); the gate read and compiled the
whole file and said ``ok``, and the helper list advertised its functions.
The version store refuses such a file, but one placed in ``user-skills`` by
hand reaches the gate, which runs for every Skill at each kernel bootstrap
and for each search hit: a 50 MB ``kernel.py`` cost the daemon 50 s and 4 GB
of memory every time, to give an answer the kernel then contradicted.

Both sides are measured here on the same two files, one byte apart, in a
real kernel.
"""

from __future__ import annotations

from openai4s.config import Config
from openai4s.kernel import Kernel
from openai4s.skills_loader import SkillLoader

MEAN = b"def mean(values):\n    return sum(values) / len(values)\n"
LIMIT = 2_000_000


def _sized(total: int) -> bytes:
    """``MEAN`` padded with one comment line to exactly ``total`` bytes."""

    padding = total - len(MEAN) - 2
    payload = MEAN + b"#" + b"x" * padding + b"\n"
    assert len(payload) == total
    return payload


def test_the_gate_and_the_kernel_agree_at_the_size_limit(tmp_path):
    skills = tmp_path / "skills"
    skills.mkdir()
    sizes = {"at_limit": LIMIT, "over_limit": LIMIT + 1}
    for name, size in sizes.items():
        root = skills / name
        root.mkdir()
        (root / "SKILL.md").write_text(
            f"---\nname: {name}\ndescription: sized sidecar\n---\nUse mean().\n",
            encoding="utf-8",
        )
        (root / "kernel.py").write_bytes(_sized(size))
    loader = SkillLoader(cfg=Config(data_dir=tmp_path / "data", skills_dir=skills))
    found = loader.discover()

    at, over = found["at_limit"], found["over_limit"]
    assert at.sidecar_gate() == {"ok": True, "error": None}
    assert at.helper_signatures() == ["mean(values)"]
    gate = over.sidecar_gate()
    assert gate["ok"] is False
    assert "2,000,000 bytes" in gate["error"]
    assert over.helper_signatures() == []

    kernel = Kernel(dispatcher=None, cwd=str(tmp_path), mode="jupyter")
    try:
        boot = kernel.execute(loader.bootstrap_code(), origin="system")
        assert boot["error"] is None, boot["error"]
        imported = kernel.execute(
            "import at_limit.kernel\nprint(at_limit.kernel.mean([1, 3]))",
            origin="agent",
        )
        assert imported["error"] is None, imported["error"]
        assert imported["stdout"].strip() == "2.0"
        refused = kernel.execute("import over_limit.kernel", origin="agent")
        assert "exceeds 2MB" in str(refused["error"])
    finally:
        kernel.shutdown()
