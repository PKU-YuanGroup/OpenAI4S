"""Connections that arrive together wait to be accepted; none is turned away.

A browser opens up to six connections for one page, and the servers of the
standard library let five wait. Two windows opened at the same moment were
enough to fill that queue. macOS resets the connections that do not fit, so a
page came up without its script or its stylesheet. Linux drops their handshake
and the client tries again a second later, so there the page was slow.

Nobody accepts here while the connections arrive. That is a burst at its worst,
and it needs no timing: the kernel takes a connection at once, or not at all.
"""

from __future__ import annotations

import contextlib
import json
import socket
import threading
from collections.abc import Iterator, Sequence
from http.server import HTTPServer

import pytest

from openai4s.config import Config
from openai4s.orchestration.bootstrap import BootstrapAuthority, load_or_mint_secret
from openai4s.orchestration.worker_gateway import WorkerGateway
from openai4s.server.gateway import build_app_server
from openai4s.share.relay import RelayConfig, RelayServer

#: Eight windows of six connections.
TOGETHER = 48


@contextlib.contextmanager
def _arrived(
    address: tuple[str, int], requests: Sequence[bytes]
) -> Iterator[list[socket.socket]]:
    """One connection for each request, opened and sent while nobody accepts."""
    waiting: list[socket.socket] = []
    try:
        for number, request in enumerate(requests, 1):
            try:
                # A full queue is a reset on macOS and silence on Linux, where
                # the time limit ends the wait.
                waiting.append(socket.create_connection(address, timeout=10))
                waiting[-1].sendall(request)
            except OSError as error:
                pytest.fail(
                    f"connection {number} of {len(requests)} was turned away: {error!r}"
                )
        yield waiting
    finally:
        for connection in waiting:
            connection.close()


def _first_lines(waiting: list[socket.socket]) -> list[bytes]:
    lines = []
    for connection in waiting:
        connection.settimeout(60)
        with connection.makefile("rb") as answer:
            lines.append(answer.readline())
    return lines


def _status_lines(server: HTTPServer, path: str) -> list[bytes]:
    """The answers to `TOGETHER` requests that came before ``server`` accepted."""
    request = f"GET {path} HTTP/1.0\r\n\r\n".encode()
    try:
        with _arrived(server.server_address[:2], [request] * TOGETHER) as waiting:
            threading.Thread(
                target=server.serve_forever, args=(0.01,), daemon=True
            ).start()
            try:
                return _first_lines(waiting)
            finally:
                server.shutdown()
    finally:
        server.server_close()


def test_windows_opened_at_the_same_moment_are_all_answered(tmp_path):
    server = build_app_server(Config(data_dir=tmp_path, host="127.0.0.1", port=0))
    assert _status_lines(server, "/health") == [b"HTTP/1.1 200 OK\r\n"] * TOGETHER


def test_visitors_of_a_share_who_come_at_the_same_moment_are_all_answered():
    server = RelayServer(("127.0.0.1", 0), RelayConfig(base_domain="localtest.me"))
    # The relay has no share here, and says so to each of them.
    assert _status_lines(server, "/") == [b"HTTP/1.1 404 Not Found\r\n"] * TOGETHER


def test_the_workers_of_one_job_that_dial_in_together_are_all_admitted(
    tmp_path, monkeypatch
):
    """A worker dials once, and exits when it is turned away."""
    authority = BootstrapAuthority(load_or_mint_secret(tmp_path))
    node = WorkerGateway(authority, bind=("127.0.0.1", 0))
    accepting, serve = threading.Event(), node._serve

    def _serve_later() -> None:
        accepting.wait()
        serve()

    monkeypatch.setattr(node, "_serve", _serve_later)
    credentials = [
        authority.issue(allocation_id="job", epoch=0, rank=rank).to_json()
        for rank in range(TOGETHER)
    ]
    node.start()
    try:
        with _arrived(node.address, [f"{c}\n".encode() for c in credentials]) as all_:
            accepting.set()
            answers = [json.loads(line) for line in _first_lines(all_)]
    finally:
        accepting.set()
        node.stop()
    assert [answer["ok"] for answer in answers] == [True] * TOGETHER
