"""Implicit invariants of the LLM client layer, settled as tests.

Each test names the invariant it settles and its class: **P** proven by
exhausting a stated finite domain through the real code, **S** a Hypothesis
search (a search, never a proof), **C** a counterexample, pinned and marked
``xfail(strict=True)`` so the day the code changes the test says so.
``OPENAI4S_INV_DEPTH`` raises the bound of the exhaustive proofs.

| id  | class | domain (size) or counterexample |
|-----|-------|---------------------------------|
| L01 | S + P | S: arbitrary header text parses to ``None`` or a finite delay in [0, ``MAX_RETRY_AFTER_S``] (was C: ``"9" * 309`` raised ``OverflowError``); P: deltas 0..10, the clamp +-1 and all-nines of 1..400 and 5,000 digits are exact or clamped; a 503 with a 309-digit ``Retry-After`` leaves ``post_json`` as a ``TransportError`` that the budget stops |
| L02 | P | every failure script of 5 error kinds whose length is the send ceiling, x 3 retry ceilings x 3 budgets x 2 deadlines x jitter at both ends (9,300 runs) |
| L03 | P | the same scripts, plus a one-shot compatibility loop on the shared state; ``max_attempts_for_retries`` on [-64, 64] and 12 non-int values |
| L04 | P | every byte stream over {a, LF} of length <= 12 x 3 read sizes with the byte limits patched to 3/6/10 (24,573 runs) |
| L05 | P | every script of <= 4 stream steps over 10 step kinds: event, comment, bad JSON, read timeout, reset, cancel, handler bug, handler stop, deadline, oversize line (11,111 runs) |
| L06 | S + P | S: round trip and per-chunk bound for surrogate-free text, and for every ``str`` the buffer carries each lone surrogate as U+FFFD (was C: ``"\\ud83d"`` made ``TextBuffer.put`` raise ``UnicodeEncodeError``); P: ``well_formed_text`` against a reference on 66,430 strings, and a pair split across two deltas is whole in the reply on the 3 streaming wires |
| L07 | S | transcripts of 1-3 turns of 1-2 id-less calls through the real Gemini and OpenAI Chat adapters replay with one ``tool_use`` id per call, and a reply parsed twice for one request keeps its ids (was C: the same id-less call in two turns got the same local id) |
| L08 | P | all four wires keep a batch contiguous when notes arrive after its first result (histories of <= 4 blocks over 7 kinds, 2,801 each), and when a note arrives before its first result, with every note in recorded order (<= 4 blocks over 11 kinds, 16,105 each); was C: OpenAI Chat sent a note between results, and all four sent a note recorded before the first result between call and result |
| L09 | P | every snake_case identifier over {a, b, 2, _} of length <= 7 (segments start with a letter), plus every key literal and keyword in ``openai4s/sdk`` |
| L10 | P | container chains of depth 0..300 in 3 shapes, with and without a sibling scalar; one 100,000-deep chain under the default recursion limit |
| L11 | S + P | S: re-normalising the JSON copy of a normalised usage changes neither the public nor the metered counters, and the public and the metered reading accept and refuse the same counter values (was C: a Claude usage re-normalised folded its cache again, 160 -> 220; ``prompt_tokens=3.0`` was public 3 but metered invalid); P: only a mapping with all 8 normalised keys skips the fold (64 payloads) |
| L12 | P | every attempt script of <= 4 attempts over 7 outcomes through the real ``post_sse`` (2,800 runs) |
| L13 | P | every string of length <= 4 over a 9-letter alphabet, plus every effort in 8 casings with 4 paddings |
"""

from __future__ import annotations

import copy
import http.server
import io
import itertools
import json
import math
import os
import queue
import re
import threading
import urllib.error
from types import SimpleNamespace

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from openai4s.llm import transport
from openai4s.llm.models import (
    LLMError,
    LLMResponseTooLarge,
    ResponseHeaderTimeoutError,
    StreamReadError,
    TransportError,
    parse_retry_after,
)

#: Bound multiplier for the exhaustive proofs; the gate runs depth 0.
_EXTRA = max(0, int(os.environ.get("OPENAI4S_INV_DEPTH", "0") or 0))


# ---------------------------------------------------------------------------
# L01 parse_retry_after is total
# ---------------------------------------------------------------------------


@given(st.text())
@example("9" * 309)
@example("9" * 5000)
@example("-" + "9" * 309)
@example("Fri, 31 Dec 9999 23:59:59 GMT")
@example("Mon, 01 Jan 0001 00:00:00 -0000")
def test_l01_parse_retry_after_returns_none_or_a_finite_non_negative_delay(value):
    """S (a search, not a proof). The header parser is total: ``None`` or a
    finite delay in [0, ``MAX_RETRY_AFTER_S``].

    Searched over arbitrary text. Pinned: the shortest all-nines delta whose
    integer does not fit a float (it used to raise ``OverflowError``), one
    past ``int``'s 4,300-digit limit, its negative, and the two ends of the
    HTTP-date range. The judgment TypeSafe client parses with the same
    function, so the same holds there.
    """
    from openai4s.judgment import typesafe
    from openai4s.llm.models import MAX_RETRY_AFTER_S

    assert typesafe._parse_retry_after is parse_retry_after
    result = parse_retry_after(value, now=1.7e9)
    assert result is None or (
        math.isfinite(result) and 0 <= result <= MAX_RETRY_AFTER_S
    )


def test_l01_a_delay_past_the_clamp_is_clamped_and_one_inside_is_exact():
    """P. Domain: deltas 0..10 and the clamp +-1, a negative delta, and
    all-nines deltas of 1..400 and 5,000 digits. A delta at or under
    ``MAX_RETRY_AFTER_S`` comes back exactly; a longer one comes back as the
    clamp, which is past every retry budget and total timeout (3,600 s at
    most), so the budget still refuses it as it would the true value."""
    from openai4s.llm.models import MAX_RETRY_AFTER_S

    clamp = int(MAX_RETRY_AFTER_S)
    assert MAX_RETRY_AFTER_S > 3600
    for seconds in [*range(11), clamp - 1, clamp]:
        assert parse_retry_after(str(seconds)) == float(seconds)
    assert parse_retry_after(str(clamp + 1)) == MAX_RETRY_AFTER_S
    assert parse_retry_after("-7") == 0.0
    for digits in [*range(1, 401), 5000]:
        expected = min(10**digits - 1, clamp)
        assert parse_retry_after("9" * digits) == float(expected), digits


class _RetryAfterHandler(http.server.BaseHTTPRequestHandler):
    retry_after = "9" * 309

    def do_POST(self):  # noqa: N802 - http.server's hook name
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self.send_response(503)
        self.send_header("Retry-After", self.retry_after)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"{}")

    def log_message(self, *args):  # noqa: D401 - silence the stdlib logger
        pass


@pytest.mark.parametrize("max_attempts", [1, 3])
def test_l01_post_json_fails_only_with_a_typed_transport_error(max_attempts):
    """P. Whatever a provider answers, ``post_json`` fails with a
    ``TransportError``, and the retry budget stays the bound on a long wait.

    A local server on an ephemeral loopback port answers 503 with a 309-digit
    ``Retry-After``. With one send nothing is retried; with three the budget
    refuses the (clamped) wait, so the call gives up after one send without
    sleeping.
    """
    server = http.server.HTTPServer(("127.0.0.1", 0), _RetryAfterHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    slept: list[float] = []
    try:
        with pytest.raises(TransportError) as raised:
            transport.post_json(
                f"http://127.0.0.1:{server.server_port}/v1",
                {"x": 1},
                {"Content-Type": "application/json"},
                5,
                provider="openai",
                max_attempts=max_attempts,
                sleep=slept.append,
            )
    finally:
        server.shutdown()
        server.server_close()
    assert raised.value.status == 503
    assert slept == []
    if max_attempts > 1:
        assert raised.value.retry_stop == "budget"


# ---------------------------------------------------------------------------
# L02 / L03 the retry loop's sleep budget and send ceiling
# ---------------------------------------------------------------------------

#: (status, Retry-After) of one failed send. 429 with no header and with
#: ``Retry-After: 0`` take the rate-limit ladder; 503 takes the plain one or
#: the server's own delay.
_FAILURES = ((429, None), (429, 0.0), (503, None), (503, 2.5), (503, 40.0))


class _Clock:
    """A monotonic clock that only the injected sleep advances."""

    def __init__(self) -> None:
        self.now = 1000.0

    def monotonic(self) -> float:
        return self.now

    def sleep(self, delay: float) -> None:
        self.now += delay


def _retry_run(monkeypatch, script, *, max_retries, budget, total_timeout, jitter_high):
    """Drive the real ``_retry_loop`` through one failure script.

    Returns the shared ``CallState``, the sleeps taken as ``(start, delay,
    error)``, the number of sends, and how the loop ended.
    """
    clock = _Clock()
    monkeypatch.setattr(transport, "time", SimpleNamespace(monotonic=clock.monotonic))
    monkeypatch.setattr(
        transport.random,
        "uniform",
        lambda low, high: high if jitter_high else low,
    )
    cfg = SimpleNamespace(
        max_retries=max_retries,
        retry_budget_s=budget,
        total_timeout_s=total_timeout,
        retry_max_delay_s=8.0,
    )
    state = transport.CallState.from_config(cfg)
    sleeps: list[tuple[float, float, TransportError]] = []
    sends: list[int] = []
    last: list[TransportError] = []

    def attempt():
        index = len(sends)
        sends.append(index)
        status, retry_after = script[index]
        err = TransportError(
            "scripted",
            provider="p",
            operation="chat",
            status=status,
            retryable=True,
            retry_after=retry_after,
        )
        last[:] = [err]
        raise err

    def sleep(delay):
        sleeps.append((clock.now, delay, last[0]))
        clock.sleep(delay)

    outcome = "returned"
    try:
        transport._retry_loop(
            attempt,
            provider="p",
            operation="chat",
            max_attempts=None,
            base_backoff=transport.DEFAULT_BASE_BACKOFF,
            max_backoff=None,
            retry_budget=None,
            sleep=sleep,
            call_state=state,
        )
    except TransportError as err:
        outcome = getattr(err, "retry_stop", None) or "raised"
    return state, sleeps, len(sends), outcome


def _retry_domain():
    """Every failure script whose length is the send ceiling, per policy."""
    retry_counts = (0, 2, 3) + tuple(range(4, 4 + _EXTRA))
    for max_retries in retry_counts:
        ceiling = transport.max_attempts_for_retries(max_retries)
        for script in itertools.product(_FAILURES, repeat=ceiling):
            for budget in (0.0, 3.0, 30.0):
                for total_timeout in (6.0, 900.0):
                    for jitter_high in (False, True):
                        yield script, max_retries, budget, total_timeout, jitter_high


@pytest.fixture
def _quiet_llm_events(monkeypatch):
    monkeypatch.setattr(transport, "llm_event", lambda *args, **kwargs: {})


def test_l02_backoff_sleeps_stay_inside_budget_cap_and_deadline(
    monkeypatch, _quiet_llm_events
):
    """P. Sleeps of one logical call stay inside its budget, cap and deadline.

    Domain: every failure script over 5 kinds (429 with no ``Retry-After``,
    429 with ``Retry-After: 0``, 503 with none, 503 asking 2.5 s, 503 asking
    40 s) whose length is the send ceiling, for retry counts {0, 2, 3},
    budgets {0, 3, 30} s, total timeouts {6, 900} s, and the jitter draw at
    both ends of its interval: 9,300 runs through the real ``_retry_loop``
    and ``_sleep_for`` with a virtual clock. Claims, per run:

    * the sum of sleeps equals ``state.spent`` and is at most the budget;
    * every delay is the server's ``Retry-After`` or lies in [0, cap];
    * no sleep starts so late that it would end at or past the deadline.
    """
    runs = 0
    for script, max_retries, budget, total_timeout, jitter_high in _retry_domain():
        runs += 1
        state, sleeps, _sends, _outcome = _retry_run(
            monkeypatch,
            script,
            max_retries=max_retries,
            budget=budget,
            total_timeout=total_timeout,
            jitter_high=jitter_high,
        )
        case = (script, max_retries, budget, total_timeout, jitter_high)
        spent = 0.0
        for start, delay, err in sleeps:
            spent += delay
            assert delay == err.retry_after or 0.0 <= delay <= 8.0, case
            assert start + delay < state.deadline, case
        assert spent == state.spent, case
        assert state.spent <= budget, case
    assert runs >= 9300


def test_l03_sends_and_retries_never_exceed_their_ceilings(
    monkeypatch, _quiet_llm_events
):
    """P. One logical call sends at most ``max_attempts`` times.

    Domain: the 9,300 runs of L02. Claims: sends <= ``state.max_attempts``
    (which is ``max_attempts_for_retries(max_retries)``), retries <= the
    configured count, and a one-shot compatibility loop run afterwards on the
    same ``CallState`` (as the providers do after a refused stream) adds no
    send beyond the shared ceiling.
    """
    for script, max_retries, budget, total_timeout, jitter_high in _retry_domain():
        state, sleeps, sends, _outcome = _retry_run(
            monkeypatch,
            script,
            max_retries=max_retries,
            budget=budget,
            total_timeout=total_timeout,
            jitter_high=jitter_high,
        )
        case = (script, max_retries, budget, total_timeout, jitter_high)
        assert state.max_attempts == transport.max_attempts_for_retries(max_retries)
        assert sends == state.attempts <= state.max_attempts, case
        assert state.retries == len(sleeps) <= max_retries, case
        extra: list[int] = []

        def compat():
            extra.append(1)
            return {}

        try:
            transport._retry_loop(
                compat,
                provider="p",
                operation="chat",
                max_attempts=1,
                base_backoff=transport.DEFAULT_BASE_BACKOFF,
                max_backoff=None,
                retry_budget=None,
                sleep=lambda delay: None,
                call_state=state,
            )
        except TransportError:
            pass
        assert sends + len(extra) <= state.max_attempts, case


def test_l03_every_retry_setting_allows_at_least_two_sends():
    """P. ``max_attempts_for_retries`` is >= 2 on [-64, 64] and 12 odd values.

    Two sends is the floor that keeps the stream-refused compatibility POST.
    """
    odd = [True, False, None, 2.0, "3", 10**100, -(10**100), math.nan, math.inf]
    for value in [*range(-64, 65), *odd, [], {}, object()]:
        assert transport.max_attempts_for_retries(value) >= 2, value


# ---------------------------------------------------------------------------
# L04 / L05 the SSE reader's byte bounds and its output_committed flag
# ---------------------------------------------------------------------------

_IDLE_EXCHANGE = SimpleNamespace(io_timeout=lambda: 5.0, expired=False)


class _SSEBytes:
    """An SSE body served ``size`` bytes per ``read1``, counting what left."""

    def __init__(self, body: bytes, size: int) -> None:
        self.body = body
        self.size = size
        self.offset = 0
        self.headers: dict[str, str] = {}

    def read1(self, limit: int) -> bytes:
        take = min(limit, self.size)
        chunk = self.body[self.offset : self.offset + take]
        self.offset += len(chunk)
        return chunk

    def close(self) -> None:
        pass


def _lines_with_terminators(body: bytes) -> list[bytes]:
    lines = body.split(b"\n")
    out = [line + b"\n" for line in lines[:-1]]
    if lines[-1]:
        out.append(lines[-1])
    return out


def test_l04_sse_reader_refuses_exactly_the_streams_past_a_byte_bound(monkeypatch):
    """P. ``_consume`` raises ``LLMResponseTooLarge`` iff a bound is exceeded.

    The three bounds are patched to LINE=3, EVENT=6, TOTAL=10 bytes so every
    boundary is reachable. Domain: every byte string over {``a``, ``\\n``} of
    length 0..12 (8,191 bodies) served 1, 2 or 4,096 bytes per read: 24,573
    runs. Claims: the reader raises ``LLMResponseTooLarge`` exactly when some
    line (with its terminator) is longer than LINE, some event (its lines
    and the blank line ending it) is longer than EVENT, or the body is longer
    than TOTAL; it raises nothing else; and it never takes more than TOTAL+1
    bytes from the response.
    """
    line_cap, event_cap, total_cap = 3, 6, 10
    monkeypatch.setattr(transport, "MAX_SSE_LINE_BYTES", line_cap)
    monkeypatch.setattr(transport, "MAX_SSE_EVENT_BYTES", event_cap)
    monkeypatch.setattr(transport, "MAX_SSE_BYTES", total_cap)
    max_len = 12 + 2 * _EXTRA
    runs = 0
    for length in range(max_len + 1):
        for letters in itertools.product(b"a\n", repeat=length):
            body = bytes(letters)
            lines = _lines_with_terminators(body)
            event = 0
            event_over = False
            for line in lines:
                event += len(line)
                event_over = event_over or event > event_cap
                if line.rstrip(b"\r\n") == b"":
                    event = 0
            expected = (
                any(len(line) > line_cap for line in lines)
                or event_over
                or len(body) > total_cap
            )
            for size in (1, 2, 4096):
                runs += 1
                resp = _SSEBytes(body, size)
                raised = None
                try:
                    transport._consume(
                        resp,
                        lambda event: None,
                        provider="p",
                        exchange=_IDLE_EXCHANGE,
                        call_state=transport.CallState(),
                    )
                except LLMResponseTooLarge as err:
                    raised = err
                assert (raised is not None) == expected, (body, size)
                assert resp.offset <= total_cap + 1, (body, size)
    assert runs >= 24573


class _SSESteps:
    """An SSE body driven by a script of steps, one per ``read1``."""

    EVENT = b'data: {"n": 1}\n\n'
    COMMENT = b": keep-alive\n"

    def __init__(self, steps, world) -> None:
        self.steps = list(steps)
        self.world = world
        self.headers: dict[str, str] = {}

    def read1(self, limit: int) -> bytes:
        if not self.steps:
            return b""
        step = self.steps.pop(0)
        world = self.world
        if step == "event":
            return self.EVENT
        if step == "comment":
            return self.COMMENT
        if step == "bad_json":
            return b"data: {oops\n\n"
        if step == "timeout":
            raise TimeoutError("read timed out")
        if step == "reset":
            raise ConnectionResetError("reset by peer")
        if step == "oversize":
            return b"data: " + b"x" * 100 + b"\n"
        if step == "cancel":
            world["cancelled"] = True
        elif step == "handler_bug":
            world["handler"] = "raise"
        elif step == "handler_stop":
            world["handler"] = "stop"
        elif step == "deadline":
            world["state"].deadline = transport.time.monotonic() - 1.0
        return self.COMMENT

    def close(self) -> None:
        pass


_STREAM_STEPS = (
    "event",
    "comment",
    "bad_json",
    "timeout",
    "reset",
    "cancel",
    "handler_bug",
    "handler_stop",
    "deadline",
    "oversize",
)


def test_l05_output_committed_is_exactly_whether_an_event_was_delivered(
    monkeypatch,
):
    """P. Every ``TransportError`` from the SSE reader carries
    ``output_committed`` equal to "an event already reached ``on_event``",
    and a retryable one is never committed.

    Domain: every script of 0..4 steps (11,111 scripts) over 10 step kinds:
    an event, a comment, an event with invalid JSON, a read timeout, a
    connection reset, the caller cancelling, the event handler starting to
    raise, the handler asking to stop, the call deadline passing, and a line
    past the (patched, 64-byte) line bound. Also claimed: nothing but an
    ``LLMError`` ever leaves the reader, so no other failure can be retried.
    """
    monkeypatch.setattr(transport, "MAX_SSE_LINE_BYTES", 64)
    depth = 4 + _EXTRA
    runs = 0
    for length in range(depth + 1):
        for steps in itertools.product(_STREAM_STEPS, repeat=length):
            runs += 1
            state = transport.CallState()
            world = {"cancelled": False, "handler": "ok", "state": state}
            delivered: list[dict] = []

            def on_event(event, world=world, delivered=delivered):
                delivered.append(event)
                if world["handler"] == "raise":
                    raise ValueError("handler bug")
                return world["handler"] == "stop"

            def should_cancel(world=world):
                return world["cancelled"]

            try:
                transport._consume(
                    _SSESteps(steps, world),
                    on_event,
                    provider="p",
                    should_cancel=should_cancel,
                    exchange=_IDLE_EXCHANGE,
                    call_state=state,
                )
            except TransportError as err:
                assert err.output_committed == bool(delivered), steps
                assert not (err.retryable and err.output_committed), steps
            except LLMError:
                pass
    assert runs == sum(10**n for n in range(depth + 1))


# ---------------------------------------------------------------------------
# L06 the provider-thread text buffer
# ---------------------------------------------------------------------------


def _through_buffer(text: str, limit: int) -> tuple[list[str], int]:
    """Put ``text`` from this thread while a second thread drains the buffer."""
    from openai4s.agent.stream_buffer import TextBuffer

    buf = TextBuffer(cancelled=lambda: False, remaining=lambda: 1.0, limit=limit)
    got: list[str] = []
    done = threading.Event()

    def drain() -> None:
        while not (done.is_set() and buf.empty()):
            try:
                got.append(buf.get(0.01))
            except queue.Empty:
                pass

    consumer = threading.Thread(target=drain, daemon=True)
    consumer.start()
    try:
        buf.put(text)
    finally:
        done.set()
        consumer.join(5)
    return got, buf.peak_bytes


@given(text=st.text(max_size=48), limit=st.integers(4, 16))
def test_l06_text_buffer_round_trips_and_bounds_every_chunk(text, limit):
    """S (a search, not a proof). For surrogate-free text, the chunks a
    consumer reads concatenate to the input, each is at most ``limit`` UTF-8
    bytes, and the buffer never holds more than ``limit`` bytes."""
    got, peak = _through_buffer(text, limit)
    assert "".join(got) == text
    assert all(len(chunk.encode("utf-8")) <= limit for chunk in got)
    assert peak <= limit


def _well_formed(text: str) -> str:
    """Reference: each high surrogate followed by a low one is joined into
    its character; every other surrogate becomes U+FFFD."""
    out: list[str] = []
    index = 0
    while index < len(text):
        code = ord(text[index])
        low = ord(text[index + 1]) if index + 1 < len(text) else 0
        if 0xD800 <= code <= 0xDBFF and 0xDC00 <= low <= 0xDFFF:
            out.append(chr(0x10000 + ((code - 0xD800) << 10) + (low - 0xDC00)))
            index += 2
            continue
        out.append("\ufffd" if 0xD800 <= code <= 0xDFFF else text[index])
        index += 1
    return "".join(out)


@given(
    text=st.text(st.characters(exclude_categories=()), max_size=16),
    limit=st.integers(4, 16),
)
@example(text="hi \ud83d", limit=1024)
@example(text="\ud83d\ude00\udc00\ud83d", limit=4)
def test_l06_text_buffer_accepts_every_str_a_provider_can_decode(text, limit):
    """S (a search, not a proof). ``json.loads`` hands a provider adapter a
    lone surrogate when a server splits a pair across two SSE events
    (``"\\ud83d"``); ``TextBuffer.put`` used to raise ``UnicodeEncodeError``
    on it. Over every ``str``, surrogates included, the buffer never raises,
    the chunks read back are the input with each lone surrogate as U+FFFD
    (a pair inside one put joined), and the byte bounds still hold."""
    got, peak = _through_buffer(text, limit)
    assert "".join(got) == _well_formed(text)
    assert all(len(chunk.encode("utf-8")) <= limit for chunk in got)
    assert peak <= limit


def test_l06_well_formed_text_agrees_with_its_reference():
    """P. Domain: every string of length <= 5 over {a, e-acute, U+1F600, and
    the surrogates D800, DBFF, DC00, DFFF, D83D, DE00} (66,430 strings).
    ``well_formed_text`` equals the reference, always encodes as UTF-8, is
    idempotent, and returns surrogate-free text unchanged."""
    from openai4s.llm.models import well_formed_text

    alphabet = "a\u00e9\U0001f600\ud800\udbff\udc00\udfff\ud83d\ude00"
    count = 0
    for length in range(6 + _EXTRA):
        for letters in itertools.product(alphabet, repeat=length):
            text = "".join(letters)
            count += 1
            fixed = well_formed_text(text)
            assert fixed == _well_formed(text), ascii(text)
            fixed.encode("utf-8")
            assert well_formed_text(fixed) == fixed
            if not any(0xD800 <= ord(c) <= 0xDFFF for c in text):
                assert fixed is text
    assert count >= 66430


def _sse_reply(wire: str, text_pieces: list[str], thought_pieces: list[str]):
    """One streamed reply on ``wire``, its text and reasoning cut as given."""
    from openai4s.config import LLMConfig
    from openai4s.llm.providers.anthropic import _chat_anthropic
    from openai4s.llm.providers.openai import _chat_openai
    from openai4s.llm.providers.responses import _chat_responses

    events: list[dict]
    if wire == "openai":
        provider, chat = "chatgpt", _chat_openai
        events = [
            *(
                {"choices": [{"delta": {"reasoning_content": p}}]}
                for p in thought_pieces
            ),
            *({"choices": [{"delta": {"content": p}}]} for p in text_pieces),
            {"choices": [{"delta": {}, "finish_reason": "stop"}]},
        ]
    elif wire == "anthropic":
        provider, chat = "claude", _chat_anthropic
        events = [
            {"type": "message_start", "message": {"usage": {"input_tokens": 1}}},
            {
                "type": "content_block_start",
                "index": 0,
                "content_block": {"type": "thinking", "thinking": ""},
            },
            *(
                {
                    "type": "content_block_delta",
                    "index": 0,
                    "delta": {"type": "thinking_delta", "thinking": p},
                }
                for p in thought_pieces
            ),
            {
                "type": "content_block_start",
                "index": 1,
                "content_block": {"type": "text", "text": ""},
            },
            *(
                {
                    "type": "content_block_delta",
                    "index": 1,
                    "delta": {"type": "text_delta", "text": p},
                }
                for p in text_pieces
            ),
            {"type": "message_delta", "delta": {"stop_reason": "end_turn"}},
            {"type": "message_stop"},
        ]
    else:
        provider, chat = "openai_responses", _chat_responses
        events = [
            *(
                {"type": "response.reasoning_summary_text.delta", "delta": p}
                for p in thought_pieces
            ),
            *({"type": "response.output_text.delta", "delta": p} for p in text_pieces),
            {"type": "response.completed", "response": {"usage": {}}},
        ]

    def post_sse(url, payload, headers, timeout, on_event):
        for event in events:
            if on_event(event):
                return

    def no_blocking(*_args):
        raise AssertionError("the stream opened")

    cfg = LLMConfig(
        provider=provider,
        api_key="test-key",
        base_url="https://provider.invalid/v1",
        model="claude-sonnet-4-5" if wire == "anthropic" else "test-model",
    )
    deltas: list[str] = []
    thought: list[str] = []
    transports = {"post_sse": post_sse}
    if wire != "responses":
        transports["post_json"] = no_blocking
    reply = chat(
        [{"role": "user", "content": "go"}],
        cfg,
        cfg.base_url,
        cfg.model,
        None,
        None,
        None,
        on_delta=deltas.append,
        on_reasoning=thought.append,
        **transports,
    )
    return reply, deltas, thought


@pytest.mark.parametrize("wire", ["openai", "anthropic", "responses"])
def test_l06_a_pair_split_across_stream_events_is_whole_in_the_reply(wire):
    """P. Domain: the three streaming wires x every cut of ``"a" + U+1F600 +
    "b" + lone low surrogate`` (as two UTF-16 halves) into two deltas (6 cuts).
    The reply's text has the pair joined back and the lone half as U+FFFD,
    as its blocking twin would (``json.loads`` of the whole string joins the
    pair); every reasoning piece the listener sees encodes as UTF-8. The text
    deltas themselves reach ``on_delta`` as they came: the turn's
    ``TextBuffer`` makes them well formed (above)."""
    raw = "a\ud83d\ude00b\udc00"
    expected = "a\U0001f600b\ufffd"
    for cut in range(len(raw) + 1):
        pieces = [piece for piece in (raw[:cut], raw[cut:]) if piece]
        reply, deltas, thought = _sse_reply(wire, pieces, pieces)
        assert reply["content"] == expected, (wire, cut)
        assert reply["assistant_message"]["content"] == expected, (wire, cut)
        assert "".join(deltas) == raw, (wire, cut)
        for piece in thought:
            piece.encode("utf-8")
        if wire == "openai":
            assert reply["reasoning"] == expected, cut


# ---------------------------------------------------------------------------
# L07 tool-call ids
# ---------------------------------------------------------------------------

_CALL = st.tuples(
    st.sampled_from(["web_search", "read_file"]), st.sampled_from(["p53", "x"])
)


def _idless_reply(wire: str, history: list[dict], turn) -> dict:
    """The adapter's reply to ``history`` when the provider names its calls
    ``turn`` and sends no wire id for any (Gemini often does not; some
    OpenAI-compatible relays drop them)."""
    from openai4s.config import LLMConfig
    from openai4s.llm.providers.gemini import _chat_gemini
    from openai4s.llm.providers.openai import _chat_openai

    if wire == "gemini":
        parts = [
            {"functionCall": {"name": name, "args": {"q": query}}}
            for name, query in turn
        ]
        body: dict = {
            "candidates": [
                {"content": {"role": "model", "parts": parts}, "finishReason": "STOP"}
            ]
        }
        provider, chat, extra = "gemini", _chat_gemini, {}
    else:
        calls = [
            {
                "type": "function",
                "function": {"name": name, "arguments": json.dumps({"q": query})},
            }
            for name, query in turn
        ]
        message = {"role": "assistant", "content": "", "tool_calls": calls}
        body = {"choices": [{"message": message, "finish_reason": "tool_calls"}]}
        provider, chat = "chatgpt", _chat_openai
        extra = {"post_sse": None}
    cfg = LLMConfig(
        provider=provider,
        api_key="test-key",
        base_url="https://provider.invalid/v1",
        model="test-model",
    )
    return chat(
        history,
        cfg,
        cfg.base_url,
        cfg.model,
        None,
        None,
        None,
        post_json=lambda *_args: json.loads(json.dumps(body)),
        **extra,
    )


@given(
    turns=st.lists(st.lists(_CALL, min_size=1, max_size=2), min_size=1, max_size=3),
    wire=st.sampled_from(["gemini", "openai"]),
)
@example(turns=[[("web_search", "p53")], [("web_search", "p53")]], wire="gemini")
@example(turns=[[("web_search", "p53")], [("web_search", "p53")]], wire="openai")
def test_l07_tool_call_ids_are_unique_across_a_transcript(turns, wire):
    """S (a search, not a proof). Every call in a replayed history has its
    own id, and one reply parsed twice for one request keeps its ids.

    Each turn is one reply, through the real Gemini or OpenAI Chat adapter,
    from a provider that sent no wire ids; the transcript grows as the
    engine grows it (the reply's message, then one result per call) and is
    replayed on the Anthropic wire, which refuses a repeated ``tool_use``
    id. The pinned case is the same search in two turns: it used to get one
    id, hashed from (provider, ordinal, name, arguments) alone.
    """
    from openai4s.llm.messages import _anthropic_messages

    history: list[dict] = [{"role": "user", "content": "q"}]
    for turn in turns:
        reply = _idless_reply(wire, history, turn)
        again = _idless_reply(wire, copy.deepcopy(history), turn)
        assert [c["id"] for c in again["tool_calls"]] == [
            c["id"] for c in reply["tool_calls"]
        ]
        assert all(c["wire_id"] is None for c in reply["tool_calls"])
        history.append(reply["assistant_message"])
        history.extend(
            {"role": "tool", "tool_call_id": c["id"], "name": c["name"], "content": "r"}
            for c in reply["tool_calls"]
        )
    _system, wire_messages = _anthropic_messages(history)
    ids = [
        block["id"]
        for message in wire_messages
        if message["role"] == "assistant"
        for block in message["content"]
        if block["type"] == "tool_use"
    ]
    results = [
        block["tool_use_id"]
        for message in wire_messages
        if message["role"] == "user" and isinstance(message["content"], list)
        for block in message["content"]
        if block["type"] == "tool_result"
    ]
    assert len(ids) == len(set(ids)) == sum(len(turn) for turn in turns), ids
    assert results == ids


# ---------------------------------------------------------------------------
# L08 the four wire assemblers keep a tool batch contiguous
# ---------------------------------------------------------------------------


def _merge(items: list[tuple]) -> list[tuple]:
    """Merge adjacent call items, and adjacent result items, into one each."""
    out: list[tuple] = []
    for kind, ids in items:
        if out and kind in ("calls", "results") and out[-1][0] == kind:
            out[-1] = (kind, out[-1][1] + ids)
        else:
            out.append((kind, ids))
    return out


def _openai_items(history):
    from openai4s.llm.messages import _openai_messages

    items = []
    for message in _openai_messages(history):
        if message["role"] == "tool":
            items.append(("results", [message["tool_call_id"]]))
        elif message.get("tool_calls"):
            items.append(("calls", [call["id"] for call in message["tool_calls"]]))
        else:
            items.append(("other", []))
    return _merge(items)


def _anthropic_items(history):
    from openai4s.llm.messages import _anthropic_messages

    items = []
    for message in _anthropic_messages(history)[1]:
        blocks = message["content"] if isinstance(message["content"], list) else []
        calls = [b["id"] for b in blocks if b.get("type") == "tool_use"]
        results = [b["tool_use_id"] for b in blocks if b.get("type") == "tool_result"]
        if calls:
            items.append(("calls", calls))
        elif results and len(results) == len(blocks):
            items.append(("results", results))
        else:
            items.append(("other", []))
    return items


def _gemini_items(history):
    from openai4s.llm.messages import _gemini_contents

    items = []
    for content in _gemini_contents(history)[1]:
        parts = content["parts"]
        calls = [p["functionCall"]["name"] for p in parts if "functionCall" in p]
        results = [
            p["functionResponse"]["name"] for p in parts if "functionResponse" in p
        ]
        if calls:
            items.append(("calls", calls))
        elif results and len(results) == len(parts):
            items.append(("results", results))
        else:
            items.append(("other", []))
    return items


def _responses_items(history):
    from openai4s.llm.messages import _responses_input

    items = []
    for item in _responses_input(history)[1]:
        if item.get("type") == "function_call":
            items.append(("calls", [item["call_id"]]))
        elif item.get("type") == "function_call_output":
            items.append(("results", [item["call_id"]]))
        else:
            items.append(("other", []))
    return _merge(items)


_WIRES = {
    "openai_chat": _openai_items,
    "anthropic": _anthropic_items,
    "gemini": _gemini_items,
    "responses": _responses_items,
}


def _batch_violations(items: list[tuple]) -> list[int]:
    """Indexes of call items not followed at once by all of their results."""
    bad = []
    for index, (kind, ids) in enumerate(items):
        if kind != "calls":
            continue
        following = items[index + 1] if index + 1 < len(items) else ("other", [])
        if following[0] != "results" or not set(ids) <= set(following[1]):
            bad.append(index)
    return bad


def _history(blocks) -> list[dict]:
    """A canonical history: each batch answered in order, notes inside it.

    A block is ``"user"``, ``"system"``, ``"text"`` or a batch ``(k, gaps)``:
    an assistant message with ``k`` calls, then their ``k`` results, with a
    system note recorded right before result ``g`` for every ``g`` in
    ``gaps``. Gemini answers by name, so every call name is unique too, and
    every system message is numbered so its order can be checked.
    """
    history: list[dict] = []
    serial = itertools.count()
    notes = itertools.count()
    for block in blocks:
        if block == "user":
            history.append({"role": "user", "content": "u"})
        elif block == "system":
            history.append({"role": "system", "content": f"s{next(notes)}"})
        elif block == "text":
            history.append({"role": "assistant", "content": "t"})
        else:
            count, gaps = block
            names = [f"f{next(serial)}" for _ in range(count)]
            calls = [{"id": name, "name": name, "arguments": {}} for name in names]
            history.append({"role": "assistant", "content": "", "tool_calls": calls})
            for position, name in enumerate(names):
                if position in gaps:
                    history.append({"role": "system", "content": f"note{next(notes)}"})
                history.append(
                    {"role": "tool", "tool_call_id": name, "name": name, "content": "r"}
                )
    return history


#: Batches whose notes arrive only after the batch's first result.
_LATE_NOTE_BATCHES = ((1, ()), (2, ()), (2, (1,)), (3, (1, 2)))
_BLOCKS = ("user", "system", "text", *_LATE_NOTE_BATCHES)


def _late_note_histories():
    for length in range(4 + _EXTRA + 1):
        yield from itertools.product(_BLOCKS, repeat=length)


@pytest.mark.parametrize("wire", ["anthropic", "gemini", "responses"])
def test_l08_assemblers_answer_each_batch_before_any_other_content(wire):
    """P. Anthropic, Gemini and Responses put a batch's results right after
    its calls, holding any note recorded between two results until the batch
    is answered.

    Domain: every history of 0..4 blocks over 7 kinds (user, system,
    assistant text, and batches of 1, 2, 2-with-a-note-between and
    3-with-notes-between-each results): 2,801 histories per wire.
    """
    items_of = _WIRES[wire]
    count = 0
    for blocks in _late_note_histories():
        count += 1
        assert _batch_violations(items_of(_history(blocks))) == [], blocks
    assert count >= 2801


def test_l08_openai_chat_answers_each_batch_before_any_other_content():
    """P. The same claim for OpenAI Chat, which used to have no hold (the
    inventory's history -- user, calls a+b, result a, note, result b -- sent
    the note between the two results). The pinned history first, then the
    whole 2,801-history domain."""
    pinned = ("user", (2, (1,)))
    assert _batch_violations(_openai_items(_history(pinned))) == []
    count = 0
    for blocks in _late_note_histories():
        count += 1
        assert _batch_violations(_openai_items(_history(blocks))) == [], blocks
    assert count >= 2801


def _system_texts(wire: str, history: list[dict]) -> list[str]:
    """Every system message the wire sends, in wire order: the leading ones
    as policy, the later ones as timeline notes."""
    from openai4s.llm.messages import (
        _anthropic_messages,
        _gemini_contents,
        _openai_messages,
        _responses_input,
    )

    marker = "[system] "
    if wire == "openai_chat":
        return [
            m["content"] for m in _openai_messages(history) if m["role"] == "system"
        ]
    if wire == "anthropic":
        policy, messages = _anthropic_messages(history)
        timeline = [m["content"] for m in messages if isinstance(m["content"], str)]
    elif wire == "gemini":
        policy, contents = _gemini_contents(history)
        timeline = [
            part.get("text", "") for content in contents for part in content["parts"]
        ]
    else:
        policy, items = _responses_input(history)
        timeline = [
            part.get("text", "")
            for item in items
            if item.get("role") == "user"
            for part in item["content"]
        ]
    leading = policy.split("\n\n") if policy else []
    return leading + [t[len(marker) :] for t in timeline if t.startswith(marker)]


#: Batches with a note before their first result, and with notes after it.
_EARLY_NOTE_BATCHES = ((1, (0,)), (2, (0,)), (2, (0, 1)), (3, (0, 2)))
_ALL_BLOCKS = (*_BLOCKS, *_EARLY_NOTE_BATCHES)


@pytest.mark.parametrize("wire", sorted(_WIRES))
def test_l08_a_note_before_the_first_result_stays_after_the_batch(wire):
    """P. A system note recorded after the assistant's calls and before
    their first result goes out after the batch's last result, and every
    note keeps its recorded order. (All four wires used to send it between
    the calls and their first result: the holds started only once a result
    was pending.)

    Domain: the pinned history, then every history of 0..4 blocks over 11
    kinds (user, system, assistant text, the 4 late-note batches and 4
    batches with a note before the first result): 16,105 histories per wire.
    """
    pinned = ("user", (1, (0,)))
    assert _batch_violations(_WIRES[wire](_history(pinned))) == []
    count = 0
    for length in range(5 + _EXTRA):
        for blocks in itertools.product(_ALL_BLOCKS, repeat=length):
            count += 1
            history = _history(blocks)
            assert _batch_violations(_WIRES[wire](history)) == [], blocks
            recorded = [m["content"] for m in history if m["role"] == "system"]
            assert _system_texts(wire, history) == recorded, blocks
    assert count >= 16105


# ---------------------------------------------------------------------------
# L09 the SDK's top-level key codec
# ---------------------------------------------------------------------------

_SNAKE = re.compile(r"[a-z][a-z0-9]*(?:_[a-z][a-z0-9]*)*")


def _sdk_key_vocabulary() -> set[str]:
    import ast
    from pathlib import Path

    import openai4s.sdk as sdk

    keys: set[str] = set()
    for path in Path(sdk.__file__).parent.glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Dict):
                keys.update(
                    key.value
                    for key in node.keys
                    if isinstance(key, ast.Constant) and isinstance(key.value, str)
                )
            elif isinstance(node, ast.Call):
                keys.update(kw.arg for kw in node.keywords if kw.arg)
    return {key for key in keys if re.fullmatch(r"[a-z_][a-z0-9_]*", key)}


def test_l09_codec_restores_every_snake_case_key():
    """P. ``decode_args(encode_args(...))`` gives back each top-level key.

    Domain: every identifier over {a, b, 2, _} of length <= 7 whose
    underscore-separated segments each start with a letter (3,198 keys),
    plus every snake-looking string key and keyword the SDK's own source
    writes. Keys outside the grammar do not round-trip (``data_2d`` comes
    back ``data2d``, ``x__y`` comes back ``x_y``); none is in the SDK today.
    """
    from openai4s.sdk.host import decode_args, encode_args

    keys = {
        "".join(letters)
        for length in range(1, 8 + _EXTRA)
        for letters in itertools.product("ab2_", repeat=length)
    }
    domain = {key for key in keys if _SNAKE.fullmatch(key)}
    vocabulary = _sdk_key_vocabulary()
    assert len(domain) >= 3198 and "max_tokens" in vocabulary
    for key in sorted(domain | vocabulary):
        assert decode_args(encode_args([{key: 1, "gone": None}, key])) == [
            {key: 1},
            key,
        ], key


# ---------------------------------------------------------------------------
# L10 the JSON nesting guard
# ---------------------------------------------------------------------------


def _chain(depth: int, shape: str, sibling: bool):
    """``depth`` nested containers, built without recursion."""
    value: object = "leaf"
    for level in range(depth):
        kind = shape if shape != "mixed" else ("list" if level % 2 else "dict")
        if kind == "list":
            value = [1, value] if sibling else [value]
        else:
            value = {"a": 1, "b": value} if sibling else {"b": value}
    return value


def test_l10_nesting_guard_counts_containers_exactly():
    """P. ``nests_too_deep(v)`` iff ``v`` nests more than 100 containers.

    Domain: chains of depth 0..300 of lists, dicts and alternating
    dict/list, each with and without a scalar sibling at every level (1,806
    values). Depth counts containers, so 100 nested lists around a scalar
    are allowed and 101 are refused. The same verdict decides whether a tool
    call's arguments survive ``_parse_tool_arguments`` (for dict roots).
    """
    from openai4s.llm.tooling import (
        MAX_JSON_NESTING,
        _parse_tool_arguments,
        nests_too_deep,
    )

    assert MAX_JSON_NESTING == 100
    for depth in range(301 + 100 * _EXTRA):
        for shape in ("list", "dict", "mixed"):
            for sibling in (False, True):
                value = _chain(depth, shape, sibling)
                assert nests_too_deep(value) == (depth > 100), (depth, shape)
                if isinstance(value, dict) and depth <= 400:
                    _raw, parsed, error = _parse_tool_arguments(json.dumps(value))
                    assert (parsed is None) == (depth > 100), (depth, shape)
                    assert (error is not None) == (depth > 100), (depth, shape)


def test_l10_nesting_guard_never_recurses():
    """P. A 100,000-deep chain is judged under the default recursion limit,
    which a recursive walk would exhaust a hundred times over."""
    from openai4s.llm.tooling import nests_too_deep

    assert nests_too_deep(_chain(100_000, "mixed", False)) is True
    assert nests_too_deep([[0]] * 100_000) is False


def test_l10_sse_reader_refuses_an_event_past_the_nesting_bound():
    """P. An SSE event reaches ``on_event`` iff it nests at most 100 levels.

    Domain: dict chains of depth 95..105 as one event each (11 streams).
    """
    for depth in range(95, 106):
        event = json.dumps(_chain(depth, "dict", False)).encode()
        delivered: list[dict] = []
        resp = _SSEBytes(b"data: " + event + b"\n\n", 4096)
        try:
            transport._consume(
                resp,
                delivered.append,
                provider="p",
                exchange=_IDLE_EXCHANGE,
                call_state=transport.CallState(),
            )
        except LLMError as err:
            assert not isinstance(err, TransportError), depth
        assert bool(delivered) == (depth <= 100), depth


# ---------------------------------------------------------------------------
# L11 usage normalisation
# ---------------------------------------------------------------------------

_COUNT = st.integers(0, 10**6)


@given(
    provider=st.sampled_from(["claude", "chatgpt", "ark", "gemini"]),
    raw=st.fixed_dictionaries(
        {"input_tokens": _COUNT, "output_tokens": _COUNT},
        optional={
            "cache_read_input_tokens": _COUNT,
            "cache_creation_input_tokens": _COUNT,
        },
    ),
)
@example(
    provider="claude",
    raw={
        "input_tokens": 100,
        "output_tokens": 20,
        "cache_read_input_tokens": 50,
        "cache_creation_input_tokens": 10,
    },
)
def test_l11_normalising_a_normalised_usage_changes_nothing(provider, raw):
    """S (a search, not a proof). ``normalize_usage`` is idempotent through
    the JSON copy a stored or forwarded usage dict is, and the meter reads
    every counter it measured the first time as the same number (the copy's
    public defaults, such as an absent ``reasoning_tokens`` written as 0,
    cannot be told from measurements and read as measured). The pinned
    Claude usage used to fold its cache into the input a second time
    (160 -> 220)."""
    from openai4s.llm.capabilities import normalize_usage
    from openai4s.llm.usage import measured_usage

    once = normalize_usage(raw, provider)
    again = normalize_usage(json.loads(json.dumps(once)), provider)
    assert dict(again) == dict(once)
    first, second = measured_usage(once), measured_usage(again)
    assert {key: second.get(key) for key in first} == dict(first)


def test_l11_a_raw_claude_usage_still_folds_its_cache():
    """P. The fold is skipped only for a mapping carrying every key
    ``normalize_usage`` writes. Domain: the native Claude usage with each
    subset of the 6 of those keys it lacks added, as 0 (64 payloads): only
    the full set reads as already folded."""
    from openai4s.llm.capabilities import _NORMALIZED_USAGE_KEYS, normalize_usage

    native = {
        "input_tokens": 100,
        "output_tokens": 20,
        "cache_read_input_tokens": 50,
        "cache_creation_input_tokens": 10,
    }
    extra = [key for key in _NORMALIZED_USAGE_KEYS if key not in native]
    count = 0
    for size in range(len(extra) + 1):
        for keys in itertools.combinations(extra, size):
            payload = dict(native)
            payload.update({key: 0 for key in keys})
            count += 1
            folded = normalize_usage(payload, "claude")["input_tokens"]
            assert folded == (100 if len(keys) == len(extra) else 160), keys
    assert count == 2 ** len(extra) == 64


def _exact_reference(value) -> int | None:
    """The counter a value is exactly, written independently of the code:
    a non-negative int, a whole float up to 2**53, or 1..4,300 ASCII digits
    with optional surrounding whitespace."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value >= 0 else None
    if isinstance(value, float):
        whole = math.isfinite(value) and value == math.floor(value)
        return int(value) if whole and 0 <= value <= 2**53 else None
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,4300}", value.strip()):
        return int(value.strip())
    return None


_REFUSED = (
    None,
    False,
    True,
    -1,
    1.5,
    -0.5,
    math.nan,
    math.inf,
    2.0**53 + 2,
    "1.5",
    "+3",
    "-3",
    "1_000",
    "3e2",
    "",
    "x",
    "\u0663",
    "9" * 5000,
    [],
    {},
)


@given(
    prompt=st.one_of(
        _COUNT,
        _COUNT.map(float),
        _COUNT.map(str),
        st.sampled_from(_REFUSED),
        st.floats(),
        st.text(max_size=6),
    ),
    completion=_COUNT,
)
@example(prompt=3.0, completion=1)
@example(prompt="3", completion=1)
@example(prompt=2.0**53, completion=1)
@example(prompt=2.0**53 + 2, completion=1)
def test_l11_public_usage_and_metered_usage_agree(prompt, completion):
    """S (a search, not a proof). The public counters and ``measured_usage``
    accept and refuse the same values: an accepted counter is the same
    number to both, a refused one is the public default 0 and absent from
    the meter. Searched over ints, whole floats, digit strings, any float,
    short text and 20 values a meter must refuse. ``3.0`` and ``"3"`` used to
    be shown and not metered."""
    from openai4s.llm.capabilities import normalize_usage
    from openai4s.llm.usage import measured_usage

    public = normalize_usage(
        {"prompt_tokens": prompt, "completion_tokens": completion}, "chatgpt"
    )
    metered = measured_usage(public)
    for key in ("input_tokens", "output_tokens"):
        if key in metered:
            assert metered[key] == public[key], key
        else:
            assert public[key] == 0, key
    assert metered.get("input_tokens") == _exact_reference(prompt)


# ---------------------------------------------------------------------------
# L12 a streamed call is replayed at most once, never after output
# ---------------------------------------------------------------------------

_ATTEMPT_OUTCOMES = (
    "header_timeout",
    "silent",
    "partial",
    "ok",
    "reset",
    "refused",
    "http_503",
)


class _AttemptResponse:
    """One opened SSE response: its body is decided by the attempt outcome."""

    def __init__(self, outcome: str) -> None:
        self.outcome = outcome
        self.reads = 0
        self.headers: dict[str, str] = {}

    def read1(self, limit: int) -> bytes:
        self.reads += 1
        if self.outcome == "silent":
            raise TimeoutError("idle")
        if self.outcome == "reset":
            raise ConnectionResetError("reset")
        if self.reads == 1:
            return b'data: {"n": 1}\n\n'
        if self.outcome == "partial":
            raise TimeoutError("idle")
        return b""

    def close(self) -> None:
        pass


@pytest.mark.stubbed_backend
def test_l12_stream_replays_at_most_once_and_never_after_output(monkeypatch):
    """P. Through the real ``post_sse`` and ``_retry_loop``, with the network
    open replaced by a scripted one.

    Domain: every script of 4 attempt outcomes (2,401) over 7 outcomes: no
    response headers in time, a stream that opens and stays silent, one
    event then silence, one event then a clean end, a reset before any
    event, a refused connection, and HTTP 503. The call allows 4 sends.
    Claims: no send follows a send whose event reached ``on_event``; a
    header timeout and a silent stream are each followed by at most one
    further send; and there are never more sends than the ceiling.
    """
    from openai4s.http_deadline import ResponseHeaderTimeout

    monkeypatch.setattr(transport, "llm_event", lambda *args, **kwargs: {})
    depth = 4 + _EXTRA
    for script in itertools.product(_ATTEMPT_OUTCOMES, repeat=depth):
        sends: list[str] = []
        delivered_in: list[int] = []

        def fake_urlopen(request, *, timeout, exchange, script=script, sends=sends):
            outcome = script[len(sends)]
            sends.append(outcome)
            if outcome == "header_timeout":
                raise ResponseHeaderTimeout("no response headers")
            if outcome == "refused":
                raise urllib.error.URLError(ConnectionRefusedError("refused"))
            if outcome == "http_503":
                raise urllib.error.HTTPError(
                    request.full_url, 503, "busy", {}, io.BytesIO(b"{}")
                )
            return _AttemptResponse(outcome)

        monkeypatch.setattr(transport, "_urlopen", fake_urlopen)
        state = transport.CallState(max_attempts=depth)
        try:
            transport.post_sse(
                "http://127.0.0.1:9/v1",
                {},
                {},
                5.0,
                lambda event, sends=sends: delivered_in.append(len(sends)),
                provider="p",
                sleep=lambda delay: None,
                call_state=state,
            )
        except LLMError:
            pass
        if delivered_in:
            assert len(sends) == delivered_in[0], script
        for kind in ("header_timeout", "silent"):
            replays = sum(
                1 for index, outcome in enumerate(sends[:-1]) if outcome == kind
            )
            assert replays <= 1, script
        assert len(sends) <= state.max_attempts, script


# ---------------------------------------------------------------------------
# L13 the reasoning-effort normaliser
# ---------------------------------------------------------------------------


def test_l13_normalize_effort_is_idempotent_onto_efforts_or_empty():
    """P. ``normalize_effort`` maps into ``EFFORTS | {""}``, is idempotent,
    and maps every casing of an effort, padded with whitespace, to it.

    Domain: every string of length <= 4 over {l, o, w, h, L, W, space, tab,
    x} (7,381 strings), 6 non-strings, and each of the 3 efforts in every
    casing (88) with 4 paddings.
    """
    from openai4s.llm.reasoning import EFFORTS, normalize_effort

    strings = [
        "".join(letters)
        for length in range(5 + _EXTRA)
        for letters in itertools.product("lowhLW \tx", repeat=length)
    ]
    for value in [*strings, None, 0, False, True, [], 1.5]:
        once = normalize_effort(value)
        assert once in {*EFFORTS, ""}, value
        assert normalize_effort(once) == once, value
    for effort in EFFORTS:
        for upper in itertools.product((False, True), repeat=len(effort)):
            cased = "".join(c.upper() if u else c for c, u in zip(effort, upper))
            for pad in ("", " ", "\t", " \n "):
                assert normalize_effort(pad + cased + pad) == effort
