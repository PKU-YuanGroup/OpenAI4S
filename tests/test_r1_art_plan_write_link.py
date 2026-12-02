"""R1-ART-13: saving a plan never writes through a link a Cell left.

`PlanService.write_artifact` saved the plan JSON with `path.write_text(...)`
at `<workspace>/plan_<slug>_<hash>.json` -- a name a Cell can compute, and a
workspace a Cell owns. The daemon runs outside the kernel sandbox, so a
symlink planted at that name made the next plan save (a draft, or a
revision reusing the name) overwrite the file it pointed at, anywhere the
daemon's user can write. The plan is now written to a new file inside the
workspace folder opened without following links and renamed over the name,
which replaces a link instead of following it.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from openai4s.server.plans import PlanService, plan_filename
from openai4s.store import Store

_REPLY = (
    "Approach.\n```json\n"
    + json.dumps(
        {
            "title": "Dose response",
            "rationale": "Fit a curve.",
            "confidence": "high",
            "steps": [{"id": "s1", "title": "Fit", "deliverables": ["fit.csv"]}],
        }
    )
    + "\n```"
)


def _setup(tmp_path: Path):
    store = Store(tmp_path / "plans.db")
    service = PlanService(
        store=store,
        emitter_for=lambda _frame: (lambda _event: None),
        run_message=lambda *a, **k: {"status": "completed"},
    )
    frame = store.new_frame(project_id="default", status="ready")
    workspace = tmp_path / "ws"
    workspace.mkdir()
    session = SimpleNamespace(
        root_frame_id=frame,
        project_id="default",
        workspace=workspace,
        messages=[{"role": "user", "content": "Plan a dose-response fit."}],
    )
    return store, service, session


@pytest.mark.parametrize("revise", [False, True], ids=["draft", "revision"])
def test_a_link_at_the_plan_name_is_replaced_not_written_through(tmp_path, revise):
    store, service, session = _setup(tmp_path)
    outside = tmp_path / "outside" / "precious.txt"
    outside.parent.mkdir()
    outside.write_text("keep me", encoding="utf-8")
    name = plan_filename("Dose response", session.root_frame_id)
    if revise:
        assert service.finalize(session, _REPLY, "Approach", lambda _e: None)
        assert (session.workspace / name).is_file()
        (session.workspace / name).unlink()
    (session.workspace / name).symlink_to(outside)

    row = service.finalize(session, _REPLY, "Approach", lambda _e: None)

    assert row is not None and row["artifact_id"]
    assert outside.read_text(encoding="utf-8") == "keep me"
    saved = session.workspace / name
    assert saved.is_file() and not saved.is_symlink()
    assert json.loads(saved.read_text(encoding="utf-8"))["title"] == "Dose response"
    # No temporary file is left beside it.
    assert sorted(p.name for p in session.workspace.iterdir()) == [name]
