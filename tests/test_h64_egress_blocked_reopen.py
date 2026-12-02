"""H-64: a reopened Cell card still says how many requests the network policy
blocked.

The live ``notebook_cell_finished`` event carried ``egress_blocked`` but the
execution log did not keep it, so the line was gone after a reload. The count
is now stored with the Cell (``execution_log.egress_blocked``, migration 50),
from the same kernel result and the same function as the live event, and the
execution-log route returns it under the live event's name.
"""

from __future__ import annotations

import sqlite3
from types import SimpleNamespace

from openai4s.config import Config, LLMConfig
from openai4s.execution import CaptureResult, CellRequest
from openai4s.kernel import KernelSupervisor
from openai4s.server.cell_run import CellExecutionPorts, CellExecutionService
from openai4s.storage.migrations import SCHEMA_VERSION
from openai4s.store import get_store

#: What ``Kernel.execute`` puts on a Cell's result when the proxy refused
#: requests (H-63): two refusals of one host and one of another.
REFUSALS = [
    {"host": "example.com", "code": "not_allowlisted", "detail": "", "count": 2},
    {"host": "203.0.113.9", "code": "ip_literal", "detail": "", "count": 1},
]


def _cfg(tmp_path):
    return Config(
        data_dir=tmp_path, llm=LLMConfig(provider="deepseek", api_key="test-key")
    )


def _stored(store, root):
    return {
        row[0]: row[1]
        for row in store._conn.execute(
            "SELECT producing_cell_id, egress_blocked FROM execution_log "
            "WHERE root_frame_id=?",
            (root,),
        )
    }


class _Ports:
    """The ports a Cell walks through; the kernel result is scripted."""

    def __init__(self, store, results):
        self.store = store
        self.results = list(results)

    def build(self):
        return CellExecutionPorts(
            prepare_language=lambda session, language: None,
            kernel_id=lambda session, language: language,
            snapshot=lambda workspace: {},
            protect_versions=lambda session: None,
            safety_refusal=lambda session, code, origin: None,
            run=lambda session, request, cell_id, on_chunk, lease: self.results.pop(0),
            capture=lambda *args: CaptureResult(),
            emit_artifact_step=lambda *args: None,
            record_cell=self.store.log_cell,
        )


def test_the_count_is_stored_with_the_cell_and_a_clean_cell_stores_null(tmp_path):
    store = get_store(_cfg(tmp_path / "data").db_path)
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    session = SimpleNamespace(
        root_frame_id=store.new_frame(project_id="p"),
        project_id="p",
        workspace=workspace,
        cell_index=0,
        kernels=KernelSupervisor(),
    )
    refused = {"stdout": "", "stderr": "", "error": "ProxyError: 403"}
    refused["egress_refusals"] = REFUSALS
    clean = {"stdout": "ok\n", "stderr": "", "error": None}
    ids = iter(["cell-blocked", "cell-clean"])
    service = CellExecutionService(
        _Ports(store, [refused, clean]).build(), id_factory=lambda: next(ids)
    )
    events: list[dict] = []
    try:
        for code in ("fetch()", "print('ok')"):
            service.execute(
                session, CellRequest(code, "agent", stream=True), events.append
            )

        assert _stored(store, session.root_frame_id) == {
            "cell-blocked": 3,
            "cell-clean": None,
        }
        listed = {
            c["producing_cell_id"]: c for c in store.list_cells(session.root_frame_id)
        }
        assert listed["cell-blocked"]["egress_blocked"] == 3
        assert listed["cell-clean"]["egress_blocked"] is None
        assert store.cell_detail("cell-blocked")["egress_blocked"] == 3
        assert store.cell_detail("cell-clean")["egress_blocked"] is None
        # The live event and the stored row say the same number.
        finished = {
            e["producing_cell_id"]: e
            for e in events
            if e["type"] == "notebook_cell_finished"
        }
        assert finished["cell-blocked"]["egress_blocked"] == 3
        assert "egress_blocked" not in finished["cell-clean"]
    finally:
        store.close()


def test_a_cli_or_delegated_cell_keeps_the_count_too(tmp_path):
    from openai4s.agent.cell_record import DelegatedCellRecorder

    store = get_store(_cfg(tmp_path).db_path)
    try:
        frame = store.new_frame(project_id="p")
        recorder = DelegatedCellRecorder(store, frame, origin="agent")
        action = SimpleNamespace(language="python", code="fetch()")
        recorder.after(action, None, {"id": "cli-1", "egress_refusals": REFUSALS})
        recorder.after(action, None, {"id": "cli-2", "stdout": "fine"})
        assert _stored(store, frame) == {"cli-1": 3, "cli-2": None}
    finally:
        store.close()


def test_the_reopen_route_returns_the_stored_count(tmp_path):
    from openai4s.server import gateway as gateway_mod

    class _Hub:
        def emitter(self, root_frame_id):
            return lambda event: None

        def broadcast(self, root_frame_id, event):
            return None

    cfg = _cfg(tmp_path)
    runner = gateway_mod.SessionRunner(cfg, _Hub())
    handler = object.__new__(gateway_mod.make_handler(cfg, _Hub(), runner))
    store = get_store(cfg.db_path)
    fid = store.new_frame(kind="turn", project_id="default", status="ready")
    store.log_cell(
        frame_id=fid,
        root_frame_id=fid,
        code="fetch()",
        result={"id": "cell-1", "error": "ProxyError", "egress_refusals": REFUSALS},
        cell_index=1,
    )
    store.log_cell(
        frame_id=fid,
        root_frame_id=fid,
        code="print(1)",
        result={"id": "cell-2", "stdout": "1\n"},
        cell_index=2,
    )
    replies = []
    handler._query = lambda: {}
    handler._body = lambda: {}
    handler._json = lambda obj, code=200: replies.append((code, obj))

    handler._api("GET", f"/frames/{fid}/execution-log")

    code, body = replies[-1]
    assert code == 200
    assert [(e["producing_cell_id"], e["egress_blocked"]) for e in body["entries"]] == [
        ("cell-1", 3),
        ("cell-2", None),
    ]


def test_the_store_keeps_only_a_positive_integer(tmp_path):
    store = get_store(_cfg(tmp_path).db_path)
    try:
        frame = store.new_frame(project_id="p")
        cases = {
            "given-5": 5,
            "text": "3",
            "bool": True,
            "zero": 0,
            "negative": -1,
            "too-big": 2**63,
        }
        for cell_id, value in cases.items():
            store.log_cell(
                frame_id=frame,
                root_frame_id=frame,
                code="x",
                result={"id": cell_id},
                egress_blocked=value,
            )
        # A result whose refusals are not a list counts nothing.
        store.log_cell(
            frame_id=frame,
            root_frame_id=frame,
            code="x",
            result={"id": "malformed", "egress_refusals": "example.com"},
        )
        assert _stored(store, frame) == {
            "given-5": 5,
            "text": None,
            "bool": None,
            "zero": None,
            "negative": None,
            "too-big": None,
            "malformed": None,
        }
    finally:
        store.close()


def test_a_session_package_carries_the_count(tmp_path):
    from openai4s.server.session_package import SessionPackageService
    from openai4s.storage.snapshots import WorkspaceCAS
    from openai4s.store import Store

    store = Store(tmp_path / "openai4s.db")

    def workspace(root_frame_id, branch_id):
        path = tmp_path / "ws" / root_frame_id / branch_id
        path.mkdir(parents=True, exist_ok=True)
        return path

    service = SessionPackageService(
        store,
        data_dir=tmp_path,
        workspace=workspace,
        cas=WorkspaceCAS(tmp_path / "cas"),
    )
    try:
        project = store.create_project(name="Egress")
        root = store.new_frame(project_id=project["project_id"], kind="turn")
        for index, result in enumerate(
            (
                {"id": "c-blocked", "error": "ProxyError", "egress_refusals": REFUSALS},
                {"id": "c-clean", "stdout": "ok"},
            ),
            start=1,
        ):
            store.log_cell(
                frame_id=root,
                root_frame_id=root,
                code=f"step_{index}()",
                result=result,
                cell_index=index,
            )

        imported = service.import_bytes(service.export(root)["data"])

        cells = store.list_cells(imported["root_frame_id"])
        assert [(c["code"], c["egress_blocked"]) for c in cells] == [
            ("step_1()", 3),
            ("step_2()", None),
        ]
    finally:
        store.close()


# -- upgrade ------------------------------------------------------------------


def _rewind_to_schema_49(db):
    """Rebuild execution_log as schema 49 had it and mark the database 49.

    A rebuild, not ALTER TABLE DROP COLUMN: dropping a table's last column
    makes an older SQLite walk back to the nearest comma.
    """

    with sqlite3.connect(str(db)) as connection:
        (ddl,) = connection.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='execution_log'"
        ).fetchone()
        indexes = [
            sql
            for (sql,) in connection.execute(
                "SELECT sql FROM sqlite_master WHERE type='index' "
                "AND tbl_name='execution_log' AND sql IS NOT NULL"
            )
        ]
        v49 = ddl[: ddl.index(",\n    -- v50:")] + "\n)"
        connection.execute(v49.replace("execution_log", "_v49_execution_log", 1))
        columns = ",".join(
            row[1]
            for row in connection.execute("PRAGMA table_info(_v49_execution_log)")
        )
        assert "egress_blocked" not in columns.split(",")
        connection.execute(
            f"INSERT INTO _v49_execution_log({columns}) "
            f"SELECT {columns} FROM execution_log"
        )
        connection.execute("DROP TABLE execution_log")
        connection.execute("ALTER TABLE _v49_execution_log RENAME TO execution_log")
        for sql in indexes:
            connection.execute(sql)
        connection.execute("DELETE FROM schema_migrations WHERE version>=50")
        connection.execute("PRAGMA user_version = 49")


def test_a_schema_49_database_gains_the_column_and_keeps_its_cells(tmp_path):
    db = _cfg(tmp_path).db_path
    store = get_store(db)
    frame = store.new_frame(project_id="p")
    store.log_cell(
        frame_id=frame,
        root_frame_id=frame,
        code="before()",
        result={"id": "old", "stdout": "kept\n"},
    )
    store.close()
    _rewind_to_schema_49(db)

    upgraded = get_store(db)
    try:
        # Later migrations run too; this one is 50.
        assert upgraded.schema_state()["version"] == SCHEMA_VERSION >= 50
        (name,) = upgraded._conn.execute(
            "SELECT name FROM schema_migrations WHERE version=50"
        ).fetchone()
        assert name == "execution_log_egress_blocked"
        # Nothing is backfilled: the old Cell's refusals were never stored.
        [old] = upgraded.list_cells(frame)
        assert old["stdout"] == "kept\n"
        assert old["egress_blocked"] is None
        upgraded.log_cell(
            frame_id=frame,
            root_frame_id=frame,
            code="after()",
            result={"id": "new", "egress_refusals": REFUSALS},
        )
        assert _stored(upgraded, frame) == {"old": None, "new": 3}
    finally:
        upgraded.close()

    # Migration 50 runs again on a database that already has the column (a
    # test that rewinds an older version upgrades through it again).
    with sqlite3.connect(str(db)) as connection:
        connection.execute("DELETE FROM schema_migrations WHERE version>=50")
        connection.execute("PRAGMA user_version = 49")
    again = get_store(db)
    try:
        assert again.schema_state()["version"] == SCHEMA_VERSION
        assert _stored(again, frame) == {"old": None, "new": 3}
    finally:
        again.close()
