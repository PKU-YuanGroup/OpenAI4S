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

``connectivity_test`` asks the provider's API one request the service really
authenticates, through the egress check, and reports the HTTP status. It used
to read the model list, which NVIDIA serves to anyone: a made-up key answered
200 and the button said "Connected". The list is now read without the key,
only to learn a model to ask, and the key is judged on a one-token chat
request. Tests inject the opener; the offline suite never reaches the network.

Neither request follows a redirect (R7-LEAD-7). ``urlopen`` did, and took the
``Authorization`` header along to whichever host the answer named: one the
egress check was never asked about and the key was not saved for.
"""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable, Mapping

SCOPE = "compute"
MAX_SECRET_CHARS = 4096
_NAME = re.compile(r"^[A-Z][A-Z0-9_]{0,63}$")

#: provider id -> (base URL of its OpenAI-compatible API, the secret it sends).
CONNECTIVITY_TESTS: dict[str, tuple[str, str]] = {
    "nvidia": ("https://integrate.api.nvidia.com/v1", "NVIDIA_API_KEY"),
}
TEST_TIMEOUT_S = 10
#: How many listed models the test asks before it gives up. A listed model can
#: be retired (404/410) or take no chat request (400/422); the next one is tried.
TEST_MODEL_TRIES = 4
#: Listed ids that are not chat models: asked last, so the first request is
#: usually the one that answers.
_NOT_CHAT = re.compile(
    r"embed|clip|guard|safety|detector|rerank|retriev|translate|pii|calibration"
    r"|video|riva|ocr|parse|tts|asr|audio",
    re.IGNORECASE,
)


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


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect names a host the key was not saved for: it is the answer."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
        return None


def _test_opener() -> urllib.request.OpenerDirector:
    """What the connection test is sent with: the host it names, no further."""

    from openai4s import tls_trust

    return urllib.request.build_opener(_NoRedirect, tls_trust.https_handler())


def _candidates(body: bytes) -> list[str]:
    """Model ids from an OpenAI-style list, likely chat models first."""

    try:
        rows = json.loads(body.decode("utf-8", "replace")).get("data")
    except (ValueError, AttributeError):
        return []
    ids = [
        row["id"]
        for row in rows or []
        if isinstance(row, dict) and isinstance(row.get("id"), str) and row["id"]
    ]
    return sorted(ids, key=lambda model: bool(_NOT_CHAT.search(model)))


def connectivity_test(
    provider_id: str,
    store: Any,
    *,
    environ: Mapping[str, str] | None = None,
    opener: Opener | None = None,
) -> dict[str, Any]:
    """Ask the provider's API whether it accepts the key; never the value.

    Two steps. The model list is public, so it is read without the key and
    says only that the service is reachable and which models exist. The key
    is then sent on a one-token chat request, which the service refuses with
    401/403 when it does not know the key. A valid key spends one token.
    """

    spec = CONNECTIVITY_TESTS.get(str(provider_id))
    if spec is None:
        return {
            "ok": False,
            "code": "no_test",
            "detail": "this provider has no connection test",
        }
    base, name = spec
    value, source = resolve(store, name, environ)
    if not value:
        return {"ok": False, "code": "not_configured", "secret": name}
    from openai4s import egress

    try:
        egress.check_url(base + "/models")
    except Exception as exc:  # noqa: BLE001 - EgressBlocked and friends
        return {"ok": False, "code": "egress_blocked", "detail": str(exc)}
    open_url = opener or _test_opener().open

    def ask(request: urllib.request.Request) -> tuple[int, bytes]:
        try:
            with open_url(request, timeout=TEST_TIMEOUT_S) as response:
                status = int(getattr(response, "status", 200) or 200)
                read = getattr(response, "read", None)
                return status, (read() if callable(read) else b"")
        except urllib.error.HTTPError as exc:
            return int(exc.code), b""

    def unreachable(exc: BaseException) -> dict[str, Any]:
        reason = getattr(exc, "reason", None) or exc
        return {
            "ok": False,
            "code": "unreachable",
            "detail": str(reason).replace(value, "***")[:300],
            "source": source,
        }

    try:
        status, body = ask(
            urllib.request.Request(
                base + "/models", headers={"Accept": "application/json"}, method="GET"
            )
        )
    except (OSError, ValueError) as exc:
        return unreachable(exc)
    models = _candidates(body) if 200 <= status < 300 else []
    if not models:
        # Reachable, but nothing to ask: the key was never judged.
        return {"ok": False, "code": "http_error", "status": status, "source": source}
    for model in models[:TEST_MODEL_TRIES]:
        payload = json.dumps(
            {
                "model": model,
                "messages": [{"role": "user", "content": "ping"}],
                "max_tokens": 1,
            }
        ).encode("utf-8")
        request = urllib.request.Request(
            base + "/chat/completions",
            data=payload,
            headers={
                "Authorization": "Bearer " + value,
                "Accept": "application/json",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        try:
            status, _ = ask(request)
        except (OSError, ValueError) as exc:
            return unreachable(exc)
        if status in (401, 403):
            return {
                "ok": False,
                "code": "key_refused",
                "status": status,
                "source": source,
            }
        if 200 <= status < 300:
            return {"ok": True, "code": "ok", "status": status, "source": source}
        if status not in (400, 404, 410, 422):
            break
    return {"ok": False, "code": "http_error", "status": status, "source": source}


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
