"""Correlation IDs and structured, redacted logging.

The daemon logged with bare ``print()`` and carried no request identity at all,
so a user reporting "my run failed" could not be tied to the HTTP request, the
session, the execution, or the remote job it became. Support meant guessing from
timestamps.

Two pieces:

* a **correlation id** carried in a ``ContextVar``, so any code reached from a
  request — including a background thread it spawns — can stamp its output with
  the same id without every function growing a parameter; and
* a **structured emitter** that writes one JSON object per line with that id
  attached, and refuses to serialize anything that looks like a credential.

## Redaction is deny-by-default, not a denylist

The proposal is explicit that logs, diagnostics, and exports must contain no
secret material, and that a denylist is not evidence of that. So this does not
try to spot secrets by name. It emits only fields a caller passed explicitly,
and it scrubs any *value* that looks like a credential — a broker reference's
target, a long opaque token, an Authorization header — wherever it appears,
including nested. A field whose value cannot be shown is replaced by a
fingerprint, so two log lines can still be correlated to the same secret without
either revealing it.

Prompts and research data are never logged by this module. There is no
`log_prompt`; the model's messages and the kernel's data are the two things most
likely to carry a user's unpublished work, and the safe default is that they do
not leave the process through this path at all.
"""

from __future__ import annotations

import contextvars
import functools
import hashlib
import json
import logging
import logging.handlers
import os
import re
import sys
import threading
import time
import uuid
from typing import Any, Callable
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

# The id for the unit of work currently in flight. A ContextVar rather than a
# thread-local because within one thread it survives into everything that thread
# calls without any of it taking an id parameter.
#
# It does *not* cross a thread by itself -- a new `threading.Thread` starts with
# an empty context -- and the comment here used to claim it did. See
# `carry_context` below, which is what actually carries it, and which the
# request-serving spawn sites go through.
_correlation_id: contextvars.ContextVar[str] = contextvars.ContextVar(
    "openai4s_correlation_id", default=""
)

# Off unless asked for. Structured logs are an operator tool; turning them on by
# default would change what every existing deployment writes to disk.
_ENABLED_ENV = "OPENAI4S_STRUCTURED_LOGS"

# Values at or above this length that look opaque are treated as credential
# material. Chosen to sit above ordinary identifiers (a uuid4 hex is 32) and at
# or below real keys (sk-... tokens run 40+).
_OPAQUE_MIN = 24

_SENSITIVE_KEYS = (
    "api_key",
    "apikey",
    "authorization",
    "credential",
    "env",
    "password",
    "secret",
    "token",
)


def new_correlation_id() -> str:
    """A fresh id. Short enough to eyeball in a log, wide enough not to collide."""
    return uuid.uuid4().hex[:16]


def correlation_id() -> str:
    return _correlation_id.get()


def set_correlation_id(value: str) -> contextvars.Token:
    return _correlation_id.set(str(value or ""))


# SCI-22: the step id of the `delegate` call this context is inside. The
# children that call starts run with its context (`carry_context`), so each
# step they relay into the parent session names the delegation card it belongs
# to -- live and in the stored row a reload reads.
_delegate_step: contextvars.ContextVar[str] = contextvars.ContextVar(
    "openai4s_delegate_step", default=""
)


def delegate_step() -> str:
    return _delegate_step.get()


def set_delegate_step(value: str) -> contextvars.Token:
    return _delegate_step.set(str(value or ""))


def reset_delegate_step(token: contextvars.Token) -> None:
    try:
        _delegate_step.reset(token)
    except ValueError:
        # Reset from another context: leave that context's value alone.
        pass


def carry_context(fn: Callable[..., Any]) -> Callable[..., Any]:
    """Wrap ``fn`` so a thread running it sees the *caller's* context.

    The comment above ``_correlation_id`` used to say a ContextVar was chosen
    "because the gateway hands requests to threads *and* the value has to
    survive into anything those threads schedule". That is precisely what a
    ContextVar does not do: a new ``threading.Thread`` starts with an empty
    context, so the id set while serving the request was gone the moment the
    work moved to a job thread -- which is where the slow, failure-prone work
    happens and where an id is worth having. Every structured log line emitted
    from a turn, a plan or a REPL job carried an empty ``request_id``, so the
    id a user quotes from a failed request matched nothing in the log for the
    work that actually failed.

    Capture happens here, on the spawning thread, at spawn time. Each call
    copies a fresh context, so two jobs started from two requests never share
    one and neither can reset the other's.

    Deliberately *not* applied to daemon-lifetime threads -- the idle sweeper,
    the share sweeper, the WebSocket drain, the MCP readers. Those are not
    serving the request that happened to start them, and stamping every later
    sweep with that request's id would be a false attribution, which is worse
    than a missing one because it gets believed.
    """
    context = contextvars.copy_context()
    return functools.partial(context.run, fn)


def reset_correlation_id(token: contextvars.Token) -> None:
    try:
        _correlation_id.reset(token)
    except ValueError:
        # The token belongs to a different context (the caller crossed a thread
        # boundary). Losing the reset is harmless; the context dies with it.
        pass


def fingerprint(value: str) -> str:
    """A stable, non-reversible tag so two lines can be tied to one secret."""
    return hashlib.sha256(str(value).encode("utf-8", "replace")).hexdigest()[:12]


def _looks_opaque(text: str) -> bool:
    """A long run of credential-shaped characters and nothing else.

    Deliberately shape-based rather than name-based: a secret stored under an
    unremarkable key is exactly the one a name rule misses.
    """
    if len(text) < _OPAQUE_MIN:
        return False
    if " " in text or "\n" in text:
        return False
    allowed = set(
        "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_.+/=:"
    )
    if not set(text) <= allowed:
        return False
    # A path or URL is long and opaque-looking but is not a credential, and
    # redacting it would make the log useless for the thing it is for.
    if text.startswith(("/", "./", "http://", "https://", "file://")):
        return False
    # Must actually mix character classes; "aaaaaaaa..." is not a key.
    return any(c.isdigit() for c in text) and any(c.isalpha() for c in text)


def redact(value: Any, *, _key: str = "", _depth: int = 0) -> Any:
    """Return `value` with credential material replaced by a fingerprint."""
    if _depth > 6:
        return "<too-deep>"
    if isinstance(value, dict):
        return {k: redact(v, _key=str(k), _depth=_depth + 1) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact(v, _key=_key, _depth=_depth + 1) for v in value]
    if not isinstance(value, str):
        return value

    key_is_sensitive = any(s in _key.lower() for s in _SENSITIVE_KEYS)
    # A broker reference is not itself a secret, but it names one; keep it,
    # since its whole purpose is to be safe to record.
    if value.startswith("secret://"):
        return value
    if key_is_sensitive and value:
        return f"<redacted:{fingerprint(value)}>"
    if _looks_opaque(value):
        return f"<redacted:{fingerprint(value)}>"
    return value


def redact_text(text: str) -> str:
    """Redact credential-shaped *tokens inside free text*.

    `redact` works on field values: it asks whether a whole string is a
    credential. That is the wrong question for a log line, where a key sits in
    the middle of a sentence — the surrounding spaces alone make the whole
    string "not opaque", so a stray `print(token)` sails through untouched.
    This scans word by word instead.

    Needed specifically for the diagnostic bundle: a line some future code
    emits without knowing about redaction still has to be safe to share, and
    "the author should have used the structured logger" is not a control.

    Words are split at any whitespace, and outside a URL a token is a run of
    the characters `_looks_opaque` admits, whatever sets it off. Splitting at
    the space character and trimming a list of punctuation kept a token after
    a newline, a tab or an ideographic space, before `!`, `?` or `…`, and
    after the `\\n` that `json.dumps` writes for a newline -- glued to its
    neighbours, the word was not opaque.
    """
    out = []
    for word in _WHITESPACE.split(str(text)):
        # Punctuation commonly abuts a token in prose ("key=sk-…," / "(sk-…)").
        stripped = word.strip("\"'`,;:()[]{}<>")
        if stripped.startswith(("http://", "https://", "ws://", "wss://")):
            # A URL has no spaces, so word-scanning sees the whole thing at
            # once — and `_looks_opaque` deliberately answers False for it,
            # because redacting every URL would gut the log. The credential is
            # *inside*, in a query value or a path segment, so it needs the
            # structural pass instead. A line of the shape
            # `listening at http://127.0.0.1:8760/?token=…` used to be the
            # daemon's startup banner on stdout, which packaged launchers
            # redirect into the file the support bundle collects. Startup no
            # longer prints the token; an older log or a cell can still emit
            # that shape, and the redactor still has to catch it.
            out.append(word.replace(stripped, redact_url(stripped)))
        else:
            out.append(_TOKEN_RUN.sub(_redact_run, word))
    return "".join(out)


#: Whitespace kept as a separate piece, so the line is rebuilt as written.
_WHITESPACE = re.compile(r"(\s+)")
#: A maximal run of the characters `_looks_opaque` admits.
_TOKEN_RUN = re.compile(r"[A-Za-z0-9\-_.+/=:]+")


def _redact_run(match: re.Match[str]) -> str:
    run = match.group(0)
    return f"<redacted:{fingerprint(run)}>" if _looks_opaque(run) else run


#: A home directory by *shape*, whoever owns it. `str.replace($HOME, "~")`
#: only ever sees this process's own, and a diagnostic bundle is shipped to
#: someone else: a path under a collaborator's home, a shared machine or a
#: mounted volume names a person exactly as squarely.
_HOME_SHAPED = re.compile(
    r"(?:/Users/|/home/|[A-Za-z]:\\Users\\)[^/\\\s:\"'`,;()\[\]{}<>]+",
    re.IGNORECASE,
)
#: An account on a machine. Deliberately not "a shell command": there is no
#: boundary between a command quoted inside a failure message and the rest of
#: that message, so a rule wide enough to remove one removes the description
#: the log exists to carry. The identity inside it is separable, and is the
#: part that is worth removing.
#:
#: The right-hand side has to look like a host and not merely like text after
#: an `@`, or this eats `pkg@1.2.3` — a package spec, which the daemon logs on
#: every environment build and which is exactly the sort of line someone opens
#: a bundle to read. Address, or dotted name ending in a TLD, or `localhost`.
#: Residual, stated rather than hidden: a bare single-label host (`user@build`)
#: does not match, because nothing separates it from the false positives.
_USER_AT_HOST = re.compile(
    r"\b[\w.+-]+@(?:"
    r"(?:\d{1,3}\.){3}\d{1,3}"
    r"|[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}"
    r"|localhost"
    r")\b"
)


#: Query parameters that hold credentials on real scientific APIs. Matched by
#: substring so `apikey`, `api_key` and `X-Api-Key` all land.
CREDENTIAL_PARAMS = ("key", "token", "secret", "password", "auth", "signature", "sig")


def _redact_path(path: str) -> str:
    """Fingerprint any path segment that looks like a credential.

    `redact_text` splits on spaces, and a URL has none — so a key embedded in
    the path (`/v1/sk-live-.../records`) arrives as a single "word" whose
    slashes and dots stop it reading as opaque, and it survives untouched. That
    is not hypothetical: path-style keys are ordinary in scientific APIs, and
    the test for it is what found this. Segments are the right unit because
    each one is exactly the kind of token the opacity check was written for.
    """
    return "/".join(
        f"<redacted:{fingerprint(segment)}>" if _looks_opaque(segment) else segment
        for segment in path.split("/")
    )


def _redact_netloc(netloc: str) -> str:
    """Userinfo is a credential by definition when it has a password."""
    if "@" not in netloc:
        return netloc
    userinfo, _, host = netloc.rpartition("@")
    user, sep, secret = userinfo.partition(":")
    if sep and secret:
        return f"{user}:<redacted:{fingerprint(secret)}>@{host}"
    if _looks_opaque(userinfo):
        return f"<redacted:{fingerprint(userinfo)}>@{host}"
    return netloc


def _redact_fragment(fragment: str) -> str:
    """The half of a URL that never reaches a server, and therefore holds the
    credentials that are not supposed to.

    OAuth's implicit flow puts the access token after the `#` precisely so it
    stays in the browser -- which means a fragment token appearing in a local
    log is one the browser handed to this machine. It was passed through
    untouched while the query beside it was scrubbed.

    Parsed as a query when it looks like one, since that is what the flow
    produces; otherwise judged whole, so a bare opaque fragment is not missed
    for want of an `=`.
    """
    if not fragment:
        return fragment
    if "=" in fragment:
        pairs = parse_qsl(fragment, keep_blank_values=True)
        if pairs:
            return urlencode(
                [
                    (
                        name,
                        # EVERY value, not the ones on a name denylist. `#code=`
                        # is an authorization code and `#state=` a CSRF token;
                        # a denylist is the rule that fails on the next name
                        # somebody chooses, and a fragment is where a browser
                        # puts what it does not want sent to a server -- so a
                        # value there is a credential by position, not by name.
                        # The parameter name stays: which parameters were
                        # present is provenance, the value is the secret.
                        f"<redacted:{fingerprint(value)}>" if value else value,
                    )
                    for name, value in pairs
                ]
            )
    if _looks_opaque(fragment):
        return f"<redacted:{fingerprint(fragment)}>"
    return fragment


def _credential_name(name: str) -> bool:
    return any(bit in name.lower() for bit in CREDENTIAL_PARAMS)


def _redact_after_semicolons(value: str) -> str:
    """Fingerprint a credential-named ``name=value`` after a ``;``.

    `parse_qsl` splits a query on ``&`` only, so ``?a=1;api_key=SECRET`` is
    one parameter ``a``, and the secret rode through as its value -- though a
    server that also splits on ``;`` reads it as ``api_key``.
    """
    pieces = value.split(";")
    for index, piece in enumerate(pieces[1:], start=1):
        name, sep, secret = piece.partition("=")
        if sep and secret and _credential_name(name):
            pieces[index] = f"{name}=<redacted:{fingerprint(secret)}>"
    return ";".join(pieces)


def redact_url(raw: str) -> str:
    """Return the URL with credential-bearing query parameters fingerprinted.

    The parameter is kept and its *value* replaced, because "which parameters
    were sent" is provenance and the value is the secret. Dropping the
    parameter entirely would quietly change what the URL claims to have been.
    """
    try:
        parts = urlsplit(raw)
    except ValueError:
        return "<unparseable url>"
    # No early return for a URL without a query. An earlier version had one,
    # and it meant the path and userinfo redaction below never ran for exactly
    # the URLs that carry a path-style key -- which is the shape that has no
    # query by construction. The test for it is what found that.
    cleaned = []
    for name, value in parse_qsl(parts.query, keep_blank_values=True):
        if value and _credential_name(name):
            cleaned.append((name, f"<redacted:{fingerprint(value)}>"))
        else:
            cleaned.append((name, _redact_after_semicolons(value)))
    rebuilt = urlunsplit(
        (
            parts.scheme,
            _redact_netloc(parts.netloc),
            _redact_path(parts.path),
            urlencode(cleaned),
            _redact_fragment(parts.fragment),
        )
    )
    return rebuilt


def redact_identities(text: str) -> str:
    """Collapse who and where, keeping what.

    Paths keep everything but the home segment, because the file name is what
    makes the line worth reading and the user name is what identifies a person
    — the same trade the operator diagnostic used to make for this account's
    own home, applied to the shape rather than to one literal string.

    Run this *after* `redact_text`: the fingerprints it leaves behind contain
    no `@` and no home-shaped prefix, so the two do not interfere.
    """
    out = _HOME_SHAPED.sub("~", str(text))
    return _USER_AT_HOST.sub(lambda m: f"<redacted:{fingerprint(m.group(0))}>", out)


def enabled() -> bool:
    return os.environ.get(_ENABLED_ENV, "").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )


def log_event(event: str, /, **fields: Any) -> dict:
    """Emit one structured line and return what was emitted.

    Returns the record even when logging is disabled so a caller can assert on
    the redaction without turning logging on for the whole test suite.
    """
    record = {
        "ts": round(time.time(), 3),
        "event": str(event),
        "correlation_id": correlation_id(),
    }
    record.update({k: redact(v, _key=k) for k, v in fields.items()})
    if enabled():
        try:
            sys.stderr.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")
        except Exception:  # noqa: BLE001 - logging must never break a request
            pass
    _write_event_file(record)
    return record


# --------------------------------------------------------------------------
# The always-on event file (G-4)
# --------------------------------------------------------------------------
#
# An hour of a running daemon left nine lines on stdout and an empty
# `<data_dir>/logs/`: a first model call that stalled for four minutes left
# nothing to look at afterwards. `log_event` above is opt-in and goes to
# stderr; this sink is on by default, independent of that switch, and keeps a
# size-capped JSON-lines file under the data directory that `openai4s logs`
# reads and `openai4s diagnostics` bundles.
#
# It records only the operational event families below -- the daemon's own
# start and stop, each model-call attempt (start, end, duration, retry and the
# reason), tool errors, approval waits, kernel spawn and exit -- and the
# unhandled-exception line a support id points at. Their emitters pass ids,
# sizes, durations and reason codes only: never a prompt, a message, a key, a
# token or file contents. Every value has already been through `redact`, and
# strings additionally lose home-directory and user@host identities.
# `OPENAI4S_LOG_FILE=0` turns it off. Existing opt-in events (`http_request`,
# judgment, compute audit) stay on the stderr path only.

#: ``0`` / ``false`` / ``no`` / ``off`` turns the event file off.
LOG_FILE_ENV = "OPENAI4S_LOG_FILE"
#: The file under ``<data_dir>/logs/``; rotated to ``events.log.1`` ... ``.3``.
EVENT_LOG_NAME = "events.log"
_EVENT_LOG_MAX_BYTES = 5 * 1024 * 1024
_EVENT_LOG_KEEP = 3
_EVENT_LINE_MAX = 4096
_EVENT_TEXT_MAX = 300
#: Event-name prefixes (and exact names) the file records.
FILE_EVENT_PREFIXES = ("daemon.", "llm.", "tool.", "approval.", "kernel.")
FILE_EVENTS = frozenset({"unhandled_exception"})

_sink_lock = threading.Lock()
_sink: dict[str, Any] = {"path": None, "handler": None}


def file_sink_enabled(environ: Any = None) -> bool:
    """False only when `OPENAI4S_LOG_FILE` explicitly turns the file off."""
    env = os.environ if environ is None else environ
    value = str(env.get(LOG_FILE_ENV, "") or "").strip().lower()
    return value not in ("0", "false", "no", "off")


def records_to_file(event: str) -> bool:
    return event in FILE_EVENTS or event.startswith(FILE_EVENT_PREFIXES)


def event_log_path() -> Any:
    """``<data_dir>/logs/events.log``, or ``None`` with no data directory yet.

    Never creates the data directory: logging into one is not a reason for it
    to exist (a mistyped OPENAI4S_DATA_DIR must stay uncreated).
    """
    try:
        from openai4s.config import get_config

        cfg = get_config(initialize_dirs=False)
        if not cfg.data_dir.is_dir():
            return None
        return cfg.logs_dir / EVENT_LOG_NAME
    except Exception:  # noqa: BLE001 - no usable data directory, no log
        return None


class _OwnerOnlyRotatingHandler(logging.handlers.RotatingFileHandler):
    """`RotatingFileHandler` whose every generation is created 0600, no follow."""

    def _open(self):  # type: ignore[override]
        flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT
        flags |= getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(self.baseFilename, flags, 0o600)
        return os.fdopen(fd, "a", encoding="utf-8")

    def handleError(self, record):  # noqa: N802 - logging's own name
        pass  # a failure to log must never become the failure


def _event_handler(path: Any) -> Any:
    """The rotating handler for ``path``, created on first use."""
    if _sink["path"] == path and _sink["handler"] is not None:
        return _sink["handler"]
    if _sink["handler"] is not None:
        try:
            _sink["handler"].close()
        except Exception:  # noqa: BLE001
            pass
        _sink["handler"] = None
    path.parent.mkdir(parents=True, exist_ok=True)
    handler = _OwnerOnlyRotatingHandler(
        str(path),
        maxBytes=_EVENT_LOG_MAX_BYTES,
        backupCount=_EVENT_LOG_KEEP,
        encoding="utf-8",
        delay=True,
    )
    handler.setFormatter(logging.Formatter("%(message)s"))
    _sink.update(path=path, handler=handler)
    return handler


def _file_value(value: Any) -> Any:
    if isinstance(value, str):
        return redact_identities(redact_text(value))[:_EVENT_TEXT_MAX]
    return value


def _write_event_file(record: dict) -> None:
    """Append ``record`` to the event file when its event is one it keeps."""
    try:
        if not records_to_file(str(record.get("event", ""))):
            return
        if not file_sink_enabled():
            return
        path = event_log_path()
        if path is None:
            return
        line_record = {key: _file_value(value) for key, value in record.items()}
        line_record["pid"] = os.getpid()
        line = json.dumps(line_record, ensure_ascii=False, default=str)
        if len(line) > _EVENT_LINE_MAX:
            line = json.dumps(
                {
                    "ts": record.get("ts"),
                    "event": record.get("event"),
                    "pid": os.getpid(),
                    "truncated": True,
                }
            )
        with _sink_lock:
            handler = _event_handler(path)
            handler.handle(
                logging.makeLogRecord(
                    {"msg": line, "levelno": logging.INFO, "levelname": "INFO"}
                )
            )
            handler.flush()
    except Exception:  # noqa: BLE001 - logging must never break a request
        return


def _elapsed_ms(started: float | None) -> int | None:
    if started is None:
        return None
    return int(round((time.monotonic() - started) * 1000))


def failure_reason(error: BaseException | None) -> str | None:
    """A closed reason code for a failed model call: never the error's text."""
    if error is None:
        return None
    name = type(error).__name__
    status = getattr(error, "status", None)
    if "Deadline" in name or "Timeout" in name or isinstance(error, TimeoutError):
        return "timeout"
    if getattr(error, "endpoint_unreachable", False):
        return "unreachable"
    if "Cancel" in name:
        return "cancelled"
    if isinstance(status, int):
        if status == 429:
            return "rate_limited"
        if status in (401, 403):
            return "auth"
        if status >= 500:
            return "server_error"
        if status >= 400:
            return "client_error"
    if "TooLarge" in name:
        return "too_large"
    return "transport"


def llm_event(
    event: str,
    *,
    provider: Any,
    operation: Any,
    attempt: int,
    started: float | None = None,
    error: BaseException | None = None,
    **extra: Any,
) -> dict:
    """One model-call event: `llm.call.start|end|error|retry|stopped`.

    Ids, durations, status codes and reason codes only. The error's message
    (which can quote a provider's response body) is never recorded.
    """
    fields: dict[str, Any] = {
        "provider": provider if isinstance(provider, str) else None,
        "operation": operation if isinstance(operation, str) else None,
        "attempt": attempt,
    }
    duration = _elapsed_ms(started)
    if duration is not None:
        fields["duration_ms"] = duration
    if error is not None:
        fields["reason"] = failure_reason(error)
        fields["error"] = type(error).__name__
        status = getattr(error, "status", None)
        if isinstance(status, int):
            fields["status"] = status
        code = getattr(error, "error_code", None)
        if isinstance(code, str) and code:
            fields["error_code"] = code[:64]
        retryable = getattr(error, "retryable", None)
        if isinstance(retryable, bool):
            fields["retryable"] = retryable
        stop = getattr(error, "retry_stop", None)
        if isinstance(stop, str):
            fields["retry_stop"] = stop
    fields.update(extra)
    try:
        return log_event(event, **fields)
    except Exception:  # noqa: BLE001 - logging must never break a model call
        return {}


def tool_error_event(call: Any, text: Any, started: float | None = None) -> dict:
    """`tool.error` for a native tool call that did not succeed.

    The observation text is the model's input and can quote file contents or
    command output, so only its shape is read: which kind of refusal or
    failure it was. The text itself is never recorded.
    """
    try:
        name = dict.get(call, "name") if isinstance(call, dict) else None
    except Exception:  # noqa: BLE001 - a hostile mapping is still a tool error
        name = None
    tool = name[:64] if isinstance(name, str) else "unknown"
    try:
        head = str(text or "")[:200]
    except Exception:  # noqa: BLE001
        head = ""
    if head.startswith("[Tool error] unknown tool"):
        reason = "unknown_tool"
    elif head.startswith("[Tool error] tool call must be"):
        reason = "malformed_call"
    elif "must be a JSON object" in head:
        reason = "invalid_arguments"
    elif head.startswith("[Tool error]"):
        reason = "error"
    elif head.startswith("[Tool:"):
        reason = "refused"
    else:
        reason = "declared_failure"
    fields: dict[str, Any] = {"tool": tool, "reason": reason}
    duration = _elapsed_ms(started)
    if duration is not None:
        fields["duration_ms"] = duration
    try:
        return log_event("tool.error", **fields)
    except Exception:  # noqa: BLE001
        return {}


def kernel_event(event: str, kernel: Any, **extra: Any) -> dict:
    """`kernel.spawn` / `kernel.exit` for a kernel worker (G-4).

    Reads only identity off the kernel: the worker's pid, its generation, what
    kind of worker it is and whether it is remote. Never its environment,
    command line or output.
    """
    try:
        transport = getattr(kernel, "_transport", None)
        process = getattr(transport, "process", None)
        pid = getattr(process, "pid", None)
        argv = getattr(kernel, "argv", None)
        if extra.pop("is_python_worker", argv is None):
            worker = "python"
        elif any("Rscript" in str(part) for part in argv or ()):
            worker = "r"
        else:
            worker = "other"
        fields: dict[str, Any] = {
            "worker": worker,
            "worker_pid": pid if isinstance(pid, int) else None,
            "generation": getattr(kernel, "generation", None),
            "remote": getattr(kernel, "transport_factory", None) is not None,
        }
        code = extra.pop("returncode", None)
        if isinstance(code, int):
            fields["returncode"] = code
        fields.update(extra)
        return log_event(event, **fields)
    except Exception:  # noqa: BLE001 - logging must never break a kernel
        return {}


def close_event_file() -> None:
    """Close the event file's handle (tests, and a data dir that moved)."""
    with _sink_lock:
        handler = _sink.get("handler")
        _sink.update(path=None, handler=None)
    if handler is not None:
        try:
            handler.close()
        except Exception:  # noqa: BLE001
            pass


#: The file a support id shown to a user can be looked up in.
SUPPORT_LOG_NAME = "support.log"
_SUPPORT_MAX_BYTES = 1024 * 1024
_SUPPORT_KEEP = 2
_SUPPORT_LINE_MAX = 4096
_SUPPORT_TEXT_MAX = 500
_SUPPORT_ID = re.compile(r"[A-Za-z0-9._:-]{1,96}")
_support_lock = threading.Lock()


def support_log_path() -> Any:
    """``<data_dir>/logs/support.log``, or ``None`` when there is no data dir."""
    try:
        from openai4s.config import get_config

        return get_config().logs_dir / SUPPORT_LOG_NAME
    except Exception:  # noqa: BLE001 - no usable data directory, no log
        return None


def record_support_event(
    request_id: Any, /, *, evidence: Any = None, **fields: Any
) -> dict | None:
    """Append the one line a quoted support id can be looked up by.

    A failure shown to a user carries an id and a deliberately generic
    sentence. That trade is only fair if the id leads somewhere, and
    `log_event` is off unless `OPENAI4S_STRUCTURED_LOGS` is set -- so on a
    default install the id led nowhere at all. This sink is always on.

    It is not a second place for exception text. Callers pass typed facts and
    sentences this codebase wrote; every value still goes through the same
    field redaction as `log_event`, and free text through `redact_text` and
    `redact_identities`, bounded. Never a request body, a key or a token.

    ``evidence`` is the exception's typed record (type chain, stable codes,
    code locations -- `package_runtime.failure_evidence`), which holds no
    message text by construction. It is kept as given: the field redactor
    reads a dotted type name or a ``file.py:123`` location as an opaque token
    and would fingerprint exactly the part worth reading.

    Bounded by rotation (two generations of 1 MiB), owner-only, and it never
    raises: a failure to log must not become the failure.
    """
    if type(request_id) is not str or not _SUPPORT_ID.fullmatch(request_id):
        return None
    record: dict[str, Any] = {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "request_id": request_id,
    }
    for key, value in fields.items():
        if value is None or value == "":
            continue
        value = redact(value, _key=key)
        if isinstance(value, str):
            value = redact_identities(redact_text(value))[:_SUPPORT_TEXT_MAX]
        record[key] = value
    if isinstance(evidence, dict) and evidence:
        record["evidence"] = evidence
    try:
        line = json.dumps(record, ensure_ascii=False, default=str)
        if len(line) > _SUPPORT_LINE_MAX:
            # The typed evidence is the only part that can be large.
            record.pop("evidence", None)
            line = json.dumps(record, ensure_ascii=False, default=str)
        path = support_log_path()
        if path is None:
            return None
        from openai4s.diagnostics import rotate_log

        with _support_lock:
            path.parent.mkdir(parents=True, exist_ok=True)
            rotate_log(path, max_bytes=_SUPPORT_MAX_BYTES, keep=_SUPPORT_KEEP)
            flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT
            flags |= getattr(os, "O_NOFOLLOW", 0)
            fd = os.open(path, flags, 0o600)
            try:
                os.write(fd, (line[:_SUPPORT_LINE_MAX] + "\n").encode("utf-8"))
            finally:
                os.close(fd)
    except Exception:  # noqa: BLE001 - logging must never break a request
        return None
    return record


__all__ = [
    "EVENT_LOG_NAME",
    "FILE_EVENTS",
    "FILE_EVENT_PREFIXES",
    "LOG_FILE_ENV",
    "SUPPORT_LOG_NAME",
    "close_event_file",
    "correlation_id",
    "enabled",
    "event_log_path",
    "failure_reason",
    "file_sink_enabled",
    "fingerprint",
    "kernel_event",
    "llm_event",
    "log_event",
    "records_to_file",
    "tool_error_event",
    "new_correlation_id",
    "CREDENTIAL_PARAMS",
    "redact",
    "redact_identities",
    "redact_text",
    "redact_url",
    "record_support_event",
    "reset_correlation_id",
    "set_correlation_id",
    "support_log_path",
]
