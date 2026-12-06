"""Shared MCP protocol limits and typed transport failures.

Both the stdio and Streamable HTTP transports speak JSON-RPC and expose the
same failure categories to their callers.  Keeping those small definitions in
one focused module avoids making either transport depend on the other's
private implementation details.
"""

from __future__ import annotations

import itertools
import json
from collections.abc import Mapping
from typing import Any

#: Largest single JSON-RPC frame or HTTP response body accepted by an MCP
#: transport.  The bound is expressed in bytes because bytes are what arrive
#: from both a subprocess pipe and an HTTP socket.
MAX_FRAME_BYTES = 4 * 1024 * 1024

#: Persist this token instead of a machine-bound interpreter path. It is
#: expanded only when an in-tree connector is spawned on the current server.
OPENAI4S_PYTHON = "@openai4s/python"


def openai4s_python_module(module: str) -> list[str]:
    """Return a machine-independent argv prefix for an in-tree Python module."""

    return [OPENAI4S_PYTHON, "-m", module]


class MCPError(RuntimeError):
    """Base failure reported by an MCP transport or protocol operation."""


class MCPTimeout(MCPError):
    """A request outlived its absolute deadline."""


class MCPOversizedResponse(MCPError):
    """The connector answered, but its response exceeded the accepted bound."""

    error_code = "response_too_large"


#: What a reflected secret is replaced with, wherever it cannot spell the
#: secret again.
_MARKER = "[REDACTED]"


def _spare_character(secret: str) -> str:
    """A character the secret does not hold."""

    for code in itertools.chain(b"*#~", range(0x2588, 0xD800)):
        if chr(code) not in secret:
            return chr(code)
    raise ValueError("no character is left that the secret does not hold")


def _scrub(text: str, secret: str) -> str:
    """``text`` with every ``secret`` replaced, and the secret nowhere in it.

    ``[REDACTED]`` beside the text around it can spell the secret again:
    ``D]ZZ`` with the secret ``D]Z`` became ``[REDACTED]Z``. Then a run of a
    character the secret does not hold stands in: ``str.replace`` leaves no
    occurrence between the ones it replaced, and no occurrence can take a
    letter of the filler, so none is left anywhere.
    """

    out = text.replace(secret, _MARKER)
    if secret in out:
        out = text.replace(secret, _spare_character(secret) * 3)
    return out


def redact_reflected_secret(value: Any, secret: str) -> Any:
    """Recursively scrub one reflected secret without dropping collisions.

    A secret used as a JSON property name can redact to a name that the
    upstream already returned. Ordinary dict assignment would silently replace
    one of those fields. Stable ``#N`` suffixes preserve every value without
    deriving a public key name from the credential.

    The secret is in no string, no key and the JSON text of no number of the
    answer, and a second pass changes nothing: a number whose JSON text holds
    the secret is scrubbed as that text, and a suffix that would spell the
    secret is skipped.
    """

    if not secret:
        return value
    if isinstance(value, str):
        return _scrub(value, secret)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            shown = json.dumps(value)
        except ValueError:
            # Too many digits to write: no JSON text carries it either.
            return value
        return _scrub(shown, secret) if secret in shown else value
    if isinstance(value, (list, tuple)):
        return [redact_reflected_secret(item, secret) for item in value]
    if isinstance(value, Mapping):
        safe: dict[str, Any] = {}
        mark = "#" if "#" not in secret else _spare_character(secret)
        for key, item in value.items():
            # Credential validation rejects control characters and excessive
            # length, but intentionally does not assume a provider-specific
            # minimum. A short key can still be real, so it must be removed
            # when embedded in an untrusted JSON property name too. Product
            # adapters rebuild their small trusted protocol skeleton after
            # this transformation.
            text = _scrub(str(key), secret)
            candidate = text
            suffix = 2
            while candidate in safe or secret in candidate:
                candidate = f"{text}{mark}{suffix}"
                suffix += 1
            safe[candidate] = redact_reflected_secret(item, secret)
        return safe
    return value


__all__ = [
    "MAX_FRAME_BYTES",
    "MCPError",
    "MCPOversizedResponse",
    "MCPTimeout",
    "OPENAI4S_PYTHON",
    "openai4s_python_module",
    "redact_reflected_secret",
]
