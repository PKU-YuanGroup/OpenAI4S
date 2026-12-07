"""Provider/model capability metadata and normalized token accounting.

This module deliberately contains no transport or configuration imports.  It
is safe to use from the CLI, context budgeting, settings UI, and provider
adapters without creating an import cycle.  The built-in catalogue describes
what OpenAI4S' *adapter* currently supports; it does not claim every feature a
remote vendor may expose through a different SDK.
"""

from __future__ import annotations

import ipaddress
import json
import threading
from contextlib import contextmanager
from dataclasses import asdict, dataclass, fields, replace
from typing import Any, Iterator, Mapping
from urllib.parse import urlsplit

from openai4s.endpoint_identity import endpoint_sha256, normalize_endpoint


class CapabilityError(ValueError):
    """A capability lookup, override, or requested feature is invalid."""


SUPPORTED_WIRES = frozenset({"openai", "responses", "anthropic", "gemini"})

#: Bump when the probe's tiny request shape changes so old receipts go stale.
#: 2: the tool-call probe's completion budget rose from 32 to
#: `CAPABILITY_PROBE_MAX_TOKENS`, so a version-1 "unknown" asks for a re-test.
PROBE_VERSION = 2

#: Completion budget of the tool-call probe. Reasoning models count their
#: thinking against it before they emit the call's arguments.
CAPABILITY_PROBE_MAX_TOKENS = 256

#: The only tool a capability probe may name.  Schema is verified; the tool
#: is never executed.
CAPABILITY_PROBE_TOOL = {
    "name": "openai4s_capability_probe",
    "description": "Acknowledge this capability probe. Do not perform any other action.",
    "input_schema": {
        "type": "object",
        "properties": {"ok": {"type": "boolean"}},
        "required": ["ok"],
        "additionalProperties": False,
    },
}

EVIDENCE_TRUE = "true"
EVIDENCE_FALSE = "false"
EVIDENCE_UNKNOWN = "unknown"

#: Where an effective boolean came from, in the read-only projection.
#:
#: ``catalog`` is the adapter/registry default (and is therefore *not* a
#: measurement); ``explicit_override`` is a configured value that evidence must
#: never silently rewrite; ``probe`` is positive exact-endpoint evidence.  A
#: non-positive observation is not a source: it withdraws a ``probe`` promotion
#: and the field falls back to whatever the catalogue or an override says.
EFFECTIVE_SOURCE_CATALOG = "catalog"
EFFECTIVE_SOURCE_OVERRIDE = "explicit_override"
EFFECTIVE_SOURCE_PROBE = "probe"

#: The fields `explain_model_capabilities` reports (plan appendix B.3).
#:
#: Probe evidence in this version exists only for these two; everything else is
#: a catalogue or an explicit-override decision and is deliberately not part of
#: the published projection.
EFFECTIVE_CAPABILITY_FIELDS = ("tool_calling", "streaming")

#: Closed set of protocol-level "this wire cannot do that" codes.  Timeout,
#: auth failure, and 5xx must not be listed here — those are unknown.
_UNSUPPORTED_FEATURE_CODES = frozenset(
    {
        "unsupported_parameter",
        "unknown_parameter",
        "tool_use_not_supported",
        "tools_not_supported",
        "streaming_not_supported",
        "invalid_tool",
    }
)


@dataclass(frozen=True, slots=True)
class UsageMapping:
    """Candidate provider paths for each canonical usage counter.

    Paths use dotted object notation.  The first present value wins, allowing a
    provider family to accept both its native response and OpenAI-compatible
    proxy variants without leaking those wire-specific names to callers.
    """

    input_tokens: tuple[str, ...]
    output_tokens: tuple[str, ...]
    cache_read: tuple[str, ...] = ()
    cache_write: tuple[str, ...] = ()
    reasoning_tokens: tuple[str, ...] = ()
    total_tokens: tuple[str, ...] = ()
    # The Anthropic Messages wire reports ``input_tokens`` as the *uncached*
    # remainder only; OpenAI and Gemini report the whole prompt with the
    # cached part as a subset.  Set this so the canonical ``input_tokens``
    # always means the whole prompt, which is what a context estimate is
    # calibrated against and what a cost table prices.
    input_excludes_cache: bool = False


@dataclass(frozen=True, slots=True)
class CostMetadata:
    """Optional public price metadata, expressed per one million tokens.

    Prices change independently of code.  Unknown prices remain ``None`` and
    can be supplied by a deployment-level capability override; they are never
    guessed.  ``source`` and ``as_of`` make user-supplied price tables auditable.
    """

    currency: str = "USD"
    input_per_million: float | None = None
    output_per_million: float | None = None
    cache_read_per_million: float | None = None
    cache_write_per_million: float | None = None
    source: str | None = None
    as_of: str | None = None


@dataclass(frozen=True, slots=True)
class ProviderCapabilities:
    """Stable capability description for one configured provider adapter."""

    provider: str
    wire: str
    default_base_url: str
    default_model: str
    context_window_tokens: int | None
    max_output_tokens: int | None
    tool_calling: bool
    parallel_tool_calls: bool
    strict_tool_schema: bool
    vision: bool
    audio: bool
    reasoning: bool
    streaming: bool
    usage_mapping: UsageMapping
    cost: CostMetadata = CostMetadata()
    custom_endpoint: bool = False
    local_endpoint: bool = False
    #: Offer the Engine's ``run_cell`` beside the tools from the first call:
    #: given tools, this model calls one rather than writing a fenced cell.
    cell_tool: bool = False

    @property
    def context_limit(self) -> int | None:
        """Concise compatibility alias used by capability-aware schedulers."""
        return self.context_window_tokens

    @property
    def output_limit(self) -> int | None:
        return self.max_output_tokens

    def as_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable snapshot, safe for UI/API responses."""
        return asdict(self)


@dataclass(frozen=True, slots=True)
class ModelCapabilities:
    """Effective capabilities for a concrete provider/model/endpoint tuple."""

    provider: str
    model: str
    wire: str
    endpoint: str
    context_window_tokens: int | None
    max_output_tokens: int | None
    tool_calling: bool
    parallel_tool_calls: bool
    strict_tool_schema: bool
    vision: bool
    audio: bool
    reasoning: bool
    streaming: bool
    usage_mapping: UsageMapping
    cost: CostMetadata = CostMetadata()
    custom_endpoint: bool = False
    local_endpoint: bool = False
    #: Offer the Engine's ``run_cell`` beside the tools from the first call:
    #: given tools, this model calls one rather than writing a fenced cell.
    cell_tool: bool = False

    @property
    def context_limit(self) -> int | None:
        return self.context_window_tokens

    @property
    def output_limit(self) -> int | None:
        return self.max_output_tokens

    @property
    def usable_context_tokens(self) -> int | None:
        """Context available after reserving the model's maximum output."""
        if self.context_window_tokens is None:
            return None
        return max(0, self.context_window_tokens - (self.max_output_tokens or 0))

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class CapabilityCacheInfo:
    hits: int
    misses: int
    provider_entries: int
    model_entries: int
    generation: int


_OPENAI_USAGE = UsageMapping(
    input_tokens=("prompt_tokens", "input_tokens"),
    output_tokens=("completion_tokens", "output_tokens"),
    cache_read=(
        "prompt_tokens_details.cached_tokens",
        "input_tokens_details.cached_tokens",
        "cache_read_input_tokens",
        "cache_read_tokens",
        "cache_read",
    ),
    cache_write=(
        "prompt_tokens_details.cache_write_tokens",
        "input_tokens_details.cache_write_tokens",
        "cache_creation_input_tokens",
        "cache_write_input_tokens",
        "cache_write_tokens",
        "cache_write",
    ),
    reasoning_tokens=(
        "completion_tokens_details.reasoning_tokens",
        "output_tokens_details.reasoning_tokens",
        "reasoning_tokens",
    ),
    total_tokens=("total_tokens",),
)

_ANTHROPIC_USAGE = UsageMapping(
    input_tokens=("input_tokens", "prompt_tokens"),
    output_tokens=("output_tokens", "completion_tokens"),
    cache_read=("cache_read_input_tokens", "cache_read_tokens", "cache_read"),
    cache_write=(
        "cache_creation_input_tokens",
        "cache_write_input_tokens",
        "cache_write_tokens",
        "cache_write",
    ),
    reasoning_tokens=("reasoning_tokens",),
    total_tokens=("total_tokens",),
    input_excludes_cache=True,
)

_GEMINI_USAGE = UsageMapping(
    input_tokens=("promptTokenCount", "input_tokens", "prompt_tokens"),
    output_tokens=("candidatesTokenCount", "output_tokens", "completion_tokens"),
    cache_read=(
        "cachedContentTokenCount",
        "cache_read_tokens",
        "cache_read",
    ),
    cache_write=("cache_write_tokens", "cache_write"),
    reasoning_tokens=("thoughtsTokenCount", "reasoning_tokens"),
    total_tokens=("totalTokenCount", "total_tokens"),
)


# Limits are conservative adapter defaults.  A model/deployment override is the
# authoritative mechanism for aliases, dated releases, enterprise extensions,
# or self-hosted endpoints.  Price fields intentionally remain unknown.
_BUILTIN_PROVIDERS: dict[str, ProviderCapabilities] = {
    "ark": ProviderCapabilities(
        provider="ark",
        wire="openai",
        default_base_url="https://ark.cn-beijing.volces.com/api/plan/v3",
        default_model="doubao-seed-2.1-pro",
        context_window_tokens=262_144,
        max_output_tokens=32_768,
        tool_calling=True,
        parallel_tool_calls=True,
        strict_tool_schema=False,
        vision=True,
        audio=False,
        reasoning=True,
        streaming=True,
        usage_mapping=_OPENAI_USAGE,
        # `cell_tool` (G-133): the same behaviour that earned StepFun the
        # standing offer, measured on `doubao-seed-evolving` in two real Web
        # runs of one data-analysis task. Each reply said it would now run
        # code and sent a native tool instead: eight file-paging calls and
        # 136k input tokens before the first cell in one run; in the other,
        # seven identical `write_todos` calls until the no-progress circuit
        # ended the turn with no cell run at all. The on-demand offer needs
        # two consecutive replies that draw the announced-cell note, and the
        # model's wording ("现在用代码…", or no text) broke the streak.
        cell_tool=True,
    ),
    # StepFun's Step Plan (subscription) channel. The pay-as-you-go channel is
    # the same host under `/v1` and bills a separate quota: a plan key sent
    # there is answered 402 `quota_exceeded`, so the default has to be the plan.
    # The limits are the Step 3.x ones; `_BUILTIN_MODELS` has Step 5's window.
    #
    # `cell_tool`: asked for a computation on the Agent's own first request,
    # the plan's text models sent a cell on 4 replies of 42 (the rest were
    # write_file, filler and background calls, or a finalize_response with
    # numbers no cell produced) and on 42 of 42 with run_cell declared.
    # `tool_choice` cannot stand in for it: the endpoint accepts a forced
    # choice, and "none", and ignores both.
    "stepfun": ProviderCapabilities(
        provider="stepfun",
        wire="openai",
        default_base_url="https://api.stepfun.ai/step_plan/v1",
        default_model="step-5-preview",
        context_window_tokens=256_000,
        max_output_tokens=64_000,
        tool_calling=True,
        parallel_tool_calls=True,
        strict_tool_schema=False,
        vision=True,
        audio=False,
        reasoning=True,
        streaming=True,
        usage_mapping=_OPENAI_USAGE,
        cell_tool=True,
    ),
    "chatgpt": ProviderCapabilities(
        provider="chatgpt",
        wire="openai",
        default_base_url="https://api.openai.com/v1",
        default_model="gpt-5",
        context_window_tokens=400_000,
        max_output_tokens=128_000,
        tool_calling=True,
        parallel_tool_calls=True,
        strict_tool_schema=True,
        vision=True,
        audio=False,
        reasoning=True,
        streaming=True,
        usage_mapping=_OPENAI_USAGE,
    ),
    "openai_responses": ProviderCapabilities(
        provider="openai_responses",
        wire="responses",
        default_base_url="https://api.openai.com/v1",
        default_model="gpt-5",
        context_window_tokens=400_000,
        max_output_tokens=128_000,
        tool_calling=True,
        parallel_tool_calls=True,
        strict_tool_schema=True,
        # This reflects the current local Responses message adapter, which is
        # text/tool-only even though the upstream API supports image inputs.
        vision=False,
        audio=False,
        reasoning=True,
        streaming=True,
        usage_mapping=_OPENAI_USAGE,
    ),
    "claude": ProviderCapabilities(
        provider="claude",
        wire="anthropic",
        default_base_url="https://api.anthropic.com",
        default_model="claude-sonnet-4-5",
        context_window_tokens=200_000,
        max_output_tokens=64_000,
        tool_calling=True,
        parallel_tool_calls=True,
        strict_tool_schema=False,
        vision=True,
        audio=False,
        reasoning=True,
        streaming=True,
        usage_mapping=_ANTHROPIC_USAGE,
    ),
    "gemini": ProviderCapabilities(
        provider="gemini",
        wire="gemini",
        default_base_url="https://generativelanguage.googleapis.com",
        default_model="gemini-2.5-flash",
        context_window_tokens=1_048_576,
        max_output_tokens=65_536,
        tool_calling=True,
        parallel_tool_calls=True,
        strict_tool_schema=False,
        vision=True,
        audio=False,
        reasoning=True,
        streaming=False,
        usage_mapping=_GEMINI_USAGE,
    ),
    "ollama": ProviderCapabilities(
        provider="ollama",
        wire="openai",
        default_base_url="https://ollama.com/v1",
        default_model="gemma4:31b",
        # Limits depend on the selected model and local server configuration.
        context_window_tokens=None,
        max_output_tokens=None,
        tool_calling=True,
        parallel_tool_calls=True,
        strict_tool_schema=False,
        vision=True,
        audio=False,
        reasoning=True,
        streaming=True,
        usage_mapping=_OPENAI_USAGE,
    ),
}


# Exact-model entries only contain facts that differ from their provider
# defaults.  Prefix/fuzzy matching is intentionally avoided: dated model ids
# must never silently inherit a capability merely because their names look alike.
_BUILTIN_MODELS: dict[tuple[str, str], dict[str, Any]] = {
    ("stepfun", "step-5-preview"): {"context_window_tokens": 1_000_000},
    ("stepfun", "step-5"): {"context_window_tokens": 1_000_000},
    # An image part is HTTP 400 `model_incompatible` on these two.
    ("stepfun", "step-3.5-flash"): {"vision": False},
    ("stepfun", "step-3.5-flash-2603"): {"vision": False},
}

_LOCK = threading.RLock()
_LEGACY_REGISTRY: Mapping[str, Mapping[str, Any]] | None = None
_PROVIDER_OVERRIDES: dict[str, dict[str, Any]] = {}
_MODEL_OVERRIDES: dict[tuple[str, str], dict[str, Any]] = {}
_PROVIDER_CACHE: dict[tuple[str, str, str], ProviderCapabilities] = {}
_MODEL_CACHE: dict[
    tuple[str, str, str, int, str, int], tuple[ModelCapabilities, dict[str, str]]
] = {}
_CACHE_HITS = 0
_CACHE_MISSES = 0
_CACHE_GENERATION = 0
# In-process overlay of adopted positive receipts.  Only positive evidence
# relaxes a catalogue default; a non-positive observation withdraws it.  Keyed
# by (endpoint_sha256, model, wire) -- the exact identity an adapter request
# resolves to, not the profile that observed it.
_RECEIPT_OVERLAYS: dict[tuple[str, str, str], dict[str, Any]] = {}
# The latest observation seen for each exact identity, as (observed_at,
# receipt_id).  F10 defines the effective evidence for a key as the valid
# receipt with the largest observed_at, ties broken by the larger receipt_id;
# keeping that same rank here lets ``replace_receipt_overlay`` reject a delayed
# older observation and keeps the runtime order identical to a restart's.
_RECEIPT_EVIDENCE_LATEST: dict[tuple[str, str, str], tuple[int, str]] = {}
# Stack of temporary probe windows.  Lets a probe declare tools/streaming
# without persisting an overlay or enabling native completion.
_PROBE_WINDOWS: list[tuple[str, str, str, dict[str, Any]]] = []


def _normalize_name(value: str, label: str) -> str:
    if not isinstance(value, str):
        raise CapabilityError(f"{label} must be a non-empty string")
    normalized = value.strip().lower()
    if not normalized:
        raise CapabilityError(f"{label} must be a non-empty string")
    return normalized


def _normalize_endpoint(value: str | None) -> str:
    return (value or "").strip().rstrip("/")


def _is_local_endpoint(endpoint: str) -> bool:
    try:
        parsed = urlsplit(endpoint)
    except ValueError:
        return False
    host = (parsed.hostname or "").lower().rstrip(".")
    if host in {"localhost", "host.docker.internal"} or host.endswith(".local"):
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    return bool(address.is_loopback or address.is_private or address.is_link_local)


def _coerce_nested(field_name: str, value: Any) -> Any:
    if field_name == "usage_mapping" and isinstance(value, Mapping):
        allowed = {item.name for item in fields(UsageMapping)}
        unknown = set(value) - allowed
        if unknown:
            raise CapabilityError(
                f"unknown usage mapping fields: {', '.join(sorted(unknown))}"
            )
        converted = {}
        for key, paths in value.items():
            if isinstance(paths, str):
                raise CapabilityError(
                    f"usage_mapping.{key} must be a sequence of paths"
                )
            try:
                converted[key] = tuple(paths)
            except TypeError as exc:
                raise CapabilityError(
                    f"usage_mapping.{key} must be a sequence of paths"
                ) from exc
        return UsageMapping(**converted)  # type: ignore[arg-type]
    if field_name == "cost" and isinstance(value, Mapping):
        allowed = {item.name for item in fields(CostMetadata)}
        unknown = set(value) - allowed
        if unknown:
            raise CapabilityError(
                f"unknown cost metadata fields: {', '.join(sorted(unknown))}"
            )
        return CostMetadata(**value)
    return value


_CAPABILITY_FIELDS = {
    "context_window_tokens",
    "max_output_tokens",
    "tool_calling",
    "parallel_tool_calls",
    "strict_tool_schema",
    "vision",
    "audio",
    "reasoning",
    "streaming",
    "usage_mapping",
    "cost",
    "cell_tool",
}


def _validated_changes(changes: Mapping[str, Any]) -> dict[str, Any]:
    unknown = set(changes) - _CAPABILITY_FIELDS
    if unknown:
        raise CapabilityError(
            f"unknown capability fields: {', '.join(sorted(unknown))}"
        )
    result = {key: _coerce_nested(key, value) for key, value in changes.items()}
    for key in ("context_window_tokens", "max_output_tokens"):
        value = result.get(key)
        if value is not None and (not isinstance(value, int) or value <= 0):
            raise CapabilityError(f"{key} must be a positive integer or None")
    for key in (
        "tool_calling",
        "parallel_tool_calls",
        "strict_tool_schema",
        "vision",
        "audio",
        "reasoning",
        "streaming",
        "cell_tool",
    ):
        if key in result and not isinstance(result[key], bool):
            raise CapabilityError(f"{key} must be a boolean")
    cost = result.get("cost")
    if isinstance(cost, CostMetadata):
        for key in (
            "input_per_million",
            "output_per_million",
            "cache_read_per_million",
            "cache_write_per_million",
        ):
            value = getattr(cost, key)
            if value is not None:
                if isinstance(value, bool) or not isinstance(value, (int, float)):
                    raise CapabilityError(f"cost.{key} must be a number or None")
                if value < 0:
                    raise CapabilityError(f"cost.{key} must not be negative")
    mapping = result.get("usage_mapping")
    if isinstance(mapping, UsageMapping):
        for item in fields(mapping):
            paths = getattr(mapping, item.name)
            if not isinstance(paths, tuple) or not all(
                isinstance(path, str) and path for path in paths
            ):
                raise CapabilityError(
                    f"usage_mapping.{item.name} must contain non-empty paths"
                )
    return result


def _invalidate_cache_locked() -> None:
    global _CACHE_GENERATION
    _PROVIDER_CACHE.clear()
    _MODEL_CACHE.clear()
    _CACHE_GENERATION += 1


def _overlay_key(endpoint: str, model: str, wire: str) -> tuple[str, str, str]:
    return (
        endpoint_sha256(endpoint),
        str(model or "").strip().lower(),
        str(wire or "").strip().lower(),
    )


def receipt_evidence_key(
    receipt: Mapping[str, Any],
) -> tuple[str, str, str] | None:
    """The exact ``(endpoint_sha256, model, wire)`` key a receipt is about.

    ``None`` when the receipt lacks an identity component; such a receipt can
    never become effective evidence.
    """
    endpoint = str(receipt.get("endpoint") or "")
    digest = str(receipt.get("endpoint_sha256") or "").strip().lower()
    if not digest:
        digest = endpoint_sha256(endpoint)
    model = str(receipt.get("model") or "").strip().lower()
    wire = str(receipt.get("wire") or "").strip().lower()
    if not digest or not model or not wire:
        return None
    return (digest, model, wire)


def _receipt_observed_at(receipt: Mapping[str, Any]) -> int | None:
    value = receipt.get("observed_at")
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def receipt_evidence_rank(receipt: Mapping[str, Any]) -> tuple[int, str]:
    """F10's total order over one key's receipts: observed_at, then receipt_id."""
    observed_at = _receipt_observed_at(receipt)
    return (
        observed_at if observed_at is not None else -1,
        str(receipt.get("receipt_id") or ""),
    )


def _positive_evidence(receipt: Mapping[str, Any] | None) -> bool:
    if not receipt:
        return False
    return (
        str(receipt.get("native_tool_call") or "") == EVIDENCE_TRUE
        or str(receipt.get("streaming") or "") == EVIDENCE_TRUE
    )


def replace_receipt_overlay(receipt: Mapping[str, Any]) -> bool:
    """Replace the adopted evidence of the receipt's exact key (F10).

    ``_RECEIPT_OVERLAYS[key]`` holds the receipt that decides the next request
    for that ``(endpoint_sha256, model, wire)``; the latest observation is
    recorded separately so withdrawing evidence is as precise as adopting it.

    The receipt applies only when it is not older than the record already held
    for the key (F10: larger ``observed_at`` wins, ties broken by the larger
    ``receipt_id``).  When it applies, any positive field installs it as the
    adopted overlay, and a receipt with no positive field *removes* the adopted
    overlay -- that withdrawal is the P0-01 fix: a second probe that observed
    ``unknown``/``false`` must stop the next request from relying on the
    earlier promotion.  ``unknown`` stays a withdrawal, never a permanent
    "unsupported" claim: the catalogue default and explicit overrides remain
    below this layer.

    Returns whether the key holds adopted positive evidence afterwards.
    """
    key = receipt_evidence_key(receipt)
    if key is None:
        return False
    rank = receipt_evidence_rank(receipt)
    with _LOCK:
        latest = _RECEIPT_EVIDENCE_LATEST.get(key)
        if latest is not None and rank < latest:
            return _positive_evidence(_RECEIPT_OVERLAYS.get(key))
        _RECEIPT_EVIDENCE_LATEST[key] = rank if latest is None else max(latest, rank)
        positive = _positive_evidence(receipt)
        previous = _RECEIPT_OVERLAYS.get(key)
        if positive:
            _RECEIPT_OVERLAYS[key] = dict(receipt)
        else:
            _RECEIPT_OVERLAYS.pop(key, None)
        if _positive_evidence(previous) != positive or (
            str((previous or {}).get("receipt_sha256") or "")
            != str(receipt.get("receipt_sha256") or "")
        ):
            _invalidate_cache_locked()
        return positive


def install_receipt_overlay(receipt: Mapping[str, Any]) -> bool:
    """Adopt a positive receipt as an endpoint-specific overlay.

    Signature and return semantics are unchanged (M1): only a receipt with at
    least one positive field is adopted, a non-positive one returns ``False``
    and does not touch an existing overlay, and a successful install returns
    ``True``.  Production callers use :func:`replace_receipt_overlay`, which
    also replaces non-positive evidence.
    """
    if not _positive_evidence(receipt):
        return False
    key = receipt_evidence_key(receipt)
    if key is None:
        return False
    with _LOCK:
        _RECEIPT_OVERLAYS[key] = dict(receipt)
        _invalidate_cache_locked()
    return True


def reset_receipt_overlay(key: tuple[str, str, str]) -> None:
    """Forget one key's adopted overlay and observation record.

    Used when the durable evidence set itself changed -- a profile was deleted
    or reconfigured -- and the caller has already re-selected the surviving
    evidence for that key with F10's rule.  Removing the record too is what lets
    an older-but-still-valid receipt become effective again; the caller calls
    :func:`replace_receipt_overlay` with the selected receipt afterwards.
    """
    with _LOCK:
        removed = _RECEIPT_OVERLAYS.pop(key, None)
        _RECEIPT_EVIDENCE_LATEST.pop(key, None)
        if removed is not None:
            _invalidate_cache_locked()


def drop_receipt_overlays(
    profile_id: str | None = None, *, revision: int | None = None
) -> int:
    """Drop adopted overlays.  All of them, or those of one profile/revision.

    A global drop also clears the F10 observation record (restart/teardown
    semantics).  A profile-scoped drop keeps the record so a delayed older
    receipt still cannot replace evidence the process has already seen; the
    caller that changed the configuration re-selects the surviving evidence for
    the affected keys.
    """
    removed = 0
    cleared_all = profile_id is None
    with _LOCK:
        if cleared_all:
            removed = len(_RECEIPT_OVERLAYS)
            _RECEIPT_OVERLAYS.clear()
            _RECEIPT_EVIDENCE_LATEST.clear()
        else:
            wanted = str(profile_id)
            for key, rec in list(_RECEIPT_OVERLAYS.items()):
                if str(rec.get("profile_id") or "") != wanted:
                    continue
                if revision is not None and int(rec.get("revision") or 0) != int(
                    revision
                ):
                    continue
                del _RECEIPT_OVERLAYS[key]
                removed += 1
        if removed or cleared_all:
            _invalidate_cache_locked()
    return removed


def adopted_receipts(
    *, profile_id: str | None = None, revision: int | None = None
) -> list[dict[str, Any]]:
    """Receipts currently adopted as overlays (the decision set)."""
    with _LOCK:
        rows = [dict(item) for item in _RECEIPT_OVERLAYS.values()]
    if profile_id is not None:
        rows = [row for row in rows if str(row.get("profile_id") or "") == profile_id]
    if revision is not None:
        rows = [row for row in rows if int(row.get("revision") or 0) == int(revision)]
    return rows


def _overlay_for_locked(
    endpoint: str, model_key: str, wire: str
) -> dict[str, Any] | None:
    key = _overlay_key(endpoint, model_key, wire)
    rec = _RECEIPT_OVERLAYS.get(key)
    return dict(rec) if rec else None


def _apply_positive_overlay(
    values: dict[str, Any],
    overlay: Mapping[str, Any] | None,
    *,
    skip: frozenset[str] = frozenset(),
) -> dict[str, Any]:
    """Relax catalogue defaults with positive evidence only.

    F11 gives an explicit override priority over probe evidence, so a field the
    caller configured explicitly is never relaxed here -- ``skip`` names the
    overridden fields and the override is applied after this function returns.
    """
    if not overlay:
        return values
    updated = dict(values)
    if overlay.get("native_tool_call") == EVIDENCE_TRUE and "tool_calling" not in skip:
        updated["tool_calling"] = True
    if overlay.get("streaming") == EVIDENCE_TRUE and "streaming" not in skip:
        updated["streaming"] = True
    tokens = overlay.get("context_window_tokens")
    if (
        "context_window_tokens" not in skip
        and updated.get("context_window_tokens") is None
        and isinstance(tokens, int)
        and tokens > 0
    ):
        updated["context_window_tokens"] = tokens
    output = overlay.get("max_output_tokens")
    if (
        "max_output_tokens" not in skip
        and updated.get("max_output_tokens") is None
        and isinstance(output, int)
        and output > 0
    ):
        updated["max_output_tokens"] = output
    return updated


@contextmanager
def capability_probe_window(
    provider: str,
    model: str | None = None,
    *,
    base_url: str | None = None,
    tool_calling: bool = True,
    streaming: bool = False,
) -> Iterator[None]:
    """Temporarily allow a probe to send tools/streaming without an overlay.

    The window is not evidence.  Native completion stays off until a receipt
    with ``native_tool_call=true`` is adopted.
    """
    name = _normalize_name(provider, "provider")
    model_key = str(model or "").strip().lower()
    endpoint = _normalize_endpoint(base_url)
    layer = {
        "tool_calling": bool(tool_calling),
        "streaming": bool(streaming),
        "parallel_tool_calls": False,
    }
    token = (name, model_key, endpoint, layer)
    with _LOCK:
        _PROBE_WINDOWS.append(token)
        _invalidate_cache_locked()
    try:
        yield
    finally:
        with _LOCK:
            try:
                _PROBE_WINDOWS.remove(token)
            except ValueError:
                pass
            _invalidate_cache_locked()


def _probe_window_for_locked(
    provider: str, model_key: str, endpoint: str
) -> dict[str, Any] | None:
    for name, window_model, window_endpoint, layer in reversed(_PROBE_WINDOWS):
        if name != provider:
            continue
        if window_model and window_model != model_key:
            continue
        if window_endpoint and window_endpoint != endpoint:
            continue
        return dict(layer)
    return None


def tool_call_matches_schema(
    call: Mapping[str, Any] | None, spec: Mapping[str, Any] | None = None
) -> bool:
    """Whether a native tool call satisfies the probe schema.

    ``parse_error`` or a missing required field is not schema-valid.  This
    does not execute the tool.
    """
    declaration = spec or CAPABILITY_PROBE_TOOL
    if not isinstance(call, Mapping):
        return False
    if call.get("parse_error"):
        return False
    if str(call.get("name") or "") != str(declaration.get("name") or ""):
        return False
    args = call.get("arguments")
    if not isinstance(args, dict):
        return False
    schema = declaration.get("input_schema") or {}
    if not isinstance(schema, Mapping):
        return False
    for key in schema.get("required") or ():
        if key not in args:
            return False
    properties = schema.get("properties") or {}
    additional = schema.get("additionalProperties", True)
    for key, value in args.items():
        if key not in properties:
            if additional is False:
                return False
            continue
        expected = str((properties[key] or {}).get("type") or "")
        if expected == "boolean" and not isinstance(value, bool):
            return False
        if expected == "string" and not isinstance(value, str):
            return False
        if expected == "integer" and (
            not isinstance(value, int) or isinstance(value, bool)
        ):
            return False
        if expected == "number" and (
            not isinstance(value, (int, float)) or isinstance(value, bool)
        ):
            return False
    return True


def classify_probe_error(error: BaseException) -> str:
    """Map a probe failure onto ``false`` or ``unknown``.  Never ``true``.

    ``false`` only for a closed set of protocol-level unsupported codes.
    Timeout, authentication failure, 5xx, and anything else is unknown.
    """
    status = getattr(error, "status", None)
    code = str(getattr(error, "error_code", "") or "").strip().lower()
    if isinstance(error, (TimeoutError, ConnectionError, OSError)):
        return EVIDENCE_UNKNOWN
    if status in (401, 403) or code in {
        "invalid_api_key",
        "unauthorized",
        "forbidden",
    }:
        return EVIDENCE_UNKNOWN
    if status == 429 or code in {"rate_limit", "rate_limit_exceeded"}:
        return EVIDENCE_UNKNOWN
    if isinstance(status, int) and 500 <= status < 600:
        return EVIDENCE_UNKNOWN
    if code in _UNSUPPORTED_FEATURE_CODES:
        return EVIDENCE_FALSE
    return EVIDENCE_UNKNOWN


def streaming_evidence(*, deltas_seen: bool, finish_reason: Any) -> str:
    """``true`` only for a fully terminated stream that actually streamed."""
    reason = str(finish_reason or "").strip()
    if deltas_seen and reason:
        return EVIDENCE_TRUE
    return EVIDENCE_UNKNOWN


def bind_provider_registry(registry: Mapping[str, Mapping[str, Any]]) -> None:
    """Bind the legacy mutable provider registry used by ``llm.client``.

    Lookup cache keys include a deterministic snapshot of the selected entry,
    so legacy code that directly changes ``PROVIDERS[name]`` or adds a provider
    gets fresh capability records without an explicit invalidation call.
    """
    if not isinstance(registry, Mapping):
        raise CapabilityError("provider registry must be a mapping")
    global _LEGACY_REGISTRY
    with _LOCK:
        _LEGACY_REGISTRY = registry
        _invalidate_cache_locked()


def _registry_entry_locked(name: str) -> tuple[Mapping[str, Any] | None, str]:
    entry = _LEGACY_REGISTRY.get(name) if _LEGACY_REGISTRY is not None else None
    if entry is None:
        return None, ""
    if not isinstance(entry, Mapping):
        raise CapabilityError(f"provider registry entry {name!r} must be a mapping")
    try:
        fingerprint = json.dumps(
            entry,
            ensure_ascii=True,
            sort_keys=True,
            separators=(",", ":"),
            default=repr,
        )
    except (TypeError, ValueError):
        fingerprint = repr(entry)
    return entry, fingerprint


def _provider_base_locked(name: str) -> tuple[ProviderCapabilities, str]:
    builtin = _BUILTIN_PROVIDERS.get(name)
    entry, fingerprint = _registry_entry_locked(name)
    if entry is None:
        if _LEGACY_REGISTRY is not None and name not in _LEGACY_REGISTRY:
            known = set(_LEGACY_REGISTRY)
            raise CapabilityError(
                f"unknown provider {name!r}; known: {', '.join(sorted(known))}"
            )
        if builtin is None:
            known = set(_BUILTIN_PROVIDERS)
            if _LEGACY_REGISTRY is not None:
                known.update(_LEGACY_REGISTRY)
            raise CapabilityError(
                f"unknown provider {name!r}; known: {', '.join(sorted(known))}"
            )
        return builtin, fingerprint

    if builtin is None:
        wire = str(entry.get("wire") or "").strip().lower()
        if wire not in SUPPORTED_WIRES:
            raise CapabilityError(
                f"custom provider {name!r} has unsupported wire {wire!r}"
            )
        base_url = str(entry.get("base_url") or "").strip()
        model = str(entry.get("model") or "").strip()
        if not base_url or not model:
            raise CapabilityError(
                f"custom provider {name!r} requires base_url and model"
            )
        usage_mapping = {
            "openai": _OPENAI_USAGE,
            "responses": _OPENAI_USAGE,
            "anthropic": _ANTHROPIC_USAGE,
            "gemini": _GEMINI_USAGE,
        }[wire]
        builtin = ProviderCapabilities(
            provider=name,
            wire=wire,
            default_base_url=base_url,
            default_model=model,
            context_window_tokens=None,
            max_output_tokens=None,
            tool_calling=bool(entry.get("tool_calling", True)),
            parallel_tool_calls=bool(entry.get("parallel_tool_calls", True)),
            strict_tool_schema=bool(
                entry.get("strict_tool_schema", wire in {"openai", "responses"})
            ),
            vision=bool(entry.get("vision", False)),
            audio=bool(entry.get("audio", False)),
            reasoning=bool(entry.get("reasoning", False)),
            streaming=bool(entry.get("streaming", wire in {"openai", "responses"})),
            usage_mapping=usage_mapping,
            custom_endpoint=True,
            local_endpoint=_is_local_endpoint(base_url),
        )

    identity_changes = {
        "wire": str(entry.get("wire", builtin.wire)).strip().lower(),
        "default_base_url": str(
            entry.get("base_url", builtin.default_base_url)
        ).strip(),
        "default_model": str(entry.get("model", builtin.default_model)).strip(),
        "vision": bool(entry.get("vision", builtin.vision)),
    }
    capability_changes = {key: entry[key] for key in _CAPABILITY_FIELDS if key in entry}
    capability_changes = _validated_changes(capability_changes)
    wire = identity_changes["wire"]
    if wire != builtin.wire and "usage_mapping" not in capability_changes:
        capability_changes["usage_mapping"] = {
            "openai": _OPENAI_USAGE,
            "responses": _OPENAI_USAGE,
            "anthropic": _ANTHROPIC_USAGE,
            "gemini": _GEMINI_USAGE,
        }.get(wire, builtin.usage_mapping)
    dynamic = replace(builtin, **{**identity_changes, **capability_changes})
    original = _BUILTIN_PROVIDERS.get(name)
    registry_custom = original is None or (
        _normalize_endpoint(dynamic.default_base_url)
        != _normalize_endpoint(original.default_base_url)
    )
    return replace(dynamic, custom_endpoint=registry_custom), fingerprint


def get_provider_capabilities(
    provider: str, *, base_url: str | None = None
) -> ProviderCapabilities:
    """Return effective immutable capabilities for a provider and endpoint."""
    global _CACHE_HITS, _CACHE_MISSES
    name = _normalize_name(provider, "provider")
    endpoint_arg = _normalize_endpoint(base_url)
    with _LOCK:
        base, fingerprint = _provider_base_locked(name)
        cache_key = (name, endpoint_arg, fingerprint)
        cached = _PROVIDER_CACHE.get(cache_key)
        if cached is not None:
            _CACHE_HITS += 1
            return cached
        effective = replace(base, **_PROVIDER_OVERRIDES.get(name, {}))
        endpoint = endpoint_arg or _normalize_endpoint(effective.default_base_url)
        default_endpoint = _normalize_endpoint(effective.default_base_url)
        local = _is_local_endpoint(endpoint)
        if local and name in _BUILTIN_PROVIDERS:
            # A loopback OpenAI-compatible URL proves transport shape only. It
            # does not prove the loaded model supports tools, vision, reasoning,
            # a vendor-sized context window, or the vendor's pricing. Keep the
            # automatic discovery path conservative; explicit provider/model
            # capability overrides remain authoritative below/at model lookup.
            conservative = {
                "context_window_tokens": None,
                "max_output_tokens": None,
                "tool_calling": False,
                "parallel_tool_calls": False,
                "strict_tool_schema": False,
                "vision": False,
                "audio": False,
                "reasoning": False,
                "cell_tool": False,
                "cost": CostMetadata(source="local endpoint; capabilities unknown"),
            }
            conservative.update(_PROVIDER_OVERRIDES.get(name, {}))
            effective = replace(effective, **conservative)
        effective = replace(
            effective,
            custom_endpoint=bool(
                effective.custom_endpoint
                or (endpoint_arg and endpoint != default_endpoint)
            ),
            local_endpoint=local,
        )
        _PROVIDER_CACHE[cache_key] = effective
        _CACHE_MISSES += 1
        return effective


def _resolve_model_capabilities(
    provider: str,
    model: str | None = None,
    *,
    base_url: str | None = None,
) -> tuple[ModelCapabilities, dict[str, str]]:
    """Resolve once; return the effective record and each explained field's source.

    One resolver feeds both the request decision (``client.chat``) and the
    read-only ``explain_model_capabilities`` projection (M1/B.3), so what the UI
    says the next request will use cannot disagree with the request itself.

    F11 layer order, lowest first:

    * the provider catalogue default;
    * the built-in exact-model table;
    * a positive probe overlay for this exact ``(endpoint, model, wire)``, which
      may *relax* a conservative value but never restricts one, and only for
      fields the caller has not explicitly overridden;
    * explicit overrides (``set_capability_override``), which evidence never
      silently rewrites;
    * a transient probe window (``capability_probe_window``), unchanged: it only
      lets a probe send the very feature it is testing and is not evidence.
    """
    global _CACHE_HITS, _CACHE_MISSES
    provider_caps = get_provider_capabilities(provider, base_url=base_url)
    model_name = (model or provider_caps.default_model).strip()
    if not model_name:
        raise CapabilityError("model must be a non-empty string")
    model_key = model_name.lower()
    endpoint = _normalize_endpoint(base_url) or _normalize_endpoint(
        provider_caps.default_base_url
    )
    with _LOCK:
        overlay = _overlay_for_locked(endpoint, model_key, provider_caps.wire)
        window = _probe_window_for_locked(provider_caps.provider, model_key, endpoint)
        overlay_fp = str((overlay or {}).get("receipt_sha256") or "")
        window_fp = len(_PROBE_WINDOWS)
        cache_key = (
            provider_caps.provider,
            model_key,
            endpoint,
            hash(provider_caps),
            overlay_fp,
            window_fp,
        )
        cached = _MODEL_CACHE.get(cache_key)
        if cached is not None:
            _CACHE_HITS += 1
            return cached
        catalogue: dict[str, Any] = {
            field: getattr(provider_caps, field) for field in _CAPABILITY_FIELDS
        }
        if not provider_caps.local_endpoint:
            # A local server using the vendor's model id proves no more about
            # that model than one using the vendor's protocol does.
            catalogue.update(
                _BUILTIN_MODELS.get((provider_caps.provider, model_key), {})
            )
        overrides = dict(_PROVIDER_OVERRIDES.get(provider_caps.provider, {}))
        overrides.update(_MODEL_OVERRIDES.get((provider_caps.provider, model_key), {}))
        values = _apply_positive_overlay(catalogue, overlay, skip=frozenset(overrides))
        sources = {
            field: EFFECTIVE_SOURCE_CATALOG for field in EFFECTIVE_CAPABILITY_FIELDS
        }
        for field in EFFECTIVE_CAPABILITY_FIELDS:
            if field in overrides:
                sources[field] = EFFECTIVE_SOURCE_OVERRIDE
            elif values.get(field) is True and catalogue.get(field) is not True:
                # The value the request will use exists only because of probe
                # evidence; a catalogue value that already says True stays
                # `catalog` and is not misreported as measured.
                sources[field] = EFFECTIVE_SOURCE_PROBE
        values.update(overrides)
        if window:
            values.update(
                {key: window[key] for key in _CAPABILITY_FIELDS if key in window}
            )
            for field in EFFECTIVE_CAPABILITY_FIELDS:
                if field in window:
                    sources[field] = EFFECTIVE_SOURCE_PROBE
        result = ModelCapabilities(
            provider=provider_caps.provider,
            model=model_name,
            wire=provider_caps.wire,
            endpoint=endpoint,
            custom_endpoint=provider_caps.custom_endpoint,
            local_endpoint=provider_caps.local_endpoint,
            **values,
        )
        resolved = (result, sources)
        _MODEL_CACHE[cache_key] = resolved
        _CACHE_MISSES += 1
        return resolved


def get_model_capabilities(
    provider: str,
    model: str | None = None,
    *,
    base_url: str | None = None,
) -> ModelCapabilities:
    """Resolve provider defaults plus exact-model and deployment overrides."""
    return _resolve_model_capabilities(provider, model, base_url=base_url)[0]


def explain_model_capabilities(
    provider: str,
    model: str | None = None,
    *,
    base_url: str | None = None,
) -> dict[str, dict[str, Any]]:
    """Read-only next-request projection, exactly as appendix B.3 defines it.

    Reports ``tool_calling`` and ``streaming`` only -- the two fields probe
    evidence can change -- each as ``{"value": bool, "source": source}`` with
    ``source`` in ``catalog`` / ``explicit_override`` / ``probe``:

    * ``catalog`` is the provider catalogue default or the built-in model table
      and is deliberately *not* a measurement;
    * ``explicit_override`` is a configured value, which probe evidence never
      rewrites;
    * ``probe`` means the effective value exists because of positive evidence
      for this exact endpoint/model/wire (a withdrawn promotion falls back and
      is no longer labelled ``probe``).

    Resolution is shared with :func:`get_model_capabilities`; nothing here
    contacts a provider.  An undispatchable protocol raises
    :class:`CapabilityError`, which the profile projection publishes as
    ``effective_capabilities: null``.
    """
    capabilities, sources = _resolve_model_capabilities(
        provider, model, base_url=base_url
    )
    return {
        field: {
            "value": bool(getattr(capabilities, field)),
            "source": sources[field],
        }
        for field in EFFECTIVE_CAPABILITY_FIELDS
    }


def profile_receipt_identity(
    profile: Mapping[str, Any], *, default_model: str | None = None
) -> dict[str, Any]:
    """The exact (endpoint, model, protocol) identity a profile resolves to.

    One definition shared by profile probing, the Store's restart reload and the
    configuration-change rebuild, so a persisted receipt cannot be attributed
    to one identity by one caller and a different one by the next.  A protocol
    the adapter layer cannot dispatch yields an empty ``wire``: such a profile
    has no receipt identity at all, which callers treat as "not adoptable".
    """
    provider = str(profile.get("provider") or "")
    explicit_model = str(profile.get("model") or "").strip()
    base_url = str(profile.get("base_url") or "")
    try:
        adapter = get_provider_capabilities(provider, base_url=base_url or None)
        wire = adapter.wire
        endpoint = normalize_endpoint(base_url) or normalize_endpoint(
            adapter.default_base_url
        )
        model = (
            explicit_model
            or adapter.default_model
            or str(default_model or "")
            or "default"
        )
        adapter_streaming = bool(adapter.streaming)
    except Exception:  # noqa: BLE001 - an unsupported protocol has no wire
        wire = ""
        endpoint = normalize_endpoint(base_url)
        model = explicit_model or str(default_model or "") or "default"
        adapter_streaming = False
    return {
        "profile_id": str(profile.get("id") or ""),
        "revision": int(profile.get("revision") or 0),
        "model": model,
        "wire": wire,
        "endpoint": endpoint,
        "endpoint_sha256": endpoint_sha256(endpoint),
        "provider": provider,
        "adapter_streaming": adapter_streaming,
    }


# Short lookup aliases make the public API pleasant while the explicit names
# remain self-documenting at call sites.
provider_capabilities = get_provider_capabilities
model_capabilities = get_model_capabilities


def set_capability_override(
    provider: str,
    changes: Mapping[str, Any] | None = None,
    *,
    model: str | None = None,
    **kwargs: Any,
) -> None:
    """Set a provider- or exact-model override and invalidate lookup caches.

    Passing a mapping plus keyword changes is supported; keywords take
    precedence.  Overrides are process-local by design so configuration and
    plugin layers can own persistence without this pure metadata module writing
    files or environment variables.
    """
    name = _normalize_name(provider, "provider")
    merged = dict(changes or {})
    merged.update(kwargs)
    validated = _validated_changes(merged)
    with _LOCK:
        _provider_base_locked(name)
        if model is None:
            target = _PROVIDER_OVERRIDES.setdefault(name, {})
        else:
            model_name = _normalize_name(model, "model")
            target = _MODEL_OVERRIDES.setdefault((name, model_name), {})
        target.update(validated)
        _invalidate_cache_locked()


def clear_capability_overrides(
    provider: str | None = None, *, model: str | None = None
) -> None:
    """Clear all overrides, a provider's overrides, or one exact model's."""
    with _LOCK:
        if provider is None:
            if model is not None:
                raise CapabilityError("model requires provider")
            _PROVIDER_OVERRIDES.clear()
            _MODEL_OVERRIDES.clear()
            _RECEIPT_OVERLAYS.clear()
        else:
            name = _normalize_name(provider, "provider")
            if model is None:
                _PROVIDER_OVERRIDES.pop(name, None)
                for key in tuple(_MODEL_OVERRIDES):
                    if key[0] == name:
                        _MODEL_OVERRIDES.pop(key, None)
            else:
                _MODEL_OVERRIDES.pop((name, _normalize_name(model, "model")), None)
        _invalidate_cache_locked()


def clear_capability_cache() -> None:
    """Drop resolved entries without changing any registered override."""
    with _LOCK:
        _invalidate_cache_locked()


def capability_cache_info() -> CapabilityCacheInfo:
    with _LOCK:
        return CapabilityCacheInfo(
            hits=_CACHE_HITS,
            misses=_CACHE_MISSES,
            provider_entries=len(_PROVIDER_CACHE),
            model_entries=len(_MODEL_CACHE),
            generation=_CACHE_GENERATION,
        )


def validate_model_request(
    provider: str,
    model: str | None = None,
    *,
    base_url: str | None = None,
    tool_calling: bool = False,
    parallel_tool_calls: bool = False,
    strict_tool_schema: bool = False,
    vision: bool = False,
    audio: bool = False,
    reasoning: bool = False,
    streaming: bool = False,
    max_output_tokens: int | None = None,
) -> ModelCapabilities:
    """Validate a planned request and return the effective capability record."""
    capabilities = get_model_capabilities(provider, model, base_url=base_url)
    requested = {
        "tool_calling": tool_calling,
        "parallel_tool_calls": parallel_tool_calls,
        "strict_tool_schema": strict_tool_schema,
        "vision": vision,
        "audio": audio,
        "reasoning": reasoning,
        "streaming": streaming,
    }
    missing = [
        name
        for name, enabled in requested.items()
        if enabled and not getattr(capabilities, name)
    ]
    if missing:
        raise CapabilityError(
            f"provider/model {capabilities.provider}/{capabilities.model} does not "
            f"support: {', '.join(missing)}"
        )
    if max_output_tokens is not None:
        if not isinstance(max_output_tokens, int) or max_output_tokens <= 0:
            raise CapabilityError("max_output_tokens must be a positive integer")
        if (
            capabilities.max_output_tokens is not None
            and max_output_tokens > capabilities.max_output_tokens
        ):
            raise CapabilityError(
                f"max_output_tokens {max_output_tokens} exceeds model limit "
                f"{capabilities.max_output_tokens}"
            )
    return capabilities


def _path_value(usage: Mapping[str, Any], path: str) -> Any:
    value: Any = usage
    for part in path.split("."):
        if not isinstance(value, Mapping) or part not in value:
            return None
        value = value[part]
    return value


def _token_value(usage: Mapping[str, Any], paths: tuple[str, ...]) -> int:
    from .usage import exact_count

    for path in paths:
        # The meter's own reading (``exact_count``): the public counters
        # accept and refuse exactly the values a meter does.
        value = exact_count(_path_value(usage, path))
        if value is not None:
            return value
    return 0


#: Every key ``normalize_usage`` writes. A mapping carrying all of them is its
#: output, or a stored or forwarded JSON copy of it.
_NORMALIZED_USAGE_KEYS = (
    "input_tokens",
    "output_tokens",
    "cache_read",
    "cache_write",
    "reasoning_tokens",
    "prompt_tokens",
    "completion_tokens",
    "total_tokens",
)


def normalize_usage(
    usage: Mapping[str, Any] | None,
    provider_or_mapping: str | UsageMapping,
    *,
    model: str | None = None,
    base_url: str | None = None,
) -> dict[str, int]:
    """Map provider-native usage to one stable, backward-compatible shape.

    ``input_tokens``/``output_tokens`` are canonical, and ``input_tokens`` is
    always the whole prompt: a wire whose native counter excludes cached
    tokens (``UsageMapping.input_excludes_cache``) has them folded back in.
    The legacy ``prompt_tokens``/``completion_tokens`` aliases are
    intentionally retained until all external consumers have migrated.  Cache
    and reasoning counters are reported separately as subsets of the input
    count and are not added to ``total_tokens`` again.
    """
    raw: Mapping[str, Any] = usage if isinstance(usage, Mapping) else {}
    if isinstance(provider_or_mapping, UsageMapping):
        mapping = provider_or_mapping
    else:
        mapping = get_model_capabilities(
            provider_or_mapping, model, base_url=base_url
        ).usage_mapping
    from .usage import UsageMetrics, exact_count, usage_evidence

    # An already-normalized value carries its own evidence and has already had
    # `input_excludes_cache` folded in. Rebuilding `result` from it would fold
    # the cache counters a second time, so this returns before any derivation
    # rather than after it.
    if isinstance(raw, UsageMetrics):
        return UsageMetrics(dict(raw), raw.evidence)
    # Its JSON copy has lost that type but not the fold: its `input_tokens`
    # is already the whole prompt (normalising twice took 160 to 220).
    folds_cache = mapping.input_excludes_cache and not all(
        key in raw for key in _NORMALIZED_USAGE_KEYS
    )
    input_tokens = _token_value(raw, mapping.input_tokens)
    output_tokens = _token_value(raw, mapping.output_tokens)
    cache_read = _token_value(raw, mapping.cache_read)
    cache_write = _token_value(raw, mapping.cache_write)
    if folds_cache:
        input_tokens += cache_read + cache_write
    explicit_total = _token_value(raw, mapping.total_tokens)
    total = explicit_total if explicit_total else input_tokens + output_tokens
    result = {
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "cache_read": cache_read,
        "cache_write": cache_write,
        "reasoning_tokens": _token_value(raw, mapping.reasoning_tokens),
        # Compatibility with existing Store/Gateway integrations.
        "prompt_tokens": input_tokens,
        "completion_tokens": output_tokens,
        "total_tokens": total,
    }
    measured = {}
    invalid = set()
    missing = object()
    malformed = object()
    for key in (
        "input_tokens",
        "output_tokens",
        "cache_read",
        "cache_write",
        "reasoning_tokens",
        "total_tokens",
    ):
        unusable = False
        for path in getattr(mapping, key):
            value: Any = raw
            for part in path.split("."):
                if value is missing:
                    break
                if not isinstance(value, Mapping):
                    # Present but not a mapping: malformed evidence, which is
                    # a different answer from an absent counter.
                    value = malformed
                    break
                value = value.get(part, missing)
            if value is missing:
                continue
            count = exact_count(value)
            if count is not None:
                measured[key] = count
                break
            # Unusable here, but a later alias may still carry the real count.
            # ``_token_value`` falls through the same way, and the public dict
            # and the metering counters must not disagree about one payload.
            unusable = True
        else:
            if unusable:
                invalid.add(key)
    if folds_cache and "input_tokens" in measured:
        if invalid & {"cache_read", "cache_write"}:
            measured.pop("input_tokens")
            invalid.add("input_tokens")
        else:
            measured["input_tokens"] += measured.get("cache_read", 0) + measured.get(
                "cache_write", 0
            )
    if invalid & {"input_tokens", "output_tokens"}:
        measured.pop("total_tokens", None)
    for canonical, alias in (
        ("input_tokens", "prompt_tokens"),
        ("output_tokens", "completion_tokens"),
    ):
        if canonical in measured:
            measured[alias] = measured[canonical]
    if (
        "total_tokens" not in measured
        and "input_tokens" in measured
        and "output_tokens" in measured
    ):
        measured["total_tokens"] = measured["input_tokens"] + measured["output_tokens"]
    return UsageMetrics(result, usage_evidence(raw, measured, frozenset(invalid)))


def calculate_usage_cost_usd(
    usage: Mapping[str, Any] | None,
    cost: CostMetadata,
) -> float | None:
    """Calculate an auditable USD charge from canonical token counters.

    Unknown prices stay unknown: this function never substitutes a vendor
    price table.  Cache counters are treated as subsets of input tokens.  When
    a deployment supplies a cache-specific price it replaces the ordinary
    input price for that subset; otherwise those tokens retain the declared
    input price.  Reasoning tokens are not added separately because provider
    usage normally includes them in output tokens.
    """

    if str(cost.currency or "").strip().upper() != "USD":
        return None
    if cost.input_per_million is None or cost.output_per_million is None:
        return None
    from .usage import measured_usage

    if getattr(getattr(usage, "evidence", None), "invalid", frozenset()) & {
        "cache_read",
        "cache_write",
    }:
        return None
    raw = measured_usage(usage)
    if "input_tokens" not in raw or "output_tokens" not in raw:
        return None

    def counter(name: str) -> int:
        value = raw.get(name, 0)
        if value is None or isinstance(value, bool):
            return 0
        try:
            parsed = int(value)
        except (TypeError, ValueError, OverflowError):
            return 0
        return max(0, parsed)

    input_tokens = counter("input_tokens") or counter("prompt_tokens")
    output_tokens = counter("output_tokens") or counter("completion_tokens")
    cache_read = min(input_tokens, counter("cache_read"))
    cache_write = min(input_tokens - cache_read, counter("cache_write"))
    regular_input = input_tokens - cache_read - cache_write

    cache_read_rate = (
        cost.cache_read_per_million
        if cost.cache_read_per_million is not None
        else cost.input_per_million
    )
    cache_write_rate = (
        cost.cache_write_per_million
        if cost.cache_write_per_million is not None
        else cost.input_per_million
    )
    total = (
        regular_input * cost.input_per_million
        + cache_read * cache_read_rate
        + cache_write * cache_write_rate
        + output_tokens * cost.output_per_million
    ) / 1_000_000
    # Floating point is sufficient for UI accounting, but keep a deterministic
    # representation so persisted timeline snapshots remain stable.
    return round(total, 12)


def legacy_provider_specs() -> dict[str, dict[str, Any]]:
    """Build the original mutable ``PROVIDERS`` dictionary shape.

    ``client.PROVIDERS`` remains a normal dict for callers that customize it;
    capability records themselves remain immutable and independently cached.
    """
    return {
        name: {
            "wire": item.wire,
            "base_url": item.default_base_url,
            "model": item.default_model,
            "vision": item.vision,
        }
        for name, item in _BUILTIN_PROVIDERS.items()
    }
