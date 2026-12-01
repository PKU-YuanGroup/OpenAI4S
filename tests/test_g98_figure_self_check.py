"""G-98: the figure-style rules and its layout check are a default step.

Whether a delivered figure got the figure-style rules depended on whether the
model happened to think of them: one task loaded the skill and its figures
were clean; another did not, and delivered fitted-curve panels whose
annotation boxes covered data and whose legend covered the confidence-band
text. The shared prompt now asks for the skill and its render-then-verify
check on every delivered figure, capped at two re-renders.

``host.view_image`` shows an image to the user; it does not return pixels to
the model, so the prompt says so instead of promising a visual self-check.
The bundled figure skills call it as ``host.view_image("figure.png",
crop=box)``, which raised TypeError.
"""

from __future__ import annotations

from openai4s.agent.loop import SYSTEM_PROMPT
from openai4s.sdk.host import _Host, decode_args
from openai4s.server.gateway import _GATEWAY_PROMPT_EXTRA


def test_the_shared_prompt_makes_the_figure_check_a_default_step():
    web = SYSTEM_PROMPT + _GATEWAY_PROMPT_EXTRA
    for prompt in (SYSTEM_PROMPT, web):
        assert "For a figure you deliver, load the `figure-style` skill" in prompt
        assert "`layout_issues(fig, name)`" in prompt
        assert "re-rendering at most twice per figure" in prompt
        assert "record what remains in `limitations`" in prompt
    assert web.count("For a figure you deliver") == 1


def test_view_image_is_listed_without_promising_the_model_sees_it():
    assert "host.view_image(path)" in SYSTEM_PROMPT
    assert "its pixels are not returned to you" in SYSTEM_PROMPT
    assert "`host.view_image(path)`" in _GATEWAY_PROMPT_EXTRA
    assert "not returned to you" in _GATEWAY_PROMPT_EXTRA


def test_the_skill_call_shape_reaches_the_host_as_a_path():
    calls: list[tuple[str, list]] = []

    def host_call(method, args):
        calls.append((method, decode_args(args)))
        return {"status": "ok", "rendered": True}

    host = _Host(host_call)
    host.view_image("figure.png", crop=(0, 0, 640, 480))
    host.view_image("plots/panel_a.png")
    host.view_image("0123456789abcdef")

    assert calls[0] == ("view_image", [{"path": "figure.png"}])
    assert calls[1] == ("view_image", [{"path": "plots/panel_a.png"}])
    assert calls[2] == ("view_image", [{"version_id": "0123456789abcdef"}])
