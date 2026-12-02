"""R1-MEM-29: re-importing a session package does not bring back a forgotten memory.

A session package carries its project's memories in effect at export, and
an import adds each of them, ``confirmed``, to the new project it creates.
A person exports a session, then has the agent forget "Uses Seurat for
single-cell clustering." (``forgotten``), then imports the package again:
the memory was in effect again -- in the imported project, labelled as the
person's own. A packaged memory that matches a memory forgotten on this
installation is now not imported; the others still are.
"""

from __future__ import annotations

import pytest

from openai4s.host import memory as memory_service
from openai4s.server.session_domain import SessionDomainService
from openai4s.store import Store

FACT = "Uses Seurat for single-cell clustering."
OTHER = "Reads are paired-end 2x150."


@pytest.fixture
def lab(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    store = Store(tmp_path / "openai4s.db")
    store.create_project(name="Lab", project_id="lab")
    root = store.new_frame(project_id="lab", kind="turn", status="ready")
    domain = SessionDomainService(
        store, data_dir=tmp_path, workspace=lambda _root, _branch: workspace
    )
    yield store, root, domain
    store.close()


def _imported(store, domain, data):
    project = domain.session_import(data)["project_id"]
    return sorted(
        (row["status"], row["content"]) for row in store.memories.candidates([project])
    )


def test_a_memory_forgotten_after_the_export_is_not_imported(lab):
    store, root, domain = lab
    fact = store.add_memory(project_id="lab", content=FACT)
    store.add_memory(project_id="lab", content=OTHER)
    exported = domain.session_export(root)["data"]
    assert memory_service.forget(store, root, {"memory_id": fact["memory_id"]})["ok"]

    assert _imported(store, domain, exported) == [("confirmed", OTHER)]
    # The forgotten row itself is untouched.
    (row,) = [r for r in store.memories.candidates(["lab"]) if r["content"] == FACT]
    assert row["status"] == "forgotten"


def test_a_memory_forgotten_in_the_global_tier_is_not_imported(lab):
    store, root, domain = lab
    store.add_memory(project_id="lab", content=FACT)
    exported = domain.session_export(root)["data"]
    about = store.add_memory(project_id="global", content=FACT + " ")
    store.memories.forget(about["memory_id"], "global")

    assert _imported(store, domain, exported) == []


def test_without_a_forget_every_memory_is_imported(lab):
    store, root, domain = lab
    store.add_memory(project_id="lab", content=FACT)
    store.add_memory(project_id="lab", content=OTHER)
    exported = domain.session_export(root)["data"]

    assert _imported(store, domain, exported) == [
        ("confirmed", OTHER),
        ("confirmed", FACT),
    ]
