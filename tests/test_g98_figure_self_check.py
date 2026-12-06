"""G-98: the figure-style rules and its layout check are a default step.

Whether a delivered figure got the figure-style rules depended on whether the
model happened to think of them: one task loaded the skill and its figures
were clean; another did not, and delivered fitted-curve panels whose
annotation boxes covered data and whose legend covered the confidence-band
text. The shared prompt asked for the skill and its render-then-verify
check on every delivered figure, capped at two re-renders. Its defaults are
now applied as pyplot loads and the check runs after every Cell (G-99), so
the prompt says so instead of asking for the skill.

``host.view_image`` shows an image to the user and, for a model that accepts
images, attaches it to the cell's result; the prompt says which, so it is true
for a text-only model too. The bundled figure skills call it as
``host.view_image("figure.png", crop=box)``, which raised TypeError.
"""

from __future__ import annotations

from openai4s.agent.loop import SYSTEM_PROMPT
from openai4s.sdk.host import _Host, decode_args
from openai4s.server.gateway import _GATEWAY_PROMPT_EXTRA


def test_the_shared_prompt_makes_the_figure_check_a_default_step():
    """The figure-style defaults are applied as pyplot loads, and every figure a
    Cell leaves open is checked after it (G-99), so the rule no longer spends a
    `load_skill` call (and 18 KB of checklist in every later prompt) on them."""

    web = SYSTEM_PROMPT + _GATEWAY_PROMPT_EXTRA
    for prompt in (SYSTEM_PROMPT, web):
        assert "starts with the `figure-style` skill's defaults already" in prompt
        assert "rcParams you set afterwards win" in prompt
        assert "do not load the skill just for them" in prompt
        assert "save it and leave it open at the end of the cell" in prompt
        assert "re-rendering at most twice per figure" in prompt
        assert "record what remains in `limitations`" in prompt
        assert "load the `figure-style` skill before drawing" not in prompt
    assert web.count("For a figure you deliver") == 1
    assert "rely on the figure check after the cell instead" in web


def test_view_image_is_listed_true_for_both_kinds_of_model():
    # Later in G-98 the pixels do reach a model that accepts images (see
    # test_g98_view_image_reaches_model.py), so the sentence says when.
    assert "host.view_image(path, crop=None)" in SYSTEM_PROMPT
    assert 'result["model_sees"] False' in SYSTEM_PROMPT
    assert "its pixels are not returned to you" in SYSTEM_PROMPT
    assert "`host.view_image(path, crop=None)`" in _GATEWAY_PROMPT_EXTRA
    assert "When this session's model accepts images" in _GATEWAY_PROMPT_EXTRA
    assert "False (a text-only model" in _GATEWAY_PROMPT_EXTRA
    assert "its pixels are not returned to you" in _GATEWAY_PROMPT_EXTRA


def test_the_skill_call_shape_reaches_the_host_as_a_path():
    calls: list[tuple[str, list]] = []

    def host_call(method, args):
        calls.append((method, decode_args(args)))
        return {"status": "ok", "rendered": True}

    host = _Host(host_call)
    host.view_image("figure.png", crop=(0, 0, 640, 480))
    host.view_image("plots/panel_a.png")
    host.view_image("0123456789abcdef")

    assert calls[0] == (
        "view_image",
        [{"path": "figure.png", "crop": [0, 0, 640, 480]}],
    )
    assert calls[1] == ("view_image", [{"path": "plots/panel_a.png"}])
    assert calls[2] == ("view_image", [{"version_id": "0123456789abcdef"}])
