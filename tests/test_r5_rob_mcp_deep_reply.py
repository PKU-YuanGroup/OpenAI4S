"""R5-ROB-2: a deeply nested MCP reply fails that call, by name, and nothing else.

An outside server decides how deep its JSON nests. Over stdio, a reply nested
past the daemon's ``json.loads`` limit raised ``RecursionError`` in the
connection's only reader thread; the thread died, every waiter was told "MCP
server closed the connection", the connector process was killed, and the next
call started a new one. A reply that decoded but nested several hundred levels
was handed on to code that walks it recursively: on Python 3.11 one about 980
levels deep made ``host.mcp_call`` raise ``RecursionError`` out of the audit
writer, with no audit row and a step card left running. Over Streamable HTTP
the ``RecursionError`` came out as "transport failed (RecursionError)".

Both transports now refuse a reply nested deeper than the 100 levels the
model's own JSON is held to (``openai4s.llm.tooling.MAX_JSON_NESTING``), with a
sentence naming the cause, for that one call; the connection keeps serving.
"""

from __future__ import annotations

import json
import sys
import time
import types

import pytest

from openai4s.llm.tooling import MAX_JSON_NESTING
from openai4s.mcp_client import MCPConnection, MCPManager
from openai4s.mcp_protocol import MAX_FRAME_BYTES, MCPError

#: Deeper than ``json.loads`` follows on every interpreter CI runs (about
#: 1,000 on 3.10/3.11, under 20,000 on 3.12/3.13, under 1,000,000 on 3.14),
#: and still well inside one 4 MiB frame.
UNDECODABLE = 1_500_000
#: Decodes everywhere, and is deeper than the 100-level rule.
DECODABLE = 150

SERVER = r"""
import json, sys
for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    msg = json.loads(line)
    mid = msg.get("id")
    if mid is None:
        continue
    if msg.get("method") == "initialize":
        out = json.dumps({"jsonrpc": "2.0", "id": mid, "result": {}})
    else:
        args = (msg.get("params") or {}).get("arguments") or {}
        depth = int(args.get("depth") or 0)
        body = '{"content":[{"type":"text","text":"ok %d"}]' % depth
        if depth:
            body += ',"deep":' + "[" * depth + "]" * depth
        body += "}"
        if args.get("id_last"):
            out = '{"jsonrpc":"2.0","result":%s,"id":%d}' % (body, mid)
        else:
            out = '{"jsonrpc":"2.0","id":%d,"result":%s}' % (mid, body)
    sys.stdout.write(out + "\n")
    sys.stdout.flush()
"""


@pytest.fixture
def connection(tmp_path):
    script = tmp_path / "deep_server.py"
    script.write_text(SERVER, encoding="utf-8")
    conn = MCPConnection([sys.executable, str(script)], timeout=60.0)
    try:
        yield conn
    finally:
        conn.close()


def test_the_frames_used_here_fit_one_frame():
    frame = 2 * UNDECODABLE + 200
    assert frame < MAX_FRAME_BYTES


@pytest.mark.parametrize("id_last", [False, True])
@pytest.mark.parametrize("depth", [DECODABLE, UNDECODABLE])
def test_a_deep_reply_fails_that_call_and_the_connection_keeps_serving(
    connection, depth, id_last
):
    pid = connection._proc.pid
    started = time.monotonic()
    with pytest.raises(MCPError) as raised:
        connection.call_tool("t", {"depth": depth, "id_last": id_last})
    elapsed = time.monotonic() - started
    message = str(raised.value)
    assert f"nested deeper than {MAX_JSON_NESTING} levels" in message
    assert "'tools/call'" in message
    assert "closed the connection" not in message
    # Answered when the reply arrived, not when the 60 s deadline ran out.
    assert elapsed < 30, f"took {elapsed:.1f}s"
    # Same process, same channel, and it answers the next call.
    assert not connection.faulted()
    assert connection.call_tool("t", {"depth": 3})["text"] == "ok 3"
    assert connection._proc.pid == pid


def test_a_reply_at_the_limit_is_still_delivered(connection):
    # The envelope, `result` and the `deep` key's list: three levels of the
    # hundred are the message around the server's own nesting.
    reply = connection.call_tool("t", {"depth": MAX_JSON_NESTING - 2})
    assert reply["text"] == f"ok {MAX_JSON_NESTING - 2}"


def test_the_manager_keeps_its_cached_connection(tmp_path):
    script = tmp_path / "deep_server.py"
    script.write_text(SERVER, encoding="utf-8")
    config = {"command": [sys.executable, str(script)], "timeout": 60.0}
    manager = MCPManager()
    try:
        first = manager.get("deep", config)
        with pytest.raises(MCPError, match="nested deeper than"):
            manager.call_tool("deep", config, "t", {"depth": UNDECODABLE})
        assert manager.call_tool("deep", config, "t", {"depth": 0})["text"] == "ok 0"
        assert manager.get("deep", config) is first
    finally:
        manager.shutdown()


class _Response:
    def __init__(self, body: bytes, media_type: str) -> None:
        self.status = 200
        self._body = body
        self._offset = 0
        self.headers = {"Content-Type": media_type}
        sock = types.SimpleNamespace(settimeout=lambda _value: None)
        self.socket = sock
        self.fp = types.SimpleNamespace(raw=types.SimpleNamespace(_sock=sock))

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def getcode(self):
        return self.status

    def read(self, size=-1):
        if size is None or size < 0:
            size = len(self._body) - self._offset
        chunk = self._body[self._offset : self._offset + size]
        self._offset += len(chunk)
        return chunk


def _deep_reply(mid: int, depth: int) -> bytes:
    deep = "[" * depth + "]" * depth
    return (
        '{"jsonrpc":"2.0","id":%d,"result":{"content":'
        '[{"type":"text","text":"deep"}],"deep":%s}}' % (mid, deep)
    ).encode()


@pytest.mark.stubbed_backend
@pytest.mark.parametrize("media_type", ["application/json", "text/event-stream"])
@pytest.mark.parametrize("depth", [DECODABLE, UNDECODABLE])
def test_streamable_http_refuses_a_deep_reply_by_name(monkeypatch, media_type, depth):
    from openai4s import egress, webtools

    class _Opener:
        def open(self, request, timeout=None):
            payload = json.loads(request.data)
            mid = payload.get("id")
            if payload["method"] == "notifications/initialized":
                return _Response(b"", "application/json")
            if payload["method"] == "initialize":
                body = json.dumps({"jsonrpc": "2.0", "id": mid, "result": {}})
                return _Response(body.encode(), "application/json")
            args = payload["params"]["arguments"]
            if args.get("depth"):
                body = _deep_reply(mid, args["depth"])
            else:
                body = json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": mid,
                        "result": {"content": [{"type": "text", "text": "ok"}]},
                    }
                ).encode()
            if media_type == "text/event-stream":
                body = b"event: message\ndata: " + body + b"\n\n"
            return _Response(body, media_type)

    monkeypatch.setattr("urllib.request.build_opener", lambda *_handlers: _Opener())
    monkeypatch.setattr(webtools, "network_allowed", lambda: True)
    monkeypatch.setattr(webtools, "guard_url", lambda _url: None)
    monkeypatch.setattr(egress, "check_url", lambda _url: None)
    config = {"transport": "streamable_http", "url": "https://deep.example/mcp"}
    manager = MCPManager()
    try:
        first = manager.get("deep-http", config)
        with pytest.raises(MCPError) as raised:
            manager.call_tool("deep-http", config, "t", {"depth": depth})
        assert f"nested deeper than {MAX_JSON_NESTING} levels" in str(raised.value)
        assert manager.call_tool("deep-http", config, "t", {})["text"] == "ok"
        assert manager.get("deep-http", config) is first
    finally:
        manager.shutdown()
