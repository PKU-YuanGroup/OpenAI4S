"""Every `SkillService` method that takes a Skill name refuses a name outside
the caller's allowlist, in the same way.

| rule | where | cases |
|---|---|---|
| a name outside the allowlist is `no such skill`, and nothing changes | `SkillService.load/get/read/edit/publish/delete/status/history/rollback` | every method x (another personal Skill with versions, its spellings, a bundled Skill, a name that never existed) x (allowlist of one, deny-all, a narrowed delegation chain) |
| the refusal does not say whether the Skill exists | the same methods | an existing name answers exactly as a name that never existed |
| the Host RPC door gives the same answer | dispatcher `skills_status` / `skills_history` | the same targets |
| no new name-taking method escapes the table | `SkillService` public methods | introspection |
| a permitted Skill keeps its version lifecycle | `status` / `history` / `rollback` | the one allowed Skill, rolled back for real |

`status`, `history` and `rollback` took a name and never asked the
allowlist, so a child scoped to one Skill could list another Skill's
versions and roll that Skill's recipe back to any of them, which the parent
then loads and runs.
"""

from __future__ import annotations

import inspect
from pathlib import Path

import pytest

from openai4s.config import Config, LLMConfig
from openai4s.host.delegation_policy import child_execution_policy
from openai4s.host.skills import SkillService
from openai4s.host_dispatch import build_dispatcher

KEEP = "mine_keep"
OTHER = "mine_other"


def _document(name: str, body: str) -> str:
    return f"---\nname: {name}\ndescription: {name} recipe\n---\n# {name}\n\n{body}\n"


#: Each method that names a Skill, called the way its callers call it. The
#: `rollback` target is the other Skill's older version, filled in per test.
CALLS = {
    "load": lambda service, name, version: service.load(name),
    "get": lambda service, name, version: service.get(name),
    "read": lambda service, name, version: service.read({"name": name}),
    "edit": lambda service, name, version: service.edit(
        {"name": name, "content": _document(name, "rewritten by a child")}
    ),
    "publish": lambda service, name, version: service.publish(name),
    "delete": lambda service, name, version: service.delete(name),
    "status": lambda service, name, version: service.status({"name": name}),
    "history": lambda service, name, version: service.history({"name": name}),
    "rollback": lambda service, name, version: service.rollback(
        {"name": name, "version_id": version}
    ),
}

#: Public methods that take no Skill name: the catalogue, search and the
#: prompt are filtered by the allowlist instead (tests/test_resource_allowlist.py).
NOT_NAMED = {
    "set_scope",
    "set_allowed_skills",
    "search",
    "suggest",
    "system_context",
    "bootstrap_code",
    "list",
}

#: How a child comes to be restricted: one Skill, nothing, or a delegation
#: chain whose first link allowed both and whose second narrowed it.
SHAPES = {
    "one": [[KEEP]],
    "deny_all": [[]],
    "narrowed_chain": [[KEEP, OTHER], [KEEP]],
}


def _answer(call):
    """`("refused", text)` for the `no such skill` answer, else what came back."""
    try:
        value = call()
    except KeyError as error:
        return ("refused", str(error.args[0]) if error.args else "")
    except Exception as error:  # noqa: BLE001 - any other answer is the finding
        return ("raised", f"{type(error).__name__}: {error}")
    if isinstance(value, dict) and set(value) == {"error"}:
        return ("refused", str(value["error"]))
    return ("answered", value)


def _build(root: Path):
    workspace = root / "ws"
    workspace.mkdir(parents=True)
    cfg = Config(
        data_dir=root / "data",
        llm=LLMConfig(provider="deepseek", api_key="test-key"),
    )
    dispatcher = build_dispatcher(cfg, frame_id="f-child", workspace=workspace)
    service = dispatcher._skill_service
    for name in (KEEP, OTHER):
        service.edit({"name": name, "content": _document(name, f"first {name}")})
        service.edit({"name": name, "content": _document(name, f"second {name}")})
    older = {}
    for name in (KEEP, OTHER):
        rows = service.history({"name": name})["versions"]
        older[name] = next(row["version_id"] for row in rows if not row["active"])
    bundled = next(
        row["name"] for row in service.list() if row.get("origin") == "openai4s"
    )
    return cfg, dispatcher, service, older, bundled


def _restrict(dispatcher, shape: str) -> None:
    for names in SHAPES[shape]:
        dispatcher.set_child_execution_policy(
            child_execution_policy({"skill_names": names})
        )


def _skill_file(cfg: Config, name: str) -> Path:
    return Path(cfg.data_dir) / "user-skills" / name / "SKILL.md"


def _state(cfg: Config, service: SkillService) -> tuple:
    """What a refused call must leave alone: the file and the active version."""
    return (
        _skill_file(cfg, OTHER).read_bytes(),
        service.versions.status(OTHER, scope="personal", project_id=None)[
            "active_version_id"
        ],
    )


@pytest.fixture(scope="module", params=sorted(SHAPES))
def restricted(request, tmp_path_factory):
    cfg, dispatcher, service, older, bundled = _build(
        tmp_path_factory.mktemp(f"allowlist-{request.param}")
    )
    _restrict(dispatcher, request.param)
    return cfg, dispatcher, service, older, bundled


def _targets(bundled: str) -> dict[str, str]:
    return {
        "other": OTHER,
        "other_spaced": f" {OTHER} ",
        "other_upper": OTHER.upper(),
        "other_hyphen": OTHER.replace("_", "-"),
        "bundled": bundled,
        "never_existed": "mine_never_existed",
    }


@pytest.mark.parametrize(
    "target", ["other", "other_spaced", "other_upper", "other_hyphen", "bundled"]
)
@pytest.mark.parametrize("method", sorted(CALLS))
def test_a_name_outside_the_allowlist_is_no_such_skill(restricted, method, target):
    cfg, _dispatcher, service, older, bundled = restricted
    name = _targets(bundled)[target]
    before = _state(cfg, service)

    kind, text = _answer(lambda: CALLS[method](service, name, older[OTHER]))

    assert kind == "refused", (method, name, kind, text)
    assert "no such skill" in text, (method, name, text)
    assert _state(cfg, service) == before, f"{method} changed {OTHER}"


@pytest.mark.parametrize("method", sorted(CALLS))
def test_the_refusal_does_not_say_the_skill_exists(restricted, method):
    """Answered like a name that never existed, word for word but the name."""
    _cfg, _dispatcher, service, older, _bundled = restricted
    never = "mine_never_existed"

    existing = _answer(lambda: CALLS[method](service, OTHER, older[OTHER]))
    missing = _answer(lambda: CALLS[method](service, never, older[OTHER]))

    assert existing[0] == missing[0] == "refused", (existing, missing)
    assert existing[1].replace(OTHER, never) == missing[1]


@pytest.mark.parametrize("shape", sorted(SHAPES))
@pytest.mark.parametrize("method", ["skills_status", "skills_history"])
def test_the_host_door_gives_the_same_answer(tmp_path, method, shape):
    # Its own dispatcher: the suite closes the store a dispatcher holds
    # between tests, so the shared one above serves the service calls only.
    _cfg, dispatcher, _service, _older, bundled = _build(tmp_path)
    _restrict(dispatcher, shape)
    for name in (OTHER, bundled):
        # The dispatcher raises a service's KeyError to the Cell, as it does
        # for `skills_read`; a soft-failure dict would be the same answer.
        kind, text = _answer(lambda: dispatcher(method, [{"name": name}]))
        assert kind == "refused", (method, name, kind, str(text)[:200])
        assert "no such skill" in text, (method, name, text)


def test_every_public_method_that_names_a_skill_is_in_the_table():
    public = {
        name
        for name, member in inspect.getmembers(SkillService, inspect.isfunction)
        if not name.startswith("_")
    }
    assert public - NOT_NAMED == set(CALLS), (
        "a SkillService method that takes a Skill name must refuse one outside "
        "the allowlist; add it to CALLS (or, if it takes no name, to NOT_NAMED)"
    )


def test_a_permitted_skill_keeps_its_version_lifecycle(tmp_path):
    cfg, dispatcher, service, older, _bundled = _build(tmp_path)
    _restrict(dispatcher, "one")

    status = service.status({"name": KEEP})
    assert status["active_version_id"]
    versions = service.history({"name": KEEP})["versions"]
    assert older[KEEP] in [row["version_id"] for row in versions]

    result = service.rollback({"name": KEEP, "version_id": older[KEEP]})

    assert result["ok"] is True and result["version_id"] == older[KEEP]
    assert "first mine_keep" in _skill_file(cfg, KEEP).read_text("utf-8")
    assert "second mine_other" in _skill_file(cfg, OTHER).read_text("utf-8")
