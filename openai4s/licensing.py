"""G-97: use intent, licence-restricted skills, and the third-party notices.

* **Use intent** (`use_intent` setting): ``non_commercial``, ``commercial``,
  or unset. It does not change what OpenAI4S itself may do; it decides how a
  skill whose model or data licence restricts commercial use is offered.
* **Restricted skills** declare it in their SKILL.md frontmatter::

      commercial_use: restricted
      commercial_use_note: Model weights are released for non-commercial research only.

  (``no`` and ``non-commercial`` restrict as ``restricted`` does.) Loading one
  always carries a ``license_notice``. With the intent set to commercial it
  is refused until someone confirms on Settings -> Licensing that they hold a
  licence allowing it (`licensing_confirmed_skill_documents`): not loaded, no
  file read out, and not imported by a kernel that starts before the
  confirmation. A confirmation names the Skill and the digest of its
  SKILL.md, so a changed document is confirmed again.
  Today no bundled skill declares a restriction; the field is for skills a
  user imports or writes, and for bundled ones as their upstream terms say.
* **Third-party notices** are read from what ships: the vendored web
  components, the frontend's runtime packages, and the licence and upstream
  metadata of bundled skills and the bioSkills collection.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any, Iterable

from openai4s.skills_loader.loader import (
    _parse_frontmatter,
    document_text,
    entry_exists,
)

INTENT_SETTING = "use_intent"
#: ``[{"name", "digest"}]``. The confirmations made before a confirmation
#: named the document were names alone, under ``licensing_confirmed_skills``;
#: that row is not read, so each restricted Skill is confirmed again, once.
CONFIRMED_SETTING = "licensing_confirmed_skill_documents"
INTENTS = ("non_commercial", "commercial")
#: The ``commercial_use`` values that restrict commercial use, in lower case.
RESTRICTED_VALUES = ("restricted", "no", "non-commercial")
_DIGEST = re.compile(r"[0-9a-f]{64}")

_ROOT = Path(__file__).resolve().parent
_WEBUI_VENDOR = _ROOT / "server" / "webui" / "vendor"


def use_intent(store: Any) -> str:
    value = str(store.get_setting(INTENT_SETTING) or "")
    return value if value in INTENTS else ""


def set_use_intent(store: Any, value: Any) -> str:
    text = str(value or "")
    if text and text not in INTENTS:
        raise ValueError("use_intent must be non_commercial, commercial or empty")
    if text:
        store.set_setting(INTENT_SETTING, text)
    else:
        store.delete_setting(INTENT_SETTING)
    return text


def document_digest(text: str) -> str:
    """The SHA-256 of a SKILL.md as ``document_text`` reads it.

    What a confirmation names beside the Skill's name, and the loader's
    ``document_sha256`` of the same document.
    """
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def confirmed_documents(store: Any) -> set[tuple[str, str]]:
    """Each ``(name, digest)`` someone confirmed a licence for.

    A confirmation was recorded for a name alone, and held for every Skill
    that went by it: two different restricted Skills of one name, in two
    projects, were confirmed together, and Settings -> Licensing showed the
    note of one of them. It now names the document too.
    """
    raw = store.get_setting(CONFIRMED_SETTING)
    try:
        rows = json.loads(raw) if raw else []
    except (TypeError, ValueError):
        rows = []
    if not isinstance(rows, list):
        return set()
    return {
        (row["name"], row["digest"])
        for row in rows
        if isinstance(row, dict)
        and isinstance(row.get("name"), str)
        and row["name"]
        and isinstance(row.get("digest"), str)
        and _DIGEST.fullmatch(row["digest"])
    }


def set_confirmed(
    store: Any, name: Any, digest: Any, confirmed: Any
) -> set[tuple[str, str]]:
    skill = str(name or "").strip()
    if (
        not skill
        or len(skill) > 200
        or not isinstance(digest, str)
        or not _DIGEST.fullmatch(digest)
        or not isinstance(confirmed, bool)
    ):
        raise ValueError(
            "confirm needs a skill name, the digest of its SKILL.md and "
            "confirmed true or false"
        )
    documents = confirmed_documents(store)
    (documents.add if confirmed else documents.discard)((skill, digest))
    store.set_setting(
        CONFIRMED_SETTING,
        json.dumps([{"name": n, "digest": d} for n, d in sorted(documents)]),
    )
    return documents


def _frontmatter(text: str) -> dict[str, str]:
    """The top-level keys of a SKILL.md frontmatter block, as the loader reads them.

    R6-REV-1: this was a second reader, stricter than the loader's. A value
    followed by a comment, a key in another case or with a space before its
    colon, a block scalar, a comment on a fence line: the loader read each
    as ``commercial_use: restricted`` and this read nothing, so the Skill
    loaded under a commercial use intent with no notice. One parser now.

    A byte-order mark before the opening fence is skipped here, which the
    loader does not do: an editor that writes one does not change what the
    document declares. A value is taken without the quotes around it.
    """
    meta, _body = _parse_frontmatter(text.lstrip("\ufeff"))
    return {
        str(key): str(value).strip().strip("'\"").strip() for key, value in meta.items()
    }


def skill_restriction(
    skill_root: Path, text: str | None = None
) -> dict[str, str] | None:
    """The skill's declared commercial-use restriction, or None.

    R5-LEAD-1: read as discovery reads it. An ordinary read waited forever
    on a FIFO named SKILL.md behind each ``host.load_skill``, and bytes that
    are not UTF-8 raised out of it there and out of ``GET /licensing``. What
    cannot be read reads as empty: it declares nothing, and it is not loaded
    either.

    R5-REV-3: ``text`` is the document when the caller has read it. A load
    is judged by the text it returns; read a second time here, a document
    that had turned unreadable in between declared nothing, and a restricted
    Skill was loaded from the loader's copy with no notice.
    """
    if text is None:
        text, _unreadable = document_text(Path(skill_root) / "SKILL.md")
    meta = _frontmatter(text)
    if meta.get("commercial_use", "").lower() not in RESTRICTED_VALUES:
        return None
    return {
        "note": meta.get("commercial_use_note")
        or "Its model or data licence restricts commercial use.",
        "license": meta.get("license", ""),
    }


def restricted_skills(skill_roots: Iterable[Path]) -> list[dict[str, str]]:
    """Each restricted Skill among ``skill_roots``, under the loader's name for it.

    R6-LEAD-2: a row was named after the Skill's directory. The gate asks
    about the name the loader gives the Skill -- the ``name`` it declares, or
    its directory's when it declares none -- so for a Skill whose two names
    differ, the confirmation recorded from the row was never the one the gate
    asked for: Settings read "confirmed" and every load was still refused.

    One row for a document, the first found: a confirmation is recorded for
    a name and the digest of a SKILL.md. The same Skill installed in two
    projects is one thing to confirm; two Skills that go by one name with
    different documents are two rows, each with its own note, in the order
    found.
    """
    rows: dict[tuple[str, str], dict[str, str]] = {}
    for root in skill_roots:
        text, _unreadable = document_text(Path(root) / "SKILL.md")
        restriction = skill_restriction(root, text)
        if restriction:
            # The loader's expression, on the loader's reading of the block.
            meta, _body = _parse_frontmatter(text)
            name = str(meta.get("name") or Path(root).name)
            digest = document_digest(text)
            rows.setdefault(
                (name, digest), {"name": name, "digest": digest, **restriction}
            )
    return sorted(rows.values(), key=lambda row: row["name"])


def gate(
    store: Any, name: str, skill_root: Path, text: str | None = None
) -> dict[str, Any] | None:
    """What loading this skill adds or refuses under the use intent.

    None for an unrestricted skill; ``{"license_notice": ...}`` to attach to
    the load; ``{"error": ...}`` when the intent is commercial and nobody
    confirmed a licence for this document of it. ``text`` is the document
    being loaded (R5-REV-3, :func:`skill_restriction`), and the one whose
    digest the confirmation must name.
    """
    if text is None:
        text, _unreadable = document_text(Path(skill_root) / "SKILL.md")
    restriction = skill_restriction(skill_root, text)
    if restriction is None:
        return None
    notice = (
        f"Licence notice for {name}: {restriction['note']} "
        "Settings -> Licensing records the intended use."
    )
    if use_intent(store) == "commercial" and (
        name,
        document_digest(text),
    ) not in confirmed_documents(store):
        return {
            "error": notice
            + " The use intent is commercial and no one has confirmed a licence "
            "that allows this use for the skill's SKILL.md as it is now, so the "
            "skill was not loaded. Tell the user; they can confirm it in "
            "Settings -> Licensing."
        }
    return {"license_notice": notice}


def read_refusal(store: Any, name: str, skill_root: Path) -> str | None:
    """Why this Skill's files are not read out under the use intent, or None.

    R6-REV-2: :func:`gate` stood on ``host.load_skill`` alone. ``host.skills.
    read`` and the ``read_skill_file`` tool returned a refused Skill's
    SKILL.md whole -- it is their default path -- and each file beside it.
    A read returns a file's text and has nowhere to carry a notice, so only
    the refusal applies: a commercial intent with no licence confirmed.

    Under that intent a document that cannot be read keeps the Skill's other
    files in too: what it declares cannot be known, and no confirmation can
    name it.
    """
    if use_intent(store) != "commercial":
        return None
    text, unreadable = document_text(Path(skill_root) / "SKILL.md")
    if unreadable:
        return (
            f"cannot read skill {name!r}: {unreadable}. Its licence terms cannot "
            "be read and the use intent is commercial, so none of its files "
            "were read out. Tell the user."
        )
    answer = gate(store, name, skill_root, text)
    return answer.get("error") if answer else None


def kernel_refusals(
    store: Any, skills: Iterable[tuple[str, str, Path]]
) -> dict[str, str]:
    """Each Skill directory a kernel starting now does not import, and why.

    ``skills`` is ``(name, directory, root)`` for each Skill the kernel's
    bootstrap knows. :func:`read_refusal` stood on the Host's readers alone:
    the sidecar import gate was built at kernel start from the capability
    snapshot and never read the licence, so a Skill whose recipe could not be
    read under a commercial use intent could still be imported and run. The
    answer is the reads' answer, taken when the kernel starts; a confirmation
    given later reaches a kernel at its next start.
    """

    if use_intent(store) != "commercial":
        return {}
    confirmed = confirmed_documents(store)
    refused: dict[str, str] = {}
    for name, directory, root in skills:
        text, unreadable = document_text(Path(root) / "SKILL.md")
        if unreadable:
            refused[directory] = (
                f"skill {name!r} is not available in this kernel: {unreadable}. "
                "Its licence terms cannot be read and the use intent is "
                "commercial. Tell the user."
            )
        elif (
            skill_restriction(root, text) is not None
            and (name, document_digest(text)) not in confirmed
        ):
            refused[directory] = (
                f"skill {name!r} is not available in this kernel: its model or "
                "data licence restricts commercial use, the use intent is "
                "commercial, and no licence that allows this use was confirmed "
                "for its SKILL.md when the kernel started. Tell the user; they "
                "can confirm it in Settings -> Licensing, and a kernel takes a "
                "confirmation when it next starts."
            )
    return refused


# --- third-party notices ------------------------------------------------------

#: Components vendored into the web UI. Their versions and licence files are
#: read from the shipped tree where it carries them.
_VENDORED = (
    {
        "name": "3Dmol.js",
        "license": "BSD-3-Clause",
        "path": "3Dmol-min.js",
        "used_for": "molecule viewer",
    },
    {
        "name": "Ketcher",
        "license": "Apache-2.0",
        "path": "ketcher",
        "used_for": "structure editor",
    },
)
#: The workbench's runtime packages (bundled into the committed build).
_FRONTEND = (
    {"name": "Preact", "license": "MIT", "used_for": "workbench UI"},
    {"name": "@preact/signals", "license": "MIT", "used_for": "workbench UI"},
    {"name": "KaTeX", "license": "MIT", "used_for": "math in Markdown files"},
    # H-97: loaded as its own chunk when a genome file opens. It bundles
    # DOMPurify (Apache-2.0 / MPL-2.0) and pako (MIT AND Zlib).
    {"name": "igv.js", "license": "MIT", "used_for": "genome browser"},
)


def _first_line(path: Path) -> str:
    try:
        for line in path.read_text("utf-8", errors="replace").splitlines():
            if line.strip():
                return line.strip()[:120]
    except OSError:
        return ""
    return ""


def third_party(skills_dir: Path | str | None = None) -> list[dict[str, Any]]:
    """Every third-party component this build ships, with its licence."""

    rows: list[dict[str, Any]] = []
    for item in _VENDORED:
        target = _WEBUI_VENDOR / item["path"]
        if not target.exists():
            continue
        version = ""
        if target.is_dir():
            version = _first_line(target / "VERSION")
        rows.append({**item, "kind": "web", "version": version})
    rows.extend({**item, "kind": "web", "version": ""} for item in _FRONTEND)
    if skills_dir:
        base = Path(skills_dir)
        for root in sorted(p for p in base.iterdir() if p.is_dir()):
            licence_file = root / "LICENSE"
            upstream = root / "UPSTREAM.json"
            manifest = root / "MANIFEST.json"
            # R6-LEAD-5: `exists()` raises for a directory that cannot be
            # entered (to Python 3.13). Nothing of it can be listed here.
            has_licence = bool(entry_exists(licence_file))
            if not (has_licence or entry_exists(upstream) or entry_exists(manifest)):
                continue
            source = ""
            for meta_path in (upstream, manifest):
                try:
                    meta = json.loads(meta_path.read_text("utf-8"))
                except (OSError, ValueError):
                    continue
                origin = meta.get("upstream") if isinstance(meta, dict) else None
                origin = origin if isinstance(origin, dict) else meta
                if isinstance(origin, dict):
                    repo = (
                        origin.get("repository")
                        or origin.get("repo")
                        or origin.get("url")
                    )
                    commit = origin.get("commit") or origin.get("revision") or ""
                    if repo:
                        source = f"{repo}@{str(commit)[:12]}" if commit else str(repo)
                        break
            rows.append(
                {
                    "name": root.name,
                    "kind": "skill",
                    "license": _first_line(licence_file) if has_licence else "",
                    "source": source,
                    "used_for": "bundled skill",
                    "version": "",
                }
            )
    return rows


__all__ = [
    "INTENTS",
    "RESTRICTED_VALUES",
    "confirmed_documents",
    "document_digest",
    "gate",
    "kernel_refusals",
    "restricted_skills",
    "set_confirmed",
    "set_use_intent",
    "skill_restriction",
    "third_party",
    "use_intent",
]
