"""The kernel routes, pinned before they are moved.

`Handler._api` is one method of ~2,100 lines and the agreed direction is to
carve route groups out of it. The kernel group is the first slice, and an audit
of what would catch a mistake found that it is largely unwatched:

  * `GET /frames/{id}/execution`, `/kernel`, `/status` and `/environments` had
    no frozen response shape and no route-level test at all. The one test that
    mentions `/execution` asserts a 404 raised by an *upstream* guard, so it
    passes with the handler deleted outright.
  * `kernel/restart`, `/stop`, `/start` and `/env` had a frozen shape for the
    403 "REPL disabled" envelope only. The guard was pinned; what the route
    actually does was not. Swapping the restart and stop bodies during the move
    would have passed pytest, passed the response-shape gate, and passed the
    browser smoke run (restart and start have no call site in either).

So these are not tests of the extraction. They are the tests that make the
extraction checkable, and they belong before it rather than after, when they
would be written to match whatever the moved code happens to do.

Two behaviours here look like bugs and are deliberately pinned as they are.
Ten of the twelve routes answer 200 for a frame id that does not exist, and
`kernel/install` is deliberately *not* gated by `notebook_repl` while its six
siblings are. Changing either is a behaviour change; this file's job is to
notice if the move makes one by accident.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from openai4s.config import Config, LLMConfig
from openai4s.server import gateway as gateway_mod


class _Hub:
    def emitter(self, root_frame_id):
        return lambda event: None

    def broadcast(self, root_frame_id, event):
        return None

    def has_subscriber(self, root_frame_id):
        return False

    def drop_frame(self, root_frame_id):
        return None


def _setup(tmp_path, *, notebook_repl=False):
    config = Config(
        data_dir=tmp_path, llm=LLMConfig(provider="deepseek", api_key="test-key")
    )
    if notebook_repl:
        # The flag is read through cfg at request time, so overriding the
        # attribute is enough and avoids a second SessionRunner.
        config.notebook_repl = True
    hub = _Hub()
    runner = gateway_mod.SessionRunner(config, hub, start_idle_sweeper=False)
    frame_id = runner.store.new_frame(
        kind="turn", project_id="proj-kernel", status="ready"
    )
    handler = object.__new__(gateway_mod.make_handler(config, hub, runner))
    return runner, handler, frame_id


def _call(handler, method, path, *, body=None, query=None):
    replies: list[tuple] = []
    handler._query = lambda: query or {}
    handler._body = lambda: body or {}
    handler._json = lambda value, code=200: replies.append((code, value))
    handler._send = (
        lambda code, data, content_type, extra=None, security=None: replies.append(
            (code, data, content_type, extra or {})
        )
    )
    handler._api(method, path)
    return replies[-1] if replies else None


# --------------------------------------------------------------------------
# the four routes with no net at all
# --------------------------------------------------------------------------


@pytest.mark.stubbed_backend
def test_execution_snapshot_reaches_the_coordinator(tmp_path):
    """The handler is three lines and nothing checked that they ran. The only
    existing test asserts a 404 that an upstream guard produces, so it passes
    with this body deleted."""
    runner, handler, fid = _setup(tmp_path)
    seen = []
    runner.executions = SimpleNamespace(
        snapshot=lambda f: seen.append(f) or {"session_id": f, "queue": []}
    )

    code, payload = _call(handler, "GET", f"/frames/{fid}/execution")

    assert code == 200
    assert seen == [fid], "the frame id has to reach the coordinator unchanged"
    assert payload["session_id"] == fid


def test_an_unknown_frame_is_refused_by_the_upstream_guard(tmp_path):
    """This 404 does NOT come from the handler. It comes from the `workbench`
    guard several hundred lines earlier, and it is the reason the extracted
    module cannot be called before that guard runs."""
    _runner, handler, _fid = _setup(tmp_path)

    with pytest.raises(gateway_mod.GatewayError) as raised:
        _call(handler, "GET", "/frames/no-such-frame/execution")
    assert raised.value.code == 404


@pytest.mark.stubbed_backend
def test_kernel_state_is_whatever_the_runner_reports(tmp_path):
    runner, handler, fid = _setup(tmp_path)
    runner.kernel_status = lambda f: {"state": "idle", "alive": True, "frame": f}

    code, payload = _call(handler, "GET", f"/frames/{fid}/kernel")

    assert code == 200
    assert payload == {"state": "idle", "alive": True, "frame": fid}


@pytest.mark.stubbed_backend
def test_status_combines_the_turn_and_the_kernel(tmp_path):
    """Three fields assembled inline in the route body. Nothing verified the
    assembly, so a moved copy could drop or rename one silently."""
    runner, handler, fid = _setup(tmp_path)
    runner.is_running = lambda f: True
    runner.kernel_status = lambda f: {"state": "busy"}

    code, payload = _call(handler, "GET", f"/frames/{fid}/status")

    assert code == 200
    assert payload == {
        "frame_id": fid,
        "running": True,
        # The frame's own state, which `running` cannot express: `false` covers
        # completed, cancelled and failed alike, and a client reopening a
        # session needs to know which before it can restore anything.
        "status": "ready",
        # A turn blocked on an approval request reads `processing` like any
        # running turn; this is what tells the two apart.
        "awaiting_approval": False,
        "kernel": {"state": "busy"},
    }

    runner.approval_waiting = lambda f: f == fid
    code, payload = _call(handler, "GET", f"/frames/{fid}/status")
    assert code == 200
    assert payload["awaiting_approval"] is True


@pytest.mark.stubbed_backend
def test_environments_lists_what_the_runner_offers(tmp_path):
    runner, handler, fid = _setup(tmp_path)
    runner.list_environments = lambda f: {"environments": [{"name": "python"}]}

    code, payload = _call(handler, "GET", f"/frames/{fid}/environments")

    assert code == 200
    assert payload["environments"] == [{"name": "python"}]


@pytest.mark.parametrize("route", ["kernel", "status", "environments"])
@pytest.mark.stubbed_backend
def test_these_three_answer_200_for_a_frame_that_does_not_exist(tmp_path, route):
    """Pinned as-is, not endorsed. Ten of the twelve kernel routes answer for an
    unknown id; only `/execution` and `/kernel/variables` refuse. Tidying one
    uniform frame check across the group during the move would be a behaviour
    change wearing a refactor's clothes, so record the asymmetry here where a
    reviewer can see it."""
    runner, handler, _fid = _setup(tmp_path)
    runner.kernel_status = lambda f: {"state": "none"}
    runner.is_running = lambda f: False
    runner.list_environments = lambda f: {"environments": []}

    code, _payload = _call(handler, "GET", f"/frames/ghost-frame/{route}")
    assert code == 200


# --------------------------------------------------------------------------
# the four routes where only the 403 guard was pinned
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "action,attr",
    [
        ("restart", "restart_kernel"),
        ("stop", "stop_kernel"),
        ("start", "start_kernel"),
    ],
)
@pytest.mark.stubbed_backend
def test_each_lifecycle_action_calls_its_own_runner_method(tmp_path, action, attr):
    """The gap that mattered most. With only the 403 pinned, swapping the
    restart and stop bodies passed every gate in the repo."""
    runner, handler, fid = _setup(tmp_path, notebook_repl=True)
    called = []
    for name in ("restart_kernel", "stop_kernel", "start_kernel"):
        setattr(
            runner,
            name,
            lambda frame, project, _n=name: called.append((_n, frame, project))
            or {"ok": _n},
        )

    code, payload = _call(handler, "POST", f"/frames/{fid}/kernel/{action}")

    assert code == 200
    assert [c[0] for c in called] == [attr], f"{action} must call {attr}, alone"
    assert called[0][1] == fid
    assert called[0][2] == "proj-kernel", "the frame's project, not a constant"
    assert payload["ok"] == attr


@pytest.mark.stubbed_backend
def test_a_lifecycle_action_on_an_unknown_frame_falls_back_to_the_default_project(
    tmp_path,
):
    """`store.get_frame(fid) or {}` then `.get("project_id") or "default"`. The
    fallback is load-bearing and repeated across six routes, so a move that
    drops the `or {}` turns a 200 into an AttributeError."""
    runner, handler, _fid = _setup(tmp_path, notebook_repl=True)
    seen = []
    runner.start_kernel = lambda frame, project: seen.append((frame, project)) or {}

    code, _payload = _call(handler, "POST", "/frames/ghost/kernel/start")

    assert code == 200
    assert seen == [("ghost", "default")]


@pytest.mark.stubbed_backend
def test_selecting_an_environment_passes_the_requested_name_through(tmp_path):
    runner, handler, fid = _setup(tmp_path, notebook_repl=True)
    seen = []
    runner.set_env = lambda frame, name, project: seen.append(
        (frame, name, project)
    ) or {"selected": name}

    code, payload = _call(
        handler, "POST", f"/frames/{fid}/kernel/env", body={"name": "r"}
    )

    assert code == 200
    assert seen == [(fid, "r", "proj-kernel")]
    assert payload["selected"] == "r"


@pytest.mark.stubbed_backend
def test_choosing_an_environment_is_not_gated_by_the_manual_cells_switch(tmp_path):
    """ENV-6: the session options menu offers the runtime environment whether
    or not manual Notebook cells are on; choosing one runs no code."""
    runner, handler, fid = _setup(tmp_path)
    assert runner.cfg.notebook_repl is False
    seen = []
    runner.set_env = lambda frame, name, project: seen.append(name) or {"ok": True}

    code, payload = _call(
        handler, "POST", f"/frames/{fid}/kernel/env", body={"env": "struct"}
    )

    assert (code, payload) == (200, {"ok": True})
    assert seen == ["struct"]


def test_an_r_environment_retargets_the_r_channel_without_starting_it(
    tmp_path, monkeypatch
):
    """ENV-6: picking an R environment used to be refused outright."""
    from openai4s.kernel import environments as envmod

    runner, _handler, fid = _setup(tmp_path)
    r_only = SimpleNamespace(
        name="r-lab", language="r", interpreter=None, rscript="/opt/r/bin/Rscript"
    )
    real = envmod.get_environment
    monkeypatch.setattr(
        envmod,
        "get_environment",
        lambda name: r_only if name == "r-lab" else real(name),
    )

    result = runner.set_env(fid, "r-lab", "proj-kernel")

    assert result["ok"] is True and result["language"] == "r"
    assert result["env"] == "r-lab"
    assert runner.list_environments(fid)["current_r"] == "r-lab"
    assert runner.kernel_status(fid)["alive"] is False  # nothing was started

    no_runtime = SimpleNamespace(
        name="empty", language="r", interpreter=None, rscript=None
    )
    monkeypatch.setattr(envmod, "get_environment", lambda name: no_runtime)
    assert "neither a Python nor an R" in runner.set_env(fid, "empty", "p")["error"]


@pytest.mark.stubbed_backend
def test_the_environment_name_may_arrive_under_either_key(tmp_path):
    """`b.get("env") or b.get("name")`. Two spellings, one route -- a detail
    that is invisible unless someone writes it down before moving it."""
    runner, handler, fid = _setup(tmp_path, notebook_repl=True)
    seen = []
    runner.set_env = lambda frame, name, project: seen.append(name) or {}

    _call(handler, "POST", f"/frames/{fid}/kernel/env", body={"env": "struct"})
    _call(handler, "POST", f"/frames/{fid}/kernel/env", body={"name": "r"})
    _call(handler, "POST", f"/frames/{fid}/kernel/env", body={})

    assert seen == ["struct", "r", ""]


@pytest.mark.parametrize("action", ["execute", "restart", "stop", "start", "interrupt"])
def test_the_five_repl_routes_stay_gated_when_the_notebook_is_read_only(
    tmp_path, action
):
    """Already covered elsewhere, repeated here because the extraction moves
    the gates at once and the group needs its own regression."""
    runner, handler, fid = _setup(tmp_path)
    assert runner.cfg.notebook_repl is False

    code, payload = _call(handler, "POST", f"/frames/{fid}/kernel/{action}")

    assert code == 403
    assert "disabled" in payload["error"]


def test_the_settings_switch_turns_manual_cells_on_and_off(tmp_path):
    """NB-5: manual Notebook cells were reachable only through an env var."""
    runner, handler, fid = _setup(tmp_path)

    code, payload = _call(handler, "GET", "/notebook/settings")
    assert (code, payload) == (
        200,
        {"repl_enabled": False, "env_forced": False, "can_change": True},
    )
    assert _call(handler, "POST", f"/frames/{fid}/kernel/stop")[0] == 403

    code, payload = _call(
        handler, "PUT", "/notebook/settings", body={"repl_enabled": True}
    )
    assert code == 200 and payload["repl_enabled"] is True
    assert runner.kernel_status(fid)["repl_enabled"] is True
    assert _call(handler, "POST", f"/frames/{fid}/kernel/stop")[0] == 200

    code, payload = _call(
        handler, "PUT", "/notebook/settings", body={"repl_enabled": False}
    )
    assert payload["repl_enabled"] is False
    code, payload = _call(handler, "POST", f"/frames/{fid}/kernel/stop")
    assert code == 403
    assert "Settings" in payload["error"]


def test_the_switch_takes_a_boolean_and_cannot_turn_off_the_environment(tmp_path):
    from openai4s.server.errors import GatewayError

    _runner, handler, _fid = _setup(tmp_path, notebook_repl=True)
    with pytest.raises(GatewayError) as refused:
        _call(handler, "PUT", "/notebook/settings", body={"repl_enabled": "false"})
    assert refused.value.code == 400

    code, payload = _call(
        handler, "PUT", "/notebook/settings", body={"repl_enabled": False}
    )
    assert (code, payload) == (
        200,
        {"repl_enabled": True, "env_forced": True, "can_change": False},
    )


def test_members_read_the_switch_but_only_an_admin_changes_it(tmp_path):
    from openai4s.server.errors import GatewayError

    _runner, handler, _fid = _setup(tmp_path)
    handler._team_identity = SimpleNamespace(is_admin=False, user_id="member")
    code, payload = _call(handler, "GET", "/notebook/settings")
    assert code == 200 and payload["can_change"] is False
    with pytest.raises(GatewayError) as refused:
        _call(handler, "PUT", "/notebook/settings", body={"repl_enabled": True})
    assert refused.value.code == 403
    assert refused.value.error_code == "admin_only"

    handler._team_identity = SimpleNamespace(is_admin=True, user_id="admin")
    code, payload = _call(
        handler, "PUT", "/notebook/settings", body={"repl_enabled": True}
    )
    assert code == 200 and payload["repl_enabled"] is True


@pytest.mark.stubbed_backend
def test_install_is_deliberately_not_gated_by_the_notebook_flag(tmp_path):
    """The asymmetry the comment in the route body explains: installing into a
    prebuilt environment is a Compute affordance, not the code REPL. Unifying
    the six gates into one during the move must not sweep this in."""
    runner, handler, fid = _setup(tmp_path)
    assert runner.cfg.notebook_repl is False
    seen = {}

    def install(packages, **kwargs):
        seen.update({"packages": packages, **kwargs})
        return {"installed": packages}

    runner.install_packages = install
    code, payload = _call(
        handler, "POST", f"/frames/{fid}/kernel/install", body={"package": "numpy"}
    )

    assert code == 200, "install must answer even with the REPL disabled"
    assert seen["packages"] == ["numpy"]
    assert seen["root_frame_id"] == fid
    assert seen["restart"] is True, "restart defaults to True when unstated"


@pytest.mark.stubbed_backend
def test_install_accepts_a_list_as_well_as_a_single_package(tmp_path):
    runner, handler, fid = _setup(tmp_path)
    seen = {}
    runner.install_packages = lambda packages, **kw: seen.update(
        {"packages": packages}
    ) or {"installed": packages}

    _call(
        handler,
        "POST",
        f"/frames/{fid}/kernel/install",
        body={"packages": ["numpy", "scipy"]},
    )
    assert seen["packages"] == ["numpy", "scipy"]


# --------------------------------------------------------------------------
# the query string, and the fallthrough
# --------------------------------------------------------------------------


@pytest.mark.stubbed_backend
def test_variable_inspection_reads_the_language_from_the_query(tmp_path):
    """`q` is an `_api` local, read on exactly one line of the 222 being moved.
    An extraction whose signature omits it raises NameError here and nowhere
    else -- including on the default path, because `q.get` is evaluated before
    the "python" fallback applies."""
    runner, handler, fid = _setup(tmp_path)
    seen = []
    runner.variables = SimpleNamespace(
        inspect=lambda frame, language: seen.append((frame, language))
        or {"variables": []}
    )

    _call(
        handler,
        "GET",
        f"/frames/{fid}/kernel/variables",
        query={"language": ["r"]},
    )
    assert seen == [(fid, "r")]

    seen.clear()
    _call(handler, "GET", f"/frames/{fid}/kernel/variables")
    assert seen == [(fid, "python")], "no query means python, not a crash"


@pytest.mark.stubbed_backend
def test_an_unsupported_inspection_language_is_refused(tmp_path):
    runner, handler, fid = _setup(tmp_path)
    runner.variables = SimpleNamespace(
        inspect=lambda frame, language: pytest.fail("must not reach the kernel")
    )

    code, payload = _call(
        handler,
        "GET",
        f"/frames/{fid}/kernel/variables",
        query={"language": ["julia"]},
    )
    assert code == 400
    assert "python or r" in payload["error"]


def test_a_matched_path_with_the_wrong_method_falls_through_to_404(tmp_path):
    """Every branch is `if m and method == ...`, so a matched regex is not a
    handled request. An extracted module that returns `bool(regex_matched)`
    swallows these twelve 404s into an empty response."""
    _runner, handler, fid = _setup(tmp_path)

    code, payload = _call(handler, "GET", f"/frames/{fid}/kernel/execute")

    assert code == 404
    assert payload["path"] == f"/frames/{fid}/kernel/execute"
    assert payload["method"] == "GET"


# --------------------------------------------------------------------------
# the extraction itself
# --------------------------------------------------------------------------


def test_the_registry_is_the_exact_runtime_match_chain(monkeypatch):
    """Every declared route must be consulted once, in declaration order.

    The inventory trusts ``ROUTES`` while runtime dispatch remains the explicit
    chain in ``handle``. Recording every matcher consultation catches the
    registry-only direction: a route declared but never consulted would be
    documented and always 404.

    It cannot catch the other direction on its own -- a branch that matches by
    some means other than ``RouteSpec.match`` never reaches the recorder -- so
    the idiom count in the next test is what covers a handler-only route.
    Identity, not equality: ``RouteSpec`` is a frozen dataclass compared by
    value, so ``==`` would also accept a locally-built look-alike.
    """
    from openai4s.server import contract, kernel_routes

    consulted = []

    def record_match(spec, method, path):
        consulted.append((spec, method, path))
        return None

    monkeypatch.setattr(contract.RouteSpec, "match", record_match)

    handled = kernel_routes.handle(
        None,
        "OPTIONS",
        # Must clear the `/frames/` prefix guard, or the chain short-circuits
        # before consulting anything.
        "/frames/__route_registry_probe__/__nope__",
        {},
        None,
        None,
    )

    assert handled is False
    assert [spec for spec, _, _ in consulted] == list(kernel_routes.ROUTES)
    assert all(
        spec is declared
        for (spec, _, _), declared in zip(consulted, kernel_routes.ROUTES)
    )
    # Arguments in the declared order. `_ENV.match(sub, method)` would otherwise
    # record the right spec in the right slot while the route is dead.
    assert {(method, path) for _, method, path in consulted} == {
        ("OPTIONS", "/frames/__route_registry_probe__/__nope__")
    }


def test_every_matcher_in_the_handler_is_a_declared_route():
    """The handler-only direction, which consultation-recording cannot see.

    A thirteenth branch written the legacy way -- ``re.fullmatch(r"/frames/...",
    sub)`` -- is a live route that never calls ``RouteSpec.match``, so the chain
    test above stays green while the route is absent from ``http_routes()`` and
    from both captured contracts. Counting the route-matching idioms in the
    source is what notices, and it names the real cause rather than accusing
    `_route_sources` of having stopped reading a file.
    """
    import inspect
    import re as _re

    from openai4s.server import kernel_routes

    body = inspect.getsource(kernel_routes.handle)
    spec_matches = len(_re.findall(r"\.match\(method, sub\)", body))
    raw_matches = _re.findall(r'fullmatch\(\s*r?"(/[^"]*)"', body)

    assert spec_matches == len(kernel_routes.ROUTES), (
        f"handle() consults {spec_matches} RouteSpec matchers but ROUTES "
        f"declares {len(kernel_routes.ROUTES)}"
    )
    assert raw_matches == [], (
        "these paths are matched directly instead of through a RouteSpec, so "
        f"they are live but absent from the contract inventory: {raw_matches}"
    )


def test_the_group_reports_when_it_does_not_own_a_path():
    """The tri-state contract, checked directly rather than through the chain.
    A module that answered `bool(regex_matched)` would claim these."""
    from openai4s.server import kernel_routes

    for path in ("/projects", "/frames/f-1/messages", "/artifacts/a-1"):
        assert (
            kernel_routes.handle(None, "GET", path, {}, None, None) is False
        ), f"{path} is not a kernel route"


@pytest.mark.stubbed_backend
def test_a_matched_path_with_the_wrong_method_is_reported_unhandled(tmp_path):
    """Matched-but-not-handled has to reach the caller as False, or the twelve
    wrong-method 404s become empty responses."""
    from openai4s.server import kernel_routes

    _runner, handler, fid = _setup(tmp_path)
    emitted = []
    handler._json = lambda value, code=200: emitted.append((code, value))

    handled = kernel_routes.handle(
        handler, "GET", f"/frames/{fid}/kernel/execute", {}, None, None
    )
    assert handled is False
    assert emitted == [], "nothing may be emitted for a path it did not handle"


def test_the_moved_routes_are_still_contract_inventory():
    """The failure prerequisite 3 exists to prevent: routes that leave
    gateway.py must not leave the documented surface with it."""
    from openai4s.server.contract import http_routes

    routes = http_routes()
    for path in (
        "/frames/([^/]+)/kernel",
        "/frames/([^/]+)/kernel/execute",
        "/frames/([^/]+)/kernel/variables",
        "/frames/([^/]+)/status",
        "/frames/([^/]+)/environments",
        "/frames/([^/]+)/execution",
    ):
        assert path in routes, f"{path} fell out of the inventory when it moved"


def _mutating_route_ids():
    from openai4s.server import kernel_routes

    return [spec.name for spec in kernel_routes.ROUTES if spec.mutates]


def _mutating_routes():
    from openai4s.server import kernel_routes

    return [spec for spec in kernel_routes.ROUTES if spec.mutates]


@pytest.mark.parametrize("spec", _mutating_routes(), ids=_mutating_route_ids())
def test_the_quarantine_guard_still_covers_the_mutating_routes(spec, tmp_path):
    """The position dependency, verified rather than asserted in a comment.
    Nothing inside the extracted module re-checks writability, so a call site
    moved above that guard would make the code-execution endpoint live on a
    session imported from an untrusted archive and marked view-only.

    Parametrised over `ROUTES`, not over a hand-written list. Asserting only
    `kernel/execute` left the other six mutating routes -- restart, stop,
    interrupt, start, install, env -- with no quarantine assertion anywhere in
    the suite, while this module's docstring and `README.md` both claim the
    dependency is tested rather than merely commented. Deriving the cases from
    `spec.mutates` also gives that field its first consumer outside a test that
    restates it: a route declared `mutates=True` must now actually be
    write-gated, and a new one joins this test by existing.
    """
    from openai4s.server.session_package import session_import_quarantine_key

    runner, handler, fid = _setup(tmp_path, notebook_repl=True)
    runner.store.set_setting(session_import_quarantine_key(fid), "1")
    path = spec.pattern.replace(r"([^/]+)", fid)

    with pytest.raises(gateway_mod.GatewayError) as raised:
        _call(handler, spec.method, path, body={"code": "1"})
    assert raised.value.code == 423, f"{spec.name} is not write-protected"


def test_a_session_cell_traceback_uses_the_cell_number_the_notebook_shows(tmp_path):
    """NB-9: through the real runner and kernel, a failed cell's traceback
    names `<cell N>` with N the cell_index the Notebook and the chat card show,
    not the worker's private counter."""
    runner, _handler, fid = _setup(tmp_path, notebook_repl=True)
    try:
        runner.run_repl(fid, "proj-kernel", "a = 1")
        outcome = runner.run_repl(fid, "proj-kernel", "b = 2\n1 / 0")
        cell = outcome["cell"]
        index = cell.get("cell_index")
        assert isinstance(index, int) and index >= 2
        assert f'File "<cell {index}>", line 2, in <module>' in cell["error"]
    finally:
        runner.close()


def test_the_cell_number_is_only_offered_to_kernels_that_take_it():
    class _Takes:
        def execute(
            self, code, origin="agent", on_chunk=None, *, cell_id=None, cell_label=None
        ):
            return {}

    class _Fake:
        def execute(self, code, origin="agent", on_chunk=None, *, cell_id=None):
            return {}

    assert gateway_mod._cell_label_kwargs(_Takes(), 7) == {"cell_label": "7"}
    assert gateway_mod._cell_label_kwargs(_Fake(), 7) == {}
    assert gateway_mod._cell_label_kwargs(_Takes(), None) == {}
    assert gateway_mod._cell_label_kwargs(_Takes(), True) == {}


# --------------------------------------------------------------------------
# a session's background cells: seen and stoppable (SEC-8)
# --------------------------------------------------------------------------


def test_a_manual_cells_background_launch_is_the_users_whatever_origin_it_claims(
    tmp_path,
):
    """SEC-8 wiring, through the real runner and kernel: the gateway binds the
    Cell's origin host-side around `kernel.execute`, so a manual Notebook
    cell's `host.exec_background` is the user's even when it passes
    `origin="agent"`, and an agent turn's Stop leaves it alone. Without the
    binding the launch is "unknown" and would be tied to the turn."""
    runner, _handler, fid = _setup(tmp_path, notebook_repl=True)
    runner.store.set_permission_rule(
        scope="global", tool="exec_background", pattern="*", decision="allow"
    )
    try:
        # The session dispatcher exists once the kernel has started.
        runner.run_repl(fid, "proj-kernel", "warm = 1")
        st = runner._state(fid, "proj-kernel")
        st.dispatcher.set_task_evidence_scope(turn_id="turn-1")
        outcome = runner.run_repl(
            fid,
            "proj-kernel",
            'job = host.exec_background("import time\\ntime.sleep(30)", origin="agent")',
        )
        assert not outcome["cell"].get("error"), outcome["cell"].get("error")
        cells = runner.background_cells(fid)
        assert len(cells) == 1
        assert cells[0]["launched_by"] == "user"
        assert st.dispatcher.stop_turn_background() == []
        runner.stop_background_cell(fid, cells[0]["exec_id"])
    finally:
        runner.close()


def test_a_session_with_no_background_cells_lists_none(tmp_path):
    """Real response, no stub: a session that never launched one."""
    _runner, handler, fid = _setup(tmp_path)

    code, payload = _call(handler, "GET", f"/frames/{fid}/background")

    assert code == 200
    assert payload == {"frame_id": fid, "cells": []}


@pytest.mark.stubbed_backend
def test_the_background_routes_list_and_stop_through_the_runner(tmp_path):
    runner, handler, fid = _setup(tmp_path)
    cell = {
        "exec_id": "exec-abc123",
        "status": "running",
        "started_at": 1,
        "ended_at": None,
        "interrupted": False,
        "stop_requested": False,
        "launched_by": "agent",
        "code_preview": "for i in range(600):",
        "output_tail": "tick 3",
    }
    stops: list[tuple] = []
    runner.background_cells = lambda f: [cell] if f == fid else []

    def stop(f, exec_id):
        stops.append((f, exec_id))
        if exec_id == "exec-abc123":
            return {"ok": True, "exec_id": exec_id, "status": "stopping"}
        return {"ok": False, "exec_id": exec_id, "reason": "no such background cell"}

    runner.stop_background_cell = stop

    code, payload = _call(handler, "GET", f"/frames/{fid}/background")
    assert code == 200 and payload == {"frame_id": fid, "cells": [cell]}

    code, payload = _call(handler, "POST", f"/frames/{fid}/background/exec-abc123/stop")
    assert code == 200 and payload["status"] == "stopping"
    code, payload = _call(handler, "POST", f"/frames/{fid}/background/exec-gone/stop")
    assert code == 409 and payload["ok"] is False
    code, payload = _call(handler, "POST", f"/frames/{fid}/background/-bad/stop")
    assert code == 400
    assert stops == [(fid, "exec-abc123"), (fid, "exec-gone")]


def test_the_kernel_route_reports_the_r_slot_of_an_r_only_session(tmp_path):
    """SCI-35: every other field of `/kernel` is the Python slot's. A session
    that only ever ran R cells read as "not started" (and "ended" once the
    daemon closed it) while its R kernel was live. The R slot reports its own
    state beside them, through the real route, from a real R worker process
    (the protocol-faithful fake interpreter) and, once the session is gone,
    from its persisted generation."""
    import stat
    from pathlib import Path

    from openai4s.kernel.r_kernel import spawn_r_kernel

    fake = Path(__file__).parent / "fixtures" / "fake_rscript.py"
    fake.chmod(fake.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    runner, handler, fid = _setup(tmp_path)

    code, payload = _call(handler, "GET", f"/frames/{fid}/kernel")
    assert code == 200
    assert payload["r"] == {"state": "none", "alive": False, "generation_id": None}

    st = runner._state(fid, "proj-kernel")
    lease = st.kernels.ensure(
        "r",
        None,
        lambda: spawn_r_kernel(cwd=str(st.workspace), rscript=str(fake)),
    )
    try:
        code, payload = _call(handler, "GET", f"/frames/{fid}/kernel")
        assert code == 200
        # The Python slot never started, and says so; the R slot is live.
        assert payload["alive"] is False and payload["state"] == "none"
        assert payload["generation_id"] is None
        assert payload["r"] == {
            "state": "running",
            "alive": True,
            "generation_id": lease.generation_id,
        }
        code, status = _call(handler, "GET", f"/frames/{fid}/status")
        assert code == 200 and status["kernel"]["r"]["alive"] is True
    finally:
        runner.close()

    later = gateway_mod.SessionRunner(runner.cfg, _Hub(), start_idle_sweeper=False)
    try:
        assert later.kernel_status(fid)["r"] == {
            "state": "ended",
            "alive": False,
            "generation_id": lease.generation_id,
        }
    finally:
        later.close()


# --------------------------------------------------------------------------
# P0-2: manual Cell submission receipts -- the repository
#
# The key, the states and the reading rules are the plain-message receipts'
# (tests/test_followup_admission.py pins those); what is pinned here is what
# differs: the frozen language and branch, the correlation a refusal takes
# back, and the one-shot Cell link that is exact evidence the Cell started.
# --------------------------------------------------------------------------

from openai4s.storage import message_admissions as _message_receipts  # noqa: E402
from openai4s.storage import repl_admissions as repl_receipts  # noqa: E402


def _crid(seed: str) -> str:
    """A well-formed client id, distinct per test."""
    import hashlib

    return hashlib.sha256(seed.encode("utf-8")).hexdigest()[:32]


def _repl_repo(tmp_path):
    from openai4s.store import get_store

    store = get_store(Config(data_dir=tmp_path).db_path)
    fid = store.new_frame(kind="turn", project_id="proj-kernel", status="ready")
    return store, store.repl_admissions, fid


def _claim(repo, fid, crid, *, daemon="d1", branch=None, language="python", code="1"):
    return repo.claim(
        root_frame_id=fid,
        initiator="",
        client_request_id=crid,
        request_digest=repl_receipts.request_digest(code=code, language=language),
        language=language,
        branch_id=branch or fid,
        daemon_instance=daemon,
    )


def test_a_repl_receipt_is_claimed_once_with_its_language_and_branch_frozen(tmp_path):
    store, repo, fid = _repl_repo(tmp_path)
    try:
        crid = _crid("claim-once")
        created, row = _claim(repo, fid, crid, branch="branch-a", code="x = 1")
        assert created and row["state"] == "pending"
        assert row["language"] == "python" and row["branch_id"] == "branch-a"
        # A second claim -- another language, branch and daemon -- changes nothing.
        again, row2 = _claim(
            repo, fid, crid, daemon="d2", branch="branch-b", language="r", code="y"
        )
        assert not again
        assert row2["request_digest"] == row["request_digest"]
        assert (row2["language"], row2["branch_id"], row2["daemon_instance"]) == (
            "python",
            "branch-a",
            "d1",
        )
    finally:
        store.close()


def test_a_repl_receipt_only_moves_out_of_pending_and_a_refusal_takes_its_ids(
    tmp_path,
):
    store, repo, fid = _repl_repo(tmp_path)
    try:
        key = {"root_frame_id": fid, "initiator": "", "client_request_id": _crid("cas")}
        _claim(repo, fid, key["client_request_id"])
        assert repo.correlate(**key, job_id="job-1", execution_id="repl-1")
        # Once only: a correlated row is not re-pointed.
        assert not repo.correlate(**key, job_id="job-2", execution_id="repl-2")
        assert not repo.accept(**key, job_id="job-2")
        assert repo.accept(**key, job_id="job-1")
        assert not repo.refuse(**key, code="late", status=500)
        assert not repo.accept(**key, job_id="job-1")
        row = repo.get(**key)
        assert row["state"] == "accepted" and row["execution_id"] == "repl-1"

        refused = {**key, "client_request_id": _crid("refused")}
        _claim(repo, fid, refused["client_request_id"], branch="branch-a")
        assert repo.correlate(**refused, job_id="job-3", execution_id="repl-3")
        assert repo.refuse(**refused, code="worker_not_started", status=500)
        row = repo.get(**refused)
        assert row["state"] == "refused"
        assert row["job_id"] is None and row["execution_id"] is None, row
        assert row["producing_cell_id"] is None
        assert (row["refusal_code"], row["refusal_status"]) == (
            "worker_not_started",
            500,
        )
        # What was asked stays: the language and the branch it was frozen to.
        assert row["language"] == "python" and row["branch_id"] == "branch-a"
        assert not repo.correlate(**refused, job_id="job-4", execution_id="repl-4")
    finally:
        store.close()


def test_the_cell_link_is_written_once_and_never_on_a_refused_or_foreign_row(
    tmp_path,
):
    store, repo, fid = _repl_repo(tmp_path)
    try:
        other = store.new_frame(kind="turn", project_id="proj-kernel", status="ready")
        key = {
            "root_frame_id": fid,
            "initiator": "",
            "client_request_id": _crid("link"),
        }
        _claim(repo, fid, key["client_request_id"])
        assert repo.correlate(**key, job_id="job-1", execution_id="repl-link")
        # Another session's Cell with the same execution id matches nothing.
        assert not repo.link_cell(
            root_frame_id=other, execution_id="repl-link", producing_cell_id="c-x"
        )
        assert repo.link_cell(
            root_frame_id=fid, execution_id="repl-link", producing_cell_id="c-1"
        )
        # A second Cell on the same ticket does not re-point it.
        assert not repo.link_cell(
            root_frame_id=fid, execution_id="repl-link", producing_cell_id="c-2"
        )
        assert repo.get(**key)["producing_cell_id"] == "c-1"
        # A legacy ticket has no receipt at all.
        assert not repo.link_cell(
            root_frame_id=fid, execution_id="repl-legacy", producing_cell_id="c-3"
        )

        refused = {**key, "client_request_id": _crid("link-refused")}
        _claim(repo, fid, refused["client_request_id"])
        assert repo.correlate(**refused, job_id="job-2", execution_id="repl-gone")
        assert repo.refuse(**refused, code="worker_not_started", status=500)
        assert not repo.link_cell(
            root_frame_id=fid, execution_id="repl-gone", producing_cell_id="c-4"
        )
        assert repo.get(**refused)["producing_cell_id"] is None
    finally:
        store.close()


def test_a_linked_cell_is_exact_evidence_the_cell_started_across_a_restart():
    """A previous daemon's `pending` row with a ticket is `indeterminate` for
    a message. For a Cell the link is written inside the admitted lease, so
    the same row carrying one started -- `accepted`, not a shrug."""
    base = {
        "state": "pending",
        "daemon_instance": "daemon-before-the-restart",
        "job_id": "job-1",
        "execution_id": "repl-1",
        "producing_cell_id": None,
        "refusal_code": None,
    }
    now = {"current_instance": "daemon-after-the-restart"}
    assert repl_receipts.repl_effective_state(base, **now) == ("indeterminate", None)
    assert repl_receipts.repl_effective_state(
        {**base, "producing_cell_id": "c-1"}, **now
    ) == ("accepted", None)
    assert repl_receipts.repl_effective_state({**base, "job_id": None}, **now) == (
        "refused",
        repl_receipts.NOT_STARTED_CODE,
    )
    # This daemon's own row, mid-claim; and this daemon's record of a start.
    mine = {"current_instance": "daemon-before-the-restart"}
    assert repl_receipts.repl_effective_state(base, **mine) == ("pending", None)
    assert repl_receipts.repl_effective_state(
        base, **mine, local={"phase": repl_receipts.LocalOutcomes.STARTED}
    ) == ("accepted", None)
    # Terminal rows pass through untouched.
    assert repl_receipts.repl_effective_state(
        {**base, "state": "refused", "refusal_code": "queue_full"}, **now
    ) == ("refused", "queue_full")
    # The same reading as messages wherever the Cell link is absent.
    assert repl_receipts.effective_state is _message_receipts.effective_state


def test_the_repl_receipt_repository_bounds_what_a_row_may_hold(tmp_path):
    store, repo, fid = _repl_repo(tmp_path)
    try:
        for bad in ("Z" * 32, "a" * 31, "a" * 33):
            with pytest.raises(ValueError):
                _claim(repo, fid, bad)
        with pytest.raises(ValueError):
            repo.claim(
                root_frame_id=fid,
                initiator="u" * 129,
                client_request_id=_crid("bound"),
                request_digest="a" * 64,
                language="python",
                branch_id=fid,
                daemon_instance="d",
            )
        for field, value in (("language", "julia"), ("branch_id", "")):
            fields = {"language": "python", "branch_id": fid, field: value}
            with pytest.raises(ValueError):
                repo.claim(
                    root_frame_id=fid,
                    initiator="",
                    client_request_id=_crid("bound"),
                    request_digest="a" * 64,
                    daemon_instance="d",
                    **fields,
                )
        key = {
            "root_frame_id": fid,
            "initiator": "",
            "client_request_id": _crid("bound"),
        }
        _claim(repo, fid, key["client_request_id"])
        with pytest.raises(ValueError):
            repo.correlate(**key, job_id="j" * 129, execution_id="e")
        with pytest.raises(ValueError):
            repo.correlate(**key, job_id="j", execution_id="")
        assert repo.refuse(**key, code="c" * 500, status=400)
        assert len(repo.get(**key)["refusal_code"]) == repl_receipts.MAX_CODE_CHARS
    finally:
        store.close()


def test_the_repl_digest_is_over_the_code_exactly_and_the_language():
    digest = repl_receipts.request_digest(code="x = 1\n", language="python")
    assert digest == repl_receipts.request_digest(code="x = 1\n", language="python")
    # Whitespace is meaning in Python: a changed indent is different code.
    assert digest != repl_receipts.request_digest(code="x = 1", language="python")
    assert digest != repl_receipts.request_digest(code=" x = 1\n", language="python")
    assert digest != repl_receipts.request_digest(code="x = 1\n", language="r")
    assert len(digest) == 64
    with pytest.raises(ValueError):
        repl_receipts.request_digest(code=1, language="python")  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        repl_receipts.request_digest(code="1", language="Python")


def test_a_repl_receipt_is_not_agent_readable(tmp_path):
    store, _repo, _fid = _repl_repo(tmp_path)
    try:
        with pytest.raises(PermissionError):
            store.query("SELECT * FROM repl_admissions")
    finally:
        store.close()


def test_repl_receipts_go_with_their_session_and_with_their_project(tmp_path):
    runner, _handler, _fid = _setup(tmp_path)
    try:
        store = runner.store
        repo = store.repl_admissions
        store.create_project(name="doomed", description="", context="")
        store.create_project(name="kept", description="", context="")
        projects = {p["name"]: p["project_id"] for p in store.list_projects()}
        first = runner.create_session(projects["doomed"])
        second = runner.create_session(projects["doomed"])
        survivor = runner.create_session(projects["kept"])
        for fid in (first, second, survivor):
            _claim(repo, fid, _crid("cascade-" + fid))

        def _rows(fid):
            return store._conn.execute(
                "SELECT COUNT(*) FROM repl_admissions WHERE root_frame_id=?", (fid,)
            ).fetchone()[0]

        runner.delete_session(first)
        assert _rows(first) == 0 and _rows(second) == 1
        runner.delete_project(projects["doomed"])
        assert _rows(second) == 0
        assert _rows(survivor) == 1, "another project's receipt was deleted"
    finally:
        runner.close()
