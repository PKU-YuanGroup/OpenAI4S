"""G-95: literature access -- a library proxy prefix and publisher text-mining keys.

Two things a researcher's institution gives them, kept on Settings ->
Credentials:

* an **EZproxy-style prefix** (``https://login.ezproxy.example.edu/login?url=``):
  not a secret, stored as a plain setting. OpenAI4S cannot sign in to the
  library on the user's behalf, so the prefix is used to *give the user* a
  link that opens a paywalled paper through their library, never fetched by
  the agent;
* **publisher text-mining keys** (Elsevier, Wiley): secrets, saved through the
  SecretBroker like every other key (`credentials_inventory.PRESETS`). The
  daemon adds one as a request header only to that publisher's TDM API host,
  so the literature-review helpers can ask for full text without the key ever
  reaching a kernel or the model.

What could not be verified offline: whether a given key or institution grants
full text for a given article. A refusal from the publisher is reported as
such; nothing pretends to have read a paper it could not fetch.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import quote, urlsplit

PROXY_SETTING = "literature_proxy_prefix"
MAX_PREFIX_CHARS = 500


def proxy_prefix(store: Any) -> str:
    return str(store.get_setting(PROXY_SETTING) or "").strip()


def set_proxy_prefix(store: Any, value: Any) -> str:
    """Store (or with "" clear) the prefix; ValueError when it is not one."""

    text = str(value or "").strip()
    if not text:
        store.delete_setting(PROXY_SETTING)
        return ""
    if len(text) > MAX_PREFIX_CHARS or any(ord(c) < 33 for c in text):
        raise ValueError("the proxy prefix must be one URL without spaces")
    parts = urlsplit(text)
    if parts.scheme != "https" or not parts.hostname:
        raise ValueError("the proxy prefix must be an https:// address")
    if not (text.endswith("=") or "{url}" in text):
        raise ValueError(
            "the proxy prefix must end where the article address goes, "
            "for example https://login.ezproxy.example.edu/login?url="
        )
    store.set_setting(PROXY_SETTING, text)
    return text


def proxy_link(prefix: str, doi: str) -> str:
    """The link that opens ``doi`` through the library proxy."""

    target = "https://doi.org/" + quote(doi.strip(), safe="/")
    if "{url}" in prefix:
        return prefix.replace("{url}", quote(target, safe=""))
    return prefix + target


#: What `fetch_publisher_fulltext` hands back per publisher (the Skill's
#: `kernel.py` is the implementation; this is what the agent is told).
_ANSWERS = {
    "Elsevier": "the text for Elsevier",
    "Wiley": "the article PDF saved in the workspace for Wiley",
}


def prompt_line(store: Any) -> str:
    """One line for the agent's context when literature access is set up.

    Names what exists -- never a key -- and how to use it. Empty when
    nothing is configured, so an install without it sees no change.
    """

    from openai4s import credentials_inventory

    publishers = [
        label
        for cid, label in (
            ("elsevier_api_key", "Elsevier"),
            ("wiley_tdm_token", "Wiley"),
        )
        if credentials_inventory.has_saved(store, cid)
    ]
    prefix = proxy_prefix(store)
    if not publishers and not prefix:
        return ""
    parts = []
    if publishers:
        parts.append(
            "the user saved text-mining keys for "
            + " and ".join(publishers)
            + "; OpenAI4S adds them itself when host.web_fetch or host.web_download "
            "reads those publishers' TDM APIs (the literature-review helper "
            "fetch_publisher_fulltext(doi) does this and returns "
            + " and ".join(_ANSWERS[label] for label in publishers)
            + "), so never ask for a key"
        )
    if prefix:
        parts.append(
            "for a paywalled paper, give the user a link through their library proxy: "
            f"{prefix}https://doi.org/<DOI>"
            if "{url}" not in prefix
            else f"for a paywalled paper, give the user a link through their library proxy ({prefix})"
        )
    return "Literature access: " + "; ".join(parts) + "."


__all__ = [
    "PROXY_SETTING",
    "prompt_line",
    "proxy_link",
    "proxy_prefix",
    "set_proxy_prefix",
]
