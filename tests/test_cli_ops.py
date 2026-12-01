"""What the operational CLI commands -- `cluster`, `lab`, `share` -- tell the
person running them, and what they refuse to do without being asked.

The daemon routes behind `cluster` and `share` are tested against a real
daemon elsewhere; these drive the CLI handlers with the daemon request
stubbed, so they pin the CLI's own wording, refusals and exit codes.
"""

from __future__ import annotations

import importlib
import json
import re
from types import SimpleNamespace

import pytest


def _cli_module():
    return importlib.import_module("openai4s.cli.main")


def _no_daemon_call(*_args, **_kwargs):
    raise AssertionError("the daemon must not be asked")


def _cluster_args(action, **fields):
    defaults = dict(
        cluster_action=action,
        command=["true"],
        profile="cpu-interactive",
        backend=None,
        workdir=None,
        json=False,
        job_id="wl_1",
    )
    defaults.update(fields)
    return SimpleNamespace(**defaults)


def _stub_daemon(monkeypatch, module, response, calls=None):
    monkeypatch.setattr(module, "get_config", lambda: SimpleNamespace())
    monkeypatch.setattr(module, "_require_daemon", lambda cfg: True)

    def request(cfg, method, path, body=None):
        if calls is not None:
            calls.append((method, path, body))
        return response

    monkeypatch.setattr(module, "_daemon_request", request)


# --------------------------------------------------------------------------- #
#  CLI-17: a command given as one string, and a job that failed silently
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("as_json", [False, True])
def test_cluster_submit_refuses_a_command_given_as_one_string(
    monkeypatch, capsys, as_json
):
    """`cluster submit "echo hi"` was accepted and then FAILED with no reason
    and no logs: it asked for a program literally named `echo hi`."""
    module = _cli_module()
    monkeypatch.setattr(module, "get_config", lambda: SimpleNamespace())
    monkeypatch.setattr(module, "_require_daemon", _no_daemon_call)
    monkeypatch.setattr(module, "_daemon_request", _no_daemon_call)

    status = module.cmd_cluster(
        _cluster_args("submit", command=["echo hi"], json=as_json)
    )

    captured = capsys.readouterr()
    assert status == 2
    if as_json:
        payload = json.loads(captured.out)
        assert payload["code"] == "command_is_one_string"
        message = payload["error"]
    else:
        assert captured.out == ""
        message = captured.err
    assert "openai4s cluster submit echo hi" in message


def test_cluster_submit_takes_an_existing_path_that_has_a_space(
    tmp_path, monkeypatch, capsys
):
    module = _cli_module()
    program = tmp_path / "my tool.sh"
    program.write_text("#!/bin/sh\n")
    calls: list = []
    _stub_daemon(monkeypatch, module, (202, {"id": "wl_1", "phase": "PENDING"}), calls)

    status = module.cmd_cluster(_cluster_args("submit", command=[str(program)]))

    assert status == 0
    assert calls[0][2]["command"] == [str(program)]


def test_cluster_list_quotes_each_command_and_says_why_a_job_failed(
    monkeypatch, capsys
):
    """`['echo hi']` (FAILED) and `['echo', 'hi']` (COMPLETED) were both
    listed as `echo hi`."""
    module = _cli_module()
    jobs = [
        {
            "id": "wl_a",
            "phase": "FAILED",
            "profile": "cpu-interactive",
            "command": ["echo hi"],
            "reason": "BOOTSTRAP_FAILED",
            "exit_code": 127,
        },
        {
            "id": "wl_b",
            "phase": "COMPLETED",
            "profile": "cpu-interactive",
            "command": ["echo", "hi"],
            "reason": None,
            "exit_code": 0,
        },
    ]
    _stub_daemon(monkeypatch, module, (200, {"jobs": jobs}))

    status = module.cmd_cluster(_cluster_args("list"))

    lines = capsys.readouterr().out.splitlines()
    assert status == 0
    assert lines[0].endswith("'echo hi'  (BOOTSTRAP_FAILED, exit 127)")
    assert lines[1].endswith(" echo hi")


def test_cluster_logs_with_no_output_says_so(monkeypatch, capsys):
    module = _cli_module()
    _stub_daemon(monkeypatch, module, (200, {"stdout": "", "stderr": ""}))

    status = module.cmd_cluster(_cluster_args("logs"))

    captured = capsys.readouterr()
    assert status == 0
    assert captured.out == ""
    assert captured.err.strip() == "(no output)"


# --------------------------------------------------------------------------- #
#  CLI-18: profiles and the cluster backend name the file that configures them
# --------------------------------------------------------------------------- #


def test_cluster_profiles_without_a_cluster_says_where_the_file_goes(
    tmp_path, monkeypatch, capsys
):
    module = _cli_module()
    _stub_daemon(
        monkeypatch,
        module,
        (200, {"cluster": "", "configured": False, "profiles": []}),
    )
    monkeypatch.setattr(
        module, "get_config", lambda: SimpleNamespace(data_dir=tmp_path)
    )

    status = module.cmd_cluster(_cluster_args("profiles"))

    out = " ".join(capsys.readouterr().out.split())
    assert status == 0
    assert str(tmp_path / "cluster.toml") in out
    assert "docs/team-server.md" in out
    assert "cpu-interactive" in out


def test_cluster_submit_help_says_what_the_backend_and_profile_need(capsys):
    module = _cli_module()
    with pytest.raises(SystemExit):
        module.main(["cluster", "submit", "--help"])
    # argparse may wrap at the hyphen of `cpu-interactive`.
    text = " ".join(capsys.readouterr().out.split()).replace("cpu- ", "cpu-")
    assert "cluster needs <data_dir>/cluster.toml" in text
    assert "only the default cpu-interactive exists" in text


# --------------------------------------------------------------------------- #
#  CLI-31: a lab query never downloads OpenMHS without consent
# --------------------------------------------------------------------------- #


class _Stdin:
    def __init__(self, tty: bool, answer: str = ""):
        self._tty = tty
        self._answer = answer
        self.asked = False

    def isatty(self):
        return self._tty

    def readline(self):
        self.asked = True
        return self._answer


@pytest.fixture()
def no_openmhs(tmp_path, monkeypatch):
    """OpenMHS absent, and a `fetch` that records instead of cloning."""
    from openai4s.mhs_lab import openmhs

    monkeypatch.setenv("OPENAI4S_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(openmhs, "find_checkout", lambda: None)
    fetched: list = []

    def fetch(*_args, **_kwargs):
        fetched.append(True)
        raise RuntimeError("download stub reached")

    monkeypatch.setattr(openmhs, "fetch", fetch)
    return fetched


def _lab(argv):
    from openai4s.mhs_lab import cli

    return cli.main(argv)


@pytest.mark.parametrize("argv", [["search", "julabo"], ["show", "julabo"]])
def test_a_lab_query_in_a_script_refuses_instead_of_downloading(
    no_openmhs, monkeypatch, capsys, argv
):
    """`lab search julabo` cloned OpenMHS from GitHub (145 MB on disk) without
    asking, while `lab status` refused and pointed at `lab setup`."""
    monkeypatch.setattr("sys.stdin", _Stdin(tty=False))

    status = _lab(argv)

    err = capsys.readouterr().err
    assert status == 2
    assert no_openmhs == []
    assert "nothing was downloaded" in err
    assert "openai4s lab setup" in err and "--yes" in err


def test_a_lab_query_on_a_terminal_asks_first(no_openmhs, monkeypatch, capsys):
    stdin = _Stdin(tty=True, answer="n\n")
    monkeypatch.setattr("sys.stdin", stdin)

    status = _lab(["search", "julabo"])

    err = capsys.readouterr().err
    assert stdin.asked
    assert "Download OpenMHS" in err and "150 MB on disk" in err
    assert status == 2 and no_openmhs == []

    monkeypatch.setattr("sys.stdin", _Stdin(tty=True, answer="y\n"))
    _lab(["search", "julabo"])
    assert no_openmhs == [True]


@pytest.mark.parametrize(
    "argv", [["search", "--yes", "julabo"], ["setup"], ["add", "-y", "julabo"]]
)
def test_yes_and_setup_download_without_asking(no_openmhs, monkeypatch, argv):
    stdin = _Stdin(tty=True, answer="n\n")
    monkeypatch.setattr("sys.stdin", stdin)

    _lab(argv)

    assert no_openmhs == [True]
    assert not stdin.asked


def test_lab_setup_fetches_the_pinned_commit_not_a_tag(tmp_path, monkeypatch):
    """``git clone --branch`` cannot take a raw commit, so the pin is fetched by id."""
    import subprocess

    from openai4s.mhs_lab import openmhs

    calls: list[list[str]] = []

    def run(argv, **_kwargs):
        calls.append(list(argv))
        return subprocess.CompletedProcess(argv, 0, "", "")

    checks = {"n": 0}

    def is_checkout(_path):
        checks["n"] += 1
        return checks["n"] > 1

    monkeypatch.setattr(openmhs, "_git", lambda: "/usr/bin/git")
    monkeypatch.setattr(openmhs.subprocess, "run", run)
    monkeypatch.setattr(openmhs, "is_checkout", is_checkout)
    dest = tmp_path / "openmhs"

    assert openmhs.fetch(dest=dest, quiet=True) == dest
    assert openmhs.PINNED_REF == "cee7e0bd8c78fde258486adaae60dd9f2b43929e"
    assert openmhs._archive_url(openmhs.PINNED_REF).endswith(
        "/archive/cee7e0bd8c78fde258486adaae60dd9f2b43929e.tar.gz"
    )
    assert [call[1:] for call in calls] == [
        ["init", "--quiet", str(dest)],
        ["-C", str(dest), "remote", "add", "origin", openmhs.REPO_URL + ".git"],
        [
            "-C",
            str(dest),
            "fetch",
            "--quiet",
            "--depth",
            "1",
            "origin",
            openmhs.PINNED_REF,
        ],
        ["-C", str(dest), "checkout", "--quiet", "--detach", "FETCH_HEAD"],
    ]

    calls.clear()
    tag = tmp_path / "tag"
    monkeypatch.setattr(openmhs, "is_checkout", lambda _path: calls and True)
    assert openmhs.fetch("v0.9.0.dev0", dest=tag, quiet=True) == tag
    assert calls[0][1:7] == [
        "clone",
        "--quiet",
        "--depth",
        "1",
        "--branch",
        "v0.9.0.dev0",
    ]
    assert openmhs._archive_url("v0.9.0.dev0").endswith(
        "/archive/refs/tags/v0.9.0.dev0.tar.gz"
    )


def _commit_openmhs_checkout(path):
    """An OpenMHS-shaped git checkout at some commit other than the pin."""
    import subprocess
    from pathlib import Path

    path = Path(path)
    sdk = path / "MHS" / "sdk" / "src" / "mhs"
    host = path / "integration" / "openai4s" / "openai4s_mhs"
    sdk.mkdir(parents=True)
    host.mkdir(parents=True)
    (sdk / "__init__.py").write_text("", encoding="utf-8")
    (host / "__init__.py").write_text("", encoding="utf-8")
    git = ["git", "-C", str(path)]
    subprocess.run([*git, "init", "--quiet"], check=True)
    subprocess.run([*git, "add", "."], check=True)
    subprocess.run(
        [
            *git,
            "-c",
            "user.email=dev@openai4s.local",
            "-c",
            "user.name=openai4s",
            "-c",
            "commit.gpgsign=false",
            "commit",
            "--quiet",
            "-m",
            "old",
        ],
        check=True,
    )
    return subprocess.check_output([*git, "rev-parse", "HEAD"], text=True).strip()


def test_fetch_replaces_a_checkout_that_is_not_the_pinned_commit(tmp_path, monkeypatch):
    """``lab setup`` used to keep ~/.openai4s/openmhs once it contained any checkout."""
    import subprocess
    from pathlib import Path

    from openai4s.mhs_lab import openmhs

    dest = tmp_path / "openmhs"
    old = _commit_openmhs_checkout(dest)
    assert old != openmhs.PINNED_REF
    calls: list[list[str]] = []
    real_run = subprocess.run

    def run(argv, **kwargs):
        args = list(argv)
        if "rev-parse" in args:
            return real_run(argv, **kwargs)
        calls.append(args)
        repo = None
        if "-C" in args:
            repo = Path(args[args.index("-C") + 1])
        elif len(args) > 1 and args[1] in {"init", "clone"}:
            repo = Path(args[-1])
        if repo is not None and "checkout" in args:
            sdk = repo / "MHS" / "sdk" / "src" / "mhs"
            host = repo / "integration" / "openai4s" / "openai4s_mhs"
            sdk.mkdir(parents=True, exist_ok=True)
            host.mkdir(parents=True, exist_ok=True)
            (sdk / "__init__.py").write_text("", encoding="utf-8")
            (host / "__init__.py").write_text("", encoding="utf-8")
        if "fetch" in args:
            return subprocess.CompletedProcess(argv, 1, "", "network down")
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(openmhs, "_git", lambda: "/usr/bin/git")
    monkeypatch.setattr(openmhs.subprocess, "run", run)
    with pytest.raises(RuntimeError, match="could not download"):
        openmhs.fetch(dest=dest, quiet=True)
    assert openmhs.is_checkout(dest)
    assert (
        subprocess.check_output(
            ["git", "-C", str(dest), "rev-parse", "HEAD"], text=True
        ).strip()
        == old
    )
    assert any(openmhs.PINNED_REF in arg for call in calls for arg in call)

    calls.clear()

    def succeed(argv, **kwargs):
        args = list(argv)
        if "rev-parse" in args:
            return real_run(argv, **kwargs)
        calls.append(args)
        repo = None
        if "-C" in args:
            repo = Path(args[args.index("-C") + 1])
        if repo is not None and "checkout" in args:
            sdk = repo / "MHS" / "sdk" / "src" / "mhs"
            host = repo / "integration" / "openai4s" / "openai4s_mhs"
            sdk.mkdir(parents=True, exist_ok=True)
            host.mkdir(parents=True, exist_ok=True)
            (sdk / "__init__.py").write_text("", encoding="utf-8")
            (host / "__init__.py").write_text("", encoding="utf-8")
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(openmhs.subprocess, "run", succeed)
    assert openmhs.fetch(dest=dest, quiet=True) == dest
    assert openmhs.is_checkout(dest)
    assert not (tmp_path / "openmhs.partial").exists()
    assert not (tmp_path / "openmhs.previous").exists()
    assert any(openmhs.PINNED_REF in arg for call in calls for arg in call)


def test_ensure_refetches_only_a_stale_download(tmp_path, monkeypatch):
    from openai4s.mhs_lab import openmhs

    monkeypatch.delenv("OPENAI4S_OPENMHS", raising=False)
    # A source tree with the submodule checked out would be found first and is
    # never refetched; this test is about the downloaded copy.
    monkeypatch.setattr(openmhs, "repo_root", lambda: tmp_path / "no-source-tree")
    dest = tmp_path / "openai4s-data" / "openmhs"
    head = _commit_openmhs_checkout(dest)
    called: list[bool] = []

    def fetch(*_args, **_kwargs):
        called.append(True)
        return dest

    monkeypatch.setattr(openmhs, "fetch", fetch)
    monkeypatch.setattr(openmhs, "bootstrap", lambda: dest)
    monkeypatch.setattr(openmhs, "_importable", lambda _name: True)

    assert openmhs.ensure(download=True, quiet=True) == dest
    assert called == [True]

    called.clear()
    monkeypatch.setattr(openmhs, "PINNED_REF", head)
    assert openmhs.ensure(download=True, quiet=True) == dest
    assert called == []

    called.clear()
    monkeypatch.setattr(openmhs, "PINNED_REF", "f" * 40)
    assert openmhs.ensure(download=False, quiet=True) == dest
    assert called == []

    called.clear()
    monkeypatch.setenv("OPENAI4S_OPENMHS", str(dest))
    assert openmhs.ensure(download=True, quiet=True) == dest
    assert called == []


def test_a_json_query_never_prompts(no_openmhs, monkeypatch, capsys):
    stdin = _Stdin(tty=True, answer="y\n")
    monkeypatch.setattr("sys.stdin", stdin)

    status = _lab(["search", "--json", "julabo"])

    assert status == 2
    assert not stdin.asked and no_openmhs == []


# --------------------------------------------------------------------------- #
#  CLI-32: `lab reset` asks before it erases the lab's evidence
# --------------------------------------------------------------------------- #


@pytest.fixture()
def reset_calls(tmp_path, monkeypatch):
    from openai4s.mhs_lab import supervisor

    monkeypatch.setenv("OPENAI4S_MHS_LAB_DIR", str(tmp_path / "lab"))
    calls: list = []
    monkeypatch.setattr(
        supervisor, "reset", lambda: calls.append(True) or {"reset": True}
    )
    return calls


def test_lab_reset_in_a_script_erases_nothing_without_yes(
    reset_calls, tmp_path, monkeypatch, capsys
):
    """`lab reset </dev/null` erased evidence, latches and LIMS at once."""
    monkeypatch.setattr("sys.stdin", _Stdin(tty=False))

    status = _lab(["reset"])

    err = " ".join(capsys.readouterr().err.split())
    assert status == 1 and reset_calls == []
    assert "nothing was reset" in err
    assert "evidence, E-stop latches, LIMS" in err
    assert str(tmp_path / "lab") in err and "--yes" in err


def test_lab_reset_on_a_terminal_asks_and_respects_no(reset_calls, monkeypatch, capsys):
    stdin = _Stdin(tty=True, answer="\n")
    monkeypatch.setattr("sys.stdin", stdin)

    assert _lab(["reset"]) == 1
    assert stdin.asked and reset_calls == []
    assert "Reset the lab?" in capsys.readouterr().err

    monkeypatch.setattr("sys.stdin", _Stdin(tty=True, answer="yes\n"))
    assert _lab(["reset"]) == 0
    assert reset_calls == [True]


def test_lab_reset_with_yes_does_not_ask(reset_calls, monkeypatch):
    stdin = _Stdin(tty=True, answer="n\n")
    monkeypatch.setattr("sys.stdin", stdin)

    assert _lab(["reset", "--yes"]) == 0
    assert reset_calls == [True] and not stdin.asked


def test_lab_reset_json_without_yes_is_a_refusal_object(
    reset_calls, monkeypatch, capsys
):
    monkeypatch.setattr("sys.stdin", _Stdin(tty=True, answer="y\n"))

    assert _lab(["reset", "--json"]) == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["reset"] is False
    assert payload["code"] == "confirmation_required"
    assert reset_calls == []


# --------------------------------------------------------------------------- #
#  share: TEAM-18 / TEAM-14 / CLI-36
# --------------------------------------------------------------------------- #


def _share(monkeypatch, argv, replies, calls=None):
    """Run `openai4s share …` against scripted daemon replies, by path."""
    module = _cli_module()
    monkeypatch.setattr(module, "get_config", lambda: SimpleNamespace())
    monkeypatch.setattr(module, "_require_daemon", lambda cfg: True)

    def request(cfg, method, path, body=None):
        if calls is not None:
            calls.append((method, path, body))
        # TEAM-16's tunnel check runs after a create or a non-empty list; a
        # connected tunnel is the default unless a test scripts another.
        default = {("GET", "/share/status"): (200, {"state": "connected"})}
        reply = replies.get((method, path), default.get((method, path)))
        if reply is None:
            raise KeyError((method, path))
        return reply() if callable(reply) else reply

    monkeypatch.setattr(module, "_daemon_request", request)
    return module.main(["share", *argv])


_UNCONFIGURED = (
    409,
    {
        "error": "sharing is not configured: set OPENAI4S_SHARE_RELAY_URL and "
        "OPENAI4S_SHARE_AUTH_TOKEN, restart OpenAI4S, then enable sharing "
        "(docs/webshare.md)",
        "code": "sharing_unconfigured",
        "missing": ["OPENAI4S_SHARE_RELAY_URL", "OPENAI4S_SHARE_AUTH_TOKEN"],
    },
)


def test_share_enable_without_a_relay_fails_and_says_what_to_configure(
    monkeypatch, capsys
):
    """It printed `{"state": "unconfigured", …}` and exited 0."""
    status = _share(
        monkeypatch, ["enable"], {("PUT", "/share/settings"): _UNCONFIGURED}
    )

    captured = capsys.readouterr()
    assert status == 2
    assert captured.out == ""
    assert "OPENAI4S_SHARE_RELAY_URL" in captured.err
    assert "openai4s relay serve" in captured.err
    assert "docs/webshare.md" in captured.err


@pytest.mark.parametrize(
    ("reply", "expected"),
    [
        (
            {"state": "disabled", "configured": False},
            ["Sharing is off.", "OPENAI4S_SHARE_AUTH_TOKEN", "docs/webshare.md"],
        ),
        (
            {"state": "disabled", "configured": True},
            ["Sharing is off. Turn it on with `openai4s share enable`."],
        ),
        (
            {"state": "unconfigured", "missing": ["relay_url", "auth_token"]},
            [
                "missing: OPENAI4S_SHARE_RELAY_URL, OPENAI4S_SHARE_AUTH_TOKEN",
                "openai4s relay serve",
            ],
        ),
        ({"state": "connected", "configured": True}, ["connected to the relay"]),
    ],
)
def test_share_status_is_a_sentence_with_the_next_step(
    monkeypatch, capsys, reply, expected
):
    """`share status` printed bare JSON (`{"state": "disabled", …}`) without
    `--json` and said nothing about what to do next."""
    status = _share(monkeypatch, ["status"], {("GET", "/share/status"): (200, reply)})

    out = capsys.readouterr().out
    assert status == 0
    assert not out.lstrip().startswith("{")
    for fragment in expected:
        assert fragment in out


def test_share_status_json_is_unchanged(monkeypatch, capsys):
    reply = {"state": "disabled", "configured": False}
    _share(monkeypatch, ["status", "--json"], {("GET", "/share/status"): (200, reply)})
    assert json.loads(capsys.readouterr().out) == reply


def test_share_list_with_no_shares_says_so(monkeypatch, capsys):
    """It printed nothing and exited 0."""
    status = _share(monkeypatch, ["list"], {("GET", "/shares"): (200, {"shares": []})})

    assert status == 0
    assert capsys.readouterr().out.strip() == "no shares"


def test_share_create_without_a_relay_prints_the_setup_steps(monkeypatch, capsys):
    status = _share(
        monkeypatch,
        ["create", "f-abc"],
        {("POST", "/frames/f-abc/shares"): _UNCONFIGURED},
    )

    err = capsys.readouterr().err
    assert status == 2
    assert "OPENAI4S_SHARE_RELAY_URL" in err and "openai4s share enable" in err


def test_share_revoke_and_disable_answer_in_words(monkeypatch, capsys):
    _share(
        monkeypatch,
        ["revoke", "sh-1"],
        {("DELETE", "/shares/sh-1"): (200, {"ok": True, "already": False})},
    )
    _share(
        monkeypatch,
        ["disable"],
        {("PUT", "/share/settings"): (200, {"state": "disabled", "configured": True})},
    )

    out = capsys.readouterr().out
    assert "revoked share sh-1" in out
    assert "Sharing is off." in out
    assert "{" not in out


def _published(counts, expires_at=None):
    # The daemon's public share record: it names no session.
    return (
        201,
        {
            "share_id": "sh-1",
            "url": "https://sh-1.example.org/",
            "status": "ready",
            "title": None,
            "counts": counts,
            "expires_at": expires_at,
        },
    )


_LATEST = {
    ("GET", "/frames"): (
        200,
        {"frames": [{"id": "f-abc", "task_summary": "Fit a line", "message_count": 2}]},
    ),
}


def test_share_create_says_what_it_published_and_until_when(monkeypatch, capsys):
    """It printed the URL alone: not which session `latest` was, how much of
    it, or when the link expires."""
    import time

    expires = int(time.mktime((2030, 1, 2, 3, 4, 0, 0, 0, -1)) * 1000)
    replies = {
        **_LATEST,
        ("POST", "/frames/f-abc/shares"): _published(
            {"messages": 2, "cells": 1, "artifacts": 1}, expires
        ),
    }

    status = _share(monkeypatch, ["create", "latest", "--expires", "7d"], replies)

    captured = capsys.readouterr()
    assert status == 0
    assert captured.out.strip() == (
        'shared "Fit a line" (f-abc, 2 messages, 1 cells, '
        "1 artifacts) → https://sh-1.example.org/, expires 2030-01-02 03:04"
    )
    assert "warning" not in captured.err


def test_sharing_an_empty_session_warns_that_the_page_is_empty(monkeypatch, capsys):
    """A CLI-run session was published as a blank page with no hint."""
    replies = {
        ("POST", "/frames/f-abc/shares"): _published(
            {"messages": 0, "cells": 0, "artifacts": 0}
        ),
        ("GET", "/frames/f-abc"): (200, {"id": "f-abc", "name": "Empty one"}),
    }

    status = _share(monkeypatch, ["create", "f-abc"], replies)

    captured = capsys.readouterr()
    assert status == 0
    assert captured.out.startswith('shared "Empty one" (f-abc, 0 messages')
    assert "never expires" in captured.out
    assert "the shared page is empty" in captured.err


def test_share_update_echoes_the_new_expiry(monkeypatch, capsys):
    """`share update --expires 2h` printed only the URL."""
    replies = {
        ("PUT", "/shares/sh-1"): _published(
            {"messages": 2, "cells": 0, "artifacts": 0}, 1_900_000_000_000
        )
    }

    _share(monkeypatch, ["update", "sh-1", "--expires", "2h"], replies)

    out = capsys.readouterr().out
    # The whole line, link included, with the expiry in local time.
    assert re.fullmatch(
        r"updated share sh-1 \(2 messages, 0 cells, 0 artifacts\) → "
        r"https://sh-1\.example\.org/, expires \d{4}-\d{2}-\d{2} \d{2}:\d{2}",
        out.strip(),
    )


@pytest.mark.parametrize(("answer", "posted"), [("n\n", False), ("y\n", True)])
def test_share_create_latest_on_a_terminal_asks_which_session_first(
    monkeypatch, capsys, answer, posted
):
    calls: list = []
    replies = {
        **_LATEST,
        ("POST", "/frames/f-abc/shares"): _published(
            {"messages": 2, "cells": 0, "artifacts": 0}
        ),
    }
    monkeypatch.setattr("sys.stdin", _Stdin(tty=True, answer=answer))

    status = _share(monkeypatch, ["create", "latest"], replies, calls)

    err = capsys.readouterr().err
    assert 'f-abc "Fit a line" (2 messages)' in err
    assert (("POST", "/frames/f-abc/shares", {}) in calls) is posted
    assert status == (0 if posted else 1)


def test_share_create_latest_with_yes_does_not_ask(monkeypatch, capsys):
    stdin = _Stdin(tty=True, answer="n\n")
    monkeypatch.setattr("sys.stdin", stdin)
    replies = {
        **_LATEST,
        ("POST", "/frames/f-abc/shares"): _published(
            {"messages": 2, "cells": 0, "artifacts": 0}
        ),
    }

    assert _share(monkeypatch, ["create", "latest", "--yes"], replies) == 0
    assert not stdin.asked


def test_share_list_shows_title_contents_and_expiry(monkeypatch, capsys):
    row = {
        "share_id": "sh-1",
        "status": "ready",
        "root_frame_id": "f-1",
        "title": "Demo",
        "url": "https://sh-1.example.org/",
        "counts": {"messages": 2, "cells": 1, "artifacts": 0},
        "expires_at": None,
    }
    _share(monkeypatch, ["list"], {("GET", "/shares"): (200, {"shares": [row]})})

    out = capsys.readouterr().out
    assert out.strip().split("\t") == [
        "sh-1",
        "ready",
        "f-1",
        "Demo",
        "2 messages, 1 cells, 0 artifacts",
        "never expires",
        "https://sh-1.example.org/",
    ]


# --------------------------------------------------------------------------- #
#  CLI-19: no raw JSON or Python dict repr as human output
# --------------------------------------------------------------------------- #


def test_cluster_cancel_answers_in_words(monkeypatch, capsys):
    """It printed the daemon's JSON."""
    module = _cli_module()
    _stub_daemon(
        monkeypatch,
        module,
        (200, {"ok": True, "id": "wl_1", "reason": "USER_CANCELLED"}),
    )

    assert module.cmd_cluster(_cluster_args("cancel")) == 0
    assert (
        capsys.readouterr().out.strip() == "cancel requested for wl_1 (USER_CANCELLED)"
    )


def test_cancelling_a_finished_job_is_a_sentence_not_a_dict(monkeypatch, capsys):
    """`error: {'ok': False, 'phase': 'COMPLETED', 'code': 'already_final'}`."""
    module = _cli_module()
    _stub_daemon(
        monkeypatch,
        module,
        (409, {"ok": False, "phase": "COMPLETED", "code": "already_final"}),
    )

    assert module.cmd_cluster(_cluster_args("cancel")) == 2
    err = capsys.readouterr().err.strip()
    assert err == "error: job wl_1 already finished (COMPLETED)"


def test_an_error_body_without_a_message_is_never_a_dict_repr(monkeypatch, capsys):
    module = _cli_module()
    _stub_daemon(monkeypatch, module, (500, {"code": "internal"}))
    module.cmd_cluster(_cluster_args("list"))
    _share(monkeypatch, ["list"], {("GET", "/shares"): (500, {"code": "internal"})})

    err = capsys.readouterr().err
    assert err.splitlines() == ["error: HTTP 500 (internal)"] * 2


def test_revoking_a_share_that_was_not_active_says_so(monkeypatch, capsys):
    """`share revoke nosuch` printed `{"ok": true, "already": true}`."""
    _share(
        monkeypatch,
        ["revoke", "nosuch"],
        {("DELETE", "/shares/nosuch"): (200, {"ok": True, "already": True})},
    )

    assert capsys.readouterr().out.strip() == (
        "share nosuch was not active (nothing to revoke)"
    )
