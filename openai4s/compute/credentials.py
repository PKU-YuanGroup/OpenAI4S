"""A BYOC provider's credentials, saved from Settings -> Compute (G-82).

A provider declares the secrets it needs in ``provider.json`` ``secret_env``
(``NVIDIA_API_KEY``, ``NGC_API_KEY`` …). They used to come only from the
daemon's environment, so connecting NVIDIA NIM meant restarting the daemon
with a variable set. A declared secret can now be saved through the
credentials broker (``Store.set_secret_setting``, scope ``compute``: the
system keychain, or the operator's environment injection, never a plaintext
row unless the operator chose ``OPENAI4S_SECRET_STORE=plaintext``).

* The daemon's environment still wins over a saved value, so an operator's
  deployment keeps meaning what it meant.
* Values only ever travel to the provider helper, over the stdin channel the
  manager already uses (``ComputeManager._provider_creds``). Nothing here
  returns a value: the routes report ``configured`` and ``source`` only.
* Only names a provider declares can be saved, so the route cannot be used
  to plant an arbitrary setting.

``connectivity_test`` asks the provider's API one authenticated read, through
the egress check, and reports the HTTP status. Tests inject the opener; the
offline suite never reaches the network.
"""

from __future__ import annotations

import os
import re
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable, Mapping

SCOPE = "compute"
MAX_SECRET_CHARS = 4096
_NAME = re.compile(r"^[A-Z][A-Z0-9_]{0,63}$")

#: provider id -> (URL of one authenticated read, the secret it sends).
CONNECTIVITY_TESTS: dict[str, tuple[str, str]] = {
    "nvidia": ("https://integrate.api.nvidia.com/v1/models", "NVIDIA_API_KEY"),
}
TEST_TIMEOUT_S = 10


class CredentialError(ValueError):
    def __init__(self, message: str, code: str, status: int = 400):
        super().__init__(message)
        self.code = code
        self.status = status


def setting_key(name: str) -> str:
    """The settings row (holding only a broker reference) for ``name``."""

    return "compute_secret_" + name.lower()


def declared_secrets(skills_dir: str | os.PathLike[str], provider_id: str) -> list[str]:
    """The secret names a provider's ``provider.json`` declares, or ``[]``."""

    from openai4s.compute.manager import _discover_providers

    provider = _discover_providers(Path(skills_dir)).get(str(provider_id))
    if provider is None:
        return []
    names = provider["meta"].get("secret_env") or []
    return [str(name) for name in names if isinstance(name, str) and _NAME.match(name)]


def _stored(store: Any, name: str) -> str:
    if store is None:
        return ""
    try:
        return str(store.get_secret_setting(setting_key(name), scope=SCOPE) or "")
    except Exception:  # noqa: BLE001 - an unreadable store is "not saved"
        return ""


def resolve(
    store: Any, name: str, environ: Mapping[str, str] | None = None
) -> tuple[str, str | None]:
    """``(value, source)``: the daemon's environment first, then a saved value."""

    env = os.environ if environ is None else environ
    if env.get(name):
        return str(env[name]), "environment"
    saved = _stored(store, name)
    return (saved, "saved") if saved else ("", None)


def collect(
    store: Any,
    names: list[str] | tuple[str, ...],
    environ: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """The values to hand a provider helper, by declared name."""

    out: dict[str, str] = {}
    for name in names:
        value, _source = resolve(store, str(name), environ)
        if value:
            out[str(name)] = value
    return out


def describe(
    store: Any, names: list[str], environ: Mapping[str, str] | None = None
) -> list[dict[str, Any]]:
    """What the page may show: whether each secret is set, and from where."""

    rows = []
    for name in names:
        value, source = resolve(store, name, environ)
        rows.append({"name": name, "configured": bool(value), "source": source})
    return rows


def save(store: Any, names: list[str], name: Any, value: Any) -> None:
    """Save (or, with an empty value, clear) one declared secret."""

    if not isinstance(name, str) or name not in names:
        raise CredentialError(
            "name must be one of the secrets this provider declares", "unknown_secret"
        )
    if not isinstance(value, str) or len(value) > MAX_SECRET_CHARS:
        raise CredentialError(
            f"value must be a string of at most {MAX_SECRET_CHARS} characters",
            "invalid_secret",
        )
    value = value.strip()
    if any(ch in value for ch in "\r\n\x00"):
        raise CredentialError("value must be a single line", "invalid_secret")
    try:
        store.set_secret_setting(setting_key(name), value, scope=SCOPE)
    except CredentialError:
        raise
    except Exception as exc:  # noqa: BLE001 - say why, never echo the value
        raise CredentialError(
            f"the credential store refused it: {type(exc).__name__}",
            "secret_store_unavailable",
            503,
        ) from exc


Opener = Callable[..., Any]


def connectivity_test(
    provider_id: str,
    store: Any,
    *,
    environ: Mapping[str, str] | None = None,
    opener: Opener | None = None,
) -> dict[str, Any]:
    """One authenticated read against the provider's API; never the value."""

    spec = CONNECTIVITY_TESTS.get(str(provider_id))
    if spec is None:
        return {
            "ok": False,
            "code": "no_test",
            "detail": "this provider has no connection test",
        }
    url, name = spec
    value, source = resolve(store, name, environ)
    if not value:
        return {"ok": False, "code": "not_configured", "secret": name}
    from openai4s import egress

    try:
        egress.check_url(url)
    except Exception as exc:  # noqa: BLE001 - EgressBlocked and friends
        return {"ok": False, "code": "egress_blocked", "detail": str(exc)}
    request = urllib.request.Request(
        url,
        headers={"Authorization": "Bearer " + value, "Accept": "application/json"},
        method="GET",
    )
    open_url = opener or urllib.request.urlopen
    try:
        with open_url(request, timeout=TEST_TIMEOUT_S) as response:
            status = int(getattr(response, "status", 200) or 200)
    except urllib.error.HTTPError as exc:
        status = int(exc.code)
    except (OSError, ValueError) as exc:
        reason = getattr(exc, "reason", None) or exc
        return {
            "ok": False,
            "code": "unreachable",
            "detail": str(reason).replace(value, "***")[:300],
            "source": source,
        }
    if status in (401, 403):
        return {"ok": False, "code": "key_refused", "status": status, "source": source}
    return {
        "ok": 200 <= status < 300,
        "code": "ok" if 200 <= status < 300 else "http_error",
        "status": status,
        "source": source,
    }


__all__ = [
    "CONNECTIVITY_TESTS",
    "CredentialError",
    "SCOPE",
    "collect",
    "connectivity_test",
    "declared_secrets",
    "describe",
    "resolve",
    "save",
    "setting_key",
]
