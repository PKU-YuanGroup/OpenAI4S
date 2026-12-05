"""A request whose response never started is asked again, once.

A real-model run lost a whole turn because the provider sent no response
header within the 120-second read timeout, and a timeout was never replayed:
the provider may already have the request, and a resend can be billed twice.
Now exactly one more request goes out, and only when no byte of a response
arrived before the timeout. A status line or a body that stalls after its
first byte, a reset and every other failure keep their single attempt; the
retry policy (``OPENAI4S_LLM_MAX_RETRIES`` and its budget) still decides
whether the one replay happens; and the abandoned send is counted, as a call
of its own, only once the replay's request was written.

The deterministic cases run over socketpairs whose server side is written, or
left silent, before the call, so no server thread has to answer in time. The
end-to-end cases run against a real local HTTP server, and over TLS with a
certificate from a throwaway CA the openssl CLI mints, since every real
provider is reached over HTTPS through a connection class of its own.
"""

from __future__ import annotations

import contextlib
import http.client
import json
import os
import shutil
import socket
import ssl
import subprocess
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from openai4s import tls_trust
from openai4s.http_deadline import (
    HTTPExchangeDeadline,
    ResponseHeaderTimeout,
    _DeadlineHTTPConnection,
)
from openai4s.llm import transport
from openai4s.llm.models import (
    ResponseHeaderTimeoutError,
    StreamTimeoutError,
    TransportError,
    llm_error_kind,
    llm_failure_code,
)

pytestmark = pytest.mark.stubbed_backend

URL = "http://model.invalid/v1/chat/completions"
#: Long enough that only the client's own read timeout ends a silent wait.
_HOLD_S = 10
_BACK_WITHIN_S = 5

_JSON_BODY = b'{"choices": [{"message": {"content": "fresh"}}]}'
_JSON_REPLY = (
    b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
    b"Content-Length: " + str(len(_JSON_BODY)).encode() + b"\r\n\r\n" + _JSON_BODY
)
_SSE_REPLY = (
    b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n\r\n"
    b'data: {"delta": "fresh"}\n\ndata: [DONE]\n\n'
)


def _roomy(pair: tuple[socket.socket, socket.socket]) -> tuple[socket.socket, ...]:
    """Ask for buffers an Agent's whole request fits in, where the OS allows.

    The client's write is bounded by the same short read timeout the tests
    time: it must never wait on the drain thread below being scheduled.
    """
    for sock in pair:
        for option in (socket.SO_SNDBUF, socket.SO_RCVBUF):
            try:
                sock.setsockopt(socket.SOL_SOCKET, option, 1 << 21)
            except OSError:
                pass
    return pair


def _drain(server: socket.socket) -> None:
    """Read and drop what the client writes, so no request waits on a full
    socket buffer (an Agent's request is far larger than one)."""
    try:
        while server.recv(65536):
            pass
    except OSError:
        pass


class _Peers:
    """Pre-made connections, one per request, whose server side is scripted.

    ``script`` holds the bytes each server side has written before the call
    (``b""`` for one that stays silent). ``used`` counts the connections the
    client opened, which is the number of requests it wrote.
    """

    def __init__(self, *script: bytes) -> None:
        self.pairs = [_roomy(socket.socketpair()) for _ in script]
        self.drains = []
        for (_client, server), written in zip(self.pairs, script):
            if written:
                server.sendall(written)
            drain = threading.Thread(target=_drain, args=(server,), daemon=True)
            drain.start()
            self.drains.append(drain)
        self.used = 0

    def urlopen(self, request, *, timeout, exchange):
        del timeout
        peers = self

        class _Connection(_DeadlineHTTPConnection):
            def connect(self) -> None:
                client, _server = peers.pairs[peers.used]
                peers.used += 1
                self.sock = client
                self._absolute_deadline._register_socket(client)
                client.settimeout(self._absolute_deadline.io_timeout())

        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}), exchange.http_handler(_Connection)
        )
        return exchange.open(opener, request)

    def close(self) -> None:
        # The client's close is the end of input each drain is reading for.
        for client, _server in self.pairs:
            client.close()
        for drain in self.drains:
            drain.join(timeout=2)
        for _client, server in self.pairs:
            server.close()


@contextlib.contextmanager
def peers(monkeypatch, *script: bytes):
    scripted = _Peers(*script)
    monkeypatch.setattr(transport, "_urlopen", scripted.urlopen)
    try:
        yield scripted
    finally:
        scripted.close()


def _call(stream: bool, state: transport.CallState, timeout: float = 0.1):
    if stream:
        events: list[dict] = []
        transport.post_sse(URL, {}, {}, timeout, events.append, call_state=state)
        return events
    return transport.post_json(URL, {}, {}, timeout, call_state=state)


def _fresh(stream: bool):
    return [{"delta": "fresh"}] if stream else json.loads(_JSON_BODY)


def _reply(stream: bool) -> bytes:
    return _SSE_REPLY if stream else _JSON_REPLY


# --------------------------------------------------------------------------
# the first byte, told apart where the response is read
# --------------------------------------------------------------------------


def _open_over(written: bytes):
    client, server = socket.socketpair()
    if written:
        server.sendall(written)

    class _Connection(_DeadlineHTTPConnection):
        def connect(self) -> None:
            self.sock = client
            self._absolute_deadline._register_socket(client)
            client.settimeout(self._absolute_deadline.io_timeout())

    try:
        with HTTPExchangeDeadline(5, idle_timeout=0.1) as exchange:
            opener = urllib.request.build_opener(
                urllib.request.ProxyHandler({}), exchange.http_handler(_Connection)
            )
            response = exchange.open(opener, urllib.request.Request(URL, data=b"{}"))
            with response:
                return response.status, response.read()
    finally:
        client.close()
        server.close()


def test_no_byte_of_a_response_is_its_own_timeout():
    with pytest.raises(ResponseHeaderTimeout):
        _open_over(b"")


def test_a_status_line_that_stalls_is_the_plain_socket_timeout():
    with pytest.raises(TimeoutError) as caught:
        _open_over(b"HTTP/1.1 200 OK\r\n")
    assert not isinstance(caught.value, ResponseHeaderTimeout)


def test_a_response_that_started_in_time_is_read_as_before():
    assert _open_over(_JSON_REPLY) == (200, _JSON_BODY)


# --------------------------------------------------------------------------
# the transport's one replay, and what it counts
# --------------------------------------------------------------------------


@pytest.mark.parametrize("stream", [False, True])
def test_no_response_header_is_asked_again_once(monkeypatch, stream):
    told = []
    state = transport.CallState(max_delay=0.01)
    state.on_retry = lambda error, attempt: told.append((type(error), attempt))
    with peers(monkeypatch, b"", _reply(stream)) as scripted:
        assert _call(stream, state) == _fresh(stream)
    assert scripted.used == 2
    assert told == [(ResponseHeaderTimeoutError, 2)]
    assert state.header_timeout_replayed is True
    assert state.retries == 1
    # The abandoned send reached the provider: it is a call of its own.
    assert state.unanswered_sends == 1


@pytest.mark.parametrize("stream", [False, True])
def test_a_second_silence_ends_the_call_after_two_requests(monkeypatch, stream):
    """Once, never twice: each replay costs a whole read timeout and may be
    another billed generation, however many retries the policy allows."""
    state = transport.CallState(max_attempts=6, max_retries=5, max_delay=0.01)
    with peers(monkeypatch, b"", b"", _reply(stream)) as scripted:
        with pytest.raises(ResponseHeaderTimeoutError) as caught:
            _call(stream, state)
    assert scripted.used == 2
    error = caught.value
    assert error.retryable is False
    assert error.output_committed is False
    assert error.retries_attempted == 1
    assert state.unanswered_sends == 1
    # No failure code of its own: the person reads the network sentence.
    assert llm_failure_code(error) is None
    assert llm_error_kind(error) == "llm_network"


@pytest.mark.parametrize("stream", [False, True])
def test_no_replay_when_retries_are_off(monkeypatch, stream):
    state = transport.CallState(max_attempts=2, max_retries=0, max_delay=0.01)
    with peers(monkeypatch, b"", _reply(stream)) as scripted:
        with pytest.raises(ResponseHeaderTimeoutError) as caught:
            _call(stream, state)
    assert scripted.used == 1
    assert caught.value.retries_attempted == 0
    assert state.unanswered_sends == 0


def test_the_retry_budget_still_bounds_the_wait_before_the_replay(monkeypatch):
    state = transport.CallState(retry_budget=0.0)
    with peers(monkeypatch, b"", _JSON_REPLY) as scripted:
        with pytest.raises(ResponseHeaderTimeoutError) as caught:
            _call(False, state)
    assert scripted.used == 1
    assert caught.value.retry_stop == "budget"
    assert state.unanswered_sends == 0


@pytest.mark.parametrize("stream", [False, True])
def test_a_status_line_that_stalls_is_not_asked_again(monkeypatch, stream):
    """The provider started to answer: a replay would buy that answer again."""
    state = transport.CallState(max_delay=0.01)
    with peers(monkeypatch, b"HTTP/1.1 200 OK\r\n", _reply(stream)) as scripted:
        with pytest.raises(TransportError) as caught:
            _call(stream, state)
    assert scripted.used == 1
    assert not isinstance(caught.value, ResponseHeaderTimeoutError)
    assert caught.value.retryable is False
    assert state.unanswered_sends == 0


def test_a_body_that_stalls_after_its_headers_is_not_asked_again(monkeypatch):
    stalled = (
        b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
        b"Content-Length: 64\r\n\r\n" + b'{"choices": ['
    )
    state = transport.CallState(max_delay=0.01)
    with peers(monkeypatch, stalled, _JSON_REPLY) as scripted:
        with pytest.raises(StreamTimeoutError) as caught:
            _call(False, state)
    assert scripted.used == 1
    assert caught.value.retryable is False
    assert state.header_timeout_replayed is False


def test_a_stream_that_stalls_after_an_event_is_not_asked_again(monkeypatch):
    stalled = (
        b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n\r\n"
        b'data: {"delta": "partial"}\n\n'
    )
    state = transport.CallState(max_delay=0.01)
    with peers(monkeypatch, stalled, _SSE_REPLY) as scripted:
        with pytest.raises(StreamTimeoutError) as caught:
            _call(True, state)
    assert scripted.used == 1
    assert caught.value.output_committed is True
    assert caught.value.retryable is False


def test_a_replay_that_is_never_written_adds_no_call(monkeypatch):
    """The outcome stands for the one send that went out, so nothing is
    added beside it when the replay fails before writing its request."""
    attempts = []

    def urlopen(request, *, timeout, exchange):
        attempts.append(1)
        if len(attempts) == 1:
            raise ResponseHeaderTimeout("no byte of a response")
        raise urllib.error.URLError(ConnectionRefusedError("refused"))

    monkeypatch.setattr(transport, "_urlopen", urlopen)
    state = transport.CallState(max_delay=0.01)
    with pytest.raises(TransportError) as caught:
        _call(False, state)
    assert len(attempts) == 2
    assert not isinstance(caught.value, ResponseHeaderTimeoutError)
    assert state.sent is True
    assert state.unanswered_sends == 0


def test_a_replay_cancelled_in_its_wait_adds_no_call(monkeypatch):
    cancel = threading.Event()
    state = transport.CallState(max_delay=0.01, should_cancel=cancel.is_set)
    state.on_retry = lambda _error, _attempt: cancel.set()
    with peers(monkeypatch, b"", _JSON_REPLY) as scripted:
        with pytest.raises(TransportError, match="cancelled before retry"):
            _call(False, state)
    assert scripted.used == 1
    assert state.unanswered_sends == 0


# --------------------------------------------------------------------------
# against a real local HTTP server
# --------------------------------------------------------------------------


@contextlib.contextmanager
def server(respond, tls: ssl.SSLContext | None = None):
    """A local server whose ``respond`` answers each request; over TLS with a
    server context, the way a real provider is reached."""
    stopped = threading.Event()
    requests: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.0"

        def log_message(self, *_args):
            pass

        def do_POST(self):
            self.rfile.read(int(self.headers.get("Content-Length", "0")))
            requests.append(self.path)
            try:
                respond(self, len(requests), stopped)
            except OSError:
                pass

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    if tls is not None:
        httpd.socket = tls.wrap_socket(httpd.socket, server_side=True)
    scheme = "http" if tls is None else "https"
    thread = threading.Thread(
        target=lambda: httpd.serve_forever(poll_interval=0.01), daemon=True
    )
    thread.start()
    try:
        yield f"{scheme}://127.0.0.1:{httpd.server_port}/v1/chat/completions", requests
    finally:
        stopped.set()
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=2)


def patient_after_the_first_request(monkeypatch) -> None:
    """Give every request after the first a long wait for its headers.

    The first request is the one whose silence is under test; a busy runner
    may take longer than its 0.1 s to answer the second, which is not.
    """
    getresponse = http.client.HTTPConnection.getresponse
    seen = []

    def getresponse_once_short(connection):
        seen.append(1)
        if len(seen) > 1:
            connection.sock.settimeout(2 * _HOLD_S)
        return getresponse(connection)

    monkeypatch.setattr(
        http.client.HTTPConnection, "getresponse", getresponse_once_short
    )


@pytest.mark.parametrize("stream", [False, True])
def test_a_provider_that_withholds_its_headers_is_asked_again(monkeypatch, stream):
    patient_after_the_first_request(monkeypatch)

    def respond(handler, number, stopped):
        if number == 1:
            stopped.wait(_HOLD_S)
            return
        handler.wfile.write(_reply(stream).replace(b"HTTP/1.1", b"HTTP/1.0", 1))

    with server(respond) as (url, requests):
        state = transport.CallState(max_delay=0.01)
        started = time.monotonic()
        if stream:
            events: list[dict] = []
            transport.post_sse(url, {}, {}, 0.1, events.append, call_state=state)
            assert events == [{"delta": "fresh"}]
        else:
            assert transport.post_json(url, {}, {}, 0.1, call_state=state) == (
                json.loads(_JSON_BODY)
            )
        assert time.monotonic() - started < _BACK_WITHIN_S
        assert len(requests) == 2
        assert state.unanswered_sends == 1


def test_headers_that_come_after_the_timeout_are_never_read(monkeypatch):
    """The abandoned request's late answer goes to a closed connection: the
    caller gets the replay's answer, never a mix of the two."""
    patient_after_the_first_request(monkeypatch)
    late = b'{"choices": [{"message": {"content": "late"}}]}'

    def respond(handler, number, stopped):
        if number == 1:
            stopped.wait(0.5)
            body = late
        else:
            body = _JSON_BODY
        handler.send_response(200)
        handler.send_header("Content-Type", "application/json")
        handler.send_header("Content-Length", str(len(body)))
        handler.end_headers()
        handler.wfile.write(body)

    with server(respond) as (url, requests):
        state = transport.CallState(max_delay=0.01)
        assert transport.post_json(url, {}, {}, 0.1, call_state=state) == (
            json.loads(_JSON_BODY)
        )
        assert len(requests) == 2


def test_headers_that_come_late_but_in_time_are_read_without_a_retry():
    def respond(handler, _number, stopped):
        stopped.wait(0.2)
        handler.send_response(200)
        handler.send_header("Content-Type", "application/json")
        handler.send_header("Content-Length", str(len(_JSON_BODY)))
        handler.end_headers()
        handler.wfile.write(_JSON_BODY)

    with server(respond) as (url, requests):
        state = transport.CallState(max_delay=0.01)
        assert transport.post_json(url, {}, {}, 3.0, call_state=state) == (
            json.loads(_JSON_BODY)
        )
        assert len(requests) == 1
        assert state.header_timeout_replayed is False
        assert state.unanswered_sends == 0


@pytest.mark.parametrize("stream", [False, True])
def test_a_body_that_stalls_over_a_real_socket_is_not_asked_again(monkeypatch, stream):
    """Headers arrived, then the body stopped: the provider was answering."""
    getresponse = http.client.HTTPConnection.getresponse

    def patient_getresponse(connection):
        # The header wait is not what this times; every body read is armed
        # with the 0.1 s idle limit again.
        connection.sock.settimeout(2 * _HOLD_S)
        return getresponse(connection)

    monkeypatch.setattr(http.client.HTTPConnection, "getresponse", patient_getresponse)

    def respond(handler, _number, stopped):
        if stream:
            handler.wfile.write(
                b"HTTP/1.0 200 OK\r\nContent-Type: text/event-stream\r\n\r\n"
                b'data: {"delta": "partial"}\n\n'
            )
        else:
            handler.wfile.write(
                b"HTTP/1.0 200 OK\r\nContent-Type: application/json\r\n"
                b"Content-Length: 64\r\n\r\n" + b'{"choices": ['
            )
        handler.wfile.flush()
        stopped.wait(_HOLD_S)

    with server(respond) as (url, requests):
        state = transport.CallState(max_delay=0.01)
        events: list[dict] = []
        with pytest.raises(StreamTimeoutError) as caught:
            if stream:
                transport.post_sse(url, {}, {}, 0.1, events.append, call_state=state)
            else:
                transport.post_json(url, {}, {}, 0.1, call_state=state)
        assert caught.value.retryable is False
        assert caught.value.output_committed is stream
        assert events == ([{"delta": "partial"}] if stream else [])
        assert len(requests) == 1
        assert state.header_timeout_replayed is False
        assert state.unanswered_sends == 0


# --------------------------------------------------------------------------
# over TLS, the way every real provider is reached
# --------------------------------------------------------------------------

#: The HTTPS connection class is not the plain one every test above drives,
#: so it tells the first byte apart only if it reads responses the same way.
#: A TLS handshake must also fit in each read timeout on a busy runner.
_TLS_TIMEOUT = 1.0

# The extensions Python's default context insists on since 3.13
# (VERIFY_X509_STRICT), as in tests/test_r1_net_ca_bundle_vars.py.
_CA_CNF = """[req]
distinguished_name = dn
x509_extensions = ca
prompt = no
[dn]
CN = openai4s no-response retry throwaway CA
[ca]
basicConstraints = critical, CA:TRUE
keyUsage = critical, keyCertSign, cRLSign
subjectKeyIdentifier = hash
authorityKeyIdentifier = keyid:always
"""

_LEAF_CNF = """[req]
distinguished_name = dn
prompt = no
[dn]
CN = 127.0.0.1
[leaf]
basicConstraints = critical, CA:FALSE
keyUsage = critical, digitalSignature, keyEncipherment
extendedKeyUsage = serverAuth
subjectAltName = IP:127.0.0.1
subjectKeyIdentifier = hash
authorityKeyIdentifier = keyid, issuer
"""


@pytest.fixture(scope="module")
def throwaway_pki(tmp_path_factory):
    """A CA and a certificate for 127.0.0.1 it signed, minted for this run."""
    if shutil.which("openssl") is None:
        pytest.skip("mints its throwaway certificate with the openssl CLI")
    directory = tmp_path_factory.mktemp("pki")
    (directory / "ca.cnf").write_text(_CA_CNF, encoding="utf-8")
    (directory / "leaf.cnf").write_text(_LEAF_CNF, encoding="utf-8")

    def run(*args: str) -> None:
        subprocess.run(
            ["openssl", *args],
            check=True,
            capture_output=True,
            cwd=directory,
            timeout=60,
        )

    run(
        *("req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2"),
        *("-config", "ca.cnf", "-keyout", "ca-key.pem", "-out", "ca.pem"),
    )
    run(
        *("req", "-new", "-newkey", "rsa:2048", "-nodes", "-config", "leaf.cnf"),
        *("-keyout", "leaf-key.pem", "-out", "leaf.csr"),
    )
    run(
        *("x509", "-req", "-in", "leaf.csr", "-CA", "ca.pem", "-CAkey", "ca-key.pem"),
        *("-set_serial", "2", "-days", "2", "-extfile", "leaf.cnf"),
        *("-extensions", "leaf", "-out", "leaf.pem"),
    )
    return {
        "ca": directory / "ca.pem",
        "cert": directory / "leaf.pem",
        "key": directory / "leaf-key.pem",
    }


@pytest.fixture
def tls(monkeypatch, throwaway_pki) -> ssl.SSLContext:
    """The server's context; the transport trusts the throwaway CA alone.

    Trust goes through ``tls_trust.https_context``, the one context every
    deadline HTTPS handler is built with, and no proxy is in the way.
    """
    for name in list(os.environ):
        if name.lower().endswith("_proxy"):
            monkeypatch.delenv(name)
    ca = str(throwaway_pki["ca"])

    def trusting_the_throwaway_ca() -> ssl.SSLContext:
        context = ssl.create_default_context(cafile=ca)
        context.set_alpn_protocols(["http/1.1"])
        return context

    monkeypatch.setattr(tls_trust, "https_context", trusting_the_throwaway_ca)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(throwaway_pki["cert"], throwaway_pki["key"])
    return context


@pytest.mark.parametrize("stream", [False, True])
def test_a_provider_reached_over_tls_that_withholds_its_headers_is_asked_again(
    monkeypatch, tls, stream
):
    patient_after_the_first_request(monkeypatch)

    def respond(handler, number, stopped):
        if number == 1:
            stopped.wait(_HOLD_S)
            return
        handler.wfile.write(_reply(stream).replace(b"HTTP/1.1", b"HTTP/1.0", 1))

    with server(respond, tls) as (url, requests):
        assert url.startswith("https://")
        state = transport.CallState(max_delay=0.01)
        if stream:
            events: list[dict] = []
            transport.post_sse(
                url, {}, {}, _TLS_TIMEOUT, events.append, call_state=state
            )
            assert events == [{"delta": "fresh"}]
        else:
            assert transport.post_json(
                url, {}, {}, _TLS_TIMEOUT, call_state=state
            ) == json.loads(_JSON_BODY)
        assert len(requests) == 2
        assert state.unanswered_sends == 1


def test_a_status_line_that_stalls_over_tls_is_not_asked_again(tls):
    def respond(handler, _number, stopped):
        handler.wfile.write(b"HTTP/1.0 200 OK\r\n")
        handler.wfile.flush()
        stopped.wait(_HOLD_S)

    with server(respond, tls) as (url, requests):
        state = transport.CallState(max_delay=0.01)
        with pytest.raises(TransportError) as caught:
            transport.post_json(url, {}, {}, _TLS_TIMEOUT, call_state=state)
        assert not isinstance(caught.value, ResponseHeaderTimeoutError)
        assert caught.value.retryable is False
        assert len(requests) == 1
        assert state.unanswered_sends == 0


# --------------------------------------------------------------------------
# what the turn shows
# --------------------------------------------------------------------------

_STREAMED_ANSWER = (
    b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n\r\n"
    b'data: {"choices": [{"index": 0, "delta": {"content": "fresh"}, '
    b'"finish_reason": "stop"}]}\n\n'
    b'data: {"choices": [], "usage": {"prompt_tokens": 3, "completion_tokens": 1, '
    b'"total_tokens": 4}}\n\n'
    b"data: [DONE]\n\n"
)


@pytest.mark.parametrize("language", ["en", "zh"])
def test_the_live_turn_and_its_ledger_say_the_request_was_sent_again(
    monkeypatch, language
):
    """A Web turn's model call: the status row's event, the prose notice and
    the call's telemetry all name this retry, never the error's text."""
    from openai4s import llm
    from openai4s.agent.models import CALL_TELEMETRY_KEY
    from openai4s.agent.runtime import ChatModel
    from openai4s.config import LLMConfig
    from openai4s.server import agent_run

    sent: list[dict] = []

    def chat_fn(messages, cfg, **kwargs):
        # What the gateway's model port does before every call (M-36, G-59).
        agent_run.announce_llm_retries(
            kwargs.get("should_cancel"), sent.append, "frame-1", language
        )
        return llm.chat(messages, cfg, **kwargs)

    cfg = LLMConfig(
        provider="chatgpt",
        base_url="http://model.invalid/v1",
        model="stand-in-model",
        api_key="test-key",
        timeout_s=0.1,
        retry_max_delay_s=1,
    )
    deltas: list[str] = []
    with peers(monkeypatch, b"", _STREAMED_ANSWER) as scripted:
        reply = ChatModel(cfg, chat_fn, stream=True).complete(
            [{"role": "user", "content": "hi"}], deltas.append
        )
    assert scripted.used == 2
    assert reply["content"] == "fresh"

    waits = [event for event in sent if event["type"] == "model_wait"]
    assert waits == [
        {
            "type": "model_wait",
            "frame_id": "frame-1",
            "state": "retrying",
            "attempt": 2,
            "attempts": 3,
            "reason": "header_timeout",
        }
    ]
    notices = [event["chunk"] for event in sent if event["type"] == "text_chunk"]
    assert len(notices) == 1
    if language == "zh":
        assert "长时间没有响应，正在重新发送一次（第 2 次）…_" in notices[0]
    else:
        assert "sending it once more (attempt 2)…_" in notices[0]
    assert "LLM response headers" not in notices[0]

    telemetry = reply[CALL_TELEMETRY_KEY]
    assert telemetry["attempts"] == 2
    assert telemetry["retried_after"] == "header_timeout"


@pytest.mark.parametrize("language", ["zh", "en"])
def test_a_turn_that_ended_on_it_says_whether_the_retry_happened(language):
    from openai4s.server.gateway import SessionRunner

    claim = "自动重发的那一次也没有响应" if language == "zh" else "one automatic retry"
    cause = "读超时内没有任何响应" if language == "zh" else "sent no response"

    # Ended by the second silence, after the one retry.
    second = ResponseHeaderTimeoutError("private upstream detail", retryable=False)
    second.retries_attempted = 1
    friendly = SessionRunner._friendly_error(second, language=language)
    assert cause in friendly and claim in friendly
    assert "private" not in friendly

    # Retries off, or no room left for the wait: no retry is claimed.
    unreplayed = ResponseHeaderTimeoutError("private upstream detail", retryable=True)
    unreplayed.retries_attempted = 0
    friendly = SessionRunner._friendly_error(unreplayed, language=language)
    assert cause in friendly and claim not in friendly

    # A retry of something else came first: still not this one's retry.
    other_retry = ResponseHeaderTimeoutError("detail", retryable=True)
    other_retry.retries_attempted = 1
    assert claim not in SessionRunner._friendly_error(other_retry, language=language)
