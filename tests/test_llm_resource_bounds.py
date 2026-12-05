"""Logical-call deadlines and input bounds against real local HTTP peers."""

import contextlib
import http.client
import json
import socket
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

import pytest

from openai4s.config import LLMConfig
from openai4s.llm import transport
from openai4s.llm.models import (
    LLMError,
    ResponseHeaderTimeoutError,
    TransportError,
    llm_failure_code,
)

pytestmark = pytest.mark.stubbed_backend

#: A client that ends an exchange by itself is back within ``_BACK_WITHIN_S``.
#: ``_HOLD_S``, which has to be longer, is for a peer or a limit that must not be
#: what ends it (``peer`` lets its handlers go at teardown). A passing test waits for
#: neither; both are this long because a busy runner stretches every exchange.
_HOLD_S = 10
_BACK_WITHIN_S = 5


@contextlib.contextmanager
def peer(respond):
    stopped = threading.Event()
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_POST(self):
            self.rfile.read(int(self.headers.get("Content-Length", "0")))
            self.respond()

        def do_CONNECT(self):
            self.respond()

        def respond(self):
            requests.append(self.path)
            try:
                respond(self, stopped)
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(
        target=lambda: server.serve_forever(poll_interval=0.01), daemon=True
    )
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/chat/completions", requests
    finally:
        stopped.set()
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def headers(handler, code=200, content_type="application/json"):
    handler.send_response(code)
    handler.send_header("Content-Type", content_type)
    handler.send_header("X-Request-Id", "local-resource-probe")
    handler.end_headers()


def drip(handler, stopped, chunks):
    for chunk in chunks:
        if stopped.is_set():
            return
        handler.wfile.write(chunk)
        handler.wfile.flush()
        # At this pace the shortest reply, 53 bytes, lasts past _HOLD_S.
        stopped.wait(0.2)


@pytest.fixture
def armed(monkeypatch):
    """The time limits the client gives its sockets.

    How long a wait took says little about its limit on a busy runner. The client
    runs on the test's own thread, where nothing else limits a socket.
    """
    limits, client = set(), threading.get_ident()
    settimeout = socket.socket.settimeout

    def record(sock, limit):
        if threading.get_ident() == client:
            limits.add(limit)
        settimeout(sock, limit)

    monkeypatch.setattr(socket.socket, "settimeout", record)
    return limits


def allow_slow_headers(monkeypatch):
    """Keep the wait for response headers out of the idle timeout under test.

    The transport gives both waits the same limit, and a header wait that expires
    is another failure, with a replay of its own. A busy runner can take longer
    to answer a local request than the silence a test wants to time.
    """
    getresponse = http.client.HTTPConnection.getresponse
    # Longer than the peer holds on: a body read left on this limit sees the peer
    # hang up, and fails the test, instead of timing out.
    patience = 2 * _HOLD_S

    def patient_getresponse(connection):
        connection.sock.settimeout(patience)
        return getresponse(connection)

    monkeypatch.setattr(http.client.HTTPConnection, "getresponse", patient_getresponse)
    return patience


@pytest.mark.parametrize("stream", [False, True])
def test_idle_slow_headers_are_typed_and_asked_again_once(armed, stream):
    """No byte of a response within the idle timeout: one more request, then
    the call ends (tests/test_llm_no_response_retry.py has the rest)."""

    def respond(handler, stopped):
        stopped.wait(_HOLD_S)

    with peer(respond) as (url, requests):
        state = transport.CallState(max_delay=0.01)
        started = time.monotonic()
        with pytest.raises(ResponseHeaderTimeoutError) as caught:
            if stream:
                transport.post_sse(url, {}, {}, 0.1, lambda _: None, call_state=state)
            else:
                transport.post_json(url, {}, {}, 0.1, call_state=state)
        assert time.monotonic() - started < _BACK_WITHIN_S
        assert armed == {0.1}
        assert not caught.value.retryable
        assert caught.value.retries_attempted == 1
        assert llm_failure_code(caught.value) is None
        # A client on a busy runner can give up before the peer's thread ran;
        # it has returned, so the count can only grow to what it sent.
        until = time.monotonic() + _HOLD_S
        while len(requests) < 2 and time.monotonic() < until:
            time.sleep(0.01)
        assert len(requests) == 2


def test_a_stream_that_opens_and_goes_silent_is_asked_again_over_a_real_socket(
    armed, monkeypatch
):
    """M-30 against a real peer: 200 + SSE headers, then nothing at all.

    The first request stalls for longer than the idle timeout; the transport
    asks once more and the caller receives only the second attempt's events.
    """
    patience = allow_slow_headers(monkeypatch)

    def respond(handler, stopped):
        if len(seen_requests) == 1:
            headers(handler, content_type="text/event-stream")
            handler.wfile.flush()
            stopped.wait(_HOLD_S)
            return
        # One write: a pause between headers and events would be silence too.
        handler.wfile.write(
            b"HTTP/1.0 200 OK\r\nContent-Type: text/event-stream\r\n\r\n"
            b'data: {"delta": "ok"}\n\ndata: [DONE]\n\n'
        )

    with peer(respond) as (url, seen_requests):
        events = []
        state = transport.CallState(max_delay=0.01)
        started = time.monotonic()
        transport.post_sse(url, {}, {}, 0.1, events.append, call_state=state)
        assert time.monotonic() - started < _BACK_WITHIN_S
        assert armed == {0.1, patience}
        assert events == [{"delta": "ok"}]
        assert len(seen_requests) == 2
        assert state.silent_stream_replayed is True


def test_a_stream_that_stays_silent_fails_after_one_more_request(armed, monkeypatch):
    patience = allow_slow_headers(monkeypatch)

    def respond(handler, stopped):
        headers(handler, content_type="text/event-stream")
        handler.wfile.flush()
        stopped.wait(_HOLD_S)

    with peer(respond) as (url, seen_requests):
        state = transport.CallState(max_delay=0.01)
        with pytest.raises(TransportError) as caught:
            transport.post_sse(url, {}, {}, 0.1, lambda _: None, call_state=state)
        assert armed == {0.1, patience}
        assert llm_failure_code(caught.value) == "llm_stream_timeout"
        assert not caught.value.retryable
        assert len(seen_requests) == 2


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("proxy_status", [200, 502])
def test_failed_https_proxy_setup_does_not_mark_the_model_request_sent(
    monkeypatch, stream, proxy_status
):
    from openai4s.llm import client

    def respond(handler, _stopped):
        # A refusal, or an accepted tunnel closed before TLS can complete.
        # Neither permits an HTTP request to reach the model endpoint.
        handler.send_response(proxy_status)
        handler.end_headers()

    with peer(respond) as (proxy_url, requests):

        def through_proxy(request, *, timeout, exchange):
            request.set_proxy(urlsplit(proxy_url).netloc, "http")
            return exchange.open(
                exchange.build_opener(urllib.request.ProxyHandler({})), request
            )

        monkeypatch.setattr(transport, "_urlopen", through_proxy)
        # A tunnel the proxy accepts and then closes is a dropped TLS
        # handshake, which is retried (M-36); the tiny cap keeps those
        # backoff waits out of the test's runtime.
        state = transport.CallState(max_delay=0.01)
        with pytest.raises(TransportError) as caught:
            client.chat(
                [{"role": "user", "content": "hi"}],
                LLMConfig(
                    provider="chatgpt",
                    base_url="https://model.invalid/v1",
                    model="test-model",
                    api_key="test-key",
                ),
                on_delta=(lambda _text: None) if stream else None,
                post_json=transport.post_json,
                post_sse=transport.post_sse,
                call_state=state,
            )
        # Every attempt stops at the tunnel: the refusal is final, the dropped
        # handshake is replayed up to the call's send ceiling, and neither ever
        # writes the model request.
        expected_attempts = 1 if proxy_status == 502 else state.max_attempts
        assert requests == ["model.invalid:443"] * expected_attempts
        assert not state.sent
        assert caught.value.llm_not_started is True


def test_cancellation_interrupts_a_dripping_unterminated_sse_line():
    cancel = threading.Event()

    def respond(handler, stopped):
        headers(handler, content_type="text/event-stream")
        handler.wfile.write(b":")
        handler.wfile.flush()
        cancel.set()
        drip(handler, stopped, [b"x"] * 100)

    with peer(respond) as (url, requests):
        started = time.monotonic()
        with pytest.raises(TransportError, match="cancelled"):
            transport.post_sse(
                url, {}, {}, _HOLD_S, lambda _: None, should_cancel=cancel.is_set
            )
        assert time.monotonic() - started < _BACK_WITHIN_S
        assert len(requests) == 1


@pytest.mark.parametrize("provider", ["chatgpt", "claude", "gpt"])
def test_native_terminal_returns_while_peer_keeps_connection_open(provider):
    from openai4s import llm

    if provider == "gpt":
        provider = next(
            name for name, spec in llm.PROVIDERS.items() if spec["wire"] == "responses"
        )
        events = [
            {
                "type": "response.completed",
                "response": {
                    "status": "completed",
                    "usage": {"input_tokens": 3, "output_tokens": 1},
                    "output": [],
                },
            }
        ]
    elif provider == "claude":
        events = [
            {"type": "message_start", "message": {"usage": {"input_tokens": 3}}},
            {
                "type": "message_delta",
                "delta": {"stop_reason": "end_turn"},
                "usage": {"output_tokens": 1},
            },
            {"type": "message_stop"},
        ]
    else:
        events = [
            {"choices": [{"delta": {"content": "ok"}, "finish_reason": "stop"}]},
            {"choices": [], "usage": {"prompt_tokens": 3, "completion_tokens": 1}},
        ]

    def respond(handler, stopped):
        headers(handler, content_type="text/event-stream")
        for event in events:
            handler.wfile.write(b"data: " + json.dumps(event).encode() + b"\n\n")
        handler.wfile.flush()
        stopped.wait(_HOLD_S)

    with peer(respond) as (url, requests):
        cfg = LLMConfig(
            provider=provider,
            base_url=url.rsplit("/chat/completions", 1)[0],
            api_key="test-key",
            model="test-model",
        )
        started = time.monotonic()
        reply = llm.chat(
            [{"role": "user", "content": "hi"}], cfg, on_delta=lambda _: None
        )
        assert time.monotonic() - started < _BACK_WITHIN_S
        assert reply["usage"]["total_tokens"] == 4
        assert len(requests) == 1


@pytest.mark.parametrize("expire", [False, True])
def test_dns_return_cannot_start_an_expired_or_cancelled_connection(
    monkeypatch, expire
):
    from openai4s.agent import runtime
    from openai4s.agent.runtime import ChatModel

    entered, release, cancel = threading.Event(), threading.Event(), threading.Event()
    sockets = []
    budget = runtime._DetachedCallBudget(128, per_scope_limit=4)
    monkeypatch.setattr(runtime, "_PROVIDER_CALL_BUDGET", budget)

    def resolve(*_args):
        entered.set()
        assert release.wait(3)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 1))]

    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    monkeypatch.setattr(socket, "socket", lambda *_args: sockets.append(1))

    class Cancel:
        def cancelled(self):
            return cancel.is_set()

    def request(_messages, cfg, **kwargs):
        probe = kwargs["should_cancel"]
        return transport.post_json(
            "http://127.0.0.1:1",
            {},
            {},
            2,
            should_cancel=probe,
            call_state=probe.call_state,
        )

    cfg = LLMConfig(total_timeout_s=1)
    model = ChatModel(cfg, request, cancellation=Cancel(), call_scope="old")
    result = []

    def own():
        try:
            result.append(model.complete([], lambda _: None))
        except LLMError as error:
            result.append(error)

    owner = threading.Thread(target=own)
    owner.start()
    try:
        assert entered.wait(1)
        if not expire:
            cancel.set()
        owner.join(1.7)
        assert not owner.is_alive()
        assert budget.outstanding("old") == 1
        release.set()
        until = time.monotonic() + 1
        while budget.outstanding("old") and time.monotonic() < until:
            time.sleep(0.01)
        assert budget.outstanding("old") == 0
        assert sockets == []
        if expire:
            assert llm_failure_code(result[0]) == "llm_deadline_exceeded"
        else:
            assert result[0]["finish_reason"] == "cancelled"
    finally:
        release.set()
        owner.join(1)


@pytest.mark.parametrize("kind", ["headers", "json", "error", "heartbeat"])
def test_one_deadline_bounds_slow_headers_body_error_and_heartbeat(kind):
    def respond(handler, stopped):
        if kind == "headers":
            raw = b"HTTP/1.0 200 OK\r\nContent-Type: application/json\r\n\r\n{}"
            drip(handler, stopped, [bytes([byte]) for byte in raw])
        elif kind == "heartbeat":
            headers(handler, content_type="text/event-stream")
            drip(handler, stopped, [b": heartbeat\n\n"] * 70)
        else:
            headers(handler, 401 if kind == "error" else 200)
            body = json.dumps({"content": "x" * 70}).encode()
            drip(handler, stopped, [bytes([byte]) for byte in body])

    state = transport.CallState()
    with peer(respond) as (url, requests):
        # Opening the exchange is on this clock too and can take over a second on a
        # busy runner: the test can fail if that takes longer than the deadline, or if
        # the peer is silent for longer than the idle limit, the header wait's too.
        # Every drip renews that limit, and one more drip fits between it and the
        # deadline, so that a client that does not renew it gives up before that.
        idle = 1.15
        deadline = state.deadline = time.monotonic() + 1.5
        started = time.monotonic()
        with pytest.raises(LLMError) as caught:
            if kind == "heartbeat":
                transport.post_sse(url, {}, {}, idle, lambda _e: None, call_state=state)
            else:
                transport.post_json(url, {}, {}, idle, call_state=state)
        assert llm_failure_code(caught.value) == "llm_deadline_exceeded"
        # Not early either; the 0.1 s is slack for the watchdog's timer.
        assert deadline - 0.1 < time.monotonic() < started + _BACK_WITHIN_S
        assert len(requests) == 1
        if kind == "error":
            assert caught.value.status == 401
            assert caught.value.request_id == "local-resource-probe"


@pytest.mark.parametrize("kind", ["json", "line", "event", "total"])
def test_streamed_input_is_bounded_before_a_tool_event_is_dispatched(monkeypatch, kind):
    seen = []
    if kind == "json":
        monkeypatch.setattr(transport, "MAX_JSON_BYTES", 128, raising=False)
        payload = json.dumps({"arguments": "x" * 1024}).encode()
    elif kind == "line":
        monkeypatch.setattr(transport, "MAX_SSE_LINE_BYTES", 64, raising=False)
        payload = b'data: {"arguments":"' + b"x" * 1024 + b'"}\n\n'
    elif kind == "event":
        monkeypatch.setattr(transport, "MAX_SSE_EVENT_BYTES", 128, raising=False)
        raw = json.dumps({"arguments": ["x" * 24] * 30}, indent=2)
        payload = (
            b"\n".join(b"data: " + line.encode() for line in raw.splitlines()) + b"\n\n"
        )
    else:
        monkeypatch.setattr(transport, "MAX_SSE_BYTES", 128, raising=False)
        payload = (
            b": heartbeat\n\n" * 30 + b'data: {"arguments":"must not execute"}\n\n'
        )

    def respond(handler, _stopped):
        headers(handler)
        handler.wfile.write(payload)

    with peer(respond) as (url, requests):
        with pytest.raises(LLMError) as caught:
            if kind == "json":
                transport.post_json(url, {}, {}, 2)
            else:
                transport.post_sse(url, {}, {}, 2, seen.append)
        assert llm_failure_code(caught.value) == "llm_response_too_large"
        assert seen == []
        assert len(requests) == 1


def test_error_body_is_capped_without_losing_status_or_request_identity(monkeypatch):
    monkeypatch.setattr(transport, "MAX_ERROR_BYTES", 128, raising=False)

    def respond(handler, _stopped):
        headers(handler, 401)
        handler.wfile.write(b"x" * 8192)

    with peer(respond) as (url, requests):
        with pytest.raises(TransportError) as caught:
            transport.post_json(url, {}, {}, 2)
        error = caught.value
        assert error.status == 401 and not error.retryable
        assert error.request_id == "local-resource-probe"
        assert len(error.body.encode()) < 256
        assert "omitted" in error.body.lower()
        assert len(requests) == 1


def test_done_ends_the_stream_without_waiting_for_connection_close():
    def respond(handler, stopped):
        headers(handler, content_type="text/event-stream")
        handler.wfile.write(b'data: {"ok":true}\n\ndata: [DONE]\n\n')
        handler.wfile.flush()
        stopped.wait(_HOLD_S)

    with peer(respond) as (url, _requests):
        seen = []
        started = time.monotonic()
        transport.post_sse(url, {}, {}, _HOLD_S, seen.append)
        assert seen == [{"ok": True}]
        assert time.monotonic() - started < _BACK_WITHIN_S


@pytest.mark.parametrize("seconds", [1, 600, 3600])
def test_total_timeout_configuration_accepts_the_documented_range(seconds):
    assert LLMConfig(total_timeout_s=seconds).total_timeout_s == seconds


@pytest.mark.parametrize("seconds", [0, -1, 3601, float("nan"), float("inf"), True])
def test_total_timeout_configuration_rejects_invalid_values(seconds):
    with pytest.raises(ValueError):
        LLMConfig(total_timeout_s=seconds)


@pytest.mark.parametrize("raw", ["", "abc", "0", "4000"])
def test_total_timeout_environment_value_reports_its_own_range(monkeypatch, raw):
    """The factory must not parse: a ``float()`` there runs inside ``__init__``
    and raises before ``__post_init__`` can name the range, so a blank or
    non-numeric env var used to abort the daemon's boot with a bare
    "could not convert string to float"."""

    monkeypatch.setenv("OPENAI4S_LLM_TOTAL_TIMEOUT", raw)
    with pytest.raises(ValueError, match="finite number from 1 to 3600 seconds"):
        LLMConfig()


def test_retry_policy_defaults_match_the_transport_defaults():
    """The quota bound and the transport both fall back to these constants for
    configs without the fields; a drift would price three sends and make N."""

    cfg = LLMConfig()
    assert cfg.max_retries + 1 == transport.DEFAULT_MAX_ATTEMPTS
    assert cfg.retry_budget_s == transport.DEFAULT_RETRY_BUDGET
    assert cfg.retry_max_delay_s == transport.DEFAULT_MAX_BACKOFF


def test_retry_policy_is_read_from_the_environment_per_construction(monkeypatch):
    monkeypatch.setenv("OPENAI4S_LLM_MAX_RETRIES", " 6 ")
    monkeypatch.setenv("OPENAI4S_LLM_RETRY_BUDGET", "180")
    monkeypatch.setenv("OPENAI4S_LLM_RETRY_MAX_DELAY", "60")
    cfg = LLMConfig()
    assert (cfg.max_retries, cfg.retry_budget_s, cfg.retry_max_delay_s) == (
        6,
        180.0,
        60.0,
    )
    assert type(cfg.max_retries) is int


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("max_retries", 0),
        ("max_retries", 20),
        ("retry_budget_s", 0),
        ("retry_budget_s", 3600),
        ("retry_max_delay_s", 1),
        ("retry_max_delay_s", 600),
    ],
)
def test_retry_policy_accepts_the_documented_range(field, value):
    assert getattr(LLMConfig(**{field: value}), field) == value


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("max_retries", -1),
        ("max_retries", 21),
        ("max_retries", True),
        ("max_retries", 2.5),
        ("max_retries", "2.5"),
        ("max_retries", None),
        ("retry_budget_s", -1),
        ("retry_budget_s", 3601),
        ("retry_budget_s", float("nan")),
        ("retry_budget_s", True),
        ("retry_max_delay_s", 0),
        ("retry_max_delay_s", 0.5),
        ("retry_max_delay_s", 601),
        ("retry_max_delay_s", float("inf")),
    ],
)
def test_retry_policy_rejects_invalid_values(field, value):
    with pytest.raises(ValueError):
        LLMConfig(**{field: value})


@pytest.mark.parametrize(
    ("variable", "raw", "message"),
    [
        ("OPENAI4S_LLM_MAX_RETRIES", "", "integer from 0 to 20"),
        ("OPENAI4S_LLM_MAX_RETRIES", "many", "integer from 0 to 20"),
        ("OPENAI4S_LLM_MAX_RETRIES", "3.0", "integer from 0 to 20"),
        ("OPENAI4S_LLM_RETRY_BUDGET", "", "finite number from 0 to 3600 seconds"),
        ("OPENAI4S_LLM_RETRY_BUDGET", "inf", "finite number from 0 to 3600 seconds"),
        ("OPENAI4S_LLM_RETRY_MAX_DELAY", "abc", "finite number from 1 to 600 seconds"),
        ("OPENAI4S_LLM_RETRY_MAX_DELAY", "0", "finite number from 1 to 600 seconds"),
    ],
)
def test_retry_policy_environment_value_reports_its_own_range(
    monkeypatch, variable, raw, message
):
    monkeypatch.setenv(variable, raw)
    with pytest.raises(ValueError, match=message):
        LLMConfig()


def test_retry_policy_survives_dataclass_replace():
    """Delegated children, pinned profiles and reviewers are ``replace()``d
    from the turn's config; ``__post_init__`` re-runs on the parsed values."""

    import dataclasses

    parent = LLMConfig(max_retries=6, retry_budget_s=180, retry_max_delay_s=60)
    child = dataclasses.replace(parent, model="child-model")
    assert (child.max_retries, child.retry_budget_s, child.retry_max_delay_s) == (
        6,
        180.0,
        60.0,
    )


@pytest.mark.parametrize("seconds", [0, -1, float("nan"), float("inf"), True, "x"])
def test_request_timeout_is_refused_before_it_reaches_the_exchange(seconds):
    """``timeout_s`` becomes ``HTTPExchangeDeadline(idle_timeout=...)``, which
    refuses a non-positive value with a bare ``ValueError`` that no transport
    handler catches and ``llm_failure_code`` cannot classify."""

    with pytest.raises(ValueError, match="greater than 0 seconds"):
        LLMConfig(timeout_s=seconds)


def test_valid_request_timeout_is_normalized_to_a_float():
    assert LLMConfig(timeout_s=30).timeout_s == 30.0


def test_text_backpressure_preserves_unicode_and_bounds_pending_bytes():
    import queue

    from openai4s.agent.stream_buffer import TextBuffer

    finished = threading.Event()
    buffer = TextBuffer(cancelled=lambda: False, remaining=lambda: 5.0, limit=17)
    original = "甲🙂abc" * 50

    def produce():
        try:
            buffer.put(original)
        finally:
            finished.set()

    thread = threading.Thread(target=produce, daemon=True)
    thread.start()
    assert not finished.wait(0.05), "a fast producer bypassed backpressure"
    pieces = []
    while not finished.is_set() or not buffer.empty():
        try:
            pieces.append(buffer.get(timeout=0.2))
        except queue.Empty:
            pass
    thread.join(timeout=2)
    assert "".join(pieces) == original
    assert buffer.peak_bytes <= 17 and buffer.pending_bytes == 0


@pytest.mark.parametrize("stop_kind", ["cancel", "deadline", "close"])
def test_waiting_text_producer_is_released_on_cancel_deadline_or_close(stop_kind):
    from openai4s.agent.stream_buffer import TextBuffer
    from openai4s.llm.models import LLMDeadlineExceeded

    stop = threading.Event()
    entered = threading.Event()
    finished = threading.Event()
    errors = []
    state = transport.CallState()
    buffer = TextBuffer(cancelled=stop.is_set, remaining=state.remaining, limit=16)
    buffer.put("x" * 16)

    def produce():
        entered.set()
        try:
            buffer.put("y")
        except BaseException as error:
            errors.append(error)
        finally:
            finished.set()

    thread = threading.Thread(target=produce, daemon=True)
    thread.start()
    assert entered.wait(2)
    assert not finished.wait(0.05)
    if stop_kind == "cancel":
        stop.set()
    elif stop_kind == "deadline":
        state.deadline = time.monotonic() - 1
    else:
        buffer.close()
    assert finished.wait(1), "an abandoned producer kept waiting for its consumer"
    thread.join(timeout=1)
    assert bool(errors) is (stop_kind == "deadline")
    if errors:
        assert isinstance(errors[0], LLMDeadlineExceeded)


def test_a_legacy_model_without_cancel_keyword_remains_callable():
    from openai4s.agent.runtime import ChatModel

    def legacy(messages, cfg, *, tools):
        assert messages == [{"role": "user", "content": "hi"}] and tools == ()
        return {"content": "ok"}

    model = ChatModel(LLMConfig(), legacy)
    reply = dict(model.complete([{"role": "user", "content": "hi"}], lambda _x: None))
    reply.pop("call_telemetry", None)
    assert reply == {"content": "ok"}


def test_consumer_exception_releases_a_blocked_model_producer():
    from openai4s.agent.runtime import ChatModel

    finished = threading.Event()

    def provider(messages, cfg, *, on_delta, **_kwargs):
        try:
            on_delta("🙂" * (1024 * 1024))
            return {"content": "unused"}
        finally:
            finished.set()

    def reject(_text):
        raise ValueError("consumer stopped")

    model = ChatModel(LLMConfig(), provider, stream=True)
    with pytest.raises(ValueError, match="consumer stopped"):
        model.complete([], reject)
    assert finished.wait(1), "producer stayed blocked after its owner raised"
