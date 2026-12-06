"""Property tests for the Skill licence gate, one per fixed bug class.

Each property states a rule a past fix established and searches it over
generated inputs; the fixes it generalises are named in its docstring. The
Skills are real directories under a real data directory and Store; the
doors are the ones the daemon serves: ``SkillService.load`` and ``.read``,
the kernel bootstrap's import gate, and the rows ``GET /licensing`` lists.

| bug class | property | fixes |
|-----------|----------|-------|
| one door of a Skill refuses it for its licence and another hands it out, or the page names a Skill the gate does not ask about | `test_every_door_of_a_skill_answers_its_licence_the_same_way` | 103377c38, 96d7a9c5d, 124a6c2fa, 3b4cf1729, 80d7285f3 |
"""

from __future__ import annotations

import ast
import re
import shutil
from pathlib import Path

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from openai4s import licensing
from openai4s.config import Config, LLMConfig
from openai4s.host.skills import SkillService
from openai4s.server import licensing_routes
from openai4s.skills_loader.versions import project_skills_root
from openai4s.store import get_store

#: The values of ``commercial_use`` that restrict commercial use, any case.
_RESTRICTING = ("restricted", "no", "non-commercial")

#: How a frontmatter line can carry ``commercial_use``: each is one the
#: loader reads as that value (a comment after it, quotes, another case of
#: the key, a space before the colon, a block scalar).
_FORMS = {
    "plain": "commercial_use: {v}\n",
    "comment": "commercial_use: {v}  # see the model card\n",
    "quoted_comment": 'commercial_use: "{v}" # quoted\n',
    "space_in_quotes": "commercial_use: ' {v} '\n",
    "key_case": "Commercial_Use: {v}\n",
    "space_before_colon": "commercial_use : {v}\n",
    "folded": "commercial_use: >\n  {v}\n",
    "literal": "commercial_use: |\n  {v}\n",
    "folded_strip": "commercial_use: >-\n  {v}\n",
}
#: Fences the loader opens and closes a block with.
_OPENINGS = ("---\n", "--- # metadata\n", "----\n", "---\u2028")
_CLOSINGS = ("---\n", "--- # end\n", "----\n", "---x\n")

_REFUSED_DICT = re.compile(r"^_o4s_licence_refused_skills = (\{.*\})$", re.M)


@pytest.fixture(scope="module")
def daemon(tmp_path_factory):
    base = tmp_path_factory.mktemp("licence")
    (base / "skills").mkdir()
    config = Config(
        data_dir=base / "data",
        skills_dir=base / "skills",
        llm=LLMConfig(provider="deepseek", api_key="test-key"),
    )
    config.ensure_dirs()
    project = get_store(config.db_path).create_project(name="Lab")["project_id"]
    return config, project


def _document(name, value, form, opening, closing, bom) -> str:
    lines = opening
    if name is not None:
        lines += f"name: {name}\n"
    lines += "description: weights for a fold model\n"
    if value is not None:
        lines += _FORMS[form].format(v=value)
    lines += "commercial_use_note: Research use only.\n"
    return ("\ufeff" if bom else "") + lines + closing + "Load the weights.\n"


def _kernel_refused(code: str) -> dict:
    found = _REFUSED_DICT.search(code)
    return ast.literal_eval(found.group(1)) if found else {}


@given(
    directory=st.sampled_from(["weights-nc", "repo_clone"]),
    declared=st.sampled_from([None, "weights-nc", "lab-fold"]),
    value=st.sampled_from(
        [None, "", "restricted", "Restricted", "no", "non-commercial", "allowed"]
    ),
    form=st.sampled_from(sorted(_FORMS)),
    opening=st.sampled_from(_OPENINGS),
    closing=st.sampled_from(_CLOSINGS),
    bom=st.booleans(),
    where=st.sampled_from(["personal", "project"]),
    intent=st.sampled_from(["", "non_commercial", "commercial"]),
    confirm=st.sampled_from(["none", "row", "directory", "other_document"]),
)
@example(
    directory="repo_clone",
    declared="lab-fold",
    value="restricted",
    form="plain",
    opening="---\n",
    closing="---\n",
    bom=False,
    where="personal",
    intent="commercial",
    confirm="row",
)
@example(
    directory="weights-nc",
    declared=None,
    value="restricted",
    form="comment",
    opening="---\n",
    closing="---\n",
    bom=False,
    where="project",
    intent="commercial",
    confirm="none",
)
def test_every_door_of_a_skill_answers_its_licence_the_same_way(
    daemon,
    directory,
    declared,
    value,
    form,
    opening,
    closing,
    bom,
    where,
    intent,
    confirm,
):
    """A Skill whose frontmatter restricts commercial use, in any way the
    loader reads it, is refused by every door that hands it out -- its load,
    a read of its files, a kernel's import of it -- under a commercial use
    intent until the row Settings -> Licensing lists for it is confirmed, and
    by none otherwise; that page lists it once, under the name the gate asks
    about, wherever it is installed.

    Generalises: 103377c38, 96d7a9c5d, 124a6c2fa, 3b4cf1729, 80d7285f3.
    """
    config, project = daemon
    # The suite closes every cached Store before each test; the file stays.
    store = get_store(config.db_path)
    personal = Path(config.data_dir) / "user-skills"
    projects = Path(config.data_dir) / "project-skills"
    for place in (personal, projects):
        shutil.rmtree(place, ignore_errors=True)
    personal.mkdir(parents=True)
    root = (
        personal if where == "personal" else project_skills_root(config, project)
    ) / directory
    root.mkdir(parents=True)
    document = _document(declared, value, form, opening, closing, bom)
    (root / "SKILL.md").write_text(document, encoding="utf-8")
    (root / "kernel.py").write_text("def fold():\n    return 1\n", encoding="utf-8")

    # The loader's name for it: the one it declares, its directory's if none
    # (a document opening with a byte-order mark declares nothing to it).
    name = directory if declared is None or bom else declared
    restricted = value is not None and value.strip().lower() in _RESTRICTING

    licensing.set_use_intent(store, intent)
    store.delete_setting(licensing.CONFIRMED_SETTING)
    rows = licensing_routes.payload(store, config)["restricted_skills"]
    assert [row["name"] for row in rows] == ([name] if restricted else []), rows
    # The document as the gate reads it: the row's digest when there is a row.
    digest = rows[0]["digest"] if rows else licensing.document_digest(document)
    if confirm == "row":
        for row in rows:
            licensing.set_confirmed(store, row["name"], row["digest"], True)
    elif confirm == "directory":
        licensing.set_confirmed(store, directory, digest, True)
    elif confirm == "other_document":
        licensing.set_confirmed(store, name, "0" * 64, True)
    confirmed = (confirm == "row" and restricted) or (
        confirm == "directory" and directory == name
    )
    refused = restricted and intent == "commercial" and not confirmed

    skills = SkillService(config)
    if where == "project":
        skills.set_scope(project_id=project)
    loaded = skills.load(name)
    if refused:
        assert "Settings -> Licensing" in loaded.get("error", ""), loaded
    else:
        assert "error" not in loaded, loaded
        assert ("license_notice" in loaded) is restricted, loaded

    try:
        text = skills.read({"name": name})
    except PermissionError:
        assert refused, "a read was refused that the load answered"
    else:
        assert not refused, "a read handed out a Skill its load refuses"
        assert text == document

    in_kernel = _kernel_refused(skills.loader.bootstrap_code())
    assert (directory in in_kernel) is refused, in_kernel
