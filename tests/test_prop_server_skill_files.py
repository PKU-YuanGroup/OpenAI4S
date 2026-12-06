"""Property tests for what a Customize save writes, and what discovery reads back.

A Skill is a folder of the author's under the data directory. Each property
states one rule a class of past fixes broke: what a save keeps, where it may
write, and which folders count as a Skill at all.

| Bug class | Property | Fixes |
| --- | --- | --- |
| Saving a Skill deleted the author's other frontmatter | ``test_a_save_keeps_every_frontmatter_line_the_form_does_not_own`` | 5934f95e5 |
| A save followed a link out of the user Skills folder | ``test_a_save_writes_nothing_outside_the_user_skills_folder`` | 599c30ba3 |
| A save's hidden staging copy took the Skill's place in the catalogue | ``test_a_hidden_folder_beside_a_skill_never_claims_its_name`` | 716eb8ca4 |
"""

from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from openai4s.config import Config, LLMConfig
from openai4s.server import licensing_routes
from openai4s.server.skills import SkillCustomizationService
from openai4s.skills_loader import SkillLoader
from openai4s.skills_loader.loader import _parse_frontmatter


class _Data:
    """A scratch data dir with an empty bundled catalogue."""

    def __init__(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="prop-skills-")).resolve()
        (self.root / "bundled").mkdir()
        self.config = Config(
            data_dir=self.root / "data",
            skills_dir=self.root / "bundled",
            llm=LLMConfig(provider="deepseek", api_key="test-key"),
        )
        self.config.ensure_dirs()
        self.user = self.root / "data" / "user-skills"
        self.user.mkdir(parents=True, exist_ok=True)
        # A sibling whose name starts like the user Skills folder's.
        self.outside = self.root / "data" / "user-skills-elsewhere"
        self.outside.mkdir()
        self.count = 0

    def close(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def files_outside(self) -> dict[str, bytes]:
        found: dict[str, bytes] = {}
        for directory, _dirs, names in os.walk(self.outside):
            for name in names:
                path = Path(directory, name)
                if path.is_file() and not path.is_symlink():
                    found[str(path.relative_to(self.outside))] = path.read_bytes()
        return found


# ---------------------------------------------------------------------------
# Frontmatter
# ---------------------------------------------------------------------------

#: Lines an author writes that the form does not own: load-bearing fields,
#: a nested block, comments, quoting, non-ASCII, and a value that looks like
#: an owned key.
_EXTRA = (
    "requirements: [gpu, cuda]",
    "license: CC-BY-4.0",
    "category: structural-biology",
    "metadata:\n  third_party:\n    - name: RELION\n      license: GPL-2.0",
    "# kept by hand: do not remove",
    "allowed-tools: [Read, Grep]",
    "keywords: [数据, naïve, Ωmega]",
    "fold_cue: 'when: \"description: x\"'",
    "version: 1.2",
    "x-note: |\n  name: not a field\n  second line",
)
_OWNED = ("name", "description", "origin")


@st.composite
def _document(draw: st.DrawFn) -> tuple[str, list[str]]:
    """A SKILL.md, and the extra frontmatter items it carries in order."""

    extra = draw(st.lists(st.sampled_from(_EXTRA), unique=True, max_size=6))
    owned = draw(st.permutations(_OWNED))
    values = {
        "name": "plate-reader",
        "description": draw(st.sampled_from(("Read plates", '"Quoted: desc"', "数据"))),
        "origin": "user",
    }
    items: list[str] = [*extra]
    for key in owned:
        at = draw(st.integers(0, len(items)))
        items.insert(at, f"{key}: {values[key]}")
    text = "---\n" + "\n".join(items) + "\n---\n\nOld body.\n"
    return text, extra


_DATA: _Data | None = None


@pytest.fixture
def shared_data():
    """One data dir for a test's examples; each example saves its own Skill."""

    global _DATA
    _DATA = _Data()
    try:
        yield
    finally:
        _DATA.close()
        _DATA = None


@pytest.mark.usefixtures("shared_data")
@given(
    _document(),
    st.sampled_from(("Read plates (v2)", "数据读取", "a: colon")),
    st.sampled_from(("New body.", "", "Line one\n\n## Two")),
)
@example(
    (
        "---\nname: plate-reader\ndescription: Read plates\norigin: user\n"
        "requirements: [gpu, cuda]\nmetadata:\n  third_party:\n    - name: RELION\n"
        "      license: GPL-2.0\n---\n\nOld body.\n",
        [
            "requirements: [gpu, cuda]",
            "metadata:\n  third_party:\n    - name: RELION\n      license: GPL-2.0",
        ],
    ),
    "Read plates (v2)",
    "New body.",
)
def test_a_save_keeps_every_frontmatter_line_the_form_does_not_own(
    document: tuple[str, list[str]], description: str, body: str
) -> None:
    """Saving a Skill from the Customize form changes its description and
    body and keeps every frontmatter line the form does not own -- nested
    blocks, comments and odd quoting included -- byte for byte and in order.

    Generalises: 5934f95e5
    """
    assert _DATA is not None
    text, extra = document
    _DATA.count += 1
    name = f"plate-reader-{_DATA.count}"
    folder = _DATA.user / name
    folder.mkdir()
    (folder / "SKILL.md").write_text(
        text.replace("name: plate-reader", f"name: {name}"), encoding="utf-8"
    )
    service = SkillCustomizationService(SkillLoader(cfg=_DATA.config))
    saved = service.create_or_update(name, description, body, existing=True)
    assert saved.get("ok") is True, saved
    written = next(_DATA.user.rglob(f"{name}/SKILL.md")).read_text("utf-8")
    head = written.split("\n---\n", 1)[0]
    at = 0
    for item in extra:
        found = head.find(item, at)
        assert found >= 0, f"{item!r} is gone or moved: {head!r}"
        at = found + len(item)
    meta, after_body = _parse_frontmatter(written)
    assert meta.get("description") == " ".join(description.split())
    assert after_body.strip() == body.strip()


# ---------------------------------------------------------------------------
# Where a save writes
# ---------------------------------------------------------------------------

_PLANTS = ("none", "skill_folder", "skill_document", "skill_document_dangling")
_NAMES = ("plate-reader", "Plate Reader", "../plate-reader", "plate/../reader")


@given(
    st.sampled_from(("save", "save_existing", "delete")),
    st.sampled_from(_PLANTS),
    st.sampled_from(_NAMES),
)
@example("save", "skill_folder", "plate-reader")
@example("save_existing", "skill_document", "plate-reader")
@example("delete", "skill_folder", "plate-reader")
def test_a_save_writes_nothing_outside_the_user_skills_folder(
    operation: str, plant: str, name: str
) -> None:
    """A Customize save or delete touches only what is inside the user
    Skills folder: where a link has been left in place of a Skill's folder
    or of its SKILL.md -- leading to a sibling folder whose name merely
    starts like the user Skills folder's -- every file the link leads to is
    as it was, and a save is refused.

    Generalises: 599c30ba3
    """
    data = _Data()
    try:
        service = SkillCustomizationService(SkillLoader(cfg=data.config))
        slug = service.slug(name)
        victim = data.outside / "SKILL.md"
        victim.write_text(
            f"---\nname: {slug}\ndescription: elsewhere\n---\n\nNot yours.\n",
            "utf-8",
        )
        (data.outside / "data.csv").write_text("a,b\n1,2\n", "utf-8")
        target = data.user / slug
        if plant == "skill_folder":
            target.symlink_to(data.outside, target_is_directory=True)
        elif plant == "skill_document":
            target.mkdir()
            (target / "SKILL.md").symlink_to(victim)
        elif plant == "skill_document_dangling":
            target.mkdir()
            (target / "SKILL.md").symlink_to(data.outside / "made-by-a-save.md")
        before = data.files_outside()
        if operation == "delete":
            result = service.delete(slug)
        else:
            result = service.create_or_update(
                name,
                "A description",
                "A body.",
                existing=operation == "save_existing",
            )
        after = data.files_outside()
        assert after == before, sorted(set(before) ^ set(after))
        if plant != "none" and operation != "delete":
            # A save cannot keep its promise through the link: refused. (A
            # delete may remove the Skill's own folder, link and all.)
            assert result.get("ok") is not True, result
    finally:
        data.close()


# ---------------------------------------------------------------------------
# Discovery
# ---------------------------------------------------------------------------

_HIDDEN = (".{n}.stage-1a2b", ".{n}.backup-3c4d", ".{n}.delete-5e6f", ".{n}", ".hidden")


@given(
    st.lists(st.sampled_from(_HIDDEN), min_size=1, max_size=4, unique=True),
    st.sampled_from(("plate-reader", "a", "zz-last")),
)
@example([".{n}.stage-1a2b"], "plate-reader")
def test_a_hidden_folder_beside_a_skill_never_claims_its_name(
    hidden: list[str], name: str
) -> None:
    """A folder whose name starts with a dot -- the copies a save and a
    delete stage beside a Skill -- is not a Skill: discovery finds the Skill
    in its own folder, once, and the licensing page lists that folder alone.

    Generalises: 716eb8ca4
    """
    data = _Data()
    try:
        own = data.user / name
        own.mkdir()
        (own / "SKILL.md").write_text(
            f"---\nname: {name}\ndescription: The real one\n---\n\nBody.\n", "utf-8"
        )
        for pattern in hidden:
            copy = data.user / pattern.format(n=name)
            copy.mkdir()
            (copy / "SKILL.md").write_text(
                f"---\nname: {name}\ndescription: A staged copy\n---\n\nOld.\n",
                "utf-8",
            )
        skills = SkillLoader(cfg=data.config).discover()
        assert name in skills
        assert skills[name].root.resolve() == own.resolve()
        assert skills[name].description == "The real one"
        roots = licensing_routes._skill_roots(data.config)
        listed = [root for root in roots if root.parent.resolve() == data.user]
        assert [root.name for root in listed] == [name], listed
    finally:
        data.close()
