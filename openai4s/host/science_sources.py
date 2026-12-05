"""Which built-in science sources the agent is offered.

PubMed, ClinVar and ClinicalTrials.gov on by default (G-116)
------------------------------------------------------------
The three sources arrived behind ``OPENAI4S_STAGE10_SCIENTIFIC_CONNECTORS``,
default off, so a literature task had no PubMed and the agent hand-built
E-utilities URLs thirty-odd times instead. They are offered by default now.
The variable still turns them off: set it to ``0`` (or ``false``/``no``/
``off``). Set to ``1`` it keeps its Stage 10 meaning as well -- a successful
search is recorded on a versioned Artifact -- which stays opt-in and is read
from ``Config.roadmap_features`` as before. The sources keep using the shared
Web fetch path, so the network switch, the egress allowlist (NCBI and
ClinicalTrials.gov sit in its built-in categories), SSRF checks, size caps and
timeouts apply unchanged.

One switch per source (G-115)
-----------------------------
Settings -> Connectors lists every built-in source with a switch. The ids a
person switched off are the ``science_sources_disabled`` setting; such a source
is left out of the catalog the agent is offered and refused when named.
"""

from __future__ import annotations

import json
import os
from typing import Any, Iterable, Mapping

#: The variable that can still turn the three sources off.
SOURCES_ENV = "OPENAI4S_STAGE10_SCIENTIFIC_CONNECTORS"

#: The sources this switch governs, in catalog order.
EXTRA_SOURCE_IDS = ("clinvar", "pubmed", "clinicaltrials")

#: G-115: the settings key holding the ids a person switched off on the
#: Connectors page (a JSON list). A switched-off source is left out of the
#: catalog the agent is offered and refused if named anyway.
DISABLED_SETTING = "science_sources_disabled"


def extra_sources_enabled(environ: Mapping[str, str] | None = None) -> bool:
    """True unless ``OPENAI4S_STAGE10_SCIENTIFIC_CONNECTORS`` says off.

    Unset or blank means on. An unknown spelling is refused, as the roadmap
    flags refuse one, rather than silently choosing either branch.
    """

    from openai4s.config import _STRICT_FALSE_VALUES, _STRICT_TRUE_VALUES

    env = os.environ if environ is None else environ
    raw = env.get(SOURCES_ENV)
    if raw is None or not raw.strip():
        return True
    value = raw.strip().lower()
    if value in _STRICT_FALSE_VALUES:
        return False
    if value in _STRICT_TRUE_VALUES:
        return True
    choices = ", ".join(sorted(_STRICT_TRUE_VALUES | _STRICT_FALSE_VALUES))
    raise ValueError(f"invalid {SOURCES_ENV}: expected one of {choices}")


# ---- G-115: per-source switches on the Connectors page ----------------------


def all_sources() -> tuple[Any, ...]:
    """Every built-in source this version ships, in catalog order."""

    from openai4s.host.science import DATABASES
    from openai4s.host.science_more import MORE_DATABASES
    from openai4s.host.stage10_science import STAGE10_DATABASES

    return DATABASES + MORE_DATABASES + STAGE10_DATABASES


def known_source_ids() -> tuple[str, ...]:
    return tuple(source.id for source in all_sources())


def _settings_store(store: Any = None) -> Any:
    if store is not None:
        return store
    # The Store the daemon (and the CLI runtime) attach for the Network page's
    # settings; none attached means nothing was switched off.
    from openai4s import egress

    return egress.settings_store()


def disabled_sources(store: Any = None) -> frozenset[str]:
    """The source ids a person switched off; empty when nothing is stored."""

    target = _settings_store(store)
    if target is None:
        return frozenset()
    try:
        raw = target.get_setting(DISABLED_SETTING, "")
    except Exception:  # noqa: BLE001 - a closed or broken Store disables nothing
        return frozenset()
    try:
        values = json.loads(raw) if raw else []
    except (TypeError, ValueError):
        return frozenset()
    if not isinstance(values, list):
        return frozenset()
    known = set(known_source_ids())
    return frozenset(str(item) for item in values if str(item) in known)


def set_source_enabled(store: Any, source_id: str, enabled: bool) -> None:
    """Switch one source on or off. ``KeyError`` for an id this version lacks."""

    known = known_source_ids()
    if source_id not in known:
        raise KeyError(source_id)
    current = set(disabled_sources(store))
    if enabled:
        current.discard(source_id)
    else:
        current.add(source_id)
    ordered = [item for item in known if item in current]
    store.set_setting(DISABLED_SETTING, json.dumps(ordered))


def sources_state(
    store: Any = None, environ: Mapping[str, str] | None = None
) -> list[dict[str, Any]]:
    """Every built-in source as the Connectors page shows it.

    ``enabled`` is the person's switch. ``offered`` is whether the agent is
    offered it right now: switched on, and -- for the three governed by
    ``OPENAI4S_STAGE10_SCIENTIFIC_CONNECTORS`` -- not turned off there
    (``status`` ``server_off``, which the switch cannot override).
    """

    off = disabled_sources(store)
    try:
        extra = extra_sources_enabled(environ)
    except ValueError:
        extra = False
    rows: list[dict[str, Any]] = []
    for source in all_sources():
        enabled = source.id not in off
        server_off = source.id in EXTRA_SOURCE_IDS and not extra
        status = "server_off" if server_off else "on" if enabled else "off"
        rows.append(
            {
                "id": source.id,
                "label": source.label,
                "description": source.description,
                "domains": list(source.domains),
                "enabled": enabled,
                "offered": enabled and not server_off,
                "status": status,
            }
        )
    return rows


def filter_offered(databases: Iterable[Any], store: Any = None) -> tuple[Any, ...]:
    """The catalog entries a person has not switched off."""

    off = disabled_sources(store)
    return tuple(item for item in databases if item.id not in off)


__all__ = [
    "DISABLED_SETTING",
    "EXTRA_SOURCE_IDS",
    "SOURCES_ENV",
    "all_sources",
    "disabled_sources",
    "extra_sources_enabled",
    "filter_offered",
    "known_source_ids",
    "set_source_enabled",
    "sources_state",
]
