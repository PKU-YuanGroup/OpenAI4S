"""Project folder routes: one rule in both modes (R1 NET batch 3, item 3).

Reported: in team mode the owner of a project gets 403 from
``GET /projects/{id}/file`` (and its siblings) where single-user mode
answers 409 for the same request. Reproduced, and kept: the two answers are
the same rule applied to different deployments, checked in this order by
``require_local_request`` and then ``project_folder_path``:

1. the deployment: project folders are offered only by a standalone daemon
   on loopback, with no trusted proxy (``403 local_project_folders_only``,
   docs/webapp-api.md). A team daemon never offers them, to anyone, the
   admin included;
2. the project: an unknown one is 404;
3. the binding: a project with no folder is ``409 no_project_folder``.

A 409 in team mode would tell the owner to link a folder, which the same
daemon refuses to do. This test pins the rule route by route for each mode,
including the single-user daemon behind a trusted proxy, which answers as a
team daemon does.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.test_r1_net_range_reads import _send
from tests.test_team_auth_routes import (  # noqa: F401  (fixture reuse)
    _fast_pbkdf2,
    _login,
    _TeamDaemon,
)

_ROUTES = ("/files?path=", "/file?path=a.txt", "/history")


def _code(port, path, **credential):
    status, _headers, body = _send(port, "GET", f"/api/v1{path}", **credential)
    return status, json.loads(body).get("code")


@pytest.fixture()
def project(tmp_path: Path):
    team = _TeamDaemon(tmp_path)
    try:
        alice = team.seed_user("alice", "fake-pw-a")
        team.seed_user("root", "fake-pw-r", role="admin")
        made = team.store.create_project(name="p", description="", context="")
        pid = str(made["project_id"] if isinstance(made, dict) else made)
        team.store.governance.set_member(pid, alice["id"])
        yield team, pid
    finally:
        team.close()


def test_team_mode_refuses_project_folders_to_the_owner_and_the_admin(project):
    team, pid = project
    for user, password in (("alice", "fake-pw-a"), ("root", "fake-pw-r")):
        cookie = _login(team, user, password)
        for route in _ROUTES:
            assert _code(team.port, f"/projects/{pid}{route}", cookie=cookie) == (
                403,
                "local_project_folders_only",
            ), (user, route)


def test_single_user_mode_answers_the_binding(project, tmp_path):
    _team, pid = project
    single = _TeamDaemon(tmp_path, team_mode=False)
    try:
        for route in _ROUTES:
            assert _code(
                single.port, f"/projects/{pid}{route}", token=single.token
            ) == (409, "no_project_folder"), route
            status, _code_ = _code(
                single.port, f"/projects/proj_absent{route}", token=single.token
            )
            assert status == 404, route
    finally:
        single.close()


def test_single_user_mode_behind_a_trusted_proxy_answers_as_team_mode(
    project, tmp_path
):
    _team, pid = project
    proxied = _TeamDaemon(
        tmp_path, team_mode=False, trusted_proxy_origins=("https://lab.example",)
    )
    try:
        for route in _ROUTES:
            assert _code(
                proxied.port, f"/projects/{pid}{route}", token=proxied.token
            ) == (403, "local_project_folders_only"), route
    finally:
        proxied.close()
