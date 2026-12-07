"""Property tests for what an external RL trainer is handed and how it is called.

Every property here starts from fixes: the rule each fix established for one
input, stated for all of them.

| bug class | property | fixes |
| --- | --- | --- |
| a reward or cost dropped from, or doubled in, a training dataset | ``test_every_selected_reward_and_cost_lands_exactly_once`` | 7377b7624, 189869277, e324dd804, 3e0706a1e, 494b169c1 |
| a fact joined to a decision or segment that does not exist, dropped silently | ``test_a_dangling_join_is_refused_not_dropped`` | 3e0706a1e |
| an export whose order depends on the order facts were recorded | ``test_an_export_does_not_depend_on_recording_order`` | 1c3483718 |
| a trainer RPC line that kills the server or goes unanswered | ``test_every_rpc_line_gets_one_encodable_answer`` | 62f6448ab |
| a malformed trainer request that reaches the environment | ``test_the_environment_sees_only_well_formed_requests`` | 73e762204 |
| a sampler handed its tools or config in the wrong slot, or its reply misread | ``test_a_sampler_gets_tools_and_config_in_their_own_slots`` | 85da30add, 0054da2fe, 74ec0d696 |
| the same for a legacy positional config slot | ``test_a_legacy_config_slot_gets_the_config`` | 85da30add, and the fix that binds each value by name |
| a provider the adapter cannot call accepted, failing mid-rollout | ``test_a_provider_it_cannot_call_is_refused_at_construction`` | the same fix |
"""

from __future__ import annotations

import inspect
import io
import json
from typing import Any, cast

import pytest
from hypothesis import assume, example, given
from hypothesis import strategies as st

from openai4s.rl import (
    CostRecord,
    DatasetSnapshot,
    Episode,
    ExecutionEvent,
    Observation,
    PolicyAdapter,
    PolicyDecision,
    RewardAnnotation,
    RolloutDataset,
    RolloutEnvironmentAdapter,
    Segment,
    Trajectory,
    TrajectoryRecorder,
)
from openai4s.rl.rollout import _sample
from openai4s.rl.rpc import RPC_METHODS, RolloutRPC, serve

_EPISODE = "ep"

# --- a recorded trajectory --------------------------------------------------


@st.composite
def _facts(draw: Any) -> dict[str, list[Any]]:
    """The facts of one episode, every join pointing at a fact that exists."""
    decisions = [f"d{n}" for n in range(draw(st.integers(1, 4)))]
    segments = [f"s{n}" for n in range(draw(st.integers(0, 4)))]
    maybe_decision = st.sampled_from([None, *decisions])
    maybe_segment = st.sampled_from([None, *segments])
    clock = iter(range(10, 10_000))
    facts: dict[str, list[Any]] = {
        "observations": [
            Observation(
                f"o{n}", _EPISODE, decision, [{"role": "user", "content": "t"}], n
            )
            for n, decision in enumerate(decisions)
        ],
        "decisions": [
            PolicyDecision(
                decision,
                _EPISODE,
                n,
                f"o{n}",
                "prompt",
                "policy",
                "v1",
                {"type": "python", "code": "x = 1"},
                n,
            )
            for n, decision in enumerate(decisions)
        ],
        "segments": [
            Segment(
                segment,
                _EPISODE,
                "phase",
                draw(st.integers(0, 9)),
                decision_id=draw(maybe_decision),
                status="closed",
            )
            for segment in segments
        ],
        "events": [
            ExecutionEvent(
                f"e{n}",
                _EPISODE,
                "cell.completed",
                next(clock),
                decision_id=draw(maybe_decision),
                segment_id=draw(maybe_segment),
                sequence=n + 1,
            )
            for n in range(draw(st.integers(0, 4)))
        ],
        "rewards": [
            RewardAnnotation(
                f"r{n}",
                _EPISODE,
                0.5,
                "science",
                draw(st.sampled_from(["v1", "v1", "v2"])),
                draw(st.integers(0, 9)),
                decision_id=draw(maybe_decision),
                segment_id=draw(maybe_segment),
            )
            for n in range(draw(st.integers(0, 8)))
        ],
        "costs": [
            CostRecord(
                f"c{n}",
                _EPISODE,
                draw(st.integers(0, 9)),
                wall_time_ms=1,
                decision_id=draw(maybe_decision),
            )
            for n in range(draw(st.integers(0, 4)))
        ],
    }
    return facts


def _trajectory(facts: dict[str, list[Any]]) -> Trajectory:
    return Trajectory(
        episode=Episode(_EPISODE, "task", "session", 1, status="completed"),
        observations=tuple(facts["observations"]),
        decisions=tuple(facts["decisions"]),
        segments=tuple(facts["segments"]),
        execution_events=tuple(facts["events"]),
        rewards=tuple(facts["rewards"]),
        costs=tuple(facts["costs"]),
    )


def _dataset(trajectory: Trajectory, view: str | None) -> RolloutDataset:
    snapshot = DatasetSnapshot.from_trajectory(trajectory, "snap", created_at=99)
    if view is None:
        return RolloutDataset.from_trajectory(trajectory, snapshot)
    return RolloutDataset.from_trajectory(
        trajectory, snapshot, verifier="science", verifier_version=view
    )


@given(facts=_facts(), view=st.sampled_from([None, "v1"]))
def test_every_selected_reward_and_cost_lands_exactly_once(
    facts: dict[str, list[Any]], view: str | None
) -> None:
    """Each selected reward and each cost reaches the trainer exactly once.

    In the JSONL stream a trainer reads, a reward joined to a decision is on
    that decision's sample, a segment-only reward in the envelope's
    ``segment_rewards`` (whether or not a decision touched the segment), an
    episode reward in ``episode_rewards``; a cost is on its decision's sample
    or in ``episode_costs``. None is dropped, none appears twice, and a
    reward the verifier view does not select appears nowhere.

    Generalises: 7377b7624, 189869277, e324dd804, 3e0706a1e, 494b169c1.
    """
    dataset = _dataset(_trajectory(facts), view)
    header, *samples = [json.loads(line) for line in dataset.jsonl().splitlines()]

    placed: list[tuple[str, str]] = []
    for sample in samples:
        placed += [
            (r["annotation_id"], sample["decision_id"]) for r in sample["rewards"]
        ]
    placed += [(r["annotation_id"], "segment") for r in header["segment_rewards"]]
    placed += [(r["annotation_id"], "episode") for r in header["episode_rewards"]]
    expected = [
        (
            reward.annotation_id,
            reward.decision_id
            or ("segment" if reward.segment_id is not None else "episode"),
        )
        for reward in facts["rewards"]
        if view is None or reward.verifier_version == view
    ]
    assert sorted(placed) == sorted(expected)

    costs = [(c["cost_id"], s["decision_id"]) for s in samples for c in s["costs"]]
    costs += [(c["cost_id"], "episode") for c in header["episode_costs"]]
    assert sorted(costs) == sorted(
        (cost.cost_id, cost.decision_id or "episode") for cost in facts["costs"]
    )


_DANGLING = ["reward-decision", "reward-segment", "event-decision", "cost-decision"]


@given(
    facts=_facts(),
    dangling=st.sampled_from(_DANGLING),
    view=st.sampled_from([None, "v1"]),
)
@example(
    facts={
        "observations": [
            Observation("o0", _EPISODE, "d0", [{"role": "user", "content": "t"}], 0)
        ],
        "decisions": [
            PolicyDecision(
                "d0", _EPISODE, 0, "o0", "p", "policy", "v1", {"type": "python"}, 0
            )
        ],
        "segments": [],
        "events": [],
        "rewards": [],
        "costs": [],
    },
    dangling="reward-decision",
    view="v1",
).via("3e0706a1e")
def test_a_dangling_join_is_refused_not_dropped(
    facts: dict[str, list[Any]], dangling: str, view: str | None
) -> None:
    """A selected fact joined to a decision or segment that does not exist is refused.

    A reward, execution event or cost that names a missing decision, or a
    reward that names a missing segment, makes the dataset build raise
    ``ValueError``; it is never left out of an otherwise valid dataset.

    Generalises: 3e0706a1e.
    """
    if dangling == "reward-decision":
        facts["rewards"].append(
            RewardAnnotation(
                "r-x", _EPISODE, 0.1, "science", "v1", 50, decision_id="missing"
            )
        )
    elif dangling == "reward-segment":
        facts["rewards"].append(
            RewardAnnotation(
                "r-x", _EPISODE, 0.1, "science", "v1", 50, segment_id="missing"
            )
        )
    elif dangling == "event-decision":
        sequence = len(facts["events"]) + 1
        facts["events"].append(
            ExecutionEvent(
                "e-x",
                _EPISODE,
                "cell.completed",
                50,
                decision_id="missing",
                sequence=sequence,
            )
        )
    else:
        facts["costs"].append(
            CostRecord("c-x", _EPISODE, 50, wall_time_ms=1, decision_id="missing")
        )

    with pytest.raises(ValueError, match="unknown"):
        _dataset(_trajectory(facts), view)


@given(facts=_facts(), data=st.data())
def test_an_export_does_not_depend_on_recording_order(
    facts: dict[str, list[Any]], data: Any
) -> None:
    """The same facts recorded in any order export the same trajectory bytes.

    Generalises: 1c3483718.
    """

    def recorded(order: list[tuple[str, Any]]) -> str:
        recorder = TrajectoryRecorder(Episode(_EPISODE, "task", "session", 1))
        for kind, fact in order:
            getattr(recorder, f"add_{kind}")(fact)
        # Events carry their own sequence, which must increase as recorded.
        for event in facts["events"]:
            recorder.add_event(event)
        return recorder.snapshot().sha256()

    order = [
        (kind, fact)
        for kind, key in (
            ("observation", "observations"),
            ("decision", "decisions"),
            ("segment", "segments"),
            ("reward", "rewards"),
            ("cost", "costs"),
        )
        for fact in facts[key]
    ]
    shuffled = data.draw(st.permutations(order))

    assert recorded(list(shuffled)) == recorded(order)


# --- the trainer's JSON-lines RPC -------------------------------------------


class _Environment(RolloutEnvironmentAdapter):
    """An environment that records what the RPC layer hands it."""

    def __init__(self) -> None:  # no RolloutEnvironment behind it
        self.calls: list[tuple[str, tuple, dict]] = []

    def _record(self, method: str, *args: Any, **kwargs: Any) -> dict[str, Any]:
        self.calls.append((method, args, kwargs))
        return {"method": method}

    def reset(self, request: Any) -> dict[str, Any]:
        return self._record("reset", request)

    def observe(self) -> dict[str, Any]:
        return self._record("observe")

    def step(self, reply: Any, **kwargs: Any) -> dict[str, Any]:
        return self._record("step", reply, **kwargs)

    def finish(self, status: str = "completed") -> dict[str, Any]:
        return self._record("finish", status)

    def export(self, format_name: str = "json") -> dict[str, Any]:  # type: ignore[override]
        return self._record("export", format_name)

    def release(self) -> dict[str, Any]:  # type: ignore[override]
        return self._record("release")

    def rewards(self, **kwargs: Any) -> dict[str, Any]:  # type: ignore[override]
        return self._record("rewards", **kwargs)

    def costs(self) -> dict[str, Any]:  # type: ignore[override]
        return self._record("costs")

    def recover(self, request_id: str, *, step_id: str | None = None) -> dict[str, Any]:
        return self._record("recover", request_id, step_id=step_id)

    def result(self, request_id: str) -> dict[str, Any]:
        return self._record("result", request_id)

    def step_result(self, request_id: str, step_id: str) -> dict[str, Any]:
        return self._record("step_result", request_id, step_id)


_JSON = st.recursive(
    st.one_of(
        st.none(),
        st.booleans(),
        st.integers(-3, 3),
        st.sampled_from(["", "completed", "running", "x", "é", "\ud800", "json"]),
    ),
    lambda inner: st.one_of(
        st.lists(inner, max_size=3),
        st.dictionaries(
            st.sampled_from(["content", "text", "reply", "status", "k"]),
            inner,
            max_size=3,
        ),
    ),
    max_leaves=6,
)
_PARAM_KEYS = [
    "reply",
    "observation",
    "step_id",
    "expected_turn",
    "status",
    "format",
    "verifier",
    "verifier_version",
    "request_id",
    "episode",
    "unknown",
]


@st.composite
def _request(draw: Any) -> dict[str, Any]:
    request: dict[str, Any] = {
        "method": draw(st.sampled_from([*sorted(RPC_METHODS), "nope", 3])),
    }
    if draw(st.booleans()):
        request["jsonrpc"] = draw(st.sampled_from(["2.0", "2.0", "1.0", None]))
    request["id"] = draw(
        st.one_of(
            st.integers(0, 9),
            st.sampled_from(["a", "é", "\ud800", None, True, 1.5]),
            st.lists(st.integers(), max_size=1),
        )
    )
    if draw(st.integers(0, 5)) == 0:
        del request["id"]
    params = draw(
        st.one_of(
            st.dictionaries(st.sampled_from(_PARAM_KEYS), _JSON, max_size=3),
            _JSON,
        )
    )
    if draw(st.integers(0, 4)) > 0:
        request["params"] = params
    return request


_LIMIT = 200_000
_LINE = st.one_of(
    _request().map(json.dumps),
    _request().map(json.dumps),
    _request().map(lambda value: json.dumps(value, ensure_ascii=False)),
    st.sampled_from(
        [
            "{",
            "not json",
            "\ud800",
            '{"id": 1, "method": "observe", "params": {}} \udfff',
            "NaN",
            "[]",
            "   ",
            "",
            "é",
        ]
    ),
    st.integers(1_000, 120_000).map(lambda depth: "[" * depth + "]" * depth),
    st.just("x" * (_LIMIT + 7)),
)


@pytest.mark.stubbed_backend
@given(lines=st.lists(_LINE, min_size=1, max_size=8))
@example(lines=['{"id": 1, "method": "observe"}', "\ud800", "[" * 50_000]).via(
    "62f6448ab"
)
@example(lines=['{"id": "\\ud800", "method": "observe"}']).via("62f6448ab")
def test_every_rpc_line_gets_one_encodable_answer(lines: list[str]) -> None:
    """Every non-blank line a trainer sends gets one UTF-8 JSON answer, in order.

    Malformed JSON, a lone surrogate, nesting deep enough to exhaust the
    parser's recursion, an oversized line, or an id the server echoes back:
    ``serve`` never raises, answers each non-blank line exactly once with a
    JSON object that encodes as UTF-8, and echoes the id of each request it
    dispatched.

    Generalises: 62f6448ab.
    """
    reader = io.StringIO("".join(line + "\n" for line in lines))
    writer = io.StringIO()

    sent = serve(_Environment(), reader, writer, max_line_bytes=_LIMIT)

    asked = [line for line in lines if line.strip()]
    answers = writer.getvalue().splitlines()
    assert sent == len(asked) == len(answers)
    for line, answer in zip(asked, answers):
        answer.encode("utf-8")
        reply = json.loads(answer)
        assert reply["jsonrpc"] == "2.0" and isinstance(reply["ok"], bool)
        try:
            request = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if reply["ok"]:
            assert reply["id"] == request["id"]


@pytest.mark.stubbed_backend
@given(request=_request())
@example(request={"id": 1, "method": "step", "params": {"reply": "text"}}).via(
    "73e762204"
)
@example(request={"id": 2, "method": "finish", "params": {"status": "running"}}).via(
    "73e762204"
)
def test_the_environment_sees_only_well_formed_requests(request: dict) -> None:
    """A request reaches the environment only when it is well formed.

    A step reaches it only with a reply that is a JSON object and only known
    parameters; a finish only with a terminal, non-empty status; a recovery
    only with non-empty ids. Anything else is answered with an error and
    leaves the environment untouched, and every answer that reached it is a
    success.

    Generalises: 73e762204.
    """
    environment = _Environment()

    answer = RolloutRPC(environment).dispatch(request)

    assert answer["ok"] is bool(environment.calls)
    for method, args, kwargs in environment.calls:
        params = request.get("params", {})
        assert method == request["method"]
        if method == "step":
            assert isinstance(args[0], dict)
            assert set(params) <= {"reply", "observation", "step_id", "expected_turn"}
        if method == "finish":
            assert isinstance(args[0], str) and args[0] not in ("", "running")
        if method in {"recover", "result", "step_result"}:
            assert all(isinstance(value, str) and value for value in args)


# --- a sampler's calling convention -----------------------------------------

_UNSET = object()
_KINDS = [
    inspect.Parameter.POSITIONAL_ONLY,
    inspect.Parameter.POSITIONAL_OR_KEYWORD,
    inspect.Parameter.KEYWORD_ONLY,
]


class _Sampler:
    """A callable whose signature is drawn; it records how it was bound."""

    def __init__(self, signature: inspect.Signature, reply: dict) -> None:
        self.__signature__ = signature
        self.reply = reply
        self.bound: dict[str, Any] | None = None

    def __call__(self, *args: Any, **kwargs: Any) -> dict:
        self.bound = dict(self.__signature__.bind(*args, **kwargs).arguments)
        return self.reply


class _Provider:
    def __init__(self, generate: _Sampler) -> None:
        self.generate = generate


def _signature(slots: list[tuple[str, Any]], var_keyword: bool) -> inspect.Signature:
    positional_only = any(kind == _KINDS[0] for _, kind in slots)
    parameters = [inspect.Parameter("observation", _KINDS[0 if positional_only else 1])]
    for name, kind in sorted(slots, key=lambda slot: _KINDS.index(slot[1])):
        parameters.append(inspect.Parameter(name, kind, default=_UNSET))
    if var_keyword:
        parameters.append(inspect.Parameter("extra", inspect.Parameter.VAR_KEYWORD))
    return inspect.Signature(parameters)


@st.composite
def _reply(draw: Any) -> tuple[dict, str, Any]:
    """A provider reply in any documented spelling, with what it means."""
    content = draw(st.sampled_from(["", "done", "x = 1"]))
    reply: dict[str, Any] = {}
    spelling = draw(st.sampled_from(["content", "text", "both"]))
    if spelling in ("content", "both"):
        reply["content"] = content
    if spelling in ("text", "both"):
        reply["text"] = content if spelling == "text" else "an alias that loses"
    logprobs: Any = None
    lp_spelling = draw(st.sampled_from([None, "token_logprobs", "logprobs", "both"]))
    if lp_spelling == "logprobs":
        logprobs = reply["logprobs"] = [-1.0]
    elif lp_spelling == "token_logprobs":
        logprobs = reply["token_logprobs"] = [-0.5, -0.25]
    elif lp_spelling == "both":
        logprobs = reply["token_logprobs"] = [-0.5, -0.25]
        reply["logprobs"] = [-9.0]
    return reply, content, logprobs


@given(
    door=st.sampled_from(["policy", "sampler"]),
    tools_kind=st.sampled_from([None, *_KINDS]),
    config=st.sampled_from([None, "config", "sampling_config"]),
    config_kind=st.sampled_from(_KINDS),
    config_first=st.booleans(),
    var_keyword=st.booleans(),
    reply=_reply(),
)
@example(
    door="policy",
    tools_kind=inspect.Parameter.POSITIONAL_ONLY,
    config="sampling_config",
    config_kind=inspect.Parameter.KEYWORD_ONLY,
    config_first=False,
    var_keyword=False,
    reply=({"text": "done", "logprobs": [-1.0]}, "done", [-1.0]),
).via("85da30add")
def test_a_sampler_gets_tools_and_config_in_their_own_slots(
    door: str,
    tools_kind: Any,
    config: str | None,
    config_kind: Any,
    config_first: bool,
    var_keyword: bool,
    reply: tuple[dict, str, Any],
) -> None:
    """A sampler gets the observation, tools and config each in its own slot.

    Whatever kind of parameter a policy provider's ``generate`` (or a rollout
    sampler) declares for ``tools`` and for ``config``/``sampling_config``,
    or ``**kwargs`` in their place, each value lands where it was declared and
    nowhere else; a provider's reply read under its ``text``/``logprobs``
    aliases means what its canonical ``content``/``token_logprobs`` would, and
    the canonical spelling wins when both are given.

    Generalises: 85da30add, 0054da2fe, 74ec0d696.
    """
    raw, content, logprobs = reply
    # A provider with a positional-or-keyword `tools` and no config slot is
    # the legacy positional family: `test_a_legacy_config_slot_gets_the_config`.
    assume(
        door == "sampler"
        or config is not None
        or var_keyword
        or tools_kind != inspect.Parameter.POSITIONAL_OR_KEYWORD
    )
    slots: list[tuple[str, Any]] = []
    if tools_kind is not None:
        slots.append(("tools", tools_kind))
    if door == "policy" and config is not None:
        # Two positional-only slots bind in declaration order; the legacy
        # positional family is `test_a_legacy_config_slot_gets_the_config`.
        both_positional = config_kind == tools_kind == inspect.Parameter.POSITIONAL_ONLY
        slot = (config, config_kind)
        slots.insert(0 if config_first and not both_positional else len(slots), slot)
    sampler = _Sampler(_signature(slots, var_keyword), raw)
    observation = cast(Any, ({"role": "user", "content": "go"},))
    tools = ({"name": "python"},)
    settings = {"temperature": 0.25}

    if door == "policy":
        adapter = PolicyAdapter(_Provider(sampler), "policy", "v7", settings)  # type: ignore[arg-type]
        sampled = adapter.sample(observation, tools=tools)
    else:
        _sample(sampler, observation, tools)  # type: ignore[arg-type]

    bound = sampler.bound
    assert bound is not None
    extra = bound.get("extra", {})
    assert bound["observation"] == observation
    if tools_kind is not None:
        assert bound["tools"] == tools
    elif var_keyword:
        assert extra["tools"] == tools
    if door == "sampler":
        return
    if config is not None:
        assert bound[config] == settings
    elif var_keyword:
        assert extra["config"] == settings
    assert sampled.content == content
    assert sampled.extra.get("token_logprobs") == logprobs
    assert sampled.extra["behavior_logprobs_available"] is (logprobs is not None)
    assert sampled.extra["sampling_config"] == settings


#: Provider signatures a positional config fallback must not break: the
#: parameters after ``observation``, and where the config should land.
_LEGACY_SHAPES = {
    # def generate(self, observation, tools=()): no config slot at all.
    "tools-only": ([("tools", inspect.Parameter.POSITIONAL_OR_KEYWORD)], None),
    # def generate(self, observation, tools, settings): an unnamed config slot.
    "tools-then-settings": (
        [
            ("tools", inspect.Parameter.POSITIONAL_OR_KEYWORD),
            ("settings", inspect.Parameter.POSITIONAL_OR_KEYWORD),
        ],
        "settings",
    ),
    # def generate(self, observation, config, tools, /): declared config first.
    "config-then-tools": (
        [
            ("config", inspect.Parameter.POSITIONAL_ONLY),
            ("tools", inspect.Parameter.POSITIONAL_ONLY),
        ],
        "config",
    ),
    # def generate(self, observation, tools, settings, verbose=False): an
    # unnamed config slot beside an option it must leave alone.
    "settings-beside-an-option": (
        [
            ("tools", inspect.Parameter.POSITIONAL_OR_KEYWORD),
            ("settings", inspect.Parameter.POSITIONAL_OR_KEYWORD),
            ("verbose", inspect.Parameter.POSITIONAL_OR_KEYWORD),
        ],
        "settings",
    ),
    # def generate(self, observation, seed=0, tools=(), /, *, config): a
    # positional-only option before the tools, which keeps its default.
    "option-before-positional-tools": (
        [
            ("seed", inspect.Parameter.POSITIONAL_ONLY),
            ("tools", inspect.Parameter.POSITIONAL_ONLY),
            ("config", inspect.Parameter.KEYWORD_ONLY),
        ],
        "config",
    ),
}


@given(shape=st.sampled_from(sorted(_LEGACY_SHAPES)))
@example(shape="tools-only")
def test_a_legacy_config_slot_gets_the_config(shape: str) -> None:
    """A provider with a tools slot gets the tools there, and its config slot the config.

    For every legacy provider shape -- a tools slot and no config slot, an
    unnamed positional config slot (alone or beside an option), a
    positional-only config before the tools, a positional-only option before
    the tools -- the tools land in ``tools``, the config in the slot that
    takes it and nowhere else, and every other parameter keeps its default.
    Before the fix the config was passed by position whenever a provider had
    a positional slot left over, so the first two shapes raised "multiple
    values for 'tools'" and the third got the tools as its config.

    Generalises: 85da30add.
    """
    slots, config_name = _LEGACY_SHAPES[shape]
    parameters = [
        inspect.Parameter("observation", inspect.Parameter.POSITIONAL_ONLY),
        *(inspect.Parameter(name, kind, default=_UNSET) for name, kind in slots),
    ]
    sampler = _Sampler(inspect.Signature(parameters), {"content": "done"})
    settings = {"temperature": 0.25}
    tools = ({"name": "python"},)

    PolicyAdapter(_Provider(sampler), "policy", "v7", settings).sample(  # type: ignore[arg-type]
        cast(Any, ({"role": "user", "content": "go"},)), tools=tools
    )

    assert sampler.bound is not None
    assert sampler.bound["tools"] == tools
    if config_name is not None:
        assert sampler.bound[config_name] == settings
    for name, _kind in slots:
        if name not in {"tools", config_name}:
            assert sampler.bound.get(name, _UNSET) is _UNSET


def _required(name: str, kind: Any) -> inspect.Parameter:
    return inspect.Parameter(name, kind)


@pytest.mark.parametrize(
    "parameters",
    [
        # A required option the adapter has no value for.
        [
            _required("observation", _KINDS[1]),
            _required("tools", _KINDS[1]),
            _required("config", _KINDS[1]),
            _required("seed", _KINDS[1]),
        ],
        [_required("observation", _KINDS[1]), _required("seed", _KINDS[2])],
        # No positional slot for the observation.
        [_required("observation", _KINDS[2])],
        [],
        None,
    ],
    ids=[
        "required-option",
        "required-keyword",
        "keyword-observation",
        "none",
        "no-generate",
    ],
)
def test_a_provider_it_cannot_call_is_refused_at_construction(
    parameters: list[inspect.Parameter] | None,
) -> None:
    """A provider whose ``generate`` the adapter cannot fill is refused up front.

    A required parameter that is neither the observation, ``tools`` nor the
    config, an observation that cannot be passed by position, or no
    ``generate`` at all: ``PolicyAdapter`` raises ``TypeError`` when it is
    built, not on the first sample of a rollout, and never calls it.
    """
    provider: Any
    if parameters is None:
        provider = object()
    else:
        sampler = _Sampler(inspect.Signature(parameters), {"content": "done"})
        provider = _Provider(sampler)
    with pytest.raises(TypeError):
        PolicyAdapter(provider, "policy", "v7", {"temperature": 0.25})
    if parameters is not None:
        assert sampler.bound is None
