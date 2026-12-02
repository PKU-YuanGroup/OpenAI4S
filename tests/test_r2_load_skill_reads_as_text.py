"""R2-10: a Cell can slice what ``host.load_skill`` returned.

In the sixteen-task real-model run the model loaded a Skill from a Cell the
same way in two turns running::

    skill = host.load_skill("figure-style")
    print(skill[:3000])

``host.load_skill`` returns a dict (``name``, ``description``, ``content``
...), a dict has no slice, and each time a Cell and a model call went to
``KeyError: slice(None, 3000, None)``. What the model asked for is plain: the
first 3,000 characters of the guidance. A slice of the result is now that
slice of its ``content``; every key reads as before, and the result is still
a dict wherever a dict is expected.
"""

from __future__ import annotations

import json

import pytest

from openai4s.config import Config
from openai4s.host_dispatch import build_dispatcher
from openai4s.kernel import Kernel
from openai4s.sdk.host import _SkillGuidance


def test_a_slice_is_that_slice_of_the_guidance_text():
    loaded = _SkillGuidance(
        {"name": "figure-style", "description": "d", "content": "0123456789"}
    )

    assert loaded[:4] == "0123"
    assert loaded[-3:] == "789"
    assert loaded[2:8:2] == "246"
    assert loaded[:3000] == "0123456789"


def test_it_is_still_the_dict_it_was():
    plain = {"name": "figure-style", "content": "text", "helpers": ["a(x)"]}
    loaded = _SkillGuidance(plain)

    assert isinstance(loaded, dict) and loaded == plain
    assert loaded["content"] == "text" and loaded.get("import") is None
    assert list(loaded) == ["name", "content", "helpers"]
    assert json.loads(json.dumps(loaded)) == plain
    with pytest.raises(KeyError):
        loaded["no-such-key"]


def test_a_result_without_text_slices_to_nothing_not_to_an_error():
    assert _SkillGuidance({"name": "x"})[:10] == ""
    assert _SkillGuidance({"name": "x", "content": None})[:10] == ""


@pytest.fixture
def kernel(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI4S_DATA_DIR", str(tmp_path))
    cfg = Config(data_dir=tmp_path)
    cfg.ensure_dirs()
    running = Kernel(dispatcher=build_dispatcher(cfg=cfg), mode="repl")
    try:
        yield running
    finally:
        running.shutdown()


def test_the_cell_the_model_wrote_prints_the_guidance(kernel):
    result = kernel.execute(
        'skill = host.load_skill("example_stats")\n'
        "print(skill[:3000])\n"
        'print("NAME", skill["name"], isinstance(skill, dict))\n'
    )

    assert not result.get("error"), result.get("error")
    out = result.get("stdout") or ""
    assert "from example_stats.kernel import" in out
    assert "NAME example_stats True" in out
