"""R5-ROB-1: one odd file under ``user-skills`` costs that one Skill, never the catalogue.

``SkillLoader.discover()`` runs for every kernel bootstrap, every turn's
prompt, the Settings Skill list and every ``host.search_skills`` call. It read
each ``SKILL.md`` with ``read_text`` and hashed each ``kernel.py`` with
``read_bytes``, so a FIFO under either name blocked it forever (an ordinary
``open`` of a FIFO waits for a writer) and a ``SKILL.md`` that is not UTF-8
text, or a directory named ``SKILL.md``, raised out of it. The Web gateway
swallows that exception into an empty prompt block and an empty kernel
bootstrap; ``openai4s run`` crashed.

A file that is not a regular file is now judged on its open descriptor and
not read, and a Skill whose document cannot be read stays listed with the
reason in the same ``{ok, error}`` gate a broken sidecar reports.
"""

from __future__ import annotations

import hashlib
import os
import threading

import pytest

from openai4s.config import Config
from openai4s.kernel import Kernel
from openai4s.skills_loader import SkillLoader

pytestmark = pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs POSIX FIFOs")

GOOD_DOC = "---\nname: good\ndescription: a working recipe\n---\nUse mean().\n"
GOOD_KERNEL = b"def mean(values):\n    return sum(values) / len(values)\n"
ODD_DOC = b"---\nname: odd\ndescription: odd probe\n---\nBody.\n"
#: Generous: every surface below answers in well under a second.
WAIT_S = 30.0


def _within(fn, seconds: float = WAIT_S):
    """Run ``fn`` on a thread; a hang must fail the test, not stall it."""

    box: dict = {}

    def run() -> None:
        try:
            box["value"] = fn()
        except BaseException as error:  # noqa: BLE001 - reported below
            box["error"] = error

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join(seconds)
    assert not thread.is_alive(), f"{fn!r} did not answer in {seconds:g}s"
    if "error" in box:
        raise box["error"]
    return box.get("value")


def _release(fifo) -> None:
    """Hand a reader blocked in ``open`` an EOF, so a failure cannot wedge pytest."""

    for _ in range(8):
        try:
            os.close(os.open(fifo, os.O_WRONLY | os.O_NONBLOCK))
        except OSError:
            return


def _tree(tmp_path, odd: str):
    bundled = tmp_path / "skills" / "good"
    bundled.mkdir(parents=True)
    (bundled / "SKILL.md").write_text(GOOD_DOC, encoding="utf-8")
    (bundled / "kernel.py").write_bytes(GOOD_KERNEL)
    skill = tmp_path / "data" / "user-skills" / "odd"
    skill.mkdir(parents=True)
    fifo = None
    if odd == "fifo_document":
        fifo = skill / "SKILL.md"
        os.mkfifo(fifo)
    elif odd == "directory_document":
        (skill / "SKILL.md").mkdir()
    elif odd == "not_utf8_document":
        (skill / "SKILL.md").write_bytes(ODD_DOC.replace(b"Body", b"B\xff\xfedy"))
    elif odd == "fifo_sidecar":
        (skill / "SKILL.md").write_bytes(ODD_DOC)
        fifo = skill / "kernel.py"
        os.mkfifo(fifo)
    else:  # pragma: no cover - parametrisation typo
        raise AssertionError(odd)
    loader = SkillLoader(
        cfg=Config(data_dir=tmp_path / "data", skills_dir=tmp_path / "skills")
    )
    return loader, fifo


@pytest.mark.parametrize(
    ("odd", "reason"),
    [
        ("fifo_document", "SKILL.md is not a regular file"),
        ("directory_document", "SKILL.md is not a regular file"),
        ("not_utf8_document", "SKILL.md is not UTF-8 text"),
        ("fifo_sidecar", "kernel.py is not a regular file"),
    ],
)
def test_one_odd_file_costs_only_its_own_skill(tmp_path, odd, reason):
    loader, fifo = _tree(tmp_path, odd)
    try:
        found = _within(loader.discover)
        # The catalogue: the working Skill is untouched.
        assert found["good"].sidecar_gate() == {"ok": True, "error": None}
        assert found["good"].doc.strip() == "Use mean()."
        # The odd one is listed, not dropped, and says why it cannot be used.
        odd_skill = found["odd"]
        gate = _within(odd_skill.sidecar_gate)
        assert gate["ok"] is False
        assert reason in gate["error"]
        assert _within(odd_skill.helper_signatures) == []
        if odd == "fifo_sidecar":
            assert odd_skill.has_kernel is True
            assert odd_skill.sidecar_sha256 is None
            assert odd_skill.doc.strip() == "Body."
        else:
            assert odd_skill.doc == ""
        if odd == "fifo_document":
            # `host.skills.read` of the listed Skill is refused, not waited on.
            with pytest.raises(OSError, match="not a regular file"):
                _within(lambda: loader.read("odd"))
        # Every surface built on discovery answers.
        names = {row["name"] for row in _within(loader.catalog)}
        assert {"good", "odd"} <= names
        hits = _within(lambda: loader.search("odd probe recipe", limit=5))
        by_name = {hit["name"]: hit for hit in hits}
        assert by_name["odd"]["sidecar_gate"] == gate
        assert "- good: a working recipe" in _within(loader.system_context)
        manifest = _within(lambda: loader.bootstrap_manifest(persist=False))
        entries = {entry["directory"]: entry for entry in manifest["entries"]}
        assert entries["odd"]["sidecar"]["gate"] == gate
        assert entries["good"]["sidecar"]["gate"]["ok"] is True
        assert "def " in _within(loader.bootstrap_code)
    finally:
        if fifo is not None:
            _release(fifo)


def test_a_document_reads_as_read_text_read_it(tmp_path):
    """Same text, same digest: a Skill's version and the manifest do not move."""

    loader, _fifo = _tree(tmp_path, "not_utf8_document")
    md = tmp_path / "data" / "user-skills" / "odd" / "SKILL.md"
    md.write_bytes(b"---\r\nname: odd\r\n---\r\nOne\rtwo\r\n\xef\xbb\xbfthree\n")
    skill = _within(loader.discover)["odd"]
    text = md.read_text("utf-8")
    assert skill.document_error == ""
    assert skill.document_sha256 == hashlib.sha256(text.encode("utf-8")).hexdigest()
    assert skill.doc == SkillLoader.parse_document(text)[1]
    assert _within(lambda: loader.read("odd")) == text


def test_a_kernel_still_boots_beside_a_fifo_sidecar(tmp_path):
    """The bootstrap a kernel runs is built, runs, and imports the good sidecar."""

    loader, fifo = _tree(tmp_path, "fifo_sidecar")
    kernel = Kernel(dispatcher=None, cwd=str(tmp_path), mode="jupyter")
    try:
        boot = _within(loader.bootstrap_code)
        result = _within(lambda: kernel.execute(boot, origin="system"), 120.0)
        assert result["error"] is None, result["error"]
        used = _within(
            lambda: kernel.execute(
                "import good.kernel\nprint(good.kernel.mean([1, 3]))",
                origin="agent",
            ),
            120.0,
        )
        assert used["error"] is None, used["error"]
        assert used["stdout"].strip() == "2.0"
        # The odd sidecar is refused by the kernel's own gate, not waited on.
        refused = _within(
            lambda: kernel.execute("import odd.kernel", origin="agent"), 120.0
        )
        assert "odd.kernel" in str(refused["error"])
    finally:
        _release(fifo)
        kernel.shutdown()
