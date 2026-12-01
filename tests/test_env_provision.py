"""G-16: the managed Python/R environments are built by one click, not a
copied terminal command.

Every build here runs through an injected ``popen`` that writes a fake prefix
and a fake log; no package manager, network or real conda root is touched.
"""

from __future__ import annotations

import io
import json
import os
import subprocess
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from openai4s.kernel import env_provision as ep
from openai4s.kernel.env_generations import EnvironmentStore, managed_build_argv


def _specs(tmp_path: Path) -> Path:
    specs = tmp_path / "specs"
    specs.mkdir()
    for name in ("python", "r"):
        (specs / f"{name}.yml").write_text(
            f"name: {name}\nchannels:\n  - conda-forge\n  - nodefaults\n"
            "dependencies:\n  - numpy\n",
            encoding="utf-8",
        )
    return specs


class _FakeProc:
    def __init__(self, returncode: int, pid: int = 0) -> None:
        self.returncode = returncode
        self.pid = pid or os.getpid() + 100000

    def wait(self, timeout=None):
        return self.returncode

    def poll(self):
        return self.returncode


def _popen(calls: list, *, fail: set[str] = frozenset(), output: bytes = b""):
    """A Popen stand-in: writes the prefix a real build would, or fails."""

    def popen(argv, *, cwd, stdout, stderr, stdin, env, start_new_session):
        calls.append({"argv": list(argv), "env": dict(env), "cwd": cwd})
        assert stderr is subprocess.STDOUT
        assert start_new_session is True
        prefix = Path(argv[argv.index("--prefix") + 1])
        name = prefix.parents[2].name
        stdout.write(output or f"solving {name}\n".encode())
        stdout.flush()
        if name in fail:
            stdout.write(
                b"CondaToSNonInteractiveError: Terms of Service have not been "
                b"accepted for the following channels\n"
            )
            stdout.flush()
            return _FakeProc(1)
        (prefix / "bin").mkdir(parents=True)
        (prefix / "bin" / ("Rscript" if name == "r" else "python")).write_text("")
        return _FakeProc(0)

    return popen


def _verify(prefix: Path, name: str):
    return str(prefix / "bin" / name), [f"{name}-pkg==1"]


def _provisioner(tmp_path, calls, **kwargs):
    kwargs.setdefault("popen", _popen(calls))
    return ep.Provisioner(
        tmp_path / "data",
        resolve_tool=lambda _p: ("/opt/fake/bin/micromamba", "path"),
        verify=_verify,
        specs=_specs(tmp_path),
        base_env={
            "PATH": "/usr/bin",
            "HOME": "/home/someone",
            "OPENAI4S_LLM_API_KEY": "sk-must-not-leak",
            "AWS_SECRET_ACCESS_KEY": "nope",
        },
        **kwargs,
    )


def test_one_click_builds_python_and_r_and_moves_their_pointers(tmp_path):
    calls: list = []
    provisioner = _provisioner(tmp_path, calls)
    assert provisioner.status()["state"] == ep.IDLE

    started = provisioner.start()
    assert started["environments"] == ["python", "r"]
    assert provisioner.wait(10)

    status = provisioner.status()
    assert status["state"] == ep.SUCCEEDED, status
    assert status["tool"] == "micromamba"
    store = EnvironmentStore(tmp_path / "data" / "environments")
    for name in ("python", "r"):
        result = status["results"][name]
        assert result["state"] == ep.READY
        assert result["generation_id"] == store.current_id(name)
    # The same argv the CLI's `env apply` uses, against a staged spec.
    argv = calls[0]["argv"]
    assert argv[:5] == [
        "/opt/fake/bin/micromamba",
        "env",
        "create",
        "--yes",
        "--prefix",
    ]
    assert argv == managed_build_argv(argv[0], argv[5], argv[7])
    # The package manager's own output is the log the status tails.
    assert any("solving python" in line for line in status["log_tail"])


def test_a_finished_job_is_still_reported_after_a_restart(tmp_path):
    calls: list = []
    first = _provisioner(tmp_path, calls)
    first.start(["r"])
    assert first.wait(10)
    # A new object for the same data directory is what a restarted daemon has.
    second = ep.Provisioner(tmp_path / "data")
    status = second.status()
    assert status["state"] == ep.SUCCEEDED
    assert status["environments"] == ["r"]
    assert status["results"]["r"]["state"] == ep.READY


def test_failure_names_the_failing_command_tail_and_leaves_current_intact(tmp_path):
    calls: list = []
    provisioner = _provisioner(tmp_path, calls, popen=_popen(calls, fail={"python"}))
    provisioner.start()
    assert provisioner.wait(10)
    status = provisioner.status()
    assert status["state"] == ep.FAILED
    assert status["error_code"] == ep.ERR_BUILD
    assert status["error"].startswith("python:")
    assert any("CondaToSNonInteractiveError" in line for line in status["error_tail"])
    assert status["results"]["python"]["state"] == "failed"
    # One environment failing does not stop the other from being built.
    assert status["results"]["r"]["state"] == ep.READY
    store = EnvironmentStore(tmp_path / "data" / "environments")
    assert store.current_id("python") is None
    # Retry is the same start, and it is allowed once the job has ended.
    provisioner._popen = _popen(calls)
    provisioner.start(["python"])
    assert provisioner.wait(10)
    assert provisioner.status()["state"] == ep.SUCCEEDED


def test_a_running_record_without_a_live_job_reads_as_interrupted(tmp_path):
    home = tmp_path / "data" / "env-provision"
    home.mkdir(parents=True)
    (home / "state.json").write_text(
        json.dumps(
            {
                "job_id": "prov-x",
                "state": "running",
                "environments": ["python", "r"],
                "results": {"python": {"state": "ready"}, "r": {"state": "building"}},
                "current": "r",
            }
        ),
        encoding="utf-8",
    )
    status = ep.Provisioner(tmp_path / "data").status()
    assert status["state"] == ep.INTERRUPTED
    assert status["error_code"] == ep.ERR_INTERRUPTED
    assert status["current"] is None
    assert status["results"]["python"]["state"] == "ready"
    assert status["results"]["r"]["state"] == "failed"
    # ...and the reconciliation is written down, not recomputed forever.
    assert json.loads((home / "state.json").read_text())["state"] == ep.INTERRUPTED


def test_a_second_start_while_running_is_refused(tmp_path):
    calls: list = []
    release = threading.Event()
    inner = _popen(calls)

    class _Blocking(_FakeProc):
        def wait(self, timeout=None):
            release.wait(10)
            return 0

    def popen(argv, **kwargs):
        inner(argv, **kwargs)
        return _Blocking(0)

    provisioner = _provisioner(tmp_path, calls, popen=popen)
    provisioner.start(["python"])
    try:
        with pytest.raises(ep.ProvisionBusy):
            provisioner.start(["r"])
        # A separate object (another request, same data dir) sees the lock too.
        other = ep.Provisioner(tmp_path / "data")
        assert other.status()["state"] == ep.RUNNING
        with pytest.raises(ep.ProvisionBusy):
            other.start(["r"])
    finally:
        release.set()
        assert provisioner.wait(10)
    assert provisioner.status()["state"] == ep.SUCCEEDED


def test_only_the_standard_pair_can_be_requested(tmp_path):
    provisioner = _provisioner(tmp_path, [])
    with pytest.raises(ep.ProvisionRefused):
        provisioner.start(["struct"])
    with pytest.raises(ep.ProvisionRefused):
        provisioner.start(["../python"])


def test_no_package_manager_is_a_clear_failure(tmp_path):
    def none(_p):
        raise ep.ToolUnavailable("no conda, mamba or micromamba was found on PATH")

    provisioner = ep.Provisioner(
        tmp_path / "data", resolve_tool=none, specs=_specs(tmp_path)
    )
    provisioner.start()
    assert provisioner.wait(10)
    status = provisioner.status()
    assert status["state"] == ep.FAILED
    assert status["error_code"] == ep.ERR_NO_TOOL
    assert "PATH" in status["error"]
    # Nothing was built, so no environment is left reading "waiting".
    assert {r["state"] for r in status["results"].values()} == {"failed"}


def test_build_environment_carries_network_settings_and_no_daemon_secrets(tmp_path):
    calls: list = []
    settings = {
        ep.SETTING_PROXY: "http://proxy.example.test:3128",
        ep.SETTING_CHANNEL_ALIAS: "https://mirror.example.test/conda",
        ep.SETTING_PYPI_INDEX: "https://mirror.example.test/pypi/simple",
    }
    provisioner = _provisioner(tmp_path, calls, settings=settings.get)
    provisioner.start(["python"])
    assert provisioner.wait(10)
    env = calls[0]["env"]
    assert env["HTTPS_PROXY"] == env["http_proxy"] == "http://proxy.example.test:3128"
    assert env["CONDA_CHANNEL_ALIAS"] == "https://mirror.example.test/conda"
    assert env["MAMBA_CHANNEL_ALIAS"] == "https://mirror.example.test/conda"
    assert env["PIP_INDEX_URL"] == "https://mirror.example.test/pypi/simple"
    assert "OPENAI4S_LLM_API_KEY" not in env
    assert "AWS_SECRET_ACCESS_KEY" not in env
    # micromamba's package cache lives in the data dir, not the user's home.
    assert env["MAMBA_ROOT_PREFIX"] == str(tmp_path / "data" / "micromamba")


def test_credentialed_or_odd_urls_are_not_exported():
    settings = {
        ep.SETTING_PROXY: "http://user:pw@proxy.example.test:3128",
        ep.SETTING_CHANNEL_ALIAS: "ftp://mirror.example.test",
        ep.SETTING_PYPI_INDEX: "not a url",
    }
    env = ep.build_environment({"PATH": "/usr/bin"}, settings.get)
    assert "HTTPS_PROXY" not in env
    assert "CONDA_CHANNEL_ALIAS" not in env
    assert "PIP_INDEX_URL" not in env


def test_log_tail_hides_the_data_dir(tmp_path):
    calls: list = []
    marker = str(tmp_path / "data") + "/environments/python"
    provisioner = _provisioner(
        tmp_path, calls, popen=_popen(calls, output=f"writing {marker}\n".encode())
    )
    provisioner.start(["python"])
    assert provisioner.wait(10)
    joined = "\n".join(provisioner.status()["log_tail"])
    assert str(tmp_path) not in joined
    assert "<data_dir>/environments/python" in joined


def test_auto_provision_needs_the_flag_and_runs_once(tmp_path, monkeypatch):
    started: list = []

    def fake_start(self, names=None, *, repair=False, origin="user"):
        started.append((tuple(names or ()), origin))
        self.home.mkdir(parents=True, exist_ok=True)
        self.state_path.write_text("{}", encoding="utf-8")
        return {}

    monkeypatch.setattr(ep.Provisioner, "start", fake_start)
    monkeypatch.setattr(ep, "_PROVISIONERS", {})
    data = tmp_path / "data"
    monkeypatch.delenv(ep.AUTO_PROVISION_ENV, raising=False)
    assert ep.auto_provision_at_start(data) is False
    monkeypatch.setenv(ep.AUTO_PROVISION_ENV, "1")
    # The suite's own pin: with daemon-started builds off, the flag alone
    # starts nothing and leaves no record behind.
    assert ep.auto_provision_at_start(data) is False
    assert not (data / "env-provision").exists()
    monkeypatch.delenv(ep.DAEMON_BUILDS_ENV)
    assert ep.auto_provision_at_start(data) is True
    assert started == [(("python", "r"), "auto")]
    # A recorded job (finished, failed or running) is never auto-restarted.
    assert ep.auto_provision_at_start(data) is False
    assert len(started) == 1


# --- routes -----------------------------------------------------------------


class _Handler:
    def __init__(self, body=None, identity=None):
        self.sent = None
        self._body_value = body
        if identity is not None:
            self._team_identity = identity

    def _json(self, payload, code=200):
        self.sent = (code, payload)

    def _body(self):
        return self._body_value or {}


@pytest.mark.stubbed_backend
def test_routes_report_and_start_the_job(tmp_path, monkeypatch):
    from openai4s.server import env_provision_routes

    calls: list = []
    provisioner = _provisioner(tmp_path, calls)
    monkeypatch.setattr(
        env_provision_routes, "_provisioner", lambda cfg, store: provisioner
    )
    # The suite pins daemon-started builds off; this one has an injected runner.
    monkeypatch.delenv(ep.DAEMON_BUILDS_ENV)
    cfg = SimpleNamespace(data_dir=tmp_path / "data")

    handler = _Handler()
    assert env_provision_routes.handle(
        handler, "GET", "/environments/provision", {}, store=None, cfg=cfg
    )
    assert handler.sent[0] == 200 and handler.sent[1]["state"] == ep.IDLE

    handler = _Handler({"environments": ["r"]})
    assert env_provision_routes.handle(
        handler, "POST", "/environments/provision", {}, store=None, cfg=cfg
    )
    assert handler.sent[0] == 202
    assert handler.sent[1]["environments"] == ["r"]
    assert provisioner.wait(10)

    handler = _Handler({"environments": ["struct"]})
    env_provision_routes.handle(
        handler, "POST", "/environments/provision", {}, store=None, cfg=cfg
    )
    assert handler.sent[0] == 400

    handler = _Handler({"environments": "python"})
    env_provision_routes.handle(
        handler, "POST", "/environments/provision", {}, store=None, cfg=cfg
    )
    assert handler.sent[0] == 400

    assert not env_provision_routes.handle(
        _Handler(), "GET", "/environments", {}, store=None, cfg=cfg
    )


def test_a_team_member_cannot_start_a_build(tmp_path, monkeypatch):
    from openai4s.server import env_provision_routes, team_policy

    assert team_policy.is_admin_only_surface("POST", "/environments/provision")
    assert not team_policy.is_admin_only_surface("GET", "/environments/provision")
    monkeypatch.setattr(team_policy, "enabled", lambda handler: True)
    monkeypatch.setattr(team_policy, "is_admin", lambda handler: False)
    handler = _Handler({})
    env_provision_routes.handle(
        handler,
        "POST",
        "/environments/provision",
        {},
        store=None,
        cfg=SimpleNamespace(data_dir=tmp_path / "data"),
    )
    assert handler.sent[0] == 403
    assert handler.sent[1]["code"] == "admin_only"
    assert not (tmp_path / "data" / "env-provision").exists()


def test_the_switch_refuses_a_build_before_anything_is_touched(tmp_path, monkeypatch):
    """`OPENAI4S_ENV_PROVISION=off`: the POST is refused, the read still works."""
    from openai4s.server import env_provision_routes

    calls: list = []
    provisioner = _provisioner(tmp_path, calls)
    monkeypatch.setattr(
        env_provision_routes, "_provisioner", lambda cfg, store: provisioner
    )
    cfg = SimpleNamespace(data_dir=tmp_path / "data")

    for value in ("off", "0", "false", "OFF"):
        monkeypatch.setenv(ep.DAEMON_BUILDS_ENV, value)
        handler = _Handler({"environments": ["r"]})
        assert env_provision_routes.handle(
            handler, "POST", "/environments/provision", {}, store=None, cfg=cfg
        )
        assert handler.sent[0] == 403, value
        assert handler.sent[1]["code"] == "provision_disabled"
        assert "openai4s setup" in handler.sent[1]["error"]
    assert calls == []
    assert not provisioner.has_record()

    handler = _Handler()
    env_provision_routes.handle(
        handler, "GET", "/environments/provision", {}, store=None, cfg=cfg
    )
    assert handler.sent[0] == 200 and handler.sent[1]["state"] == ep.IDLE


def test_driving_the_whole_surface_starts_no_build(tmp_path, monkeypatch):
    """The response-contract prober POSTs to every route. This one answered by
    running the real package manager: about a thousand packages downloaded
    into the machine's cache per capture, and a temp dir the capture could not
    remove. The drive must refuse it whatever the caller's environment says,
    and hand that environment back unchanged."""
    from openai4s.config import Config, LLMConfig
    from openai4s.server import contract
    from openai4s.server import gateway as gateway_mod
    from openai4s.server import response_capture

    class _Hub:
        def emitter(self, root_frame_id):
            return lambda event: None

        def broadcast(self, root_frame_id, event):
            return None

        def has_subscriber(self, root_frame_id):
            return False

        def drop_frame(self, root_frame_id):
            return None

    started: list = []

    class _NoBuild(ep.Provisioner):
        def start(self, *args, **kwargs):
            started.append((args, kwargs))
            raise AssertionError("the drive started an environment build")

    monkeypatch.setattr(ep, "Provisioner", _NoBuild)
    monkeypatch.setattr(ep, "_PROVISIONERS", {})
    route = r"/environments/provision"
    assert route in contract.http_routes()
    monkeypatch.setattr(contract, "http_routes", lambda: {route})
    monkeypatch.setattr(
        response_capture, "_drive_seeded_downloads", lambda *args, **kwargs: None
    )
    monkeypatch.setattr(
        response_capture, "_drive_environment_states", lambda *args, **kwargs: None
    )
    # A caller that has builds on: the drive may not rely on the suite's pin.
    monkeypatch.setenv(ep.DAEMON_BUILDS_ENV, "on")

    config = Config(
        data_dir=tmp_path, llm=LLMConfig(provider="deepseek", api_key="test-key")
    )
    recorder = response_capture.Recorder()
    with response_capture.drive_process_config(config):
        runner = gateway_mod.SessionRunner(config, _Hub(), start_idle_sweeper=False)
        try:
            response_capture.drive_all_routes(
                recorder, gateway_mod.make_handler, config, runner
            )
        finally:
            runner.close()

    assert started == []
    assert recorder.drive_failures == {}
    assert not (tmp_path / "env-provision").exists()
    assert not (tmp_path / "environments").exists()
    statuses = {
        status
        for key, record in recorder.contracts().items()
        if key.startswith("POST ")
        for status in record["statuses"]
    }
    assert 403 in statuses and 202 not in statuses, statuses
    assert os.environ[ep.DAEMON_BUILDS_ENV] == "on"


def test_shipped_specs_never_take_the_defaults_channel():
    for spec in sorted(ep.specs_dir().glob("*.yml")):
        text = spec.read_text("utf-8")
        channels = text.split("channels:", 1)[1].split("dependencies:", 1)[0]
        entries = [
            line.strip()[2:].strip()
            for line in channels.splitlines()
            if line.strip().startswith("- ")
        ]
        assert "nodefaults" in entries, spec.name
        assert "defaults" not in entries, spec.name


def test_gateway_dispatches_the_provision_route(tmp_path, monkeypatch):
    """The route module is reached through the real handler chain."""
    from openai4s.config import Config, LLMConfig
    from openai4s.server import gateway as gateway_mod
    from openai4s.server import local_auth

    class _Hub:
        def emitter(self, root_frame_id):
            return lambda event: None

        def broadcast(self, root_frame_id, event):
            return None

    cfg = Config(
        data_dir=tmp_path,
        llm=LLMConfig(provider="deepseek", api_key="test-key"),
        max_turns=1,
    )
    runner = gateway_mod.SessionRunner(cfg, _Hub())
    handler_class = gateway_mod.make_handler(cfg, _Hub(), runner)
    token = local_auth.read_token(tmp_path) or ""
    handler = object.__new__(handler_class)
    handler._correlation_id = "req-1"
    sent: dict = {}
    handler._send = lambda code, payload, ctype, extra=None, security=None: sent.update(
        code=code, body=json.loads(payload.decode("utf-8"))
    )
    handler.command = "GET"
    handler.path = "/api/v1/environments/provision"
    handler.headers = {"Content-Length": "0", local_auth.TOKEN_HEADER: token}
    handler.rfile = io.BytesIO(b"")
    handler._route("GET")
    assert sent["code"] == 200, sent
    assert sent["body"]["state"] == ep.IDLE
    assert "data_dir" not in json.dumps(sent["body"])


def test_the_managed_python_spec_carries_the_common_baseline():
    """G-24: requests, biopython, plotly, h5py, pyarrow, networkx and the rest
    of the kernel's common baseline were missing ("11 of 34 installed"). The
    managed `python` generation is now the default kernel (G-23), so its
    spec must carry every one of them -- and readiness then requires them."""
    from openai4s import pkgscan
    from openai4s.kernel.preinstall import CORE_PACKAGES
    from openai4s.kernel.readiness import load_standard_profile_requirements

    required = set(load_standard_profile_requirements()["python"])
    named_by_the_finding = {
        "sympy",
        "networkx",
        "biopython",
        "requests",
        "httpx",
        "beautifulsoup4",
        "lxml",
        "tabulate",
        "tqdm",
        "plotly",
        "h5py",
        "pyarrow",
        "regex",
    }
    baseline = {pkgscan.normalize_pkg(name) for name, _module in CORE_PACKAGES}
    wanted = {pkgscan.normalize_pkg(name) for name in named_by_the_finding} | baseline
    assert sorted(wanted - required) == []
