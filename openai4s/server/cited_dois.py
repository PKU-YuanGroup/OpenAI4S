"""R2-11: a completion that cites a DOI nothing checked is held to it, once.

The prompt asks for every cited DOI to go through one ``verify_dois`` call:
registered or not, the title it is registered under, a retraction notice. In
a real-model run of the literature task the answer cited eight DOIs and had
checked five; three were taken from the search results while the answer was
being written, and the Reviewer passed it. Nothing in the turn compared the
answer against what had been checked.

The wrap-up step now does, beside H-22's pipeline script and H-46's project
facts and under their rule: once per run, and the next completion is accepted
whatever it says. Checked means a recorded ``verify_dois`` step that
finished, in this session or in a sub-agent of it. A DOI a search returned,
or one whose page was fetched, was not read for a retraction notice and does
not count.

Item 15: what the check found counts too. A cited DOI that every check of it
found is not registered (doi.org has no such DOI: a typo or an invented one)
is sent back the same way, to be corrected or dropped. One that is
registered but whose record differs from the reference given is not: the
answer may correct it or say how it differs, as in the real-model run where
the model fixed the authors itself and said so. A DOI that could not be
checked is held to nothing more than before.
"""

from __future__ import annotations

import re
from typing import Any, Callable, Iterable, Iterator, Mapping, MutableMapping

from openai4s.host.literature import normalize_doi
from openai4s.server import pipeline_wrapup, project_facts
from openai4s.server.pipeline_wrapup import _NOT_DONE, _output_of

#: ``RunState.metadata`` flag: this run's one reminder was given.
NUDGED_KEY = "cited_dois_nudged"
#: R3-CMP-1: the flags of every wrap-up step. Once any of them is set, this
#: run's one reminder was given and the next completion is accepted.
_ASKED_KEYS = (pipeline_wrapup.NUDGED_KEY, project_facts.NUDGED_KEY, NUDGED_KEY)
#: DOIs the reminder names; the rest are counted.
MAX_NAMED = 10
#: DOIs read from one completion.
MAX_CITED = 200
#: The recorded step inputs a ``verify_dois`` call leaves its DOIs under.
INPUT_KEYS = ("dois", "references")
#: Where a finished ``verify_dois`` step's output lists the DOIs it found not
#: registered (``host_dispatch``'s step view; absent when there were none).
NOT_REGISTERED_KEY = "not_registered"

_MAX_FRAMES = 400
_PAGE = 800
_DEPTH = 6
#: Characters prose and Markdown put right after a DOI, which a DOI written
#: there cannot be told from: a link's bracket, code and emphasis marks, a
#: table bar, a query string. A DOI that really holds one (SICI's ``<...>``)
#: is read up to it; `unchecked` allows for that.
_BREAKS = frozenset("\"'`*|[]{}<>\\,?#&")
#: What a DOI in an answer is read as: printable ASCII up to a break. Full
#: stops, brackets and spaces of other scripts end it too ("10.1038/x。").
_DOI_CHARS = "".join(chr(c) for c in range(0x21, 0x7F) if chr(c) not in _BREAKS)
_CITED = re.compile(r"(?<![0-9.])10\.[0-9]{4,9}/[" + re.escape(_DOI_CHARS) + r"]+")
#: Sentence punctuation `normalize_doi` leaves on the end of a DOI.
_TRAILING = ":!"
#: R3-CMP-5: what a landing page's link adds after the DOI it shows, read as
#: part of it from prose: a preprint's version and format (bioRxiv's "v2",
#: "v2.full.pdf") and a publisher's view ("/full", "/abstract").
_PAGE_TAIL = re.compile(r"v[0-9]+(?:\.full(?:\.pdf)?|\.pdf|\.abstract)?|/[a-z]+")

_Check = Callable[[Any, MutableMapping[str, Any]], "str | None"]


def _strings(value: Any, depth: int = 0) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif depth < _DEPTH and isinstance(value, Mapping):
        for item in value.values():
            yield from _strings(item, depth + 1)
    elif depth < _DEPTH and isinstance(value, (list, tuple)):
        for item in value:
            yield from _strings(item, depth + 1)


def cited_dois(completion: Any) -> list[str]:
    """Every DOI a completion's text names, as written, each once."""

    found: dict[str, str] = {}
    for text in _strings(completion):
        for match in _CITED.finditer(text):
            doi = normalize_doi(match.group(0).rstrip(_TRAILING + ".,;"))
            if doi is None or doi.lower() in found:
                continue
            found[doi.lower()] = doi
            if len(found) >= MAX_CITED:
                return list(found.values())
    return list(found.values())


def check_outcomes(store: Any, root_frame_id: str) -> tuple[set[str], set[str]]:
    """(checked, not registered): the DOIs a finished ``verify_dois`` step of
    this session was given, and those every such step found not registered.

    Lower case. Steps of delegated children count: a sub-agent that checked
    the references it handed back checked them. One check that found a DOI
    registered, or could not tell, is enough for it not to be called
    unregistered; a step recorded before steps listed ``not_registered``
    found none.
    """

    checked: set[str] = set()
    unregistered: dict[str, bool] = {}
    frames = store.list_session_frames(root_frame_id) or [{"frame_id": root_frame_id}]
    for frame in frames[:_MAX_FRAMES]:
        frame_id = str(frame.get("frame_id") or "")
        start = 0
        while frame_id:
            page = store.list_steps(frame_id, start=start, limit=_PAGE)
            for step in page:
                data = step.get("input")
                if (
                    step.get("kind") != "search"
                    or step.get("status") != "done"
                    or not isinstance(data, Mapping)
                ):
                    continue
                output = step.get("output")
                listed = (
                    output.get(NOT_REGISTERED_KEY)
                    if isinstance(output, Mapping)
                    else None
                )
                found_missing = {
                    doi.lower()
                    for item in (listed if isinstance(listed, list) else ())
                    if (doi := normalize_doi(item)) is not None
                }
                for key in INPUT_KEYS:
                    items = data.get(key)
                    for item in items if isinstance(items, list) else ():
                        doi = normalize_doi(
                            item.get("doi") if isinstance(item, Mapping) else item
                        )
                        if doi is not None:
                            low = doi.lower()
                            checked.add(low)
                            unregistered[low] = (
                                unregistered.get(low, True) and low in found_missing
                            )
            if len(page) < _PAGE:
                break
            start += len(page)
    return checked, {doi for doi, missing in unregistered.items() if missing}


def checked_dois(store: Any, root_frame_id: str) -> set[str]:
    """The DOIs a finished ``verify_dois`` step of this session was given."""

    return check_outcomes(store, root_frame_id)[0]


def _matched(doi: str, checked: set[str]) -> str | None:
    """The checked DOI a cited one is, or None when it is none of them."""

    low = doi.lower()
    if low in checked:
        return low
    # Read from prose up to a character a DOI may hold: the DOI that was
    # checked goes on with exactly that character.
    for full in checked:
        if len(full) > len(low) and full.startswith(low) and full[len(low)] in _BREAKS:
            return full
    # R3-CMP-5: a checked DOI linked through its landing page.
    for full in checked:
        if low.startswith(full) and _PAGE_TAIL.fullmatch(low[len(full) :]):
            return full
    return None


def unchecked(cited: Iterable[str], checked: set[str]) -> list[str]:
    """The cited DOIs no check was given, in the order cited."""

    return [doi for doi in cited if _matched(doi, checked) is None]


def not_registered(
    cited: Iterable[str], checked: set[str], unregistered: set[str]
) -> list[str]:
    """The cited DOIs whose checks found no such DOI, in the order cited."""

    return [doi for doi in cited if _matched(doi, checked) in unregistered]


def _ask(missing: list[str]) -> str:
    named = ", ".join(missing[:MAX_NAMED])
    if len(missing) > MAX_NAMED:
        named += f" and {len(missing) - MAX_NAMED} more"
    one = len(missing) == 1
    return (
        f"check the {'one DOI' if one else f'{len(missing)} DOIs'} the answer "
        f"cites that no `verify_dois` call of this session was given ({named}) "
        "with ONE `verify_dois` call -- it says for each whether it is "
        "registered, under which title, and whether it was retracted -- and "
        f"correct or drop {'it if it fails' if one else 'any that fail'}; or "
        f"take {'it' if one else 'them'} out of the answer"
    )


def _ask_unregistered(found: list[str]) -> str:
    named = ", ".join(found[:MAX_NAMED])
    if len(found) > MAX_NAMED:
        named += f" and {len(found) - MAX_NAMED} more"
    one = len(found) == 1
    return (
        f"correct or drop the {'one DOI' if one else f'{len(found)} DOIs'} the "
        f"answer cites that `verify_dois` found {'is' if one else 'are'} not "
        f"registered ({named}): doi.org has no such DOI, so "
        f"{'it is' if one else 'each is'} a typo or an invented DOI"
    )


_NOTE = (
    "[Completion not accepted yet: wrap-up step, asked once] Before finishing, "
    "{ask}. Then finish again; this reminder is not repeated."
)


class CitedDoiWrapup:
    """One turn's cited-DOI step, held where the other wrap-up steps hold."""

    def __init__(
        self,
        *,
        store: Any,
        root_frame_id: str,
        inner: _Check | None = None,
        applies: bool = True,
    ) -> None:
        self.store = store
        self.root_frame_id = root_frame_id
        self.inner = inner
        self.applies = applies

    def _held(
        self, payload: Any, metadata: MutableMapping[str, Any]
    ) -> tuple[list[str], list[str]]:
        """(cited and never checked, cited and found not registered)."""

        if not self.applies or metadata.get(NUDGED_KEY):
            return [], []
        if not isinstance(payload, Mapping):
            return [], []
        if payload.get("task_status") in _NOT_DONE:
            return [], []
        if _output_of(payload).get("task_status") in _NOT_DONE:
            return [], []
        cited = cited_dois(payload)
        if not cited:
            return [], []
        try:
            checked, unregistered = check_outcomes(self.store, self.root_frame_id)
        except Exception:  # noqa: BLE001 - an unreadable record holds nothing
            return [], []
        return (
            unchecked(cited, checked),
            not_registered(cited, checked, unregistered),
        )

    def check(self, payload: Any, metadata: MutableMapping[str, Any]) -> str | None:
        """The other steps' reminder (asking for this too), else this one."""

        if any(metadata.get(key) for key in _ASKED_KEYS):
            # R3-CMP-1: one reminder per run, whichever step gave it. Each step
            # kept its own flag, so a step that did not hold the first
            # completion held the next one -- after it was told "this
            # reminder is not repeated".
            return None
        note = self.inner(payload, metadata) if self.inner is not None else None
        missing, unregistered = self._held(payload, metadata)
        if not missing and not unregistered:
            return note
        metadata[NUDGED_KEY] = True
        asks = [_ask(missing)] if missing else []
        if unregistered:
            asks.append(_ask_unregistered(unregistered))
        ask = "; and ".join(asks)
        if note is not None:
            return note + " Also " + ask + "."
        return _NOTE.format(ask=ask)


__all__ = [
    "CitedDoiWrapup",
    "INPUT_KEYS",
    "MAX_CITED",
    "MAX_NAMED",
    "NOT_REGISTERED_KEY",
    "NUDGED_KEY",
    "check_outcomes",
    "checked_dois",
    "cited_dois",
    "not_registered",
    "unchecked",
]
