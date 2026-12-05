"""R6-LEAD-4: a status read while an environment build ends does not overwrite its result.

A recorded ``running`` build that nobody is running is reported
``interrupted``, and that is written back so the next read agrees. The check
read the record first and asked who was running second. A build that ended
between the two -- it writes its last state, then lets go of its lock -- was
seen as ``running`` with nobody running it, and ``interrupted`` was written
over the state it had just recorded. For good: the build had succeeded, or
failed with a reason, and every later read said it "stopped when OpenAI4S
stopped".

It takes a status read in a window a few instructions wide, and the workbench
polls the status while a build runs; ``start`` itself returns one. A full run
of the suite on Linux read ``interrupted`` once in
``test_no_package_manager_is_a_clear_failure``, where the build had failed
for want of a package manager. Nothing in that test stops a build, so this
race is the one way it can read that.

Now, when nobody holds the lock, the record is read once more before it is
judged: the build writes before it releases, so what is on disk then is its
last word.

Offline: the build is a stand-in that writes a fake prefix; nothing is
installed and nothing dials out.
"""

from __future__ import annotations

import threading
from pathlib import Path

from openai4s.kernel import env_provision as ep
from tests.test_env_provision import _popen, _specs, _verify


def _ends_during_the_next_read(provisioner: ep.Provisioner, release) -> list:
    """Make the build end between the next read of its record and the check."""

    read = provisioner._read_state
    reads: list = []

    def read_then_end():
        record = read()
        reads.append(record.get("state") if record else None)
        if len(reads) == 1:
            release.set()
            assert provisioner.wait(10)
        return record

    provisioner._read_state = read_then_end
    return reads


def test_a_build_that_fails_as_it_is_read_reads_failed(tmp_path):
    release = threading.Event()

    def none(_provisioner):
        assert release.wait(10)
        raise ep.ToolUnavailable("no conda, mamba or micromamba was found on PATH")

    provisioner = ep.Provisioner(
        tmp_path / "data", resolve_tool=none, specs=_specs(tmp_path)
    )
    provisioner.start()
    reads = _ends_during_the_next_read(provisioner, release)

    status = provisioner.status()

    # The first read was of a build still running: the race this is about.
    assert reads[0] == ep.RUNNING
    assert status["state"] == ep.FAILED
    assert status["error_code"] == ep.ERR_NO_TOOL
    # And nothing else was written over it: a new reader agrees.
    again = ep.Provisioner(tmp_path / "data").status()
    assert again["state"] == ep.FAILED and again["error_code"] == ep.ERR_NO_TOOL


def test_a_build_that_succeeds_as_it_is_read_reads_succeeded(tmp_path):
    release = threading.Event()
    calls: list = []

    def tool(_provisioner):
        assert release.wait(10)
        return "/opt/conda/bin/mamba", "path"

    provisioner = ep.Provisioner(
        tmp_path / "data",
        resolve_tool=tool,
        specs=_specs(tmp_path),
        popen=_popen(calls),
        verify=_verify,
    )
    provisioner.start(["python"])
    reads = _ends_during_the_next_read(provisioner, release)

    status = provisioner.status()

    assert reads[0] == ep.RUNNING
    assert status["state"] == ep.SUCCEEDED, status
    assert ep.Provisioner(tmp_path / "data").status()["state"] == ep.SUCCEEDED


def test_a_build_nobody_is_running_still_reads_interrupted(tmp_path):
    """The rule itself stands: a record left ``running`` by a dead process."""

    release = threading.Event()

    def never(_provisioner):
        release.wait(10)
        raise ep.ToolUnavailable("not reached in this test's lifetime")

    first = ep.Provisioner(
        tmp_path / "data", resolve_tool=never, specs=_specs(tmp_path)
    )
    first.start()
    record = Path(first.state_path).read_text("utf-8")
    release.set()
    assert first.wait(10)
    # What a daemon killed mid-build leaves: the record as it was while
    # running, and nobody holding the lock.
    Path(first.state_path).write_text(record, "utf-8")

    status = ep.Provisioner(tmp_path / "data").status()

    assert status["state"] == ep.INTERRUPTED
    assert status["error_code"] == ep.ERR_INTERRUPTED
    assert ep.Provisioner(tmp_path / "data").status()["state"] == ep.INTERRUPTED
