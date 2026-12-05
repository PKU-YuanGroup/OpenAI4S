"""A Skill refused for its licence is refused to the kernel's imports too.

Under a commercial use intent a Skill whose model or data licence restricts
commercial use is not loaded (``host.load_skill``) and none of its files is
read out (``host.skills.read``, ``read_skill_file``) until someone confirms a
licence for it on Settings -> Licensing. Its ``kernel.py`` was another
matter: the import gate a kernel gets is built when the kernel starts, from
the capability snapshot alone, and never read the licence. So the model
could not read the Skill's recipe and could import and run its helper code.

Now the kernel's bootstrap carries a licence gate: a Skill the reads refuse
is not importable by any spelling of its modules. The gate is taken when the
kernel starts, so a confirmation given later reaches a kernel at its next
start: a restart, a respawn, and a recovery. Recovery replays a checkpoint's
stored bootstrap hooks, which hold the gate as it stood when that kernel
started; it then runs the licence gate as it stands now, so a confirmation
given or withdrawn since the checkpoint is what the recovered kernel imports
by. A frozen sidecar a recovery would install is refused the same way.

The replayed hooks import each Skill from the directory they named when that
kernel started, and the Skill a recovery finds under the name now can be
another one: a project Skill added since under a personal Skill's name.
Under a commercial intent the recovered kernel refuses a Skill its replayed
gate takes from any other directory than the Skill judged, or that no Skill
was judged for, by each spelling that gate takes; a restart imports the
Skill installed now.

When the licence gate cannot be computed (the settings cannot be read,
say), a recovery fails with "Skill licence gate failed" rather than keep
the licence its checkpoint holds, and a kernel that starts keeps its
import gate and imports no Skill, saying why.

The kernels here are real workers; nothing dials out.
"""

from __future__ import annotations

import json

import pytest

from openai4s import licensing
from openai4s.config import Config, LLMConfig
from openai4s.kernel import Kernel
from openai4s.kernel.recovery import SidecarManifest, frozen_sidecar_bootstrap_code
from openai4s.skills_loader import SkillLoader
from openai4s.skills_loader.versions import project_skills_root
from openai4s.store import get_store
from tests.test_gateway_session_domain_routes import _call, _setup

RESTRICTED = (
    "---\n"
    "name: weights-nc\n"
    "description: research-only weights\n"
    "commercial_use: restricted\n"
    "commercial_use_note: The weights are released for research only.\n"
    "---\n"
    "Load the weights and predict.\n"
)
SIDECAR = "VALUE = 'MARKER-WEIGHTS-1f3a'\n"
#: What a confirmation of this Skill names beside its name.
DIGEST = licensing.document_digest(RESTRICTED)


def _skill(root, document: str, sidecar: str, helper: str | None = None) -> None:
    root.mkdir(parents=True)
    (root / "SKILL.md").write_text(document, encoding="utf-8")
    (root / "kernel.py").write_text(sidecar, encoding="utf-8")
    if helper is not None:
        (root / "helper.py").write_text(helper, encoding="utf-8")


def _plain(name: str) -> str:
    return f"---\nname: {name}\ndescription: free\n---\nUse it.\n"


@pytest.fixture
def world(tmp_path):
    """A restricted Skill in each place one can live, and an unrestricted one."""

    bundled = tmp_path / "skills"
    _skill(
        bundled / "bundled_nc",
        RESTRICTED.replace("weights-nc", "bundled-nc"),
        "VALUE = 'MARKER-BUNDLED'\n",
    )
    collection = bundled / "bio"
    collection.mkdir()
    (collection / "COLLECTION.json").write_text(
        json.dumps({"id": "bio", "prompt_line": "bio: {count}", "schema_version": 1}),
        encoding="utf-8",
    )
    _skill(
        collection / "member_nc",
        RESTRICTED.replace("weights-nc", "member-nc"),
        "VALUE = 'MARKER-MEMBER'\n",
    )
    config = Config(
        data_dir=tmp_path / "data",
        skills_dir=bundled,
        llm=LLMConfig(provider="deepseek", api_key="test-key"),
    )
    config.ensure_dirs()
    user = config.data_dir / "user-skills"
    _skill(user / "weights_nc", RESTRICTED, SIDECAR, helper="EXTRA = 'MARKER-HELPER'\n")
    _skill(user / "plain_tools", _plain("plain-tools"), "VALUE = 'MARKER-PLAIN'\n")
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    return config, get_store(config.db_path), workspace


def _started(config, workspace) -> Kernel:
    """A kernel as a session starts one: a worker, then the Skill bootstrap."""

    kernel = Kernel(dispatcher=None, cwd=str(workspace), mode="jupyter")
    boot = kernel.execute(SkillLoader(cfg=config).bootstrap_code(), origin="system")
    assert boot["error"] is None, boot["error"]
    return kernel


def _import(kernel, statement: str) -> dict:
    return kernel.execute(statement, origin="agent")


def _refusal(kernel, statement: str) -> str:
    """The error an import is refused with; an import that succeeds fails here."""

    error = _import(kernel, statement)["error"]
    assert error is not None, f"{statement!r} was imported"
    return error


#: Every spelling of every module of a refused Skill.
REFUSED_IMPORTS = [
    "import weights_nc",
    "import weights_nc.kernel",
    "from weights_nc import kernel",
    "from weights_nc.kernel import VALUE",
    "import weights_nc.helper",
    "import importlib; importlib.import_module('weights_nc.kernel')",
    "import bundled_nc.kernel",
    "import skills.bundled_nc.kernel",
    "import member_nc.kernel",
    "import bio.member_nc.kernel",
]


def test_a_refused_skill_is_imported_by_no_spelling(world):
    config, store, workspace = world
    licensing.set_use_intent(store, "commercial")
    kernel = _started(config, workspace)
    try:
        for statement in REFUSED_IMPORTS:
            refused = _refusal(kernel, statement)
            assert "ModuleNotFoundError" in refused, (statement, refused)
            assert "is not available in this kernel" in refused, statement
        # The message names the Skill and where the user confirms it.
        refused = _refusal(kernel, "import weights_nc.kernel")
        assert "'weights-nc'" in refused and "Settings -> Licensing" in refused
        # An unrestricted Skill is imported as before.
        plain = _import(kernel, "from plain_tools.kernel import VALUE; print(VALUE)")
        assert plain["error"] is None, plain["error"]
        assert "MARKER-PLAIN" in plain["stdout"]
    finally:
        kernel.shutdown()


@pytest.mark.parametrize("intent", ["", "non_commercial"])
def test_without_a_commercial_intent_it_is_imported_as_before(world, intent):
    config, store, workspace = world
    if intent:
        licensing.set_use_intent(store, intent)
    kernel = _started(config, workspace)
    try:
        for statement in (
            "from weights_nc.kernel import VALUE; print(VALUE)",
            "import skills.bundled_nc.kernel",
            "import bio.member_nc.kernel",
        ):
            answer = _import(kernel, statement)
            assert answer["error"] is None, (statement, answer["error"])
    finally:
        kernel.shutdown()


def test_a_confirmation_reaches_a_kernel_at_its_next_start(world):
    config, store, workspace = world
    licensing.set_use_intent(store, "commercial")
    running = _started(config, workspace)
    try:
        licensing.set_confirmed(store, "weights-nc", DIGEST, True)
        # The gate was taken when this kernel started.
        assert "not available" in _refusal(running, "import weights_nc.kernel")
    finally:
        running.shutdown()

    restarted = _started(config, workspace)
    try:
        answer = _import(restarted, "from weights_nc.kernel import VALUE; print(VALUE)")
        assert answer["error"] is None, answer["error"]
        assert "MARKER-WEIGHTS-1f3a" in answer["stdout"]
        # Only the Skill confirmed: the other two are still refused.
        assert "not available" in _refusal(restarted, "import bundled_nc")

        licensing.set_confirmed(store, "weights-nc", DIGEST, False)
    finally:
        restarted.shutdown()
    withdrawn = _started(config, workspace)
    try:
        assert "not available" in _refusal(withdrawn, "import weights_nc")
    finally:
        withdrawn.shutdown()


def test_a_skill_whose_document_cannot_be_read_is_refused_under_a_commercial_intent(
    world,
):
    """As its files are refused to a read: what it declares cannot be known."""

    config, store, workspace = world
    document = config.data_dir / "user-skills" / "plain_tools" / "SKILL.md"
    document.write_bytes(_plain("plain-tools").encode("utf-8") + b"\xff\xfe")
    licensing.set_use_intent(store, "commercial")
    kernel = _started(config, workspace)
    try:
        refused = _refusal(kernel, "import plain_tools.kernel")
        assert "cannot read SKILL.md" in refused and "licence" in refused
    finally:
        kernel.shutdown()


# -- the Web session: restart, recovery -------------------------------------


def _user_skill(runner) -> None:
    _skill(runner.cfg.data_dir / "user-skills" / "weights_nc", RESTRICTED, SIDECAR)


def _session_kernel(runner, frame_id) -> Kernel:
    return runner._sessions[frame_id].kernel


def _session_import(runner, frame_id) -> dict:
    return _import(
        _session_kernel(runner, frame_id),
        "from weights_nc.kernel import VALUE; print(VALUE)",
    )


def test_a_session_kernel_restart_takes_the_confirmation(tmp_path):
    runner, _handler, frame_id = _setup(tmp_path)
    try:
        _user_skill(runner)
        licensing.set_use_intent(runner.store, "commercial")
        runner.start_kernel(frame_id, "project-domain")
        kernel = _session_kernel(runner, frame_id)
        assert "not available" in _refusal(kernel, "import weights_nc")

        licensing.set_confirmed(runner.store, "weights-nc", DIGEST, True)
        assert "not available" in _refusal(kernel, "import weights_nc")
        runner.restart_kernel(frame_id, "project-domain")

        answer = _session_import(runner, frame_id)
        assert answer["error"] is None, answer["error"]
        assert "MARKER-WEIGHTS-1f3a" in answer["stdout"]
    finally:
        runner.close()


def _checkpoint_then_stop(runner, handler, frame_id) -> None:
    started = runner.start_kernel(frame_id, "project-domain")
    assert started["state"] == "running"
    code, checkpoint = _call(
        handler,
        "POST",
        f"/frames/{frame_id}/checkpoints",
        body={"reason": "licence-test"},
    )
    assert code == 200
    hooks = checkpoint["generation_refs"]["python"]["bootstrap"]["init_hooks"]
    assert hooks and "_OpenAI4SLicenceGate" in hooks[0]
    runner.stop_kernel(frame_id, "project-domain")


def _restore(handler, frame_id) -> None:
    code, restored = _call(
        handler, "POST", f"/frames/{frame_id}/recovery/actions/restore"
    )
    assert code == 200, restored
    assert restored["status"] == "active", restored


def test_a_recovery_takes_a_confirmation_given_after_its_checkpoint(tmp_path):
    runner, handler, frame_id = _setup(tmp_path)
    try:
        _user_skill(runner)
        licensing.set_use_intent(runner.store, "commercial")
        _checkpoint_then_stop(runner, handler, frame_id)

        licensing.set_confirmed(runner.store, "weights-nc", DIGEST, True)
        _restore(handler, frame_id)

        answer = _session_import(runner, frame_id)
        assert answer["error"] is None, answer["error"]
        assert "MARKER-WEIGHTS-1f3a" in answer["stdout"]
    finally:
        runner.close()


def test_a_recovery_takes_a_confirmation_withdrawn_after_its_checkpoint(tmp_path):
    runner, handler, frame_id = _setup(tmp_path)
    try:
        _user_skill(runner)
        licensing.set_use_intent(runner.store, "commercial")
        licensing.set_confirmed(runner.store, "weights-nc", DIGEST, True)
        _checkpoint_then_stop(runner, handler, frame_id)

        licensing.set_confirmed(runner.store, "weights-nc", DIGEST, False)
        _restore(handler, frame_id)

        refused = _refusal(_session_kernel(runner, frame_id), "import weights_nc")
        assert "not available in this kernel" in refused
    finally:
        runner.close()


#: What a recovered kernel answers for a Skill its replayed gate takes from
#: another directory than the Skill judged, and for one no Skill was judged for.
ELSEWHERE = "from another directory than the Skill installed under that name now"
UNJUDGED = "no Skill is installed under that name now"


def _project_skill(runner) -> None:
    """An unrestricted Skill of the session's project, named as the personal one."""

    _skill(
        project_skills_root(runner.cfg, "project-domain") / "weights_nc",
        _plain("weights-free"),
        "VALUE = 'MARKER-PROJECT-FREE'\n",
    )


def test_a_recovery_judges_the_skill_its_checkpoint_imports(tmp_path):
    """Not the Skill that holds the directory's name when the recovery runs.

    The checkpoint's import gate imports ``weights_nc`` from the personal
    Skill's directory. A project Skill of the same name, added after the
    checkpoint, is the one a discovery finds now, and it is unrestricted:
    judged by the name, the recovered kernel imported the restricted
    personal Skill with no licence confirmed for it.
    """

    runner, handler, frame_id = _setup(tmp_path)
    try:
        _user_skill(runner)
        licensing.set_use_intent(runner.store, "commercial")
        _checkpoint_then_stop(runner, handler, frame_id)
        _project_skill(runner)
        _restore(handler, frame_id)

        refused = _refusal(
            _session_kernel(runner, frame_id),
            "from weights_nc.kernel import VALUE; print(VALUE)",
        )
        assert "'weights_nc' is not available in this kernel" in refused
        assert ELSEWHERE in refused

        # A restart judges the Skill it imports, the project's.
        runner.restart_kernel(frame_id, "project-domain")
        answer = _session_import(runner, frame_id)
        assert answer["error"] is None, answer["error"]
        assert "MARKER-PROJECT-FREE" in answer["stdout"]
    finally:
        runner.close()


@pytest.mark.parametrize("intent", ["", "non_commercial"])
def test_without_a_commercial_intent_a_recovery_imports_what_its_checkpoint_does(
    tmp_path, intent
):
    runner, handler, frame_id = _setup(tmp_path)
    try:
        _user_skill(runner)
        if intent:
            licensing.set_use_intent(runner.store, intent)
        _checkpoint_then_stop(runner, handler, frame_id)
        _project_skill(runner)
        _restore(handler, frame_id)

        answer = _session_import(runner, frame_id)
        assert answer["error"] is None, answer["error"]
        assert "MARKER-WEIGHTS-1f3a" in answer["stdout"]
    finally:
        runner.close()


# -- a frozen sidecar a recovery installs -------------------------------------


def _frozen(directory: str) -> tuple[SidecarManifest, dict]:
    sidecar = SidecarManifest(
        name=f"{directory}.kernel",
        source=SIDECAR.encode("utf-8"),
        order=0,
        local_import_roots=(directory,),
    )
    policy = {
        "_o4s_skill_dirs": {directory},
        "_o4s_skill_entries": {directory: {"sidecar": {"sha256": sidecar.sha256}}},
        "_o4s_direct_skill_dirs": set(),
        "_o4s_collection_members": {},
        "_o4s_catalog_namespace": "skills",
        "_o4s_denied_skills": set(),
        "_o4s_disabled_skills": set(),
        "_o4s_skill_load_order": [0],
    }
    return sidecar, policy


def test_a_frozen_sidecar_the_licence_refuses_is_not_installed():
    sidecar, policy = _frozen("frozen_licence_nc")
    policy["_o4s_licence_refused_skills"] = {
        "frozen_licence_nc": "skill 'frozen-licence-nc' is not available"
    }

    with pytest.raises(RuntimeError, match="refused for its licence"):
        exec(frozen_sidecar_bootstrap_code(sidecar), policy)  # noqa: S102


def test_a_frozen_sidecar_with_no_licence_policy_is_not_installed():
    """No licence hook ran before it: what the licence allows is not known."""

    sidecar, policy = _frozen("frozen_licence_unknown")

    with pytest.raises(RuntimeError, match="policy is unavailable"):
        exec(frozen_sidecar_bootstrap_code(sidecar), policy)  # noqa: S102


# -- what the import gate a recovery replays takes ----------------------------


def _recover(kernel, loader: SkillLoader) -> None:
    """Run a recovery's licence gate in a kernel whose hooks were replayed."""

    answer = kernel.execute(loader.licence_gate_code(), origin="recovery")
    assert answer["error"] is None, answer["error"]


def test_a_recovered_kernel_refuses_by_each_spelling_its_replayed_gate_takes(
    world, tmp_path
):
    """Its catalog's and collection's too, which the recovery may not have.

    The kernel started with ``skills/`` as its catalog and ``bio`` as a
    collection. The recovery's catalog has another name and holds neither,
    and its project has a ``plain_tools`` of its own.
    """

    config, store, workspace = world
    _skill(
        config.data_dir / "user-skills" / "free_tools",
        _plain("free-tools"),
        "VALUE = 'MARKER-FREE'\n",
    )
    # A module beside kernel.py. Importing `kernel` also imports the Skill
    # under its directory's own name, which is refused; importing this does not.
    for root in (
        config.skills_dir / "bundled_nc",
        config.skills_dir / "bio" / "member_nc",
    ):
        (root / "helper.py").write_text("EXTRA = 'MARKER-HELPER'\n", encoding="utf-8")
    licensing.set_use_intent(store, "commercial")
    kernel = _started(config, workspace)
    try:
        catalog = tmp_path / "catalog2"
        catalog.mkdir()
        now = SkillLoader(
            cfg=Config(data_dir=config.data_dir, skills_dir=catalog, llm=config.llm),
            project_id="project-now",
        )
        _skill(
            now.project_skills_dir() / "plain_tools",
            RESTRICTED.replace("weights-nc", "plain-tools"),
            "VALUE = 'MARKER-PROJECT-NC'\n",
        )
        _recover(kernel, now)

        for statement in (
            "import bundled_nc.kernel",
            "import skills.bundled_nc",
            "import skills.bundled_nc.helper",
            "import skills.bundled_nc.kernel",
            "import member_nc.kernel",
            "import bio.member_nc",
            "import bio.member_nc.helper",
            "import bio.member_nc.kernel",
        ):
            assert UNJUDGED in _refusal(kernel, statement), statement
        # The project's plain_tools is refused for its licence; the import
        # would take the personal one, and the reason says that.
        assert ELSEWHERE in _refusal(kernel, "import plain_tools.kernel")
        # Taken from the directory judged: as at a start.
        assert "restricts commercial use" in _refusal(kernel, "import weights_nc")
        answer = _import(kernel, "from free_tools.kernel import VALUE; print(VALUE)")
        assert answer["error"] is None, answer["error"]
        assert "MARKER-FREE" in answer["stdout"]
    finally:
        kernel.shutdown()


def test_a_frozen_sidecar_of_another_skill_than_the_one_judged_is_not_installed(
    world,
):
    """A frozen sidecar is the Skill's under its directory name, as the gate is."""

    config, store, workspace = world
    licensing.set_use_intent(store, "commercial")
    licensing.set_confirmed(store, "weights-nc", DIGEST, True)
    kernel = _started(config, workspace)
    try:
        # The kernel could import the personal weights_nc while it was
        # confirmed. The confirmation is withdrawn, and the project gets an
        # unrestricted weights_nc of its own.
        licensing.set_confirmed(store, "weights-nc", DIGEST, False)
        now = SkillLoader(cfg=config, project_id="project-now")
        _skill(
            now.project_skills_dir() / "weights_nc",
            _plain("weights-free"),
            "VALUE = 'MARKER-PROJECT-FREE'\n",
        )
        _recover(kernel, now)

        sidecar = SidecarManifest(
            name="weights_nc.kernel",
            source=SIDECAR.encode("utf-8"),
            order=0,
            local_import_roots=("weights_nc",),
        )
        installed = kernel.execute(
            frozen_sidecar_bootstrap_code(sidecar), origin="sidecar_recovery"
        )
        assert installed["error"] is not None, "the frozen sidecar was installed"
        assert "refused for its licence" in installed["error"]
        assert ELSEWHERE in installed["error"]
        loaded = _import(
            kernel, "import sys; print('weights_nc.kernel' in sys.modules)"
        )
        assert loaded["stdout"].strip() == "False"
    finally:
        kernel.shutdown()


@pytest.mark.parametrize("intent", ["commercial", "non_commercial"])
def test_a_replayed_gate_that_names_no_skill_directories_cannot_be_judged(
    world, intent
):
    """Under a commercial intent its recovery fails rather than judge by name.

    An import gate from before 0.2.0 put the Skills' parent directories on
    ``sys.path`` and named no directory for each Skill.
    """

    config, store, workspace = world
    licensing.set_use_intent(store, intent)
    kernel = Kernel(dispatcher=None, cwd=str(workspace), mode="jupyter")
    try:
        loader = SkillLoader(cfg=config)
        # No import gate was replayed: nothing is imported from a Skill.
        _recover(kernel, loader)
        old = kernel.execute(
            "import sys\n"
            "class _OldSkillGate:\n"
            "    _openai4s_skill_gate = True\n"
            "    def find_spec(self, fullname, path=None, target=None):\n"
            "        return None\n"
            "sys.meta_path.insert(0, _OldSkillGate())\n",
            origin="system",
        )
        assert old["error"] is None, old["error"]

        answer = kernel.execute(loader.licence_gate_code(), origin="recovery")
        if intent == "commercial":
            assert answer["error"] is not None, "the gate was judged by name"
            assert "does not say which directory it imports each Skill from" in (
                answer["error"]
            )
        else:
            assert answer["error"] is None, answer["error"]
    finally:
        kernel.shutdown()


# -- a licence gate that cannot be computed ------------------------------------


def _settings_unreadable(*_args, **_kwargs):
    raise OSError("the settings could not be read")


def test_a_recovery_whose_licence_gate_cannot_be_computed_fails(tmp_path, monkeypatch):
    """It does not keep the licence its checkpoint's hooks hold.

    The checkpointed kernel started with the Skill confirmed, and the
    confirmation is withdrawn after the checkpoint. The licence gate's error
    was swallowed: the restore ran no licence gate of its own, answered
    active, and the recovered kernel imported the Skill by the withdrawn
    confirmation.
    """

    runner, handler, frame_id = _setup(tmp_path)
    try:
        _user_skill(runner)
        licensing.set_use_intent(runner.store, "commercial")
        licensing.set_confirmed(runner.store, "weights-nc", DIGEST, True)
        _checkpoint_then_stop(runner, handler, frame_id)
        licensing.set_confirmed(runner.store, "weights-nc", DIGEST, False)
        monkeypatch.setattr(SkillLoader, "licence_gate_code", _settings_unreadable)

        code, restored = _call(
            handler, "POST", f"/frames/{frame_id}/recovery/actions/restore"
        )

        assert code == 409 and restored["status"] == "failed", restored
        assert [
            issue for result in restored["results"] for issue in result["issues"]
        ] == [
            {
                "type": "recovery_failed",
                "error": (
                    "Skill licence gate failed: OSError: the settings could not "
                    "be read"
                ),
            }
        ]
        assert _session_kernel(runner, frame_id) is None
    finally:
        runner.close()


def test_a_kernel_whose_licence_gate_cannot_be_computed_imports_no_skill(
    tmp_path, monkeypatch
):
    """It keeps the capability gate and refuses every Skill, saying why.

    A session's start answered "" for the whole bootstrap when the licence
    gate raised: the bootstrap was "skipped" and the kernel had no import
    gate at all. The Skill here is confirmed, another is unrestricted, and a
    bundled one is imported by its catalog's spelling: with the licence not
    judged, none is imported.
    """

    runner, _handler, frame_id = _setup(tmp_path)
    try:
        _user_skill(runner)
        _skill(
            runner.cfg.data_dir / "user-skills" / "plain_tools",
            _plain("plain-tools"),
            "VALUE = 'MARKER-PLAIN'\n",
        )
        bundled = next(
            skill.root.name
            for skill in SkillLoader(cfg=runner.cfg).skills().values()
            if skill.root.parent == runner.cfg.skills_dir
            and skill.root.name.isidentifier()
            and (skill.root / "kernel.py").is_file()
        )
        licensing.set_use_intent(runner.store, "commercial")
        licensing.set_confirmed(runner.store, "weights-nc", DIGEST, True)
        monkeypatch.setattr(licensing, "kernel_refusals", _settings_unreadable)

        started = runner.start_kernel(frame_id, "project-domain")

        generation = runner.store.get_kernel_generation(started["generation_id"])
        assert generation["bootstrap"]["status"] == "active", generation["bootstrap"]
        kernel = _session_kernel(runner, frame_id)
        gates = _import(
            kernel,
            "import sys\n"
            "print(sorted(\n"
            "    name for name in ('_openai4s_skill_gate', '_openai4s_licence_gate')\n"
            "    if any(getattr(finder, name, False) for finder in sys.meta_path)\n"
            "))\n",
        )
        assert gates["stdout"].strip() == (
            "['_openai4s_licence_gate', '_openai4s_skill_gate']"
        ), gates
        for statement in (
            "from weights_nc.kernel import VALUE",
            "import plain_tools.kernel",
            f"import {runner.cfg.skills_dir.name}.{bundled}.kernel",
        ):
            refused = _refusal(kernel, statement)
            assert "is not available in this kernel" in refused, statement
            assert "the Skill licence gate failed when the kernel started" in refused
            assert "OSError: the settings could not be read" in refused
    finally:
        runner.close()
