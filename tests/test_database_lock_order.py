"""Two ordinary requests must not stop the daemon by locking in opposite orders.

The Store has one lock, and a few of its methods run a callback while they hold
it. A callback that wants a second lock is safe only if nobody holds that second
lock while waiting for the Store. Two callbacks broke this:

* An upload publishes its files inside the database transaction, and looked up
  the session's workspace there under ``SessionRunner._lock``. Opening or
  deleting a session holds ``SessionRunner._lock`` and then reads the database.
* Saving a model profile's API key runs inside the profile transaction and takes
  ``SecretBroker._lock``. Where keys are kept in the database
  (``OPENAI4S_SECRET_STORE=plaintext``), reading a key held ``SecretBroker._lock``
  and then read the database.

Each thread then waited for the other for good, and with the database lock held
every later request waited as well. The first half of this file brings the two
requests to that moment on purpose. The second half sends the same requests to a
running ``openai4s serve``, often enough that they would have met by themselves.
"""

from __future__ import annotations

import base64
import contextlib
import http.client
import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time

import pytest

from openai4s.config import Config, LLMConfig
from openai4s.llm import PROVIDERS
from openai4s.server import gateway as gateway_mod
from openai4s.server import local_auth
from openai4s.server.model_profiles import ModelProfileService, resolve_profile_key
from openai4s.store import get_store

#: How long a thread waits for the other before the test calls it stuck. Two
#: requests that do not block each other need milliseconds.
STUCK_AFTER_S = 20.0

PROJECT = "proj_shared"


class _Hub:
    def emitter(self, root_frame_id):
        return lambda event: None

    def broadcast(self, root_frame_id, event):
        pass

    def has_subscriber(self, root_frame_id):
        return False

    def drop_frame(self, root_frame_id):
        pass


@pytest.fixture
def cfg(tmp_path):
    return Config(
        data_dir=tmp_path / "data",
        llm=LLMConfig(provider="deepseek", api_key="test-key"),
    )


@pytest.fixture
def runner(cfg):
    made = gateway_mod.SessionRunner(cfg, _Hub(), start_idle_sweeper=False)
    made.store.create_project(name="Shared", project_id=PROJECT)
    yield made
    made.close()


# --- the two requests, brought to the moment at which they can block each other


def _meet(monkeypatch, store, *, write, transaction, other, reads, locked=None):
    """Run ``write`` while ``other`` holds its own lock and waits for the database.

    ``write`` calls the Store method named ``transaction``, which runs a callback
    inside the database lock. ``other`` first calls the Store method named
    ``reads`` while it holds its own lock, which ``locked`` confirms. ``other``
    gets there first and waits until the callback has begun, so each thread holds
    its lock before it wants the second one.

    ``other`` then asks for the database with a time limit. If the callback waits
    for the lock that ``other`` holds, the limit is what ends it: ``other`` gives
    up, both threads finish, and the test fails with nothing left behind.
    """

    holding, in_transaction = threading.Event(), threading.Event()
    answers: dict[str, object] = {}

    def run_other():
        try:
            answers["other"] = other()
        except BaseException as error:  # noqa: BLE001 - reported by the test
            answers["other failed"] = error

    thread = threading.Thread(target=run_other, name="the other request", daemon=True)
    real_read = getattr(store, reads)
    real_transaction = getattr(store, transaction)

    def read(*args, **kwargs):
        if threading.current_thread() is thread and not holding.is_set():
            assert locked is None or locked(), f"{reads}() was called without the lock"
            holding.set()
            in_transaction.wait(STUCK_AFTER_S)
            if not store._lock.acquire(timeout=STUCK_AFTER_S):
                answers["stuck"] = True
                raise TimeoutError("the database lock was never released")
            store._lock.release()
        return real_read(*args, **kwargs)

    def begin(*args, **kwargs):
        def entered(callback):
            def run(*inner, **named):
                in_transaction.set()
                return callback(*inner, **named)

            return run

        thread.start()
        assert holding.wait(STUCK_AFTER_S), (f"{reads}() was never called", answers)
        if "publish" in kwargs:
            kwargs["publish"] = entered(kwargs["publish"])
        else:
            args = (entered(args[0]), *args[1:])
        return real_transaction(*args, **kwargs)

    monkeypatch.setattr(store, reads, read)
    monkeypatch.setattr(store, transaction, begin)
    answers["write"] = write()
    thread.join(STUCK_AFTER_S)
    assert in_transaction.is_set(), "the callback never ran; the test proves nothing"
    assert not thread.is_alive(), "the other request did not finish"
    assert "stuck" not in answers, (
        f"{transaction}() waited inside the database lock for a lock whose holder "
        "was waiting for the database: neither request can ever finish"
    )
    assert "other failed" not in answers, answers["other failed"]
    return answers


def _payload(frame_id: str, data: bytes) -> dict:
    return {
        "frame_id": frame_id,
        "filename": "notes.txt",
        "content_base64": base64.b64encode(data).decode("ascii"),
    }


def _upload(runner):
    frame_id = runner.create_session(PROJECT)
    return (
        "commit_artifact_upload",
        lambda: runner.upload_artifact(_payload(frame_id, b"some text\n")),
        lambda answer: runner.store.get_artifact(answer["artifact_id"]),
    )


def _restore(runner):
    frame_id = runner.create_session(PROJECT)
    artifact_id = runner.upload_artifact(_payload(frame_id, b"first\n"))["artifact_id"]
    first = runner.store.get_artifact(artifact_id)["latest_version_id"]
    runner.upload_artifact(_payload(frame_id, b"second\n"))
    return (
        "record_artifact_restore",
        lambda: runner.restore_version(artifact_id, first),
        lambda answer: answer["ok"] and answer["restored_from_version_id"] == first,
    )


def _materialise(runner):
    source, target = (runner.create_session(PROJECT) for _ in range(2))
    artifact_id = runner.upload_artifact(_payload(source, b"shared\n"))["artifact_id"]
    version_id = runner.store.get_artifact(artifact_id)["latest_version_id"]
    return (
        "materialise_artifact_version",
        lambda: runner.artifacts.materialise_version(
            source_version_id=version_id,
            filename="notes.txt",
            frame_id=target,
            workspace_frame_id=target,
            project_id=PROJECT,
            raw=b"shared\n",
        ),
        lambda answer: answer["materialised_from_version_id"] == version_id,
    )


def _new_session(runner):
    return "get_project", lambda: runner.create_session(PROJECT)


def _first_open(runner):
    # A stored session that this process has not opened yet, as after a restart.
    frame_id = runner.store.new_frame(kind="turn", project_id=PROJECT, status="ready")
    return "get_frame", lambda: runner._state(frame_id, PROJECT)


def _delete_session(runner):
    frame_id = runner.create_session(PROJECT)
    return "get_frame", lambda: runner.delete_session(frame_id)


def _delete_project(runner):
    runner.store.create_project(name="Another", project_id="proj_another")
    return "project_session_ids", lambda: runner.delete_project("proj_another")


@pytest.mark.parametrize(
    ("writes", "asks"),
    [
        (_upload, _new_session),
        (_upload, _first_open),
        (_upload, _delete_session),
        (_upload, _delete_project),
        (_restore, _new_session),
        (_materialise, _new_session),
    ],
)
def test_an_artifact_is_published_while_a_session_request_waits_for_the_database(
    runner, monkeypatch, writes, asks
):
    transaction, write, saved = writes(runner)
    reads, other = asks(runner)

    answers = _meet(
        monkeypatch,
        runner.store,
        write=write,
        transaction=transaction,
        other=other,
        reads=reads,
        locked=runner._lock.locked,
    )

    assert saved(answers["write"])


def test_a_model_key_is_saved_while_another_request_reads_one(cfg, monkeypatch):
    store = get_store(cfg.db_path)
    assert store.secrets.posture()["backend"] == "plaintext-db"
    service = ModelProfileService(store, cfg, providers=lambda: PROVIDERS)
    made = service.create({"name": "One", "provider": "claude", "api_key": "key-one"})
    (profile,) = store.list_model_profiles()

    answers = _meet(
        monkeypatch,
        store,
        write=lambda: service.edit(made["id"], {"api_key": "key-two"}),
        transaction="mutate_model_profiles",
        other=lambda: resolve_profile_key(store, profile),
        reads="get_setting",
    )

    # The reader waited for the edit, so it answers with the new key.
    assert answers["other"] == "key-two"
    assert service.resolve_key(store.list_model_profiles()[0]) == "key-two"


# --- the same requests, sent to a running daemon -------------------------------
#
# How often is enough: on the code before the fixes the daemon stopped in each of 40
# runs, after at most 36 of 200 answers in the first case and 101 of 600 in the
# second. 120 answers of the second had once been too few.


class _Daemon:
    """``openai4s serve`` in its own process, so that one that hangs can be killed."""

    def __init__(self, tmp_path) -> None:
        self.log = tmp_path / "serve.log"
        self.process = None
        data_dir = tmp_path / "daemon"
        self.headers = {
            "Content-Type": "application/json",
            local_auth.TOKEN_HEADER: local_auth.load_or_mint(data_dir),
        }
        self.env = {
            **os.environ,
            "OPENAI4S_DATA_DIR": str(data_dir),
            "OPENAI4S_SECRET_STORE": "plaintext",
            "PYTHONFAULTHANDLER": "1",
            "PYTHONUNBUFFERED": "1",
        }

    def start(self) -> None:
        # A free port may be taken before the daemon binds it. The daemon then
        # exits, and the next one tries another port. One that is only slow gets all
        # the time: the next one would be as slow.
        deadline = time.monotonic() + 300
        for _ in range(5):
            with socket.socket() as probe:
                probe.bind(("127.0.0.1", 0))
                self.port = int(probe.getsockname()[1])
            with self.log.open("wb") as out:
                self.process = subprocess.Popen(
                    [sys.executable, "-m", "openai4s.cli.main", "serve", "--no-open"],
                    env={**self.env, "OPENAI4S_PORT": str(self.port)},
                    stdout=out,
                    stderr=subprocess.STDOUT,
                )
            if self._answers(deadline):
                return
            exit_code = self.process.poll()
            self.close()
            if exit_code is None:
                break
        ended = "was still starting" if exit_code is None else f"exited: {exit_code}"
        raise AssertionError(
            f"no daemon came up, the last one {ended}\n" + self.log.read_text("utf-8")
        )

    def _answers(self, deadline: float) -> bool:
        while self.process.poll() is None and time.monotonic() < deadline:
            try:
                with self.client(timeout=2) as api:
                    api("GET", "/frames?limit=1")
                return True
            except (OSError, ValueError, AssertionError, http.client.HTTPException):
                # Nobody listens yet, or a stranger that refuses this token does.
                time.sleep(0.05)
        return False

    @contextlib.contextmanager
    def client(self, *, timeout=STUCK_AFTER_S):
        """``api(method, path, body)`` over one kept connection, as from one tab."""

        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout)

        def api(method, path, body=None):
            data = None if body is None else json.dumps(body)
            connection.request(method, "/api/v1" + path, data, self.headers)
            response = connection.getresponse()
            answer = json.loads(response.read())
            assert response.status in (200, 201), (method, path, answer)
            return answer

        try:
            yield api
        finally:
            connection.close()

    def together(self, *jobs) -> None:
        """Run the jobs at once, each from its own client, and wait for them all."""

        failures: list[BaseException] = []

        def run(job):
            try:
                with self.client() as api:
                    job(api)
            except BaseException as error:  # noqa: BLE001 - reported below
                failures.append(error)

        threads = [threading.Thread(target=run, args=(job,)) for job in jobs]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        if failures:
            # `PYTHONFAULTHANDLER`: on this signal it prints where each thread is.
            self.process.send_signal(signal.SIGABRT)
            self.process.wait(timeout=30)
            raise AssertionError(
                f"a request failed or was never answered: {failures!r}\n"
                + self.log.read_text("utf-8")
            )

    def close(self) -> None:
        if self.process is not None:
            self.process.kill()
            self.process.wait(timeout=30)


@pytest.fixture
def daemon(tmp_path):
    made = _Daemon(tmp_path)
    try:
        made.start()
        yield made
    finally:
        made.close()


def test_the_daemon_answers_through_uploads_and_new_and_deleted_sessions(daemon):
    with daemon.client() as api:
        project_id = api("POST", "/projects", {"name": "Shared"})["project_id"]

    def new_session(api) -> str:
        return api("POST", "/frames", {"project_id": project_id})["id"]

    def upload_file_after_file(api):
        frame_id = new_session(api)
        for _ in range(40):
            api("POST", "/uploads", _payload(frame_id, b"some text\n"))

    def open_and_delete_sessions(api):
        for _ in range(20):
            frame_id = new_session(api)
            api("POST", "/uploads", _payload(frame_id, b"some text\n"))
            api("DELETE", f"/frames/{frame_id}")

    daemon.together(*[upload_file_after_file, open_and_delete_sessions] * 2)


def test_the_daemon_answers_while_model_keys_are_saved_and_listed(daemon):
    with daemon.client() as api:
        made = api(
            "POST",
            "/model-profiles",
            {"name": "One", "provider": "claude", "api_key": "key-one"},
        )

    def save_keys(api):
        for number in range(200):
            path = f"/model-profiles/{made['id']}"
            assert api("PATCH", path, {"api_key": f"key-{number}"})["has_api_key"]

    def list_profiles(api):
        for _ in range(200):
            (profile,) = api("GET", "/model-profiles")["profiles"]
            assert profile["has_api_key"], "listed while its key was being replaced"

    daemon.together(save_keys, list_profiles, list_profiles)
