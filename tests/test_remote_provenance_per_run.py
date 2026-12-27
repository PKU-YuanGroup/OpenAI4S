"""Whose files say where a fold or a mutation score was computed.

`host.fold` and `host.score_mutations` run on another machine. The daemon notes
which one, and when a run is over its files get that note, so that Provenance can
name the machine and the engine for them.

There was one list of notes per session, and whoever registered files next took
all of it. What a background Cell had computed was never named on its own files,
and turned up on those of the next Cell, which had nothing to do with it.

The Cells here are real, and so are their kernels; only the machine is a stand-in.
What counts is what the page answers for each file.
"""

from __future__ import annotations

import gc
import hashlib
import json
import threading
from pathlib import Path

import pytest

import openai4s.agent.loop as loop_mod
from openai4s.agent.delegation_files import ChildWriteRegistry
from openai4s.compute import registry
from openai4s.host.remote_science import RemoteScienceService
from openai4s.host.run_evidence import RUN_EVIDENCE, RunEvidence
from openai4s.kernel import readiness
from openai4s.server import gateway as gateway_mod
from openai4s.server.artifacts import ArtifactManager, keep_run_evidence
from openai4s.tools.registry import execute_tool_call
from tests.test_compute_cancel_ended_job import _until
from tests.test_compute_task_centre import _Client
from tests.test_host_remote_science_service import fold_output, mutation_output, process

# The machine is a stand-in, so what the routes answer here is not evidence for
# the captured response contract.
pytestmark = pytest.mark.stubbed_backend

STAGE_1 = "OPENAI4S_STAGE1_TRUSTED_DELIVERY"
EITHER_DELIVERY = pytest.mark.parametrize(
    "session", [None, STAGE_1], ids=["default", "stage 1"], indirect=True
)
IMPORTS = "import os, pathlib, subprocess, threading, time\n"
WAIT = "while not pathlib.Path({0!r}).exists():\n    time.sleep(0.01)\n"
WRITE = "pathlib.Path({0!r}).write_text(folded)\n"

#: The ways in which a Cell can put a result into a file, for which it is known
#: that this Cell did it: the kernel saw it, or the daemon wrote the file itself.
KNOWN = {
    "open": WRITE,
    "write_file": "host.write_file({0!r}, folded)\n",
    "edit_file": (
        "host.write_file({0!r}, 'TITLE' + folded)\n"
        "host.edit_file({0!r}, 'TITLE', 'REMARK')\n"
    ),
    "save_artifact": WRITE + "host.save_artifact({0!r})\n",
}
#: And those of which only the file can be seen afterwards.
UNKNOWN = {
    "thread": (
        "write = pathlib.Path({0!r}).write_text\n"
        "thread = threading.Thread(target=write, args=(folded,))\n"
        "thread.start(); thread.join()\n"
    ),
    "program": (
        "pathlib.Path('.copy').write_text(folded)\n"
        "subprocess.run(['cp', '.copy', {0!r}], check=True)\n"
    ),
    "rename": "pathlib.Path('.part').write_text(folded)\nos.replace('.part', {0!r})\n",
}


def _fold(name: str) -> str:
    """Code for a fold that can be told from every other one by its name."""
    return f"folded = host.fold('ACDE', name={name!r})['pdb']\n"


def _in_every_way(name: str) -> str:
    ways = {**KNOWN, **UNKNOWN}
    return "".join(ways[way].format(f"{name}-{way}.pdb") for way in ways)


def _all_of(name: str) -> dict[str, list[str]]:
    """What the files say when all of them are put down to the one run."""
    return dict.fromkeys((*KNOWN, *UNKNOWN), [name])


def _known_of(name: str) -> dict[str, list[str]]:
    """And when that is said only of those which are known to be its work."""
    return {**dict.fromkeys(KNOWN, [name]), **dict.fromkeys(UNKNOWN, [])}


def _nothing(_event) -> None:
    return None


class _Machine:
    """Answers at once, except that a job called `slow` waits to be let go."""

    #: What it says of itself, with every answer.
    ENVIRONMENT = {"cuda": "12.4", "packages": ["torch==2.5.1"], "temperature": 0.1}

    def __init__(self):
        self.asked, self.answer = threading.Event(), threading.Event()
        self.commands: list[str] = []

    def __call__(self, argv, **_kwargs):
        self.commands.append(argv[-1])
        if "/slow_" in argv[-1]:
            self.asked.set()
            assert self.answer.wait(60), "the machine was never told to answer"
        output = mutation_output if "/os-esm/" in argv[-1] else fold_output
        return process(output(provenance=json.dumps(self.ENVIRONMENT)))


class _Session:
    """One session of the workbench, and what its page says about the files."""

    def __init__(self, tmp_path, machine):
        self.client = client = _Client(tmp_path)
        client.store.set_setting("notebook_repl_enabled", "1")
        for service in ("fold", "score_mutations"):
            registry.set_capability(
                "gpu-box", service, {"script": "/run.sh"}, data_dir=client.cfg.data_dir
            )
        for tool in ("exec_background", "delegate"):
            rule = {"tool": tool, "pattern": "*", "decision": "allow"}
            assert client.post("/permissions", rule)[0] == 200
        self.machine = machine
        self.frame = client.session()
        self.state = client.runner._state(self.frame, "default")
        client.runner._ensure_runtime(self.state)
        self.workspace = Path(self.state.workspace)

    def cell(self, code: str) -> dict:
        """What a Cell of the agent's comes to."""
        ran = self.client.runner._execute_and_log(
            self.state, IMPORTS + code, "agent", _nothing
        )
        assert not ran["result"]["error"], ran["result"]["error"]
        assert RUN_EVIDENCE not in ran["result"], "that is for the daemon only"
        return ran

    def notebook_cell(self, code: str) -> dict:
        """A person's Cell, through the route, which also answers for one that died."""
        path = f"/frames/{self.frame}/kernel/execute"
        return self.client.post(path, {"code": IMPORTS + code, "wait": True})[1]

    def stop(self) -> None:
        owner = self.client.get(f"/frames/{self.frame}/execution")[1]["owner"]
        ticket = {name: owner[name] for name in ("execution_id", "owner")}
        assert self.client.post(f"/frames/{self.frame}/cancel", ticket)[0] == 200

    def launch(self, code: str):
        jobs = self.state.dispatcher._bg()
        return jobs._get(jobs.launch(IMPORTS + code)["exec_id"])

    def background(self, code: str):
        """A background Cell that did well, once it is over."""
        job = self.launch(code)
        assert job.finished.wait(60) and job.status == "done", job.error
        return job

    def tool(self, name: str, arguments: dict, before=lambda: None) -> None:
        """The agent's own tool call, and what happens just before it is served."""
        call = {"id": "call-1", "name": name, "arguments": arguments}

        def invoke():
            before()
            return execute_tool_call(self.state.dispatcher, call)

        self.client.runner._invoke_control_with_artifacts(
            self.state, call, _nothing, invoke
        )

    def versions(self, filename: str) -> list[dict]:
        """Newest first: which run each is recorded under, and the names of the
        folds and scores that the page puts it down to."""
        store = self.client.store
        artifact = store.artifact_by_filename(filename, self.frame, strict=True)
        assert artifact, f"{filename} is not on the list"
        listed = []
        for version in store.list_versions(artifact["artifact_id"]):
            status, env = self.client.get(
                f"/artifacts/{artifact['artifact_id']}/environment"
                f"?version={version['version_id']}"
            )
            if status == 404:
                assert env["code"] == "environment_snapshot_unavailable"
                env = {}
            directories = [origin["remote_dir"] for origin in env.get("remote") or []]
            listed.append(
                {
                    "origins": [
                        Path(one).name.rsplit("_", 1)[0] for one in directories
                    ],
                    "run": version["producing_cell_id"],
                    "frame": version["frame_id"],
                    "env": env,
                }
            )
        return listed

    def origins(self, filename: str) -> list[str]:
        return self.versions(filename)[0]["origins"]

    def origins_by_way(self, name: str) -> dict[str, list[str]]:
        return {way: self.origins(f"{name}-{way}.pdb") for way in (*KNOWN, *UNKNOWN)}

    def nothing_is_left(self) -> bool:
        """A Cell that computed nothing remotely gets nobody else's note."""
        ran = self.notebook_cell(
            "pathlib.Path('unrelated.txt').write_text(str(time.time_ns()))\n"
        )
        assert ran["cell"]["status"] == "ok", ran
        return self.origins("unrelated.txt") == []


@pytest.fixture
def session(tmp_path, monkeypatch, request):
    machine = _Machine()
    # On the class, since a sub-agent has a dispatcher of its own.
    monkeypatch.setattr(RemoteScienceService, "_runner", lambda self: machine)
    if getattr(request, "param", None):
        # Stage 1 asks for the full scientific environment before any Cell runs.
        monkeypatch.setenv(request.param, "1")
        monkeypatch.setattr(
            gateway_mod.SessionRunner,
            "require_standard_profile_readiness",
            lambda self: None,
        )
        monkeypatch.setattr(
            readiness, "standard_profile_readiness", lambda **_kwargs: {"ready": True}
        )
    made = _Session(tmp_path, machine)
    yield made
    machine.answer.set()
    made.client.runner.close()


# --------------------------------------------------------------------------
# one background Cell
# --------------------------------------------------------------------------


@EITHER_DELIVERY
def test_a_background_cells_files_name_the_machine_and_the_next_ones_do_not(session):
    job = session.background(_fold("mine") + _in_every_way("model"))

    assert session.nothing_is_left()
    assert session.origins_by_way("model") == _known_of("mine")
    for way in (*KNOWN, *UNKNOWN):
        newest, *earlier = session.versions(f"model-{way}.pdb")
        assert (way, newest["run"]) == (way, job.exec_id)
        # What it saved itself was on the list by then, without a machine.
        assert [one["origins"] for one in earlier] == [[]] * (way == "save_artifact")


def test_a_cell_can_launch_it_and_be_over_before_it_folds(session):
    code = IMPORTS + WAIT.format(".go") + _fold("mine") + WRITE.format("model.pdb")
    launched = session.cell(
        "pathlib.Path('table.csv').write_text('a,b')\n"
        f"print(host.exec_background({code!r})['exec_id'])\n"
    )
    job = session.state.dispatcher._bg()._get(launched["result"]["stdout"].strip())
    (session.workspace / ".go").touch()
    assert job.finished.wait(60) and job.status == "done", job.error

    for file, run, origins in (
        ("model.pdb", job.exec_id, ["mine"]),
        ("table.csv", launched["cell_id"], []),
    ):
        [version] = session.versions(file)
        assert (version["origins"], version["run"]) == (origins, run)


def test_a_background_cells_file_names_every_service_and_its_own_kernel(session):
    job = session.background(
        _fold("one")
        + _fold("two")
        + "scored = host.score_mutations('ACD', name='three')['scores_csv']\n"
        "pathlib.Path('table.csv').write_text(scored + folded)\n"
        "import sys\nprint(sys.executable)\n"
    )

    [version] = session.versions("table.csv")
    env = version["env"]
    assert version["origins"] == ["one", "two", "three"]
    assert [one["env"] for one in env["remote"]] == [session.machine.ENVIRONMENT] * 3
    assert [(origin["service"], origin["host"]) for origin in env["remote"]] == [
        ("fold", "gpu-box"),
        ("fold", "gpu-box"),
        ("score_mutations", "gpu-box"),
    ]
    # The kernel that wrote it is gone, and was not the session's.
    assert (env["source"], env["kind"]) == ("captured", "python")
    assert Path(env["interpreter"]).samefile(job.stdout_so_far().strip())
    assert env["package_count"] > 0
    assert not env.get("generation_id")
    assert "background" in env["provenance"]


def test_a_background_cell_that_computed_nothing_remotely_is_as_before(session):
    job = session.background("pathlib.Path('table.csv').write_text('a,b')\n")

    [version] = session.versions("table.csv")
    assert (version["env"], version["run"]) == ({}, job.exec_id)


def test_what_somebody_else_puts_there_meanwhile_is_not_its_work(session):
    """A connector, or a person: all that can be seen is that there is a new file."""
    mine = _Held(
        session, "background", "mine", _fold("mine") + WRITE.format("model.pdb")
    )
    mine.start()
    mine.work()
    (session.workspace / "by-hand.csv").write_text("a,b")
    mine.end()

    [version] = session.versions("by-hand.csv")
    assert (version["origins"], version["run"]) == ([], mine.run_id)
    assert session.origins("model.pdb") == ["mine"]


# --------------------------------------------------------------------------
# two at once
# --------------------------------------------------------------------------


class _Held:
    """A real Cell that starts, does its work, and ends when it is told to."""

    def __init__(self, session, kind, name, work, at_last=""):
        self.session, self.kind, self.name = session, kind, name
        self.code = (
            f"pathlib.Path('.{name}-started').touch()\n"
            f"{WAIT.format(f'.{name}-work')}"
            f"{work}"
            f"pathlib.Path('.{name}-worked').touch()\n"
            f"{WAIT.format(f'.{name}-end')}"
            f"{at_last}"
        )
        self.job = self.thread = None
        self.ran: dict = {}

    def _until_it_has(self, what):
        gate = self.session.workspace / f".{self.name}-{what}"
        _until(lambda: gate.exists() or self._is_over(), f"{self.name}: {what}", 60)
        assert gate.exists(), self.ran or self.job.error

    def _is_over(self):
        return self.job.finished.is_set() if self.job else not self.thread.is_alive()

    def start(self):
        if self.kind == "background":
            self.job = self.session.launch(self.code)
        else:
            self.thread = threading.Thread(
                target=lambda: self.ran.update(self.session.cell(self.code)),
                daemon=True,
            )
            self.thread.start()
        self._until_it_has("started")

    def work(self):
        (self.session.workspace / f".{self.name}-work").touch()
        self._until_it_has("worked")

    def end(self):
        (self.session.workspace / f".{self.name}-end").touch()
        if self.job:
            assert self.job.finished.wait(60) and self.job.status == "done"
        else:
            self.thread.join(60)
            assert self.ran, f"{self.name} did not end well"

    @property
    def run_id(self):
        return self.job.exec_id if self.job else self.ran["cell_id"]


#: What runs `a` and `b` do, in this order. Whoever ends first finds the other's
#: file, or it is not there yet, or it was there before the other started.
ORDERS = [
    "a starts, b starts, a works, b works, a ends, b ends",
    "a starts, b starts, a works, b works, b ends, a ends",
    "a starts, b starts, a works, a ends, b works, b ends",
    "a starts, b starts, b works, b ends, a works, a ends",
    "a starts, a works, b starts, b works, b ends, a ends",
    "b starts, b works, a starts, a works, a ends, b ends",
]


def _run_in_order(session, order, kinds, folds, number):
    runs = {}
    for which, kind, remote in zip("ab", kinds, folds):
        name = f"{which}{number}"
        result = _fold(name) if remote else f"folded = {name!r}\n"
        runs[which] = _Held(session, kind, name, result + WRITE.format(f"{name}.pdb"))
    for step in order.split(", "):
        which, does = step.split()
        getattr(runs[which], does.removesuffix("s"))()
    return runs


def _wrongly_named(session, orders, kinds, folds):
    """The files that do not say what they should, by the order it happened in."""
    wrong = []
    for number, order in enumerate(orders):
        runs = _run_in_order(session, order, kinds, folds, number)
        for run, remote in zip(runs.values(), folds):
            versions = session.versions(f"{run.name}.pdb")
            found = [(version["origins"], version["run"]) for version in versions]
            own = [run.name] if remote else []
            # The first to end puts whatever it finds on the list, as before. It
            # must not say of the other's file that it had computed that.
            earlier = [origins for origins, _run in found[1:]]
            right = found[0][0] == own and all(one in ([], own) for one in earlier)
            if not right or (remote and found[0][1] != run.run_id):
                wrong.append((order, run.name, run.run_id, found))
    return wrong


@pytest.mark.parametrize("folds", [(True, True), (True, False), (False, True)])
def test_a_cell_and_a_background_cell_at_once_each_name_their_own(session, folds):
    kinds = ("foreground", "background")
    assert _wrongly_named(session, ORDERS, kinds, folds) == []
    assert session.nothing_is_left()


@EITHER_DELIVERY
def test_two_background_cells_at_once_each_name_their_own(session):
    # Which of them is `a` makes no difference, so half of the orders will do.
    kinds = ("background", "background")
    assert _wrongly_named(session, ORDERS[::2], kinds, (True, True)) == []
    assert session.nothing_is_left()


@pytest.mark.parametrize("kind", ["foreground", "background"])
def test_no_guess_is_made_while_another_cell_is_running(session, kind):
    """A file of which nobody saw who wrote it could be that other Cell's."""
    others = {"foreground": "background", "background": "foreground"}[kind]
    mine = _Held(session, kind, "mine", _fold("mine") + _in_every_way("model"))
    other = _Held(session, others, "other", _fold("other"))
    for run in (other, mine):
        run.start()
        run.work()
    mine.end()

    assert session.origins_by_way("model") == _known_of("mine")
    other.end()
    assert session.origins_by_way("model") == _known_of("mine")


@pytest.mark.parametrize("remote", [True, False])
@pytest.mark.parametrize("wrote_last", ["the first to end", "the last to end"])
@pytest.mark.parametrize(
    "first, last",
    [
        ("foreground", "background"),
        ("background", "foreground"),
        ("background", "background"),
    ],
)
def test_a_file_that_both_wrote_names_no_machine(
    session, first, last, wrote_last, remote
):
    """Whoever is the last to end learns of the other one, but not who came last."""
    result = _fold("other") if remote else "folded = 'computed here'\n"
    other = _Held(session, first, "other", result + WRITE.format("both.pdb"))
    mine = _Held(session, last, "mine", _fold("mine") + WRITE.format("both.pdb"))
    for run in (mine, other):
        run.start()
    for run in (mine, other) if wrote_last == "the first to end" else (other, mine):
        run.work()
    for run in (other, mine):
        run.end()

    assert session.origins("both.pdb") == []


def test_a_file_that_two_others_wrote_names_no_machine_either(session):
    """The last to end had nothing to do with it, and learns of both of them."""
    one, two = (
        _Held(session, "background", name, _fold(name) + WRITE.format("both.pdb"))
        for name in ("one", "two")
    )
    mine = _Held(session, "background", "mine", _fold("mine"))
    for run in (mine, one, two):
        run.start()
        run.work()
    for run in (one, two, mine):
        run.end()

    newest = session.versions("both.pdb")[0]
    assert (newest["origins"], newest["run"]) == ([], two.run_id)


@pytest.mark.parametrize("last", ["foreground", "background"])
def test_what_is_written_once_the_other_is_over_is_certain_again(session, last):
    others = {"foreground": "background", "background": "foreground"}[last]
    other = _Held(session, others, "other", _fold("other") + WRITE.format("both.pdb"))
    again = "folded += 'END'\n" + WRITE.format("both.pdb")
    mine = _Held(session, last, "mine", _fold("mine") + WRITE.format("both.pdb"), again)
    for run in (mine, other):
        run.start()
        run.work()
    for run in (other, mine):
        run.end()

    newest = session.versions("both.pdb")[0]
    assert (newest["origins"], newest["run"]) == (["mine"], mine.run_id)


def test_the_agents_own_tool_can_find_the_file_first(session):
    """It registers what changed while it ran, under no Cell at all."""
    mine = _Held(session, "background", "mine", _fold("mine") + _in_every_way("model"))
    mine.start()
    notes = {"path": "notes.md", "content": "by the tool"}
    session.tool("write_file", notes, before=mine.work)
    assert session.origins("notes.md") == []
    assert session.origins_by_way("model") == dict.fromkeys((*KNOWN, *UNKNOWN), [])
    mine.end()

    assert session.origins_by_way("model") == _known_of("mine")
    assert session.versions("model-open.pdb")[0]["run"] == mine.run_id


def test_what_the_agents_own_tool_wrote_last_is_not_put_down_to_a_cell(session):
    mine = _Held(session, "background", "mine", _fold("mine") + _in_every_way("model"))
    mine.start()
    mine.work()
    by_hand = {"path": "model-open.pdb", "content": "by the tool"}
    session.tool("write_file", by_hand)
    mine.end()

    [version] = session.versions("model-open.pdb")
    assert (version["origins"], version["run"]) == ([], None)
    assert session.origins("model-write_file.pdb") == ["mine"]


def _after_the_next_look(monkeypatch, happens, at="_file_identities"):
    """Something goes on right after the workspace was looked through, once."""
    look = getattr(ArtifactManager, at)
    first = threading.Lock()

    def look_and_wait(self, *args):
        seen = look(self, *args)
        if first.acquire(blocking=False):
            happens()
        return seen

    monkeypatch.setattr(ArtifactManager, at, look_and_wait)


@pytest.mark.parametrize("kind", ["foreground", "background"])
def test_a_file_that_changes_before_it_is_registered_is_not_the_runs(
    session, monkeypatch, kind
):
    """It had written that file, and what is registered are the other one's bytes."""
    others = {"foreground": "background", "background": "foreground"}[kind]
    mine = _Held(session, kind, "mine", _fold("mine") + WRITE.format("both.pdb"))
    other = _Held(session, others, "other", _fold("other") + WRITE.format("both.pdb"))
    for run in (mine, other):
        run.start()
    mine.work()
    _after_the_next_look(monkeypatch, other.work)
    mine.end()
    assert [version["origins"] for version in session.versions("both.pdb")] == [[]]
    other.end()

    newest = session.versions("both.pdb")[0]
    assert (newest["origins"], newest["run"]) == (["other"], other.run_id)


@pytest.mark.parametrize("kind", ["foreground", "background"])
def test_a_file_that_changes_while_its_kernel_is_looked_at_is_not_the_runs(
    session, monkeypatch, kind
):
    """To list what a kernel has installed takes a while, and the other one wrote
    the file, ended and registered it in that time."""
    others = {"foreground": "background", "background": "foreground"}[kind]
    mine = _Held(session, kind, "mine", _fold("mine") + WRITE.format("both.pdb"))
    other = _Held(session, others, "other", _fold("other") + WRITE.format("both.pdb"))
    for run in (mine, other):
        run.start()
    mine.work()
    _after_the_next_look(
        monkeypatch, lambda: (other.work(), other.end()), at="_snapshot_for"
    )
    mine.end()

    newest = session.versions("both.pdb")[0]
    assert (newest["origins"], newest["run"]) == (["other"], other.run_id)


def test_who_wrote_a_file_puts_the_list_right_when_it_ends(session, monkeypatch):
    """The other one had just made sure that the file was its own, and lists it."""
    mine = _Held(
        session, "foreground", "mine", _fold("mine") + WRITE.format("both.pdb")
    )
    other = _Held(
        session, "background", "other", _fold("other") + WRITE.format("both.pdb")
    )
    for run in (mine, other):
        run.start()
    mine.work()
    _after_the_next_look(monkeypatch, other.work, at="_computed_where")
    mine.end()
    other.end()

    newest, earlier = session.versions("both.pdb")
    assert (earlier["origins"], earlier["run"]) == (["mine"], mine.run_id)
    assert (newest["origins"], newest["run"]) == (["other"], other.run_id)


def test_what_a_third_one_saw_earlier_does_not_hide_who_wrote_it_last(
    session, monkeypatch
):
    """It wrote the file, too, and is the first to look and the second to tell."""
    write = _fold("{0}") + WRITE.format("both.pdb")
    third, other = (
        _Held(session, "background", name, write.format(name))
        for name in ("third", "other")
    )
    mine = _Held(session, "foreground", "mine", _fold("mine"))
    for run in (mine, third, other):
        run.start()
    for run in (mine, third):
        run.work()
    _after_the_next_look(monkeypatch, lambda: (other.work(), other.end()))
    third.end()
    mine.end()

    newest = session.versions("both.pdb")[0]
    assert (newest["origins"], newest["run"]) == (["other"], other.run_id)


def test_one_ends_while_the_other_is_still_registering_files(session, monkeypatch):
    """That takes a while when they are large, and it had found this one, too."""
    mine = _Held(session, "background", "mine", _fold("mine") + WRITE.format("b.pdb"))
    other = _Held(
        session, "foreground", "other", "pathlib.Path('a.txt').write_text('a')\n"
    )
    register = ArtifactManager.register_file
    first = threading.Lock()

    def register_and_wait(self, session_, path, *args, **kwargs):
        if path.name == "a.txt" and first.acquire(blocking=False):
            mine.end()
        return register(self, session_, path, *args, **kwargs)

    monkeypatch.setattr(ArtifactManager, "register_file", register_and_wait)
    for run in (mine, other):
        run.start()
    for run in (mine, other):
        run.work()
    other.end()

    [version] = session.versions("b.pdb")
    assert (version["origins"], version["run"]) == (["mine"], mine.run_id)
    assert session.versions("a.txt")[0]["run"] == other.run_id


def test_a_file_that_its_own_run_failed_to_register_is_not_lost(session, monkeypatch):
    """The next one to end finds it, as before, and says whose work it is."""
    mine = _Held(
        session, "background", "mine", _fold("mine") + WRITE.format("model.pdb")
    )
    other = _Held(session, "foreground", "other", _fold("other"))
    register = ArtifactManager.register_file
    first = threading.Lock()

    def fail_once(self, *args, **kwargs):
        if first.acquire(blocking=False):
            raise OSError("the disk is full")
        return register(self, *args, **kwargs)

    monkeypatch.setattr(ArtifactManager, "register_file", fail_once)
    for run in (other, mine):
        run.start()
        run.work()
    for run in (mine, other):
        run.end()

    [version] = session.versions("model.pdb")
    assert (version["origins"], version["run"]) == (["mine"], other.run_id)


def test_a_file_that_was_only_touched_is_not_put_down_to_a_background_cell(session):
    """It looks changed, but its bytes are a person's, and they are on the list."""
    file = {"filename": "input.fasta", "content_text": ">a\nACDE\n"}
    answer = session.client.post("/uploads", {"frame_id": session.frame, **file})
    assert answer[0] == 200, answer
    touch = "open('input.fasta', 'a').close()\nos.utime('input.fasta')\n"
    mine = _Held(session, "background", "mine", _fold("mine") + touch)
    other = _Held(session, "foreground", "other", _fold("other"))
    for run in (mine, other):
        run.start()
        run.work()
    for run in (mine, other):
        run.end()
        [version] = session.versions("input.fasta")
        assert (version["origins"], version["run"]) == ([], None)


def test_the_daemon_knows_whose_a_figure_and_a_collected_file_are(session):
    """No kernel opened them: it saves a figure that the Cell left open, and
    writes a file that the Cell has it collect."""
    artifacts, workspace = session.client.runner.artifacts, session.workspace
    mine, other = (artifacts.snapshot(workspace) for _run in range(2))
    for before, name in ((mine, "mine"), (other, "other")):
        evidence = RunEvidence()
        evidence.remote.append({"remote_dir": f"/scratch/{name}_1"})
        keep_run_evidence(before, evidence)
    for file in ("figure.png", "collected.csv"):
        (workspace / file).write_text(file)
    receipt = {
        "filename": "collected.csv",
        "checksum": hashlib.sha256(b"collected.csv").hexdigest(),
        "source": {"kind": "test"},
    }
    artifacts.capture(
        *(session.state, 1, "cell-mine", mine, _nothing),
        run_system_cell=lambda _code: {"stdout": '__OSFIGS__["figure.png"]'},
        artifact_receipts={"collected.csv": receipt},
    )
    assert session.origins("figure.png") == session.origins("collected.csv") == ["mine"]

    # So the other one learns of it, and does not claim what it wrote as well.
    other.evidence.written.update(("figure.png", "collected.csv"))
    artifacts.capture_background(session.state, "exec-other", other, _nothing)
    assert session.origins("figure.png") == session.origins("collected.csv") == []


@EITHER_DELIVERY
def test_a_cell_alone_names_the_machine_on_whatever_it_wrote(session):
    """As before. A background Cell that is over does not count as another one."""
    session.background("pathlib.Path('table.csv').write_text('a,b')\n")
    session.cell(_fold("mine") + _in_every_way("model"))

    assert session.origins_by_way("model") == _all_of("mine")
    assert session.nothing_is_left()


# --------------------------------------------------------------------------
# a run that ends badly
# --------------------------------------------------------------------------

BADLY = {
    "fails": "raise RuntimeError('no')\n",
    "is interrupted": "pathlib.Path('.ready').touch()\n" + WAIT.format(".never"),
    "is killed": "os._exit(1)\n",
}


@pytest.mark.parametrize("end", BADLY)
def test_a_background_cell_that_ends_badly_leaves_nothing_behind(session, end):
    for write in ("", WRITE.format("model.pdb")):
        job = session.launch(_fold("mine") + write + BADLY[end])
        if end == "is interrupted":
            ready = session.workspace / ".ready"
            _until(ready.exists, "the background Cell", 60)
            session.state.dispatcher._bg().interrupt(job.exec_id)
            ready.unlink()
        assert job.finished.wait(60)
        assert job.status == ("interrupted" if end == "is interrupted" else "failed")
        assert session.nothing_is_left()
    # What it had written by then is on the list. Only its kernel could say so for
    # certain, and that must have lived to do it.
    known = [] if end == "is killed" else ["mine"]
    assert session.origins("model.pdb") == known


@pytest.mark.parametrize("end", ["fails", "is killed"])
def test_a_cell_that_ends_badly_leaves_nothing_behind(session, end):
    for write in ("", WRITE.format("model.pdb")):
        ran = session.notebook_cell(_fold("mine") + write + BADLY[end])
        assert ran.get("cell", {}).get("status") != "ok", ran
        assert session.nothing_is_left()
    if end == "fails":
        assert session.origins("model.pdb") == ["mine"]


def test_a_cell_whose_kernel_died_does_not_count_as_another_one(session):
    """Nobody looks for its files, so this is not learned when they are registered."""
    gc.disable()  # what the failure refers to is not to go away by chance
    try:
        ran = session.notebook_cell(BADLY["is killed"])
        assert ran.get("cell", {}).get("status") != "ok", ran
        session.cell(_fold("mine") + _in_every_way("model"))
    finally:
        gc.enable()

    assert session.origins_by_way("model") == _all_of("mine")


def test_what_a_cell_asks_for_after_its_reader_left_is_nobodys(session):
    """The thread that starts the next Cell answers it, before that Cell runs."""

    class Left(Exception):
        pass

    def leave(_text):
        raise Left

    code = IMPORTS + "print('started', flush=True)\ntime.sleep(0.3)\n" + _fold("late")
    session.cell("")
    with pytest.raises(Left):
        session.state.kernel.execute(code, on_chunk=leave, cell_id="left")
    assert not session.machine.commands

    assert session.nothing_is_left()
    assert any("/late_" in command for command in session.machine.commands)


def test_an_answer_that_comes_after_the_stop_is_nobodys(session, monkeypatch):
    """A person stops the Cell while the machine is still computing for it."""
    # The call waits for the machine until the test lets it go, however long this is.
    monkeypatch.setattr(gateway_mod, "_WATCHDOG_INTERRUPT_GRACE_S", 0.1)
    monkeypatch.setattr(gateway_mod, "_WATCHDOG_KILL_GRACE_S", 0.1)
    noted = threading.Event()
    note = RemoteScienceService._record_provenance

    def tell(self, *args):
        note(self, *args)
        noted.set()

    monkeypatch.setattr(RemoteScienceService, "_record_provenance", tell)
    cell = threading.Thread(
        target=session.notebook_cell, args=(_fold("slow"),), daemon=True
    )
    cell.start()
    assert session.machine.asked.wait(60)
    session.stop()
    cell.join(60)
    assert not cell.is_alive()

    session.machine.answer.set()
    assert noted.wait(60)
    assert session.nothing_is_left()


# --------------------------------------------------------------------------
# a sub-agent
# --------------------------------------------------------------------------


SPEC = {"title": "fold", "request": "Fold it."}


def _python(code: str) -> dict:
    return {"content": f"```python\n{IMPORTS}{code}```"}


def _tool_call(name: str, arguments: dict) -> dict:
    call = {
        "id": "call-1",
        "wire_id": "call-1",
        "name": name,
        "ordinal": 0,
        "raw_arguments": json.dumps(arguments),
        "arguments": arguments,
        "parse_error": None,
        "provider_meta": {"provider": "test"},
    }
    message = {"role": "assistant", "content": "", "tool_calls": [call]}
    return {
        "content": "",
        "finish_reason": "tool_calls",
        "tool_calls": [call],
        "assistant_message": message,
    }


@pytest.fixture
def sub_agent(session, monkeypatch):
    """Does what it is told here, and nothing else after that."""

    def does(reply: dict) -> dict:
        replies = [reply]
        plain = {"reasoning": None, "usage": {}, "finish_reason": "stop", "raw": {}}

        def chat(*_args, **_kwargs):
            return {**plain, **(replies.pop() if replies else {"content": "Done."})}

        monkeypatch.setattr(loop_mod, "chat", chat)
        session.client.runner._wire_delegation(session.state)
        return SPEC

    return does


#: One Cell of a sub-agent's that folds, and writes `child-….pdb` in every way.
FOLDS = _python(_fold("child") + _in_every_way("child"))


def test_a_sub_agents_files_name_its_own_fold_and_never_its_parents(session, sub_agent):
    spec = sub_agent(FOLDS)
    session.cell(
        _fold("parent") + f"host.delegate({spec!r})\n" + WRITE.format("parent.pdb")
    )

    assert session.origins_by_way("child") == _known_of("child")
    assert session.origins("parent.pdb") == ["parent"]
    assert session.nothing_is_left()


@pytest.mark.parametrize("tool", ["write_file", "edit_file"])
def test_a_file_that_a_sub_agents_own_tool_wrote_last_is_not_its_parents(
    session, sub_agent, tool
):
    """The parent had written it, in the same Cell, from what it had computed."""
    rule = {"tool": tool, "pattern": "*", "decision": "allow"}
    assert session.client.post("/permissions", rule)[0] == 200
    change = {
        "write_file": {"content": "by the sub-agent"},
        "edit_file": {"old_string": "END", "new_string": "TER"},
    }[tool]
    spec = sub_agent(_tool_call(tool, {"path": "both.pdb", **change}))
    write = WRITE.format("both.pdb") + WRITE.format("parent.pdb")
    session.cell(_fold("parent") + write + f"host.delegate({spec!r})\n")

    changed = (session.workspace / "both.pdb").read_text()
    assert changed != (session.workspace / "parent.pdb").read_text()
    assert session.origins("both.pdb") == []
    assert session.origins("parent.pdb") == ["parent"]


def test_a_sub_agents_tool_that_failed_wrote_nothing(session, sub_agent):
    rule = {"tool": "edit_file", "pattern": "*", "decision": "allow"}
    assert session.client.post("/permissions", rule)[0] == 200
    change = {"old_string": "not in there", "new_string": "HETATM"}
    spec = sub_agent(_tool_call("edit_file", {"path": "parent.pdb", **change}))
    write = _fold("parent") + WRITE.format("parent.pdb")
    session.cell(write + f"host.delegate({spec!r})\n")

    assert session.origins("parent.pdb") == ["parent"]


def test_a_file_that_a_sub_agent_wrote_as_well_names_no_machine(session, sub_agent):
    """Neither the background Cell, which ends first, nor its parent can tell."""
    write = _fold("mine") + WRITE.format("child-edit_file.pdb")
    mine = _Held(session, "background", "mine", write)
    write = _fold("parent") + WRITE.format("child-write_file.pdb")
    delegate = f"host.delegate({sub_agent(FOLDS)!r})\n"
    parent = _Held(session, "foreground", "parent", write + delegate)
    for run in (mine, parent):
        run.start()
        run.work()
    for run in (mine, parent):
        run.end()

    origins = [
        version["origins"] for version in session.versions("child-edit_file.pdb")
    ]
    assert origins == [[], []]
    assert session.origins("child-write_file.pdb") == []
    # This one is its alone. It gets its name, though somebody else listed it.
    newest, earlier = session.versions("child-open.pdb")
    assert newest["origins"] == earlier["origins"] == ["child"]
    assert newest["frame"] != earlier["frame"] == session.frame
    assert "another run wrote the file" in earlier["env"]["provenance"]


def test_no_guess_is_made_while_a_sub_agent_is_at_work(session, sub_agent):
    """A stopped one is said to be over at once. Its Cell takes a while to give up."""
    steps = [
        "folded = 'by the sub-agent'\n",
        WAIT.format(".child-early"),
        UNKNOWN["program"].format("early.pdb"),
        "try:\n    pathlib.Path('.child-wrote').touch()\n    time.sleep(60)\n",
        "except KeyboardInterrupt:\n    pass\n",
        WAIT.format(".child-late"),
        UNKNOWN["program"].format("late.pdb"),
    ]
    spec = sub_agent(_python("".join(steps)))
    session.cell(f"host.delegate({spec!r}, wait=False)\n")
    [child] = session.state.delegation_runner._tree.children.values()
    first, second = (
        _Held(session, "foreground", name, _fold(name)) for name in ("first", "second")
    )
    early, wrote, late = (
        session.workspace / f".child-{gate}" for gate in ("early", "wrote", "late")
    )
    try:
        first.start()
        early.touch()
        _until(wrote.exists, "the sub-agent", 60)
        first.work()
        first.end()
        assert session.origins("early.pdb") == []

        session.cell("host.stop_child(host.children()[0]['child_id'])\n")
        assert child.status == "stopped" and child.agent is not None
        second.start()
        late.touch()
        _until(lambda: child.agent is None, "the end of the sub-agent", 60)
        second.work()
        second.end()
        assert session.origins("late.pdb") == []
    finally:
        late.touch()  # or closing the session would wait for it


def test_a_note_that_no_run_made_is_not_put_on_a_sub_agents_file(session):
    """As before. All that is known of it is that it waited in the session."""
    artifacts = session.client.runner.artifacts
    before = artifacts.snapshot(session.workspace)
    for file in ("childs.pdb", "parents.pdb"):
        (session.workspace / file).write_text(file)
    artifacts.capture(
        *(session.state, 1, "cell-parent", before, _nothing),
        drain_remote_provenance=lambda: [{"remote_dir": "/scratch/nobodys_1"}],
        producer_for_path=lambda path: (
            session.frame if path.name == "childs.pdb" else None
        ),
    )
    assert session.origins("childs.pdb") == []
    assert session.origins("parents.pdb") == ["nobodys"]


@pytest.mark.parametrize("session", [STAGE_1], ids=["stage 1"], indirect=True)
def test_a_sub_agent_that_registers_its_own_files_names_its_fold(session, sub_agent):
    """In stage 1 it does, and only the agent's own tool can start it."""
    session.tool("delegate_task", sub_agent(FOLDS))

    assert session.origins_by_way("child") == _all_of("child")
    assert session.versions("child-open.pdb")[0]["frame"] != session.frame
    assert session.nothing_is_left()


def test_a_file_that_two_sub_agents_wrote_names_no_machine(tmp_path):
    """When it is still as the first one left it, it can be the work of either."""
    file, written = tmp_path / "shared.pdb", ChildWriteRegistry()
    assert written.remote_for(file) is None
    file.write_text("one or the other")
    written.record_remote(str(file), [{"host": "gpu-box"}])
    assert written.remote_for(file) == [{"host": "gpu-box"}]
    written.record_remote(str(file), [])
    written.record_remote(str(file), [{"host": "gpu-box-2"}])
    assert written.remote_for(file) == []

    file.write_text("only the second one, later")
    assert written.remote_for(file) is None
    written.record_remote(str(file), [{"host": "gpu-box-2"}])
    assert written.remote_for(file) == [{"host": "gpu-box-2"}]
