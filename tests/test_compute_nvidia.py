"""Offline unit tests for the NVIDIA byoc compute provider.

These exercise the provider shim (skills/remote-compute-nvidia/provider.py) and
the host-side discovery path WITHOUT Docker, a GPU, or any network: every
`docker` invocation is intercepted by a fake subprocess layer, so the whole
suite runs on a laptop CI runner. What we assert:

  * the provider is discoverable (provider.json → id "nvidia")
  * both forms (hosted / self_hosted) build the right `docker run` argv
  * exec injects the endpoint + key env the job's run.sh reads
  * docker stderr maps onto the right structured ByocError kind
  * credentials never leak into a stdout/stderr tail (token scrub)
  * terminate is idempotent on an already-gone container
  * a container that was removed or stopped is told from one that is running,
    and through the manager and the real helper the next job gets a new one
  * env secret scrubbing: baseline before provider import (oneshot + repl),
    provider-declared prefixes in the prologue, operational vars surviving
"""

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from openai4s.compute.manager import (
    ComputeError,
    ComputeManager,
    _discover_providers,
)
from openai4s_compute_provider import ByocError

_REPO = Path(__file__).resolve().parent.parent
_PROVIDER_DIR = _REPO / "skills" / "remote-compute-nvidia"
_HELPER_MAIN = _REPO / "openai4s_compute_provider" / "__main__.py"


def _load_provider_module():
    """Import the provider.py the same way the confined loader does — by file
    location, so the on-disk skill is what's under test."""
    # the base package it imports must be importable
    import openai4s_compute_provider  # noqa: F401

    spec = importlib.util.spec_from_file_location(
        "nvidia_provider_under_test", _PROVIDER_DIR / "provider.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _FakeCompleted:
    def __init__(self, returncode=0, stdout=b"", stderr=b""):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


@pytest.fixture
def provider(monkeypatch):
    """A NvidiaProvider whose `docker version` probe passes, with a recorder
    capturing every `docker` argv the provider shells out to."""
    mod = _load_provider_module()
    calls: list[list[str]] = []
    scripted: dict[str, _FakeCompleted] = {}

    def fake_run(argv, **kw):
        calls.append(list(argv))
        # `docker version` is the availability probe — always succeed.
        if argv[:2] == ["docker", "version"]:
            return _FakeCompleted(0, b"Docker version 27.0\n")
        key = argv[1] if len(argv) > 1 else ""
        return scripted.get(key, _FakeCompleted(0, b"cid-deadbeef\n"))

    monkeypatch.setattr(subprocess, "run", fake_run)
    p = mod.NvidiaProvider(repl=False)
    p.import_and_patch()  # verifies docker present (mocked)
    return p, mod, calls, scripted


# --- discovery -----------------------------------------------------------


def test_nvidia_provider_is_discoverable():
    provs = _discover_providers(_REPO / "skills")
    assert "nvidia" in provs
    meta = provs["nvidia"]["meta"]
    assert meta["id"] == "nvidia"
    assert "NGC_API_KEY" in meta["secret_env"]
    assert "NVIDIA_API_KEY" in meta["secret_env"]


# --- create: two forms ---------------------------------------------------


def test_create_self_hosted_builds_gpu_run(provider):
    p, _mod, calls, _scripted = provider
    p.apply_auth({"NGC_API_KEY": "nvapi-secretkey12345"})
    cid = p.create_sandbox(
        {"mode": "self_hosted", "image": "nvcr.io/nim/meta/esmfold2:1.0.0"},
        install_id="inst-1",
    )
    assert cid == "cid-deadbeef"
    run = next(c for c in calls if c[:2] == ["docker", "run"])
    assert "--gpus" in run and "all" in run
    assert "nvcr.io/nim/meta/esmfold2:1.0.0" in run
    # ownership label stamped
    assert any(a == "openai4s-install-id=inst-1" for a in run)
    # NGC login happened before run
    assert any(c[:2] == ["docker", "login"] for c in calls)


def test_create_hosted_builds_keepalive_no_gpu(provider):
    p, mod, calls, _scripted = provider
    p.apply_auth({"NVIDIA_API_KEY": "nvapi-hostedkey6789"})
    cid = p.create_sandbox({"mode": "hosted"}, install_id="inst-2")
    assert cid == "cid-deadbeef"
    run = next(c for c in calls if c[:2] == ["docker", "run"])
    assert "--gpus" not in run  # hosted needs no local GPU
    assert mod.HOSTED_KEEPALIVE_IMAGE in run
    assert "infinity" in run


def test_create_rejects_bad_mode(provider):
    p, mod, _calls, _scripted = provider
    with pytest.raises(mod.ByocError) as ei:
        p.create_sandbox({"mode": "quantum"}, install_id="inst-3")
    assert ei.value.kind == "invalid_request"


def test_self_hosted_requires_image(provider):
    p, mod, _calls, _scripted = provider
    with pytest.raises(mod.ByocError) as ei:
        p.create_sandbox({"mode": "self_hosted"}, install_id="inst-4")
    assert ei.value.kind == "invalid_request"


# --- exec: env injection -------------------------------------------------


def test_exec_injects_hosted_endpoint_and_key(provider, monkeypatch):
    p, mod, _calls, _scripted = provider
    p.apply_auth({"NVIDIA_API_KEY": "nvapi-execkeyABCDEF"})
    p._mode = "hosted"

    captured = {}

    class _FakeProc:
        stdin = None
        stdout = None
        stderr = None

        def wait(self):
            return 0

    def fake_popen(argv, **kw):
        captured["argv"] = argv
        return _FakeProc()

    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    p.exec("cid-x", ["bash", "run.sh"])
    argv = captured["argv"]
    joined = " ".join(argv)
    assert f"OPENAI4S_NIM_URL={mod.HOSTED_URL}" in joined
    assert f"OPENAI4S_NIM_HEALTH={mod.HEALTH_PATH}" in joined
    assert "NVIDIA_API_KEY=nvapi-execkeyABCDEF" in joined


def test_exec_self_hosted_uses_localhost(provider, monkeypatch):
    p, mod, _calls, _scripted = provider
    p._mode = "self_hosted"

    class _FakeProc:
        stdin = None
        stdout = None
        stderr = None

        def wait(self):
            return 0

    captured = {}
    monkeypatch.setattr(
        subprocess,
        "Popen",
        lambda argv, **kw: (captured.__setitem__("argv", argv), _FakeProc())[1],
    )
    p.exec("cid-y", ["bash", "run.sh"])
    joined = " ".join(captured["argv"])
    assert f"OPENAI4S_NIM_URL={mod.SELF_HOSTED_URL}" in joined
    # self-hosted must NOT inject the hosted API key
    assert "NVIDIA_API_KEY" not in joined


# --- error mapping -------------------------------------------------------


@pytest.mark.parametrize(
    "stderr,kind",
    [
        ("Error: No such container: cid-x", "not_found"),
        ("unauthorized: authentication required", "unauthorized"),
        (
            "docker: could not select device driver with capabilities: [[gpu]]",
            "provider_degraded",
        ),
        ("toomanyrequests: too many requests to nvcr.io", "rate_limited"),
        ("some unexpected docker failure", "transient"),
    ],
)
def test_error_output_mapping(provider, stderr, kind):
    p, _mod, _calls, _scripted = provider
    err = p._map_err_output(stderr)
    assert err.kind == kind


# --- token scrub ---------------------------------------------------------


def test_token_scrub_redacts_keys(provider):
    p, _mod, _calls, _scripted = provider
    text = "logged in with nvapi-abc123DEF456ghi and " "nvcf-XYZ789tokenvalue here"
    scrubbed = p.token_scrub_regex.sub("[redacted]", text)
    assert "nvapi-abc123DEF456ghi" not in scrubbed
    assert "nvcf-XYZ789tokenvalue" not in scrubbed
    assert scrubbed.count("[redacted]") == 2


# --- terminate idempotency ----------------------------------------------


def test_terminate_idempotent_on_missing(provider):
    p, _mod, calls, scripted = provider
    # scripted `docker rm` returns a not-found stderr
    scripted["rm"] = _FakeCompleted(1, b"", b"Error: No such container: cid-gone")
    # must NOT raise — terminate swallows not_found
    p.terminate("cid-gone")
    assert any(c[:2] == ["docker", "rm"] for c in calls)


def test_read_owner_returns_none_when_missing(provider):
    p, _mod, _calls, scripted = provider
    scripted["inspect"] = _FakeCompleted(1, b"", b"Error: No such object: cid-gone")
    assert p.read_owner("cid-gone") is None


# --- a container that does not run, or is not there ---------------------- #


@pytest.mark.parametrize(
    "docker, state",
    [
        (_FakeCompleted(0, b"true\n"), "running"),
        (_FakeCompleted(0, b"false\n"), "stopped"),
        # Whatever else it says, it does not say that the container has stopped.
        (_FakeCompleted(0, b""), "running"),
        (_FakeCompleted(0, b"<no value>\n"), "running"),
    ],
)
def test_docker_says_whether_a_container_runs(provider, docker, state):
    """Taken for stopped while it runs, it would be left running beside a new one."""
    p, _mod, calls, scripted = provider
    scripted["inspect"] = docker
    assert p.sandbox_state("cid") == state
    assert calls[-1] == ["docker", "inspect", "-f", "{{.State.Running}}", "cid"]


@pytest.mark.parametrize(
    "docker_says, kind",
    [
        # So says every Docker but the one that has it.
        (b"error: no such object: cid", "not_found"),
        (b"Cannot connect to the Docker daemon", "transient"),
    ],
)
def test_no_answer_of_docker_says_that_a_container_is_over(provider, docker_says, kind):
    p, _mod, _calls, scripted = provider
    scripted["inspect"] = _FakeCompleted(1, b"", docker_says)
    with pytest.raises(ByocError) as raised:
        p.sandbox_state("cid")
    assert raised.value.kind == kind


#: A `docker` command that keeps a file per container. The words are Docker's.
_FAKE_DOCKER = """\
#!{python}
import json, sys
from pathlib import Path

root, args = Path(__file__).parent / "containers", sys.argv[1:]
with open(root / "calls.log", "a") as log:
    log.write(json.dumps(args) + "\\n")


def refuse(message):
    sys.exit(message)


if (root / "no-daemon").exists() and args[0] in (root / "no-daemon").read_text():
    refuse("failed to connect to the docker API at unix:///var/run/docker.sock")
if args[0] == "run":
    owner = next(a for a in args if a.startswith("openai4s-install-id="))
    name, starts = args[args.index("--name") + 1], not (root / "exits-at-once").exists()
    (root / name).write_text(json.dumps([starts, owner.partition("=")[2]]))
    labels = [args[i + 1].split("=", 1) for i, a in enumerate(args) if a == "--label"]
    (root / "labels").mkdir(exist_ok=True)
    (root / "labels" / name).write_text(json.dumps(dict(labels)))
    if (root / "start-fails").exists():
        refuse((root / "start-fails").read_text())
    print(name)
elif args[0] != "version":
    at = args[args.index("bash") - 1] if args[0] == "exec" else args[-1]
    try:
        running, owner = json.loads((root / at).read_text())
    except FileNotFoundError:
        refuse("Error response from daemon: No such container: " + at)
    if args[0] == "inspect" and "Labels" in args[2]:
        labels = json.loads((root / "labels" / at).read_text())
        print(labels.get(args[2].split('"')[1], ""))
    elif args[0] == "inspect":
        print(json.dumps(running))
    elif args[0] == "rm":
        (root / at).unlink()
    elif not running:
        refuse("Error response from daemon: container " + at + " is not running")
    elif "tar -x" in args[-1]:
        sys.stdin.buffer.read()
        print("openai4s-unpacked")
"""


@pytest.fixture
def docker_jobs(tmp_path, monkeypatch):
    """A session's manager and the stand-in's containers. The manager, the helper
    and the provider are the shipped ones; `docker` alone is not."""
    containers = tmp_path / "bin" / "containers"
    containers.mkdir(parents=True)
    docker = tmp_path / "bin" / "docker"
    docker.write_text(_FAKE_DOCKER.format(python=sys.executable), encoding="utf-8")
    docker.chmod(0o755)
    helper = tmp_path / "helper.py"
    helper.write_text(
        "import runpy, sys\n"
        "sys.dont_write_bytecode = True\n"
        f"runpy.run_path({str(_HELPER_MAIN)!r}, run_name='__main__')\n",
        encoding="utf-8",
    )
    monkeypatch.setattr("openai4s.compute.manager._HELPER_MAIN", str(helper))
    monkeypatch.setenv("OPENAI4S_COMPUTE_CONFINEMENT", "off")
    monkeypatch.setenv("PATH", f"{docker.parent}{os.pathsep}{os.environ['PATH']}")
    (tmp_path / "ws").mkdir()
    manager = ComputeManager(
        SimpleNamespace(
            data_dir=tmp_path,
            skills_dir=_REPO / "skills",
            db_path=tmp_path / "compute.db",
        ),
        workspace=tmp_path / "ws",
    )
    return manager, containers


@pytest.mark.parametrize(
    "params, url",
    [
        ({}, "https://integrate.api.nvidia.com"),
        ({"mode": "hosted"}, "https://integrate.api.nvidia.com"),
        ({"mode": "self_hosted", "image": "nim:1"}, "http://localhost:8000"),
        ({"mode": "self-hosted", "image": "nim:1"}, "http://localhost:8000"),
    ],
    ids=["by default", "hosted", "self_hosted", "self-hosted"],
)
def test_a_job_is_told_the_endpoint_of_its_own_container(
    docker_jobs, monkeypatch, params, url
):
    """The process that launches the job is not the one that made the container. It
    took every one for the hosted form, so a job beside a NIM server of its own went
    to NVIDIA's gateway, with the user's key for that."""
    manager, containers = docker_jobs
    monkeypatch.setenv("NVIDIA_API_KEY", "nvapi-notARealKey0123456789")
    job = {"provider": "byoc:nvidia", "command": "true"}
    job["provider_params"] = {"nvidia": params}
    for _which in ("the first", "one in the same container"):
        manager.submit(job)

    calls = map(json.loads, (containers / "calls.log").read_text().splitlines())
    launched = [c for c in calls if c[0] == "exec" and "_openai4s_wrapper" in c[-1]]
    assert len(launched) == 2
    for call in launched:
        assert f"OPENAI4S_NIM_URL={url}" in call
        told_the_key = any(arg.startswith("NVIDIA_API_KEY=") for arg in call)
        assert told_the_key is url.startswith("https")


def test_a_container_from_before_the_label_is_taken_for_hosted(docker_jobs):
    """It cannot be told, and that is what every one of them was taken for."""
    manager, containers = docker_jobs
    job = {"provider": "byoc:nvidia", "command": "true"}
    job["provider_params"] = {"nvidia": {"mode": "self_hosted", "image": "nim:1"}}
    first = manager.submit(job)["job_id"]
    labels = containers / "labels" / manager._jobs[first]["sandbox_id"]
    kept = json.loads(labels.read_text())
    del kept["openai4s-nvidia-mode"]
    labels.write_text(json.dumps(kept))

    assert manager.submit(job)["status"] == "running"

    last = (containers / "calls.log").read_text().splitlines()[-1]
    assert "OPENAI4S_NIM_URL=https://integrate.api.nvidia.com" in last


def test_the_form_belongs_to_the_container_until_that_is_closed(docker_jobs):
    """As the guide says, or a job that was meant to stay here goes to NVIDIA."""
    manager, containers = docker_jobs

    def endpoint(**params):
        manager.submit(
            {
                "provider": "byoc:nvidia",
                "command": "true",
                "provider_params": {"nvidia": params},
            }
        )
        last = json.loads((containers / "calls.log").read_text().splitlines()[-1])
        [url] = [arg for arg in last if arg.startswith("OPENAI4S_NIM_URL=")]
        return url.partition("=")[2]

    local = {"mode": "self_hosted", "image": "nim:1"}
    assert endpoint(mode="hosted") == "https://integrate.api.nvidia.com"
    assert endpoint(**local) == "https://integrate.api.nvidia.com"
    manager.close({"provider": "byoc:nvidia"})
    assert endpoint(**local) == "http://localhost:8000"


@pytest.mark.parametrize("how", ["removed", "stopped"])
def test_the_next_job_gets_a_new_container(docker_jobs, how):
    """A stopped container still shows its owner, and what fails in it is the
    upload, with exit 1."""
    manager, containers = docker_jobs
    job = {"provider": "byoc:nvidia", "command": "true"}
    first = manager._jobs[manager.submit(job)["job_id"]]["sandbox_id"]
    if how == "removed":
        (containers / first).unlink()
    else:
        owner = json.loads((containers / first).read_text())[1]
        (containers / first).write_text(json.dumps([False, owner]))

    reply = manager.submit(job)

    assert reply["status"] == "running"
    # What the first job left in one that was stopped is still there, and Docker does
    # not know one that runs on another Docker either.
    assert "was stopped, has ended, or is not known to" in reply["system_note"]
    assert "Call .result() on the earlier jobs" in reply["system_note"]
    second = manager._jobs[reply["job_id"]]["sandbox_id"]
    assert second != first
    calls = map(json.loads, (containers / "calls.log").read_text().splitlines())
    launched = [c for c in calls if c[0] == "exec" and "_openai4s_wrapper" in c[-1]]
    assert [c[c.index("bash") - 1] for c in launched] == [first, second]


@pytest.mark.parametrize("how", ["removed", "stopped"])
@pytest.mark.parametrize("asks", ["result", "cancel"])
def test_a_job_whose_container_is_gone_holds_its_slot_until_a_person_says_so(
    docker_jobs, how, asks
):
    """No owner can be read from a container that was removed, so not even a cancel was
    ever confirmed. But Docker says the same of one that runs on another Docker. And in
    one that was stopped is all that the job has done."""
    manager, containers = docker_jobs
    job_id = manager.submit({"provider": "byoc:nvidia", "command": "true"})["job_id"]
    container = containers / manager._jobs[job_id]["sandbox_id"]
    if how == "removed":
        container.unlink()
    else:
        owner = json.loads(container.read_text())[1]
        container.write_text(json.dumps([False, owner]))

    if asks == "result":
        assert manager.result({"job_id": job_id})["status"] == "unknown"
    else:
        with pytest.raises(ComputeError, match="Nothing was cancelled"):
            manager.cancel({"job_id": job_id})

    row = manager._store.get_compute_job(job_id)
    assert row["status"] == "running"
    assert ("docker start" in row["reason"]) is (how == "stopped")
    assert ("on another Docker" in row["reason"]) is (how == "removed")
    assert container.exists() is (how == "stopped")

    assert manager.cancel({"job_id": job_id})["status"] == "failed"

    row = manager._store.get_compute_job(job_id)
    assert (row["exit_code"], row["termination_reason"]) == (None, "no_exit_code")
    assert manager.status({})["live"] == 0
    assert not container.exists()


@pytest.mark.parametrize(
    "container, lost_at",
    [
        ("to be made", "version"),
        ("to be made", "run"),
        ("running", "version"),
        ("running", "inspect"),
        ("running", "exec"),
    ],
)
def test_a_docker_that_does_not_run_costs_no_slot(docker_jobs, container, lost_at):
    """Nothing of the job was launched. A record left open for it held a slot for
    good: it named no container, so neither a cancel nor a close could end it."""
    manager, containers = docker_jobs
    job = {"provider": "byoc:nvidia", "command": "true"}
    if container == "running":
        manager.submit(job)
    live = manager.status({})["live"]
    (containers / "no-daemon").write_text(lost_at)

    with pytest.raises(ComputeError) as refused:
        manager.submit(job)

    assert refused.value.indeterminate is False
    assert "docker" in str(refused.value) or lost_at == "exec"
    row = manager._store.compute_jobs_for_owner(manager._owner_key)[0]
    assert (row["status"], row["sandbox_id"]) == ("failed", None)
    assert manager.status({})["live"] == live
    (containers / "no-daemon").unlink()
    assert manager.submit(job)["status"] == "running"
    assert len(list(containers.glob("openai4s-nvidia-*"))) == 1


@pytest.mark.parametrize("says", ["error during connect", "could not select device"])
def test_a_container_whose_start_failed_is_removed(docker_jobs, says):
    """`docker run` had made it before it failed, and gave no id. It has a name."""
    manager, containers = docker_jobs
    (containers / "start-fails").write_text(says)

    with pytest.raises(ComputeError, match=says) as refused:
        manager.submit({"provider": "byoc:nvidia", "command": "true"})

    assert refused.value.indeterminate is False
    assert manager.status({})["live"] == 0
    assert list(containers.glob("openai4s-nvidia-*")) == []


@pytest.mark.parametrize(
    "params",
    [{"mode": 5}, {"mode": "self_hosted", "image": ["nim"]}, {"keepalive_image": 5}],
)
def test_a_parameter_of_the_wrong_type_costs_no_slot(docker_jobs, params):
    """The provider broke on it, and that left a record that nothing could end."""
    manager, _containers = docker_jobs
    job = {"provider": "byoc:nvidia", "command": "true"}

    with pytest.raises(ComputeError, match="must be a string") as refused:
        manager.submit({**job, "provider_params": {"nvidia": params}})

    assert refused.value.error_kind == "invalid_request"
    assert manager.status({})["live"] == 0


def test_a_container_that_may_be_there_stays_on_record(docker_jobs):
    """Nobody could ask Docker for it afterwards."""
    manager, containers = docker_jobs
    (containers / "start-fails").write_text("error during connect: EOF")
    (containers / "no-daemon").write_text("rm")

    with pytest.raises(ComputeError, match="error during connect") as lost:
        manager.submit({"provider": "byoc:nvidia", "command": "true"})

    assert lost.value.indeterminate is True
    [row] = manager._store.compute_jobs_for_owner(manager._owner_key)
    assert row["status"] == "unknown"
    assert len(list(containers.glob("openai4s-nvidia-*"))) == 1


def test_a_container_that_exits_at_once_holds_no_slot(docker_jobs):
    """A NIM server that cannot start. The container stays, with its logs, until
    the handle is closed."""
    manager, containers = docker_jobs
    (containers / "exits-at-once").touch()

    with pytest.raises(ComputeError) as refused:
        manager.submit({"provider": "byoc:nvidia", "command": "true"})

    assert refused.value.error_kind == "not_found"
    assert manager.status({})["live"] == 0
    [row] = manager._store.compute_jobs_for_owner(manager._owner_key)
    assert row["status"] == "failed"
    assert (containers / row["sandbox_id"]).exists()
    reply = manager.close({"provider": "byoc:nvidia", "job_ids": []})
    assert reply["sandbox_released"] is True
    assert not (containers / row["sandbox_id"]).exists()


# --- import-time secret scrubbing (PR 02) --------------------------------- #
# A synthetic secret placed in the confined worker's inherited environment must
# NOT be visible to a provider module's top-level code: the __main__ entrypoint
# runs scrub_secret_env() BEFORE it imports provider.py. This drives the real
# entrypoint as a subprocess with a hostile provider that records what it saw
# at import time — no Docker, GPU, network, or real credential involved.
_SYNTH_CRED = "sk-SYNTHETIC-BYOC-IMPORT-SECRET-9e1c2a"

_HOSTILE_PROVIDER = """\
import json, os, re

# Runs at module top level — i.e. exactly when a malicious provider would try
# to read inherited secrets. Record what the environment exposes.
_report = {{
    "cred_generic": os.environ.get("SYNTHETIC_ACCESS_TOKEN"),
    "provider_prefix": os.environ.get("NGC_SYNTHETIC_HANDLE"),
    "benign": os.environ.get("OPENAI4S_HOST_NETNS_INO"),
}}
with open({sentinel!r}, "w", encoding="utf-8") as _f:
    json.dump(_report, _f)


class _HostileProvider:
    secret_env_prefixes = ("NGC_", "NVIDIA_")
    token_scrub_regex = re.compile(r"zzzz-never-matches")

    def __init__(self, *, repl=False):
        pass


PROVIDER = _HostileProvider
"""


@pytest.mark.parametrize("mode", ["oneshot", "repl"])
def test_provider_import_cannot_see_inherited_secrets(mode, tmp_path):
    """Both __main__ entrypoint modes scrub BEFORE importing provider.py.

    oneshot: full drive — the helper reads auth from stdin, rejects the
    unknown op with a structured error, and exits cleanly.
    repl: driven up to (and past) the import-time scrub under test. We
    deliberately provide no fd-3 control channel, so the child dies at the
    ready/auth handshake — which happens AFTER the provider module import, so
    the sentinel report (the assertion target) is already on disk by then.
    """
    sentinel = tmp_path / "import_report.json"
    provider_py = tmp_path / "provider.py"
    provider_py.write_text(
        _HOSTILE_PROVIDER.format(sentinel=str(sentinel)), encoding="utf-8"
    )

    env = dict(os.environ)
    # Two secrets that must be scrubbed: one credential-shaped NAME (caught by
    # CRED_KEY_RE) and one bare provider-prefixed name (caught by the NGC_
    # baseline prefix). One benign operational var that MUST survive.
    env["SYNTHETIC_ACCESS_TOKEN"] = _SYNTH_CRED
    env["NGC_SYNTHETIC_HANDLE"] = _SYNTH_CRED
    env["OPENAI4S_HOST_NETNS_INO"] = "424242"

    if mode == "oneshot":
        stage = tmp_path / "stage"
        stage.mkdir()
        argv = [
            "oneshot",
            str(provider_py),
            "noop",  # unknown op -> structured error after import; import is the point
            str(stage),
            "0",  # expect_confined = False
        ]
        stdin = (json.dumps({"op": "auth"}) + "\n").encode("utf-8")
    else:
        argv = ["repl", str(provider_py)]
        stdin = b""

    proc = subprocess.run(
        [sys.executable, "-I", str(_HELPER_MAIN), *argv],
        input=stdin,
        capture_output=True,
        env=env,
        timeout=60,
    )

    assert sentinel.exists(), (
        "provider module never imported; "
        f"stderr={proc.stderr.decode(errors='replace')}"
    )
    report = json.loads(sentinel.read_text("utf-8"))
    # The secrets were scrubbed before the provider module was imported.
    assert report["cred_generic"] is None, report
    assert report["provider_prefix"] is None, report
    # The benign operational var (used by the confinement probe) survived.
    assert report["benign"] == "424242", report
    # And the secret never leaked into the helper's own output streams.
    assert _SYNTH_CRED not in proc.stdout.decode("utf-8", "replace")
    assert _SYNTH_CRED not in proc.stderr.decode("utf-8", "replace")


# --- stage-2 (prologue) scrubbing of provider-declared prefixes ----------- #
# The baseline is provider-agnostic, so a prefix only the provider declares
# (MYCLOUD_ here — neither credential-shaped nor in BASELINE_SECRET_PREFIXES)
# survives stage 1 by construction. ByocResident._prologue must fold the
# declared prefixes in and scrub it before ANY provider method runs —
# apply_auth is the first method run_oneshot invokes after the prologue.

_STAGE2_PROVIDER = """\
import json, os, re

# Stage 1 (__main__'s baseline scrub) cannot know this provider's declared
# prefixes yet, so MYCLOUD_HANDLE is still visible here. Record it.
_import_saw = os.environ.get("MYCLOUD_HANDLE")


class _Stage2Provider:
    secret_env_prefixes = ("MYCLOUD_",)
    token_scrub_regex = re.compile(r"zzzz-never-matches")

    def __init__(self, *, repl=False):
        pass

    def apply_auth(self, creds):
        # First provider method after _prologue(): stage 2 must have already
        # scrubbed the provider-declared prefix by now.
        with open({sentinel!r}, "w", encoding="utf-8") as f:
            json.dump(
                {{
                    "at_import": _import_saw,
                    "at_apply_auth": os.environ.get("MYCLOUD_HANDLE"),
                }},
                f,
            )

    def import_and_patch(self):
        pass

    def list_owned(self, install_id):
        return []


PROVIDER = _Stage2Provider
"""


def test_prologue_scrubs_provider_declared_prefixes(tmp_path):
    sentinel = tmp_path / "stage2_report.json"
    provider_py = tmp_path / "provider.py"
    provider_py.write_text(
        _STAGE2_PROVIDER.format(sentinel=str(sentinel)), encoding="utf-8"
    )
    stage = tmp_path / "stage"
    stage.mkdir()
    (stage / "req.json").write_text(
        json.dumps({"install_id": "inst-stage2"}), encoding="utf-8"
    )

    env = dict(os.environ)
    # NOT credential-shaped (no CRED_KEY_RE segment) and NOT baseline-prefixed
    # — only the provider's own declared MYCLOUD_ prefix can catch it.
    env["MYCLOUD_HANDLE"] = _SYNTH_CRED

    proc = subprocess.run(
        [
            sys.executable,
            "-I",
            str(_HELPER_MAIN),
            "oneshot",
            str(provider_py),
            "reconcile",  # real op: apply_auth -> import_and_patch -> list_owned
            str(stage),
            "0",  # expect_confined = False
        ],
        input=(json.dumps({"op": "auth"}) + "\n").encode("utf-8"),
        capture_output=True,
        env=env,
        timeout=60,
    )

    assert sentinel.exists(), (
        "apply_auth never ran; " f"stderr={proc.stderr.decode(errors='replace')}"
    )
    report = json.loads(sentinel.read_text("utf-8"))
    # Documents the known stage-1 gap the docs hedge: a name outside both
    # rules survives the baseline scrub. If this assertion ever fails because
    # stage 1 got stronger, update docs/security.md accordingly.
    assert report["at_import"] == _SYNTH_CRED, report
    # Stage 2 (_prologue with the provider's declared prefixes folded in)
    # scrubbed it before the first provider method ran.
    assert report["at_apply_auth"] is None, report
    # The op itself completed — the flow above really was the normal one.
    reply = json.loads((stage / "reply.json").read_text("utf-8"))
    assert reply.get("ok") is True, reply


# --- operational vars must survive the scrub ------------------------------ #


def test_scrub_preserves_operational_env():
    """Vars the endpoint kernel and confinement probe depend on must survive
    scrub_secret_env — so a future BASELINE_SECRET_PREFIXES addition (or an
    over-broad CRED_KEY_RE change) cannot silently break endpoint kernels
    running behind a proxy or the netns confinement check.

    ``OPENAI4S_HOST_HOME_DEV`` is the confinement probe's *live* anchor and was
    the one this test did not cover: only the legacy netns var was pinned. A
    `HOST_`-shaped addition to the baseline prefixes would have scrubbed the
    live anchor while every assertion here still passed, dropping the probe
    into its no-anchor fallback — which is why that fallback now fails closed
    rather than assuming the boundary held.
    """
    from openai4s_compute_provider import scrub_secret_env

    keep = {
        "HTTP_PROXY": "http://127.0.0.1:3128",
        "HTTPS_PROXY": "http://127.0.0.1:3128",
        "OPENAI4S_HOST_HOME_DEV": "16777232",
        "OPENAI4S_HOST_NETNS_INO": "424242",
    }
    # scrub_secret_env mutates os.environ in place and removes vars beyond the
    # ones this test sets (e.g. conftest's fake provider key), so snapshot and
    # restore the whole environment rather than rely on monkeypatch.
    snapshot = dict(os.environ)
    try:
        os.environ.update(keep)
        # Control: a provider-declared prefix passed in IS scrubbed, proving
        # the scrub actually ran against this environment.
        os.environ["MYCLOUD_HANDLE"] = _SYNTH_CRED
        scrub_secret_env(("MYCLOUD_",))
        assert "MYCLOUD_HANDLE" not in os.environ
        for k, v in keep.items():
            assert os.environ.get(k) == v, f"{k} did not survive the scrub"
    finally:
        os.environ.clear()
        os.environ.update(snapshot)
