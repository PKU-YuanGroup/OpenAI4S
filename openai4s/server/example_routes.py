"""G-29: the example sessions from other fields (`example_disciplines`).

``GET /example/disciplines`` lists the examples, the field and data each one
suits, and the session each became once seeded. ``POST`` with
``{"confirm": true}`` (plus ``lang`` and an optional ``order`` of keys) seeds
the missing ones on a background thread: real cells in new sessions of the
Example project, no model call, no network.
"""

from __future__ import annotations

from typing import Any

from openai4s.server import contract, example_disciplines
from openai4s.server.errors import GatewayError

_GET = contract.RouteSpec(
    "example.disciplines.get", "GET", r"/example/disciplines", mutates=False
)
_POST = contract.RouteSpec(
    "example.disciplines.seed", "POST", r"/example/disciplines", mutates=True
)
ROUTES = contract.validate_routes((_GET, _POST))


def handle(self: Any, method: str, sub: str, *, runner: Any, cfg: Any) -> bool:
    """Answer an example route, or report that this group does not own it."""

    path = sub.split("?")[0]
    if _POST.match(method, path):
        body = self._body() or {}
        if body.get("confirm") is not True:
            # Like `POST /example/session`: a generic driver sending a POST is
            # not evidence that someone wants new sessions and kernels started.
            raise GatewayError(
                400,
                "the examples run code in new sessions; "
                'POST {"confirm": true} to run them',
                "confirmation_required",
            )
        order = body.get("order")
        example_disciplines.start(
            runner,
            language=str(body.get("lang") or "en"),
            model=str(getattr(getattr(cfg, "llm", None), "model", "") or ""),
            order=[str(key) for key in order] if isinstance(order, list) else [],
        )
    elif not _GET.match(method, path):
        return False
    self._json(example_disciplines.status(runner))
    return True


__all__ = ["ROUTES", "handle"]
