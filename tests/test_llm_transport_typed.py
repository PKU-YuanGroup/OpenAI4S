"""Typed transport errors and the bounded retry built on them.

Every transport failure used to collapse into ``LLMError(f"LLM HTTP {code}:
{detail}")``. The status, the headers, and with them ``Retry-After`` were gone
by the time any caller saw it, so a 429 was indistinguishable from a 401
without parsing English — and nothing retried. The repo's own golden trace
recorded that as `rate_limit_single_attempt`.

The retry is deliberately narrow, and the two halves matter equally:

  * a whole-response POST that failed with a retryable status committed
    nothing, so replaying it is safe;
  * a stream that already handed events to the caller has committed output,
    so replaying it would duplicate what the user has seen — no status makes
    that safe.

Tests inject `sleep` rather than actually sleeping; the delay is asserted as a
value, which is also the only way to pin the Retry-After/backoff precedence.
"""

import http.client
import io
import json
import socket
import ssl
import urllib.error
from types import SimpleNamespace
from typing import NamedTuple

import pytest

from openai4s.llm.models import (
    LLMDeadlineExceeded,
    LLMError,
    MissingCredentialError,
    StreamTimeoutError,
    TransportError,
    llm_failure_code,
    parse_retry_after,
    status_is_retryable,
)
from openai4s.llm.transport import (
    MAX_ERROR_BYTES,
    CallState,
    _retry_loop,
    post_json,
    post_sse,
)


class _Recorder:
    """Records sleeps instead of taking them."""

    def __init__(self):
        self.slept = []

    def __call__(self, seconds):
        self.slept.append(seconds)


def _http_error(code, body=b"{}", headers=None):
    return urllib.error.HTTPError(
        url="https://x.invalid/v1",
        code=code,
        msg="err",
        hdrs=headers or {},
        fp=io.BytesIO(body),
    )


class _Resp(io.BytesIO):
    def __init__(self, body):
        super().__init__(body)
        self.headers = {}


# --------------------------------------------------------------------------
# the error carries its evidence
# --------------------------------------------------------------------------


def test_http_error_preserves_status_headers_and_retry_after(monkeypatch):
    err = _http_error(
        429,
        b'{"error":{"code":"rate_limit_exceeded"}}',
        {"Retry-After": "3", "x-request-id": "req-77"},
    )
    monkeypatch.setattr(
        "openai4s.llm.transport._urlopen", lambda *a, **k: (_ for _ in ()).throw(err)
    )
    with pytest.raises(TransportError) as e:
        post_json("https://x.invalid/v1", {}, {}, 5, provider="ark", max_attempts=1)
    exc = e.value
    assert exc.status == 429
    assert exc.retry_after == 3.0
    assert exc.request_id == "req-77"
    assert exc.error_code == "rate_limit_exceeded"
    assert exc.retryable is True
    assert exc.provider == "ark"
    assert exc.is_rate_limit is True


def test_transport_error_is_still_an_llm_error():
    """Existing `except LLMError` handlers across the codebase must keep
    working — the typing is additive, not a migration."""
    from openai4s.llm.models import LLMError

    assert issubclass(TransportError, LLMError)


def test_to_dict_is_loggable_and_omits_the_body():
    err = TransportError("boom", provider="p", status=500, retryable=True)
    d = err.to_dict()
    assert d["status"] == 500
    assert d["retryable"] is True
    assert "body" not in d


@pytest.mark.parametrize(
    ("error_code", "status", "expected"),
    [
        ("RequestBurstTooFast", 429, "llm_request_burst"),
        ("ServerOverloaded", 429, "llm_upstream_overloaded"),
        ("some_new_provider_code", 429, "llm_rate_limited"),
    ],
)
def test_public_failure_classification_is_a_closed_local_vocabulary(
    error_code, status, expected
):
    exc = TransportError(
        "private provider detail", status=status, error_code=error_code
    )
    assert llm_failure_code(exc) == expected
    assert llm_failure_code(exc) != error_code


def test_failure_classification_never_parses_provider_prose():
    assert (
        llm_failure_code(
            LLMError(
                "System protection triggered by request burst: RequestBurstTooFast"
            )
        )
        is None
    )
    assert (
        llm_failure_code(
            TransportError(
                "anything", error_code="RequestBurstTooFast plus private prose"
            )
        )
        is None
    )


# --------------------------------------------------------------------------
# retryability classification
# --------------------------------------------------------------------------


@pytest.mark.parametrize("code", [408, 425, 429, 500, 502, 503, 504])
def test_transient_statuses_are_retryable(code):
    assert status_is_retryable(code) is True


@pytest.mark.parametrize("code", [400, 401, 403, 404, 409, 422])
def test_client_errors_are_not_retryable(code):
    """Retrying a 401 just spends the user's rate limit to fail again."""
    assert status_is_retryable(code) is False


def test_auth_failure_raises_immediately(monkeypatch):
    calls = []

    def urlopen(*a, **k):
        calls.append(1)
        raise _http_error(401, b'{"error":"bad key"}')

    monkeypatch.setattr("openai4s.llm.transport._urlopen", urlopen)
    sleeper = _Recorder()
    with pytest.raises(TransportError) as e:
        post_json("https://x.invalid", {}, {}, 5, sleep=sleeper)
    assert e.value.retryable is False
    assert len(calls) == 1, "a 401 must not be retried"
    assert sleeper.slept == []


# --------------------------------------------------------------------------
# Retry-After parsing
# --------------------------------------------------------------------------


def test_retry_after_seconds_form():
    assert parse_retry_after("7") == 7.0


def test_retry_after_http_date_form():
    # RFC 9110 permits either form; providers use both.
    assert parse_retry_after(
        "Wed, 21 Oct 2015 07:28:05 GMT", now=1445412425.0  # == that instant
    ) == pytest.approx(60.0, abs=1)


def test_retry_after_in_the_past_is_not_negative():
    """A date already elapsed means 'now', not 'sleep a negative amount'."""
    assert parse_retry_after("Wed, 21 Oct 2015 07:28:05 GMT", now=2e9) == 0.0


@pytest.mark.parametrize("value", [None, "", "  ", "soon", "not-a-date"])
def test_unparseable_retry_after_is_none(value):
    assert parse_retry_after(value) is None


# --------------------------------------------------------------------------
# the retry loop
# --------------------------------------------------------------------------


def test_429_is_retried_and_recovers(monkeypatch):
    """The headline fix, at the transport level."""
    attempts = []

    def urlopen(*a, **k):
        attempts.append(1)
        if len(attempts) == 1:
            raise _http_error(429, b"{}", {"Retry-After": "2"})
        return _Resp(b'{"ok":true}')

    monkeypatch.setattr("openai4s.llm.transport._urlopen", urlopen)
    sleeper = _Recorder()
    out = post_json("https://x.invalid", {}, {}, 5, sleep=sleeper)
    assert out == {"ok": True}
    assert len(attempts) == 2


def test_retry_after_overrides_the_computed_backoff(monkeypatch):
    """When the server says how long to wait, guessing is worse than obeying."""
    state = []

    def urlopen(*a, **k):
        state.append(1)
        if len(state) == 1:
            raise _http_error(429, b"{}", {"Retry-After": "2"})
        return _Resp(b"{}")

    monkeypatch.setattr("openai4s.llm.transport._urlopen", urlopen)
    sleeper = _Recorder()
    post_json("https://x.invalid", {}, {}, 5, sleep=sleeper)
    assert sleeper.slept == [2.0]


def test_backoff_is_jittered_when_no_retry_after(monkeypatch):
    """Without jitter every client rate-limited at the same instant returns at
    the same instant and re-collides."""
    state = []

    def urlopen(*a, **k):
        state.append(1)
        if len(state) < 3:
            raise _http_error(503)
        return _Resp(b"{}")

    monkeypatch.setattr("openai4s.llm.transport._urlopen", urlopen)
    sleeper = _Recorder()
    post_json("https://x.invalid", {}, {}, 5, sleep=sleeper)
    assert len(sleeper.slept) == 2
    # Full jitter: within (0, backoff], never the bare deterministic value.
    assert all(0 <= s <= 8 for s in sleeper.slept)


def test_request_burst_uses_slower_strictly_positive_exponential_jitter(
    monkeypatch,
):
    attempts = []
    jitter_ranges = []

    def urlopen(*a, **k):
        attempts.append(1)
        if len(attempts) < 3:
            raise _http_error(
                429,
                b'{"error":{"code":"RequestBurstTooFast",'
                b'"message":"private upstream detail"}}',
            )
        return _Resp(b"{}")

    def jitter(low, high):
        jitter_ranges.append((low, high))
        return (low + high) / 2.0

    monkeypatch.setattr("openai4s.llm.transport._urlopen", urlopen)
    monkeypatch.setattr("openai4s.llm.transport.random.uniform", jitter)
    sleeper = _Recorder()

    post_json("https://x.invalid", {}, {}, 5, sleep=sleeper)

    # The generic first two full-jitter windows are [0, 0.5] and [0, 1].
    # Burst protection instead grows gradually from non-zero [2, 4], [4, 8].
    assert jitter_ranges == [(2.0, 4.0), (4.0, 8.0)]
    assert sleeper.slept == [3.0, 6.0]


def test_attempts_are_bounded(monkeypatch):
    calls = []

    def urlopen(*a, **k):
        calls.append(1)
        raise _http_error(503)

    monkeypatch.setattr("openai4s.llm.transport._urlopen", urlopen)
    with pytest.raises(TransportError):
        post_json("https://x.invalid", {}, {}, 5, max_attempts=3, sleep=_Recorder())
    assert len(calls) == 3


def test_retry_budget_stops_an_absurd_retry_after(monkeypatch):
    """A provider may advertise a 300s Retry-After. Honouring it inside a turn
    would read as a hang, so the budget refuses — and says why."""

    def urlopen(*a, **k):
        raise _http_error(429, b"{}", {"Retry-After": "300"})

    monkeypatch.setattr("openai4s.llm.transport._urlopen", urlopen)
    sleeper = _Recorder()
    with pytest.raises(TransportError) as e:
        post_json("https://x.invalid", {}, {}, 5, retry_budget=30, sleep=sleeper)
    assert "budget" in str(e.value)
    assert sleeper.slept == [], "must not sleep past the budget"


def test_cancellation_is_honored_between_attempts(monkeypatch):
    """A user's Stop must not wait out a backoff."""

    def urlopen(*a, **k):
        raise _http_error(503)

    monkeypatch.setattr("openai4s.llm.transport._urlopen", urlopen)
    with pytest.raises(TransportError) as e:
        post_json(
            "https://x.invalid",
            {},
            {},
            5,
            should_cancel=lambda: True,
            sleep=_Recorder(),
        )
    assert "cancelled" in str(e.value)


def test_connection_error_is_retryable(monkeypatch):
    """Never reached the server, so nothing was committed."""
    state = []

    def urlopen(*a, **k):
        state.append(1)
        if len(state) == 1:
            raise urllib.error.URLError(ConnectionRefusedError("connection refused"))
        return _Resp(b'{"ok":1}')

    monkeypatch.setattr("openai4s.llm.transport._urlopen", urlopen)
    assert post_json("https://x.invalid", {}, {}, 5, sleep=_Recorder()) == {"ok": 1}


_DROPPED_HANDSHAKES = [
    ssl.SSLEOFError(8, "EOF occurred in violation of protocol"),
    ssl.SSLError(1, "record layer failure"),
    ConnectionResetError("connection reset by peer"),
    ConnectionAbortedError("software caused connection abort"),
    BrokenPipeError("broken pipe"),
]


@pytest.mark.parametrize("reason", _DROPPED_HANDSHAKES, ids=lambda r: type(r).__name__)
@pytest.mark.parametrize("stream", [False, True])
def test_a_handshake_the_peer_dropped_is_retried(monkeypatch, reason, stream):
    """M-36: a TLS handshake cut short fails before the request's first byte.

    urllib reports it as ``URLError`` around ``ssl.SSLEOFError`` or a reset,
    and nothing was sent, so connecting again cannot duplicate anything. It
    used to be a single attempt: one transient blip failed a whole turn while
    the same endpoint answered a plain request seconds later.
    """
    opened = []

    def urlopen(*a, **k):
        opened.append(1)
        if len(opened) == 1:
            raise urllib.error.URLError(reason)
        if stream:
            return iter([b'data: {"delta":"hi"}\n', b"\n"])
        return _Resp(b'{"ok":1}')

    monkeypatch.setattr("openai4s.llm.transport._urlopen", urlopen)
    sleeper = _Recorder()
    if stream:
        seen = []
        post_sse("https://x.invalid", {}, {}, 5, seen.append, sleep=sleeper)
        assert seen == [{"delta": "hi"}]
    else:
        assert post_json("https://x.invalid", {}, {}, 5, sleep=sleeper) == {"ok": 1}
    assert len(opened) == 2
    assert len(sleeper.slept) == 1, "the retry waits out one backoff"


def test_a_dropped_handshake_stays_inside_the_retry_policy(monkeypatch):
    """The replay is the ordinary bounded one: ``max_retries`` still ends it."""
    opened = []

    def urlopen(*a, **k):
        opened.append(1)
        raise urllib.error.URLError(ssl.SSLEOFError(8, "EOF"))

    monkeypatch.setattr("openai4s.llm.transport._urlopen", urlopen)
    state = CallState(max_attempts=2, max_retries=1)
    with pytest.raises(TransportError) as caught:
        post_json("https://x.invalid", {}, {}, 5, sleep=_Recorder(), call_state=state)
    assert caught.value.retryable is True
    assert caught.value.retries_attempted == 1
    assert len(opened) == 2


def test_a_certificate_that_fails_verification_is_not_retried(monkeypatch):
    """The same certificate fails the same way; a replay only delays the answer."""
    opened = []

    def urlopen(*a, **k):
        opened.append(1)
        raise urllib.error.URLError(
            ssl.SSLCertVerificationError(1, "certificate verify failed")
        )

    monkeypatch.setattr("openai4s.llm.transport._urlopen", urlopen)
    sleeper = _Recorder()
    with pytest.raises(TransportError) as caught:
        post_json("https://x.invalid", {}, {}, 5, sleep=sleeper)
    assert caught.value.retryable is False
    assert len(opened) == 1
    assert sleeper.slept == []


@pytest.mark.parametrize("reason", _DROPPED_HANDSHAKES, ids=lambda r: type(r).__name__)
def test_a_reset_after_the_request_was_written_is_still_not_replayed(
    monkeypatch, reason
):
    """The same reasons after the send boundary keep their veto.

    ``state.sent`` latches at the request's first byte. A reset from then on
    may follow a request the provider already accepted, so it stays a single
    attempt whatever the socket error is called.
    """
    state = CallState()
    opened = []

    def urlopen(*a, **k):
        opened.append(1)
        state.sent = True
        raise urllib.error.URLError(reason)

    monkeypatch.setattr("openai4s.llm.transport._urlopen", urlopen)
    sleeper = _Recorder()
    with pytest.raises(TransportError) as caught:
        post_json("https://x.invalid", {}, {}, 5, sleep=sleeper, call_state=state)
    assert caught.value.retryable is False
    assert len(opened) == 1
    assert sleeper.slept == []


def test_the_caller_is_told_before_each_retry_wait(monkeypatch):
    """``on_retry`` is what lets a UI say "retrying" instead of looking hung."""
    opened = []

    def urlopen(*a, **k):
        opened.append(1)
        if len(opened) < 3:
            raise urllib.error.URLError(ssl.SSLEOFError(8, "EOF"))
        return _Resp(b'{"ok":1}')

    monkeypatch.setattr("openai4s.llm.transport._urlopen", urlopen)
    told = []
    state = CallState()

    def on_retry(error, attempt):
        told.append((type(error), attempt))
        raise RuntimeError("a broken notice must not break the retry")

    state.on_retry = on_retry
    assert post_json(
        "https://x.invalid", {}, {}, 5, sleep=_Recorder(), call_state=state
    ) == {"ok": 1}
    assert told == [(TransportError, 2), (TransportError, 3)]


@pytest.mark.parametrize(
    "failure",
    [
        ConnectionResetError("connection reset by peer"),
        http.client.RemoteDisconnected("remote end closed connection"),
        http.client.BadStatusLine("not http"),
    ],
)
@pytest.mark.parametrize("stream", [False, True])
def test_header_failure_after_the_request_was_written_is_not_replayed(
    monkeypatch, failure, stream
):
    """urllib raises these raw only from ``getresponse``, after the whole
    request was written (a connect or send failure arrives as ``URLError``).

    Nothing reached the caller yet, but the provider already has the request
    and may be generating -- and billing -- the reply: a replay would buy a
    second generation that no usage ledger records. So, like a reset during
    the send, it is a single attempt.
    """
    state = []

    def urlopen(*a, **k):
        state.append(1)
        if len(state) == 1:
            raise failure
        return _Resp(b'{"ok":1}')

    monkeypatch.setattr("openai4s.llm.transport._urlopen", urlopen)
    sleeper = _Recorder()
    with pytest.raises(TransportError) as caught:
        if stream:
            post_sse("https://x.invalid", {}, {}, 5, lambda _e: None, sleep=sleeper)
        else:
            post_json("https://x.invalid", {}, {}, 5, sleep=sleeper)
    assert caught.value.retryable is False
    assert caught.value.output_committed is False
    assert caught.value.__cause__ is failure
    assert len(state) == 1
    assert sleeper.slept == []


@pytest.mark.parametrize(
    "failure",
    [
        ConnectionResetError("reset mid-body"),
        http.client.IncompleteRead(b'{"partial":'),
    ],
)
def test_whole_response_body_failure_after_headers_is_not_replayed(
    monkeypatch, failure
):
    """Headers arrived, so the provider already generated (and billed) the reply.

    The same generic ``OSError``/``HTTPException`` branch also catches a reset
    or truncation raised while the body is read. Replaying that buys the same
    answer again, so it stays a single attempt, like a clean short read.
    """

    class _BrokenBody(_Resp):
        def read1(self, *_args):
            raise failure

        read = read1

    state = []

    def urlopen(*a, **k):
        state.append(1)
        return _BrokenBody(b'{"partial":')

    monkeypatch.setattr("openai4s.llm.transport._urlopen", urlopen)
    with pytest.raises(TransportError) as caught:
        post_json("https://x.invalid", {}, {}, 5, sleep=_Recorder())
    assert caught.value.retryable is False
    assert caught.value.__cause__ is failure
    assert len(state) == 1


# --------------------------------------------------------------------------
# streams: the no-retry-after-output rule
# --------------------------------------------------------------------------


def test_sse_connect_failure_is_retried(monkeypatch):
    """Nothing was delivered yet, so a replay is safe."""
    state = []

    def urlopen(*a, **k):
        state.append(1)
        if len(state) == 1:
            raise _http_error(503)
        return iter([b'data: {"delta":"hi"}\n', b"\n"])

    monkeypatch.setattr("openai4s.llm.transport._urlopen", urlopen)
    seen = []
    post_sse("https://x.invalid", {}, {}, 5, seen.append, sleep=_Recorder())
    assert seen == [{"delta": "hi"}]
    assert len(state) == 2


@pytest.mark.parametrize(
    ("failure", "code"),
    [
        (TimeoutError("private timeout detail"), "llm_stream_timeout"),
        (ConnectionResetError("stream died mid-flight"), "llm_stream_interrupted"),
    ],
)
def test_sse_failure_after_committed_output_is_never_retried(
    monkeypatch, failure, code
):
    """The rule that keeps the retry honest: the caller has already seen these
    bytes, so replaying the request would emit them twice."""

    class _Stream:
        def __iter__(self):
            yield b'data: {"delta":"committed"}\n'
            yield b"\n"
            raise failure

        def close(self):
            pass

    calls = []

    def urlopen(*a, **k):
        calls.append(1)
        return _Stream()

    monkeypatch.setattr("openai4s.llm.transport._urlopen", urlopen)
    seen = []
    with pytest.raises(TransportError) as e:
        post_sse("https://x.invalid", {}, {}, 5, seen.append, sleep=_Recorder())
    assert e.value.output_committed is True
    assert e.value.retryable is False
    assert llm_failure_code(e.value) == code
    assert len(calls) == 1, "a committed stream must not be replayed"
    assert seen == [{"delta": "committed"}]


def test_sse_event_handler_failure_is_not_an_upstream_interruption(monkeypatch):
    """The read loop's handler also covers ``on_event``. A local bug there
    must not be classified as the stream being cut: that class offers the user
    a continuation, which would only reproduce the same local error."""

    class _Stream:
        def __iter__(self):
            yield b'data: {"delta":"committed"}\n'
            yield b"\n"

        def close(self):
            pass

    monkeypatch.setattr("openai4s.llm.transport._urlopen", lambda *a, **k: _Stream())

    def broken_handler(event):
        raise KeyError("private handler detail")

    with pytest.raises(TransportError) as e:
        post_sse("https://x.invalid", {}, {}, 5, broken_handler, sleep=_Recorder())
    assert llm_failure_code(e.value) is None
    assert e.value.output_committed is True
    assert e.value.retryable is False
    assert "private handler detail" not in str(e.value)


def test_a_whole_response_read_that_stalls_is_also_a_stream_timeout(monkeypatch):
    """An idle stall is the same failure whether or not streaming is on.

    `_read_timeout`'s non-total branch is literally "LLM response idle timeout",
    which is what `StreamTimeoutError` names. Left as a bare `TransportError` it
    had no failure code, so the recovery note and the Continue button were
    missing on the whole-response wire -- for the same upstream behaviour that
    gets both on SSE.
    """

    class _Stalls:
        headers: dict[str, str] = {}

        def read1(self, *_a):
            raise TimeoutError("upstream went quiet mid-body")

        def read(self, *_a):  # pragma: no cover - read1 is preferred
            raise TimeoutError("upstream went quiet mid-body")

        def close(self):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return False

    monkeypatch.setattr("openai4s.llm.transport._urlopen", lambda *a, **k: _Stalls())
    with pytest.raises(TransportError) as e:
        post_json("https://x.invalid", {}, {}, 5, max_attempts=1, sleep=_Recorder())
    assert llm_failure_code(e.value) == "llm_stream_timeout"
    assert e.value.retryable is False


def test_the_budget_rewrap_keeps_the_error_class():
    """A retry given up for budget must not be downgraded to a plain
    ``TransportError``: the recovery path keys on the failure code, and a
    rewrap that dropped the class silently disabled it.

    Driven through ``_retry_loop`` so the wait is a long ``Retry-After``; the
    public entry point reaches the same branch with a silent stream (see
    ``test_sse_timeout_keeps_its_code_when_the_call_gives_up``).
    """

    def attempt():
        raise StreamTimeoutError(
            "upstream went quiet",
            provider="p",
            operation="post_sse",
            retryable=True,
            retry_after=300.0,
        )

    with pytest.raises(StreamTimeoutError) as e:
        _retry_loop(
            attempt,
            provider="p",
            operation="post_sse",
            max_attempts=3,
            base_backoff=1.0,
            max_backoff=60.0,
            retry_budget=0.0,
            sleep=_Recorder(),
        )
    assert "retry budget" in str(e.value)
    assert llm_failure_code(e.value) == "llm_stream_timeout"


def test_sse_timeout_keeps_its_code_when_the_call_gives_up(monkeypatch):
    """A stream timeout must keep its classification however the call ends.

    A stream that stayed silent would be asked again once (M-30), but a zero
    retry budget leaves no room for the wait before that replay. The call
    gives up there, and the caller must still see ``llm_stream_timeout``,
    which is what the recovery path keys on to offer a continuation.
    """

    class _Stream:
        def __iter__(self):
            raise TimeoutError("no first byte")
            yield  # pragma: no cover

        def close(self):
            pass

    calls = []

    def urlopen(*a, **k):
        calls.append(1)
        return _Stream()

    monkeypatch.setattr("openai4s.llm.transport._urlopen", urlopen)
    with pytest.raises(TransportError) as e:
        post_sse(
            "https://x.invalid",
            {},
            {},
            5,
            lambda event: None,
            retry_budget=0.0,
            sleep=_Recorder(),
        )
    assert llm_failure_code(e.value) == "llm_stream_timeout"
    assert "retry budget" in str(e.value)
    assert calls == [1], "no budget, so the silent stream was not asked again"


class _SilentStream:
    """A response that opened and then delivered nothing until the timeout."""

    def __iter__(self):
        raise TimeoutError("no first byte")
        yield  # pragma: no cover

    def close(self):
        pass


def test_a_stream_that_opens_and_stays_silent_is_asked_again(monkeypatch):
    """M-30: one stall with zero events used to end the whole turn.

    Nothing reached the caller, so there is no output a replay could
    duplicate; the second attempt's events are the only ones delivered.
    """
    calls = []

    def urlopen(*a, **k):
        calls.append(1)
        if len(calls) == 1:
            return _SilentStream()
        return iter([b'data: {"delta":"ok"}\n', b"\n"])

    monkeypatch.setattr("openai4s.llm.transport._urlopen", urlopen)
    seen = []
    told = []
    state = CallState()
    state.on_retry = lambda error, attempt: told.append(
        (llm_failure_code(error), attempt)
    )
    post_sse(
        "https://x.invalid", {}, {}, 5, seen.append, sleep=_Recorder(), call_state=state
    )
    assert seen == [{"delta": "ok"}]
    assert len(calls) == 2
    assert told == [("llm_stream_timeout", 2)]


def test_a_silent_stream_is_asked_again_only_once(monkeypatch):
    """Each replay costs a full idle timeout and may be a second generation,
    so a provider that stays silent fails after two attempts however many
    retries the policy would allow."""
    calls = []

    def urlopen(*a, **k):
        calls.append(1)
        return _SilentStream()

    monkeypatch.setattr("openai4s.llm.transport._urlopen", urlopen)
    state = CallState(max_attempts=6, max_retries=5)
    with pytest.raises(StreamTimeoutError) as e:
        post_sse(
            "https://x.invalid",
            {},
            {},
            5,
            lambda event: None,
            sleep=_Recorder(),
            call_state=state,
        )
    assert len(calls) == 2
    assert e.value.retryable is False
    assert e.value.output_committed is False
    assert e.value.retries_attempted == 1
    assert llm_failure_code(e.value) == "llm_stream_timeout"


def test_a_silent_stream_is_not_asked_again_when_retries_are_off(monkeypatch):
    calls = []

    def urlopen(*a, **k):
        calls.append(1)
        return _SilentStream()

    monkeypatch.setattr("openai4s.llm.transport._urlopen", urlopen)
    state = CallState(max_attempts=2, max_retries=0)
    with pytest.raises(StreamTimeoutError):
        post_sse(
            "https://x.invalid",
            {},
            {},
            5,
            lambda event: None,
            sleep=_Recorder(),
            call_state=state,
        )
    assert calls == [1]


def test_sse_read_failure_before_any_event_is_not_replayed(monkeypatch):
    class _Stream:
        def __iter__(self):
            raise ConnectionResetError("died before any event")
            yield  # pragma: no cover

        def close(self):
            pass

    calls = []

    def urlopen(*a, **k):
        calls.append(1)
        if len(calls) == 1:
            return _Stream()
        return iter([b'data: {"delta":"ok"}\n', b"\n"])

    monkeypatch.setattr("openai4s.llm.transport._urlopen", urlopen)
    seen = []
    with pytest.raises(TransportError) as raised:
        post_sse("https://x.invalid", {}, {}, 5, seen.append, sleep=_Recorder())
    assert not raised.value.retryable
    assert len(calls) == 1
    assert seen == []


# --------------------------------------------------------------------------
# Stop has to work after the wait has already begun
# --------------------------------------------------------------------------


def test_a_cancel_during_the_backoff_wait_stops_it(monkeypatch):
    """The regression.

    The cancellation checks sat either side of a single blocking sleep, so a
    user pressing Stop one millisecond into a 300-second `Retry-After` was
    parked for the full five minutes with nothing able to interrupt it. The
    only test for this cancelled *before* the wait began — the case that
    already worked.
    """
    from openai4s.llm import transport as transport_mod

    slept: list[float] = []
    cancelled = {"now": False}

    def sleeper(seconds):
        slept.append(seconds)
        # Stop is pressed after the wait is under way.
        if len(slept) == 2:
            cancelled["now"] = True

    attempts = {"n": 0}

    def attempt():
        attempts["n"] += 1
        raise transport_mod.TransportError(
            "429 slow down", retryable=True, retry_after=300.0
        )

    with pytest.raises(transport_mod.TransportError) as error:
        transport_mod._retry_loop(
            attempt,
            provider="x",
            operation="chat",
            max_attempts=3,
            base_backoff=1.0,
            max_backoff=600.0,
            retry_budget=600.0,
            should_cancel=lambda: cancelled["now"],
            sleep=sleeper,
        )

    assert "cancelled" in str(error.value)
    assert attempts["n"] == 1, "the retry must not be attempted after a stop"
    assert sum(slept) < 300.0, "the full Retry-After must not have been waited out"
    assert len(slept) <= 4, "a cancelled wait stops promptly, not after a busy loop"


def test_a_wait_with_no_cancel_hook_is_still_a_single_sleep():
    """Slicing exists to poll for cancellation. With nothing to poll for it
    would only invent wake-ups — and would break the injected-sleep contract
    the rest of this file reads."""
    from openai4s.llm import transport as transport_mod

    slept: list[float] = []
    assert transport_mod._wait(2.0, slept.append, None) is False
    assert slept == [2.0]


def test_an_uncancelled_wait_sleeps_the_whole_delay():
    from openai4s.llm import transport as transport_mod

    slept: list[float] = []
    assert transport_mod._wait(1.0, slept.append, lambda: False) is False
    assert sum(slept) == pytest.approx(1.0)


def test_sse_stops_reading_at_the_next_event_once_cancelled(monkeypatch):
    """Stop must reach a live stream, not just the retry backoff.

    A cancelled streaming call used to keep its thread, its socket and the
    provider's generation running to the end of the reply while every delta
    was discarded on arrival. The read now ends at the first event dispatched
    after cancellation, the response is closed, and the failure is neither
    retried nor replayed.
    """
    closed = []
    pulled = []

    class _Stream:
        def __iter__(self):
            for n in range(1, 6):
                pulled.append(n)
                yield f'data: {{"delta":"chunk-{n}"}}\n'.encode()
                yield b"\n"

        def close(self):
            closed.append(True)

    calls = []

    def urlopen(*a, **k):
        calls.append(1)
        return _Stream()

    monkeypatch.setattr("openai4s.llm.transport._urlopen", urlopen)
    seen = []
    stop = []

    def on_event(event):
        seen.append(event)
        stop.append(True)  # Stop lands right after the first delta is delivered

    with pytest.raises(TransportError) as e:
        post_sse(
            "https://x.invalid",
            {},
            {},
            5,
            on_event,
            should_cancel=lambda: bool(stop),
            sleep=_Recorder(),
        )
    assert "cancelled mid-stream" in str(e.value)
    assert e.value.retryable is False
    assert e.value.output_committed is True
    assert seen == [{"delta": "chunk-1"}], "a delta was delivered after Stop"
    assert pulled == [1], "Stop must prevent reading another event"
    assert closed == [True], "the response was not closed"
    assert len(calls) == 1


def test_sse_drains_a_cancelled_stream_when_the_probe_says_so(monkeypatch):
    """A metered session reads an abandoned stream to its terminal usage.

    The probe's ``abort_stream=False`` keeps the read going after Stop: the
    deltas are discarded upstream, the terminal usage event still arrives,
    and the team ledger is charged for a call the provider billed.
    """
    closed = []

    class _Stream:
        def __iter__(self):
            for n in range(1, 4):
                yield f'data: {{"delta":"chunk-{n}"}}\n'.encode()
                yield b"\n"
            yield b'data: {"usage":{"prompt_tokens":9,"completion_tokens":3}}\n'
            yield b"\n"

        def close(self):
            closed.append(True)

    monkeypatch.setattr("openai4s.llm.transport._urlopen", lambda *a, **k: _Stream())

    class _Probe:
        abort_stream = False

        def __call__(self):
            return bool(seen)  # Stop lands after the first event, not before send

    seen = []
    post_sse(
        "https://x.invalid",
        {},
        {},
        5,
        seen.append,
        should_cancel=_Probe(),
        sleep=_Recorder(),
    )
    assert seen[-1] == {"usage": {"prompt_tokens": 9, "completion_tokens": 3}}
    assert len(seen) == 4
    assert closed == [True]


# --------------------------------------------------------------------------
# the configurable retry policy (OPENAI4S_LLM_MAX_RETRIES / _RETRY_BUDGET /
# _RETRY_MAX_DELAY) and the rate-limit backoff shape
# --------------------------------------------------------------------------


def _jitter_ranges(monkeypatch):
    ranges = []

    def jitter(low, high):
        ranges.append((low, high))
        return (low + high) / 2.0

    monkeypatch.setattr("openai4s.llm.transport.random.uniform", jitter)
    return ranges


@pytest.mark.parametrize(
    ("body", "headers"),
    [
        # A relay's RPM limit usually carries no provider code at all.
        (b"{}", {}),
        (b'{"error":{"code":"rate_limit_exceeded"}}', {}),
        # ``Retry-After: 0`` on a 429 is not a promise the window reopened.
        (b"{}", {"Retry-After": "0"}),
    ],
)
def test_a_plain_429_backs_off_like_a_rate_limit_not_a_blip(monkeypatch, body, headers):
    """A 429 used to get the 5xx full-jitter windows [0, 0.5] then [0, 1]:
    three sends inside about a second, all inside the same RPM window, and
    the turn failed. It now waits the burst protector's [2, 4], [4, 8]."""
    attempts = []

    def urlopen(*a, **k):
        attempts.append(1)
        if len(attempts) < 3:
            raise _http_error(429, body, dict(headers))
        return _Resp(b"{}")

    monkeypatch.setattr("openai4s.llm.transport._urlopen", urlopen)
    ranges = _jitter_ranges(monkeypatch)
    sleeper = _Recorder()

    post_json("https://x.invalid", {}, {}, 5, sleep=sleeper)

    assert ranges == [(2.0, 4.0), (4.0, 8.0)]
    assert sleeper.slept == [3.0, 6.0]


def test_a_5xx_keeps_the_fast_full_jitter_backoff(monkeypatch):
    """The slow windows are for rate limits only; a 503 blip still retries
    within a second, as before."""
    attempts = []

    def urlopen(*a, **k):
        attempts.append(1)
        if len(attempts) < 3:
            raise _http_error(503)
        return _Resp(b"{}")

    monkeypatch.setattr("openai4s.llm.transport._urlopen", urlopen)
    ranges = _jitter_ranges(monkeypatch)

    post_json("https://x.invalid", {}, {}, 5, sleep=_Recorder())

    assert ranges == [(0, 0.5), (0, 1.0)]


def test_the_per_wait_cap_bounds_computed_backoff(monkeypatch):
    from openai4s.llm.transport import CallState

    attempts = []

    def urlopen(*a, **k):
        attempts.append(1)
        if len(attempts) < 4:
            raise _http_error(429)
        return _Resp(b"{}")

    monkeypatch.setattr("openai4s.llm.transport._urlopen", urlopen)
    ranges = _jitter_ranges(monkeypatch)
    state = CallState(max_attempts=4, retry_budget=100, max_delay=3)

    post_json("https://x.invalid", {}, {}, 5, sleep=_Recorder(), call_state=state)

    assert ranges == [(1.5, 3.0), (1.5, 3.0), (1.5, 3.0)]


def test_the_per_wait_cap_never_shortens_a_retry_after(monkeypatch):
    """Re-sending before the server's named time only spends an attempt
    inside the same window; the budget, not the cap, decides."""
    from openai4s.llm.transport import CallState

    attempts = []

    def urlopen(*a, **k):
        attempts.append(1)
        if len(attempts) == 1:
            raise _http_error(429, b"{}", {"Retry-After": "20"})
        return _Resp(b"{}")

    monkeypatch.setattr("openai4s.llm.transport._urlopen", urlopen)
    sleeper = _Recorder()
    state = CallState(retry_budget=60, max_delay=1)

    post_json("https://x.invalid", {}, {}, 5, sleep=sleeper, call_state=state)

    assert sleeper.slept == [20.0]


def test_an_unset_parameter_defers_to_the_calls_configured_policy(monkeypatch):
    """``post_json``'s own defaults used to be 3 sends / 30 s and were min()-ed
    with the call's state, so a configured 6 retries or a 120 s budget was
    silently clamped back to the old values."""
    from openai4s.llm.transport import CallState

    calls = []

    def urlopen(*a, **k):
        calls.append(1)
        raise _http_error(429, b"{}", {"Retry-After": "40"})

    monkeypatch.setattr("openai4s.llm.transport._urlopen", urlopen)
    sleeper = _Recorder()
    state = CallState(max_attempts=4, retry_budget=120)

    with pytest.raises(TransportError) as raised:
        post_json("https://x.invalid", {}, {}, 5, sleep=sleeper, call_state=state)

    assert len(calls) == 4
    assert sleeper.slept == [40.0, 40.0, 40.0]
    assert "budget" not in str(raised.value)
    assert llm_failure_code(raised.value) == "llm_rate_limited"


def test_an_explicit_parameter_still_caps_one_invocation(monkeypatch):
    """The providers' compatibility POST passes ``max_attempts=1`` against a
    shared state with sends left; it must stay one send."""
    from openai4s.llm.transport import CallState

    calls = []

    def urlopen(*a, **k):
        calls.append(1)
        raise _http_error(503, b"{}", {"Retry-After": "0"})

    monkeypatch.setattr("openai4s.llm.transport._urlopen", urlopen)
    state = CallState(max_attempts=6)

    with pytest.raises(TransportError):
        post_json(
            "https://x.invalid",
            {},
            {},
            5,
            max_attempts=1,
            sleep=_Recorder(),
            call_state=state,
        )

    assert len(calls) == 1
    assert state.max_attempts == 6, "the local cap must not shrink the call"


def test_a_wait_that_cannot_fit_the_deadline_fails_now_as_a_rate_limit(
    monkeypatch,
):
    """It used to sleep out the whole remaining deadline and then report
    ``llm_deadline_exceeded``: a long wait that ended hiding the real cause."""
    from openai4s.llm.transport import CallState

    calls = []

    def urlopen(*a, **k):
        calls.append(1)
        raise _http_error(429, b"{}", {"Retry-After": "120"})

    monkeypatch.setattr("openai4s.llm.transport._urlopen", urlopen)
    sleeper = _Recorder()
    state = CallState(retry_budget=600, total_timeout_s=60)

    with pytest.raises(TransportError) as raised:
        post_json("https://x.invalid", {}, {}, 5, sleep=sleeper, call_state=state)

    assert len(calls) == 1
    assert sleeper.slept == []
    assert llm_failure_code(raised.value) == "llm_rate_limited"
    assert "total timeout" in str(raised.value)
    assert raised.value.retry_after == 120


def test_call_state_from_config_reads_the_policy_and_tolerates_duck_types():
    from openai4s.config import LLMConfig
    from openai4s.llm.transport import (
        DEFAULT_MAX_ATTEMPTS,
        DEFAULT_MAX_BACKOFF,
        DEFAULT_RETRY_BUDGET,
        CallState,
    )

    cfg = LLMConfig(
        provider="deepseek",
        total_timeout_s=900,
        max_retries=6,
        retry_budget_s=180,
        retry_max_delay_s=60,
    )
    state = CallState.from_config(cfg)
    assert (state.max_attempts, state.retry_budget, state.max_delay) == (7, 180, 60)
    assert state.total_timeout_s == 900

    # Retrying is off, but the ceiling keeps room for the one compatibility
    # request a stream refused outright may make.
    zero = CallState.from_config(LLMConfig(provider="deepseek", max_retries=0))
    assert (zero.max_attempts, zero.max_retries) == (2, 0)

    # The Agent runtime and tests hand over configs without these fields.
    bare = CallState.from_config(object())
    assert (bare.max_attempts, bare.retry_budget, bare.max_delay) == (
        DEFAULT_MAX_ATTEMPTS,
        DEFAULT_RETRY_BUDGET,
        DEFAULT_MAX_BACKOFF,
    )


@pytest.mark.parametrize(
    ("state_kwargs", "headers", "outcome", "sends"),
    [
        # Retrying disabled: one send, and the error must say so.
        ({"max_attempts": 2, "max_retries": 0}, {}, "not_retried", 1),
        # A relay asking for 45 s against the default 30 s budget.
        ({}, {"Retry-After": "45"}, "budget", 1),
        # A wait that cannot fit what is left of the total timeout.
        (
            {"retry_budget": 600, "total_timeout_s": 20},
            {"Retry-After": "30"},
            "deadline",
            1,
        ),
        # The ceiling ran out after real retries.
        ({}, {"Retry-After": "1"}, "retried", 3),
    ],
)
def test_the_error_records_how_the_retry_policy_ended_the_call(
    monkeypatch, state_kwargs, headers, outcome, sends
):
    """The gateway told users "retries were attempted" after a single send;
    it can only stop doing that if the transport records what happened."""
    from openai4s.llm.models import llm_retry_outcome
    from openai4s.llm.transport import CallState

    calls = []

    def urlopen(*a, **k):
        calls.append(1)
        raise _http_error(429, b"{}", dict(headers))

    monkeypatch.setattr("openai4s.llm.transport._urlopen", urlopen)
    monkeypatch.setattr("openai4s.llm.transport.random.uniform", lambda a, b: b)

    with pytest.raises(TransportError) as raised:
        post_json(
            "https://x.invalid",
            {},
            {},
            5,
            sleep=_Recorder(),
            call_state=CallState(**state_kwargs),
        )

    assert len(calls) == sends
    assert llm_retry_outcome(raised.value) == outcome
    assert llm_failure_code(raised.value) == "llm_rate_limited"
    assert raised.value.retries_attempted == sends - 1


def test_a_zero_budget_means_do_not_wait(monkeypatch):
    """0 is a documented value ("fail fast"), not "unset": it must reach the
    call as 0 rather than fall back to the 30 s default."""
    from openai4s.config import LLMConfig
    from openai4s.llm.models import llm_retry_outcome
    from openai4s.llm.transport import CallState

    calls = []

    def urlopen(*a, **k):
        calls.append(1)
        raise _http_error(429, b"{}", {"Retry-After": "1"})

    monkeypatch.setattr("openai4s.llm.transport._urlopen", urlopen)
    sleeper = _Recorder()
    state = CallState.from_config(LLMConfig(provider="deepseek", retry_budget_s=0))
    assert state.retry_budget == 0

    with pytest.raises(TransportError) as raised:
        post_json("https://x.invalid", {}, {}, 5, sleep=sleeper, call_state=state)

    assert len(calls) == 1 and sleeper.slept == []
    assert llm_retry_outcome(raised.value) == "budget"


def test_an_explicit_zero_budget_is_not_replaced_by_the_calls_budget(monkeypatch):
    """``is None``, never ``or``: an explicit 0.0 must not read as "unset"."""
    from openai4s.llm.transport import CallState

    calls = []

    def urlopen(*a, **k):
        calls.append(1)
        raise _http_error(429, b"{}", {"Retry-After": "1"})

    monkeypatch.setattr("openai4s.llm.transport._urlopen", urlopen)
    sleeper = _Recorder()

    with pytest.raises(TransportError) as raised:
        post_json(
            "https://x.invalid",
            {},
            {},
            5,
            retry_budget=0.0,
            sleep=sleeper,
            call_state=CallState(retry_budget=60),
        )

    assert len(calls) == 1 and sleeper.slept == []
    assert "retry budget" in str(raised.value)


def test_a_5xx_retry_after_zero_is_still_an_immediate_retry(monkeypatch):
    """Only a rate limit treats ``Retry-After: 0`` as absent."""
    attempts = []

    def urlopen(*a, **k):
        attempts.append(1)
        if len(attempts) < 3:
            raise _http_error(503, b"{}", {"Retry-After": "0"})
        return _Resp(b"{}")

    def no_jitter(*_args):
        raise AssertionError("a 5xx Retry-After: 0 must not be replaced by jitter")

    monkeypatch.setattr("openai4s.llm.transport._urlopen", urlopen)
    monkeypatch.setattr("openai4s.llm.transport.random.uniform", no_jitter)
    sleeper = _Recorder()

    post_json("https://x.invalid", {}, {}, 5, sleep=sleeper)

    assert sleeper.slept == [0.0, 0.0]


@pytest.mark.parametrize("value", [True, False, -1, 21, 2.0, "2", None])
def test_a_malformed_retry_count_keeps_the_default_ceiling(value):
    """Injected adapters reach the quota bound and the transport through the
    same conversion; neither may invent a policy from a bool or a string."""
    from openai4s.llm.transport import DEFAULT_MAX_ATTEMPTS, max_attempts_for_retries

    assert max_attempts_for_retries(value) == DEFAULT_MAX_ATTEMPTS


# --------------------------------------------------------------------------
# what the user has to do about it (usability review FR-1)
# --------------------------------------------------------------------------


def _kinded(status=None, error_code=None, cls=TransportError):
    return cls("upstream said something", status=status, error_code=error_code)


@pytest.mark.parametrize(
    ("exc", "kind"),
    [
        (MissingCredentialError("no API key configured"), "llm_no_credential"),
        (_kinded(401), "llm_authentication_failed"),
        (_kinded(403), "llm_access_denied"),
        (_kinded(400, "invalid_api_key"), "llm_auth_rejected"),
        (_kinded(402), "llm_quota_exhausted"),
        # A provider that answers 429 for an empty account: waiting will not
        # help, so it must not read as a rate limit.
        (_kinded(429, "insufficient_quota"), "llm_quota_exhausted"),
        (_kinded(404), "llm_request_target_not_found"),
        (_kinded(404, "model_not_found"), "llm_model_unavailable"),
        (_kinded(400, "model_not_found"), "llm_model_not_found"),
        (_kinded(None), "llm_network"),
        # The vocabulary `llm_failure_code` already had is passed through.
        (_kinded(429), "llm_rate_limited"),
        (_kinded(None, cls=LLMDeadlineExceeded), "llm_deadline_exceeded"),
        (_kinded(None, cls=StreamTimeoutError), "llm_stream_timeout"),
        # No claim: these keep the generic message.
        (_kinded(500), None),
        (_kinded(400, "an entire sentence a proxy put in the code field"), None),
        (LLMError("LLM response contained invalid JSON"), None),
        (ValueError("not an LLM failure at all"), None),
    ],
)
def test_a_failed_call_is_classified_by_what_fixes_it(exc, kind):
    from openai4s.llm.models import llm_error_kind

    assert llm_error_kind(exc) == kind


def test_the_retry_vocabulary_did_not_grow():
    """`llm_failure_code` also feeds retry records and the recovery ledger; the
    setup kinds are new words only on the surface that tells the user."""
    assert llm_failure_code(MissingCredentialError("no key")) is None
    assert llm_failure_code(_kinded(401)) is None
    assert llm_failure_code(_kinded(404)) is None
    assert llm_failure_code(_kinded(None)) is None


@pytest.mark.parametrize(
    ("exc", "needle"),
    [
        (MissingCredentialError("no key"), "Settings → Models"),
        (_kinded(401), "did not accept the credentials"),
        (_kinded(402), "out of quota"),
        (_kinded(404), "found nothing at the requested address"),
        (_kinded(None), "could not be reached"),
    ],
)
def test_each_setup_failure_says_what_to_do_in_both_languages(exc, needle):
    from openai4s.llm.models import llm_setup_message

    english = llm_setup_message(exc, zh=False)
    chinese = llm_setup_message(exc, zh=True)

    assert needle in english
    assert "设置 → 模型" in chinese or "服务商" in chinese
    assert english != chinese
    # Author-written only: nothing of the exception's own text.
    assert "upstream said something" not in english + chinese
    assert "no key" not in english + chinese


def test_failures_that_are_not_fixed_in_settings_get_no_setup_message():
    from openai4s.llm.models import llm_setup_message

    assert llm_setup_message(_kinded(429), zh=False) is None
    assert llm_setup_message(_kinded(500), zh=False) is None
    assert llm_setup_message(LLMError("bad json"), zh=True) is None


def test_a_lost_connection_says_to_try_again_before_the_settings():
    """M-37: a passing network drop was answered with a pointer to the base
    URL (earlier, to OPENAI4S_LLM_BASE_URL and a Network switch). Sending
    again comes first; the settings are for a failure that keeps happening."""
    from openai4s.llm.models import llm_setup_message

    english = llm_setup_message(_kinded(None), zh=False)
    chinese = llm_setup_message(_kinded(None), zh=True)

    assert english.index("send the message again") < english.index("base URL")
    assert "If it keeps failing" in english
    assert chinese.index("稍后重新发送") < chinese.index("设置 → 模型")
    for text in (english, chinese):
        assert (
            "OPENAI4S_" not in text and "Network" not in text and "网络开关" not in text
        )


def test_a_tls_failure_behind_the_connection_error_is_named():
    import ssl

    from openai4s.llm.models import llm_setup_message

    failure = ssl.SSLCertVerificationError(1, "certificate verify failed")
    failure.verify_code = 19
    failure.verify_message = "self-signed certificate in certificate chain"
    try:
        try:
            raise urllib.error.URLError(failure)
        except urllib.error.URLError as inner:
            raise TransportError("LLM connection error: opaque") from inner
    except TransportError as outer:
        english = llm_setup_message(outer, zh=False)
        chinese = llm_setup_message(outer, zh=True)

    assert "self-signed certificate in certificate chain" in english
    assert "SSL_CERT_FILE" in english and "SSL_CERT_FILE" in chinese
    assert "opaque" not in english
    # A certificate does not get better by sending again.
    assert "passing network problem" not in english
    assert "重新发送" not in chinese


# --------------------------------------------------------------------------
# NV-05: a model failure with a fix in Settings names exactly which one
# --------------------------------------------------------------------------
#
# Driven through the real transport (`_urlopen` is its documented open seam),
# so the error the classifier reads is the one a provider answer produces.
# The synthetic secret below is deliberately not credential-shaped: it only
# has to be recognisable if any of it leaked.

_NV05_SECRET = "nv05-private-upstream-marker-7f3e"
_NV05_KINDS = (
    "llm_authentication_failed",
    "llm_access_denied",
    "llm_model_unavailable",
    "llm_request_target_not_found",
    "llm_endpoint_unreachable",
)


def _failing_post(monkeypatch, failure, **kwargs):
    """Every attempt fails with ``failure``; returns (error, attempts)."""
    attempts = []

    def urlopen(*_a, **_k):
        attempts.append(1)
        raise failure() if callable(failure) else failure

    monkeypatch.setattr("openai4s.llm.transport._urlopen", urlopen)
    with pytest.raises(TransportError) as caught:
        post_json("https://x.invalid/v1", {}, {}, 5, sleep=_Recorder(), **kwargs)
    return caught.value, len(attempts)


def _http(code, body, headers=None):
    return lambda: _http_error(code, body.encode("utf-8"), headers)


@pytest.mark.parametrize(
    ("status", "body", "kind"),
    [
        (
            401,
            '{"error":{"code":"invalid_api_key","message":"%s"}}',
            "llm_authentication_failed",
        ),
        (403, '{"error":{"message":"%s"}}', "llm_access_denied"),
        (
            404,
            '{"error":{"code":"model_not_found","message":"%s"}}',
            "llm_model_unavailable",
        ),
        # Any other 404 -- another provider code, a proxy's page, no body --
        # says only that the target was not found: endpoint and model id.
        (
            404,
            '{"error":{"code":"not_found_error","message":"%s"}}',
            "llm_request_target_not_found",
        ),
        (404, "<html><body>%s</body></html>", "llm_request_target_not_found"),
        (404, "", "llm_request_target_not_found"),
        # An exact allowlist: a code that only starts like the listed one is not it.
        (
            404,
            '{"error":{"code":"model_not_found %s"}}',
            "llm_request_target_not_found",
        ),
    ],
    ids=[
        "401",
        "403",
        "404-model",
        "404-other-code",
        "404-html",
        "404-empty",
        "404-prose-code",
    ],
)
def test_an_http_answer_is_classified_by_its_status_and_listed_code(
    monkeypatch, status, body, kind
):
    from openai4s.llm.models import llm_error_kind

    text = body % _NV05_SECRET if "%s" in body else body
    error, attempts = _failing_post(
        monkeypatch,
        _http(status, text, {"www-authenticate": f"Bearer realm={_NV05_SECRET}"}),
    )
    assert llm_error_kind(error) == kind
    # The retry boundary is unchanged: none of these is replayed.
    assert error.retryable is False
    assert attempts == 1
    assert error.endpoint_unreachable is False
    assert error.output_committed is False


@pytest.mark.parametrize(
    "reason",
    [
        ConnectionRefusedError(61, "Connection refused"),
        socket.gaierror(8, "nodename nor servname provided"),
    ],
    ids=["refused", "unknown-host"],
)
def test_a_pre_send_refusal_or_dns_failure_is_an_unreachable_endpoint(
    monkeypatch, reason
):
    from openai4s.llm.models import llm_error_kind
    from openai4s.llm.transport import DEFAULT_MAX_ATTEMPTS

    error, attempts = _failing_post(monkeypatch, urllib.error.URLError(reason))
    assert error.endpoint_unreachable is True
    assert llm_error_kind(error) == "llm_endpoint_unreachable"
    # Still replayable exactly as before: the fact names a cause, not a policy.
    assert error.retryable is True
    assert attempts == DEFAULT_MAX_ATTEMPTS


def test_a_connect_timeout_is_not_claimed_as_an_unreachable_endpoint(monkeypatch):
    """A slow network or a dropping firewall looks the same as a dead host."""
    from openai4s.llm.models import llm_error_kind

    error, _attempts = _failing_post(
        monkeypatch, urllib.error.URLError(TimeoutError(60, "Operation timed out"))
    )
    assert error.retryable is True
    assert error.endpoint_unreachable is False
    assert llm_error_kind(error) == "llm_network"


def test_a_refusal_after_this_call_already_sent_is_not_claimed_either():
    """`sent` is the logical call's latch: once a byte left, nothing proves the
    endpoint is absent, so neither the retry nor the cause is claimed."""
    from openai4s.llm.models import llm_error_kind
    from openai4s.llm.transport import _url_error

    error = _url_error(
        urllib.error.URLError(ConnectionRefusedError(61, "refused")),
        provider="p",
        operation="post_json",
        sent=True,
    )
    assert error.retryable is False
    assert error.endpoint_unreachable is False
    assert llm_error_kind(error) == "llm_network"


def test_a_reset_after_the_request_was_written_stays_a_network_failure(monkeypatch):
    from openai4s.llm.models import llm_error_kind

    error, attempts = _failing_post(
        monkeypatch, ConnectionResetError("connection reset by peer")
    )
    assert attempts == 1
    assert error.endpoint_unreachable is False
    assert llm_error_kind(error) == "llm_network"


def test_a_real_refused_loopback_connection_is_an_unreachable_endpoint():
    """The real urllib path, through the deadline watchdog: a closed loopback
    port refuses at connect, so no request byte was written."""
    from openai4s.llm.models import llm_error_kind

    probe = socket.socket()
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
    probe.close()
    with pytest.raises(TransportError) as caught:
        post_json(
            f"http://127.0.0.1:{port}/v1/chat/completions",
            {},
            {},
            5,
            max_attempts=1,
            sleep=_Recorder(),
        )
    assert caught.value.endpoint_unreachable is True
    assert llm_error_kind(caught.value) == "llm_endpoint_unreachable"


def test_giving_up_on_the_retry_budget_keeps_the_fact(monkeypatch):
    from openai4s.llm.models import llm_error_kind

    monkeypatch.setattr("openai4s.llm.transport.random.uniform", lambda _a, b: b)
    error, attempts = _failing_post(
        monkeypatch,
        urllib.error.URLError(ConnectionRefusedError(61, "refused")),
        retry_budget=0.0,
    )
    assert attempts == 1
    assert error.retry_stop == "budget"
    assert error.endpoint_unreachable is True
    assert llm_error_kind(error) == "llm_endpoint_unreachable"


def test_a_stream_that_already_produced_output_keeps_its_own_code(monkeypatch):
    """Output reached the caller: the committed-output code and veto win, and
    nothing about it reads as a configuration problem."""
    from openai4s.llm.models import StreamReadError, llm_error_kind

    class _Stream:
        def __iter__(self):
            yield b'data: {"delta":"committed"}\n'
            yield b"\n"
            raise ConnectionRefusedError(61, "refused mid-stream")

        def close(self):
            return None

    attempts = []

    def urlopen(*_a, **_k):
        attempts.append(1)
        return _Stream()

    monkeypatch.setattr("openai4s.llm.transport._urlopen", urlopen)
    seen = []
    with pytest.raises(TransportError) as caught:
        post_sse("https://x.invalid", {}, {}, 5, seen.append, sleep=_Recorder())
    assert seen == [{"delta": "committed"}]
    assert isinstance(caught.value, StreamReadError)
    assert caught.value.output_committed is True
    assert caught.value.endpoint_unreachable is False
    assert llm_error_kind(caught.value) == "llm_stream_interrupted"
    assert len(attempts) == 1


@pytest.mark.parametrize(
    "exc",
    [
        _kinded(500),
        # The structured `context_length_exceeded` 400 that sat here moved to
        # the P2-1 sample table below, which drives it through the transport.
        _kinded(409),
        LLMError("LLM response contained invalid JSON"),
    ],
    ids=["500", "409", "bad-json"],
)
def test_an_unknown_upstream_error_makes_no_settings_claim(exc):
    from openai4s.llm.models import llm_error_kind, llm_setup_message

    assert llm_error_kind(exc) is None
    assert llm_setup_message(exc, zh=False) is None


def test_the_new_kinds_stay_out_of_the_retry_vocabulary_and_the_log_dict(
    monkeypatch,
):
    """`llm_failure_code` feeds retry records, the recovery ledger and package
    evidence; the five kinds are words for the person, not for those."""
    from openai4s.llm.models import llm_error_kind

    errors = [
        _kinded(401),
        _kinded(403),
        _kinded(404, "model_not_found"),
        _kinded(404),
    ]
    refused, _attempts = _failing_post(
        monkeypatch, urllib.error.URLError(ConnectionRefusedError(61, "refused"))
    )
    errors.append(refused)
    assert [llm_error_kind(e) for e in errors] == list(_NV05_KINDS)
    assert [llm_failure_code(e) for e in errors] == [None] * 5
    assert "endpoint_unreachable" not in refused.to_dict()


@pytest.mark.parametrize("kind", _NV05_KINDS)
def test_each_new_kind_says_what_to_do_in_both_languages(kind):
    from openai4s.llm.models import _SETUP_MESSAGES

    chinese, english = _SETUP_MESSAGES[kind]
    assert "Settings → Models" in english
    assert "设置 → 模型" in chinese
    assert english.startswith("**") and chinese.startswith("**")
    assert english != chinese


def test_the_new_messages_are_author_written_only(monkeypatch):
    from openai4s.llm.models import llm_setup_message

    error, _attempts = _failing_post(
        monkeypatch,
        _http(
            401,
            '{"error":{"code":"invalid_api_key","message":"%s"}}' % _NV05_SECRET,
            {"x-request-id": _NV05_SECRET},
        ),
    )
    # The evidence is on the error for private diagnostics...
    assert _NV05_SECRET in (error.body or "")
    # ...and none of it is in what the person reads.
    for zh in (False, True):
        message = llm_setup_message(error, zh=zh) or ""
        assert message
        assert _NV05_SECRET not in message
        assert "invalid_api_key" not in message


# --------------------------------------------------------------------------
# P2-1 · Input that overflows the model's context window, as samples
# --------------------------------------------------------------------------
#
# Provenance. Every payload below is synthetic: an unverified shape written
# from each provider's public error format, not captured from a real call. No
# maintainer-supplied redacted payload exists yet. Each row says so in its
# `provenance`. A redacted real body may replace one only with its source
# recorded there: a sample presented as real when it is not is worse than an
# absent one.
#
# Three classes, kept apart because each needs a different next step:
#
# * `input_overflow` -- the provider refused the request before any output
#   because the prompt (history, attachments, tool results) exceeds the
#   model's context window. The same request fails again, and no credential
#   fixes it: the user reduces the input (fewer or smaller attachments, a
#   narrower request) or picks a model with a larger window.
# * `local_response_cap` -- this daemon refused further *output* past its own
#   byte limits (`LLMResponseTooLarge`, `llm_response_too_large`). It is local,
#   and the turn can continue with a narrower step.
# * `generic_400` -- any other rejected request (a bad or unsupported
#   parameter). No claim.
#
# Trigger stages: `http_answer`, the POST answered 4xx before any output (the
# transport is shared, so the row's wire is its body shape); `stream_event`,
# an HTTP-200 stream whose first event is an error, through the real wire
# adapter; `response_read`, the local cap while reading an answer; `reply`, a
# successful reply cut at the *output* token limit, which is not an error.
#
# Reproduced at 9bfefac5, and pinned by the baseline test below:
#
# * No row is recognized as input overflow. A `context_length_exceeded` 400
#   reaches `llm_error_kind` with its exact code and still yields None. The
#   gateway then answers `internal_error` with "Check the model and API key in
#   Settings → Models, then try again": a credential that is fine, and a retry
#   that fails again (tests/test_public_exception_projector.py).
# * Only the OpenAI-shaped HTTP answers (chat completions and Responses) bring
#   a structured overflow signal to the classifier. The Anthropic-shaped answer
#   carries only `invalid_request_error`, the type every bad request has. The
#   Gemini-shaped answer's code is the number 400. An error body over
#   `MAX_ERROR_BYTES` is replaced before its code is read. The OpenAI-chat
#   stream adapter drops a code outside `_STREAM_ERROR_STATUS`, and the
#   Responses adapter drops the failed event's code: both raise a plain
#   `LLMError`.
# * An Anthropic-shaped `error` stream event of an unmapped type becomes a
#   `TransportError` with no status, which `llm_error_kind` reads as
#   `llm_network`: "could not be reached ... send the message again".
#
# Acceptance design for the later change. Its codes, interface, UI and retry
# policy are its own; no code name is proposed here (decisions D8-D10).
#
# 1. Exact structured codes only. A row whose error carries an exact overflow
#    code gets a kind of its own: not None, not `llm_response_too_large`, none
#    of today's credential, endpoint, quota, network or retry kinds, not
#    offered Continue (no `[Stopped turn recovery]` note), never replayed, and
#    distinct from every generic-400 row, which stays None.
# 2. Unrecognized unless structured. A row with no structured signal stays as
#    the baseline records it rather than being matched on prose:
#    `llm_failure_code` forbids prose, proxies put sentences in code fields,
#    and prose can echo prompt text. The provider-independent signal for those
#    wires is a later local pre-send estimate against the window of the
#    session's pinned model, which first needs the context projection to read
#    that window for a cold session (tests/test_model_revision_binding.py).
# 3. The person's sentence names the input size against the model's context
#    window and the two choices (reduce the input, or use a model with a larger
#    window). It does not point at the API key and offers no Continue or resend
#    (tests/test_public_exception_projector.py).
# 4. Unchanged: the retry vocabulary pins above, the local-cap rows'
#    `llm_response_too_large`, and every generic-400 row's None.
#
# Acceptance bar: every P2-1 xfail passes with its marker removed, and every
# baseline row keeps its recorded kind except the structured overflow rows the
# change moves on purpose.

_P21_SYNTHETIC = "synthetic, unverified shape"
_P21_CLASSES = ("input_overflow", "local_response_cap", "generic_400", "not_an_error")
_P21_STAGES = ("http_answer", "stream_event", "response_read", "reply")
_P21_WIRES = ("openai_chat", "openai_responses", "anthropic", "gemini")


class _P21Sample(NamedTuple):
    id: str
    klass: str
    wire: str
    stage: str
    #: A JSON body for `http_answer`/`reply`, an event for `stream_event`, the
    #: capped reader (`json` or `sse`) for `response_read`.
    payload: object
    #: Whether the exact overflow code reaches the classifier today.
    structured: bool
    #: `llm_error_kind` today, at 9bfefac5.
    today: str | None
    provenance: str = _P21_SYNTHETIC


def _p21_openai_error(code, message, *, param="messages"):
    return json.dumps(
        {
            "error": {
                "message": message,
                "type": "invalid_request_error",
                "param": param,
                "code": code,
            }
        }
    )


def _p21_anthropic_error(message):
    return json.dumps(
        {
            "type": "error",
            "error": {"type": "invalid_request_error", "message": message},
        }
    )


def _p21_gemini_error(message):
    return json.dumps(
        {"error": {"code": 400, "message": message, "status": "INVALID_ARGUMENT"}}
    )


_P21_SAMPLES = (
    _P21Sample(
        "openai-chat-http-400-code",
        "input_overflow",
        "openai_chat",
        "http_answer",
        _p21_openai_error(
            "context_length_exceeded",
            "This model's maximum context length is 128000 tokens. However, your "
            "messages resulted in 191000 tokens.",
        ),
        True,
        None,
    ),
    _P21Sample(
        "responses-http-400-code",
        "input_overflow",
        "openai_responses",
        "http_answer",
        _p21_openai_error(
            "context_length_exceeded",
            "Your input exceeds the context window of this model.",
            param="input",
        ),
        True,
        None,
    ),
    _P21Sample(
        "anthropic-http-400-type-only",
        "input_overflow",
        "anthropic",
        "http_answer",
        _p21_anthropic_error("prompt is too long: 213000 tokens > 200000 maximum"),
        False,
        None,
    ),
    _P21Sample(
        "gemini-http-400-numeric-code",
        "input_overflow",
        "gemini",
        "http_answer",
        _p21_gemini_error(
            "The input token count (1100000) exceeds the maximum number of tokens "
            "allowed (1048576)."
        ),
        False,
        None,
    ),
    _P21Sample(
        "openai-chat-http-400-body-over-cap",
        "input_overflow",
        "openai_chat",
        "http_answer",
        _p21_openai_error("context_length_exceeded", "x" * (MAX_ERROR_BYTES + 1)),
        False,
        None,
    ),
    _P21Sample(
        "openai-chat-stream-error-event",
        "input_overflow",
        "openai_chat",
        "stream_event",
        {
            "error": {
                "code": "context_length_exceeded",
                "type": "invalid_request_error",
                "message": "maximum context length exceeded",
            }
        },
        False,
        None,
    ),
    _P21Sample(
        "responses-stream-response-failed",
        "input_overflow",
        "openai_responses",
        "stream_event",
        {
            "type": "response.failed",
            "response": {
                "error": {
                    "code": "context_length_exceeded",
                    "message": "Your input exceeds the context window of this model.",
                }
            },
        },
        False,
        None,
    ),
    _P21Sample(
        "anthropic-stream-error-event",
        "input_overflow",
        "anthropic",
        "stream_event",
        {
            "type": "error",
            "error": {"type": "invalid_request_error", "message": "prompt is too long"},
        },
        False,
        "llm_network",
    ),
    _P21Sample(
        "local-cap-whole-response",
        "local_response_cap",
        "any",
        "response_read",
        "json",
        False,
        "llm_response_too_large",
    ),
    _P21Sample(
        "local-cap-stream-event",
        "local_response_cap",
        "any",
        "response_read",
        "sse",
        False,
        "llm_response_too_large",
    ),
    _P21Sample(
        "openai-chat-http-400-invalid-value",
        "generic_400",
        "openai_chat",
        "http_answer",
        _p21_openai_error(
            "invalid_value", "Invalid value for 'temperature'.", param="temperature"
        ),
        False,
        None,
    ),
    _P21Sample(
        "responses-http-400-unsupported-parameter",
        "generic_400",
        "openai_responses",
        "http_answer",
        _p21_openai_error(
            "unsupported_parameter",
            "Unsupported parameter: 'max_output_tokens'.",
            param="max_output_tokens",
        ),
        False,
        None,
    ),
    _P21Sample(
        "anthropic-http-400-invalid-request",
        "generic_400",
        "anthropic",
        "http_answer",
        _p21_anthropic_error("max_tokens: Field required"),
        False,
        None,
    ),
    _P21Sample(
        "gemini-http-400-invalid-argument",
        "generic_400",
        "gemini",
        "http_answer",
        _p21_gemini_error('Invalid JSON payload received. Unknown name "maxTokens".'),
        False,
        None,
    ),
    _P21Sample(
        "openai-chat-reply-output-limit",
        "not_an_error",
        "openai_chat",
        "reply",
        json.dumps(
            {
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": "partial answer"},
                        "finish_reason": "length",
                    }
                ],
                "usage": {"prompt_tokens": 9, "completion_tokens": 64},
            }
        ),
        False,
        None,
    ),
)
_P21_ERRORS = tuple(sample for sample in _P21_SAMPLES if sample.stage != "reply")

#: The kinds that send the user to a credential, an endpoint, a quota or the
#: network, as `_SETUP_MESSAGES` named them at 9bfefac5, and the retry
#: vocabulary `llm_failure_code` returned. A guard below checks the first is
#: still a subset, so the later change may add its own kind to `_SETUP_MESSAGES`.
_P21_SETTINGS_KINDS = frozenset(
    {
        "llm_no_credential",
        "llm_auth_rejected",
        "llm_quota_exhausted",
        "llm_model_not_found",
        "llm_authentication_failed",
        "llm_access_denied",
        "llm_model_unavailable",
        "llm_request_target_not_found",
        "llm_endpoint_unreachable",
        "llm_network",
    }
)
_P21_RETRY_KINDS = frozenset(
    {
        "llm_deadline_exceeded",
        "llm_response_too_large",
        "llm_stream_timeout",
        "llm_stream_interrupted",
        "llm_request_burst",
        "llm_upstream_overloaded",
        "llm_rate_limited",
    }
)


class _P21Stream:
    """An HTTP-200 event stream: each item is one SSE line."""

    def __init__(self, *lines):
        self.lines = lines

    def __iter__(self):
        yield from self.lines

    def close(self):
        return None


def _p21_sse(url, payload, headers, timeout, on_event):
    """The real `post_sse`, with no waiting and no replay."""
    return post_sse(
        url, payload, headers, timeout, on_event, max_attempts=1, sleep=_Recorder()
    )


def _p21_stream_event(monkeypatch, wire, event):
    """The event through the real transport and the real wire adapter."""
    from openai4s.llm.providers.anthropic import _chat_anthropic_stream
    from openai4s.llm.providers.openai import _chat_openai_stream
    from openai4s.llm.providers.responses import _chat_responses

    attempts = []

    def urlopen(*_a, **_k):
        attempts.append(1)
        return _P21Stream(b"data: " + json.dumps(event).encode() + b"\n", b"\n")

    monkeypatch.setattr("openai4s.llm.transport._urlopen", urlopen)
    cfg = SimpleNamespace(
        provider="p21", timeout_s=5, api_key="test", max_tokens=64, temperature=0
    )
    with pytest.raises(LLMError) as caught:
        if wire == "openai_chat":
            _chat_openai_stream(
                "https://x.invalid/v1/chat/completions",
                {},
                {},
                cfg,
                lambda _delta: None,
                post_sse=_p21_sse,
            )
        elif wire == "openai_responses":
            _chat_responses(
                [{"role": "user", "content": "x"}],
                cfg,
                "https://x.invalid/v1",
                "m",
                64,
                0,
                None,
                None,
                post_sse=_p21_sse,
            )
        else:
            _chat_anthropic_stream(
                "https://x.invalid/v1/messages",
                {},
                {},
                cfg,
                lambda _delta: None,
                post_sse=_p21_sse,
            )
    return caught.value, len(attempts)


def _p21_local_cap(monkeypatch, reader):
    from openai4s.llm import transport

    attempts = []
    if reader == "json":
        monkeypatch.setattr(transport, "MAX_JSON_BYTES", 128)
        body = json.dumps({"choices": ["x" * 1024]}).encode()
    else:
        monkeypatch.setattr(transport, "MAX_SSE_EVENT_BYTES", 128)
        body = b'data: {"delta": "' + b"x" * 512 + b'"}\n'

    def urlopen(*_a, **_k):
        attempts.append(1)
        return _Resp(body) if reader == "json" else _P21Stream(body, b"\n")

    monkeypatch.setattr(transport, "_urlopen", urlopen)
    with pytest.raises(TransportError) as caught:
        if reader == "json":
            post_json("https://x.invalid/v1", {}, {}, 5, sleep=_Recorder())
        else:
            post_sse(
                "https://x.invalid/v1", {}, {}, 5, lambda _e: None, sleep=_Recorder()
            )
    return caught.value, len(attempts)


def _p21_raise(monkeypatch, sample):
    """One sample through the real transport; returns (error, attempts)."""
    if sample.stage == "http_answer":
        return _failing_post(monkeypatch, _http(400, sample.payload))
    if sample.stage == "stream_event":
        return _p21_stream_event(monkeypatch, sample.wire, sample.payload)
    if sample.stage == "response_read":
        return _p21_local_cap(monkeypatch, sample.payload)
    raise AssertionError(f"{sample.id} raises nothing: stage {sample.stage}")


def test_p21_every_sample_is_labelled_and_the_table_covers_each_wire():
    ids = [sample.id for sample in _P21_SAMPLES]
    assert len(ids) == len(set(ids))
    for sample in _P21_SAMPLES:
        assert sample.klass in _P21_CLASSES, sample.id
        assert sample.stage in _P21_STAGES, sample.id
        # Every sample is synthetic until a redacted real one arrives with a
        # recorded source; nothing here may claim to be captured.
        assert sample.provenance == _P21_SYNTHETIC, sample.id
        if sample.structured:
            assert sample.klass == "input_overflow" and sample.stage == "http_answer"
    for klass in ("input_overflow", "generic_400"):
        wires = {
            s.wire
            for s in _P21_SAMPLES
            if s.klass == klass and s.stage == "http_answer"
        }
        assert wires == set(_P21_WIRES), klass
    stream_wires = {s.wire for s in _P21_SAMPLES if s.stage == "stream_event"}
    assert stream_wires == {"openai_chat", "openai_responses", "anthropic"}


def test_p21_the_kinds_named_as_settings_kinds_are_still_settings_kinds():
    from openai4s.llm.models import _SETUP_MESSAGES

    assert _P21_SETTINGS_KINDS <= set(_SETUP_MESSAGES)


@pytest.mark.parametrize("sample", _P21_ERRORS, ids=lambda sample: sample.id)
def test_p21_each_sample_is_classified_as_recorded(monkeypatch, sample):
    """The baseline. A row that changes kind has to change here on purpose."""
    from openai4s.llm.models import llm_error_kind, llm_setup_message

    error, attempts = _p21_raise(monkeypatch, sample)
    assert llm_error_kind(error) == sample.today
    # None of these is replayed: a rejected input fails again, and a local
    # cap is local.
    assert attempts == 1
    assert getattr(error, "retryable", False) is False
    if sample.klass == "input_overflow":
        # Whether the exact code reaches the classifier at all. An adapter
        # that starts passing it through moves its row to `structured`.
        reached = getattr(error, "error_code", None) == "context_length_exceeded"
        assert reached is sample.structured
        assert llm_failure_code(error) is None
    if sample.today is None:
        assert llm_setup_message(error, zh=False) is None


def test_p21_a_reply_cut_at_the_output_limit_is_not_an_error(monkeypatch):
    """Max-output truncation looks like "too long" and is nothing of the kind:
    the reply arrives, marked `length`, and no input was refused."""
    from openai4s.llm.providers.openai import _chat_openai

    sample = next(s for s in _P21_SAMPLES if s.stage == "reply")
    monkeypatch.setattr(
        "openai4s.llm.transport._urlopen",
        lambda *_a, **_k: _Resp(sample.payload.encode()),
    )
    cfg = SimpleNamespace(
        provider="p21", timeout_s=5, api_key="test", max_tokens=64, temperature=0
    )
    reply = _chat_openai(
        [{"role": "user", "content": "x"}],
        cfg,
        "https://x.invalid/v1",
        "m",
        64,
        0,
        None,
        None,
        post_json=post_json,
        post_sse=_p21_sse,
    )
    assert reply["finish_reason"] == "length"
    assert reply["content"] == "partial answer"


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason=(
        "P2-1: a structured context_length_exceeded answer has no input-overflow "
        "kind yet; llm_error_kind returns None"
    ),
)
@pytest.mark.parametrize(
    "sample", [s for s in _P21_SAMPLES if s.structured], ids=lambda sample: sample.id
)
def test_p21_a_structured_input_overflow_has_a_kind_of_its_own(monkeypatch, sample):
    """Acceptance rule 1, by properties rather than by a code name."""
    from openai4s.agent.recovery import recovery_message
    from openai4s.llm.models import llm_error_kind

    error, attempts = _p21_raise(monkeypatch, sample)
    kind = llm_error_kind(error)
    assert kind is not None, "an exact overflow code is still unrecognized"
    assert kind != "llm_response_too_large", "input overflow is not the local cap"
    assert kind not in _P21_SETTINGS_KINDS, "no credential or endpoint fixes it"
    assert kind not in _P21_RETRY_KINDS, "waiting or replaying does not fix it"
    assert (
        recovery_message(kind, progress_reason="same_action") is None
    ), "the same input must not be offered Continue"
    assert error.retryable is False and attempts == 1
    generic = [
        llm_error_kind(_p21_raise(monkeypatch, other)[0])
        for other in _P21_SAMPLES
        if other.klass == "generic_400"
    ]
    assert all(other is None for other in generic) and kind not in generic
