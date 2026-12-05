"""R6-LEAD-8: a restricted Skill installed in a project has a row to confirm.

A Skill can be installed for one project: it lives under
``<data_dir>/project-skills/<digest of the project id>/`` and is loaded in
that project's sessions. The licence gate stands on it like on any other
Skill -- under a commercial use intent it is refused until someone confirms
a licence for it, and the refusal sends the user to Settings -> Licensing.

Settings -> Licensing had no row for it. ``GET /licensing`` walked the
bundled Skills, the members of a collection and the personal ones, and never
a project's. So the Skill was refused, the page said nothing was restricted,
and the only way to confirm it was to know the name and ``PUT`` it by hand.

Now the page lists the restricted Skills of each project the reader may
read: every project outside team mode and for an administrator, the reader's
own projects for a team member. A row is a document, since a confirmation is
recorded for a name and the digest of the Skill's ``SKILL.md``: the same
Skill found in more than one place has one row, and two Skills that share a
name and differ in their document have one each.

Offline: nothing here is loaded into a kernel or dials out.
"""

from __future__ import annotations

import pytest

from openai4s import licensing
from openai4s.config import Config, LLMConfig
from openai4s.host.skills import SkillService
from openai4s.server import licensing_routes
from openai4s.server.skills import SkillCustomizationService
from openai4s.skills_loader import SkillLoader
from openai4s.skills_loader.versions import project_skills_root
from openai4s.store import get_store

NOTE = "Weights are CC-BY-NC: research use only."


def _document(name: str, note: str = NOTE) -> str:
    return (
        f"---\nname: {name}\ndescription: folds a sequence\n"
        f"commercial_use: restricted\ncommercial_use_note: {note}\n---\n"
        f"Recipe of {name}.\n"
    )


@pytest.fixture
def daemon(tmp_path):
    (tmp_path / "skills").mkdir()
    config = Config(
        data_dir=tmp_path / "data",
        skills_dir=tmp_path / "skills",
        llm=LLMConfig(provider="deepseek", api_key="test-key"),
    )
    config.ensure_dirs()
    return config, get_store(config.db_path)


def _project(store, name: str) -> str:
    return store.create_project(name=name)["project_id"]


def _install(config, document: str, project_id: str | None = None) -> None:
    web = SkillCustomizationService(
        SkillLoader(cfg=config),
        scope="project" if project_id else "personal",
        project_id=project_id,
    )
    answer = web.import_document(content=document)
    assert answer.get("ok") is True, answer


def _in_project(config, project_id: str) -> SkillService:
    skills = SkillService(config)
    skills.set_scope(project_id=project_id)
    return skills


def _names(rows: list[dict]) -> list[str]:
    return [row["name"] for row in rows]


class _Reader:
    """A request as the route sees it: who may see what, and the reply."""

    def __init__(self, user_id: str | None):
        self.user_id = user_id
        self.replies: list = []

    def _team_visibility_filter(self) -> str | None:
        return self.user_id

    def _json(self, value, code: int = 200) -> None:
        self.replies.append((code, value))


def _get(store, config, user_id: str | None) -> list[dict]:
    reader = _Reader(user_id)
    assert licensing_routes.handle(reader, "GET", "/licensing", store=store, cfg=config)
    code, answer = reader.replies[-1]
    assert code == 200
    return answer["restricted_skills"]


def test_a_project_skill_the_gate_refuses_has_a_row_and_confirming_it_loads_it(
    daemon,
):
    config, store = daemon
    project = _project(store, "Folding")
    _install(config, _document("lab-fold"), project)
    licensing.set_use_intent(store, "commercial")

    refused = _in_project(config, project).load("lab-fold")
    assert "Settings -> Licensing" in refused["error"]

    rows = licensing_routes.payload(store, config)["restricted_skills"]
    installed = project_skills_root(config, project) / "lab-fold" / "SKILL.md"
    assert rows == [
        {
            "name": "lab-fold",
            "digest": licensing.document_digest(installed.read_text("utf-8")),
            "note": NOTE,
            "license": "",
            "confirmed": False,
        }
    ]

    licensing.set_confirmed(store, rows[0]["name"], rows[0]["digest"], True)
    assert (
        "Recipe of lab-fold."
        in _in_project(config, project).load("lab-fold")["content"]
    )
    rows = licensing_routes.payload(store, config)["restricted_skills"]
    assert [row["confirmed"] for row in rows] == [True]


def test_a_skill_found_in_more_than_one_place_has_one_row(daemon):
    """A row is a document: that is what is confirmed, and what the page keys by."""

    config, store = daemon
    first, second = _project(store, "One"), _project(store, "Two")
    _install(config, _document("lab-fold"), first)
    _install(config, _document("lab-fold"), second)
    _install(config, _document("lab-fold"))
    _install(config, _document("other-fold"), second)

    rows = licensing_routes.payload(store, config)["restricted_skills"]

    assert _names(rows) == ["lab-fold", "other-fold"]
    # One confirmation, and it holds wherever the Skill is loaded.
    licensing.set_use_intent(store, "commercial")
    licensing.set_confirmed(store, "lab-fold", rows[0]["digest"], True)
    for project in (first, second):
        assert "content" in _in_project(config, project).load("lab-fold")
    assert "content" in SkillService(config).load("lab-fold")
    rows = licensing_routes.payload(store, config)["restricted_skills"]
    assert [(row["name"], row["confirmed"]) for row in rows] == [
        ("lab-fold", True),
        ("other-fold", False),
    ]


def test_two_personal_directories_that_declare_one_name_are_one_row(daemon):
    """They were two rows of one name, which the page keys its rows by."""

    config, store = daemon
    for directory in ("copy-a", "copy-b"):
        root = config.data_dir / "user-skills" / directory
        root.mkdir(parents=True)
        (root / "SKILL.md").write_text(_document("lab-fold"), encoding="utf-8")

    rows = licensing_routes.payload(store, config)["restricted_skills"]

    assert _names(rows) == ["lab-fold"]


def test_one_name_with_two_documents_has_a_row_for_each(daemon):
    """In the loader's order: a project's Skill before the personal one.

    It was one row, the first found, with that Skill's note, and confirming
    it confirmed the other Skill too.
    """

    config, store = daemon
    project = _project(store, "Folding")
    _install(config, _document("lab-fold", "The personal note."))
    _install(config, _document("lab-fold", "The project note."), project)

    rows = licensing_routes.payload(store, config)["restricted_skills"]

    assert [(row["name"], row["note"]) for row in rows] == [
        ("lab-fold", "The project note."),
        ("lab-fold", "The personal note."),
    ]
    assert rows[0]["digest"] != rows[1]["digest"]
    # Each is the one its session is handed, and each is confirmed alone.
    licensing.set_use_intent(store, "commercial")
    licensing.set_confirmed(store, "lab-fold", rows[0]["digest"], True)
    loaded = _in_project(config, project).load("lab-fold")
    assert "The project note." in loaded["license_notice"]
    assert "Settings -> Licensing" in SkillService(config).load("lab-fold")["error"]


def test_a_team_member_reads_the_rows_of_their_own_projects_only(daemon):
    config, store = daemon
    mine, theirs = _project(store, "Mine"), _project(store, "Theirs")
    _install(config, _document("mine-fold"), mine)
    _install(config, _document("their-secret-assay"), theirs)
    _install(config, _document("shared-fold"))
    store.governance.set_member(mine, "user-1", "member")

    # A member: the personal and bundled rows, and their projects'.
    assert _names(_get(store, config, "user-1")) == ["mine-fold", "shared-fold"]
    # Someone in no project at all.
    assert _names(_get(store, config, "user-2")) == ["shared-fold"]
    # An administrator, and a daemon outside team mode: every project.
    assert _names(_get(store, config, None)) == [
        "mine-fold",
        "shared-fold",
        "their-secret-assay",
    ]


def test_the_put_answers_with_the_rows_its_caller_may_read(daemon):
    """``PUT /licensing`` answers like the GET: with the same reader's rows."""

    config, store = daemon
    theirs = _project(store, "Theirs")
    _install(config, _document("their-secret-assay"), theirs)
    (row,) = licensing_routes.payload(store, config)["restricted_skills"]
    reader = _Reader(None)
    reader._body = lambda: {
        "confirm": {
            "name": "their-secret-assay",
            "digest": row["digest"],
            "confirmed": True,
        }
    }

    assert licensing_routes.handle(reader, "PUT", "/licensing", store=store, cfg=config)

    code, answer = reader.replies[-1]
    assert code == 200
    assert [(row["name"], row["confirmed"]) for row in answer["restricted_skills"]] == [
        ("their-secret-assay", True)
    ]


def test_a_deleted_project_leaves_no_row(daemon):
    """Its Skills can be loaded by no session: a row would confirm nothing."""

    config, store = daemon
    project = _project(store, "Gone soon")
    _install(config, _document("lab-fold"), project)
    assert _names(licensing_routes.payload(store, config)["restricted_skills"]) == [
        "lab-fold"
    ]

    store.delete_project(project)

    assert licensing_routes.payload(store, config)["restricted_skills"] == []


def test_a_copy_a_save_left_in_a_project_is_no_row(daemon):
    config, store = daemon
    project = _project(store, "Folding")
    _install(config, _document("lab-fold"), project)
    root = project_skills_root(config, project)
    copy = root / ".lab-fold.backup-0123456789abcdef0123456789abcdef"
    copy.mkdir()
    (copy / "SKILL.md").write_text(_document("stale-fold"), encoding="utf-8")

    rows = licensing_routes.payload(store, config)["restricted_skills"]

    assert _names(rows) == ["lab-fold"]
