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
