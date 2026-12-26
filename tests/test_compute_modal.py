"""G-81: the Modal byoc compute provider, offline.

``skills/remote-compute-modal/provider.py`` imports the Modal SDK, which the
offline suite neither installs nor may reach. Every test here runs against a
stand-in ``modal`` package written to a temporary directory. It implements
only the calls the provider makes, with the signatures Modal's public
reference documents, and keeps its "cloud" in a JSON file so separate helper
processes see the same sandboxes. Nothing here proves the provider works
against the live service; that is stated in the Skill and in docs/compute.md.

What is asserted:

  * the provider is discoverable and declares exactly the two token names;
  * provider.py loads without the SDK, and imports it only in
    ``import_and_patch``;
  * the token comes from the credential channel, never the environment, and
    a missing SDK or a missing half of the token fails loudly;
  * create applies the caller's tags with the owner tag merged last, the
    declared lifetime, GPU and image, and refuses unknown keys;
  * exec streams bytes both ways and survives a reader that stops and resumes;
  * list/read_owner/terminate follow the ownership and idempotency contract;
  * Modal's exceptions map onto the structured kinds;
  * through the real helper entrypoint: the token arrives on stdin and is in
    no environment the SDK import or the client sees, and a job goes
    create → submit → wait → reconcile → terminate;
  * the Settings → Compute credentials route serves the Modal token names.
"""

from __future__ import annotations

import ast
import importlib
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from openai4s.compute import credentials
from openai4s.compute.manager import (
    ComputeError,
    ComputeManager,
    _discover_providers,
    _helper_exec_env,
)
from openai4s_compute_provider import STAGE_PREFIX, ByocError

pytestmark = pytest.mark.stubbed_backend

_REPO = Path(__file__).resolve().parent.parent
_SKILLS = _REPO / "skills"
_PROVIDER_DIR = _SKILLS / "remote-compute-modal"
_PROVIDER_PY = _PROVIDER_DIR / "provider.py"
_HELPER_MAIN = _REPO / "openai4s_compute_provider" / "__main__.py"

TOKEN_ID = "ak-canaryTokenId4f2e9d"
TOKEN_SECRET = "as-canaryTokenSecret7b1c0a"
PLANTED_ID = "ak-plantedInTheEnvironment01"

# ── the stand-in `modal` package ────────────────────────────────────────────

_FAKE_EXCEPTION = """\
class Error(Exception):
    pass


class AuthError(Error):
    pass


class PermissionDeniedError(Error):
    pass


class NotFoundError(Error):
    pass


class InvalidError(Error):
    pass


class ConflictError(InvalidError):
    pass


class ResourceExhaustedError(Error):
    pass


class RemoteError(Error):
    pass


class ImageBuildError(RemoteError):
    pass


class ConnectionError(Error):
    pass


class TimeoutError(Error):
    pass


class SandboxTimeoutError(TimeoutError):
    pass


class SandboxTerminatedError(Error):
    pass
"""

_FAKE_MODAL = '''\
"""Stand-in for the Modal SDK: only what the OpenAI4S provider calls."""
import json
import os
import uuid

from . import exception

_HERE = os.path.dirname(os.path.abspath(__file__))
STATE = os.path.join(os.path.dirname(_HERE), "modal_state.json")
_WATCHED = (
    "MODAL_TOKEN_ID",
    "MODAL_TOKEN_SECRET",
    "MODAL_PROFILE_HINT",
    "SYNTHETIC_ACCESS_TOKEN",
)


def _load():
    try:
        with open(STATE, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return {"sandboxes": {}, "calls": [], "config": {}}


def _save(state):
    tmp = STATE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f)
    os.replace(tmp, STATE)


def _record(call, **data):
    state = _load()
    state["calls"].append({"call": call, **data})
    _save(state)


def _fail(point):
    name = _load()["config"].get("fail", {}).get(point)
    if name:
        raise getattr(exception, name)("refused by the stand-in at " + point)


_record("import", env={name: os.environ.get(name) for name in _WATCHED})


class Client:
    def __init__(self, token_id):
        self.token_id = token_id

    @classmethod
    def from_credentials(cls, token_id, token_secret):
        values = set(os.environ.values())
        config = _load()["config"]
        _record(
            "from_credentials",
            token_id=token_id,
            secret_ok=token_secret == config.get("secret", token_secret),
            token_in_environ=token_id in values or token_secret in values,
        )
        if token_secret != config.get("secret", token_secret):
            raise exception.AuthError("Token is invalid")
        return cls(token_id)


def _require(client):
    if not isinstance(client, Client):
        raise exception.AuthError("no explicit client: would fall back to config")


class App:
    def __init__(self, name):
        self.name = name
        self.app_id = "ap-" + name

    @staticmethod
    def lookup(name, *, client=None, environment_name=None, create_if_missing=False):
        _require(client)
        _fail("lookup")
        _record("app_lookup", name=name, create_if_missing=create_if_missing)
        state = _load()
        apps = state.setdefault("apps", [])
        if name not in apps:
            if not create_if_missing:
                raise exception.NotFoundError("App '" + name + "' not found")
            apps.append(name)
            _save(state)
        return App(name)


class Image:
    def __init__(self, desc):
        self.desc = desc

    @staticmethod
    def debian_slim(python_version=None, force_build=False, *, platform=None):
        return Image({"kind": "debian_slim", "python_version": python_version})

    @staticmethod
    def from_registry(
        tag,
        secret=None,
        *,
        setup_dockerfile_commands=(),
        force_build=False,
        add_python=None,
        platform=None,
    ):
        return Image({"kind": "registry", "tag": tag, "add_python": add_python})


class _Reader:
    """Every iteration starts over: the worst case for a caller that stops
    reading and resumes."""

    def __init__(self, data, text):
        self._data = data
        self._text = text

    def __iter__(self):
        for i in range(0, len(self._data), 5):
            piece = self._data[i : i + 5]
            yield piece.decode("utf-8") if self._text else piece


class _Writer:
    LIMIT = 2 * 1024 * 1024

    def __init__(self):
        self.buffer = bytearray()
        self.sent = bytearray()
        self.eof = False

    def write(self, data):
        if self.eof:
            raise exception.InvalidError("write after EOF")
        if isinstance(data, str):
            data = data.encode("utf-8")
        self.buffer += bytes(data)
        if len(self.buffer) > self.LIMIT:
            raise BufferError("Buffer size exceed limit. Call drain to flush the buffer.")

    def write_eof(self):
        self.eof = True

    def drain(self):
        self.sent += self.buffer
        self.buffer.clear()


class _Process:
    def __init__(self, sid, args, rule, text, env, timeout):
        self._record = {
            "sandbox": sid,
            "argv": list(args),
            "text": text,
            "env": env,
            "timeout": timeout,
        }
        self.returncode = None
        self._rc = int(rule.get("rc", 0))
        self.stdout = _Reader(rule.get("stdout", "").encode("utf-8"), text)
        self.stderr = _Reader(rule.get("stderr", "").encode("utf-8"), text)
        self.stdin = _Writer()

    def wait(self):
        self.returncode = self._rc
        _record(
            "exec",
            stdin_len=len(self.stdin.sent),
            stdin_head=bytes(self.stdin.sent[:64]).hex(),
            stdin_eof=self.stdin.eof,
            **self._record,
        )
        return self._rc


class Sandbox:
    def __init__(self, sid):
        self.object_id = sid

    @staticmethod
    def create(
        *args,
        app=None,
        name=None,
        tags=None,
        image=None,
        env=None,
        secrets=None,
        timeout=300,
        idle_timeout=None,
        workdir=None,
        gpu=None,
        cpu=None,
        memory=None,
        client=None,
    ):
        _require(client)
        if app is None:
            raise exception.InvalidError("App is required")
        _fail("create")
        sid = "sb-" + uuid.uuid4().hex[:12]
        state = _load()
        state["sandboxes"][sid] = {
            "args": list(args),
            "app": app.name,
            "tags": dict(tags or {}),
            "tag_order": list(tags or {}),
            "image": image.desc if image is not None else None,
            "timeout": timeout,
            "gpu": gpu,
            "cpu": cpu,
            "memory": memory,
            "terminated": False,
            "expired": False,
            "exited": None,
        }
        _save(state)
        if _load()["config"].get("no_id"):
            sandbox = Sandbox(None)
            sandbox._real = sid
            return sandbox
        return Sandbox(sid)

    @classmethod
    def from_id(cls, sandbox_id, client=None):
        _require(client)
        if sandbox_id not in _load()["sandboxes"]:
            raise exception.NotFoundError("Sandbox not found: " + str(sandbox_id))
        return cls(sandbox_id)

    @staticmethod
    def list(*, app_id=None, tags=None, client=None):
        _require(client)
        _fail("list")
        if app_id is None:
            # The real SDK deprecated the unscoped listing on 2026-08-10: 1.7
            # warns, a later release refuses. The stand-in already refuses.
            raise exception.InvalidError(
                "Listing Sandboxes without an `app_id` scans the entire "
                "Environment, which is deprecated"
            )
        _record("sandbox_list", app_id=app_id)
        for sid, row in _load()["sandboxes"].items():
            if row["terminated"] or row["expired"] or "ap-" + row["app"] != app_id:
                continue
            if all(row["tags"].get(k) == v for k, v in (tags or {}).items()):
                yield Sandbox(sid)

    def _row(self):
        state = _load()
        sid = getattr(self, "_real", self.object_id)
        if sid not in state["sandboxes"]:
            raise exception.NotFoundError("Sandbox not found: " + str(sid))
        return state, sid, state["sandboxes"][sid]

    def get_tags(self):
        return dict(self._row()[2]["tags"])

    def poll(self):
        _fail("poll")
        return self._exit_status()

    def _exit_status(self):
        row = self._row()[2]
        return 137 if row["terminated"] else 124 if row["expired"] else row["exited"]

    def terminate(self, *, wait=False):
        _fail("terminate")
        state, sid, row = self._row()
        row["terminated"] = True
        _save(state)
        _record("terminate", sandbox=sid)

    def exec(
        self,
        *args,
        stdout=None,
        stderr=None,
        timeout=None,
        workdir=None,
        env=None,
        secrets=None,
        text=True,
        bufsize=-1,
        pty=False,
    ):
        state, sid, row = self._row()
        if self._exit_status() is not None:
            # What 1.7.0 raises, whichever way the sandbox ended.
            raise exception.ConflictError("Sandbox already finished")
        joined = " ".join(args)
        rule = next(
            (r for r in state["config"].get("exec", []) if r["match"] in joined),
            {"stdout": "openai4s-unpacked"} if "tar -x" in joined else {},
        )
        if "raises" in rule:
            raise getattr(exception, rule["raises"])("refused by the stand-in")
        return _Process(sid, args, rule, text, env, timeout)
'''


class FakeModal:
    """The stand-in package on disk, plus the test's view of its cloud."""

    def __init__(self, root: Path):
        self.root = root
        pkg = root / "modal"
        pkg.mkdir(parents=True)
        (pkg / "__init__.py").write_text(_FAKE_MODAL, encoding="utf-8")
        (pkg / "exception.py").write_text(_FAKE_EXCEPTION, encoding="utf-8")
        self.state_path = root / "modal_state.json"
        self.state_path.write_text(
            json.dumps({"sandboxes": {}, "calls": [], "config": {}}), encoding="utf-8"
        )

    def state(self) -> dict:
        return json.loads(self.state_path.read_text("utf-8"))

    def configure(self, **config) -> None:
        state = self.state()
        state["config"].update(config)
        self.state_path.write_text(json.dumps(state), encoding="utf-8")

    def expire(self) -> None:
        """The lifetime of every sandbox runs out."""
        self._mark("expired", True)

    def exit(self, status: int) -> None:
        """The main process of every sandbox ends by itself."""
        self._mark("exited", status)

    def _mark(self, what: str, value: object) -> None:
        state = self.state()
        for row in state["sandboxes"].values():
            row[what] = value
        self.state_path.write_text(json.dumps(state), encoding="utf-8")

    def calls(self, name: str) -> list[dict]:
        return [c for c in self.state()["calls"] if c["call"] == name]


def _forget_modal() -> None:
    for name in [n for n in sys.modules if n == "modal" or n.startswith("modal.")]:
        del sys.modules[name]


@pytest.fixture
def fake_modal(tmp_path, monkeypatch):
    _forget_modal()
    fake = FakeModal(tmp_path / "fake")
    monkeypatch.syspath_prepend(str(fake.root))
    importlib.invalidate_caches()
    yield fake
    _forget_modal()


def _load_provider_module():
    import openai4s_compute_provider  # noqa: F401 - the shim imports it

    spec = importlib.util.spec_from_file_location(
        "modal_provider_under_test", _PROVIDER_PY
    )
    mod = importlib.util.module_from_spec(spec)
    # No __pycache__ inside the shipped Skill tree.
    previous, sys.dont_write_bytecode = sys.dont_write_bytecode, True
    try:
        spec.loader.exec_module(mod)
    finally:
        sys.dont_write_bytecode = previous
    return mod


@pytest.fixture
def provider(fake_modal):
    mod = _load_provider_module()
    p = mod.ModalProvider(repl=False)
    p.apply_auth({"MODAL_TOKEN_ID": TOKEN_ID, "MODAL_TOKEN_SECRET": TOKEN_SECRET})
    p.import_and_patch()
    return p, mod, fake_modal


# ── discovery and the manifest ──────────────────────────────────────────────


def test_the_modal_provider_is_discoverable_with_exactly_its_token_names():
    provs = _discover_providers(_SKILLS)
    assert "modal" in provs
    meta = provs["modal"]["meta"]
    assert meta["secret_env"] == ["MODAL_TOKEN_ID", "MODAL_TOKEN_SECRET"]
    assert meta["egress"]["control"] == {"host": "api.modal.com", "port": 443}
    assert credentials.declared_secrets(_SKILLS, "modal") == [
        "MODAL_TOKEN_ID",
        "MODAL_TOKEN_SECRET",
    ]


def test_the_skill_document_is_exactly_named_and_says_it_is_untested_live():
    names = {p.name for p in _PROVIDER_DIR.iterdir()}
    assert "SKILL.md" in names  # exact casing: the loader looks for this name
    text = (_PROVIDER_DIR / "SKILL.md").read_text("utf-8")
    assert "has not been exercised against the live Modal service" in text
    assert "byoc:modal" in text


def test_the_token_names_never_reach_the_helper_environment(monkeypatch):
    """The manager forwards the declared names over stdin only; the helper's
    exec environment is an allowlist that drops them whatever they are."""
    declared = ["MODAL_TOKEN_ID", "MODAL_TOKEN_SECRET"]
    daemon_env = {
        "PATH": "/usr/bin",
        "MODAL_TOKEN_ID": TOKEN_ID,
        "MODAL_TOKEN_SECRET": TOKEN_SECRET,
        "MODAL_ENVIRONMENT": "main",
    }
    env = _helper_exec_env(daemon_env, declared)
    assert env == {"PATH": "/usr/bin"}
    monkeypatch.setenv("MODAL_TOKEN_ID", TOKEN_ID)
    monkeypatch.setenv("MODAL_TOKEN_SECRET", TOKEN_SECRET)
    prov = _discover_providers(_SKILLS)["modal"]
    creds = ComputeManager._provider_creds(SimpleNamespace(_store=None), prov)
    assert creds == {"MODAL_TOKEN_ID": TOKEN_ID, "MODAL_TOKEN_SECRET": TOKEN_SECRET}


# ── loading and authentication ──────────────────────────────────────────────


def test_provider_py_loads_without_the_sdk_and_imports_it_in_one_place(
    monkeypatch,
):
    _forget_modal()
    # `None` in sys.modules makes any `import modal` raise ImportError.
    monkeypatch.setitem(sys.modules, "modal", None)
    mod = _load_provider_module()
    assert mod.PROVIDER is mod.ModalProvider
    tree = ast.parse(_PROVIDER_PY.read_text("utf-8"))
    importers = []
    for fn in ast.walk(tree):
        if isinstance(fn, ast.FunctionDef):
            for node in ast.walk(fn):
                if isinstance(node, ast.Import) and any(
                    a.name.split(".")[0] == "modal" for a in node.names
                ):
                    importers.append(fn.name)
    top_level = [
        node
        for node in tree.body
        if isinstance(node, (ast.Import, ast.ImportFrom))
        and any(
            (getattr(node, "module", None) or a.name).split(".")[0] == "modal"
            for a in node.names
        )
    ]
    assert importers == ["import_and_patch"] and top_level == []


def test_a_missing_sdk_is_a_loud_structured_failure(monkeypatch):
    _forget_modal()
    monkeypatch.setitem(sys.modules, "modal", None)
    mod = _load_provider_module()
    p = mod.ModalProvider()
    p.apply_auth({"MODAL_TOKEN_ID": TOKEN_ID, "MODAL_TOKEN_SECRET": TOKEN_SECRET})
    with pytest.raises(ByocError) as err:
        p.import_and_patch()
    assert err.value.kind == "provider_degraded"
    assert "`modal` Python package is not installed" in err.value.msg
    assert TOKEN_SECRET not in err.value.msg


def test_the_token_comes_from_the_credential_channel_not_the_environment(
    fake_modal, monkeypatch
):
    monkeypatch.setenv("MODAL_TOKEN_ID", PLANTED_ID)
    monkeypatch.setenv("MODAL_TOKEN_SECRET", "as-plantedSecretValue999")
    mod = _load_provider_module()
    p = mod.ModalProvider()
    p.apply_auth({})
    with pytest.raises(ByocError) as err:
        p.import_and_patch()
    assert err.value.kind == "unauthorized"
    assert "MODAL_TOKEN_ID, MODAL_TOKEN_SECRET" in err.value.msg
    assert fake_modal.calls("from_credentials") == []

    p.apply_auth({"MODAL_TOKEN_ID": TOKEN_ID})
    with pytest.raises(ByocError) as half:
        p.import_and_patch()
    assert half.value.kind == "unauthorized"
    assert "not set: MODAL_TOKEN_SECRET" in half.value.msg

    p.apply_auth({"MODAL_TOKEN_ID": TOKEN_ID, "MODAL_TOKEN_SECRET": TOKEN_SECRET})
    p.import_and_patch()
    [call] = fake_modal.calls("from_credentials")
    assert call["token_id"] == TOKEN_ID and call["secret_ok"] is True


def test_a_refused_token_is_unauthorized_without_echoing_it(fake_modal):
    fake_modal.configure(secret="as-theOnlyGoodSecret000")
    mod = _load_provider_module()
    p = mod.ModalProvider()
    p.apply_auth({"MODAL_TOKEN_ID": TOKEN_ID, "MODAL_TOKEN_SECRET": TOKEN_SECRET})
    with pytest.raises(ByocError) as err:
        p.import_and_patch()
    assert err.value.kind == "unauthorized"
    assert TOKEN_SECRET not in err.value.msg


# ── create ──────────────────────────────────────────────────────────────────


def test_create_tags_the_sandbox_with_the_owner_merged_last(provider):
    p, mod, fake = provider
    sid = p.create_sandbox(
        {"gpu": "A100", "timeout": 7200, "cpu": 4, "memory": 16384},
        install_id="inst-1",
        tags={
            "openai4s-session": "sess-1",
            "openai4s-job": "job-1",
            mod.OWNER_TAG: "someone-else",  # must never win
        },
    )
    row = fake.state()["sandboxes"][sid]
    assert row["tags"] == {
        "openai4s-session": "sess-1",
        "openai4s-job": "job-1",
        "openai4s-managed": "modal",
        "openai4s-install-id": "inst-1",
    }
    assert row["tag_order"][-1] == "openai4s-install-id"
    assert row["args"] == ["sleep", "infinity"]
    assert row["app"] == "openai4s"
    assert row["timeout"] == 7200
    assert (row["gpu"], row["cpu"], row["memory"]) == ("A100", 4, 16384)
    assert row["image"] == {"kind": "debian_slim", "python_version": "3.11"}
    assert fake.calls("app_lookup") == [
        {"call": "app_lookup", "name": "openai4s", "create_if_missing": True}
    ]
    assert p.read_owner(sid) == "inst-1"


def test_create_reads_the_lifetime_the_way_the_host_does(provider):
    from openai4s.compute.manager import _sandbox_lifetime_s

    p, mod, fake = provider
    for spec in ({"timeout_seconds": 900}, {"lifetime_s": "1200"}, {"timeout": 60}):
        sid = p.create_sandbox(spec, install_id="inst-1")
        assert fake.state()["sandboxes"][sid]["timeout"] == _sandbox_lifetime_s(spec)
    # Nothing declared: a stated default, not Modal's five minutes.
    sid = p.create_sandbox({}, install_id="inst-1")
    assert fake.state()["sandboxes"][sid]["timeout"] == mod.DEFAULT_LIFETIME_S == 3600


def test_create_uses_a_registry_image_when_asked(provider):
    p, _mod, fake = provider
    sid = p.create_sandbox(
        {"image": "nvcr.io/nvidia/pytorch:24.08-py3", "add_python": "3.11"},
        install_id="inst-1",
    )
    assert fake.state()["sandboxes"][sid]["image"] == {
        "kind": "registry",
        "tag": "nvcr.io/nvidia/pytorch:24.08-py3",
        "add_python": "3.11",
    }


@pytest.mark.parametrize(
    "spec,needle",
    [
        ({"gpus": "A100"}, "unknown provider_params['modal'] key(s): gpus"),
        ({"gpu": 3}, "gpu must be"),
        ({"cpu": True}, "cpu must be"),
        ({"memory": 1.5}, "memory must be"),
        ({"timeout": 86401}, "exceeds Modal's 86400 s"),
        ({"timeout": "soon"}, "timeout must be a number"),
        ({"timeout": -5}, "timeout must be positive"),
        ({"image": "two words"}, "image must be"),
        ({"add_python": "3.11"}, "add_python only applies with image"),
        ("A100", "must be a dict"),
    ],
)
def test_create_refuses_a_bad_spec_before_calling_modal(provider, spec, needle):
    p, _mod, fake = provider
    with pytest.raises(ByocError) as err:
        p.create_sandbox(spec, install_id="inst-1")
    assert err.value.kind == "invalid_request"
    assert needle in err.value.msg
    assert fake.state()["sandboxes"] == {}
    assert fake.calls("app_lookup") == []


def test_a_sandbox_without_an_id_is_stopped_and_refused(provider):
    p, _mod, fake = provider
    fake.configure(no_id=True)
    with pytest.raises(ByocError) as err:
        p.create_sandbox({}, install_id="inst-1")
    assert err.value.kind == "provider_degraded"
    [row] = fake.state()["sandboxes"].values()
    assert row["terminated"] is True


# ── exec ────────────────────────────────────────────────────────────────────


def test_exec_streams_bytes_both_ways(provider):
    p, _mod, fake = provider
    sid = p.create_sandbox({}, install_id="inst-1")
    fake.configure(
        exec=[{"match": "tar -xzf", "rc": 0, "stdout": "untarred fine", "stderr": "w"}]
    )
    payload = os.urandom(3 * 1024 * 1024)  # over the SDK's 2 MiB send buffer
    chunks = (payload[i : i + 65536] for i in range(0, len(payload), 65536))
    r = p.exec(sid, ["bash", "-c", "cd /work && tar -xzf -"], stdin=chunks)
    first = []
    for chunk in r.stdout:
        assert isinstance(chunk, bytes)
        first.append(chunk)
        break  # stop early, as the harvest cap path does
    rest = b"".join(r.stdout)  # ... and resume
    assert b"".join(first) + rest == b"untarred fine"
    assert b"".join(r.stderr) == b"w"
    assert r.wait() == 0
    [call] = fake.calls("exec")
    assert call["argv"] == ["bash", "-c", "cd /work && tar -xzf -"]
    assert call["text"] is False
    assert call["stdin_len"] == len(payload) and call["stdin_eof"] is True
    assert call["stdin_head"] == payload[:64].hex()


def test_exec_passes_env_and_timeout_and_returns_the_exit_code(provider):
    p, _mod, fake = provider
    sid = p.create_sandbox({}, install_id="inst-1")
    fake.configure(exec=[{"match": "false", "rc": 3}])
    r = p.exec(sid, ["false"], env={"A": "1"}, timeout=30)
    assert r.wait() == 3
    [call] = fake.calls("exec")
    assert call["env"] == {"A": "1"} and call["timeout"] == 30


@pytest.mark.parametrize("how", ["terminated", "expired", "exited"])
def test_only_its_exit_status_says_that_a_sandbox_has_ended(provider, how):
    """An exec in it is refused with the conflict error that Modal uses for
    other refusals too, and its tags still name the owner. Status 0 is one too."""
    p, _mod, fake = provider
    sid = p.create_sandbox({}, install_id="inst-1")
    assert p.sandbox_state(sid) == "running"
    if how == "terminated":
        p.terminate(sid)
    elif how == "expired":
        fake.expire()
    else:
        fake.exit(0)
    with pytest.raises(ByocError) as err:
        p.exec(sid, ["true"])
    assert err.value.kind == "invalid_request"
    assert p.read_owner(sid) == "inst-1"
    assert p.sandbox_state(sid) == "ended"


def test_a_sandbox_modal_does_not_know_may_not_have_ended(provider):
    """A token of another workspace gets the same answer while it runs."""
    p, _mod, _fake = provider
    with pytest.raises(ByocError) as err:
        p.sandbox_state("sb-doesnotexist")
    assert err.value.kind == "not_found"


def test_a_modal_that_cannot_be_asked_does_not_say_that_it_ended(provider):
    """The next job would then go to a second sandbox, beside this one."""
    p, _mod, fake = provider
    sid = p.create_sandbox({}, install_id="inst-1")
    fake.configure(fail={"poll": "ConnectionError"})
    with pytest.raises(ByocError) as err:
        p.sandbox_state(sid)
    assert err.value.kind == "transient"


# ── list / owner / terminate ────────────────────────────────────────────────


def test_list_owned_returns_only_this_installs_live_sandboxes(provider):
    p, _mod, _fake = provider
    mine = p.create_sandbox({}, install_id="inst-1", tags={"openai4s-job": "j1"})
    p.create_sandbox({}, install_id="inst-2")
    gone = p.create_sandbox({}, install_id="inst-1")
    p.terminate(gone)
    owned = p.list_owned("inst-1")
    assert [row["sandbox_id"] for row in owned] == [mine]
    assert owned[0]["tags"]["openai4s-job"] == "j1"


def test_list_owned_asks_modal_for_this_app_only(provider):
    """The real SDK (1.7.0) warns that a listing with no `app_id` scans the
    whole environment and is deprecated since 2026-08-10. A stand-in that
    took the unscoped call hid that; the listing is scoped to the App the
    sandboxes are created under, and another App's sandboxes are not ours."""
    p, _mod, fake = provider
    mine = p.create_sandbox({}, install_id="inst-1")
    p.set_app_name("another-app")
    p.create_sandbox({}, install_id="inst-1")
    p.set_app_name("openai4s")
    assert [row["sandbox_id"] for row in p.list_owned("inst-1")] == [mine]
    listed = fake.calls("sandbox_list")
    assert listed and all(c["app_id"] == "ap-openai4s" for c in listed)


def test_listing_before_anything_was_created_leaves_no_app_behind(provider):
    p, _mod, fake = provider
    assert p.list_owned("inst-1") == []
    assert fake.calls("app_lookup") == [
        {"call": "app_lookup", "name": "openai4s", "create_if_missing": False}
    ]
    assert fake.calls("sandbox_list") == []


def test_read_owner_and_terminate_on_a_missing_sandbox(provider):
    p, _mod, fake = provider
    assert p.read_owner("sb-doesnotexist") is None
    p.terminate("sb-doesnotexist")  # idempotent: no raise
    assert fake.calls("terminate") == []


def test_a_terminate_modal_refuses_is_not_swallowed(provider):
    p, _mod, fake = provider
    sid = p.create_sandbox({}, install_id="inst-1")
    fake.configure(fail={"terminate": "PermissionDeniedError"})
    with pytest.raises(ByocError) as err:
        p.terminate(sid)
    assert err.value.kind == "unauthorized"


# ── error mapping ───────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "name,kind",
    [
        ("AuthError", "unauthorized"),
        ("PermissionDeniedError", "unauthorized"),
        ("NotFoundError", "not_found"),
        ("ResourceExhaustedError", "quota_exhausted"),
        ("ImageBuildError", "image_build_failed"),
        ("InvalidError", "invalid_request"),
        ("ConflictError", "invalid_request"),
        ("ConnectionError", "transient"),
        ("SandboxTimeoutError", "not_found"),
        ("SandboxTerminatedError", "not_found"),
        ("Error", "transient"),
    ],
)
def test_modal_exceptions_map_onto_structured_kinds(provider, name, kind):
    p, _mod, fake = provider
    fake.configure(fail={"create": name})
    with pytest.raises(ByocError) as err:
        p.create_sandbox({}, install_id="inst-1")
    assert err.value.kind == kind
    assert "refused by the stand-in" in err.value.msg


@pytest.mark.parametrize(
    "point, may_have_started", [("lookup", False), ("create", True)]
)
def test_a_create_says_whether_it_may_have_started_a_sandbox(
    provider, point, may_have_started
):
    """Modal gives no answer to either. Before the App is found, none was asked for."""
    p, _mod, fake = provider
    fake.configure(fail={point: "ConnectionError"})
    with pytest.raises(ByocError) as lost:
        p.create_sandbox({}, "inst-1")
    assert lost.value.kind == "transient"
    assert lost.value.may_have_started is may_have_started


def test_a_rate_limit_is_told_apart_from_a_quota(provider):
    p, _mod, _fake = provider
    errors = sys.modules["modal"].exception
    assert (
        p._byoc_error(errors.ResourceExhaustedError("rate limit exceeded")).kind
        == "rate_limited"
    )
    assert p._byoc_error(TypeError("unexpected keyword 'tags'")).kind == (
        "provider_degraded"
    )


def test_token_shapes_are_scrubbed(provider):
    p, _mod, _fake = provider
    text = f"id {TOKEN_ID} secret {TOKEN_SECRET} and a-plain-word"
    scrubbed = p.token_scrub_regex.sub("***", text)
    assert TOKEN_ID not in scrubbed and TOKEN_SECRET not in scrubbed
    assert "a-plain-word" in scrubbed


# ── through the real helper entrypoint ──────────────────────────────────────

_LAUNCHER = """\
import runpy
import sys

fake, main, *argv = sys.argv[1:]
sys.path.insert(0, fake)
sys.argv = [main, *argv]
runpy.run_path(main, run_name="__main__")
"""


class _Helper:
    """Runs `openai4s_compute_provider/__main__.py oneshot` as the manager
    does (`python -I`, the token as one JSON line on stdin), with the stand-in
    package put on `sys.path` by a two-line launcher, since `-I` drops
    PYTHONPATH."""

    def __init__(self, tmp_path: Path, fake: FakeModal):
        self.fake = fake
        self.launcher = tmp_path / "launch.py"
        self.launcher.write_text(_LAUNCHER, encoding="utf-8")
        self.home = tmp_path / "home"
        self.home.mkdir()

    def run(self, op: str, req: dict, *, token_secret: str = TOKEN_SECRET) -> dict:
        stage = Path(tempfile.mkdtemp(prefix=STAGE_PREFIX))
        try:
            req = dict(req)
            for name, data in req.pop("_files", {}).items():
                (stage / name).write_bytes(data)
            (stage / "req.json").write_text(
                json.dumps({**req, "stage": str(stage)}), encoding="utf-8"
            )
            env = {
                "PATH": os.environ.get("PATH", os.defpath),
                "HOME": str(self.home),
                # What a careless deployment might leave lying around: none of
                # it may be visible when the SDK is imported.
                "MODAL_TOKEN_ID": PLANTED_ID,
                "MODAL_PROFILE_HINT": "planted",
                "SYNTHETIC_ACCESS_TOKEN": "planted-access-token",
            }
            auth = {
                "op": "auth",
                "MODAL_TOKEN_ID": TOKEN_ID,
                "MODAL_TOKEN_SECRET": token_secret,
            }
            proc = subprocess.run(
                [
                    sys.executable,
                    "-I",
                    "-B",  # no __pycache__ inside the shipped Skill tree
                    str(self.launcher),
                    str(self.fake.root),
                    str(_HELPER_MAIN),
                    "oneshot",
                    str(_PROVIDER_PY),
                    op,
                    str(stage),
                    "0",
                ],
                input=(json.dumps(auth) + "\n").encode("utf-8"),
                capture_output=True,
                env=env,
                timeout=120,
            )
            stderr = proc.stderr.decode("utf-8", "replace")
            reply_path = stage / "reply.json"
            assert reply_path.exists(), f"rc={proc.returncode} stderr={stderr}"
            reply = json.loads(reply_path.read_text("utf-8"))
            out_tgz = stage / "out.tar.gz"
            if out_tgz.exists():
                reply["_out"] = out_tgz.read_bytes()
            noted = stage / "sandbox_id"
            reply["_sandbox_id_file"] = noted.exists() and noted.read_text("utf-8")
            for secret in (TOKEN_SECRET, token_secret):
                assert secret not in stderr
                assert secret not in proc.stdout.decode("utf-8", "replace")
                assert secret not in reply_path.read_text("utf-8")
            return reply
        finally:
            shutil.rmtree(stage, ignore_errors=True)


def _wrapper_tarball() -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        body = b"# OPENAI4S_JOB_TIMEOUT_S aware wrapper\n"
        info = tarfile.TarInfo("./_openai4s_wrapper.sh")
        info.size = len(body)
        tf.addfile(info, io.BytesIO(body))
    return buf.getvalue()


def test_a_job_runs_through_the_real_helper_entrypoint(tmp_path):
    fake = FakeModal(tmp_path / "fake")
    helper = _Helper(tmp_path, fake)

    created = helper.run(
        "create",
        {
            "spec": {"timeout": 1800},
            "install_id": "inst-e2e",
            "app_name": "openai4s",
            "tags": {"openai4s-job": "job-e2e"},
        },
    )
    assert created["ok"] is True, created
    sid = created["sandbox_id"]
    assert fake.state()["sandboxes"][sid]["tags"]["openai4s-install-id"] == "inst-e2e"
    assert created["_sandbox_id_file"] == sid  # orphan protection still works

    # The SDK was imported, and the client opened, with no credential-shaped
    # or MODAL_ variable in the environment, and with the stdin token.
    imports = fake.calls("import")
    assert imports and all(
        all(v is None for v in c["env"].values()) for c in imports
    ), imports
    clients = fake.calls("from_credentials")
    assert clients and all(c["token_id"] == TOKEN_ID for c in clients)
    assert not any(c["token_in_environ"] for c in clients)

    tarball = _wrapper_tarball()
    submitted = helper.run(
        "submit",
        {
            "sandbox_id": sid,
            "install_id": "inst-e2e",
            "timeout": 600,
            "_files": {"in.tar.gz": tarball},
        },
    )
    assert submitted == {
        "ok": True,
        "wrapper_deadline_aware": True,
        "_sandbox_id_file": False,
    }, submitted
    untar, launch = fake.calls("exec")
    assert untar["stdin_len"] == len(tarball) and untar["stdin_eof"] is True
    assert "&& tar -xzf - && " in untar["argv"][-1]
    assert "bash -c '. ./_openai4s_wrapper.sh'" in launch["argv"][-1]

    fake.configure(
        exec=[
            {"match": "seq", "rc": 0},
            {"match": ".job_env", "stdout": "HF_TOKEN=hf_forwardedSecret123\0"},
            {"match": "cat /work/.phase", "stdout": "done:0:42\n"},
            {"match": ".deadline_fired", "stdout": "."},
            {
                "match": "tail -c",
                "stdout": f"used {TOKEN_ID} and hf_forwardedSecret123"
                "\0---SEP---\0all good",
            },
            {"match": "cat /work/out.tar.gz", "stdout": "OUTPUT-BYTES" * 100},
            {"match": "wc -c", "stdout": f"{len('OUTPUT-BYTES' * 100)}\n"},
        ]
    )
    waited = helper.run(
        "wait",
        {"sandbox_id": sid, "install_id": "inst-e2e", "poll_seconds": 2},
    )
    assert waited["ok"] is True and waited["ready"] is True, waited
    assert waited["job_exit_code"] == 0 and waited["job_wall_s"] == 42
    assert waited["_out"] == b"OUTPUT-BYTES" * 100
    assert waited["bytes_written"] == len(b"OUTPUT-BYTES" * 100)
    assert TOKEN_ID not in waited["stdout_tail"]
    assert "hf_forwardedSecret123" not in waited["stdout_tail"]
    assert waited["stderr_tail"] == "all good"

    listed = helper.run("reconcile", {"install_id": "inst-e2e"})
    assert [row["sandbox_id"] for row in listed["sandboxes"]] == [sid]
    assert helper.run("reconcile", {"install_id": "someone-else"})["sandboxes"] == []

    refused = helper.run("terminate", {"sandbox_id": sid, "install_id": "intruder"})
    assert refused["ok"] is False and refused["kind"] == "ownership_mismatch"
    assert fake.state()["sandboxes"][sid]["terminated"] is False

    assert helper.run("terminate", {"sandbox_id": sid, "install_id": "inst-e2e"})["ok"]
    assert fake.state()["sandboxes"][sid]["terminated"] is True
    assert helper.run("reconcile", {"install_id": "inst-e2e"})["sandboxes"] == []


@pytest.fixture
def modal_jobs(tmp_path, monkeypatch):
    """A session's manager and the stand-in's cloud. The manager, the helper and
    the provider are the shipped ones."""
    fake = FakeModal(tmp_path / "fake")
    helper = tmp_path / "helper.py"
    helper.write_text(
        "import runpy, sys\n"
        "sys.dont_write_bytecode = True\n"
        f"sys.path.insert(0, {str(fake.root)!r})\n"
        f"runpy.run_path({str(_HELPER_MAIN)!r}, run_name='__main__')\n",
        encoding="utf-8",
    )
    monkeypatch.setattr("openai4s.compute.manager._HELPER_MAIN", str(helper))
    monkeypatch.setenv("OPENAI4S_COMPUTE_CONFINEMENT", "off")
    monkeypatch.setenv("MODAL_TOKEN_ID", TOKEN_ID)
    monkeypatch.setenv("MODAL_TOKEN_SECRET", TOKEN_SECRET)
    (tmp_path / "ws").mkdir()
    manager = ComputeManager(
        SimpleNamespace(
            data_dir=tmp_path, skills_dir=_SKILLS, db_path=tmp_path / "compute.db"
        ),
        workspace=tmp_path / "ws",
    )
    return manager, fake


@pytest.mark.parametrize("declared", [False, True])
def test_a_job_after_the_lifetime_ran_out_gets_a_new_sandbox(modal_jobs, declared):
    """The old sandbox refuses the upload in words that say nothing about its
    having ended. With a declared lifetime the host knows that it is over, and that
    nobody has polled the first job. Then it asks what is still there."""
    manager, fake = modal_jobs
    job = {"provider": "byoc:modal", "command": "true"}
    if declared:
        job["provider_params"] = {"modal": {"timeout": 3600}}
    first = manager.submit(job)["job_id"]
    [old] = fake.state()["sandboxes"]
    fake.expire()
    if declared:
        manager._sandbox_deadlines["modal"] -= 7200

    reply = manager.submit(job)

    assert reply["status"] == "running"
    [new] = set(fake.state()["sandboxes"]) - {old}
    assert manager._jobs[reply["job_id"]]["sandbox_id"] == new
    launched = [c for c in fake.calls("exec") if "_openai4s_wrapper" in c["argv"][-1]]
    assert [c["sandbox"] for c in launched] == [old, new], "once each, never twice"
    # Nobody cancelled the job in the old one, and Modal lets that be terminated.
    assert manager.cancel({"job_id": first})["status"] == "failed"
    assert manager.status({})["live"] == 1


def test_a_job_whose_sandbox_ran_out_of_time_is_over(modal_jobs):
    """Every poll of it was refused, in the same words as if it were at fault."""
    manager, fake = modal_jobs
    job_id = manager.submit({"provider": "byoc:modal", "command": "true"})["job_id"]
    fake.expire()

    reply = manager.result({"job_id": job_id})

    assert (reply["status"], reply["exit_code"]) == ("failed", None)
    assert "its sandbox ended" in reply["reason"]
    assert manager.status({})["live"] == 0


@pytest.mark.parametrize("asked", ["it runs", "no answer"])
def test_a_job_that_a_running_sandbox_turned_away_gets_no_second_one(modal_jobs, asked):
    """Modal answers "not found" for more than a sandbox. This one was given up
    for gone, and went on running and billing beside a new one."""
    manager, fake = modal_jobs
    job = {"provider": "byoc:modal", "command": "true"}
    manager.submit(job)
    fake.configure(
        exec=[{"match": "tar -x", "raises": "NotFoundError"}],
        fail={"poll": "ConnectionError"} if asked == "no answer" else {},
    )

    with pytest.raises(ComputeError, match="NotFoundError") as refused:
        manager.submit(job)

    assert len(fake.state()["sandboxes"]) == 1
    assert refused.value.error_kind == "transient"
    assert refused.value.indeterminate is False, "it was not launched"
    assert manager.status({})["live"] == 1
    fake.configure(exec=[], fail={})
    reply = manager.submit(job)
    assert (reply["status"], "system_note" in reply) == ("running", False)
    assert len(fake.state()["sandboxes"]) == 1


def test_a_refused_token_comes_back_unauthorized_through_the_helper(tmp_path):
    fake = FakeModal(tmp_path / "fake")
    fake.configure(secret="as-theOnlyGoodSecret000")
    helper = _Helper(tmp_path, fake)
    reply = helper.run(
        "create",
        {"spec": {}, "install_id": "inst-e2e"},
        token_secret="as-aWrongButSecretValue42",
    )
    assert reply["ok"] is False and reply["kind"] == "unauthorized", reply
    assert fake.state()["sandboxes"] == {}


# ── Settings → Compute ──────────────────────────────────────────────────────


def test_the_compute_settings_route_serves_the_modal_token_names(tmp_path, monkeypatch):
    from tests.test_compute_credentials import _call, _setup

    monkeypatch.delenv("MODAL_TOKEN_ID", raising=False)
    monkeypatch.delenv("MODAL_TOKEN_SECRET", raising=False)
    runner, handler = _setup(tmp_path)
    try:
        code, body = _call(handler, "GET", "/compute/providers/modal/credentials")
        assert code == 200
        assert body["test_available"] is False
        assert [row["name"] for row in body["secrets"]] == [
            "MODAL_TOKEN_ID",
            "MODAL_TOKEN_SECRET",
        ]
        code, body = _call(
            handler,
            "PUT",
            "/compute/providers/modal/credentials",
            body={"name": "MODAL_TOKEN_SECRET", "value": TOKEN_SECRET},
        )
        assert code == 200 and TOKEN_SECRET not in json.dumps(body)
        prov = _discover_providers(_SKILLS)["modal"]
        creds = ComputeManager._provider_creds(
            SimpleNamespace(_store=runner.store), prov
        )
        assert creds == {"MODAL_TOKEN_SECRET": TOKEN_SECRET}
    finally:
        runner.store.close()
