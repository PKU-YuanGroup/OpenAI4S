"""What a session accepts while a turn is already running.

Three refusals that all used to arrive in the wrong place, or in the wrong
shape, or not at all:

* A message had no text limit. The only bound was `_MAX_JSON_BODY_BYTES` — the
  *session archive* cap, 128 MiB — standing in as a chat-message cap. The
  message is persisted and replayed into every later turn, so an 8 MiB paste
  is eight times the whole context window on its own and the session is
  bricked. Compaction cannot rescue it, because summarising the message means
  sending it.
* A session pinned to a deleted model revision was refused by
  `bind_model_revision` with a 409 — inside the worker thread, after the
  client had already been told the turn was accepted. Over HTTP it arrived as
  **200** with `{"status": "failed", "error": …}`, the same soft-dictionary
  shape six other routes were fixed for.
* A full queue raised `QueueDepthExceeded`, which reached the client as **500
  internal_error**. Nothing failed internally; the user asked for more than the
  cap, and a client that retries 5xx would loop against a queue that cannot
  accept anything until they wait or cancel.

Everything here drives the real handler, because every one of these bugs lived
in the gap between a function that behaved correctly and the route that
reported it.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path

import pytest

from openai4s.config import Config, LLMConfig
from openai4s.server import gateway as gateway_mod
from openai4s.server import local_auth
from openai4s.store import Store
from tests._timing import RENDEZVOUS_TIMEOUT


class _Hub:
    def emitter(self, root_frame_id):
        return lambda event: None

    def broadcast(self, root_frame_id, event):
        return None


class _Client:
    """The real Handler with only its byte sink replaced.

    Calling `SessionRunner.submit_message` directly would have passed against
    every defect above: each one is a mismatch between what the method does and
    what the route reports.
    """

    def __init__(self, tmp_path):
        self.cfg = Config(
            data_dir=tmp_path,
            llm=LLMConfig(provider="deepseek", api_key="test-key"),
            max_turns=1,
        )
        self.runner = gateway_mod.SessionRunner(self.cfg, _Hub())
        self.store = self.runner.store
        self.store.create_project(name="p", description="", context="")
        self.project_id = [p["project_id"] for p in self.store.list_projects()][0]
        self.frame_id = self.runner.create_session(self.project_id)
        self._handler_class = gateway_mod.make_handler(self.cfg, _Hub(), self.runner)
        self._token = local_auth.read_token(tmp_path) or ""

    def post(self, path, body):
        handler = object.__new__(self._handler_class)
        handler._correlation_id = "req-1"
        sent: dict = {}

        def _send(code, payload, ctype, extra=None):
            sent["code"] = code
            sent["body"] = json.loads(payload.decode("utf-8"))

        handler._send = _send
        handler.command = "POST"
        handler.path = f"/api/v1{path}"
        handler.headers = {
            "Content-Length": "0",
            local_auth.TOKEN_HEADER: self._token,
        }
        handler._body = lambda: body
        handler._route("POST")
        return sent["code"], sent["body"]

    def post_method(self, method, path, body):
        handler = object.__new__(self._handler_class)
        handler._correlation_id = "req-1"
        sent: dict = {}

        def _send(code, payload, ctype, extra=None):
            sent["code"] = code
            sent["body"] = json.loads(payload.decode("utf-8"))

        handler._send = _send
        handler.command = method
        handler.path = f"/api/v1{path}"
        handler.headers = {
            "Content-Length": "0",
            local_auth.TOKEN_HEADER: self._token,
        }
        handler._body = lambda: body
        handler._route(method)
        return sent["code"], sent["body"]

    def message(self, text, **extra):
        return self.post(f"/frames/{self.frame_id}/message", {"request": text, **extra})


@pytest.fixture
def client(tmp_path):
    """A real Handler + Store, drained and closed before the test ends.

    `wait:false` accepts a turn and returns; the job keeps running in a daemon
    thread. Tearing the fixture down without draining left those threads
    reaching into a closed Store, which printed
    `sqlite3.ProgrammingError: Cannot operate on a closed database` from
    `_target`/`run_message`/`_persist_outer_failure` -- to stderr, from a
    thread, where pytest counts it as nothing at all. Exit 0 with that in the
    output is not a green run; it is a green run and an unobserved crash.

    So: every accepted job is joined, background exceptions are captured, and
    a test that leaves one behind fails on it rather than printing it.
    """
    import threading as _threading

    background: list = []
    previous_hook = _threading.excepthook

    def hook(args):
        background.append(args)
        previous_hook(args)

    _threading.excepthook = hook
    made = _Client(tmp_path)
    try:
        yield made
    finally:
        deadline = time.monotonic() + 20
        for job in list(getattr(made.runner, "_jobs", {}).values()):
            job.done.wait(max(0.0, deadline - time.monotonic()))
        for job in list(getattr(made.runner, "_jobs", {}).values()):
            thread = getattr(job, "thread", None)
            if thread is not None:
                thread.join(max(0.0, deadline - time.monotonic()))
        try:
            made.runner.close()
        finally:
            _threading.excepthook = previous_hook
        assert (
            not background
        ), "a background thread raised and nothing observed it: " + "; ".join(
            f"{getattr(a, 'exc_type', '?').__name__}: {getattr(a, 'exc_value', '?')}"
            for a in background
        )


# --------------------------------------------------------------------------
# the text budget
# --------------------------------------------------------------------------


def test_a_message_that_would_brick_the_session_is_refused(client):
    """Fixed sizes, not multiples of the constant under test.

    8 MiB is what the old path accepted; 200,000 is the limit. Writing this as
    `MAX_MESSAGE_CHARS + 1` would keep passing if the cap were raised to 128
    MiB, which is the state being fixed.
    """
    status, body = client.message("x" * (8 * 1024 * 1024))
    assert status == 413
    assert body["code"] == "message_too_large"
    assert "8,388,608" in body["error"] and "200,000" in body["error"]


def test_the_refusal_happens_before_anything_is_written_or_queued(client):
    """The point of refusing at admission. Persisting first and refusing after
    would leave the message in the history it was refused for — replayed into
    every later turn, exactly the outcome the cap exists to prevent."""
    client.message("x" * (8 * 1024 * 1024))
    assert client.store.list_messages(client.frame_id) == []
    assert client.runner.executions.snapshot(client.frame_id).get("queue") == []


def test_a_client_that_does_not_wait_is_refused_just_as_loudly(client):
    """`wait=false` answers 202 before the turn runs. If the check lived in the
    worker thread, this caller would be told "accepted" and would never learn
    otherwise."""
    status, body = client.message("x" * (8 * 1024 * 1024), wait=False)
    assert status == 413
    assert body["code"] == "message_too_large"


def test_an_ordinary_long_paste_still_goes_through(client):
    """A limit nobody can reach is not a limit; one that catches real use is a
    bug. 199,000 characters is a very long paste and must be accepted."""
    _state, finish = _hold_the_head(client)
    try:
        status, _body = client.message("x" * 199_000, wait=False)
        assert status == 202
    finally:
        finish()


def test_the_cap_governs_typed_text_and_not_referenced_files(client):
    """`@name` references are expanded inside `run_message`, long after
    admission, and carry their own `MAX_REF_BYTES` budget. If the cap were
    applied to the expanded text instead, eight legitimate references would be
    refused as one oversized message."""
    from openai4s.server import artifact_refs

    assert artifact_refs.MAX_REFS * artifact_refs.MAX_REF_BYTES > (
        gateway_mod.MAX_MESSAGE_CHARS
    ), "a full set of references exceeds the message cap, so the two must be separate"
    _state, finish = _hold_the_head(client)
    try:
        status, _body = client.message("look at @a.csv and @b.csv", wait=False)
        assert status == 202
    finally:
        finish()


# --------------------------------------------------------------------------
# frozen model identity
# --------------------------------------------------------------------------


def test_a_dangling_model_pin_is_a_conflict_not_a_two_hundred(client):
    """The defect this file was opened for. `bind_model_revision` raised 409
    correctly; it ran in the worker thread, so the client saw 200 and a failure
    dictionary — indistinguishable from success to anything checking status."""
    client.store.update_frame(
        client.frame_id, model_profile_id="prof-gone", model_profile_revision=7
    )
    status, body = client.message("continue please")
    assert status == 409
    assert body["code"] == "model_revision_unavailable"


def test_the_identity_is_frozen_when_send_is_pressed(client):
    """Not when the turn reaches the head of the queue. A follow-up typed
    against one configuration must not adopt another because the user changed
    profiles while it waited."""
    client.store.update_frame(
        client.frame_id, model_profile_id="prof-gone", model_profile_revision=7
    )
    status, _body = client.message("queued behind something", wait=False)
    assert status == 409, "the refusal waited for the dequeue instead of the send"


# --------------------------------------------------------------------------
# a full queue
# --------------------------------------------------------------------------


def _hold_the_head(client):
    """Occupy the queue head so an accepted turn stays queued and never runs.

    Every test here is about *admission*. Letting an accepted turn actually
    execute would spawn a real turn thread that outlives the test, write to a
    store the fixture then closes -- which surfaced as an intermittent
    `Cannot operate on a closed database` in whatever test ran next -- and
    attempt a live LLM call from an offline suite.
    """
    state = client.runner._state(client.frame_id, client.project_id)
    ticket = client.runner._queue_execution(
        state, owner="lifecycle", owner_id="hold", reason="test hold"
    )
    running = threading.Event()
    release = threading.Event()

    def _hold():
        with client.runner.executions.admitted(ticket, cancel_event=state.cancel):
            running.set()
            release.wait(30)

    thread = threading.Thread(target=_hold, daemon=True)
    thread.start()
    assert running.wait(5)

    def _finish():
        release.set()
        thread.join(10)
        assert not thread.is_alive()

    return state, _finish


def _fill_the_queue(client):
    state, finish = _hold_the_head(client)
    for index in range(64):
        client.runner._queue_execution(
            state, owner="agent", owner_id=f"j{index}", reason="fill"
        )

    def _finish():
        # No thread waits for these. If the first of them got its turn, closing the
        # session would wait a minute for it to give that up.
        client.runner.executions.drain_queued(client.frame_id, reason="test over")
        finish()

    return _finish


def test_a_full_queue_says_so_instead_of_claiming_a_server_fault(client):
    finish = _fill_the_queue(client)
    try:
        status, body = client.message("one more", wait=False)
        assert (
            status == 429
        ), "500 tells a client to retry something that cannot succeed"
        assert body["code"] == "queue_full"
        assert "cancel a queued one" in body["error"]
    finally:
        finish()


def test_the_cap_is_reached_by_queueing_and_not_by_a_single_message(client):
    """A depth cap that a long message could trip would conflate two different
    limits and give the user the wrong instruction for whichever they hit."""
    finish = _fill_the_queue(client)
    try:
        status, body = client.message("x" * (8 * 1024 * 1024), wait=False)
        # text is checked first, because that refusal is about this message
        # rather than about the queue behind it
        assert status == 413
        assert body["code"] == "message_too_large"
    finally:
        finish()


# --------------------------------------------------------------------------
# pinned annotations are consumed only by a message the server accepted
# --------------------------------------------------------------------------


def _pin(client, *, body="look at this peak"):
    """One open annotation on a real artifact in this session."""
    return client.store.add_annotation(
        root_frame_id=client.frame_id,
        artifact_id="artifact-under-pin",
        artifact_name="plot.png",
        rel_x=0.5,
        rel_y=0.5,
        body=body,
    )["annotation_id"]


def _status(client, annotation_id):
    return (client.store.get_annotation(annotation_id) or {}).get("status")


def test_a_refused_message_does_not_burn_the_pins_it_carried(client):
    """`mark_annotations_sent` ran *before* `submit_message`.

    Every refusal this route can make happens inside `submit_message` -- its
    own docstring says so, and the oversized-text 413 below is one of them --
    so a message that was never accepted had already flipped its pins to
    `sent`. `mark_sent` is one-way (`WHERE status='open'`, and nothing sets it
    back), so the comments were gone for good: not on the turn, because there
    was no turn, and not in the composer either.

    The browser said the opposite in as many words -- "POST failed →
    annotations were never consumed server-side" -- and reconciled against the
    server on that basis, so the UI faithfully reported the loss as success.
    """
    annotation_id = _pin(client)
    assert _status(client, annotation_id) == "open"

    status, _body = client.message(
        "x" * (8 * 1024 * 1024), annotation_ids=[annotation_id]
    )

    assert status == 413, status
    assert _status(client, annotation_id) == "open", (
        "a refused message consumed its pinned comments; they cannot be "
        "reopened, so the user's annotations are lost"
    )


def test_an_accepted_message_still_consumes_them(client):
    """The other half: the fix must not make pins un-consumable, or every turn
    would re-send the same comments forever."""
    annotation_id = _pin(client)

    status, _body = client.message(
        "summarise the figure", annotation_ids=[annotation_id]
    )

    assert status in (200, 202), status
    assert _status(client, annotation_id) == "sent"


# --------------------------------------------------------------------------
# exactly-once admission, not at-most-once
# --------------------------------------------------------------------------


def test_an_already_sent_pin_does_not_re_enter_a_prompt(client):
    """`get_annotation` filtered no status, so a consumed pin came back."""
    annotation_id = _pin(client)
    status, _ = client.message("first", annotation_ids=[annotation_id])
    assert status in (200, 202), status
    assert _status(client, annotation_id) == "sent"

    seen: list = []
    real = client.runner.submit_message

    def spy(frame, project, text, *args, **kwargs):
        # Pins travel as `annos` (SYNC-5 keeps them out of the stored text).
        seen.append(
            text + "".join(str(a.get("body")) for a in kwargs.get("annos") or [])
        )
        return real(frame, project, text, *args, **kwargs)

    client.runner.submit_message = spy  # type: ignore[method-assign]
    try:
        client.message("second", annotation_ids=[annotation_id])
    finally:
        client.runner.submit_message = real  # type: ignore[method-assign]

    assert seen, "the second message never reached the runner"
    assert "look at this peak" not in seen[0], seen[0]


def test_a_repeated_id_is_carried_once(client):
    annotation_id = _pin(client)
    seen: list = []
    real = client.runner.submit_message

    def spy(frame, project, text, *args, **kwargs):
        # Pins travel as `annos` (SYNC-5 keeps them out of the stored text).
        seen.append(
            text + "".join(str(a.get("body")) for a in kwargs.get("annos") or [])
        )
        return real(frame, project, text, *args, **kwargs)

    client.runner.submit_message = spy  # type: ignore[method-assign]
    try:
        client.message(
            "go", annotation_ids=[annotation_id, annotation_id, annotation_id]
        )
    finally:
        client.runner.submit_message = real  # type: ignore[method-assign]

    assert seen[0].count("look at this peak") == 1, seen[0]


def test_two_concurrent_requests_do_not_both_carry_one_pin(client):
    """A reservation is one atomic UPDATE, so exactly one wins the row.

    Both threads are held at a barrier so they reserve as close to
    simultaneously as the runtime allows; without the atomic claim both read
    the same `open` row and both quote it.
    """
    import threading

    annotation_id = _pin(client)
    start = threading.Barrier(2)
    carried: list[str] = []
    lock = threading.Lock()
    real = client.runner.submit_message

    def spy(frame, project, text, *args, **kwargs):
        with lock:
            carried.append(
                text + "".join(str(a.get("body")) for a in kwargs.get("annos") or [])
            )
        return real(frame, project, text, *args, **kwargs)

    client.runner.submit_message = spy  # type: ignore[method-assign]

    def send(label):
        start.wait(timeout=5)
        client.message(label, annotation_ids=[annotation_id])

    threads = [threading.Thread(target=send, args=(f"turn-{n}",)) for n in range(2)]
    try:
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=20)
    finally:
        client.runner.submit_message = real  # type: ignore[method-assign]

    with_pin = [text for text in carried if "look at this peak" in text]
    assert len(with_pin) == 1, f"{len(with_pin)} messages carried the same pin"
    assert _status(client, annotation_id) == "sent"


def test_a_finalize_failure_after_acceptance_is_not_reported_as_a_refusal(
    client, monkeypatch
):
    """The turn is running. Answering "not accepted" would make the client
    retry and send the work twice; the pins stay reserved, which is neither
    lost nor double-spent, and the answer says `pending` rather than claiming
    they were consumed."""
    annotation_id = _pin(client)

    def boom(reservation_id):
        raise RuntimeError("the store went away")

    monkeypatch.setattr(client.store, "finalize_annotations_sent", boom)
    status, _body = client.message("go", annotation_ids=[annotation_id])

    assert status in (200, 202), status
    assert _status(client, annotation_id) == "reserved"


def test_a_refused_message_releases_only_its_own_reservation(client):
    """Two pins, one carried by a refused message and one by nothing. The
    release must put back exactly what this request claimed."""
    mine = _pin(client)
    theirs = _pin(client, body="somebody else's pin")

    status, _ = client.message("x" * (8 * 1024 * 1024), annotation_ids=[mine])
    assert status == 413, status
    assert _status(client, mine) == "open"
    assert _status(client, theirs) == "open"


def test_an_id_that_is_not_a_string_never_reaches_the_query(client):
    """`annotation_ids` comes from a JSON body, so it can hold a number, a
    nested object, or anything else the client sends. A reservation must not
    pass one of those to the store as a query parameter."""
    annotation_id = _pin(client)
    status, _ = client.message(
        "go", annotation_ids=[annotation_id, 17, {"nested": "object"}, None, ""]
    )

    assert status in (200, 202), status
    assert _status(client, annotation_id) == "sent"


def test_the_accepted_answer_says_what_became_of_the_pins(client):
    """A 202 says "accepted, watch elsewhere", so it is the one place a client
    can learn whether its pins were consumed -- and whether it may retry."""
    annotation_id = _pin(client)
    status, body = client.message("go", annotation_ids=[annotation_id], wait=False)

    assert status == 202, (status, body)
    assert body["annotations"] == "sent"
    assert body["annotation_reservation_id"]


def test_a_message_with_no_pins_says_nothing_about_them(client):
    """An absent field and a field saying "none" are different claims; the
    second invites a client to reconcile something that never existed."""
    status, body = client.message("go", wait=False)
    assert status == 202, (status, body)
    assert "annotations" not in body
    assert "annotation_reservation_id" not in body


def test_a_pending_consume_is_reported_as_pending(client, monkeypatch):
    def boom(reservation_id):
        raise RuntimeError("the store went away")

    monkeypatch.setattr(client.store, "finalize_annotations_sent", boom)
    annotation_id = _pin(client)
    status, body = client.message("go", annotation_ids=[annotation_id], wait=False)

    assert status == 202, (status, body)
    assert body["annotations"] == "pending"
    # ...and the id it names is the one a reconcile would ask about.
    assert _status(client, annotation_id) == "reserved"


# --------------------------------------------------------------------------
# a reserved pin is held, and the public routes must respect that
# --------------------------------------------------------------------------


def _reserve(client, annotation_id, reservation_id="resv-test"):
    return client.store.reserve_annotations(
        root_frame_id=client.frame_id,
        annotation_ids=[annotation_id],
        reservation_id=reservation_id,
    )


def test_a_reserved_pin_cannot_be_edited_out_from_under_the_turn(client):
    """`PATCH /annotations/{id}` set `status` from the request body with no
    check at all, so a client could move a `reserved` row to `open` or `sent`
    while the turn holding it was still in flight -- breaking exactly-once from
    outside the admission path entirely."""
    annotation_id = _pin(client)
    assert _reserve(client, annotation_id)

    status, _body = client.post(f"/annotations/{annotation_id}", {"status": "open"})

    assert status == 409, status
    assert _status(client, annotation_id) == "reserved"


def test_a_reserved_pin_cannot_be_deleted_out_from_under_the_turn(client):
    annotation_id = _pin(client)
    assert _reserve(client, annotation_id)

    status, _body = client.post_method("DELETE", f"/annotations/{annotation_id}", {})

    assert status == 409, status
    assert client.store.get_annotation(annotation_id) is not None


def test_an_open_pin_is_still_editable_and_deletable(client):
    """The guard must be about the reservation, not about annotations."""
    annotation_id = _pin(client)
    status, _ = client.post(f"/annotations/{annotation_id}", {"body": "edited"})
    assert status == 200, status
    assert client.store.get_annotation(annotation_id)["body"] == "edited"

    status, _ = client.post_method("DELETE", f"/annotations/{annotation_id}", {})
    assert status == 200, status
    assert client.store.get_annotation(annotation_id) is None


def test_a_finalize_names_the_exact_set_it_reserved(client):
    """All-or-none over an *expected* set, not "whatever is still reserved".

    Finalising by reservation id alone would consume a row that something else
    had since attached to the same id, and would silently succeed having
    consumed fewer rows than the prompt quoted.
    """
    first = _pin(client)
    second = _pin(client, body="second pin")
    claimed = client.store.reserve_annotations(
        root_frame_id=client.frame_id,
        annotation_ids=[first, second],
        reservation_id="resv-exact",
    )
    assert len(claimed) == 2

    # One row disappears underneath the reservation.
    client.store._annotations._execute(
        "UPDATE annotations SET status='open', reservation_id=NULL "
        "WHERE annotation_id=?",
        (second,),
    )

    consumed = client.store.finalize_annotations_sent(
        "resv-exact", expected_ids=[first, second]
    )
    assert consumed is False, "a partial finalize reported success"
    # All-or-none: the surviving row is not consumed either.
    assert _status(client, first) == "reserved"


def test_a_zero_row_claim_reports_none_rather_than_sent(client):
    """A concurrent loser claims nothing. Saying `sent` would tell the client
    its pins were consumed by a message that never carried them."""
    annotation_id = _pin(client)
    assert _reserve(client, annotation_id, "resv-winner")

    status, body = client.message("go", annotation_ids=[annotation_id], wait=False)
    assert status == 202, (status, body)
    assert body.get("annotations") == "none", body
    # The winner still holds it.
    assert _status(client, annotation_id) == "reserved"


def test_a_reservation_cannot_be_released_from_another_frame(client, tmp_path):
    """Scoping is what makes a reservation id safe to accept from a caller.

    `release`/`finalize` keyed on the reservation id alone would let a request
    in one session free or consume a claim held in another -- the id is the
    only thing they check, and ids travel in responses.
    """
    mine = _pin(client)
    other_frame = client.store.new_frame(kind="turn", project_id="p")
    claimed = client.store.reserve_annotations(
        root_frame_id=client.frame_id,
        annotation_ids=[mine],
        reservation_id="resv-scoped",
    )
    assert claimed

    # A caller naming the right reservation but the wrong frame gets nothing.
    assert (
        client.store.release_annotations("resv-scoped", root_frame_id=other_frame) == 0
    )
    assert _status(client, mine) == "reserved"
    assert (
        client.store.finalize_annotations_sent(
            "resv-scoped", root_frame_id=other_frame, expected_ids=[mine]
        )
        is False
    )
    assert _status(client, mine) == "reserved"

    # ...and the owning frame still can.
    assert (
        client.store.finalize_annotations_sent(
            "resv-scoped", root_frame_id=client.frame_id, expected_ids=[mine]
        )
        is True
    )
    assert _status(client, mine) == "sent"


def test_a_reservation_id_is_unique_enough_to_be_a_key(client):
    """A short id would collide across sessions and across restarts, and the
    thing it keys is a claim on someone's unpublished comment."""
    seen = set()
    for index in range(50):
        annotation_id = _pin(client, body=f"pin {index}")
        _status_before = _status(client, annotation_id)
        status, body = client.message(
            f"turn {index}", annotation_ids=[annotation_id], wait=False
        )
        assert status == 202
        reservation = body["annotation_reservation_id"]
        assert reservation not in seen
        seen.add(reservation)
        assert len(reservation) >= 20, reservation


def test_the_waiting_branch_reports_the_same_admission_facts(client):
    """`wait:true` and `wait:false` are two projections of one turn.

    A client that waits must not be told less about its own pins than one that
    does not -- it is the branch a script uses, and the branch with no socket
    to reconcile from later.
    """
    annotation_id = _pin(client)
    status, body = client.message("go", annotation_ids=[annotation_id], wait=True)

    assert status in (200, 202), (status, body)
    assert body.get("annotations") == "sent", body
    assert body.get("annotation_reservation_id"), body


def test_the_waiting_branch_reports_pending_too(client, monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("the store went away")

    monkeypatch.setattr(client.store, "finalize_annotations_sent", boom)
    annotation_id = _pin(client)
    status, body = client.message("go", annotation_ids=[annotation_id], wait=True)

    assert status in (200, 202), (status, body)
    assert body.get("annotations") == "pending", body
    assert _status(client, annotation_id) == "reserved"


# --------------------------------------------------------------------------
# the admission ledger: what a reconcile reads after a lost response
# --------------------------------------------------------------------------


def test_an_accepted_admission_is_recorded_with_its_correlation(client):
    """The 202 can be lost -- a dropped connection, a closed tab, a reload.

    The client then knows only that it sent *something*. Without a durable
    record tying the reservation to the request, the job and the message, there
    is nothing to reconcile against, and the only options are to resend (double
    work) or to abandon the pins (silent loss).
    """
    annotation_id = _pin(client)
    status, body = client.message("go", annotation_ids=[annotation_id], wait=False)
    assert status == 202

    record = client.store.get_admission(body["annotation_reservation_id"])
    assert record is not None, "the admission was not recorded"
    assert record["root_frame_id"] == client.frame_id
    assert record["state"] == "sent"
    assert record["job_id"] == body["job_id"]
    assert record["request_id"] == body["request_id"]
    assert record["annotation_ids"] == [annotation_id]


def test_a_reconcile_answers_what_happened_to_a_lost_response(client):
    """The recovery path, driven the way a reloaded browser would use it."""
    annotation_id = _pin(client)
    _status_code, body = client.message(
        "go", annotation_ids=[annotation_id], wait=False
    )
    reservation = body["annotation_reservation_id"]

    reconciled = client.runner.reconcile_admission(client.frame_id, reservation)
    assert reconciled["state"] == "sent"
    assert reconciled["annotations"] == [annotation_id]
    assert reconciled["request_id"] == body["request_id"]


def test_a_reconcile_from_another_frame_learns_nothing(client):
    """A reservation id is a value a client holds, so the lookup is scoped."""
    annotation_id = _pin(client)
    _status_code, body = client.message(
        "go", annotation_ids=[annotation_id], wait=False
    )
    other = client.store.new_frame(kind="turn", project_id="p")

    assert (
        client.runner.reconcile_admission(other, body["annotation_reservation_id"])
        is None
    )


def test_a_refused_admission_is_recorded_as_released(client):
    """A reconcile must be able to say "released, retry" as confidently as it
    says "sent, do not"."""
    annotation_id = _pin(client)
    status, _ = client.message("x" * (8 * 1024 * 1024), annotation_ids=[annotation_id])
    assert status == 413

    records = client.store.list_admissions(client.frame_id)
    assert records, "the refused admission left no trace to reconcile against"
    assert records[-1]["state"] == "released"
    assert _status(client, annotation_id) == "open"


def test_a_reservation_stranded_by_a_crash_is_recovered_at_startup(client, tmp_path):
    """A process that dies between reserve and finalize leaves `reserved` rows
    that nothing will ever release. On the next start they are neither sent nor
    available, and no live request holds them -- so recovery puts them back."""
    annotation_id = _pin(client)
    client.store.reserve_annotations(
        root_frame_id=client.frame_id,
        annotation_ids=[annotation_id],
        reservation_id="resv-crashed",
    )
    client.store.record_admission(
        reservation_id="resv-crashed",
        root_frame_id=client.frame_id,
        annotation_ids=[annotation_id],
        request_id="req-crashed",
        job_id="job-crashed",
        state="reserved",
    )
    assert _status(client, annotation_id) == "reserved"

    recovered = client.store.recover_stranded_admissions()

    assert recovered == 1, recovered
    assert _status(client, annotation_id) == "open"
    assert client.store.get_admission("resv-crashed")["state"] == "released"


def test_a_packaged_session_does_not_export_a_live_reservation(client, tmp_path):
    """A reservation belongs to a request in *this* process.

    Exporting `reserved` would hand a recipient a pin held by a turn that will
    never run on their machine -- permanently invisible in their composer, with
    no request to release it. A session package is a snapshot of what the work
    *is*, not of what one process was mid-way through doing.
    """
    annotation_id = _pin(client)
    client.store.reserve_annotations(
        root_frame_id=client.frame_id,
        annotation_ids=[annotation_id],
        reservation_id="resv-packaged",
    )
    assert _status(client, annotation_id) == "reserved"

    exported = client.store.list_annotations(client.frame_id)
    row = next(r for r in exported if r["annotation_id"] == annotation_id)
    # The raw row still carries it -- this is the store, not the projection.
    assert row["status"] == "reserved"

    from openai4s.server.session_package import package_annotation

    projected = package_annotation(row)
    # The hold does not travel: a recipient has no request to release it.
    assert projected["status"] == "open", projected
    # The id does: it is audit state, and without it the exported history
    # cannot say which admission this pin belonged to.
    assert projected["reservation_id"] == "resv-packaged", projected


def test_a_checkpoint_restores_a_reserved_pin_as_open(client):
    """Restoring mid-flight state would recreate a claim whose holder is gone.

    A checkpoint is taken at one instant and applied at another; the request
    that held the reservation does not survive the gap, so the only safe
    restoration is the state a user can act on.
    """
    from openai4s.server.session_package import package_annotation

    annotation_id = _pin(client)
    client.store.reserve_annotations(
        root_frame_id=client.frame_id,
        annotation_ids=[annotation_id],
        reservation_id="resv-checkpoint",
    )
    row = client.store.get_annotation(annotation_id)

    from openai4s.server.session_package import restore_annotation

    restored = restore_annotation(row)
    assert restored["status"] == "open"
    # Coming back in, the stale holder is cleared -- a checkpoint is taken at
    # one instant and applied at another, and the request does not survive it.
    assert restored["reservation_id"] is None
    # A pin already consumed stays consumed: it is a fact about a turn that
    # really happened, not about an in-flight request.
    client.store.finalize_annotations_sent(
        "resv-checkpoint", root_frame_id=client.frame_id, expected_ids=[annotation_id]
    )
    assert (
        package_annotation(client.store.get_annotation(annotation_id))["status"]
        == "sent"
    )


# --------------------------------------------------------------------------
# consistency across connections, not within one Store instance
# --------------------------------------------------------------------------
#
# `Store` holds a re-entrant lock per instance and the daemon has more than one
# instance against one file, so "we took the lock" is not a claim about the
# database. Each test below uses two Stores on one path, which is the shape the
# daemon actually has.


def _second_store(client):
    from openai4s.store import Store

    return Store(client.store.db_path)


def _pin_on(store, frame, body="pin"):
    return store.add_annotation(
        root_frame_id=frame,
        artifact_id="a-1",
        artifact_name="p.png",
        rel_x=0.5,
        rel_y=0.5,
        body=body,
    )["annotation_id"]


def test_an_edit_cannot_race_a_reservation_taken_on_another_connection(client):
    """Check-then-write is a TOCTOU window, and a real one.

    The route asked `annotation_is_reserved()` and then updated by
    `annotation_id` alone. A reservation taken in between produced a row with
    `status='open'` and `reservation_id` still set -- a pin the composer offers
    the user while a turn is quoting it.
    """
    other = _second_store(client)
    try:
        annotation_id = _pin(client)
        other.reserve_annotations(
            root_frame_id=client.frame_id,
            annotation_ids=[annotation_id],
            reservation_id="resv-raced",
        )
        # The write the route would have issued after its check passed.
        assert client.store.update_annotation(annotation_id, status="open") is None
        row = other.get_annotation(annotation_id)
        assert row["status"] == "reserved"
        assert row["reservation_id"] == "resv-raced"
    finally:
        other.close()


def test_a_delete_cannot_race_a_reservation_taken_on_another_connection(client):
    other = _second_store(client)
    try:
        annotation_id = _pin(client)
        other.reserve_annotations(
            root_frame_id=client.frame_id,
            annotation_ids=[annotation_id],
            reservation_id="resv-raced-delete",
        )
        assert client.store.delete_unreserved_annotation(annotation_id) is False
        assert other.get_annotation(annotation_id) is not None
    finally:
        other.close()


@pytest.mark.parametrize("status", ["reserved", "banana", "SENT", ""])
def test_a_public_edit_cannot_invent_a_status(client, status):
    """`reserved` is entered only by `reserve`, which sets the id in the same
    statement. A PATCH able to write it would make a held row with no holder --
    invisible in the composer and released by nothing."""
    annotation_id = _pin(client)
    with pytest.raises(ValueError):
        client.store.update_annotation(annotation_id, status=status)
    assert _status(client, annotation_id) == "open"


def test_a_failed_finalize_changes_zero_rows(client):
    """All-or-none means none, including across connections.

    A `SELECT` then an `UPDATE` under a per-instance lock is not a transaction:
    measured on two Stores, a row moved in between and finalize returned False
    having already sent the other one. The invariant is that a mismatch leaves
    the database exactly as it was.
    """
    other = _second_store(client)
    try:
        first = _pin(client, body="one")
        second = _pin(client, body="two")
        client.store.reserve_annotations(
            root_frame_id=client.frame_id,
            annotation_ids=[first, second],
            reservation_id="resv-zero",
        )
        # A second connection frees one of them.
        other.release_annotations("resv-zero", root_frame_id=client.frame_id)
        client.store.reserve_annotations(
            root_frame_id=client.frame_id,
            annotation_ids=[first],
            reservation_id="resv-zero",
        )

        assert (
            client.store.finalize_annotations_sent(
                "resv-zero",
                root_frame_id=client.frame_id,
                expected_ids=[first, second],
            )
            is False
        )
        # Zero rows changed: the one still held is still held, not sent.
        assert other.get_annotation(first)["status"] == "reserved"
        assert other.get_annotation(second)["status"] == "open"
    finally:
        other.close()


def test_one_reservation_id_cannot_be_used_in_two_frames(client):
    """An admission id is globally unique, not unique per frame.

    An earlier version of this test asserted the two frames stayed *isolated*,
    which encoded the wrong contract: it accepted that one id could name two
    live claims at once. The id is client-generated and travels in a response,
    so a duplicate is either a replay or a collision, and both must lose --
    atomically, without coexisting and without overwriting the first claim's
    ledger row. `annotations(reservation_id, annotation_id)` could never have
    enforced this: `annotation_id` is already the primary key, so the pair is
    unique for free and the index said nothing.
    """
    other_frame = client.store.new_frame(kind="turn", project_id="p")
    mine = _pin(client, body="mine")
    theirs = _pin_on(client.store, other_frame, "theirs")

    ok, claimed = client.store.reserve_with_admission(
        reservation_id="resv-globally-unique-000001",
        root_frame_id=client.frame_id,
        annotation_ids=[mine],
    )
    assert ok and [row["annotation_id"] for row in claimed] == [mine]

    lost, nothing = client.store.reserve_with_admission(
        reservation_id="resv-globally-unique-000001",
        root_frame_id=other_frame,
        annotation_ids=[theirs],
    )
    assert lost is False, "a duplicate admission id was accepted"
    assert nothing == []
    # The loser changed nothing: not the other frame's pin, and not the
    # winner's ledger row.
    assert _status(client, theirs) == "open"
    record = client.store.get_admission("resv-globally-unique-000001")
    assert record["root_frame_id"] == client.frame_id
    assert record["annotation_ids"] == [mine]


def test_a_ledger_failure_leaves_no_reserved_pin_behind(client, monkeypatch):
    """Two commits is two outcomes.

    Reserving and then recording separately means a ledger insert that fails
    leaves pins `reserved` with nothing to reconcile them against: held
    forever, invisible in the composer, and with no row a recovery pass could
    even find. One transaction, so either both happen or neither does.
    """
    annotation_id = _pin(client)
    real_conn = client.store._conn
    calls = {"n": 0}

    class _Flaky:
        """A connection that fails one statement inside the transaction.

        Wrapped rather than patched: `sqlite3.Connection.execute` is a
        read-only attribute, so the fault has to be injected at the object the
        store holds.
        """

        def __getattr__(self, name):
            return getattr(real_conn, name)

        def execute(self, sql, *args, **kwargs):
            if "UPDATE annotations SET status='reserved'" in sql:
                calls["n"] += 1
                raise RuntimeError("the ledger went away mid-transaction")
            return real_conn.execute(sql, *args, **kwargs)

    monkeypatch.setattr(client.store, "_conn", _Flaky())
    with pytest.raises(RuntimeError):
        client.store.reserve_with_admission(
            reservation_id="resv-rolled-back-00000001",
            root_frame_id=client.frame_id,
            annotation_ids=[annotation_id],
        )
    monkeypatch.undo()

    assert calls["n"] == 1
    assert _status(client, annotation_id) == "open", "a pin was stranded"
    assert client.store.get_admission("resv-rolled-back-00000001") is None


def test_a_generated_admission_id_carries_full_entropy(client):
    """A truncated id collides across sessions and restarts, and what it keys
    is a claim on somebody's unpublished comment. Asserted on the width of the
    random part rather than by drawing samples, which measures nothing."""
    import re as _re

    annotation_id = _pin(client)
    _code, body = client.message("go", annotation_ids=[annotation_id], wait=False)
    generated = body["annotation_reservation_id"]

    random_part = generated.split("resv-", 1)[-1]
    assert _re.fullmatch(r"[0-9a-f]{32}", random_part), generated
    # 32 hex characters is 128 bits; the previous 16 was 64.
    assert len(random_part) * 4 == 128


def test_a_finalize_interleaved_by_another_connection_is_still_all_or_none(client):
    """The transaction, as distinct from the exact-set check.

    A mismatch arranged *before* the call is caught by comparing the held set
    to the expected one -- no transaction required. What needs the transaction
    is an interleave: a second connection writing between the `SELECT` that
    reads the set and the `UPDATE` that consumes it. Measured on the
    lock-only version, that produced `returned=False` with one row already
    `sent`: a failure that changed rows.

    The clock is the hook because `finalize_sent` calls it between those two
    statements, which is exactly the window.
    """
    import threading

    other = _second_store(client)
    try:
        first = _pin(client, body="one")
        second = _pin(client, body="two")
        client.store.reserve_annotations(
            root_frame_id=client.frame_id,
            annotation_ids=[first, second],
            reservation_id="resv-interleave",
        )

        reached = threading.Event()
        proceed = threading.Event()
        real_clock = client.store._annotations._clock_ms

        def hooked():
            if not reached.is_set():
                reached.set()
                proceed.wait(2)
            return real_clock()

        client.store._annotations._clock_ms = hooked

        def interfere():
            if reached.wait(2):
                try:
                    other.release_annotations(
                        "resv-interleave", root_frame_id=client.frame_id
                    )
                except Exception:
                    pass
                proceed.set()

        helper = threading.Thread(target=interfere, daemon=True)
        helper.start()
        try:
            returned = client.store.finalize_annotations_sent(
                "resv-interleave",
                root_frame_id=client.frame_id,
                expected_ids=[first, second],
            )
        finally:
            proceed.set()
            helper.join(timeout=10)
            client.store._annotations._clock_ms = real_clock

        states = [other.get_annotation(x)["status"] for x in (first, second)]
        sent = states.count("sent")
        # All-or-none, and the answer has to match what happened. The weaker
        # form of this ("a False result changed no rows") missed the mutation
        # that mattered: without the transaction the interleave leaves ONE row
        # sent and the call reports success, which is a partial consume
        # announced as a complete one.
        assert sent in (0, 2), f"a partial consume: states={states}"
        assert (returned is True) == (sent == 2), (
            f"the answer disagrees with the database: "
            f"returned={returned} states={states}"
        )
    finally:
        other.close()


def test_the_reconcile_route_answers_a_client_whose_answer_was_lost(client):
    """Driven through the real Handler, which is the surface a reloaded
    browser actually reaches."""
    annotation_id = _pin(client)
    _code, body = client.message("go", annotation_ids=[annotation_id], wait=False)
    reservation = body["annotation_reservation_id"]

    status, payload = client.post_method(
        "GET", f"/frames/{client.frame_id}/admissions/{reservation}", {}
    )
    assert status == 200, (status, payload)
    assert payload["state"] == "sent"
    assert payload["annotations"] == [annotation_id]
    assert payload["request_id"] == body["request_id"]


def test_the_reconcile_route_is_scoped_to_the_frame(client):
    annotation_id = _pin(client)
    _code, body = client.message("go", annotation_ids=[annotation_id], wait=False)
    other = client.store.new_frame(kind="turn", project_id="p")

    status, _payload = client.post_method(
        "GET",
        f"/frames/{other}/admissions/{body['annotation_reservation_id']}",
        {},
    )
    assert status == 404, status


def test_the_public_routes_refuse_a_held_pin_over_http(client):
    """The 409 as a client sees it, not as the repository returns it."""
    annotation_id = _pin(client)
    client.store.reserve_annotations(
        root_frame_id=client.frame_id,
        annotation_ids=[annotation_id],
        reservation_id="resv-http",
    )

    status, body = client.post(f"/annotations/{annotation_id}", {"body": "edit"})
    assert status == 409, (status, body)
    assert body.get("code") == "annotation_reserved"

    status, _ = client.post_method("DELETE", f"/annotations/{annotation_id}", {})
    assert status == 409, status
    assert client.store.get_annotation(annotation_id) is not None


def test_an_unknown_status_is_a_client_error_not_a_crash(client):
    annotation_id = _pin(client)
    status, body = client.post(f"/annotations/{annotation_id}", {"status": "banana"})
    assert status == 400, (status, body)
    assert body.get("code") == "invalid_status"


def test_a_client_supplied_admission_id_survives_a_lost_response(client):
    """The case the whole mechanism exists for, end to end.

    The server accepts the turn; the client never sees the answer. Because the
    id was generated and stored *before* dispatch, a reloaded page can ask what
    happened -- without resending the turn and without reopening pins a running
    turn is already carrying.
    """
    annotation_id = _pin(client)
    client_id = "resv-" + "b7" * 16  # what the browser stores before dispatch

    status, _body = client.message(
        "go",
        annotation_ids=[annotation_id],
        annotation_reservation_id=client_id,
        wait=False,
    )
    assert status == 202
    # The response is now discarded, as if the socket died.

    reconciled_status, record = client.post_method(
        "GET", f"/frames/{client.frame_id}/admissions/{client_id}", {}
    )
    assert reconciled_status == 200, (reconciled_status, record)
    assert record["state"] == "sent"
    assert record["annotations"] == [annotation_id]
    assert _status(client, annotation_id) == "sent"


def test_a_replayed_admission_id_is_refused(client):
    """A duplicate is either a replay or a collision, and both must lose."""
    first = _pin(client, body="one")
    second = _pin(client, body="two")
    client_id = "resv-" + "c3" * 16

    status, _ = client.message(
        "first", annotation_ids=[first], annotation_reservation_id=client_id, wait=False
    )
    assert status == 202

    status, body = client.message(
        "second",
        annotation_ids=[second],
        annotation_reservation_id=client_id,
        wait=False,
    )
    assert status == 409, (status, body)
    assert body.get("code") == "admission_replayed"
    # The replay changed nothing.
    assert _status(client, second) == "open"
    assert client.store.get_admission(client_id)["annotation_ids"] == [first]


@pytest.mark.parametrize("bad", ["short", "resv-" + "!" * 30, 17, "", "x" * 200])
def test_a_malformed_admission_id_is_a_client_error(client, bad):
    annotation_id = _pin(client)
    status, body = client.message(
        "go", annotation_ids=[annotation_id], annotation_reservation_id=bad, wait=False
    )
    assert status == 400, (status, body)
    assert body.get("code") == "invalid_reservation_id"
    assert _status(client, annotation_id) == "open"


def test_a_real_package_roundtrip_normalises_a_mid_flight_pin(client, tmp_path):
    """The actual ZIP, through the service the route uses.

    Calling `package_annotation` directly proves the rule and not the wiring. A
    package built while a turn holds a pin must import into a session where
    that pin is the user's again -- and it must import *at all*, which it would
    not if `reserved` reached the public status whitelist on the way back in.
    """
    import hashlib

    service = client.runner.session_domain.packages
    # A real file in the session workspace: an artifact with no bytes is not
    # exportable, and an annotation on a dropped artifact is dropped with it --
    # so without this the assertion below would pass on an empty package.
    workspace = Path(client.runner.workspace_for(client.frame_id))
    workspace.mkdir(parents=True, exist_ok=True)
    payload = b"\x89PNG\r\n\x1a\n"
    (workspace / "plot.png").write_bytes(payload)
    artifact = client.store.save_artifact(
        path=str(workspace / "plot.png"),
        filename="plot.png",
        content_type="image/png",
        size_bytes=len(payload),
        checksum=hashlib.sha256(payload).hexdigest(),
        root_frame_id=client.frame_id,
        project_id=client.project_id,
    )
    annotation = client.store.add_annotation(
        root_frame_id=client.frame_id,
        artifact_id=artifact["artifact_id"],
        artifact_name="plot.png",
        rel_x=0.5,
        rel_y=0.5,
        body="held while packaging",
    )
    claimed, _rows = client.store.reserve_with_admission(
        reservation_id="resv-packaged-roundtrip-01",
        root_frame_id=client.frame_id,
        annotation_ids=[annotation["annotation_id"]],
    )
    assert claimed
    assert _status(client, annotation["annotation_id"]) == "reserved"

    exported = service.export(client.frame_id)
    data = exported["data"]
    assert isinstance(data, bytes) and data[:2] == b"PK", exported

    imported = service.import_bytes(data)
    new_root = (
        imported.get("root_frame_id") or imported.get("frame_id")
        if isinstance(imported, dict)
        else imported
    )
    assert new_root, imported
    restored = client.store.list_annotations(new_root)
    assert restored, "the packaged pin did not import"
    assert all(row["status"] == "open" for row in restored), restored
    assert all(row["reservation_id"] is None for row in restored), restored


def test_startup_releases_pins_a_dead_process_left_held(tmp_path):
    """Recovery has to run, not merely exist.

    A `Store` method nothing calls is a comment. This drives the real runner
    constructor -- the path a daemon boot takes -- against a database that
    already contains a stranded reservation.
    """
    first = _Client(tmp_path)
    frame = first.frame_id
    annotation_id = first.store.add_annotation(
        root_frame_id=frame,
        artifact_id="a-1",
        artifact_name="p.png",
        rel_x=0.5,
        rel_y=0.5,
        body="held when the process died",
    )["annotation_id"]
    claimed, _rows = first.store.reserve_with_admission(
        reservation_id="resv-stranded-by-a-crash01",
        root_frame_id=frame,
        annotation_ids=[annotation_id],
    )
    assert claimed
    assert first.store.get_annotation(annotation_id)["status"] == "reserved"
    first.runner.close()

    # A fresh daemon over the same data directory: the boot path, not a helper.
    revived = gateway_mod.SessionRunner(first.cfg, _Hub(), start_idle_sweeper=True)
    try:
        row = revived.store.get_annotation(annotation_id)
        assert row["status"] == "open", "startup left the pin stranded"
        assert row["reservation_id"] is None
        assert (
            revived.store.get_admission("resv-stranded-by-a-crash01")["state"]
            == "released"
        )
    finally:
        revived.close()


def test_a_claim_that_got_nothing_leaves_no_live_ledger_row(client):
    """The concurrent loser is the ordinary way to reach this.

    A claim that got nothing is not a live reservation. Recorded `reserved`, it
    is a permanent row that startup recovery keeps finding and a reconcile
    keeps reporting as in-flight -- for pins this request never held.
    """
    annotation_id = _pin(client)
    client.store.reserve_with_admission(
        reservation_id="resv-winner-of-the-race01",
        root_frame_id=client.frame_id,
        annotation_ids=[annotation_id],
    )
    ok, claimed = client.store.reserve_with_admission(
        reservation_id="resv-loser-of-the-race001",
        root_frame_id=client.frame_id,
        annotation_ids=[annotation_id],
    )
    assert ok and claimed == []

    record = client.store.get_admission("resv-loser-of-the-race001")
    assert record["state"] == "released", record
    assert record["annotation_ids"] == []
    # ...and a reconcile of it does not claim anything is in flight.
    reconciled = client.runner.reconcile_admission(
        client.frame_id, "resv-loser-of-the-race001"
    )
    assert reconciled["state"] == "released"


def test_the_consume_and_its_ledger_row_move_in_one_transaction(client):
    """The gap this used to test no longer exists, so neither does the lie.

    This test previously *constructed* the split -- finalise the pins, leave
    the ledger saying `reserved` -- and asserted that reconciliation preferred
    the rows. That was the right answer to the wrong design: the window was
    real, and a caller landing in it got a truthful answer only because
    something else happened to be readable. The two writes are now one
    transaction, so the disagreement is not reachable through the API at all.
    """
    annotation_id = _pin(client)
    client.store.reserve_with_admission(
        reservation_id="resv-atomic-consume-01",
        root_frame_id=client.frame_id,
        annotation_ids=[annotation_id],
    )
    assert client.store.get_admission("resv-atomic-consume-01")["state"] == "reserved"

    assert client.store.finalize_annotations_sent(
        "resv-atomic-consume-01",
        root_frame_id=client.frame_id,
        expected_ids=[annotation_id],
        request_id="req-atomic-1",
        job_id="job-atomic-1",
    )
    ledger = client.store.get_admission("resv-atomic-consume-01")
    assert ledger["state"] == "sent"
    # Correlation rides the same commit, so an accepted turn is identifiable
    # from the ledger alone.
    assert ledger["request_id"] == "req-atomic-1"
    assert ledger["job_id"] == "job-atomic-1"

    reconciled = client.runner.reconcile_admission(
        client.frame_id, "resv-atomic-consume-01"
    )
    assert reconciled["state"] == "sent", reconciled
    assert reconciled["state_from_ledger"] == "sent"


def test_a_send_stays_sent_after_the_pin_is_resolved(client):
    """The state a review action used to erase.

    `sent` means "this turn carried these comments", which is a fact about the
    turn. Deriving it from `status == 'sent'` made it a fact about the pin
    instead, so resolving or dismissing one afterwards -- an ordinary review
    action, on a pin the model had already answered -- flipped the answer to
    `released`, which tells a client its comments were never taken and the
    right move is to send them again.
    """
    annotation_id = _pin(client)
    client.store.reserve_with_admission(
        reservation_id="resv-sent-then-resolved",
        root_frame_id=client.frame_id,
        annotation_ids=[annotation_id],
    )
    client.store.finalize_annotations_sent(
        "resv-sent-then-resolved",
        root_frame_id=client.frame_id,
        expected_ids=[annotation_id],
        job_id="job-sent-1",
    )
    for after in ("resolved", "dismissed"):
        client.store.update_annotation(annotation_id, status=after)
        reconciled = client.runner.reconcile_admission(
            client.frame_id, "resv-sent-then-resolved"
        )
        assert reconciled["state"] == "sent", (after, reconciled)

    # And when the pin is deleted outright, the evidence still stands.
    client.store.delete_annotation(annotation_id)
    reconciled = client.runner.reconcile_admission(
        client.frame_id, "resv-sent-then-resolved"
    )
    assert reconciled["state"] == "sent", reconciled


def test_a_release_and_its_ledger_row_move_in_one_transaction(client):
    """The other half. A release that commits the rows and then fails to stamp
    the ledger leaves `reserved` recorded against pins already back in the
    composer -- an in-flight claim that does not exist."""
    annotation_id = _pin(client)
    client.store.reserve_with_admission(
        reservation_id="resv-atomic-release-1",
        root_frame_id=client.frame_id,
        annotation_ids=[annotation_id],
    )
    assert client.store.release_annotations(
        "resv-atomic-release-1", root_frame_id=client.frame_id
    )
    assert client.store.get_admission("resv-atomic-release-1")["state"] == "released"
    assert client.store.get_annotation(annotation_id)["status"] == "open"

    reconciled = client.runner.reconcile_admission(
        client.frame_id, "resv-atomic-release-1"
    )
    assert reconciled["state"] == "released", reconciled


def test_an_accepted_turn_that_claimed_nothing_still_records_its_job(client):
    """The shape a lost 202 has to tell apart from a refusal.

    A turn whose pins all filtered out -- a stale id, a concurrent loser -- is
    still work the server accepted and is running. Its ledger row kept
    `request_id` and `job_id` NULL, which is exactly what a synchronous refusal
    leaves behind, so the client could not tell "accepted, nothing to consume"
    from "never ran". Resending is the wrong answer to one of those.
    """
    reservation = "resv-zero-claim-accepted-0001"
    elsewhere = client.runner.create_session(client.project_id)
    status, body = client.message(
        "no pins of mine on this one",
        wait=False,
        # A real pin, in a session this frame does not own.
        annotation_ids=[_pin_on(client.store, elsewhere)],
        annotation_reservation_id=reservation,
    )
    assert status == 202, (status, body)

    ledger = client.store.get_admission(reservation, root_frame_id=client.frame_id)
    assert ledger["state"] == "released", ledger
    assert ledger["annotation_ids"] == [], ledger
    assert ledger["job_id"], "an accepted turn must be identifiable from the ledger"

    reconciled = client.runner.reconcile_admission(client.frame_id, reservation)
    assert reconciled["state"] == "released"
    assert reconciled["job_id"] == ledger["job_id"]


def test_a_refused_request_records_no_job_at_all(client):
    """The other side of that discriminator, so the pair is a test.

    A synchronous refusal releases the pins and writes no correlation. Same
    terminal state as the zero-claim accept above; `job_id` is the only thing
    that separates them, which is why the accept must always write one.
    """
    annotation_id = _pin(client)
    reservation = "resv-refused-no-job-00001"
    status, body = client.message(
        "x" * (8 * 1024 * 1024),
        wait=False,
        annotation_ids=[annotation_id],
        annotation_reservation_id=reservation,
    )
    assert status == 413, (status, body)

    ledger = client.store.get_admission(reservation, root_frame_id=client.frame_id)
    assert ledger["state"] == "released", ledger
    assert ledger["job_id"] is None, ledger
    assert ledger["request_id"] is None, ledger
    assert client.store.get_annotation(annotation_id)["status"] == "open"


def test_the_admission_route_refuses_a_session_that_no_longer_exists(client):
    """404, not a report on a deleted session.

    The route looked up the ledger and answered from it. A client holding an
    old frame id and a reservation id -- which is exactly what a tab that was
    open when the session was deleted holds -- got 200 and a correlation record
    for comments that no longer exist. The frame is checked first, so the
    answer does not depend on which table the cascade happened to reach.
    """
    annotation_id = _pin(client)
    reservation = "resv-deleted-session-route"
    client.store.reserve_with_admission(
        reservation_id=reservation,
        root_frame_id=client.frame_id,
        annotation_ids=[annotation_id],
    )
    # It answers while the session is alive, so the 404 below is about the
    # deletion and not about the id being wrong.
    status, _body = client.post_method(
        "GET", f"/frames/{client.frame_id}/admissions/{reservation}", {}
    )
    assert status == 200, status

    client.runner.delete_session(client.frame_id)

    status, body = client.post_method(
        "GET", f"/frames/{client.frame_id}/admissions/{reservation}", {}
    )
    assert status == 404, (status, body)


def test_the_admission_route_does_not_lean_on_the_deletion_cascade(client):
    """The state the frame check actually defends, constructed directly.

    The test above passes on the cascade alone -- `delete_session` now removes
    the ledger, so `reconcile_admission` finds nothing whatever the route
    checks first. That makes it evidence about the cascade, not about the
    route, and the two are separate answers to separate questions: the cascade
    decides what is retained, the route decides what is served.

    So: the ledger row is left in place and only the frame is removed, which is
    what any future path that deletes a frame without running the aggregate
    would leave behind. The route must refuse on the session being gone, not on
    the row happening to be gone with it.
    """
    annotation_id = _pin(client)
    reservation = "resv-ledger-outlives-frame"
    client.store.reserve_with_admission(
        reservation_id=reservation,
        root_frame_id=client.frame_id,
        annotation_ids=[annotation_id],
    )
    # Reaching past the facade on purpose: no public API produces this state,
    # and the point is that the route does not depend on one that does.
    client.store._conn.execute(
        "DELETE FROM frames WHERE frame_id=?", (client.frame_id,)
    )
    client.store._conn.commit()
    assert client.store.get_frame(client.frame_id) is None
    assert client.store.get_admission(reservation) is not None, "ledger row must remain"

    status, body = client.post_method(
        "GET", f"/frames/{client.frame_id}/admissions/{reservation}", {}
    )
    assert status == 404, (status, body)


def test_a_child_frame_cannot_be_admitted_against(client):
    """The orphan this used to write.

    `store.get_frame(fid) or {}` took the id on trust, so a request naming a
    sub-frame reached the reservation and wrote a real ledger row naming the
    *child* as its root. `submit_message` refused afterwards, so the turn never
    ran -- but the row stayed, and the deletion cascade walks canonical roots,
    so deleting the Session left it behind. Refused before anything is written,
    because the write is what must not happen.
    """
    annotation_id = _pin(client)
    child = client.store.new_frame(parent_id=client.frame_id, kind="delegate")
    reservation = "resv-child-frame-admission1"

    status, body = client.post(
        f"/frames/{child}/message",
        {
            "request": "against a sub-frame",
            "wait": False,
            "annotation_ids": [annotation_id],
            "annotation_reservation_id": reservation,
        },
    )
    assert status == 404, (status, body)
    assert client.store.get_admission(reservation) is None, "an orphan row was written"
    # And the pin was never touched.
    assert client.store.get_annotation(annotation_id)["status"] == "open"


def test_a_frame_that_does_not_exist_cannot_be_admitted_against(client):
    """The same guard, reached by the other route into it: a missing frame fell
    through to project `default` and was admitted just as happily."""
    annotation_id = _pin(client)
    reservation = "resv-missing-frame-admission"

    status, body = client.post(
        "/frames/f-does-not-exist/message",
        {
            "request": "against nothing at all",
            "wait": False,
            "annotation_ids": [annotation_id],
            "annotation_reservation_id": reservation,
        },
    )
    assert status == 404, (status, body)
    assert client.store.get_admission(reservation) is None
    assert client.store.get_annotation(annotation_id)["status"] == "open"


def test_a_pin_cannot_be_filed_against_a_child_frame(client):
    """The other write on this path. A comment filed against a sub-frame is
    unreachable from the Session that owns it and outlives that Session's
    deletion."""
    child = client.store.new_frame(parent_id=client.frame_id, kind="delegate")
    before = len(client.store.list_annotations(child))

    status, body = client.post(
        f"/frames/{child}/annotations",
        {
            "artifact_id": "artifact-under-pin",
            "body": "on a sub-frame",
            "x": 0.5,
            "y": 0.5,
        },
    )
    assert status == 404, (status, body)
    assert len(client.store.list_annotations(child)) == before


class _watch_thread_start:
    """Every turn thread that really started.

    A refusal must not start one. Asserting only on side effects leaves the
    case where the thread starts and dies before writing anything.
    """

    def __init__(self):
        self.turns: list = []
        self._real = threading.Thread.start
        watcher = self

        def _spy(thread, *args, **kwargs):
            if (thread.name or "").startswith("openai4s-turn-"):
                watcher.turns.append(thread.name)
            return watcher._real(thread, *args, **kwargs)

        threading.Thread.start = _spy

    def stop(self):
        threading.Thread.start = self._real


def _watch_run_message(client):
    """Record every entry into the turn body.

    "No message row" is a weaker claim than "the worker never ran": a turn can
    start, fail on the capture environment's absent provider, and write
    nothing. The refusal contract is that it never begins.
    """
    seen: list = []
    real = client.runner.run_message

    def _spy(*args, **kwargs):
        seen.append(args[:1])
        return real(*args, **kwargs)

    client.runner.run_message = _spy
    return seen


def _assert_clean_refusal(client, reservation, annotation_id):
    """What a refused turn must leave behind, exactly.

    `released` alone is not enough to assert -- it is what an *accepted*
    zero-claim turn leaves too, and the whole point of writing correlation
    before the worker starts is that `request_id`/`job_id` are the
    discriminator. A refusal that keeps them reads as accepted work, and a
    reconcile would tell the client not to resend a turn that never ran.
    """
    ledger = client.store.get_admission(reservation, root_frame_id=client.frame_id)
    assert ledger is not None, "the admission row vanished"
    assert ledger["state"] == "released", ledger
    assert ledger["request_id"] is None, ledger
    assert ledger["job_id"] is None, ledger
    # The pin is the user's again, which is what makes a retry correct.
    assert client.store.get_annotation(annotation_id)["status"] == "open"
    # No turn ran, and none is queued or running.
    assert client.store.list_messages(client.frame_id) == []
    snapshot = client.runner.executions.snapshot(client.frame_id)
    assert snapshot.get("queue") == [], snapshot
    assert not client.runner.is_running(client.frame_id)
    for job in client.runner._jobs.values():
        assert job.done.is_set(), "a job is still running after a refusal"


def _zero_claim_pin(client):
    """A real pin this session cannot claim.

    The zero-claim admission is the shape the defect lives in: its
    `annotation_ids` is `[]` and its state is already `released` at reserve
    time, so no finalize ever runs and `request_id`/`job_id` come from the
    pre-start write alone. A locally-claimed pin would have been correlated by
    `finalize_annotations_sent` regardless, which is why an earlier version of
    these tests could not have failed on the old code.
    """
    elsewhere = client.runner.create_session(client.project_id)
    return _pin_on(client.store, elsewhere)


@pytest.mark.parametrize(
    "fault",
    ["raise", "false", "commit-then-raise"],
    ids=[
        "the write raises",
        "the write reports no row",
        "the write commits and then raises",
    ],
)
def test_a_ledger_write_failure_does_not_produce_an_accepted_uncorrelated_turn(
    client, fault
):
    """The durability window between "accepted" and "recorded".

    Correlation used to be written *after* `submit_message` returned, with the
    result ignored -- so a transient failure there produced HTTP 202 and a
    running turn whose ledger row carried no `request_id` and no `job_id`.
    That is byte-for-byte what a synchronous refusal leaves behind, and telling
    those two apart is the entire job of a reconcile after a lost 202:
    resending is the right answer to one and the wrong answer to the other.

    Both failure modes, because they are two different code paths through the
    same guard -- an exception and a truthful "no row matched" -- and only one
    of them was ever going to be written by accident.
    """
    foreign = _zero_claim_pin(client)
    reservation = "resv-zero-claim-fault-0001"
    ran = _watch_run_message(client)
    started = _watch_thread_start()
    real = client.store.update_admission
    calls: list = []

    def _fail_once(*args, **kwargs):
        calls.append(kwargs)
        if len(calls) == 1:
            if fault == "raise":
                raise sqlite3.OperationalError("database is locked")
            if fault == "false":
                return False
            # The outcome-unknown commit: the row really is written, and the
            # caller is told nothing but the exception. A flag set on the
            # return path never gets set, so cleanup that depends on one leaves
            # the correlation durable -- still wearing the signature of
            # accepted work for a turn that never ran.
            real(*args, **kwargs)
            raise sqlite3.OperationalError("disk I/O error after commit")
        return real(*args, **kwargs)

    client.store.update_admission = _fail_once
    try:
        status, body = client.message(
            "a turn that claims nothing, whose ledger write fails",
            wait=False,
            annotation_ids=[foreign],
            annotation_reservation_id=reservation,
        )
    finally:
        client.store.update_admission = real
        started.stop()

    assert status != 202, (status, body)
    assert status >= 500, (status, body)
    assert ran == [], "the worker ran despite the refusal"
    assert started.turns == [], "a turn thread was started despite the refusal"

    ledger = client.store.get_admission(reservation, root_frame_id=client.frame_id)
    assert ledger is not None, "the admission row vanished"
    assert ledger["annotation_ids"] == [], "this is not the zero-claim shape"
    assert ledger["state"] == "released", ledger
    assert ledger["request_id"] is None, ledger
    assert ledger["job_id"] is None, ledger
    assert client.store.list_messages(client.frame_id) == []
    assert not client.runner.is_running(client.frame_id)


def test_the_correlation_is_durable_before_the_worker_can_read_it(client):
    """Ordering, asserted from inside the turn rather than after it.

    "The ledger has the ids once the request returns" is a weaker claim than
    the one that matters. The window this closes is the one where the worker is
    already running and the row is not yet written -- so the check has to
    happen at the moment the worker begins, on a second connection, before any
    of the turn body has run.
    """
    foreign = _zero_claim_pin(client)
    reservation = "resv-correlation-ordering01"
    other = Store(client.store.db_path)
    seen: list = []
    real_run = client.runner.run_message

    def _observe(*args, **kwargs):
        seen.append(other.get_admission(reservation, root_frame_id=client.frame_id))
        return real_run(*args, **kwargs)

    client.runner.run_message = _observe
    try:
        status, body = client.message(
            "a turn that claims nothing",
            wait=False,
            annotation_ids=[foreign],
            annotation_reservation_id=reservation,
        )
        assert status == 202, (status, body)
        for job in list(client.runner._jobs.values()):
            job.done.wait(20)
        assert seen, "the worker never ran, so this proves nothing about ordering"
        first = seen[0]
        assert first is not None, "the worker started before the ledger row existed"
        assert first["job_id"], first
        assert first["request_id"], first
        assert first["state"] == "released", first
    finally:
        client.runner.run_message = real_run
        other.close()


def test_an_unstartable_worker_is_not_reported_as_accepted_either(client):
    """The neighbouring failure, so the two share one path rather than one
    being handled and the other forgotten."""
    annotation_id = _pin(client)
    reservation = "resv-thread-start-fails-01"
    ran = _watch_run_message(client)
    real_start = threading.Thread.start

    def _refuse(self, *args, **kwargs):
        if (self.name or "").startswith("openai4s-turn-"):
            raise RuntimeError("can't start new thread")
        return real_start(self, *args, **kwargs)

    threading.Thread.start = _refuse
    try:
        status, body = client.message(
            "the worker will not start",
            wait=False,
            annotation_ids=[annotation_id],
            annotation_reservation_id=reservation,
        )
    finally:
        threading.Thread.start = real_start

    assert status != 202, (status, body)
    assert ran == [], "the worker ran despite the refusal"
    _assert_clean_refusal(client, reservation, annotation_id)


def test_a_recovery_sweep_cannot_overwrite_a_finalize_that_won(client):
    """A real interleave: two Stores on one file, with a barrier.

    The sweep used to read its candidates, drop the lock, release, and stamp
    `released` unconditionally. A live turn finalising in that gap set `sent`
    -- and the sweep overwrote it. Terminal evidence going backwards: the
    message carried the comments and the ledger says it did not, so a client
    reconciling a lost 202 is told to send them again.

    The finalize takes the write transaction FIRST and is held inside it, so
    the sweep genuinely blocks on it rather than the two being sequenced by the
    test. Nothing here edits a terminal state by hand -- an earlier version
    finalised, then rewrote `sent` back to `pending` with raw SQL, which
    removed both the race and the property under test.
    """
    other = Store(client.store.db_path)
    try:
        annotation_id = _pin(client)
        client.store.reserve_with_admission(
            reservation_id="resv-sweep-vs-finalize-1",
            root_frame_id=client.frame_id,
            annotation_ids=[annotation_id],
        )

        inside = threading.Event()
        release = threading.Event()
        outcome: dict = {}
        real_clock = other._annotations._clock_ms

        def _hold(*args, **kwargs):
            # Called between `finalize_sent`'s SELECT and its UPDATE, which is
            # inside its `BEGIN IMMEDIATE`. Holding here holds the write lock.
            if not inside.is_set():
                inside.set()
                release.wait(10)
            return real_clock(*args, **kwargs)

        other._annotations._clock_ms = _hold

        def _finalize():
            try:
                outcome["sent"] = other.finalize_annotations_sent(
                    "resv-sweep-vs-finalize-1",
                    root_frame_id=client.frame_id,
                    expected_ids=[annotation_id],
                    job_id="job-that-won",
                )
            except BaseException as error:  # noqa: BLE001
                outcome["error"] = error

        worker = threading.Thread(target=_finalize, daemon=True)
        worker.start()
        assert inside.wait(10), "the finalize never entered its transaction"

        # The finalize now holds the write lock. Let it commit while the sweep
        # is trying to take that same lock, so the sweep really waits on it.
        threading.Timer(0.3, release.set).start()
        recovered = client.store.recover_stranded_admissions()
        worker.join(timeout=10)
        other._annotations._clock_ms = real_clock

        assert outcome.get("error") is None, outcome
        assert outcome.get("sent") is True, outcome
        assert recovered == 0, recovered

        after = other.get_admission("resv-sweep-vs-finalize-1")
        assert after["state"] == "sent", after
        assert after["job_id"] == "job-that-won", after
        # The pins are still consumed. Nothing reopened them.
        assert other.get_annotation(annotation_id)["status"] == "sent"
    finally:
        other.close()


def test_a_recovery_sweep_refuses_a_partial_or_empty_hold(client):
    """It stamps only when the exact set the ledger names really goes back.

    Zero rows moved and a partial move are both "somebody else got there
    first", and both used to be stamped `released` anyway -- publishing an
    outcome about pins this pass did not touch.
    """
    first, second = _pin(client, body="one"), _pin(client, body="two")
    client.store.reserve_with_admission(
        reservation_id="resv-sweep-partial-hold1",
        root_frame_id=client.frame_id,
        annotation_ids=[first, second],
    )
    # Half the set moves on underneath the reservation.
    client.store._conn.execute(
        "UPDATE annotations SET status='sent', reservation_id=NULL "
        "WHERE annotation_id=?",
        (second,),
    )
    client.store._conn.commit()

    assert client.store.recover_stranded_admissions() == 0
    ledger = client.store.get_admission("resv-sweep-partial-hold1")
    assert ledger["state"] == "reserved", ledger
    # The half still held was not silently freed on a false report either.
    assert client.store.get_annotation(first)["status"] == "reserved"

    # With the set whole again, the sweep does its job.
    client.store._conn.execute(
        "UPDATE annotations SET status='reserved', reservation_id=? "
        "WHERE annotation_id=?",
        ("resv-sweep-partial-hold1", second),
    )
    client.store._conn.commit()
    assert client.store.recover_stranded_admissions() == 1
    assert client.store.get_admission("resv-sweep-partial-hold1")["state"] == "released"
    assert client.store.get_annotation(first)["status"] == "open"


def test_a_release_refuses_a_partial_or_empty_hold(client):
    """The same exact-set rule as the recovery sweep, on the ordinary path.

    `rowcount > 0` is a different question from "the set the ledger names went
    back". An admission naming two pins with only one still held moves one row,
    and stamping the whole thing `released` on that publishes an outcome for a
    pin this call did not touch -- one a live turn may already have sent.
    """
    first, second = _pin(client, body="one"), _pin(client, body="two")
    client.store.reserve_with_admission(
        reservation_id="resv-release-partial-01",
        root_frame_id=client.frame_id,
        annotation_ids=[first, second],
    )
    # Half the set moves on underneath the reservation.
    client.store._conn.execute(
        "UPDATE annotations SET status='sent', reservation_id=NULL "
        "WHERE annotation_id=?",
        (second,),
    )
    client.store._conn.commit()

    assert (
        client.store.release_annotations(
            "resv-release-partial-01", root_frame_id=client.frame_id
        )
        == 0
    )
    ledger = client.store.get_admission("resv-release-partial-01")
    assert ledger["state"] == "reserved", ledger
    # And the half still held was not freed on a false report either.
    assert client.store.get_annotation(first)["status"] == "reserved"

    # With the set whole again, release does its job and stamps.
    client.store._conn.execute(
        "UPDATE annotations SET status='reserved', reservation_id=? "
        "WHERE annotation_id=?",
        ("resv-release-partial-01", second),
    )
    client.store._conn.commit()
    assert (
        client.store.release_annotations(
            "resv-release-partial-01", root_frame_id=client.frame_id
        )
        == 2
    )
    assert client.store.get_admission("resv-release-partial-01")["state"] == "released"
    assert client.store.get_annotation(first)["status"] == "open"


# --------------------------------------------------------------------------
# NV-01: submission receipts for plain messages (`client_request_id`)
#
# A plain send had nothing durable to ask about once its 202 was lost: the
# browser waited out a short grace and re-read history, and two sends of the
# same text could not be told apart. The receipt is claimed before anything
# else happens to the message, keyed on session root + initiating identity +
# the client's own id, and every later request naming the key reads that row
# instead of submitting. Everything here drives the real Handler.
# --------------------------------------------------------------------------

from openai4s.storage import message_admissions as receipts  # noqa: E402


def _rid(seed: str) -> str:
    """A well-formed client id, distinct per test."""
    import hashlib

    return hashlib.sha256(seed.encode("utf-8")).hexdigest()[:32]


def _receipt(client, client_request_id, frame_id=None):
    return client.post_method(
        "GET",
        f"/frames/{frame_id or client.frame_id}/message-admissions/{client_request_id}",
        {},
    )


def _row(client, client_request_id, frame_id=None, initiator=""):
    return client.store.message_admissions.get(
        root_frame_id=frame_id or client.frame_id,
        initiator=initiator,
        client_request_id=client_request_id,
    )


def _agent_tickets(client, frame_id=None):
    snapshot = client.runner.executions.snapshot(frame_id or client.frame_id)
    items = list(snapshot.get("queue") or [])
    if snapshot.get("owner"):
        items.append(snapshot["owner"])
    return [
        item for item in items if ((item.get("owner") or {}).get("kind")) == "agent"
    ]


class _count_submits:
    """Every call that reached `SessionRunner.submit_message`."""

    def __init__(self, client):
        self.calls: list = []
        self._client = client
        self._real = client.runner.submit_message

        def _spy(*args, **kwargs):
            self.calls.append(args[:1])
            return self._real(*args, **kwargs)

        client.runner.submit_message = _spy

    def stop(self):
        self._client.runner.submit_message = self._real


def test_a_receipted_send_is_accepted_and_the_receipt_names_its_turn(client):
    """The 202 grows `admission_state`; the GET a reloaded page makes answers
    with the same job, request, execution and branch the 202 named."""
    _state, finish = _hold_the_head(client)
    try:
        rid = _rid("accepted")
        status, body = client.message("plot it", wait=False, client_request_id=rid)
        assert status == 202, (status, body)
        assert body["admission_state"] == "accepted"
        assert body["client_request_id"] == rid
        # The pre-existing fields are untouched.
        for key in ("job_id", "execution_id", "request_id", "model_binding"):
            assert body.get(key) is not None, key

        status, receipt = _receipt(client, rid)
        assert status == 200, (status, receipt)
        assert receipt["admission_state"] == "accepted"
        assert receipt["job_id"] == body["job_id"]
        assert receipt["request_id"] == body["request_id"]
        assert receipt["execution_id"] == body["execution_id"]
        assert receipt["branch_id"]
        assert receipt["model_binding"] == body["model_binding"]
        assert receipt["refusal"] is None
    finally:
        finish()


def test_a_send_without_a_receipt_gets_the_response_it_always_got(client):
    _state, finish = _hold_the_head(client)
    try:
        status, body = client.message("plot it", wait=False)
        assert status == 202
        assert "admission_state" not in body
        assert "client_request_id" not in body
        assert not client.store._conn.execute(
            "SELECT COUNT(*) FROM message_admissions"
        ).fetchone()[0]
    finally:
        finish()


def test_a_replay_returns_the_original_receipt_and_submits_nothing(client):
    """A lost 202 and a resend of the same request: the second request is
    answered from the row, with the first one's identity, and no second ticket
    is taken."""
    _state, finish = _hold_the_head(client)
    submits = _count_submits(client)
    try:
        rid = _rid("replay")
        _s, first = client.message("plot it", wait=False, client_request_id=rid)
        status, again = client.message("plot it", wait=False, client_request_id=rid)
        assert status == 202, (status, again)
        assert again["replayed"] is True
        assert again["status"] == "accepted"
        assert again["admission_state"] == "accepted"
        for key in ("job_id", "execution_id", "request_id", "model_binding"):
            assert again[key] == first[key], key
        assert again["owner"] == first["owner"]
        assert again["queue_position"] == first["queue_position"]
        assert len(submits.calls) == 1, submits.calls
        assert [t["execution_id"] for t in _agent_tickets(client)] == [
            first["execution_id"]
        ]
    finally:
        submits.stop()
        finish()


def test_concurrent_identical_requests_produce_exactly_one_execution(client):
    """The claim is the only arbiter. Eight requests racing for one key: one
    submits, every other one is answered from the row."""
    _state, finish = _hold_the_head(client)
    submits = _count_submits(client)
    rid = _rid("concurrent")
    barrier = threading.Barrier(8)
    answers: list = []

    def _send():
        barrier.wait(5)
        answers.append(client.message("plot it", wait=False, client_request_id=rid))

    threads = [threading.Thread(target=_send) for _ in range(8)]
    try:
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(20)
        assert len(answers) == 8
        assert all(status == 202 for status, _ in answers), answers
        fresh = [body for _, body in answers if not body.get("replayed")]
        assert len(fresh) == 1, answers
        assert len(submits.calls) == 1, submits.calls
        tickets = _agent_tickets(client)
        assert [t["execution_id"] for t in tickets] == [fresh[0]["execution_id"]]
        # Every replay names that execution, or (still in flight) none yet.
        for _, body in answers:
            assert body.get("execution_id") in (None, fresh[0]["execution_id"])
            assert body["admission_state"] in ("accepted", "pending")
    finally:
        submits.stop()
        finish()


@pytest.mark.parametrize(
    "changed",
    [
        {"request": "plot something else"},
        {"plan": True},
        {"explore": True},
        {"task_mode": "reusable_pipeline"},
        {"model": "another-model"},
        {"mentions": [{"filename": "a.csv", "version_id": "v-abcdef123456"}]},
    ],
    ids=["text", "plan", "explore", "task_mode", "model", "mentions"],
)
def test_the_same_key_with_a_different_request_is_a_conflict(client, changed):
    _state, finish = _hold_the_head(client)
    submits = _count_submits(client)
    try:
        rid = _rid("conflict-" + next(iter(changed)))
        body = {"request": "plot it", "wait": False, "client_request_id": rid}
        status, first = client.post(f"/frames/{client.frame_id}/message", body)
        assert status == 202, first
        status, refused = client.post(
            f"/frames/{client.frame_id}/message", {**body, **changed}
        )
        assert status == 409, (status, refused)
        assert refused["code"] == "client_request_id_conflict"
        assert len(submits.calls) == 1
        # The conflict changed nothing about the original receipt.
        assert _receipt(client, rid)[1]["job_id"] == first["job_id"]
    finally:
        submits.stop()
        finish()


@pytest.mark.parametrize(
    "bad",
    ["A" * 32, "a" * 31, "a" * 33, "g" * 32, 17, "", None],
    ids=["upper", "short", "long", "not-hex", "int", "empty", "null"],
)
def test_a_malformed_client_request_id_is_refused_before_anything_is_written(
    client, bad
):
    body = {"request": "plot it", "wait": False, "client_request_id": bad}
    if bad is None:
        # `null` is "no receipt", not a malformed one.
        _state, finish = _hold_the_head(client)
        try:
            status, _ = client.post(f"/frames/{client.frame_id}/message", body)
            assert status == 202
        finally:
            finish()
        return
    status, refused = client.post(f"/frames/{client.frame_id}/message", body)
    assert status == 400, (status, refused)
    assert refused["code"] == "invalid_client_request_id"
    assert not client.store._conn.execute(
        "SELECT COUNT(*) FROM message_admissions"
    ).fetchone()[0]
    assert client.runner.executions.snapshot(client.frame_id).get("queue") == []


@pytest.mark.parametrize("wait", [True, "false", 0, "absent"])
def test_a_receipt_requires_an_asynchronous_send(client, wait):
    body = {"request": "plot it", "client_request_id": _rid("wait")}
    if wait != "absent":
        body["wait"] = wait
    status, refused = client.post(f"/frames/{client.frame_id}/message", body)
    assert status == 400, (status, refused)
    assert refused["code"] == "client_request_id_requires_async"
    assert _row(client, _rid("wait")) is None


def test_a_receipt_cannot_ride_on_an_annotation_send(client):
    """The pinned-comment path has its own admission id; the two are never
    mixed, so neither key can be mistaken for the other."""
    annotation_id = _pin(client)
    status, refused = client.message(
        "go",
        wait=False,
        annotation_ids=[annotation_id],
        client_request_id=_rid("annotated"),
    )
    assert status == 400, (status, refused)
    assert refused["code"] == "client_request_id_with_annotations"
    assert _status(client, annotation_id) == "open"
    assert _row(client, _rid("annotated")) is None


def test_another_session_cannot_read_a_receipt(client):
    _state, finish = _hold_the_head(client)
    try:
        rid = _rid("scoped")
        status, _body = client.message("plot it", wait=False, client_request_id=rid)
        assert status == 202
        other = client.runner.create_session(client.project_id)
        child = client.store.new_frame(
            kind="turn", project_id=client.project_id, parent_id=client.frame_id
        )
        assert _receipt(client, rid)[0] == 200
        assert _receipt(client, rid, frame_id=other)[0] == 404
        assert _receipt(client, rid, frame_id=child)[0] == 404
        assert _receipt(client, rid, frame_id="f-does-not-exist")[0] == 404
        # A well-formed id nobody claimed, and a malformed one.
        assert _receipt(client, _rid("never-sent"))[0] == 404
        assert _receipt(client, "not-an-id")[0] == 404
    finally:
        finish()


def test_a_receipt_cannot_be_claimed_against_a_sub_frame(client):
    child = client.store.new_frame(
        kind="turn", project_id=client.project_id, parent_id=client.frame_id
    )
    status, refused = client.post(
        f"/frames/{child}/message",
        {"request": "go", "wait": False, "client_request_id": _rid("child")},
    )
    assert status == 404, (status, refused)
    assert refused["code"] == "not_a_session_root"
    assert not client.store._conn.execute(
        "SELECT COUNT(*) FROM message_admissions"
    ).fetchone()[0]


def test_a_deleted_session_takes_its_receipts_with_it(client):
    _state, finish = _hold_the_head(client)
    rid = _rid("deleted")
    try:
        status, _ = client.message("plot it", wait=False, client_request_id=rid)
        assert status == 202
    finally:
        finish()
    for job in list(client.runner._jobs.values()):
        job.done.wait(20)
    assert _row(client, rid) is not None
    client.runner.delete_session(client.frame_id)
    assert _row(client, rid) is None
    assert _receipt(client, rid)[0] == 404


# ---- each refusal is a distinct, verifiable state ---------------------------


def test_a_full_queue_is_recorded_as_a_refusal_and_replays_as_one(client):
    finish = _fill_the_queue(client)
    submits = _count_submits(client)
    try:
        rid = _rid("queue-full")
        status, body = client.message("one more", wait=False, client_request_id=rid)
        assert status == 429, (status, body)
        status, receipt = _receipt(client, rid)
        assert status == 200, receipt
        assert receipt["admission_state"] == "refused"
        assert receipt["refusal"] == {"code": "queue_full", "status": 429}
        assert receipt["job_id"] is None and receipt["execution_id"] is None
        # A replay is answered from the row with 200: it does not try again.
        status, replay = client.message("one more", wait=False, client_request_id=rid)
        assert status == 200, (status, replay)
        assert replay["admission_state"] == "refused"
        assert replay["replayed"] is True
        assert len(submits.calls) == 1
    finally:
        submits.stop()
        finish()


def test_an_unstartable_worker_is_recorded_as_a_refusal(client):
    rid = _rid("thread-start")
    ran = _watch_run_message(client)
    real_start = threading.Thread.start

    def _refuse(self, *args, **kwargs):
        if (self.name or "").startswith("openai4s-turn-"):
            raise RuntimeError("can't start new thread")
        return real_start(self, *args, **kwargs)

    threading.Thread.start = _refuse
    try:
        status, body = client.message(
            "the worker will not start", wait=False, client_request_id=rid
        )
    finally:
        threading.Thread.start = real_start
    assert status >= 500, (status, body)
    assert ran == []
    status, receipt = _receipt(client, rid)
    assert status == 200, receipt
    assert receipt["admission_state"] == "refused"
    assert receipt["refusal"]["code"] == "worker_not_started"
    assert receipt["job_id"] is None
    row = _row(client, rid)
    assert row["state"] == "refused" and row["job_id"] is None, row
    assert not client.runner.is_running(client.frame_id)


@pytest.mark.parametrize(
    "fault",
    ["raise", "false", "commit-then-raise"],
    ids=["the write raises", "the write matches nothing", "commits, then raises"],
)
def test_a_correlation_failure_is_a_refusal_and_never_starts_the_turn(client, fault):
    rid = _rid("correlate-" + fault)
    ran = _watch_run_message(client)
    started = _watch_thread_start()
    repo = client.store.message_admissions
    real = repo.correlate

    def _fail(**kwargs):
        if fault == "raise":
            raise sqlite3.OperationalError("database is locked")
        if fault == "false":
            return False
        real(**kwargs)
        raise sqlite3.OperationalError("disk I/O error after commit")

    repo.correlate = _fail
    try:
        status, body = client.message(
            "a turn whose receipt cannot be correlated",
            wait=False,
            client_request_id=rid,
        )
    finally:
        repo.correlate = real
        started.stop()
    assert status == 500, (status, body)
    assert body["code"] == "admission_not_recorded"
    assert ran == [] and started.turns == []
    status, receipt = _receipt(client, rid)
    assert status == 200, receipt
    assert receipt["admission_state"] == "refused"
    assert receipt["refusal"] == {"code": "admission_not_recorded", "status": 500}
    # Even when the correlation landed, the refusal took it back.
    row = _row(client, rid)
    assert row["job_id"] is None and row["execution_id"] is None, row
    assert client.runner.executions.snapshot(client.frame_id).get("queue") == []
    assert not client.runner.is_running(client.frame_id)


def test_a_row_a_previous_daemon_left_pending_is_indeterminate(client):
    """The restart case. A correlated `pending` row means the ticket existed;
    whether its worker started, the daemon that knew is gone."""
    rid = _rid("restart-correlated")
    repo = client.store.message_admissions
    created, _row0 = repo.claim(
        root_frame_id=client.frame_id,
        initiator="",
        client_request_id=rid,
        request_digest=receipts.request_digest(
            request="plot it",
            mentions=None,
            model=None,
            plan=False,
            explore=False,
            task_mode=None,
        ),
        daemon_instance="daemon-before-the-restart",
    )
    assert created
    assert repo.correlate(
        root_frame_id=client.frame_id,
        initiator="",
        client_request_id=rid,
        job_id="job-old",
        request_id="req-old",
        execution_id="exec-old",
        branch_id=client.frame_id,
        model_profile_id="",
        model_profile_revision=0,
    )
    status, receipt = _receipt(client, rid)
    assert status == 200, receipt
    assert receipt["admission_state"] == "indeterminate"
    assert receipt["execution_id"] == "exec-old"
    assert receipt["refusal"] is None

    # A replay of that request is answered, not re-run.
    submits = _count_submits(client)
    try:
        status, replay = client.message("plot it", wait=False, client_request_id=rid)
    finally:
        submits.stop()
    assert status == 200, (status, replay)
    assert replay["admission_state"] == "indeterminate"
    assert submits.calls == []
    # And reading did not rewrite the row.
    assert _row(client, rid)["state"] == "pending"


def test_a_row_a_previous_daemon_never_correlated_was_never_started(client):
    """Correlation is durable before `Thread.start`, so a `pending` row with
    no ticket is a submission that never ran -- a refusal, not a mystery."""
    rid = _rid("restart-uncorrelated")
    client.store.message_admissions.claim(
        root_frame_id=client.frame_id,
        initiator="",
        client_request_id=rid,
        request_digest="0" * 64,
        daemon_instance="daemon-before-the-restart",
    )
    status, receipt = _receipt(client, rid)
    assert status == 200, receipt
    assert receipt["admission_state"] == "refused"
    assert receipt["refusal"]["code"] == receipts.NOT_STARTED_CODE


def test_a_receipt_this_daemon_is_still_claiming_reads_pending(client):
    rid = _rid("in-flight")
    created, _ = client.runner.claim_message_receipt(client.frame_id, "", rid, "0" * 64)
    assert created
    status, receipt = _receipt(client, rid)
    assert status == 200 and receipt["admission_state"] == "pending", receipt


# ---- a turn that started while its receipt write failed ---------------------


def _scripted_turns(client, monkeypatch):
    """A real turn: one Cell, then a structured completion.

    Counted per request text, so two sessions' turns are told apart.
    """
    model_calls: dict[str, int] = {}
    cells: dict[str, int] = {}

    class _Dispatcher:
        last_output = None

        def __call__(self, method, args):
            return {}

    def ensure_runtime(state):
        state.dispatcher = _Dispatcher()
        state.messages = [{"role": "system", "content": "sys"}]
        return state.dispatcher

    def _key(messages):
        for message in messages:
            text = str(message.get("content") or "")
            for key in ("baseline turn", "faulted turn"):
                if key in text:
                    return key
        return "?"

    def fake_chat(messages, cfg, on_delta=None, **kwargs):
        key = _key(messages)
        model_calls[key] = model_calls.get(key, 0) + 1
        if model_calls[key] == 1:
            return {"content": "```python\nprint('rows', 3)\n```", "usage": {}}
        return {
            "content": "```python\nhost.submit_output({'rows': 3}, ['counted'])\n```",
            "usage": {},
        }

    def fake_execute(state, code, origin, emit, stream=True, language="python"):
        key = state.root_frame_id
        cells[key] = cells.get(key, 0) + 1
        if "submit_output" in code:
            state.dispatcher.last_output = {
                "output": {"rows": 3},
                "completion_bullets": ["counted"],
            }
        return {"result": {"stdout": "rows 3\n", "stderr": "", "error": None}}

    client.runner.cfg.max_turns = 4
    monkeypatch.setattr(client.runner, "_ensure_runtime", ensure_runtime)
    monkeypatch.setattr(client.runner, "_spawn_title_summary", lambda *a, **k: None)
    monkeypatch.setattr(gateway_mod, "chat", fake_chat)
    monkeypatch.setattr(client.runner, "_execute_and_log", fake_execute)
    return model_calls, cells


def _drain(client):
    for job in list(client.runner._jobs.values()):
        assert job.done.wait(RENDEZVOUS_TIMEOUT), "a turn did not finish"


def test_a_turn_whose_accepted_write_failed_still_runs_exactly_once(
    client, monkeypatch
):
    """The injected fault the report names: the worker started, the write
    that records it did not. The same key sent again must not start a second
    turn, and the turn that did run costs what one clean submit costs."""
    model_calls, cells = _scripted_turns(client, monkeypatch)

    # The baseline: one clean receipted submit, in its own session.
    baseline = client.runner.create_session(client.project_id)
    status, body = client.post(
        f"/frames/{baseline}/message",
        {
            "request": "baseline turn",
            "wait": False,
            "client_request_id": _rid("baseline"),
        },
    )
    assert status == 202, body
    _drain(client)
    # A real, completed turn: one Cell, then the completion Cell.
    assert model_calls.get("baseline turn") == 2, model_calls
    assert cells.get(baseline) == 2, cells
    assert client.runner._jobs and all(
        (job.result or {}).get("status") == "completed"
        for job in client.runner._jobs.values()
    ), [job.result for job in client.runner._jobs.values()]

    # The fault: `accept` raises once the worker is already running.
    repo = client.store.message_admissions
    real_accept = repo.accept
    accept_attempts: list = []

    def _accept_fails(**kwargs):
        accept_attempts.append(kwargs)
        raise sqlite3.OperationalError("disk I/O error")

    repo.accept = _accept_fails
    submits = _count_submits(client)
    rid = _rid("faulted")
    try:
        status, first = client.message(
            "faulted turn", wait=False, client_request_id=rid
        )
        assert status == 202, first
        assert first["admission_state"] == "accepted"
        # The client lost that answer and sends the same request again,
        # once while the turn runs and once after it finished.
        status, again = client.message(
            "faulted turn", wait=False, client_request_id=rid
        )
        assert status == 202, again
        assert again["replayed"] is True
        assert again["execution_id"] == first["execution_id"]
        _drain(client)
        status, late = client.message("faulted turn", wait=False, client_request_id=rid)
        assert status == 202, late
        assert late["execution_id"] == first["execution_id"]
    finally:
        repo.accept = real_accept
        submits.stop()
    _drain(client)

    assert accept_attempts, "the fault never fired"
    assert len(submits.calls) == 1, submits.calls
    assert _row(client, rid)["state"] == "pending", "the fault did not hold"
    assert model_calls["faulted turn"] == model_calls["baseline turn"]
    assert cells[client.frame_id] == cells[baseline]
    # This daemon remembers what the row could not record.
    status, receipt = _receipt(client, rid)
    assert status == 200 and receipt["admission_state"] == "accepted", receipt
    assert receipt["execution_id"] == first["execution_id"]

    # After a restart, nothing remembers it: the honest answer is that
    # nobody knows, never "not accepted" (which invites a second run).
    client.runner._owner_instance_id = "daemon-after-the-restart"
    client.runner.message_receipts_local = receipts.LocalOutcomes()
    status, receipt = _receipt(client, rid)
    assert status == 200 and receipt["admission_state"] == "indeterminate", receipt


def test_a_receipt_outlives_the_in_memory_ticket_and_a_re_pin(client):
    """A turn's receipt is durable: the job registry forgetting the job and
    the session being re-pinned afterwards do not change what the receipt
    says the turn was admitted under -- its job, branch and model pair."""
    _state, finish = _hold_the_head(client)
    rid = _rid("durable")
    try:
        status, first = client.message("plot it", wait=False, client_request_id=rid)
        assert status == 202
    finally:
        finish()
    _drain(client)
    client.runner._jobs.clear()
    client.store.update_frame(
        client.frame_id, model_profile_id="prof-later", model_profile_revision=9
    )
    status, receipt = _receipt(client, rid)
    assert status == 200, receipt
    assert receipt["admission_state"] == "accepted"
    assert receipt["job_id"] == first["job_id"]
    assert receipt["model_binding"] == first["model_binding"]
    branch = receipt["branch_id"]
    assert branch, receipt
    status, replay = client.message("plot it", wait=False, client_request_id=rid)
    assert status == 202, replay
    assert replay["branch_id"] == branch
    assert replay["model_binding"] == first["model_binding"]
    assert replay["queue_position"] is None, "a finished turn is not queued"


# ---- the repository on its own -----------------------------------------------


def test_the_repository_claims_once_and_only_moves_out_of_pending(client):
    repo = client.store.message_admissions
    key = {
        "root_frame_id": client.frame_id,
        "initiator": "",
        "client_request_id": _rid("repo"),
    }
    created, row = repo.claim(**key, request_digest="a" * 64, daemon_instance="d1")
    assert created and row["state"] == "pending"
    again, row2 = repo.claim(**key, request_digest="b" * 64, daemon_instance="d2")
    assert not again
    assert row2["request_digest"] == "a" * 64 and row2["daemon_instance"] == "d1"

    correlation = dict(
        job_id="job-1",
        request_id="req-1",
        execution_id="exec-1",
        branch_id="br-1",
        model_profile_id="",
        model_profile_revision=0,
    )
    assert repo.correlate(**key, **correlation)
    # Once only: a correlated row is not re-pointed.
    assert not repo.correlate(**key, **{**correlation, "job_id": "job-2"})
    assert not repo.accept(**key, job_id="job-2")
    assert repo.accept(**key, job_id="job-1")
    # Terminal: neither a refusal nor a second accept rewrites it.
    assert not repo.refuse(**key, code="late", status=500)
    assert not repo.accept(**key, job_id="job-1")
    assert repo.get(**key)["state"] == "accepted"


def test_the_repository_bounds_what_a_row_may_hold(client):
    repo = client.store.message_admissions
    with pytest.raises(ValueError):
        repo.claim(
            root_frame_id=client.frame_id,
            initiator="",
            client_request_id="Z" * 32,
            request_digest="a" * 64,
            daemon_instance="d",
        )
    with pytest.raises(ValueError):
        repo.claim(
            root_frame_id=client.frame_id,
            initiator="u" * 129,
            client_request_id=_rid("bound"),
            request_digest="a" * 64,
            daemon_instance="d",
        )
    key = {
        "root_frame_id": client.frame_id,
        "initiator": "",
        "client_request_id": _rid("bound"),
    }
    repo.claim(**key, request_digest="a" * 64, daemon_instance="d")
    with pytest.raises(ValueError):
        repo.correlate(
            **key,
            job_id="j" * 129,
            request_id="r",
            execution_id="e",
            branch_id="b",
            model_profile_id="",
            model_profile_revision=0,
        )
    assert repo.refuse(**key, code="c" * 500, status=400)
    assert len(repo.get(**key)["refusal_code"]) == receipts.MAX_CODE_CHARS


def test_a_receipt_is_not_agent_readable(client):
    with pytest.raises(PermissionError):
        client.store.query("SELECT * FROM message_admissions")


def test_the_digest_is_over_the_normalized_client_input_only():
    base = dict(
        request="plot it",
        mentions=[{"filename": "a.csv", "version_id": "v-abcdef123456"}],
        model=None,
        plan=False,
        explore=False,
        task_mode=None,
    )
    digest = receipts.request_digest(**base)
    assert digest == receipts.request_digest(**{**base, "model": ""})
    assert digest == receipts.request_digest(**{**base, "task_mode": "  "})
    assert digest != receipts.request_digest(**{**base, "request": "plot it "})
    assert digest != receipts.request_digest(**{**base, "mentions": []})
    # The uploads a message names as going with it (M-10) are client input
    # too: the same key with a different upload list is a conflict.
    assert digest == receipts.request_digest(**{**base, "attachments": []})
    assert digest != receipts.request_digest(
        **{**base, "attachments": [{"artifact_id": "a-1", "name": "x.csv"}]}
    )
    assert len(digest) == 64


def test_only_the_identity_that_sent_can_read_its_receipt(tmp_path, monkeypatch):
    """Team mode, over a real socket. Session read access is not enough: an
    admin may read the session and a member may not, and both are told 404
    for the receipt, because the key includes who sent it."""
    from openai4s.storage import team as team_mod
    from tests.test_team_auth_routes import _get, _login, _post, _TeamDaemon

    monkeypatch.setattr(team_mod, "PBKDF2_ITERATIONS", 1200)
    node = _TeamDaemon(tmp_path)
    try:
        alice = node.seed_user("alice", "fake-pw-a")
        node.seed_user("bob", "fake-pw-b")
        node.seed_user("root", "fake-pw-r", role="admin")
        node.store.create_project(name="p", description="", context="")
        project_id = str(node.store.list_projects()[0]["project_id"])

        def _json_body(raw):
            return json.loads(raw.split(b"\r\n\r\n", 1)[1].decode("utf-8"))

        a = _login(node, "alice", "fake-pw-a")
        status, raw = _post(
            node.port, "/api/v1/frames", {"project_id": project_id}, cookie=a
        )
        assert status == 200, raw[:300]
        fid = _json_body(raw).get("frame_id") or _json_body(raw).get("id")
        rid = _rid("team")
        status, raw = _post(
            node.port,
            f"/api/v1/frames/{fid}/message",
            {"request": "plot it", "wait": False, "client_request_id": rid},
            cookie=a,
        )
        assert status == 202, raw[:400]
        path = f"/api/v1/frames/{fid}/message-admissions/{rid}"

        status, raw = _get(node.port, path, cookie=a)
        assert status == 200, raw[:300]
        assert _json_body(raw)["admission_state"] in ("accepted", "pending")
        row = node.store.message_admissions.get(
            root_frame_id=fid, initiator=str(alice["id"]), client_request_id=rid
        )
        assert row is not None, "the key is not the sender's identity"

        root = _login(node, "root", "fake-pw-r")
        # The positive control: the admin can read the session itself.
        assert _get(node.port, f"/api/v1/frames/{fid}", cookie=root)[0] == 200
        assert _get(node.port, path, cookie=root)[0] == 404
        bob = _login(node, "bob", "fake-pw-b")
        assert _get(node.port, path, cookie=bob)[0] == 404
    finally:
        for job in list(node.runner._jobs.values()):
            job.done.wait(20)
        node.close()
