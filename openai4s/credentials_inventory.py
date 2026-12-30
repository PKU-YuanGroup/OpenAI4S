"""G-94: one list of the credentials this installation holds.

Secrets were spread over Settings -> Models, Network, Connectors, Compute,
Storage and Experimental, each saved through the SecretBroker by its own
page. This module lists them all in one place -- name, what it is for,
whether it is set and from where, and the page that manages it -- without
moving or copying any of them, and never with a value.

It also holds the credentials that had no page: a GitHub token and a
Semantic Scholar key (and, G-95, literature access), plus custom entries.
They are saved through the same broker (scope ``credentials``) and, like
every other saved secret, are never returned after saving.

How the saved-here keys are used: ``bound_headers`` maps each one to the
single API host that accepts it as a request header. The daemon adds the
header to a ``web_fetch`` request only while that request is addressed to
exactly that host (redirect hops to any other host go without it), so the
key never enters a kernel, a cell, the model's context or a log. A custom
entry is stored and listed only; nothing reads it yet.
"""

from __future__ import annotations

import json
import re
from typing import Any, Mapping

SCOPE = "credentials"
CUSTOM_LIST_SETTING = "credentials_custom"
MAX_SECRET_CHARS = 4096
_CUSTOM_NAME = re.compile(r"^[A-Z][A-Z0-9_]{1,63}$")
MAX_CUSTOM = 50

#: Credentials saved on the Credentials page itself. ``host`` and ``header``
#: say where the daemon may send it (`bound_headers`); ``template`` builds the
#: header value. A preset with no host is stored and listed only.
PRESETS: dict[str, dict[str, str]] = {
    "github_token": {
        "group": "code",
        "label": "GitHub token",
        "host": "api.github.com",
        "header": "Authorization",
        "template": "Bearer {}",
    },
    "semantic_scholar_api_key": {
        "group": "scholarly",
        "label": "Semantic Scholar API key",
        "host": "api.semanticscholar.org",
        "header": "x-api-key",
        "template": "{}",
    },
    # G-95: publisher text-mining keys, both sent as headers to the
    # publisher's own TDM API host. Springer Nature's key travels in the query
    # string, where a fetch result would echo it, so it is not offered.
    "elsevier_api_key": {
        "group": "literature",
        "label": "Elsevier API key (text and data mining)",
        "host": "api.elsevier.com",
        "header": "X-ELS-APIKey",
        "template": "{}",
    },
    "wiley_tdm_token": {
        "group": "literature",
        "label": "Wiley TDM client token",
        "host": "api.wiley.com",
        "header": "Wiley-TDM-Client-Token",
        "template": "{}",
    },
}

#: G-95: the library proxy prefix. Not a secret; a plain setting
#: (`literature_access`), listed and edited here beside the publisher keys.
PROXY_ID = "literature_proxy"


def setting_key(credential_id: str) -> str:
    return f"credential_{credential_id}"


def has_saved(store: Any, cid: str) -> bool:
    """Whether a page-owned credential has a value (never which)."""
    return bool(_value(store, setting_key(cid), SCOPE))


def custom_id(name: str) -> str:
    return f"custom_{name}"


def _custom_names(store: Any) -> list[str]:
    raw = store.get_setting(CUSTOM_LIST_SETTING)
    try:
        names = json.loads(raw) if raw else []
    except (TypeError, ValueError):
        names = []
    return [n for n in names if isinstance(n, str) and _CUSTOM_NAME.fullmatch(n)]


def _value(store: Any, key: str, scope: str | None = None) -> str:
    try:
        return str(store.get_secret_setting(key, scope=scope) or "").strip()
    except Exception:  # noqa: BLE001 - a locked keychain reads as "not set"
        return ""


def _source(store: Any, key: str, value: str) -> str:
    if not value:
        return "none"
    return "saved" if store.get_setting(key) else "environment"


def _row(
    *,
    cid: str,
    group: str,
    label: str,
    configured: bool,
    source: str,
    managed_on: str,
    detail: str = "",
) -> dict[str, Any]:
    return {
        "id": cid,
        "group": group,
        "label": label,
        "detail": detail,
        "configured": bool(configured),
        "source": source if configured else "none",
        # The Settings tab that saves, replaces and removes it.
        "managed_on": managed_on,
    }


def _settings_secret(store: Any, key: str, scope: str, **row: Any) -> dict[str, Any]:
    value = _value(store, key, scope)
    return _row(configured=bool(value), source=_source(store, key, value), **row)


def inventory(store: Any, *, skills_dir: Any = None) -> list[dict[str, Any]]:
    """Every credential this installation holds, by name. Never a value."""

    rows: list[dict[str, Any]] = []
    # Models: the live key and each saved profile's own key.
    rows.append(
        _settings_secret(
            store,
            "llm_api_key",
            "llm",
            cid="llm_api_key",
            group="models",
            label="Model API key (active configuration)",
            managed_on="models",
        )
    )
    try:
        from openai4s.server.model_profiles import resolve_profile_key

        for profile in store.list_model_profiles():
            key = ""
            try:
                key = resolve_profile_key(store, profile)
            except Exception:  # noqa: BLE001
                key = ""
            rows.append(
                _row(
                    cid=f"model_profile_{profile.get('id')}",
                    group="models",
                    label=str(profile.get("name") or profile.get("id") or ""),
                    detail=str(profile.get("provider") or ""),
                    configured=bool(key),
                    source="saved",
                    managed_on="models",
                )
            )
    except Exception:  # noqa: BLE001 - one unreadable table must not hide the rest
        pass
    # Web search and the Agent Plan key (Settings -> Network).
    for key, scope, label in (
        ("agent_plan_key", "agent_plan", "Agent Plan key (Doubao Search, DataPro)"),
        ("tavily_api_key", "search", "Tavily API key"),
        ("you_api_key", "search", "You.com API key"),
        ("specstream_api_key", "search", "SpecStream API key"),
        ("tinyfish_api_key", "search", "TinyFish API key"),
        ("searchapi_api_key", "search", "SearchApi API key"),
        ("ollama_web_api_key", "ollama_web", "Ollama web tools key"),
    ):
        rows.append(
            _settings_secret(
                store,
                key,
                scope,
                cid=key,
                group="search",
                label=label,
                managed_on="network",
            )
        )
    # Connector secrets: every env value a connector carries is brokered.
    try:
        for connector in store.list_connectors():
            env = connector.get("env") or {}
            if not isinstance(env, Mapping):
                continue
            for name in sorted(env):
                rows.append(
                    _row(
                        cid=f"connector_{connector.get('connector_id') or connector.get('id')}_{name}",
                        group="connectors",
                        label=str(name),
                        detail=str(
                            connector.get("name") or connector.get("connector_id") or ""
                        ),
                        configured=bool(env.get(name)),
                        source="saved",
                        managed_on="connectors",
                    )
                )
    except Exception:  # noqa: BLE001
        pass
    # Remote compute (NVIDIA / NGC and any BYOC provider's declared secrets).
    if skills_dir:
        try:
            from pathlib import Path

            from openai4s.compute import credentials as compute_credentials

            for path in sorted(Path(skills_dir).glob("remote-compute-*")):
                provider = path.name.removeprefix("remote-compute-")
                names = compute_credentials.declared_secrets(skills_dir, provider)
                for state in compute_credentials.describe(store, names):
                    rows.append(
                        _row(
                            cid=f"compute_{provider}_{state['name']}",
                            group="compute",
                            label=str(state["name"]),
                            detail=provider,
                            configured=bool(state.get("configured")),
                            source=str(state.get("source") or "saved"),
                            managed_on="compute",
                        )
                    )
        except Exception:  # noqa: BLE001
            pass
    # Export to cloud storage (Settings -> Storage).
    try:
        from openai4s.server import object_storage

        for key, label in (
            (object_storage.ACCESS_KEY_SETTING, "Object storage access key id"),
            (object_storage.SECRET_KEY_SETTING, "Object storage secret access key"),
        ):
            rows.append(
                _settings_secret(
                    store,
                    key,
                    object_storage.SCOPE,
                    cid=key,
                    group="storage",
                    label=label,
                    managed_on="storage",
                )
            )
    except Exception:  # noqa: BLE001
        pass
    # Experimental semantic judgment (Settings -> Experimental).
    try:
        from openai4s.judgment import settings as judgment_settings

        rows.append(
            _settings_secret(
                store,
                judgment_settings.SECRET_NAME,
                judgment_settings.SECRET_SCOPE,
                cid="typesafe_api_key",
                group="experimental",
                label="TypeSafe API key",
                managed_on="experiments",
            )
        )
    except Exception:  # noqa: BLE001
        pass
    # Saved on this page.
    for cid, preset in PRESETS.items():
        rows.append(
            {
                **_settings_secret(
                    store,
                    setting_key(cid),
                    SCOPE,
                    cid=cid,
                    group=preset["group"],
                    label=preset["label"],
                    managed_on="credentials",
                ),
                "sent_to": preset.get("host") or "",
            }
        )
    # G-95: the library proxy prefix, shown (it is an address, not a secret).
    from openai4s import literature_access

    prefix = literature_access.proxy_prefix(store)
    rows.append(
        {
            **_row(
                cid=PROXY_ID,
                group="literature",
                label="Library proxy prefix (EZproxy)",
                configured=bool(prefix),
                source="saved",
                managed_on="credentials",
            ),
            "sent_to": "",
            "display": prefix,
        }
    )
    for name in _custom_names(store):
        cid = custom_id(name)
        rows.append(
            {
                **_settings_secret(
                    store,
                    setting_key(cid),
                    SCOPE,
                    cid=cid,
                    group="custom",
                    label=name,
                    managed_on="credentials",
                ),
                "sent_to": "",
            }
        )
    return rows


def _check_value(value: Any) -> str:
    if not isinstance(value, str):
        raise ValueError("value must be a string")
    text = value.strip()
    if not text:
        raise ValueError("value is empty; remove the credential instead")
    if len(text) > MAX_SECRET_CHARS or any(ord(c) < 32 for c in text):
        raise ValueError("value must be one line of at most 4096 characters")
    return text


def save(store: Any, cid: str, value: Any) -> None:
    """Save (or replace) a credential this page owns. KeyError for any other."""

    if cid == PROXY_ID:
        from openai4s import literature_access

        if not str(value or "").strip():
            raise ValueError("value is empty; remove the prefix instead")
        literature_access.set_proxy_prefix(store, value)
        return
    if cid not in PRESETS and not (
        cid.startswith("custom_") and cid[len("custom_") :] in _custom_names(store)
    ):
        raise KeyError(cid)
    store.set_secret_setting(setting_key(cid), _check_value(value), scope=SCOPE)


def add_custom(store: Any, name: Any, value: Any) -> str:
    text = str(name or "").strip().upper()
    if not _CUSTOM_NAME.fullmatch(text):
        raise ValueError(
            "a name is 2-64 characters: A-Z, 0-9 and _, starting with a letter"
        )
    names = _custom_names(store)
    if text not in names and len(names) >= MAX_CUSTOM:
        raise ValueError(f"at most {MAX_CUSTOM} custom credentials")
    secret = _check_value(value)
    cid = custom_id(text)
    store.set_secret_setting(setting_key(cid), secret, scope=SCOPE)
    if text not in names:
        store.set_setting(CUSTOM_LIST_SETTING, json.dumps(sorted([*names, text])))
    return cid


def remove(store: Any, cid: str) -> None:
    """Remove a credential this page owns (and the stored secret behind it)."""

    if cid == PROXY_ID:
        from openai4s import literature_access

        literature_access.set_proxy_prefix(store, "")
        return
    names = _custom_names(store)
    custom = cid.startswith("custom_") and cid[len("custom_") :] in names
    if cid not in PRESETS and not custom:
        raise KeyError(cid)
    store.set_secret_setting(setting_key(cid), "", scope=SCOPE)
    if custom:
        rest = [n for n in names if n != cid[len("custom_") :]]
        store.set_setting(CUSTOM_LIST_SETTING, json.dumps(rest))


def bound_headers(store: Any) -> dict[str, dict[str, str]]:
    """Host -> headers for the saved keys, for the daemon's own requests only."""

    out: dict[str, dict[str, str]] = {}
    for cid, preset in PRESETS.items():
        host = preset.get("host")
        if not host:
            continue
        value = _value(store, setting_key(cid), SCOPE)
        if value:
            out.setdefault(host, {})[preset["header"]] = preset["template"].format(
                value
            )
    return out


def headers_for_fetch(store: Any, url: str) -> dict[str, dict[str, str]] | None:
    """The bound headers, when ``url`` is an HTTPS request to a host one is for."""

    from urllib.parse import urlsplit

    try:
        parts = urlsplit(str(url or ""))
    except ValueError:
        return None
    host = (parts.hostname or "").lower()
    if parts.scheme.lower() != "https" or not any(
        preset.get("host") == host for preset in PRESETS.values()
    ):
        return None
    table = bound_headers(store)
    return table if host in table else None


__all__ = [
    "PRESETS",
    "SCOPE",
    "add_custom",
    "bound_headers",
    "headers_for_fetch",
    "inventory",
    "remove",
    "save",
    "setting_key",
]
