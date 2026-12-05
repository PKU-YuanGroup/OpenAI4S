"""H-82: blocked with several workable routes means a question card.

A turn that hit a constraint (a library a requested export needs was
missing) ended with a prose question -- "may I install it?" -- so the
session read as finished and the user had to start another message. The
``ask_user`` description said only "when a design choice would change the
conclusion", and no prompt the model reads said when to use it.
"""

from __future__ import annotations

from openai4s.prompts import ASK_USER_WHEN_BLOCKED
from openai4s.server.gateway import _gateway_prompt_extra
from openai4s.tools.ask_user import AskUserTool


def test_the_tool_description_names_the_blocked_case():
    text = AskUserTool.description
    # The original use stays.
    assert "design choice would change the conclusion" in text
    # The new one: blocked by a constraint, several routes, no prose question.
    assert "blocked" in text
    assert "missing library" in text
    assert "prose question" in text


def test_the_web_prompt_says_when_to_ask():
    prompt = _gateway_prompt_extra()
    assert ASK_USER_WHEN_BLOCKED in prompt
    assert "[[ask-user]]" not in prompt
    # The routes go on the card as options, and a prose question that ends
    # the turn is named as the thing not to do.
    assert "`ask_user`" in ASK_USER_WHEN_BLOCKED
    assert "options" in ASK_USER_WHEN_BLOCKED
    assert "Do not end the turn with a prose question" in ASK_USER_WHEN_BLOCKED
    # One workable route needs no question.
    assert "only one route" in ASK_USER_WHEN_BLOCKED
