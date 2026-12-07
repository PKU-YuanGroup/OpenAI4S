"""Property tests for what a Cell's host calls cost and answer, one per fixed
bug class.

Each property states a rule a past fix established and searches it over
generated inputs; the fixes it generalises are named in its docstring. The
quota gate and the host channel are recorders here; nothing reaches a model.

| bug class | property | fixes |
|-----------|----------|-------|
| a Cell shapes its `host.llm` request so the quota reserves nothing | `test_a_host_llm_request_reserves_at_least_what_the_wire_will_send`, `test_a_deeply_nested_host_llm_request_is_reserved_at_the_default_recursion_limit` | e8bfbdfc1, 286e8b64b |
| an SDK answer a Cell reads the ordinary way raises | `test_what_load_skill_answered_reads_as_that_dict_and_slices_as_its_text` | f587a2a4e |
| a bash refusal's reason is worded so the narration cannot read it back | `test_a_bash_refusal_reads_back_as_the_reason_the_host_gave` | 9c52d6740 |
| a correct `host.submit_output` bullet is refused for how it is written | `test_a_completion_bullet_is_judged_by_its_verb_not_its_spelling` | 2e0c66c52, 7365de6b5, 12347377b, e2c99278a |
| a request for network access saves a rule for every host, or for none | `test_a_network_request_is_asked_about_only_when_it_names_one_host` | 7a9267b5b |
| a readiness probe raises, or dials past its guards, on a URL it cannot read | `test_a_readiness_probe_answers_ready_or_not_and_dials_only_its_own_port` | 0df953a0c, 031591a69, 52e2833aa |
| the agent's memory tools hand back, or save back, a memory out of effect | `test_the_agents_memory_never_hands_back_or_brings_back_what_is_out_of_effect` | a2a94ee43, 3f4893ab1 |
"""

from __future__ import annotations

import http.client
import json
import re
import tempfile
import time
import urllib.error
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest
from hypothesis import assume, example, given
from hypothesis import strategies as st

from openai4s.host import completion
from openai4s.host.llm import LLMService
from openai4s.sdk import bash as sdk_bash
from openai4s.sdk.host import _Host
from openai4s.server import completions

# ---------------------------------------------------------------------------
# a host.llm request reserves at least what the wire will send
# ---------------------------------------------------------------------------

#: What a `host_call` frame can carry once decoded: JSON, with json's default
#: NaN and Infinity tokens (the worker writes frames with `allow_nan=True`).
_frame_values = st.recursive(
    st.none()
    | st.booleans()
    | st.integers(-(10**6), 10**6)
    | st.floats(allow_nan=True, allow_infinity=True)
    | st.text(max_size=8),
    lambda inner: st.lists(inner, max_size=3)
    | st.dictionaries(st.text(max_size=4), inner, max_size=3),
    max_leaves=8,
)


def _nested(depth: int, leaf):
    value = leaf
    for _ in range(depth):
        value = [value]
    return value


_messages = st.lists(
    st.fixed_dictionaries(
        {"role": st.sampled_from(["user", "system"]), "content": st.text(max_size=20)},
        optional={"extra": _frame_values},
    ),
    max_size=3,
)
_requested_caps = st.one_of(
    st.none(),
    st.booleans(),
    st.integers(-3, 10**6),
    st.floats(allow_nan=True),
    st.text(max_size=4),
    st.just([]),
)


_HI = [{"role": "user", "content": "hi"}]

#: How deep the nested value goes. The request is priced through `json.dumps`,
#: which stops at the interpreter's recursion limit: about 990 levels on
#: CPython 3.11, the lowest of the supported interpreters. 600 is within that
#: and past where the recursive node count failed, the depth and the reasons
#: of `test_a_deeply_nested_request_still_gets_a_bound` in test_auto_budget.py.
#: A request deeper than json can write is not priced; the gate runs it alone,
#: which `test_a_call_nobody_can_price_runs_alone` pins.
_DEEP = 600


def _assert_the_request_is_reserved(messages, depth, requested, cap, attempts):
    if depth:
        # Built here rather than drawn: Hypothesis's own printer recurses on it.
        deep = {"role": "user", "content": "", "deep": _nested(depth, 1)}
        messages = [*messages, deep]
    asked: list[dict] = []
    llm = SimpleNamespace(
        provider=None,
        max_tokens=cap,
        provider_attempt_upper_bound=attempts,
        input_token_upper_bound=None,
        max_retries=None,
        total_timeout_s=600,
    )
    config = SimpleNamespace(llm=llm)
    service = LLMService(config, quota_gate=lambda **kw: asked.append(kw))
    spec = {"messages": messages, "max_tokens": requested}

    service._admit(spec, config)

    sent_cap = int(requested) if isinstance(requested, int) and requested > 0 else cap
    request = json.dumps(
        {"messages": messages, "tools": []},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    [reservation] = asked
    assert reservation["projected_output"] >= sent_cap * attempts, reservation
    assert reservation["projected_input"] >= len(request) * attempts, reservation


@given(
    messages=_messages,
    depth=st.sampled_from([0, 1, _DEEP]),
    requested=_requested_caps,
    cap=st.integers(1, 64_000),
    attempts=st.integers(1, 5),
)
@example(messages=_HI, depth=0, requested=0, cap=100, attempts=2)
@example(messages=_HI, depth=0, requested=True, cap=100, attempts=2)
@example(
    messages=[{"role": "user", "content": "hi", "extra": float("nan")}],
    depth=0,
    requested=None,
    cap=100,
    attempts=2,
)
@example(messages=_HI, depth=_DEEP, requested=None, cap=100, attempts=2)
def test_a_host_llm_request_reserves_at_least_what_the_wire_will_send(
    messages, depth, requested, cap, attempts
):
    """Whatever a Cell puts in a `host.llm` request -- a `max_tokens` of 0,
    `true`, a string, a non-finite number or a value nested hundreds deep
    under a key the adapters drop -- the quota is asked to reserve, per
    attempt, at least the request's own JSON in input and at least the
    completion cap the wire will send in output: an unpriceable request is
    never a free one.

    Generalises: e8bfbdfc1, 286e8b64b.
    """
    _assert_the_request_is_reserved(messages, depth, requested, cap, attempts)


@pytest.mark.parametrize(
    "messages",
    [
        _HI,
        [{"role": "user", "content": "hi", "extra": float("nan")}],
    ],
    ids=["nested", "nested-beside-a-nan"],
)
def test_a_deeply_nested_host_llm_request_is_reserved_at_the_default_recursion_limit(
    messages,
):
    """The deep case of the property above, run outside Hypothesis. While a
    property runs, Hypothesis raises the recursion limit to 2,000 frames above
    its own depth, and with that much room a node count that recursed again
    would still price a value nested `_DEEP` deep. Here the limit is the
    interpreter's own.

    Generalises: 286e8b64b.
    """
    _assert_the_request_is_reserved(
        messages, depth=_DEEP, requested=None, cap=100, attempts=2
    )


# ---------------------------------------------------------------------------
# what host.load_skill answered reads as that dict, and slices as its text
# ---------------------------------------------------------------------------

_answers = st.fixed_dictionaries(
    {"name": st.text(max_size=10)},
    optional={
        "content": st.one_of(st.text(max_size=40), st.none(), st.integers()),
        "description": st.text(max_size=10),
        "import": st.text(max_size=10),
        "helpers": st.lists(st.text(max_size=5), max_size=2),
    },
)
_bounds = st.one_of(st.none(), st.integers(-50, 50))


@given(
    answer=_answers,
    start=_bounds,
    stop=_bounds,
    step=st.one_of(st.none(), st.integers(-3, 3).filter(bool)),
)
@example(
    answer={"name": "s", "content": "0123456789"}, start=None, stop=3000, step=None
)
def test_what_load_skill_answered_reads_as_that_dict_and_slices_as_its_text(
    answer, start, stop, step
):
    """What `host.load_skill` returns is the dict the host answered -- equal
    to it, the same JSON, every key reading its value, an absent key a
    `KeyError` -- and a slice of it, the way a model reads guidance
    (`loaded[:3000]`), is that slice of its `content` text.

    Generalises: f587a2a4e.
    """
    host = _Host(lambda method, args: dict(answer))
    loaded = host.load_skill("figure-style")

    assert loaded == answer
    assert json.dumps(loaded) == json.dumps(answer)
    for key, value in answer.items():
        assert loaded[key] == value
    try:
        loaded["no such key"]
    except KeyError:
        pass
    else:  # pragma: no cover - the assertion below names the failure
        raise AssertionError("an absent key read as present")
    text = answer.get("content")
    text = text if isinstance(text, str) else ""
    assert loaded[start:stop:step] == text[start:stop:step]


# ---------------------------------------------------------------------------
# a bash refusal reads back as the reason the host gave
# ---------------------------------------------------------------------------

_reasons = st.one_of(
    st.text(max_size=40),
    st.sampled_from(
        [
            "denied by user",
            "denied by user.",
            "approval timed out.",
            "a loaded Skill limits network access to api.example.org.",
            "the egress allowlist does not include evil.example. ",
            "...",
            "turn cancelled",
        ]
    ),
)


@given(reason=_reasons, tail=st.sampled_from(["", ".", ". ", "..", "\n"]))
@example(reason="denied by user", tail=".")
def test_a_bash_refusal_reads_back_as_the_reason_the_host_gave(reason, tail):
    """A `host.bash` refused by the host tells the Cell one line -- the
    host's reason, then "; command was not executed" -- and the narration
    reads that line back as exactly the reason, its closing period and
    spacing aside, so the user and the model are told the same thing.

    Generalises: 9c52d6740.
    """
    assume("command was not executed" not in reason)
    error = RuntimeError(
        sdk_bash._AUTHORIZE_ERROR_PREFIX + "Permission denied: " + reason + tail
    )
    told = sdk_bash._authorization_failure(error)
    said = " ".join(reason.split()).rstrip(". ")
    suffix = "; command was not executed"
    assert told.endswith(suffix) and "\n" not in told
    assert not told[: -len(suffix)].endswith((".", " ")), told
    assert completions._host_refusal(told) == said


# ---------------------------------------------------------------------------
# a completion bullet is judged by its verb, not its spelling
# ---------------------------------------------------------------------------

#: Completed actions a bullet starts with: regular, irregular, prefixed onto
#: an irregular, hyphenated, and the "'d" a model writes after an acronym.
_PAST = [
    "computed",
    "merged",
    "saved",
    "ran",
    "wrote",
    "built",
    "found",
    "made",
    "took",
    "drew",
    "kept",
    "sent",
    "fit",
    "set",
    "reset",
    "split",
    "reran",
    "rewrote",
    "rebuilt",
    "redid",
    "overwrote",
    "undid",
    "upheld",
    "re-ran",
    "re-read",
    "re-fit",
    "double-checked",
    "log-transformed",
    "qc'd",
]
#: Openings that report no completed action.
_NOT_PAST = [
    "compute",
    "computing",
    "will",
    "rerun",
    "run",
    "output",
    "present",
    "upshot",
    "next",
]
_FOREIGN = ["完成 Wald 检验", "検証した", "Проверил", "Überprüft", "ελέγχθηκε"]


@st.composite
def _bullets(draw):
    verb = draw(st.sampled_from(_PAST + _NOT_PAST))
    accepted = verb in _PAST
    spelled = draw(st.sampled_from([str.lower, str.capitalize, str.upper]))(verb)
    hyphen = draw(st.sampled_from(["-", "‐", "‑"]))
    spelled = spelled.replace("-", hyphen)
    opener, closer = draw(
        st.sampled_from([("", ""), ("**", "**"), ('"', '"'), ("(", ")"), ("`", "`")])
    )
    after = draw(st.sampled_from(["", ",", ":", "."]))
    rest = draw(st.text(alphabet="abcdefghij klmnop0123,.", max_size=20))
    bullet = f"{draw(st.sampled_from(['', '  ']))}{opener}{spelled}{closer}{after} the {rest}"
    if draw(st.booleans()):
        # Another language: the English tense rule does not apply.
        bullet = f"{bullet} {draw(st.sampled_from(_FOREIGN))}"
        accepted = True
    return bullet, accepted


@given(bullets=st.lists(_bullets(), min_size=1, max_size=4))
@example(bullets=[("Re‑ran the stats", True)])
@example(bullets=[("Merged, deduplicated and sorted the reads", True)])
@example(bullets=[("Overwrote the cache", True)])
@example(bullets=[("PyDESeq2 完成 Wald 检验", True)])
@example(bullets=[("Compute the score", False)])
def test_a_completion_bullet_is_judged_by_its_verb_not_its_spelling(bullets):
    """A completion bullet is accepted when it opens with a completed action
    -- regular, irregular, prefixed onto an irregular, hyphenated with any
    hyphen, in any case, inside Markdown or quotes, before a comma -- or
    when it is written in a language the English tense rule does not
    describe; an English bullet that opens with no completed action is
    refused however it is dressed.

    Generalises: 2e0c66c52, 7365de6b5, 12347377b, e2c99278a.
    """
    texts = [text for text, _ in bullets]
    refusal = completion.validate_completion_bullets(texts)
    refused = [text for text, accepted in bullets if not accepted]
    if refused:
        # The first bullet in order that opens with no completed action.
        assert refusal is not None and repr(refused[0]) in refusal, (texts, refusal)
    else:
        assert refusal is None, (texts, refusal)


# ---------------------------------------------------------------------------
# a request for network access is asked about only when it names one host
# ---------------------------------------------------------------------------

_DOMAIN_PIECES = st.sampled_from(
    list("ab.-*?[]!:/@%#1E ") + ["xn--", "::", "https://", "。", "＊", "­", "ı"]
)
_domains = st.lists(_DOMAIN_PIECES, max_size=10).map("".join)
_other_hosts = st.sampled_from(
    ["a", "b", "a.b", "b.a", "ab", "aa", "x.a.b", "a-b", "1", "::1", "e", "a.b.c"]
)


@given(domain=_domains, others=st.lists(_other_hosts, max_size=6))
@example(domain="*", others=["a"])
@example(domain="*.a", others=["x.a"])
@example(domain="a?", others=["ab"])
@example(domain="[ab]", others=["a"])
@example(domain="   ", others=[])
def test_a_network_request_is_asked_about_only_when_it_names_one_host(domain, others):
    """A ``request_network_access`` that reaches the approval card names one
    host: the rule an answer for the session, the project or always would
    save for it is that host, matching no other name -- never empty, never
    every host, never a glob.

    Generalises: 7a9267b5b.
    """
    from openai4s import egress
    from openai4s.host_dispatch import HostDispatcher
    from openai4s.storage.permissions import perm_match

    dispatcher = HostDispatcher.__new__(HostDispatcher)
    refusal = dispatcher._refusal_before_approval(
        "request_network_access", [{"domain": domain}]
    )
    if refusal is not None:
        return
    host = egress.domain_of(domain)
    stored = egress.rule_pattern(host)
    assert host and stored and stored != "*", (domain, host, stored)
    names = others + [stored + "x", "x" + stored, "z." + stored, "", "*"]
    widened = [name for name in names if name != stored and perm_match(name, stored)]
    assert not widened, (domain, stored, widened)


# ---------------------------------------------------------------------------
# a readiness probe answers ready or not, and dials only what it may
# ---------------------------------------------------------------------------

_OWN_PORT = 1234
_PROBE_HOSTS = st.sampled_from(
    ["127.0.0.1", "[::1]", "localhost", "169.254.169.254", "10.0.0.1"]
)
_PORT_TEXTS = st.sampled_from(
    ["1234", "01234", "99999", "+1234", "%201234", "1_234", "-1", "x", "1234x"]
    + ["\t1234", "12\n34", "1234\r", " 1234", "", "65536", "0", "8080"]
)
_OWN_DIAL = re.compile(r"https?://(?:127\.0\.0\.1|\[::1\]|localhost):([0-9]+)/[!-~]*")


def _answers():
    """What the probe's connection does: raises, or answers with a status."""
    return st.one_of(
        st.sampled_from(
            [
                urllib.error.URLError("refused"),
                ConnectionRefusedError(61, "refused"),
                ValueError("no such location"),
                http.client.BadStatusLine("SSH-2.0-OpenSSH_9.6"),
                http.client.RemoteDisconnected("closed"),
                http.client.InvalidURL("control characters"),
            ]
        ),
        st.integers(100, 599),
    )


@pytest.mark.stubbed_backend
@given(
    scheme=st.sampled_from(["http", "https"]),
    host=_PROBE_HOSTS,
    port=_PORT_TEXTS,
    own=st.sampled_from([_OWN_PORT, None]),
    answer=_answers(),
)
@example(scheme="http", host="127.0.0.1", port="99999", own=_OWN_PORT, answer=200)
@example(scheme="http", host="127.0.0.1", port="\t1234", own=_OWN_PORT, answer=200)
@example(
    scheme="http",
    host="127.0.0.1",
    port="1234",
    own=_OWN_PORT,
    answer=http.client.BadStatusLine("SSH-2.0"),
)
def test_a_readiness_probe_answers_ready_or_not_and_dials_only_its_own_port(
    scheme, host, port, own, answer
):
    """Probing an endpoint registered under any URL answers ready or not
    ready -- whatever its port text, and whatever comes back on the line,
    HTTP or not -- and never raises; the only URL dialled past the guards is
    the daemon's own loopback port, written as that port with nothing a
    client would drop or send as it is.

    Generalises: 0df953a0c, 031591a69, 52e2833aa.
    """
    from openai4s.host import endpoints

    dialled = []

    class _Response:
        status = answer if isinstance(answer, int) else None

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def getcode(self):
            return self.status

    class _Opener:
        def open(self, url, timeout=None):
            dialled.append(url)
            if isinstance(answer, BaseException):
                raise answer
            return _Response()

    url = f"{scheme}://{host}:{port}"
    with mock.patch.object(endpoints, "_probe_opener", lambda pin=None: _Opener()):
        ready = endpoints.probe_ready(url, "/health", timeout=0.1, own_port=own)
    assert isinstance(ready, bool), ready
    for target in dialled:
        own_dial = _OWN_DIAL.fullmatch(target)
        assert own is not None and own_dial and int(own_dial[1]) == own, target
    if dialled:
        assert ready == (isinstance(answer, int) and 200 <= answer < 300)
    else:
        assert ready is False


# ---------------------------------------------------------------------------
# the agent's memory tools never hand back, or bring back, what is out of effect
# ---------------------------------------------------------------------------

_TOOLS = ["STAR", "hisat2", "bowtie2", "minimap2", "salmon"]


def _aged(store, memory_id, ms):
    with store._lock:
        store._conn.execute(
            "UPDATE memories SET created_at=?, updated_at=? WHERE memory_id=?",
            (ms, ms, memory_id),
        )
        store._conn.commit()


@given(
    states=st.lists(
        st.sampled_from(["in effect", "expired", "forgotten"]),
        min_size=1,
        max_size=len(_TOOLS),
    ),
    restated=st.sampled_from(["as saved", "lower case", "spaced"]),
)
@example(states=["expired", "in effect"], restated="as saved")
@example(states=["forgotten"], restated="lower case")
def test_the_agents_memory_never_hands_back_or_brings_back_what_is_out_of_effect(
    states, restated
):
    """What the agent's ``memory_search`` finds is exactly the memories in
    effect that match -- never one retention withholds from the prompt as
    expired, nor one a person forgot -- and the agent's ``remember`` of a
    memory a person forgot, however it is re-spelled, saves nothing.

    Generalises: a2a94ee43, 3f4893ab1.
    """
    from openai4s import memory_budget
    from openai4s.host import memory as memory_service
    from openai4s.store import Store

    with tempfile.TemporaryDirectory() as scratch:
        store = Store(Path(scratch) / "memory.db")
        try:
            store.create_project(project_id="alpha", name="alpha")
            frame = store.new_frame(kind="turn", project_id="alpha", status="done")
            expired_at = (
                int(time.time() * 1000) - memory_budget.RETENTION_MS - 86_400_000
            )
            saved = {}
            for tool, state in zip(_TOOLS, states):
                content = f"Align the reads of this project with {tool}"
                row = store.add_memory(content=content, project_id="alpha")
                if state == "expired":
                    _aged(store, row["memory_id"], expired_at)
                elif state == "forgotten":
                    store.memories.forget(row["memory_id"], "alpha")
                saved[row["memory_id"]] = (content, state)

            found = memory_service.search(store, frame, "align reads project")
            in_effect = {i for i, (_c, state) in saved.items() if state == "in effect"}
            assert {row["memory_id"] for row in found["memories"]} == in_effect, found

            for memory_id, (content, state) in saved.items():
                if state != "forgotten":
                    continue
                again = {
                    "as saved": content,
                    "lower case": content.lower(),
                    "spaced": "  " + content.replace(" ", "   ") + " ",
                }[restated]
                before = len(store.memories.candidates(["alpha"]))
                answer = memory_service.remember(store, frame, again)
                assert "error" in answer and memory_id in answer["error"], answer
                assert len(store.memories.candidates(["alpha"])) == before
        finally:
            store.close()
