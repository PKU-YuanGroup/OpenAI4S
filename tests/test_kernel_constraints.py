"""The model is told what a Cell cannot do here, instead of finding out.

A model that needed a missing R package spent a session installing into a
read-only environment, creating library directories under $HOME, reading
~/.condarc and scanning local ports for a proxy. The sandbox refused every
attempt; nothing the model could read had said it would.
"""

from __future__ import annotations

from pathlib import Path

from openai4s.kernel.constraints import expected_posture, kernel_constraints_note

_SANDBOXED = {"mode": "auto", "backend": "macOS Seatbelt", "raw_network": False}


def test_a_sandboxed_kernel_is_described_by_its_real_limits():
    note = kernel_constraints_note(posture=_SANDBOXED)
    assert note.startswith("Kernel environment")
    assert "macOS Seatbelt) with direct network blocked" in note
    assert "install.packages()" in note and "pip install" in note
    assert "do not retry them or look for a proxy" in note
    assert "web_fetch" in note and "web_download" in note
    assert "do not install into an existing environment" in note
    assert "env_setup / host.env.create" in note
    assert "only the session workspace" in note
    assert "Do not probe the machine" in note


def test_without_a_sandbox_the_note_does_not_claim_one():
    note = kernel_constraints_note(
        posture={"mode": "off", "backend": None, "raw_network": False}
    )
    assert "direct network blocked" not in note
    assert "without an OS sandbox" in note
    raw = kernel_constraints_note(
        posture={"mode": "auto", "backend": "bubblewrap", "raw_network": True}
    )
    assert "OPENAI4S_KERNEL_ALLOW_RAW_NETWORK is set" in raw


def test_the_posture_reads_configuration_without_running_anything(monkeypatch):
    from openai4s.security import sandbox

    monkeypatch.setattr(sandbox, "_failed_self_tests", {})
    seen: list[str] = []

    def which(name):
        seen.append(name)
        return f"/usr/bin/{name}"

    monkeypatch.delenv("OPENAI4S_KERNEL_SANDBOX", raising=False)
    monkeypatch.delenv("OPENAI4S_KERNEL_ALLOW_RAW_NETWORK", raising=False)
    assert expected_posture(platform="linux", which=which) == {
        "mode": "auto",
        "backend": "bubblewrap",
        "raw_network": False,
        "isolated": False,
        "self_test_passed": None,
    }
    assert expected_posture(platform="darwin", which=which)["backend"] == (
        "macOS Seatbelt"
    )
    assert expected_posture(platform="darwin", which=lambda _n: None)["backend"] is None
    monkeypatch.setenv("OPENAI4S_KERNEL_SANDBOX", "off")
    assert expected_posture(platform="linux", which=which)["backend"] is None
    assert seen == ["bwrap", "sandbox-exec"]


def test_the_posture_follows_the_last_self_test_this_process_ran(monkeypatch):
    """A tool that is installed and fails gives the next kernel no sandbox.

    The note, the Web networking paragraph and the install hint all read
    ``backend`` as "Cells are sandboxed", so it has to be gone here.
    """

    from openai4s.security import sandbox

    monkeypatch.delenv("OPENAI4S_KERNEL_SANDBOX", raising=False)
    monkeypatch.delenv("OPENAI4S_KERNEL_ALLOW_RAW_NETWORK", raising=False)
    monkeypatch.delenv("OPENAI4S_TEAM_MODE", raising=False)
    tool = ("bubblewrap", "/usr/bin/bwrap", False)

    def posture():
        return expected_posture(platform="linux", which=lambda name: f"/usr/bin/{name}")

    monkeypatch.setattr(sandbox, "_failed_self_tests", {})
    monkeypatch.setattr(sandbox, "_self_test_outcomes", {(*tool, False): True})
    assert (posture()["backend"], posture()["self_test_passed"]) == ("bubblewrap", True)
    # A team kernel's self-test proves more, so this one says nothing of it.
    monkeypatch.setenv("OPENAI4S_TEAM_MODE", "1")
    assert posture()["self_test_passed"] is None
    monkeypatch.delenv("OPENAI4S_TEAM_MODE")

    failed = {(*tool, False): False}
    for remembered, outcomes in (({}, failed), ({tool: "not permitted"}, {})):
        monkeypatch.setattr(sandbox, "_failed_self_tests", remembered)
        monkeypatch.setattr(sandbox, "_self_test_outcomes", outcomes)
        assert (posture()["backend"], posture()["self_test_passed"]) == (None, False)


def test_a_setting_the_kernel_refuses_is_reported_as_invalid(monkeypatch):
    def which(name):
        return f"/usr/bin/{name}"

    for name, value in (
        ("OPENAI4S_KERNEL_SANDBOX", "strict"),
        ("OPENAI4S_KERNEL_ALLOW_RAW_NETWORK", "maybe"),
    ):
        monkeypatch.delenv("OPENAI4S_KERNEL_SANDBOX", raising=False)
        monkeypatch.setenv(name, value)
        assert expected_posture(platform="linux", which=which) == {
            "mode": "invalid",
            "backend": None,
            "raw_network": False,
            "isolated": False,
            "self_test_passed": None,
        }


def test_interpreters_are_named_with_home_written_as_tilde(monkeypatch):
    import openai4s.kernel.constraints as constraints
    import openai4s.kernel.r_kernel as r_kernel

    home = str(Path.home())
    monkeypatch.setattr(
        r_kernel,
        "resolve_r_interpreter",
        lambda _env=None: f"{home}/miniconda3/envs/r-mini/bin/Rscript",
    )
    monkeypatch.setattr(
        constraints.shutil, "which", lambda name: "/opt/homebrew/bin/Rscript"
    )
    note = kernel_constraints_note(posture=_SANDBOXED)
    assert "```r cells run on ~/miniconda3/envs/r-mini/bin/Rscript" in note
    assert "a different R is on PATH at /opt/homebrew/bin/Rscript" in note
    assert home not in note
    assert "```python cells run on" in note


def _observation(monkeypatch, posture, **result):
    import openai4s.kernel.constraints as constraints
    from openai4s.agent.runtime import format_observation

    monkeypatch.setattr(constraints, "expected_posture", lambda **_k: posture)
    return format_observation(result)


def test_a_cell_install_the_sandbox_refused_says_so(monkeypatch):
    pip = _observation(
        monkeypatch,
        _SANDBOXED,
        stdout="Collecting lifelines\n",
        stderr=(
            "WARNING: Retrying ... Failed to establish a new connection: "
            "[Errno 1] Operation not permitted\nERROR: Could not install "
            "packages due to an OSError"
        ),
    )
    assert "[system] Installing packages from a Cell is refused here" in pip
    assert "env_setup / host.env.create" in pip

    r = _observation(
        monkeypatch,
        _SANDBOXED,
        stderr=(
            'Warning in install.packages("survival") :\n  \'lib = '
            '"/opt/conda/envs/r-mini/lib/R/library"\' is not writable'
        ),
    )
    assert "Installing packages from a Cell is refused here" in r


def test_the_install_hint_stays_out_of_ordinary_output(monkeypatch):
    unsandboxed = {"mode": "off", "backend": None, "raw_network": False}
    refused = {
        "stderr": "ERROR: Could not install packages due to an OSError: "
        "[Errno 1] Operation not permitted"
    }
    assert "refused here" not in _observation(monkeypatch, unsandboxed, **refused)
    raw = {"mode": "auto", "backend": "bubblewrap", "raw_network": True}
    assert "refused here" not in _observation(monkeypatch, raw, **refused)
    # Mentioning pip is not an install the sandbox refused.
    plain = _observation(
        monkeypatch, _SANDBOXED, stdout="run `pip install lifelines` to reproduce"
    )
    assert "refused here" not in plain


def test_the_web_session_prompt_carries_the_note(tmp_path):
    from openai4s.config import Config, LLMConfig
    from openai4s.server.gateway import SessionRunner, SessionState

    class _Hub:
        def broadcast(self, *_args):
            return None

        def emitter(self, _root):
            return lambda _event: None

    runner = SessionRunner(
        Config(data_dir=tmp_path, llm=LLMConfig(provider="deepseek", api_key="test")),
        _Hub(),
        start_idle_sweeper=False,
    )
    frame_id = runner.store.new_frame(kind="turn", project_id="science", status="ready")
    state = SessionState(frame_id, "science", runner.workspace_for(frame_id))
    runner._seed_messages(state)
    system = state.messages[0]["content"]
    assert (
        "Kernel environment (the limits Cells and host.bash run under here)" in system
    )
    # The prompt no longer promises an open network to host.bash or raw Python.
    assert "networking is on" not in system
    assert "curl/wget/git/pip all work" not in system
    runner.store.close()


# --- CHAT-9: the local capability line ---------------------------------------


def test_the_capability_line_states_gpu_and_missing_packages():
    """A greeting promised AlphaFold2, DiffDock, MD, RFdiffusion and Scanpy on
    a machine with no GPU and without those packages."""
    from openai4s.prompts import local_capability_note

    note = local_capability_note(
        gpu={"available": False},
        packages=("base", {"numpy", "pandas", "scipy", "matplotlib"}),
    )
    assert note.startswith("Local capability: this machine has no NVIDIA GPU")
    assert "structure prediction, docking, MD, protein design" in note
    assert "Python kernel `base` has: numpy, pandas, scipy, matplotlib;" in note
    assert "scanpy" in note.split("missing:")[1]
    # One short line (~50-100 tokens), not a package inventory.
    assert "\n" not in note and len(note) < 600

    ready = local_capability_note(
        gpu={"available": True, "gpu_name": "NVIDIA A100"},
        packages=("science", {"scanpy", "torch"}),
    )
    assert "has an NVIDIA GPU (NVIDIA A100)." in ready
    assert "no NVIDIA GPU" not in ready


def test_the_capability_line_probes_the_gpu_once_per_process(monkeypatch):
    from openai4s import prompts
    from openai4s.host import accelerators

    probes = []

    class _Probe:
        def legacy_web_status(self):
            probes.append(1)
            return {"available": False}

    monkeypatch.setattr(prompts, "_LOCAL_GPU", [])
    monkeypatch.setattr(accelerators, "LocalAcceleratorService", _Probe)
    for _ in range(3):
        assert "no NVIDIA GPU" in prompts.local_capability_note(packages=("b", set()))
    assert probes == [1]


def test_web_and_cli_prompts_carry_the_capability_line(tmp_path, monkeypatch):
    from openai4s import prompts
    from openai4s.agent import Agent
    from openai4s.config import Config, LLMConfig
    from openai4s.server.gateway import SessionRunner, SessionState

    monkeypatch.setattr(prompts, "_LOCAL_GPU", [{"available": False}])

    class _Hub:
        def broadcast(self, *_args):
            return None

        def emitter(self, _root):
            return lambda _event: None

    runner = SessionRunner(
        Config(data_dir=tmp_path, llm=LLMConfig(provider="deepseek", api_key="test")),
        _Hub(),
        start_idle_sweeper=False,
    )
    try:
        frame_id = runner.store.new_frame(kind="turn", project_id="p", status="ready")
        state = SessionState(frame_id, "p", runner.workspace_for(frame_id))
        runner._seed_messages(state)
        web = state.messages[0]["content"]
    finally:
        runner.store.close()
    assert "Local capability: this machine has no NVIDIA GPU" in web

    cli = Agent(use_skills=False, allow_delegate=False)._system_prompt()
    assert "Local capability: this machine has no NVIDIA GPU" in cli
