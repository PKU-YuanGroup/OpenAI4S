"""Property tests for the paths a Cell names to the Host, one per fixed bug
class.

Each property states a rule a past fix established and searches it over
generated inputs; the fixes it generalises are named in its docstring.

| bug class | property | fixes |
|-----------|----------|-------|
| a path a Cell names is read, or asked about, outside the directory it is confined to | `test_a_named_path_is_served_only_from_inside_its_scope_and_refused_alike_outside` | 677f3f042, 70c96c8f3, 54f330571 |
"""

from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path
from types import SimpleNamespace

from hypothesis import example, given
from hypothesis import strategies as st

from openai4s.host.data import HostDataService
from openai4s.host.files import WorkspaceFileService
from openai4s.skills_loader.versions import SkillVersionService

_SEGMENTS = st.sampled_from(
    [
        "..",
        ".",
        "img",
        "plot.png",
        "elsewhere",
        "away.png",
        "link.png",
        "linkdir",
        "skill-a",
        "skill-b",
        "sub",
        "linked",
        "skill-o",
        "ws",
        "scope",
    ]
)


def _layout(base):
    """A confined directory (a workspace, a Skill scope) beside one outside it.

    Every file inside says INSIDE, every file outside says OUTSIDE; the links
    inside the confined directories lead outside.
    """
    outside = base / "elsewhere"
    (outside / "skill-o").mkdir(parents=True)
    (outside / "away.png").write_bytes(b"OUTSIDE")
    (outside / "skill-o" / "SKILL.md").write_bytes(b"OUTSIDE")
    workspace = base / "ws"
    (workspace / "img").mkdir(parents=True)
    (workspace / "img" / "plot.png").write_bytes(b"INSIDE")
    (workspace / "link.png").symlink_to(outside / "away.png")
    (workspace / "linkdir").symlink_to(outside)
    scope = base / "scope"
    (scope / "skill-a" / "sub").mkdir(parents=True)
    (scope / "skill-a" / "SKILL.md").write_bytes(b"INSIDE")
    (scope / "skill-a" / "sub" / "tool.py").write_bytes(b"INSIDE")
    (scope / "skill-b").mkdir()
    (scope / "skill-b" / "SKILL.md").symlink_to(outside / "skill-o" / "SKILL.md")
    (scope / "linked").symlink_to(outside / "skill-o")
    return outside, workspace, scope


def _outcome(call):
    """``("served", value)``, or ``("refused", type, message)``."""
    try:
        return ("served", call())
    except (ValueError, OSError) as error:
        return ("refused", type(error).__name__, str(error))


def _view_image(workspace, named):
    files = WorkspaceFileService(
        data_dir=workspace.parent / "data",
        frame_id=lambda: None,
        workspace=lambda: workspace,
    )
    service = HostDataService(
        store=None,
        config=SimpleNamespace(llm=None),
        frame_id=None,
        resolve_path=files.resolve,
    )
    return service.view_image({"path": named})


@given(
    entry=st.sampled_from(["view_image", "skill_package"]),
    absolute=st.booleans(),
    segments=st.lists(_SEGMENTS, min_size=1, max_size=5),
)
@example(entry="view_image", absolute=False, segments=["..", "elsewhere", "away.png"])
@example(entry="view_image", absolute=False, segments=["link.png"])
@example(entry="skill_package", absolute=False, segments=["..", "elsewhere", "skill-o"])
def test_a_named_path_is_served_only_from_inside_its_scope_and_refused_alike_outside(
    entry, absolute, segments
):
    """A path a Cell names -- an image to view, a Skill directory to read --
    is served only when it resolves inside the directory it is confined to
    (the workspace, the Skill's scope), and then nothing read through it comes
    from outside; a path that resolves outside, by ``..``, an absolute name or
    a link, is refused, and refused the same way whether or not anything
    exists there.

    Generalises: 677f3f042, 70c96c8f3, 54f330571.
    """
    with tempfile.TemporaryDirectory() as scratch:
        base = Path(os.path.realpath(scratch))
        outside, workspace, scope = _layout(base)
        named = os.path.join(*segments)
        if absolute:
            named = os.path.join(str(base), named)
        if entry == "view_image":
            confined = str(workspace)

            def call():
                return _view_image(workspace, named)

        else:
            confined = str(scope)

            def call():
                return SkillVersionService.read_package(scope / named, within=scope)

        where = os.path.realpath(os.path.join(confined, named))
        # The workspace itself is a place in it; a Skill scope's root is no Skill.
        inside = where.startswith(confined + os.sep) or (
            entry == "view_image" and where == confined
        )
        outcome = _outcome(call)
        if not inside:
            shutil.rmtree(outside)
            unseen = _outcome(call)
            assert outcome[0] == "refused", (named, outcome)
            assert unseen == outcome, (named, outcome, unseen)
            return
        if entry == "view_image" and Path(where).is_file():
            assert outcome[0] == "served", (named, outcome)
        if outcome[0] == "refused":
            return
        if entry == "view_image":
            served = Path(outcome[1]["path"])
            assert str(served.resolve()).startswith(confined), served
            if served.is_file():
                assert served.read_bytes() == b"INSIDE"
        else:
            contents = outcome[1].values()
            assert all(b"OUTSIDE" not in bytes(content) for content in contents)
