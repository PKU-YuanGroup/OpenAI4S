"""Global configuration for openai4s.

Data-dir layout (~/.openai4s):
    ~/.openai4s/
        logs/
        artifacts/
        tool-results/
        compaction-history/
        openai4s.db          (reserved, not used in v0.1)
"""

from __future__ import annotations

import math
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit


def _load_dotenv() -> None:
    """Zero-dependency .env loader (stdlib only).

    Walks up from this file to the repo root looking for a `.env`, and loads
    any KEY=VALUE lines into os.environ WITHOUT overriding vars already set in
    the real environment (so an explicit `export` always wins). This keeps
    secrets like OPENAI4S_LLM_API_KEY out of source while still letting the app
    run with a single local, git-ignored file.

    ``OPENAI4S_SKIP_DOTENV=1`` skips the load entirely. The offline test suite
    (tests/conftest.py) sets it before this module is first imported so a
    developer's real .env can never configure the tests — several dataclass
    defaults below are frozen at import time, where no fixture can undo a
    leaked value.
    """
    if os.environ.get("OPENAI4S_SKIP_DOTENV", "").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    ):
        return
    here = Path(__file__).resolve()
    for base in (here.parent, *here.parents):
        candidate = base / ".env"
        if candidate.is_file():
            try:
                for raw in candidate.read_text(encoding="utf-8").splitlines():
                    line = raw.strip()
                    if not line or line.startswith("#") or "=" not in line:
                        continue
                    key, _, val = line.partition("=")
                    key = key.strip()
                    # strip optional surrounding quotes
                    val = val.strip().strip('"').strip("'")
                    if key and key not in os.environ:
                        os.environ[key] = val
            except OSError:
                pass
            break


_load_dotenv()


# Obvious template stubs copied verbatim from .env.example — never a real key.
# Filtering these means cfg.llm.api_key (and everything derived from it:
# effective_api_key, profile seeding, has_api_key) can never mistake a template
# stub for a configured secret. NOTE: deliberately excludes test values like
# "test-key" — those are used by the offline test suite (tests/conftest.py).
_PLACEHOLDER_API_KEYS = {
    "your-api-key-here",
    "your_api_key_here",
    "your-api-key",
    "your_api_key",
    "your-key-here",
    "your_key_here",
    "placeholder",
    "changeme",
    "replace-me",
}


def is_placeholder_api_key(k: str | None) -> bool:
    """True if `k` is empty or an obvious template placeholder, not a real key."""
    k = (k or "").strip().lower()
    return (not k) or k in _PLACEHOLDER_API_KEYS


def _default_data_dir() -> Path:
    env = os.environ.get("OPENAI4S_DATA_DIR")
    if env:
        return Path(env).expanduser()
    return Path.home() / ".openai4s"


# Conventional provider-native API-key env vars, tried as a last resort so the
# app works with keys a user already has exported for other tools.
_NATIVE_KEY_ENV = {
    "ark": ("ARK_API_KEY", "DOUBAO_API_KEY"),
    "stepfun": ("STEP_API_KEY", "STEPFUN_API_KEY"),
    "chatgpt": ("OPENAI_API_KEY",),
    "openai_responses": ("OPENAI_API_KEY",),
    "claude": ("ANTHROPIC_API_KEY", "CLAUDE_API_KEY"),
    "gemini": ("GEMINI_API_KEY", "GOOGLE_API_KEY"),
    "ollama": ("OLLAMA_API_KEY",),
}


def _provider_env_alias_ambiguous(name: str) -> bool:
    """Whether two registered ids would read the same shell-safe key name."""
    registry = sys.modules.get("openai4s.llm.registry")
    snapshot = getattr(registry, "provider_specs", None)
    providers = snapshot() if callable(snapshot) else {}
    alias = name.upper().replace("-", "_")
    return any(
        other != name and other.upper().replace("-", "_") == alias
        for other in providers
    )


def provider_env_api_key(provider: str | None) -> str:
    """The key this process's environment holds for exactly one provider.

    `OPENAI4S_<PROVIDER>_API_KEY`, then the provider's native variables.
    Deliberately NOT the generic `OPENAI4S_LLM_API_KEY`: that one belongs to
    whichever provider the daemon was started for, and `LLMConfig` only reaches
    for it because it is resolving that provider. Asked about any other
    provider, it would hand one vendor's credential to another.
    """
    name = str(provider or "").strip().lower()
    if not name:
        return ""
    env_name = name.upper().replace("-", "_")
    # `lab-openai` and `lab_openai` are both valid ids but map to one env var.
    # Neither may claim it when both are registered at different endpoints.
    variables = (
        () if _provider_env_alias_ambiguous(name) else (f"OPENAI4S_{env_name}_API_KEY",)
    ) + _NATIVE_KEY_ENV.get(name, ())
    for variable in variables:
        value = (os.environ.get(variable) or "").strip()
        if not is_placeholder_api_key(value):
            return value
    return ""


#: Upper bound on ``OPENAI4S_LLM_MAX_RETRIES``. Quota and Auto Mode reserve
#: one full request per possible send, so this also caps that multiplier.
MAX_LLM_RETRIES = 20


def _bounded_retry_count(value: object) -> int:
    message = f"LLM max retries must be an integer from 0 to {MAX_LLM_RETRIES}"
    # ``bool`` is an ``int``; ``True`` retries is a typo, not a count.
    if isinstance(value, bool):
        raise ValueError(message)
    if isinstance(value, int):
        count = value
    elif isinstance(value, str):
        try:
            count = int(value.strip())
        except ValueError as error:
            raise ValueError(message) from error
    else:
        raise ValueError(message)
    if not 0 <= count <= MAX_LLM_RETRIES:
        raise ValueError(message)
    return count


def _bounded_seconds(value: object, low: float, high: float, message: str) -> float:
    if isinstance(value, bool):
        raise ValueError(message)
    try:
        seconds = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError, OverflowError) as error:
        raise ValueError(message) from error
    if not math.isfinite(seconds) or not low <= seconds <= high:
        raise ValueError(message)
    return seconds


@dataclass
class LLMConfig:
    """Multi-provider base-model config.

    A single `provider` selects one of the wire adapters in ``llm.PROVIDERS``
    (ark / stepfun / chatgpt / openai_responses / claude / gemini / ollama).
    ``base_url`` and ``model`` are left empty by default — ``llm.chat`` fills in the
    provider's built-in defaults — but can be overridden per provider.

    Env-var resolution (checked in order, first non-placeholder value wins for keys):
        api_key  -> OPENAI4S_<PROVIDER>_API_KEY then OPENAI4S_LLM_API_KEY
        base_url -> OPENAI4S_<PROVIDER>_BASE_URL then OPENAI4S_LLM_BASE_URL
        model    -> OPENAI4S_<PROVIDER>_MODEL then OPENAI4S_LLM_MODEL

    So e.g. `OPENAI4S_CLAUDE_API_KEY` / `OPENAI4S_GEMINI_API_KEY` can coexist, while a
    single `OPENAI4S_LLM_API_KEY` still works for the active provider. Secrets are
    NEVER hard-coded — they come from the environment or the git-ignored .env.
    """

    # Active provider id (see llm.PROVIDERS). Defaults to the Volcengine Ark
    # plan gateway (multi-model, one shared endpoint + key).
    provider: str = os.environ.get("OPENAI4S_LLM_PROVIDER", "ark")
    # Empty -> llm.chat resolves the provider's built-in default endpoint.
    base_url: str = ""
    # Empty -> llm.chat resolves the provider's built-in default model id.
    model: str = ""
    # Secret: sourced from the environment (or the git-ignored .env). Empty
    # when unset; llm.chat then raises a clear error.
    api_key: str = field(default="", repr=False)
    # Bounded, but with room to think: reasoning models spend completion tokens
    # on thinking before any text or tool call. At 4096, GLM 5.3 on the Ark
    # Agent Plan (thinking cannot be disabled) ended every agent turn with
    # `finish_reason: length` and nothing to act on, and the turn looped.
    max_tokens: int = int(os.environ.get("OPENAI4S_LLM_MAX_TOKENS", "16384"))
    temperature: float = float(os.environ.get("OPENAI4S_LLM_TEMPERATURE", "0.7"))
    timeout_s: float = float(os.environ.get("OPENAI4S_LLM_TIMEOUT", "120"))
    # Left unparsed on purpose: a ``float()`` here runs inside ``__init__``,
    # before ``__post_init__`` can turn a bad environment value into the
    # message below, so ``OPENAI4S_LLM_TOTAL_TIMEOUT=`` died with a raw
    # "could not convert string to float" from the daemon's boot path.
    total_timeout_s: float = field(
        default_factory=lambda: os.environ.get("OPENAI4S_LLM_TOTAL_TIMEOUT", "900")
    )
    # Transport retry policy for one logical call; see ``llm/transport.py``.
    # Parsed in ``__post_init__`` for the same reason as ``total_timeout_s``.
    # All three stay inside ``total_timeout_s``: the deadline always wins.
    #: Retries after a failed send that is retryable and committed nothing.
    #: The send ceiling is this + 1, never below two (see transport).
    max_retries: int = field(
        default_factory=lambda: os.environ.get("OPENAI4S_LLM_MAX_RETRIES", "2")
    )
    #: Total seconds one logical call may spend waiting between sends.
    retry_budget_s: float = field(
        default_factory=lambda: os.environ.get("OPENAI4S_LLM_RETRY_BUDGET", "30")
    )
    #: Ceiling on one computed backoff wait. A server's ``Retry-After`` is
    #: never shortened by it; only ``retry_budget_s`` limits that.
    retry_max_delay_s: float = field(
        default_factory=lambda: os.environ.get("OPENAI4S_LLM_RETRY_MAX_DELAY", "8")
    )
    #: G-44: ``low`` / ``medium`` / ``high`` chosen for a session (or as the
    #: instance default); ``""`` leaves it to the provider and to
    #: ``OPENAI4S_LLM_REASONING_EFFORT``. Mapped per wire by ``llm/reasoning.py``.
    #: Last, so the positional prefix callers rely on stays as it was.
    reasoning_effort: str = ""

    def __post_init__(self) -> None:
        # ``timeout_s`` reaches ``HTTPExchangeDeadline(idle_timeout=...)``,
        # which refuses a non-positive value with a bare ``ValueError`` that
        # no transport handler catches and ``llm_failure_code`` cannot
        # classify. Refuse it here, once, with the same shape as its sibling.
        if isinstance(self.timeout_s, bool):
            raise ValueError(
                "LLM request timeout must be a finite number greater than 0 seconds"
            )
        try:
            request_timeout = float(self.timeout_s)
        except (TypeError, ValueError, OverflowError) as error:
            raise ValueError(
                "LLM request timeout must be a finite number greater than 0 seconds"
            ) from error
        if not math.isfinite(request_timeout) or request_timeout <= 0:
            raise ValueError(
                "LLM request timeout must be a finite number greater than 0 seconds"
            )
        self.timeout_s = request_timeout
        if isinstance(self.total_timeout_s, bool):
            raise ValueError(
                "LLM total timeout must be a finite number from 1 to 3600 seconds"
            )
        try:
            total_timeout = float(self.total_timeout_s)
        except (TypeError, ValueError, OverflowError) as error:
            raise ValueError(
                "LLM total timeout must be a finite number from 1 to 3600 seconds"
            ) from error
        if not math.isfinite(total_timeout) or not 1 <= total_timeout <= 3600:
            raise ValueError(
                "LLM total timeout must be a finite number from 1 to 3600 seconds"
            )
        self.total_timeout_s = total_timeout
        self.max_retries = _bounded_retry_count(self.max_retries)
        self.retry_budget_s = _bounded_seconds(
            self.retry_budget_s,
            0,
            3600,
            "LLM retry budget must be a finite number from 0 to 3600 seconds",
        )
        self.retry_max_delay_s = _bounded_seconds(
            self.retry_max_delay_s,
            1,
            600,
            "LLM retry max delay must be a finite number from 1 to 600 seconds",
        )
        # Provider ids may be hyphenated; environment-variable names use the
        # shell-safe underscore form (``lab-openai`` -> ``LAB_OPENAI``).
        p = self.provider.strip().upper().replace("-", "_")

        def _resolve(field_val: str, specific: str, generic: str) -> str:
            if field_val:
                return field_val
            return os.environ.get(specific) or os.environ.get(generic, "")

        def _resolve_api_key(field_val: str, specific_val: str, generic: str) -> str:
            for raw in (
                field_val,
                specific_val,
                os.environ.get(generic, ""),
            ):
                val = (raw or "").strip()
                if not is_placeholder_api_key(val):
                    return val
            return ""

        specific_key = ""
        if not _provider_env_alias_ambiguous(self.provider.strip().lower()):
            specific_key = os.environ.get(f"OPENAI4S_{p}_API_KEY", "")
        self.api_key = _resolve_api_key(
            self.api_key, specific_key, "OPENAI4S_LLM_API_KEY"
        )
        self.base_url = _resolve(
            self.base_url, f"OPENAI4S_{p}_BASE_URL", "OPENAI4S_LLM_BASE_URL"
        )
        self.model = _resolve(self.model, f"OPENAI4S_{p}_MODEL", "OPENAI4S_LLM_MODEL")

        # Last-resort: fall back to each provider's conventional native env var
        # (so a user who already has OPENAI_API_KEY / ANTHROPIC_API_KEY set — e.g.
        # for the reference demo — gets a working agent with zero extra config).
        if not self.api_key:
            for native in _NATIVE_KEY_ENV.get(self.provider.strip().lower(), ()):
                val = (os.environ.get(native) or "").strip()
                if not is_placeholder_api_key(val):
                    self.api_key = val
                    break

        # Fill provider built-in defaults so base_url/model are always concrete
        # (status pages, turn logs, etc. read cfg.llm.model directly). Lazy
        # import avoids a config<->llm import cycle.
        if not self.base_url or not self.model:
            try:
                from .llm import PROVIDERS

                spec = PROVIDERS.get(self.provider.strip().lower())
                if spec:
                    self.base_url = self.base_url or spec["base_url"]
                    self.model = self.model or spec["model"]
            except Exception:
                pass


def _env_flag(name: str, default: bool) -> bool:
    """Truthy env flag: unset -> default; '0'/'false'/'no'/'off' -> False."""
    v = os.environ.get(name)
    if v is None:
        return default
    return v.strip().lower() not in ("0", "false", "no", "off", "")


_STRICT_TRUE_VALUES = frozenset(("1", "true", "yes", "on"))
_STRICT_FALSE_VALUES = frozenset(("0", "false", "no", "off"))


def _strict_env_flag(name: str, default: bool = False) -> bool:
    """Read a security-sensitive rollout flag without truthy fall-through.

    The older, general-purpose :func:`_env_flag` deliberately treats any value
    outside its false vocabulary as true.  That is convenient for established
    opt-in controls, but unsafe for dormant roadmap capabilities: a typo such
    as ``OPENAI4S_AUTO_MODE=flase`` must not enable autonomous behaviour.
    Unknown values therefore reject configuration instead of silently choosing
    either branch.
    """

    raw = os.environ.get(name)
    if raw is None:
        return default
    value = raw.strip().lower()
    if value in _STRICT_TRUE_VALUES:
        return True
    if value in _STRICT_FALSE_VALUES:
        return False
    choices = ", ".join(sorted(_STRICT_TRUE_VALUES | _STRICT_FALSE_VALUES))
    raise ValueError(f"invalid {name}: expected one of {choices}")


def _strict_env_tristate(name: str) -> bool | None:
    """Read a three-state flag: unset → None; known true/false; anything else errors.

    Used by experimental judgment so an explicit env value can override the
    Store, while leaving the variable unset still means "consult the Store /
    default off".  The vocabulary is the same as :func:`_strict_env_flag`.
    """

    raw = os.environ.get(name)
    if raw is None:
        return None
    value = raw.strip().lower()
    if value in _STRICT_TRUE_VALUES:
        return True
    if value in _STRICT_FALSE_VALUES:
        return False
    choices = ", ".join(sorted(_STRICT_TRUE_VALUES | _STRICT_FALSE_VALUES))
    raise ValueError(f"invalid {name}: expected one of {choices}")


def _strict_env_choice(name: str, default: str, allowed: frozenset[str]) -> str:
    """Read and validate a closed-vocabulary environment setting."""

    value = os.environ.get(name, default).strip().lower()
    if value not in allowed:
        choices = ", ".join(sorted(allowed))
        raise ValueError(f"invalid {name}: expected one of {choices}")
    return value


def _strict_env_int(
    name: str,
    default: int,
    *,
    minimum: int,
    maximum: int,
) -> int:
    """Read an ASCII integer constrained to a fail-closed safety range."""

    raw = os.environ.get(name)
    if raw is None:
        return default
    value = raw.strip()
    if not value or not value.isascii() or not value.isdigit():
        raise ValueError(f"invalid {name}: expected an integer")
    parsed = int(value, 10)
    if not minimum <= parsed <= maximum:
        raise ValueError(
            f"invalid {name}: expected an integer in [{minimum}, {maximum}]"
        )
    return parsed


def _strict_env_float(
    name: str,
    default: float,
    *,
    minimum: float,
    maximum: float,
) -> float:
    """Read a finite float constrained to a fail-closed safety range."""

    raw = os.environ.get(name)
    if raw is None:
        return default
    value = raw.strip()
    if not value:
        raise ValueError(f"invalid {name}: expected a finite number")
    try:
        parsed = float(value)
    except ValueError as exc:
        raise ValueError(f"invalid {name}: expected a finite number") from exc
    if not math.isfinite(parsed) or not minimum <= parsed <= maximum:
        raise ValueError(
            f"invalid {name}: expected a finite number in [{minimum}, {maximum}]"
        )
    return parsed


def _auto_mode_enabled() -> bool:
    """Parse the Stage 0 Auto Mode preset spelling.

    ``autonomous`` is the product name for the same bounded preset selected by
    the ordinary strict true spellings.  It is deliberately accepted only for
    this setting, not for the individual roadmap flags.
    """

    raw = os.environ.get("OPENAI4S_AUTO_MODE")
    if raw is None:
        return False
    value = raw.strip().lower()
    if value == "autonomous" or value in _STRICT_TRUE_VALUES:
        return True
    if value in _STRICT_FALSE_VALUES:
        return False
    choices = ", ".join(
        sorted(_STRICT_TRUE_VALUES | _STRICT_FALSE_VALUES | {"autonomous"})
    )
    raise ValueError(f"invalid OPENAI4S_AUTO_MODE: expected one of {choices}")


_AUTO_MODE_SELECTION_ENV_FIELDS = (
    ("OPENAI4S_AUTO_MODE", "preset"),
    ("OPENAI4S_RESULT_REVIEW_MODE", "result_review_mode"),
    ("OPENAI4S_APPROVALS_REVIEWER", "approvals_reviewer"),
)


def _auto_mode_deployment_explicit_fields() -> tuple[str, ...]:
    """Selection fields the operator actually set for this Config generation.

    Capturing this beside the parsed values is load-bearing.  Looking at the
    environment later cannot distinguish an unset deployment default from an
    explicit ``off`` after tests, launch wrappers, or embedders have changed
    ``os.environ``.  The Stage 2 resolver needs that distinction so a built-in
    default does not erase an older frame's explicit result-review setting.
    """

    return tuple(
        field_name
        for env_name, field_name in _AUTO_MODE_SELECTION_ENV_FIELDS
        if env_name in os.environ
    )


def _auto_mode_deployment_explicit() -> bool:
    return any(
        env_name in os.environ for env_name, _ in _AUTO_MODE_SELECTION_ENV_FIELDS
    )


@dataclass
class SecurityConfig:
    """Toggles for the defense-in-depth safety layer (openai4s.security).

    A three-layer defense pipeline:
    a pre-exec code-safety classifier, an in-kernel CPython audit hook, and the
    biosecurity / prompt-injection screeners. Everything is opt-out via env so a
    single-user local install keeps working, but the cheap static gates default
    ON so an out-of-the-box run still refuses the obvious attacks.

        safety_mode (OPENAI4S_SAFETY):
            "off"        - no pre-exec code gate at all
            "heuristic"  - static pattern scan only (no LLM cost) [default]
            "llm"        - static fast-path + the e6w LLM classifier for the
                           residual "uncertain" code (needs an API key)
        audit_hook (OPENAI4S_SAFETY_AUDIT_HOOK, default on):
            install the in-kernel dlopen guard.
        biosecurity (OPENAI4S_BIOSECURITY, default on):
            splice the calibrated-accountability (oiO) prompt AND run the diO
            trajectory screener when biosecurity-relevant content is detected.
        injection_scan (OPENAI4S_INJECTION_SCAN, default on):
            screen tool-returned content (web/pdf/mcp) for prompt injection.

    Also carries the network egress fence. ``egress_mode``
    mirrors the enforcement mode read by :mod:`openai4s.egress`:

    * ``off`` (default) — fail-open; no allowlist enforcement, so an install that
      relies on "networking is ON" is unaffected;
    * ``allowlist`` — host.web_fetch / host.web_search / host.bash outbound calls
      are checked against ``egress_allowlist``; a blocked domain returns a
      proxy-403 soft error and the agent must call ``request_network_access``.

    ``egress_allowlist`` is the grouped, host-owned base allowlist (the canonical
    ``egress.EGRESS_GROUPS``); the gateway's Settings → Network panel renders it.
    The hot-path check in :mod:`openai4s.egress` reads ``OPENAI4S_EGRESS``
    fresh on each call so a UI toggle or a test takes effect without rebuilding
    this singleton — this dataclass is the declarative surface, egress.py the
    enforcement engine.
    """

    # default_factory (not a bare default) so the env vars are read at INSTANCE
    # time — a fresh get_config() after `export OPENAI4S_SAFETY=llm` picks it
    # up, rather than being frozen at import.
    safety_mode: str = field(
        default_factory=lambda: os.environ.get("OPENAI4S_SAFETY", "heuristic")
        .strip()
        .lower()
    )
    audit_hook: bool = field(
        default_factory=lambda: _env_flag("OPENAI4S_SAFETY_AUDIT_HOOK", True)
    )
    biosecurity: bool = field(
        default_factory=lambda: _env_flag("OPENAI4S_BIOSECURITY", True)
    )
    injection_scan: bool = field(
        default_factory=lambda: _env_flag("OPENAI4S_INJECTION_SCAN", True)
    )

    def __post_init__(self) -> None:
        if self.safety_mode not in ("off", "heuristic", "llm"):
            self.safety_mode = "heuristic"

    @property
    def code_gate_enabled(self) -> bool:
        return self.safety_mode != "off"

    @property
    def use_llm_classifier(self) -> bool:
        return self.safety_mode == "llm"

    # Read at construction (not class-definition) time so a UI toggle / test that
    # sets OPENAI4S_EGRESS is reflected without reloading the module — matching
    # the fresh-env read in egress.egress_mode().
    egress_mode: str = field(
        default_factory=lambda: os.environ.get("OPENAI4S_EGRESS", "off").strip().lower()
    )
    egress_allowlist: list[dict] = field(default_factory=lambda: _egress_groups())

    def allowlisted_domains(self) -> frozenset[str]:
        """Flattened base domains of the configured allowlist (subdomains match by
        suffix at enforcement time)."""
        return frozenset(
            d.strip().lower()
            for g in self.egress_allowlist
            for d in g.get("domains", [])
        )

    @property
    def egress_enforced(self) -> bool:
        return self.egress_mode in ("allowlist", "allow_list", "on", "1", "enforce")


def _egress_groups() -> list[dict]:
    """Lazy import of the canonical allowlist so config.py stays import-light and
    there is a single source of truth shared with enforcement + the gateway."""
    try:
        from .egress import EGRESS_GROUPS

        return [dict(g, domains=list(g.get("domains", []))) for g in EGRESS_GROUPS]
    except Exception:  # noqa: BLE001 — never let the allowlist break config load
        return []


@dataclass
class ShareConfig:
    """Outbound web-share tunnel config (see docs/webshare.md).

    All values resolve from the environment / git-ignored .env at instance time.
    The auth token is a secret and is filtered like an API key; it is named to
    end in ``AUTH_TOKEN`` so the session-package secret scanners catch it too.
    Sharing is inert until both ``relay_url`` and ``auth_token`` are set.
    """

    relay_url: str = field(
        default_factory=lambda: os.environ.get("OPENAI4S_SHARE_RELAY_URL", "").strip()
    )
    auth_token: str = ""
    base_domain: str = field(
        default_factory=lambda: os.environ.get("OPENAI4S_SHARE_BASE_DOMAIN", "").strip()
    )
    allow_insecure: bool = field(
        default_factory=lambda: _env_flag("OPENAI4S_SHARE_ALLOW_INSECURE", False)
    )

    def __post_init__(self) -> None:
        raw = (
            self.auth_token or os.environ.get("OPENAI4S_SHARE_AUTH_TOKEN", "")
        ).strip()
        self.auth_token = "" if is_placeholder_api_key(raw) else raw

    @property
    def configured(self) -> bool:
        return bool(self.relay_url and self.auth_token)

    def public_url(self, share_id: str) -> str:
        from urllib.parse import urlparse

        domain = self.base_domain or (urlparse(self.relay_url).hostname or "localhost")
        return f"https://{share_id}.{domain}/"


#: Suffix that marks a data root read-only: `OPENAI4S_DATA_ROOTS=/data/sets=ro:/scratch`.
#: `=` rather than `:` because `:` is the list separator. D8 names a
#: "read-only datasets area" as one of the three kinds of root; without a
#: way to say so, every root was writable and a member could put files
#: into -- or over -- the reference datasets everybody analyses.
DATA_ROOT_READONLY_SUFFIX = "=ro"
DATA_ROOT_READWRITE_SUFFIX = "=rw"

#: The subdirectory of a writable root that holds members' personal areas
#: (`<root>/users/<username>/`). A fixed namespace, so "is this another
#: member's scratch?" is a question about a path and not a guess about
#: whether a directory named `alice` is a person or a dataset.
DATA_ROOT_USERS_DIR = "users"


def _data_roots() -> list[Path]:
    """Parse OPENAI4S_DATA_ROOTS (colon-separated allowlist of directories for
    the team file area). Empty/unset -> [] = the file routes stay disabled and
    single-user behavior is untouched (INV-1).

    Root policy rides on the same value: `path=ro` is a read-only root. The
    policy is kept alongside the path (see `data_root_policies`) so callers
    that only want the paths keep getting a plain list."""
    return [path for path, _writable in data_root_policies()]


def data_root_policies() -> list[tuple[Path, bool]]:
    """`(path, writable)` for every configured root."""
    raw = os.environ.get("OPENAI4S_DATA_ROOTS", "").strip()
    if not raw:
        return []
    roots: list[tuple[Path, bool]] = []
    for part in raw.split(":"):
        part = part.strip()
        if not part:
            continue
        writable = True
        if part.endswith(DATA_ROOT_READONLY_SUFFIX):
            part, writable = part[: -len(DATA_ROOT_READONLY_SUFFIX)], False
        elif part.endswith(DATA_ROOT_READWRITE_SUFFIX):
            part = part[: -len(DATA_ROOT_READWRITE_SUFFIX)]
        if part:
            roots.append((Path(part).expanduser(), writable))
    return roots


def _canonical_http_origin(raw: str) -> str:
    """One exact browser origin, normalized for comparison with ``Origin``.

    This deliberately supports no wildcard, path, credentials, query, or
    fragment.  The value is an authority trusted by an operator, not a URL
    pattern, and accepting a broader spelling here would silently widen the
    gateway's CSRF boundary.
    """

    text = str(raw or "").strip()
    try:
        parsed = urlsplit(text)
        port = parsed.port
    except ValueError as error:
        raise ValueError(
            "OPENAI4S_TRUSTED_PROXY_ORIGINS contains an invalid origin"
        ) from error
    scheme = parsed.scheme.lower()
    host = parsed.hostname
    if (
        scheme not in {"http", "https"}
        or not host
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path not in {"", "/"}
        or parsed.query
        or parsed.fragment
        or "*" in host
        or "\\" in text
        or any(character.isspace() or ord(character) < 0x20 for character in text)
    ):
        raise ValueError(
            "OPENAI4S_TRUSTED_PROXY_ORIGINS entries must be exact http(s) origins"
        )
    host = host.lower()
    if ":" in host:
        authority = f"[{host}]"
    else:
        try:
            authority = host.encode("idna").decode("ascii")
        except UnicodeError as error:
            raise ValueError(
                "OPENAI4S_TRUSTED_PROXY_ORIGINS contains an invalid hostname"
            ) from error
    if port is not None and not (
        (scheme == "http" and port == 80) or (scheme == "https" and port == 443)
    ):
        authority += f":{port}"
    return f"{scheme}://{authority}"


def _trusted_proxy_origins() -> tuple[str, ...]:
    """Exact external origins admitted when a TLS proxy rewrites ``Host``."""

    raw = os.environ.get("OPENAI4S_TRUSTED_PROXY_ORIGINS", "").strip()
    if not raw:
        return ()
    origins: list[str] = []
    for part in raw.split(","):
        if not part.strip():
            continue
        origin = _canonical_http_origin(part)
        if origin not in origins:
            origins.append(origin)
    return tuple(origins)


@dataclass(frozen=True)
class RoadmapFeatureFlags:
    """Stage 1--12 rollout reservations from the Auto Mode master plan.

    Every flag defaults off. Stage 1--12 consume only their own flags. Stage
    12 is the GA kill-switch declaration; it does not silently enable earlier
    stages.
    """

    stage1_trusted_delivery: bool = field(
        default_factory=lambda: _strict_env_flag("OPENAI4S_STAGE1_TRUSTED_DELIVERY")
    )
    stage2_auto_run_storage: bool = field(
        default_factory=lambda: _strict_env_flag("OPENAI4S_STAGE2_AUTO_RUN_STORAGE")
    )
    stage3_scientific_review_shadow: bool = field(
        default_factory=lambda: _strict_env_flag(
            "OPENAI4S_STAGE3_SCIENTIFIC_REVIEW_SHADOW"
        )
    )
    stage4_review_completion_gate: bool = field(
        default_factory=lambda: _strict_env_flag(
            "OPENAI4S_STAGE4_REVIEW_COMPLETION_GATE"
        )
    )
    stage5_auto_repair: bool = field(
        default_factory=lambda: _strict_env_flag("OPENAI4S_STAGE5_AUTO_REPAIR")
    )
    stage6_guardian_shadow: bool = field(
        default_factory=lambda: _strict_env_flag("OPENAI4S_STAGE6_GUARDIAN_SHADOW")
    )
    stage7_guardian_enforcement: bool = field(
        default_factory=lambda: _strict_env_flag("OPENAI4S_STAGE7_GUARDIAN_ENFORCEMENT")
    )
    stage8_live_notebook_lineage: bool = field(
        default_factory=lambda: _strict_env_flag(
            "OPENAI4S_STAGE8_LIVE_NOTEBOOK_LINEAGE"
        )
    )
    stage9_artifact_workbench: bool = field(
        default_factory=lambda: _strict_env_flag("OPENAI4S_STAGE9_ARTIFACT_WORKBENCH")
    )
    stage10_scientific_connectors: bool = field(
        default_factory=lambda: _strict_env_flag(
            "OPENAI4S_STAGE10_SCIENTIFIC_CONNECTORS"
        )
    )
    stage11_durable_remote_compute: bool = field(
        default_factory=lambda: _strict_env_flag(
            "OPENAI4S_STAGE11_DURABLE_REMOTE_COMPUTE"
        )
    )
    stage12_auto_mode_ga: bool = field(
        default_factory=lambda: _strict_env_flag("OPENAI4S_STAGE12_AUTO_MODE_GA")
    )

    def __post_init__(self) -> None:
        # Dataclasses do not enforce annotations for direct construction.  Do
        # not let ``1`` or a non-empty string become an accidental enable.
        for name, value in self.__dict__.items():
            if type(value) is not bool:
                raise ValueError(f"{name} must be a bool")


_JUDGMENT_PROVIDERS = frozenset(("typesafe", "llm"))
_JUDGMENT_DEFAULT_MODEL = "jev-1.13.0"


def _judgment_model() -> str:
    raw = os.environ.get("OPENAI4S_JUDGMENT_MODEL")
    if raw is None:
        return _JUDGMENT_DEFAULT_MODEL
    value = raw.strip()
    if not value:
        raise ValueError(
            "invalid OPENAI4S_JUDGMENT_MODEL: expected a non-empty model id"
        )
    return value


@dataclass(frozen=True)
class ExperimentalJudgmentFlags:
    """Default-off experimental semantic judgment layer (TypeSafe Jev).

    Capability fields are tri-state: ``None`` means unset (consult Store /
    default off).  An explicit env value is a kill switch or a headless enable
    and wins over the Store.  Typos such as ``flase`` raise rather than
    silently enabling the feature.
    """

    master: bool | None = field(
        default_factory=lambda: _strict_env_tristate("OPENAI4S_EXPERIMENTAL_JUDGMENT")
    )
    skill_suggest: bool | None = field(
        default_factory=lambda: _strict_env_tristate("OPENAI4S_JUDGMENT_SKILL_SUGGEST")
    )
    literature_check: bool | None = field(
        default_factory=lambda: _strict_env_tristate("OPENAI4S_JUDGMENT_LITERATURE")
    )
    text_features: bool | None = field(
        default_factory=lambda: _strict_env_tristate("OPENAI4S_JUDGMENT_TEXT_FEATURES")
    )
    safety_shadow: bool | None = field(
        default_factory=lambda: _strict_env_tristate("OPENAI4S_JUDGMENT_SAFETY_SHADOW")
    )
    task_mode_shadow: bool | None = field(
        default_factory=lambda: _strict_env_tristate(
            "OPENAI4S_JUDGMENT_TASK_MODE_SHADOW"
        )
    )
    provider: str = field(
        default_factory=lambda: _strict_env_choice(
            "OPENAI4S_JUDGMENT_PROVIDER", "typesafe", _JUDGMENT_PROVIDERS
        )
    )
    model: str = field(default_factory=_judgment_model)
    timeout_s: float = field(
        default_factory=lambda: _strict_env_float(
            "OPENAI4S_JUDGMENT_TIMEOUT_S", 3.0, minimum=0.1, maximum=30.0
        )
    )

    def __post_init__(self) -> None:
        for name in (
            "master",
            "skill_suggest",
            "literature_check",
            "text_features",
            "safety_shadow",
            "task_mode_shadow",
        ):
            value = getattr(self, name)
            if value is not None and type(value) is not bool:
                raise ValueError(f"{name} must be a bool or None")
        if self.provider not in _JUDGMENT_PROVIDERS:
            allowed = ", ".join(sorted(_JUDGMENT_PROVIDERS))
            raise ValueError(f"invalid provider: expected one of {allowed}")
        if not isinstance(self.model, str) or not self.model.strip():
            raise ValueError("model must be a non-empty string")
        timeout = self.timeout_s
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
            raise ValueError("timeout_s must be a finite number in [0.1, 30]")
        timeout_f = float(timeout)
        if not math.isfinite(timeout_f) or not 0.1 <= timeout_f <= 30.0:
            raise ValueError("timeout_s must be a finite number in [0.1, 30]")


_RESULT_REVIEW_MODES = frozenset(("off", "review_only", "auto_fix"))
_APPROVAL_REVIEWERS = frozenset(("user", "auto_review"))
GUARDIAN_BUDGET_FIELDS = frozenset(
    (
        "guardian_timeout_s",
        "guardian_consecutive_denial_limit",
        "guardian_window_size",
        "guardian_window_denial_limit",
    )
)

# Stage 0 froze the selection precedence; the Stage 2 durable project/frame
# resolver implements and preserves this exact order. ``deployment_explicit``
# intentionally differs from the built-in
# default: an unset deployment value must not erase an older frame's result-
# review preference during compatibility migration.
AUTO_MODE_SELECTION_PRECEDENCE = (
    "import_quarantine",
    "frame",
    "project",
    "deployment_explicit",
    "legacy_result_review",
    "built_in_defaults",
)
AUTO_MODE_LEGACY_RESULT_REVIEW_MODE = "review_only"
AUTO_MODE_LEGACY_CAN_ENABLE_PERMISSION_REVIEW = False
AUTO_MODE_IMPORT_QUARANTINE_SELECTION = (False, "off", "user")


@dataclass(frozen=True)
class AutoModeBudgets:
    """Fail-closed deployment ceilings for the autonomous preset.

    Stage 2 publishes these as read-only policy and freezes them into durable
    runs; it does not accept a partial project/frame budget override. A later
    policy layer may add a complete resolver whose overrides only tighten them.
    """

    max_review_rounds: int = field(
        default_factory=lambda: _strict_env_int(
            "OPENAI4S_AUTO_MAX_REVIEW_ROUNDS", 2, minimum=1, maximum=2
        )
    )
    max_repair_rounds: int = field(
        default_factory=lambda: _strict_env_int(
            "OPENAI4S_AUTO_MAX_REPAIR_ROUNDS", 2, minimum=0, maximum=2
        )
    )
    repair_turns_per_round: int = field(
        default_factory=lambda: _strict_env_int(
            "OPENAI4S_AUTO_REPAIR_TURNS_PER_ROUND", 12, minimum=0, maximum=12
        )
    )
    max_extra_cells: int = field(
        default_factory=lambda: _strict_env_int(
            "OPENAI4S_AUTO_MAX_EXTRA_CELLS", 30, minimum=0, maximum=30
        )
    )
    wall_time_s: int = field(
        default_factory=lambda: _strict_env_int(
            "OPENAI4S_AUTO_WALL_TIME_S", 900, minimum=1, maximum=900
        )
    )
    extra_token_multiplier: float = field(
        default_factory=lambda: _strict_env_float(
            "OPENAI4S_AUTO_EXTRA_TOKEN_MULTIPLIER",
            1.5,
            minimum=0.0,
            maximum=1.5,
        )
    )
    repeated_finding_limit: int = field(
        default_factory=lambda: _strict_env_int(
            "OPENAI4S_AUTO_REPEATED_FINDING_LIMIT", 2, minimum=1, maximum=2
        )
    )
    same_action_no_delta_limit: int = field(
        default_factory=lambda: _strict_env_int(
            "OPENAI4S_AUTO_SAME_ACTION_NO_DELTA_LIMIT", 3, minimum=1, maximum=3
        )
    )
    no_progress_turn_limit: int = field(
        default_factory=lambda: _strict_env_int(
            "OPENAI4S_AUTO_NO_PROGRESS_TURN_LIMIT", 5, minimum=1, maximum=5
        )
    )
    guardian_timeout_s: int = field(
        default_factory=lambda: _strict_env_int(
            "OPENAI4S_AUTO_GUARDIAN_TIMEOUT_S", 90, minimum=1, maximum=90
        )
    )
    guardian_consecutive_denial_limit: int = field(
        default_factory=lambda: _strict_env_int(
            "OPENAI4S_AUTO_GUARDIAN_CONSECUTIVE_DENIAL_LIMIT",
            3,
            minimum=1,
            maximum=3,
        )
    )
    guardian_window_size: int = field(
        default_factory=lambda: _strict_env_int(
            "OPENAI4S_AUTO_GUARDIAN_WINDOW_SIZE", 50, minimum=50, maximum=50
        )
    )
    guardian_window_denial_limit: int = field(
        default_factory=lambda: _strict_env_int(
            "OPENAI4S_AUTO_GUARDIAN_WINDOW_DENIAL_LIMIT",
            10,
            minimum=1,
            maximum=10,
        )
    )

    def __post_init__(self) -> None:
        integer_ranges = {
            "max_review_rounds": (1, 2),
            "max_repair_rounds": (0, 2),
            "repair_turns_per_round": (0, 12),
            "max_extra_cells": (0, 30),
            "wall_time_s": (1, 900),
            "repeated_finding_limit": (1, 2),
            "same_action_no_delta_limit": (1, 3),
            "no_progress_turn_limit": (1, 5),
            "guardian_timeout_s": (1, 90),
            "guardian_consecutive_denial_limit": (1, 3),
            "guardian_window_size": (50, 50),
            "guardian_window_denial_limit": (1, 10),
        }
        for name, (minimum, maximum) in integer_ranges.items():
            value = getattr(self, name)
            if type(value) is not int or not minimum <= value <= maximum:
                raise ValueError(f"{name} must be an integer in [{minimum}, {maximum}]")
        token_multiplier = self.extra_token_multiplier
        if (
            isinstance(token_multiplier, bool)
            or not isinstance(token_multiplier, (int, float))
            or not math.isfinite(float(token_multiplier))
            or not 0.0 <= float(token_multiplier) <= 1.5
        ):
            raise ValueError("extra_token_multiplier must be in [0.0, 1.5]")
        object.__setattr__(self, "extra_token_multiplier", float(token_multiplier))
        if self.guardian_window_denial_limit > self.guardian_window_size:
            raise ValueError(
                "guardian_window_denial_limit must not exceed guardian_window_size"
            )

    def field_authority(self, name: str) -> str:
        """Return the single authority that meters one public budget field.

        Guardian ceilings stay owned by Guardian durable state. Everything
        else is metered by Auto Budget admission. A field must not have two
        counters.
        """

        if name in GUARDIAN_BUDGET_FIELDS:
            return "guardian"
        if name in self.__dataclass_fields__:
            return "auto_budget"
        raise KeyError(name)


@dataclass(frozen=True)
class AutoModeConfig:
    """Deployment selection parsed for the Stage 2 Auto Mode resolver.

    ``enabled`` represents the UI/CLI preset, not a permission bypass.
    The preset is normalized here so no contradictory configuration can exist:
    enabled always means ``auto_fix`` + ``auto_review`` + bounded budgets.
    Stage 2 stores/resolves this selection; later stages own execution.
    """

    enabled: bool = field(default_factory=_auto_mode_enabled)
    result_review_mode: str = field(
        default_factory=lambda: _strict_env_choice(
            "OPENAI4S_RESULT_REVIEW_MODE", "off", _RESULT_REVIEW_MODES
        )
    )
    approvals_reviewer: str = field(
        default_factory=lambda: _strict_env_choice(
            "OPENAI4S_APPROVALS_REVIEWER", "user", _APPROVAL_REVIEWERS
        )
    )
    budgets: AutoModeBudgets = field(default_factory=AutoModeBudgets)
    # These are captured metadata, not another enable switch.  In particular,
    # OPENAI4S_AUTO_MODE=off is semantically different from an unset variable
    # even though both normalize to the same values.
    deployment_explicit: bool = field(default_factory=_auto_mode_deployment_explicit)
    deployment_explicit_fields: tuple[str, ...] = field(
        default_factory=_auto_mode_deployment_explicit_fields
    )

    def __post_init__(self) -> None:
        if type(self.enabled) is not bool:
            raise ValueError("enabled must be a bool")
        if not isinstance(self.result_review_mode, str):
            raise ValueError("result_review_mode must be a string")
        if not isinstance(self.approvals_reviewer, str):
            raise ValueError("approvals_reviewer must be a string")
        if not isinstance(self.budgets, AutoModeBudgets):
            raise ValueError("budgets must be an AutoModeBudgets")
        if type(self.deployment_explicit) is not bool:
            raise ValueError("deployment_explicit must be a bool")
        if not isinstance(self.deployment_explicit_fields, tuple) or any(
            not isinstance(field_name, str)
            or field_name not in {"preset", "result_review_mode", "approvals_reviewer"}
            for field_name in self.deployment_explicit_fields
        ):
            raise ValueError("deployment_explicit_fields contains an unknown field")
        if len(set(self.deployment_explicit_fields)) != len(
            self.deployment_explicit_fields
        ):
            raise ValueError("deployment_explicit_fields must not contain duplicates")
        if self.deployment_explicit_fields and not self.deployment_explicit:
            # Direct construction can supply metadata too.  A named explicit
            # field and an explicit=false bit cannot both be true; reject the
            # ambiguous input rather than silently choosing whichever a caller
            # happened to inspect.
            raise ValueError(
                "deployment_explicit must be true when explicit fields are present"
            )
        result_mode = self.result_review_mode.strip().lower()
        approvals_reviewer = self.approvals_reviewer.strip().lower()
        if result_mode not in _RESULT_REVIEW_MODES:
            choices = ", ".join(sorted(_RESULT_REVIEW_MODES))
            raise ValueError(f"invalid result_review_mode: expected one of {choices}")
        if approvals_reviewer not in _APPROVAL_REVIEWERS:
            choices = ", ".join(sorted(_APPROVAL_REVIEWERS))
            raise ValueError(f"invalid approvals_reviewer: expected one of {choices}")
        if self.enabled:
            result_mode = "auto_fix"
            approvals_reviewer = "auto_review"
        object.__setattr__(self, "result_review_mode", result_mode)
        object.__setattr__(self, "approvals_reviewer", approvals_reviewer)

    @property
    def preset(self) -> str:
        return "autonomous" if self.enabled else "off"


@dataclass
class Config:
    data_dir: Path = field(default_factory=_default_data_dir)
    host: str = os.environ.get("OPENAI4S_HOST", "127.0.0.1")
    port: int = int(os.environ.get("OPENAI4S_PORT", "8760"))
    llm: LLMConfig = field(default_factory=LLMConfig)
    security: SecurityConfig = field(default_factory=SecurityConfig)
    share: ShareConfig = field(default_factory=ShareConfig)
    # skills root: repo-local skills/ dir by default
    skills_dir: Path = field(
        default_factory=lambda: Path(
            os.environ.get(
                "OPENAI4S_SKILLS_DIR",
                str(Path(__file__).resolve().parent.parent / "skills"),
            )
        )
    )
    # max agent turns per user message (outer Code-as-Action loop bound)
    max_turns: int = int(os.environ.get("OPENAI4S_MAX_TURNS", "64"))
    # turn budget for explore mode (autonomous deep exploration) — deliberately
    # larger than max_turns so an open-ended investigation can run to completion
    explore_max_turns: int = int(os.environ.get("OPENAI4S_EXPLORE_MAX_TURNS", "96"))
    # Model context window in tokens (default 256k; override per model/provider).
    context_window_tokens: int = int(
        os.environ.get("OPENAI4S_CONTEXT_WINDOW", "262144")
    )
    # Compact when the estimated prompt token count crosses this FRACTION of the
    # context window (compaction triggers as the window fills, not by a
    # raw message count). 0.75 leaves headroom for the next reply.
    compaction_trigger_ratio: float = float(
        os.environ.get("OPENAI4S_COMPACTION_TRIGGER_RATIO", "0.75")
    )
    # replay: when true, the root agent records every host_call into a tape
    # so an exported notebook can be replayed offline.
    record_tape: bool = os.environ.get("OPENAI4S_RECORD_TAPE", "") not in ("", "0")
    # read-only Notebook by default; set OPENAI4S_NOTEBOOK_REPL=1 to re-enable the
    # in-Notebook developer REPL.
    notebook_repl: bool = field(
        default_factory=lambda: _env_flag("OPENAI4S_NOTEBOOK_REPL", False)
    )
    # Team Server mode (docs/team-server-plan.md): ON forces web login and
    # ownership filtering; OFF (default) keeps single-user behavior unchanged
    # (INV-1). Read at instance time so tests/UI toggles see a fresh value.
    # Declared LAST (with data_roots): the constructor's positional prefix is
    # a pinned public contract (test_public_api_contract), so new fields
    # append rather than insert.
    team_mode: bool = field(
        default_factory=lambda: _env_flag("OPENAI4S_TEAM_MODE", False)
    )
    # Allowlisted roots for the team file area (OPENAI4S_DATA_ROOTS, colon-
    # separated). Empty = feature dormant.
    data_roots: list[Path] = field(default_factory=_data_roots)
    # Stage 0 fields are appended to preserve Config's positional prefix. Each
    # corresponding Stage 1–12 consumer remains independently gated and default-off.
    roadmap_features: RoadmapFeatureFlags = field(default_factory=RoadmapFeatureFlags)
    auto_mode: AutoModeConfig = field(default_factory=AutoModeConfig)
    # Exact browser origins allowed to differ from the backend Host header when
    # a trusted TLS reverse proxy rewrites Host to the loopback upstream. Empty
    # preserves the literal Origin.netloc == Host check.
    trusted_proxy_origins: tuple[str, ...] = field(
        default_factory=_trusted_proxy_origins
    )
    experimental_judgment: ExperimentalJudgmentFlags = field(
        default_factory=ExperimentalJudgmentFlags
    )

    def ensure_dirs(self) -> None:
        from openai4s.security.permissions import harden_dir

        # The data dir holds the credential database, artifacts, and logs. It
        # was created at the process umask (0755 on most systems), so every
        # local account could list and read it.
        self.data_dir.mkdir(parents=True, exist_ok=True)
        harden_dir(self.data_dir)
        for sub in ("logs", "artifacts", "tool-results", "compaction-history"):
            path = self.data_dir / sub
            path.mkdir(parents=True, exist_ok=True)
            harden_dir(path)

    @property
    def logs_dir(self) -> Path:
        return self.data_dir / "logs"

    @property
    def artifacts_dir(self) -> Path:
        return self.data_dir / "artifacts"

    @property
    def shares_dir(self) -> Path:
        return self.data_dir / "shares"

    @property
    def compaction_dir(self) -> Path:
        return self.data_dir / "compaction-history"

    @property
    def db_path(self) -> Path:
        return self.data_dir / "openai4s.db"

    @property
    def tape_path(self) -> Path:
        return self.data_dir / "openai4s_tape.json"

    @property
    def pidfile(self) -> Path:
        return self.data_dir / "openai4s.pid"

    @property
    def statefile(self) -> Path:
        return self.data_dir / "daemon.json"


_CONFIG: Config | None = None


def get_config(*, initialize_dirs: bool = True) -> Config:
    """Resolve configuration, optionally without creating or hardening paths.

    The read-only path does not publish a new singleton: normal callers retain
    the existing initialized-config contract.
    """
    global _CONFIG
    if _CONFIG is None:
        cfg = Config()
        if not initialize_dirs:
            return cfg
        cfg.ensure_dirs()
        _CONFIG = cfg
    return _CONFIG
