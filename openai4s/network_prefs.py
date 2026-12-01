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

import os
import urllib.parse
from collections.abc import Mapping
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

    return {
        key: validate_url(field, body.get(field))
        for field, key in URL_FIELDS.items()
        if field in body
    }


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


__all__ = [
    "CONDA_CHANNEL_ALIAS",
    "CREDENTIALS_REFUSAL",
    "NetworkPrefError",
    "PROXY_URL",
    "PYPI_INDEX_URL",
    "URL_FIELDS",
    "env_overrides_in_effect",
    "install_env_overrides",
    "read",
    "state",
    "update",
    "validate_url",
]
