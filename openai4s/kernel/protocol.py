"""Shared size contract for the kernel JSON-lines protocol.

The worker is the producer and a remote transport is the receiver, but a
frame is valid only if both agree on the same byte ceiling.  Keeping the
number in either endpoint lets the other drift into rejecting frames the
producer explicitly admitted.
"""

from __future__ import annotations

import json
import re

# Captured stdout, stderr, and error text are independently bounded in
# characters before a response is serialized.  The wire writer uses
# ``ensure_ascii=False``: a control character's six-byte ``\u0000`` escape is
# therefore the worst expansion of one valid code point (non-BMP UTF-8 is four
# bytes).  Derive the ceiling from all three fields, then reserve two million
# bytes for the remaining bounded response metadata.
MAX_OUTPUT_CHARS = 1_000_000
JSON_WORST_BYTES_PER_CHAR = 6
MAX_RESPONSE_TEXT_FIELDS = 3
MAX_FRAME_BYTES = (
    JSON_WORST_BYTES_PER_CHAR * MAX_RESPONSE_TEXT_FIELDS * MAX_OUTPUT_CHARS + 2_000_000
)

#: What the answer to such a call says; the worker raises it in the Cell.
UNREADABLE_HOST_CALL = (
    "its arguments nest too deep for the host to read; pass a flatter value, "
    "or write it to a file and pass the path"
)

# The head of a host_call frame as the Python worker writes it: `type`, then
# `id`, then the rest (R4-DEEP-1). Read only when the frame is too deep for
# `json.loads`; the head is the part a decoder never has to descend into.
_HOST_CALL_HEAD = re.compile(
    r'\{\s*"type"\s*:\s*"host_call"\s*,\s*"id"\s*:\s*("(?:[^"\\]|\\.)*")'
)


def unreadable_host_call(line: str) -> str | None:
    """The id of a host_call frame ``json.loads`` refused as too deep, if any.

    The worker waits inside its host-call transaction for an answer with that
    id; without one the kernel serves no later Cell (R4-DEEP-1).
    """

    match = _HOST_CALL_HEAD.match(line[:4096])
    if match is None:
        return None
    try:
        call_id = json.loads(match.group(1))
    except ValueError:
        return None
    # The empty id too: a readable call with that id is answered with it
    # (`Kernel._service_host_call`), so an unreadable one is as well (K18).
    return call_id if isinstance(call_id, str) else None


__all__ = [
    "JSON_WORST_BYTES_PER_CHAR",
    "MAX_FRAME_BYTES",
    "MAX_OUTPUT_CHARS",
    "MAX_RESPONSE_TEXT_FIELDS",
    "UNREADABLE_HOST_CALL",
    "unreadable_host_call",
]
