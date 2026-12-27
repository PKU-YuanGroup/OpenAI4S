"""An upload can stop anywhere, and the daemon starts again without losing a file.

An upload, an edit on the page and a restore write a journal before they touch a
file, and the next start settles the journal of one that was interrupted. Up to
1.0.4 a start gave up when a file was not as the journal had it: a program had
written to the old file, its name was a long one, another branch was open. The
daemon did not start any more, and nothing told the person what to do. A start
could also delete a file that somebody else had put there since.

These tests stop real uploads of a real gateway at a step on the disk, like a
process that ends or a disk that fails, and start another one on the same folder.
"""

from __future__ import annotations

import errno
import itertools
import json
import os
import re
import shutil
import threading
import time
from contextlib import contextmanager
from pathlib import Path

import pytest

from openai4s.config import Config, LLMConfig
from openai4s.sdk.bash import _workspace_snapshot as command_sees
from openai4s.server import gateway as gateway_mod
from openai4s.server.artifacts import ArtifactManager, ArtifactOperationError
from openai4s.storage.snapshots import WorkspaceCAS

NAME = "late.txt"
#: 79 characters, and 229 bytes, which is what Linux counts.
TITLE = "\u7814" * 75 + ".txt"
#: 255 bytes, as long as a name can be.
LONGEST = "n" * 251 + ".txt"
REFUSED = "artifact upload recovery could not be verified"


class _Hub:
    def emitter(self, root_frame_id):
        return lambda event: None

    def broadcast(self, root_frame_id, event):
        del root_frame_id, event

    def has_subscriber(self, root_frame_id):
        return False

    def drop_frame(self, root_frame_id):
        del root_frame_id


class _Ended(BaseException):
    """The process ended here."""


class _Disk:
    """What one thread changes on the disk, step by step, and a fault at a step.

    A step is called by what it does for an upload, whatever the files are called.
    """

    CALLS = ("open", "stat", "lstat", "readlink", "mkdir", "rename", "replace")

    def __init__(self, monkeypatch) -> None:
        self.thread = None
        self.steps: list[str] = []
        self.hooks: dict = {}
        self.error: BaseException | None = None
        self.longest_name = 10_000
        #: The error that the disk answers with whenever it is asked for a name.
        self.answers: dict[str, int] = {}
        for name in (*self.CALLS, "unlink"):
            call = getattr(os, name)
            watched = self._watched(name, call)
            for supports in ("supports_dir_fd", "supports_follow_symlinks"):
                if call in getattr(os, supports):
                    known = {watched, *getattr(os, supports)}
                    monkeypatch.setattr(os, supports, known)
            monkeypatch.setattr(os, name, watched)

    def _watched(self, name, call):
        def watched(path, *args, **kwargs):
            if threading.get_ident() != self.thread or isinstance(path, int):
                return call(path, *args, **kwargs)
            paths = (path, args[0]) if name in ("rename", "replace") else (path,)
            names = [os.path.basename(os.fspath(item)) for item in paths]
            for item in names:
                answer = self.answers.get(item)
                if len(os.fsencode(item)) > self.longest_name:
                    answer = errno.ENAMETOOLONG
                if answer is not None:
                    raise OSError(answer, os.strerror(answer))
            step = self._meaning(name, *names)
            if name == "open" and args[0] & os.O_CREAT:
                step = "create"
            if step is None:
                return call(path, *args, **kwargs)
            self._reached("before", step)
            try:
                return call(path, *args, **kwargs)
            finally:
                self._reached("after", step)

        return watched

    @staticmethod
    def _meaning(call, name, to="") -> str | None:
        if call == "unlink":
            kinds = {".json": "journal", ".backup": "backup", ".part": "stage"}
            return "drop " + kinds.get(os.path.splitext(name)[1], "file")
        if not to:
            return None
        if to.endswith(".json"):
            return "write journal"
        if to.startswith("v-"):
            return "store"
        if to.endswith(".backup"):
            return "set aside"
        return "give back" if name.endswith(".backup") else "publish"

    def _reached(self, when, step) -> None:
        if self.error is not None:
            raise self.error
        if when == "before":
            self.steps.append(step)
        for key in ((when, step), (when, len(self.steps))):
            if key in self.hooks:
                # What it does itself is no step.
                act, watched, self.thread = self.hooks.pop(key), self.thread, None
                try:
                    act()
                finally:
                    self.thread = watched

    @contextmanager
    def at(self, when, step, act):
        """Call ``act`` before or after a step, by its meaning or by its number."""
        self.steps, self.hooks = [], {(when, step): act}
        self.thread = threading.get_ident()
        try:
            yield
        finally:
            self.thread, self.hooks, self.error = None, {}, None

    def _from_here(self, error) -> None:
        self.error = error
        raise error

    def ends(self, when, step):
        """The process ends there: nothing after it is done either."""
        return self.at(when, step, lambda: self._from_here(_Ended()))

    def breaks(self, when, step):
        """The disk fails there, and from there on."""
        broken = OSError(errno.EIO, os.strerror(errno.EIO))
        return self.at(when, step, lambda: self._from_here(broken))

    def fails(self, when, step):
        """The disk fails there, once."""

        def fail():
            raise OSError(errno.EIO, os.strerror(errno.EIO))

        return self.at(when, step, fail)

    def every_fault(self, fault):
        """That fault before and after the first change, the second, and so on."""
        for number in itertools.count(1):
            yield fault("before", number)
            yield fault("after", number)


class _Daemon:
    """An installation with one session, and the gateway that runs on it."""

    def __init__(self, data: Path, frame: str | None = None) -> None:
        self.data = data
        self.start()
        self.frame = frame or self.store.new_frame(
            kind="turn", project_id="default", status="ready"
        )
        self.folder = self.runner.workspace_for(self.frame)
        self.versions = self.runner.artifacts.versions_dir()

    def start(self) -> None:
        config = Config(
            data_dir=self.data,
            llm=LLMConfig(provider="deepseek", api_key="test-key"),
        )
        self.runner = gateway_mod.SessionRunner(
            config, _Hub(), start_idle_sweeper=False
        )
        self.store = self.runner.store

    def stop(self) -> None:
        self.runner.close()
        self.store.close()

    def restart(self) -> None:
        self.stop()
        self.start()

    def upload(self, name, text, **more) -> str:
        payload = {"frame_id": self.frame, "filename": name, "content_text": text}
        return self.runner.artifacts.upload({**payload, **more})["artifact_id"]

    def files(self) -> dict[str, str]:
        """Everything in the session's folder."""
        return {path.name: path.read_text("utf-8") for path in self.folder.iterdir()}

    def stored(self) -> dict[str, str]:
        """The stored text of every version of the session."""
        rows = self.store.list_root_artifact_versions(self.frame).values()
        return {
            row["version_id"]: Path(row["snapshot_path"]).read_text("utf-8")
            for row in itertools.chain(*rows)
        }

    def listed(self) -> dict[str, str]:
        """What the session lists, each with the stored text of its current version."""
        stored = self.stored()
        return {
            row["filename"]: stored[row["latest_version_id"]]
            for row in self.store.list_artifacts({"root_frame_id": self.frame})
        }

    def left_over(self) -> list[str]:
        """What is in the version store and belongs to no version, like a journal."""
        stored = self.stored()
        return sorted(
            path.name
            for path in self.versions.iterdir()
            if path.name.split("__")[0] not in stored
        )

    def journal(self) -> Path:
        (journal,) = self.versions.glob(".upload-v-*.json")
        return journal


@pytest.fixture(scope="module")
def blank(tmp_path_factory):
    """An installation to copy: to make its database takes longer than a test."""
    daemon = _Daemon(tmp_path_factory.mktemp("blank"))
    daemon.stop()
    return daemon


@pytest.fixture
def install(blank, tmp_path):
    made = []

    def new(name="data"):
        shutil.copytree(blank.data, tmp_path / name)
        made.append(_Daemon(tmp_path / name, blank.frame))
        return made[-1]

    yield new
    for daemon in made:
        daemon.stop()


@pytest.fixture
def daemon(install):
    return install()


@pytest.fixture
def disk(monkeypatch):
    return _Disk(monkeypatch)


# The process ends --------------------------------------------------------------


@pytest.mark.parametrize(
    "had", ["nothing", "a version", "a version and changes", "a version to edit"]
)
def test_the_daemon_starts_wherever_an_upload_ended(install, disk, had):
    """The file is then as it was, with what a program wrote to it, or the new one."""
    for number, fault in enumerate(disk.every_fault(disk.ends)):
        daemon = install(str(number))
        artifact = daemon.upload(NAME, "one\n") if had != "nothing" else None
        listed = daemon.listed()
        program = open(daemon.folder / NAME, "a") if "changes" in had else None
        if program is not None:
            print("changed", file=program, flush=True)
        try:
            with fault:
                if had == "a version to edit":
                    assert daemon.runner.artifacts.edit(artifact, "two\n").get("ok")
                else:
                    daemon.upload(NAME, "two\n")
        except _Ended:
            pass
        else:
            break
        before = {} if had == "nothing" else {NAME: "one\n"}
        if program is not None:
            print("and changed", file=program, flush=True)
            program.close()
            before = {NAME: "one\nchanged\nand changed\n"}
        journaled = "write journal" in (disk.steps if number % 2 else disk.steps[:-1])

        daemon.restart()

        files = daemon.files()
        if journaled:
            assert daemon.left_over() == [], disk.steps
        else:
            # Without a journal nobody knows of the two copies. Nothing lists them.
            files = {key: files[key] for key in files if not key.startswith(".")}
        assert (files, daemon.listed()) in (
            (before, listed),
            ({NAME: "two\n"}, {NAME: "two\n"}),
        ), disk.steps
        daemon.upload(NAME, "three\n")
        assert daemon.listed() == {NAME: "three\n"}
    assert daemon.listed() == {NAME: "two\n"}
    assert number == 2 * len(disk.steps)


@pytest.mark.parametrize("fault", ["ends", "breaks"])
def test_a_start_that_fails_is_finished_by_the_next(install, disk, fault):
    for number, fails in enumerate(disk.every_fault(getattr(disk, fault))):
        daemon = install(str(number))
        daemon.upload(NAME, "one\n")
        (daemon.folder / NAME).write_text("changed\n")
        with pytest.raises(_Ended), disk.ends("after", "publish"):
            daemon.upload(NAME, "two\n")
        daemon.stop()
        try:
            with fails:
                daemon.start()
        except (_Ended, OSError, RuntimeError):
            daemon.start()
        else:
            break
        assert daemon.files() == {NAME: "changed\n"}, disk.steps
        assert daemon.listed() == {NAME: "one\n"}
        assert daemon.left_over() == []
    assert number == 2 * len(disk.steps) > 0


@pytest.mark.parametrize("was", ["interrupted", "done"])
@pytest.mark.parametrize("error", [errno.EIO, errno.EACCES], ids=["broken", "closed"])
def test_a_start_without_an_answer_of_the_disk_changes_nothing(
    daemon, disk, was, error
):
    """A broken disk keeps the daemon from starting. A file that is closed does not:
    a Cell can close the files of its session, and must not keep everybody out."""
    daemon.upload(NAME, "one\n")
    if was == "done":
        _done_but_for_the_journal(daemon, disk, "two\n")
    else:
        with pytest.raises(_Ended), disk.ends("after", "publish"):
            daemon.upload(NAME, "two\n")
    journal, files = daemon.journal(), daemon.files()
    payload = json.loads(journal.read_text("utf-8"))
    daemon.stop()
    disk.answers = {Path(payload["final" if was == "done" else "target"]).name: error}
    with disk.at("before", "nothing", None):
        if error == errno.EIO:
            with pytest.raises(RuntimeError, match=REFUSED):
                daemon.start()
        else:
            daemon.start()
            daemon.stop()
    assert journal.exists()
    assert daemon.files() == files

    daemon.start()

    assert (
        daemon.files()
        == daemon.listed()
        == {NAME: "two\n" if was == "done" else "one\n"}
    )
    assert daemon.left_over() == []


# Somebody else's file has the name ---------------------------------------------


@pytest.mark.parametrize("had", ["nothing", "a version", "a version and changes"])
@pytest.mark.parametrize(
    "way",
    [
        "another file",
        "one that nobody may read",
        "written in place",
        "the same file again",
    ],
)
def test_a_start_leaves_a_file_that_is_not_of_the_upload(daemon, disk, had, way):
    """Also when the person helped themselves, and copied the file there by hand."""
    file = daemon.folder / NAME
    if had != "nothing":
        daemon.upload(NAME, "one\n")
    if "changes" in had:
        file.write_text("changed\n")
    with pytest.raises(_Ended), disk.ends("after", "publish"):
        daemon.upload(NAME, "two\n")
    if way in ("another file", "one that nobody may read"):
        file.unlink()
    theirs = "two\n" if way == "the same file again" else "of somebody else\n"
    file.write_text(theirs)
    later = time.time() + 60
    os.utime(file, (later, later))
    if way == "one that nobody may read":
        file.chmod(0)  # not even to be read, to find out whose it is

    daemon.restart()

    file.chmod(0o600)
    files = daemon.files()
    assert files.pop(NAME) == theirs
    # The changes were in no version. Their only copy is not thrown away.
    assert list(files.values()) == (["changed\n"] if "changes" in had else [])
    assert all(name.startswith(".") for name in files)
    assert daemon.listed() == ({} if had == "nothing" else {NAME: "one\n"})
    assert daemon.left_over() == []


@pytest.mark.parametrize("had", ["nothing", "a version"])
def test_the_next_upload_keeps_its_file_after_one_that_failed(daemon, disk, had):
    """The disk failed, also when the first one was to be taken back."""
    if had != "nothing":
        daemon.upload(NAME, "one\n")
    with pytest.raises(Exception), disk.breaks("after", "publish"):
        daemon.upload(NAME, "two\n")
    daemon.upload(NAME, "three\n")

    daemon.restart()

    assert daemon.files() == daemon.listed() == {NAME: "three\n"}
    assert daemon.left_over() == []


def test_uploads_that_failed_one_after_the_other_are_all_taken_back(daemon, disk):
    daemon.upload(NAME, "one\n")
    for text in ("two\n", "three\n", "four\n"):
        with pytest.raises(Exception), disk.breaks("after", "publish"):
            daemon.upload(NAME, text)

    daemon.restart()

    assert daemon.files() == daemon.listed() == {NAME: "one\n"}
    assert daemon.left_over() == []


def test_a_file_that_became_a_version_since_is_not_taken_back(daemon, disk):
    """A Cell found what the failed upload had left, and it is in the list now."""
    daemon.upload(NAME, "one\n")
    with pytest.raises(Exception), disk.breaks("after", "publish"):
        daemon.upload(NAME, "two\n")
    state = daemon.runner._state(daemon.frame, "default")
    daemon.runner.artifacts.capture_collected(
        state, [str(daemon.folder / NAME)], lambda event: None
    )
    assert daemon.listed() == {NAME: "two\n"}

    daemon.restart()

    assert daemon.files() == daemon.listed() == {NAME: "two\n"}
    assert daemon.left_over() == []


# Long names --------------------------------------------------------------------


@pytest.mark.parametrize("name", [TITLE, LONGEST], ids=["title", "longest"])
@pytest.mark.parametrize("system", ["this", "Linux"])
def test_a_long_name_is_uploaded_edited_and_restored(daemon, disk, name, system):
    """Linux allows 255 bytes for a name, and macOS 255 characters."""
    if system == "Linux":
        disk.longest_name = 255
    with disk.at("before", "nothing", None):
        artifact = daemon.upload(name, "one\n")
        (first,) = daemon.stored()
        daemon.upload(name, "two\n")
        assert daemon.files() == daemon.listed() == {name: "two\n"}
        saved = daemon.runner.artifacts.edit(artifact, "three\n")
        assert saved.get("ok"), saved
        assert daemon.files() == daemon.listed() == {name: "three\n"}
        restored = daemon.runner.artifacts.restore(artifact, first)
        assert restored.get("ok"), restored
        assert daemon.files() == daemon.listed() == {name: "one\n"}
        assert daemon.left_over() == []
        with pytest.raises(_Ended), disk.ends("after", "publish"):
            daemon.upload(name, "two\n")
    with disk.at("before", "nothing", None):
        daemon.restart()
    assert daemon.files() == daemon.listed() == {name: "one\n"}
    assert daemon.left_over() == []


def test_a_name_that_the_disk_does_not_take_is_refused(daemon):
    with pytest.raises(ArtifactOperationError) as refused:
        daemon.upload("n" * 256, "one\n")
    assert refused.value.code == 400
    assert daemon.files() == daemon.listed() == {}
    assert daemon.left_over() == []


def test_a_start_settles_what_1_0_4_left_of_a_long_name(daemon, disk):
    """The upload had answered 200, and the backup's name was longer than Linux allows."""
    disk.longest_name = 255
    with disk.fails("before", "drop journal"):
        daemon.upload(TITLE, "one\n")
    journal = daemon.journal()
    payload = json.loads(journal.read_text("utf-8"))
    version = payload["version_id"]
    payload["staged"] = str(daemon.folder / f"{TITLE}.0123abcd.part")
    payload["backup"] = str(daemon.folder / f".{TITLE}.upload-{version}.backup")
    payload["pending"] = str(daemon.versions / f".pending-{'0' * 32}___.txt")
    assert payload["final"] == str(daemon.versions / f"{version}___.txt")
    journal.write_text(json.dumps(payload), "utf-8")

    with disk.at("before", "nothing", None):
        daemon.restart()

    assert daemon.files() == daemon.listed() == {TITLE: "one\n"}
    assert daemon.left_over() == []


# A program writes to the old file ----------------------------------------------


@pytest.mark.parametrize("since", ["before the upload", "during the upload"])
def test_an_upload_that_fails_gives_the_old_file_back_as_it_is(daemon, disk, since):
    daemon.upload(NAME, "one\n")
    with open(daemon.folder / NAME, "a") as program:

        def fail_after_a_write():
            print("changed", file=program, flush=True)
            raise OSError(errno.EIO, os.strerror(errno.EIO))

        if since == "before the upload":
            print("changed", file=program, flush=True)
            fault = disk.fails("after", "publish")
        else:
            fault = disk.at("after", "publish", fail_after_a_write)
        with pytest.raises(ArtifactOperationError), fault:
            daemon.upload(NAME, "two\n")

        assert daemon.files() == {NAME: "one\nchanged\n"}
        assert daemon.listed() == {NAME: "one\n"}
        assert daemon.left_over() == []
        # It is the same file, not a copy: the program goes on writing to it.
        print("and changed", file=program, flush=True)
        assert daemon.files() == {NAME: "one\nchanged\nand changed\n"}


@pytest.mark.parametrize("when", ["set aside", "publish", "drop backup"])
def test_an_upload_is_done_although_a_program_writes_to_the_old_file(
    daemon, disk, when
):
    daemon.upload(NAME, "one\n")
    with open(daemon.folder / NAME, "a") as program:
        writes = lambda: print("changed", file=program, flush=True)  # noqa: E731
        with disk.at("before", when, writes):
            daemon.upload(NAME, "two\n")

    assert daemon.files() == daemon.listed() == {NAME: "two\n"}
    assert daemon.left_over() == []


def test_an_upload_is_done_although_a_program_replaced_the_new_file(daemon, disk):
    daemon.upload(NAME, "one\n")

    def replace():
        (daemon.folder / "draft").write_text("of a program\n")
        os.replace(daemon.folder / "draft", daemon.folder / NAME)

    with disk.at("before", "drop backup", replace):
        daemon.upload(NAME, "two\n")

    assert daemon.files() == {NAME: "of a program\n"}
    assert daemon.listed() == {NAME: "two\n"}
    assert daemon.left_over() == []


def test_a_file_that_comes_while_one_is_borrowed_is_not_replaced(daemon, disk):
    """`host.materialise_artifact` never replaces a file: it asked before."""
    daemon.upload("lent.txt", "of the other session\n")
    (lent,) = daemon.stored()
    frame = daemon.store.new_frame(kind="turn", project_id="default", status="ready")
    folder = daemon.runner.workspace_for(frame)
    comes = lambda: (folder / NAME).write_text("of a Cell\n")  # noqa: E731

    with pytest.raises(ArtifactOperationError), disk.at("after", "store", comes):
        daemon.runner.artifacts.materialise_version(
            source_version_id=lent,
            filename=NAME,
            frame_id=frame,
            workspace_frame_id=frame,
            project_id="default",
            raw=b"of the other session\n",
        )

    assert [path.name for path in folder.iterdir()] == [NAME]
    assert (folder / NAME).read_text() == "of a Cell\n"
    assert not daemon.store.list_artifacts({"root_frame_id": frame})
    assert daemon.left_over() == []


# An upload that was done, and only its journal was left ------------------------


def _done_but_for_the_journal(daemon, disk, text="uploaded\n") -> str:
    with disk.breaks("before", "drop journal"):
        return daemon.upload(NAME, text)


@pytest.mark.parametrize("over", ["nothing", "a file in no version"])
@pytest.mark.parametrize("since", ["nothing", "a Cell", "deleted by a Cell", "upload"])
def test_an_upload_that_was_done_stays_whatever_came_after(daemon, disk, over, since):
    if over != "nothing":
        (daemon.folder / NAME).write_text("dropped in\n")
    _done_but_for_the_journal(daemon, disk)
    if since == "a Cell":
        (daemon.folder / NAME).write_text("of a Cell\n")
    elif since == "deleted by a Cell":
        (daemon.folder / NAME).unlink()
    elif since == "upload":
        daemon.upload(NAME, "the next one\n")
    files, listed, stored = daemon.files(), daemon.listed(), daemon.stored()
    assert "uploaded\n" in stored.values()

    daemon.restart()

    assert (daemon.files(), daemon.listed()) == (files, listed)
    assert daemon.stored() == stored
    assert daemon.left_over() == []


def test_an_artifact_with_other_versions_is_not_deleted_with_the_first(daemon, disk):
    """After going back to a checkpoint the first version is the current one again."""
    _done_but_for_the_journal(daemon, disk)
    domain = daemon.runner.session_domain
    checkpoint = domain.create_checkpoint(daemon.frame)["checkpoint_id"]
    artifact = daemon.upload(NAME, "the next one\n")
    domain.create_checkpoint(daemon.frame)
    assert domain.revert_apply(daemon.frame, target_checkpoint_id=checkpoint)["ok"]
    stored = daemon.stored()
    assert sorted(stored.values()) == ["the next one\n", "uploaded\n"]
    assert daemon.files() == daemon.listed() == {NAME: "uploaded\n"}

    daemon.restart()

    assert daemon.stored() == stored
    assert daemon.files() == daemon.listed() == {NAME: "uploaded\n"}
    assert daemon.left_over() == []
    # And the store itself refuses it, whoever asks.
    (first,) = (version for version, text in stored.items() if text == "uploaded\n")
    with pytest.raises(RuntimeError):
        daemon.store.rollback_artifact_upload(
            artifact_id=artifact,
            version_id=first,
            previous_version_id=None,
            previous_updated_at=None,
            previous_filename=None,
            previous_content_type=None,
        )
    assert daemon.stored() == stored
    assert daemon.listed() == {NAME: "uploaded\n"}


@pytest.mark.parametrize("now", ["as it was published", "changed by a Cell", "gone"])
@pytest.mark.parametrize("had", ["nothing", "a version"])
def test_an_upload_whose_stored_copy_is_gone(daemon, disk, had, now):
    """A power cut can lose it. The published file is then the only good copy."""
    if had != "nothing":
        daemon.upload(NAME, "one\n")
    with disk.breaks("before", "drop backup" if had != "nothing" else "drop journal"):
        daemon.upload(NAME, "uploaded\n")
    final = Path(json.loads(daemon.journal().read_text("utf-8"))["final"])
    final.unlink()
    file = daemon.folder / NAME
    if now == "changed by a Cell":
        file.write_text("of a Cell\n")
    elif now == "gone":
        file.unlink()

    daemon.restart()

    kept = {"as it was published": "uploaded\n", "changed by a Cell": "of a Cell\n"}
    old = {} if had == "nothing" else {NAME: "one\n"}
    assert daemon.files() == ({NAME: kept[now]} if now in kept else old)
    assert not list(daemon.versions.glob(".*"))
    if now != "as it was published":
        assert daemon.listed() == old
    else:
        (row,) = daemon.store.list_artifacts({"root_frame_id": daemon.frame})
        version = daemon.store.version_meta(row["latest_version_id"])
        assert version["snapshot_path"] == str(final)


# The session has moved on, or the installation ---------------------------------


@pytest.mark.parametrize("on", ["the main line", "a branch"])
def test_an_upload_is_taken_back_on_a_branch_that_is_not_open(daemon, disk, on):
    runner, domain = daemon.runner, daemon.runner.session_domain
    daemon.upload(NAME, "one\n")
    checkpoint = domain.create_checkpoint(daemon.frame)["checkpoint_id"]
    branch = domain.fork_branch(
        root_frame_id=daemon.frame, from_checkpoint_id=checkpoint
    )["branch_id"]
    if on == "a branch":
        runner.activate_session_branch(daemon.frame, "default", branch)
        daemon.folder = runner.workspace_for_branch(daemon.frame, branch)
    assert daemon.files() == {NAME: "one\n"}
    with pytest.raises(Exception), disk.breaks("after", "publish"):
        daemon.upload(NAME, "two\n")
    runner.activate_session_branch(
        daemon.frame, "default", daemon.frame if on == "a branch" else branch
    )

    daemon.restart()

    assert daemon.files() == {NAME: "one\n"}
    assert daemon.left_over() == []


@pytest.mark.parametrize("since", ["the session is deleted", "gone", "a link"])
def test_a_start_with_an_upload_into_a_folder_that_is_gone(
    daemon, disk, tmp_path, since
):
    daemon.upload(NAME, "one\n")
    with pytest.raises(Exception), disk.breaks("after", "publish"):
        daemon.upload(NAME, "two\n")
    folder, other = daemon.folder, tmp_path / "other"
    if since == "the session is deleted":
        daemon.runner.delete_session(daemon.frame)
        assert not folder.exists()
    else:
        folder.rename(other)
        if since == "a link":
            folder.symlink_to(other, target_is_directory=True)
    kept = {path.name: path.read_text("utf-8") for path in other.glob("*")}

    daemon.restart()

    assert daemon.left_over() == []
    assert {path.name: path.read_text("utf-8") for path in other.glob("*")} == kept
    if since == "a link":
        assert "two\n" in kept.values()


def test_a_start_with_other_numbers_for_the_same_disk(daemon, disk):
    """A disk can get another device number at the next boot, or in a container."""
    daemon.upload(NAME, "one\n")
    with pytest.raises(_Ended), disk.ends("after", "publish"):
        daemon.upload(NAME, "two\n")
    journal = daemon.journal()
    payload = json.loads(journal.read_text("utf-8"))
    for key in ("published_dev", "final_dev", "target_parent_dev"):
        payload[key] += 1
    journal.write_text(json.dumps(payload), "utf-8")

    daemon.restart()

    assert daemon.files() == daemon.listed() == {NAME: "one\n"}
    assert daemon.left_over() == []


def test_a_start_after_the_data_directory_was_moved(daemon, disk, tmp_path):
    with pytest.raises(_Ended), disk.ends("after", "publish"):
        daemon.upload(NAME, "two\n")
    daemon.stop()
    daemon.data = daemon.data.rename(tmp_path / "moved")
    daemon.start()
    daemon.folder = daemon.runner.workspace_for(daemon.frame)
    daemon.versions = daemon.runner.artifacts.versions_dir()
    assert daemon.files() == daemon.listed() == {}
    assert daemon.left_over() == []


# Journals that are not to be settled -------------------------------------------


def _writer_of_a_run(daemon, folder):
    """The writer that a run on the command line makes for the folder it works in."""
    return ArtifactManager(
        data_dir=daemon.data,
        store=daemon.store,
        workspace_for=lambda _frame: folder,
        broadcast=lambda _frame, _event: None,
        guess_content_type=lambda _name: "text/plain",
        checksum=lambda _path: "",
        allow_external_workspace_root=True,
    )


def test_the_daemon_and_a_run_leave_the_journals_of_the_other(daemon, disk, tmp_path):
    """Neither knows the folders of the other, so it cannot settle them. It starts."""
    folder = tmp_path / "project"
    folder.mkdir()
    with pytest.raises(_Ended), disk.ends("after", "publish"):
        _writer_of_a_run(daemon, folder).upload(
            {
                "frame_id": daemon.frame,
                "filename": "of-the-run.txt",
                "content_text": "1",
            }
        )
    of_the_run = daemon.journal()
    daemon.restart()
    assert (folder / "of-the-run.txt").exists() and of_the_run.exists()
    with pytest.raises(Exception), disk.breaks("after", "publish"):
        daemon.upload(NAME, "two\n")

    _writer_of_a_run(daemon, folder)

    assert not list(folder.iterdir())
    assert daemon.files() == {NAME: "two\n"}
    daemon.restart()
    assert daemon.files() == daemon.listed() == {}
    assert daemon.left_over() == []


def _elsewhere(daemon, payload):
    """Journals of a target that is not in the folder of its session."""
    paths = [payload[key] for key in ("target", "staged", "backup")]
    for name, folder in (
        ("another session", daemon.runner.workspace_for("f-other")),
        ("the data directory", daemon.data),
        ("outside", daemon.data.parent / "outside"),
    ):
        folder.mkdir(exist_ok=True)
        targets = [str(folder / Path(path).name) for path in paths]
        yield name, dict(zip(("target", "staged", "backup"), targets, strict=True))
    for frame in ("f-other", f"{daemon.frame}/../f-other", "/", None):
        yield f"session {frame}", {"workspace_frame_id": frame, "frame_id": frame}


def _planted(daemon, payload):
    folder, versions = daemon.folder, daemon.versions
    other = daemon.runner.workspace_for("f-other")
    stored = next(iter(daemon.stored()))
    yield "the folder itself", {"target": str(folder)}
    yield "a file beside it as the staged copy", {"staged": str(folder / "other.txt")}
    yield "a file beside it as the backup", {"backup": str(folder / "other.txt")}
    yield "a backup somewhere else", {
        "backup": str(other / Path(payload["backup"]).name)
    }
    yield "the backup as the target", {"target": payload["backup"]}
    yield "the staged copy as the target", {"target": payload["staged"]}
    yield "the stored copy of another version", {
        "final": str(next(versions.glob(f"{stored}__*")))
    }
    yield "the stored copy of another version as pending", {
        "pending": str(next(versions.glob(f"{stored}__*")))
    }
    yield "a stored copy in the session's folder", {
        "final": str(folder / Path(payload["final"]).name)
    }
    yield "another version", {"version_id": stored}
    yield "no inode", {"published_ino": 0}
    yield "a later format", {"schema_version": 5}


@pytest.mark.parametrize("journals", [_planted, _elsewhere])
def test_a_journal_that_no_upload_writes_changes_nothing(daemon, disk, journals):
    """One that is damaged keeps the daemon from starting, and only that one does."""
    for folder in (daemon.runner.workspace_for("f-other"), daemon.data):
        (folder / NAME).write_text("of somebody else\n")
    daemon.upload("other.txt", "other\n")
    daemon.upload(NAME, "one\n")
    with pytest.raises(Exception), disk.breaks("after", "publish"):
        daemon.upload(NAME, "two\n")
    journal = daemon.journal()
    payload = json.loads(journal.read_text("utf-8"))
    changes = dict(journals(daemon, payload))
    texts = {
        name: json.dumps({**payload, **change}) for name, change in changes.items()
    }
    if journals is _planted:
        texts["half of it"] = json.dumps(payload)[:-40]

    def everything():
        return {
            path: path.read_bytes() if path.is_file() else None
            for path in daemon.data.parent.rglob("*")
            if path != journal and "openai4s.db" not in path.name
        }

    before, stored = everything(), daemon.stored()
    for name, text in texts.items():
        journal.write_text(text, "utf-8")
        try:
            daemon.runner.artifacts.recover_upload_journals()
        except RuntimeError as error:
            assert journals is _planted and str(error) == REFUSED, name
        else:
            assert journals is _elsewhere, name
        assert journal.exists(), name
        assert everything() == before, name
        assert daemon.stored() == stored, name


# Around an upload --------------------------------------------------------------


def test_nothing_lists_the_copies_of_an_upload(daemon, disk):
    """A Cell or a command can end, and a checkpoint can be made, in the middle of an
    upload. What they find new in the folder counts as theirs."""
    daemon.upload(NAME, "one\n")
    manager, seen = daemon.runner.artifacts, []

    def look():
        hidden = [name for name in daemon.files() if name.startswith(".")]
        tree = WorkspaceCAS(daemon.data / "cas").capture(daemon.folder)
        names = {entry["path"] for entry in tree["entries"]}
        names.update(entry["path"] for entry in tree["skipped"])
        names.update(manager.snapshot(daemon.folder))
        names.update(command_sees(daemon.folder)[0])
        seen.append((len(hidden), {Path(name).name for name in names}))

    for step in ("write journal", "set aside", "publish", "drop backup"):
        with disk.at("before", step, look):
            daemon.upload(NAME, f"before {step}\n")
    assert [names - {NAME} for _copies, names in seen] == [set()] * 4
    assert [copies for copies, _names in seen] == [1, 1, 2, 1]


def test_a_name_in_other_capitals_is_the_same_file_or_another_one(daemon):
    """As the disk has it. On macOS and Windows an Artifact lost its file to a second
    one, whose name differed from its own only in the capitals."""
    artifact = daemon.upload(NAME, "one\n")
    same = (daemon.folder / NAME.upper()).exists()

    second = daemon.upload(NAME.upper(), "two\n")

    if same:
        assert second == artifact
        assert daemon.files() == daemon.listed() == {NAME: "two\n"}
        assert sorted(daemon.stored().values()) == ["one\n", "two\n"]
    else:
        assert second != artifact
        assert (
            daemon.files()
            == daemon.listed()
            == {
                NAME: "one\n",
                NAME.upper(): "two\n",
            }
        )
    # Another file is another Artifact, whatever its name looks like.
    assert daemon.upload("LATER.txt", "three\n") != artifact
