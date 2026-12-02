"""G-109: the review findings that concern one Artifact version.

Provenance had no record of the checks run on a file. The reviews were all
there -- every automatic or on-demand review is a ``review`` step of its
session, with its findings and, after G-103's follow-up turn, each finding's
resolution (Fixed / Not reproduced / Unresolved) -- but nothing tied a
review to the files it looked at. This module reads that existing storage
(it writes nothing and keeps no second copy) and answers, for one version:

* the reviews that looked at exactly this version, each with its findings,
  every finding marked ``about_file`` when it names this file (the
  reviewer's own ``artifact_id``, the file's name in its text, or a V2
  ``art:<version_id>`` evidence reference), and its follow-up outcome;
* a short line for each review of an earlier version of the same file, so a
  version made to fix a finding says which review it answered.

Which version a review looked at: the ``reviewed_versions`` map a review now
records (``ReviewService.run``); for a review stored before that, the newest
version created no later than the review step; for a V2 Scientific Reviewer
step, a finding's ``art:<version_id>`` reference.
"""

from __future__ import annotations

import posixpath
from typing import Any, Iterable, Mapping

#: Reviews with a verdict a reader can act on; a cancelled or unavailable
#: review looked at nothing.
_VERDICTS = frozenset({"pass", "issues", "incomplete"})
_SEVERITIES = frozenset({"high", "medium", "low"})
_OUTCOMES = frozenset({"fixed", "not_reproduced", "unresolved", "in_progress"})
#: A session's steps are read in pages of this size.
_PAGE = 800
_TEXT_LIMIT = 2400


def _text(value: Any, limit: int = _TEXT_LIMIT) -> str:
    text = str(value or "").strip()
    return text if len(text) <= limit else text[: limit - 1] + "…"


def review_steps(store: Any, root_frame_id: str) -> list[dict]:
    """Every ``review`` step of the session, oldest first."""

    found: list[dict] = []
    start = 0
    while True:
        page = store.list_steps(root_frame_id, start=start, limit=_PAGE)
        found.extend(step for step in page if step.get("kind") == "review")
        if len(page) < _PAGE:
            return found
        start += _PAGE


def _version_at(versions: Iterable[Mapping[str, Any]], at_ms: Any) -> str | None:
    """The newest version created no later than ``at_ms``."""

    try:
        when = float(at_ms)
    except (TypeError, ValueError):
        return None
    best: tuple[float, str] | None = None
    for version in versions:
        try:
            created = float(version.get("created_at") or 0)
        except (TypeError, ValueError):
            continue
        if created <= when and (best is None or created >= best[0]):
            best = (created, str(version.get("version_id") or ""))
    return best[1] if best and best[1] else None


def _evidence_refs(finding: Mapping[str, Any]) -> list[str]:
    refs = finding.get("evidence_refs")
    return [str(ref) for ref in refs] if isinstance(refs, list) else []


def reviewed_version(
    output: Mapping[str, Any],
    step: Mapping[str, Any],
    artifact_id: str,
    versions: list[Mapping[str, Any]],
) -> str | None:
    """Which version of ``artifact_id`` this review looked at, or None."""

    known = {str(v.get("version_id")) for v in versions if v.get("version_id")}
    for finding in output.get("findings") or []:
        if isinstance(finding, Mapping):
            for ref in _evidence_refs(finding):
                if ref.startswith("art:") and ref[4:] in known:
                    return ref[4:]
    recorded = output.get("reviewed_versions")
    if isinstance(recorded, Mapping):
        version = recorded.get(artifact_id)
        return str(version) if version and str(version) in known else None
    reviewed = output.get("reviewed_artifacts")
    if isinstance(reviewed, list) and artifact_id in [str(x) for x in reviewed]:
        return _version_at(versions, step.get("created_at"))
    for issue in output.get("issues") or []:
        if (
            isinstance(issue, Mapping)
            and str(issue.get("artifact_id") or "") == artifact_id
        ):
            return _version_at(versions, step.get("created_at"))
    return None


def _names_file(text: str, names: set[str]) -> bool:
    return any(name and name in text for name in names)


def _findings(
    output: Mapping[str, Any],
    *,
    artifact_id: str,
    version_id: str,
    names: set[str],
) -> list[dict[str, Any]]:
    """The review's findings, numbered as the follow-up numbers them."""

    resolution = (
        output.get("resolution")
        if isinstance(output.get("resolution"), Mapping)
        else {}
    )
    outcomes: dict[int, Mapping[str, Any]] = {}
    for item in resolution.get("items") or []:
        if isinstance(item, Mapping) and isinstance(item.get("finding"), int):
            outcomes[int(item["finding"])] = item
    raw = output.get("issues")
    v2 = not isinstance(raw, list)
    if v2:
        raw = output.get("findings")
    findings: list[dict[str, Any]] = []
    for number, issue in enumerate(raw if isinstance(raw, list) else [], 1):
        if not isinstance(issue, Mapping):
            continue
        severity = str(issue.get("severity") or "medium").strip().lower()
        title = _text(issue.get("title") or issue.get("claim_ref"), 200)
        detail = _text(issue.get("detail") or issue.get("reproduction"))
        evidence = _text(issue.get("evidence") or issue.get("suggested_fix"), 1600)
        refs = _evidence_refs(issue)
        about = (
            str(issue.get("artifact_id") or "") == artifact_id
            or f"art:{version_id}" in refs
            or _names_file(" ".join((title, detail, evidence)), names)
        )
        outcome = outcomes.get(number) or {}
        state = str(outcome.get("outcome") or "")
        findings.append(
            {
                "number": number,
                "severity": severity if severity in _SEVERITIES else "medium",
                "title": title,
                "detail": detail,
                "evidence": evidence,
                "about_file": bool(about),
                "outcome": state if state in _OUTCOMES else None,
                "note": _text(outcome.get("note"), 500),
            }
        )
    return findings


def _mode(step: Mapping[str, Any], output: Mapping[str, Any]) -> str:
    data = step.get("input") if isinstance(step.get("input"), Mapping) else {}
    if output.get("stage") or str(step.get("step_id") or "").startswith(
        "review-shadow"
    ):
        return "scientific"
    mode = str(data.get("mode") or output.get("mode") or "auto")
    return mode if mode in {"auto", "manual"} else "scientific"


def version_review(store: Any, artifact_id: str, version_id: str | None = None) -> dict:
    """The Review tab's data for one version (the latest when none is named).

    Raises ``KeyError`` for an unknown artifact or a version of another one.
    """

    artifact = store.get_artifact(artifact_id)
    if not artifact:
        raise KeyError("artifact not found")
    versions = store.list_versions(artifact_id)
    if version_id is None:
        version_id = str(artifact.get("latest_version_id") or "") or None
    selected = next((v for v in versions if v.get("version_id") == version_id), None)
    if version_id is None or selected is None:
        raise KeyError("artifact version not found")
    ordinal = {str(v.get("version_id")): v.get("ordinal") for v in versions}
    filename = str(selected.get("filename") or artifact.get("filename") or "")
    names = {filename, posixpath.basename(filename)} - {""}
    root = str(artifact.get("root_frame_id") or "")
    reviews: list[dict[str, Any]] = []
    earlier: list[dict[str, Any]] = []
    for step in review_steps(store, root) if root else []:
        output = step.get("output")
        if not isinstance(output, Mapping):
            continue
        verdict = str(output.get("verdict") or "")
        if verdict not in _VERDICTS:
            continue
        seen = reviewed_version(output, step, artifact_id, versions)
        if not seen:
            continue
        resolution = output.get("resolution")
        status = (
            str(resolution.get("status") or "")
            if isinstance(resolution, Mapping)
            else ""
        )
        entry: dict[str, Any] = {
            "step_id": str(step.get("step_id") or ""),
            "mode": _mode(step, output),
            "created_at": step.get("created_at"),
            "verdict": verdict,
            "summary": _text(output.get("summary"), 320),
            "reviewed_version_id": seen,
            "reviewed_ordinal": ordinal.get(seen),
            "resolution": status if status in _OUTCOMES else None,
        }
        if seen == version_id:
            entry["findings"] = _findings(
                output, artifact_id=artifact_id, version_id=version_id, names=names
            )
            reviews.append(entry)
        elif (ordinal.get(seen) or 0) < (ordinal.get(version_id) or 0):
            found = _findings(
                output, artifact_id=artifact_id, version_id=seen, names=names
            )
            entry["finding_count"] = len(found)
            entry["about_file_count"] = sum(1 for f in found if f["about_file"])
            earlier.append(entry)
    return {
        "artifact_id": artifact_id,
        "version_id": version_id,
        "filename": filename or None,
        "ordinal": selected.get("ordinal"),
        "reviews": reviews,
        "earlier": earlier,
    }


__all__ = ["review_steps", "reviewed_version", "version_review"]
