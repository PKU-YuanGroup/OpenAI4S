"""G-30: the optional "about your work" answers from first-run setup.

Three questions -- research field, the data the person usually works with,
and the language they want answers in -- each from a closed vocabulary, so
the stored value can order the example sessions and starter prompts without
parsing prose. All three are optional; an empty answer is "not said".

Where the answers go, and nowhere else:

* the settings store, under one key per person (``research_profile``, or
  ``research_profile:<user id>`` in team mode), read back by
  ``GET /onboarding`` for the UI's ordering;
* on a single-user install, one memory labelled as the user's own
  (``source="user"``, block ``profile``) in the global scope, so the agent
  knows them in every project. A later answer replaces that row; clearing
  every answer deletes it. In team mode the global scope is the whole
  server's, so no memory is written there: the answers only order the UI.

They are not sent to telemetry, diagnostics, shares or any other service.
"""

from __future__ import annotations

import json
import time
from typing import Any, Mapping

from openai4s.storage.memories import GLOBAL_SCOPE, MemoryLimitError

SETTING_KEY = "research_profile"

#: Closed vocabularies. The UI words them; the agent reads the English labels.
FIELDS: dict[str, str] = {
    "biology": "biology and life sciences",
    "chemistry": "chemistry",
    "clinical": "clinical and medical research",
    "cs_ml": "computer science and machine learning",
    "materials": "materials science",
    "mathematics": "mathematics",
    "physics": "physics",
    "social_science": "social sciences",
    "engineering": "engineering",
    "other": "another field",
}
DATA: dict[str, str] = {
    "tables": "tables and spreadsheets",
    "sequences": "DNA, RNA or protein sequences",
    "images": "images and microscopy",
    "spectra": "spectra and instrument signals",
    "structures": "molecules and 3D structures",
    "time_series": "time series",
    "text": "documents and literature",
    "survey": "surveys and questionnaires",
    "other": "other data",
}
LANGUAGES: dict[str, str] = {"en": "English", "zh": "Chinese"}

_VOCAB: dict[str, dict[str, str]] = {
    "field": FIELDS,
    "data": DATA,
    "language": LANGUAGES,
}

MEMORY_BLOCK = "profile"


def setting_key(user_id: str | None) -> str:
    """One profile per person: the team member's own key, else the install's."""
    return f"{SETTING_KEY}:{user_id}" if user_id else SETTING_KEY


def sanitize(body: Any) -> dict[str, str]:
    """The three answers from a request body; ValueError for an unknown value.

    A missing or empty answer is ``""``. A value outside the vocabulary is
    refused rather than dropped, so a client cannot believe it saved
    something that was thrown away.
    """
    row = body if isinstance(body, Mapping) else {}
    out: dict[str, str] = {}
    for name, vocab in _VOCAB.items():
        raw = row.get(name)
        value = raw.strip() if isinstance(raw, str) else ""
        if raw is not None and not isinstance(raw, str):
            raise ValueError(f"{name} must be a string")
        if value and value not in vocab:
            raise ValueError(f"unknown {name}: {value!r}")
        out[name] = value
    return out


def _stored(store: Any, user_id: str | None) -> dict[str, Any]:
    raw = store.get_setting(setting_key(user_id))
    try:
        row = json.loads(raw) if raw else {}
    except (TypeError, ValueError):
        row = {}
    return row if isinstance(row, dict) else {}


def load(store: Any, user_id: str | None) -> dict[str, str]:
    """The saved answers (never the memory id); empty strings when unsaid."""
    row = _stored(store, user_id)
    try:
        return sanitize({name: row.get(name) or "" for name in _VOCAB})
    except ValueError:
        # A vocabulary that shrank since: say nothing rather than guess.
        return {name: "" for name in _VOCAB}


def memory_text(profile: Mapping[str, str]) -> str:
    """The memory the agent reads: plain English, only what was answered."""
    parts: list[str] = []
    if profile.get("field"):
        parts.append(f"works in {FIELDS[profile['field']]}")
    if profile.get("data"):
        parts.append(f"usually works with {DATA[profile['data']]}")
    if profile.get("language"):
        parts.append(f"prefers answers in {LANGUAGES[profile['language']]}")
    if not parts:
        return ""
    return "About the user (from first-run setup): " + "; ".join(parts) + "."


def save(
    store: Any,
    body: Any,
    *,
    user_id: str | None,
    write_memory: bool,
) -> dict[str, Any]:
    """Store the answers and keep the one profile memory in step with them.

    Returns the saved answers plus ``memory``: ``"saved"``, ``"cleared"``,
    ``"none"``, ``"not_in_team_mode"``, or the memory store's refusal code
    (for example ``memory_scope_full``).
    """
    profile = sanitize(body)
    previous = _stored(store, user_id)
    old_memory = str(previous.get("memory_id") or "")
    if old_memory:
        # Replace, never accumulate: one profile, one row.
        store.delete_memory(old_memory, project_id=GLOBAL_SCOPE)
    text = memory_text(profile)
    memory_id = ""
    refused = ""
    if text and write_memory:
        try:
            saved = store.add_memory(
                content=text, block=MEMORY_BLOCK, project_id=GLOBAL_SCOPE, source="user"
            )
            memory_id = str(saved.get("memory_id") or "")
        except MemoryLimitError as error:
            # The answers still order the UI; the Memory page says it is full.
            refused = error.code
    if any(profile.values()):
        store.set_setting(
            setting_key(user_id),
            json.dumps(
                {**profile, "memory_id": memory_id, "updated_at": int(time.time())},
                sort_keys=True,
            ),
        )
    else:
        store.delete_setting(setting_key(user_id))
    if not write_memory:
        state = "not_in_team_mode" if text else "none"
    elif refused:
        state = refused
    elif memory_id:
        state = "saved"
    else:
        state = "cleared" if old_memory else "none"
    return {**profile, "memory": state}


__all__ = [
    "DATA",
    "FIELDS",
    "LANGUAGES",
    "MEMORY_BLOCK",
    "SETTING_KEY",
    "load",
    "memory_text",
    "sanitize",
    "save",
    "setting_key",
]
