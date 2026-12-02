"""Network preferences set on Settings -> Network: proxy and package mirrors.

G-26: behind a firewall or on a slow international link the first wall is
building an environment. Only ``HTTP(S)_PROXY`` and ``PIP_*`` / ``UV_*``
variables passed through to installs, and there was no conda mirror at all.
The page now stores three values:

* ``network_proxy_url`` -- an HTTP(S) proxy for package installs and
  environment builds;
* ``network_conda_channel_alias`` -- conda's ``channel_alias`` (a mirror of
  ``conda.anaconda.org``);
* ``network_pypi_index_url`` -- the PyPI index pip and uv install from.

Each is an ``http``/``https`` URL with a host. A URL carrying a user name or
password is refused: settings are stored in plain text, so a credential
belongs in the secret store or the server's own environment. An empty value
clears the setting.

:func:`install_env_overrides` turns them into the variables pip, uv and
conda read. A variable already set in the server's environment wins (the
operator's choice, as ``OPENAI4S_EGRESS`` wins over the egress switch), and
the page says which ones do. The values are read through the Store
:func:`openai4s.egress.attach_settings_store` attached.
"""

from __future__ import annotations

import contextlib
import contextvars
import os
import re
import urllib.parse
from collections.abc import Callable, Iterator, Mapping
from typing import Any

PROXY_URL = "network_proxy_url"
CONDA_CHANNEL_ALIAS = "network_conda_channel_alias"
PYPI_INDEX_URL = "network_pypi_index_url"

#: Setting key per field name the route and the page use.
URL_FIELDS: dict[str, str] = {
    "proxy_url": PROXY_URL,
    "conda_channel_alias": CONDA_CHANNEL_ALIAS,
    "pypi_index_url": PYPI_INDEX_URL,
}

#: The variables each setting becomes for an install, in the order checked.
_ENV_NAMES: dict[str, tuple[str, ...]] = {
    PROXY_URL: ("HTTPS_PROXY", "HTTP_PROXY", "https_proxy", "http_proxy"),
    PYPI_INDEX_URL: ("PIP_INDEX_URL", "UV_INDEX_URL", "UV_DEFAULT_INDEX"),
    CONDA_CHANNEL_ALIAS: ("CONDA_CHANNEL_ALIAS",),
}

_MAX_URL = 2048

CREDENTIALS_REFUSAL = (
    "a URL with a user name or password is not saved here, because settings "
    "are stored in plain text; keep the credential in the secret store "
    "(OPENAI4S_SECRET_STORE, see docs/security.md 'Credentials at rest') or in "
    "the server's own environment (HTTPS_PROXY / PIP_INDEX_URL)"
)


class NetworkPrefError(ValueError):
    """A value the Network page may not save; ``code`` is the route's code."""

    def __init__(self, field: str, message: str, code: str) -> None:
        super().__init__(f"{field}: {message}")
        self.field = field
        self.code = code


def validate_url(field: str, value: Any) -> str:
    """The value to store for ``field`` (``""`` clears), or raise.

    ``http``/``https`` only, a host required, no user name or password, no
    whitespace or control character, at most 2048 characters.
    """

    if value is None:
        return ""
    if not isinstance(value, str):
        raise NetworkPrefError(field, "must be a string", "invalid_network_url")
    text = value.strip()
    if not text:
        return ""
    if len(text) > _MAX_URL or any(ch.isspace() or ord(ch) < 32 for ch in text):
        raise NetworkPrefError(
            field, "must be one URL without spaces", "invalid_network_url"
        )
    try:
        parts = urllib.parse.urlsplit(text)
        host = parts.hostname
        parts.port  # noqa: B018 - raises ValueError on a bad port
    except ValueError as exc:
        raise NetworkPrefError(
            field, f"is not a URL ({exc})", "invalid_network_url"
        ) from exc
    if parts.scheme.lower() not in ("http", "https") or not host:
        raise NetworkPrefError(
            field,
            "must be an http:// or https:// URL with a host",
            "invalid_network_url",
        )
    if parts.username is not None or parts.password is not None or "@" in parts.netloc:
        raise NetworkPrefError(field, CREDENTIALS_REFUSAL, "credentials_in_url")
    return text


def _store(store: Any = None) -> Any:
    if store is not None:
        return store
    from openai4s import egress

    return egress.settings_store()


def read(store: Any = None) -> dict[str, str]:
    """The stored values by field name (``""`` when unset or unreadable)."""

    st = _store(store)
    values: dict[str, str] = {}
    for field, key in URL_FIELDS.items():
        raw: Any = None
        if st is not None:
            try:
                raw = st.get_setting(key, None)
            except Exception:  # noqa: BLE001 - an unreadable setting is no setting
                raw = None
        try:
            values[field] = validate_url(field, raw) if raw else ""
        except NetworkPrefError:
            # A value written behind the page's back that it would refuse is
            # not passed to an installer.
            values[field] = ""
    return values


def validate(body: Mapping[str, Any]) -> dict[str, str]:
    """Setting key -> value for every field ``body`` names; raises on the first bad one."""

    staged = {
        key: validate_url(field, body.get(field))
        for field, key in URL_FIELDS.items()
        if field in body
    }
    if "contact_email" in body:
        staged[CONTACT_EMAIL] = validate_email(body.get("contact_email"))
    return staged


def save(store: Any, staged: Mapping[str, str]) -> None:
    """Write what :func:`validate` returned (``""`` deletes the setting)."""

    for key, value in staged.items():
        if value:
            store.set_setting(key, value)
        else:
            store.delete_setting(key)


def update(store: Any, body: Mapping[str, Any]) -> None:
    """Validate every URL field ``body`` names, then save them all (or none)."""

    save(store, validate(body))


def env_overrides_in_effect(environ: Mapping[str, str] | None = None) -> dict[str, str]:
    """Per field, the server variable that wins over the stored value, if any."""

    env = os.environ if environ is None else environ
    out: dict[str, str] = {}
    for field, key in URL_FIELDS.items():
        for name in _ENV_NAMES[key]:
            if env.get(name):
                out[field] = name
                break
    return out


def install_env_overrides(
    store: Any = None, environ: Mapping[str, str] | None = None
) -> dict[str, str]:
    """The variables a package install or an environment build should get.

    Only for a setting that is saved, and only when the server's environment
    does not already set that kind of variable.
    """

    env = os.environ if environ is None else environ
    values = read(store)
    out: dict[str, str] = {}
    for field, key in URL_FIELDS.items():
        value = values.get(field) or ""
        names = _ENV_NAMES[key]
        if not value or any(env.get(name) for name in names):
            continue
        for name in names:
            out[name] = value
    return out


def state(store: Any = None) -> dict[str, Any]:
    """What the Network page shows about these values."""

    return {**read(store), "env_overrides": env_overrides_in_effect()}


# --------------------------------------------------------------------------- #
#  G-96: a contact email for the scholarly APIs that ask for one
# --------------------------------------------------------------------------- #
CONTACT_EMAIL = "network_contact_email"
#: The ``tool`` name NCBI E-utilities asks to be sent beside ``email``.
CONTACT_TOOL = "openai4s"

_EMAIL_RE = re.compile(
    r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]{1,64}@"
    r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
    r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)+$"
)

#: The only destinations the contact email is ever sent to: exact host, a path
#: prefix, and the query parameters that carry it. HTTPS on the default port
#: only; a look-alike or child host, another path or plain HTTP gets nothing.
CONTACT_RECIPIENTS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    # NCBI E-utilities: `email` and `tool` identify the caller to NCBI.
    ("eutils.ncbi.nlm.nih.gov", "/entrez/eutils/", ("email", "tool")),
    # Crossref and OpenAlex: `mailto` admits the request to the polite pool.
    ("api.crossref.org", "/", ("mailto",)),
    ("api.openalex.org", "/", ("mailto",)),
    # Europe PMC REST: an optional `email` it may use about problems.
    ("www.ebi.ac.uk", "/europepmc/webservices/rest/", ("email",)),
)

_CONTACT_PLACEHOLDER = "<contact email>"


def validate_email(value: Any) -> str:
    """The contact email to store (``""`` clears), or raise."""

    if value is None:
        return ""
    if not isinstance(value, str):
        raise NetworkPrefError(
            "contact_email", "must be a string", "invalid_contact_email"
        )
    text = value.strip()
    if not text:
        return ""
    if len(text) > 254 or not _EMAIL_RE.match(text):
        raise NetworkPrefError(
            "contact_email",
            "must be one email address, such as name@example.org",
            "invalid_contact_email",
        )
    return text


def contact_state(store: Any = None) -> dict[str, Any]:
    """What the Network page shows: the address and exactly where it goes."""

    return {
        "email": contact_email(store),
        "recipients": [host for host, _path, _names in CONTACT_RECIPIENTS],
    }


def contact_email(store: Any = None) -> str:
    """The stored contact email, or ``""`` when none is set or it is unusable."""

    st = _store(store)
    if st is None:
        return ""
    try:
        raw = st.get_setting(CONTACT_EMAIL, None)
    except Exception:  # noqa: BLE001 - an unreadable setting is no setting
        return ""
    try:
        return validate_email(raw)
    except NetworkPrefError:
        return ""


def _recipient(url: str) -> tuple[str, ...]:
    """The parameter names ``url`` takes the contact email in, or ``()``."""

    try:
        parts = urllib.parse.urlsplit(url)
        port = parts.port
        host = (parts.hostname or "").lower()
    except ValueError:
        return ()
    if parts.scheme.lower() != "https" or port not in (None, 443):
        return ()
    if parts.username is not None or parts.password is not None:
        return ()
    for recipient_host, path_prefix, names in CONTACT_RECIPIENTS:
        if host == recipient_host and parts.path.startswith(path_prefix):
            return names
    return ()


def _contact_pairs(names: tuple[str, ...], email: str) -> list[tuple[str, str]]:
    return [(name, CONTACT_TOOL if name == "tool" else email) for name in names]


def with_contact(url: str, email: str | None = None) -> str:
    """``url`` with the contact email added, for a recipient that asks for it.

    Unchanged for every other URL, when no email is set, and for a parameter
    the URL already names (the caller's own value stands).
    """

    if email is None:
        email = contact_email()
    if not email:
        return url
    names = _recipient(url)
    if not names:
        return url
    parts = urllib.parse.urlsplit(url)
    present = {name for name, _ in urllib.parse.parse_qsl(parts.query, True)}
    extra = [pair for pair in _contact_pairs(names, email) if pair[0] not in present]
    if not extra:
        return url
    query = parts.query + ("&" if parts.query else "") + urllib.parse.urlencode(extra)
    return urllib.parse.urlunsplit(parts._replace(query=query))


def strip_contact(url: str, email: str | None) -> str:
    """Remove what :func:`with_contact` added, so it never reaches a transcript."""

    if not email or not url or email not in urllib.parse.unquote_plus(url):
        return url
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError:
        return url
    added = set(_contact_pairs(("email", "mailto", "tool"), email))
    kept = [
        pair for pair in urllib.parse.parse_qsl(parts.query, True) if pair not in added
    ]
    return urllib.parse.urlunsplit(parts._replace(query=urllib.parse.urlencode(kept)))


def scrub_text(text: str, email: str | None) -> str:
    """Replace the contact email (raw or URL-encoded) in ``text``."""

    if not email or not text:
        return text
    for form in {email, urllib.parse.quote(email), urllib.parse.quote_plus(email)}:
        text = text.replace(form, _CONTACT_PLACEHOLDER)
    return text


def scrub_exception(exc: BaseException, email: str | None) -> None:
    """Rewrite an exception's string arguments so its message omits the email.

    A failed request's message can quote the URL it was sent to (``requests``
    names it), and that message becomes the agent's observation -- which goes
    to the model provider. The exception keeps its type.
    """

    if not email:
        return
    try:
        if email not in str(exc) and urllib.parse.quote(email) not in str(exc):
            return
    except Exception:  # noqa: BLE001 - an unprintable exception has nothing to scrub
        return
    try:
        exc.args = tuple(
            scrub_text(arg if isinstance(arg, str) else str(arg), email)
            for arg in exc.args
        )
    except Exception:  # noqa: BLE001 - best effort; the type is what callers read
        pass


# --------------------------------------------------------------------------- #
#  H-60: asked once per session when a request would carry it and none is set
# --------------------------------------------------------------------------- #
#: Bound by the Host around one call (``host_dispatch``). Called when a
#: request to a :data:`CONTACT_RECIPIENTS` service is about to go out and no
#: address is saved; returns the address the user gave just now, or ``""``.
_CONTACT_PROMPT: contextvars.ContextVar[Callable[[], str] | None] = (
    contextvars.ContextVar("openai4s_contact_prompt", default=None)
)


@contextlib.contextmanager
def contact_prompt_bound(prompt: Callable[[], str] | None) -> Iterator[None]:
    """Let requests made inside this block ask ``prompt`` for the address."""

    token = _CONTACT_PROMPT.set(prompt)
    try:
        yield
    finally:
        _CONTACT_PROMPT.reset(token)


def asks_for_contact(url: str) -> bool:
    """Whether ``url`` goes to a service that takes the contact email."""

    return bool(_recipient(url))


def prompt_for_contact() -> str:
    """The address the bound prompt gives now, or ``""``.

    ``""`` when nothing is bound (the CLI, a thread outside the call's
    context), when the user skipped, and when the answer is not exactly one
    address: nothing is guessed from it.
    """

    prompt = _CONTACT_PROMPT.get()
    if prompt is None:
        return ""
    try:
        return validate_email(prompt())
    except Exception:  # noqa: BLE001 - a failed ask sends the request without one
        return ""


__all__ = [
    "CONDA_CHANNEL_ALIAS",
    "CONTACT_EMAIL",
    "CONTACT_RECIPIENTS",
    "CREDENTIALS_REFUSAL",
    "NetworkPrefError",
    "PROXY_URL",
    "PYPI_INDEX_URL",
    "URL_FIELDS",
    "asks_for_contact",
    "contact_email",
    "contact_prompt_bound",
    "contact_state",
    "env_overrides_in_effect",
    "install_env_overrides",
    "prompt_for_contact",
    "read",
    "scrub_exception",
    "scrub_text",
    "state",
    "strip_contact",
    "update",
    "validate_email",
    "validate_url",
    "with_contact",
]
