"""R6-REV-1: a Skill's licence restriction is read the way the loader reads frontmatter.

The licence gate had a reader of its own for the frontmatter of a ``SKILL.md``,
and it was stricter than the loader's: a bare ``---`` line to open and to
close the block, the key in one spelling with nothing between it and the
colon, and the value taken whole. The loader reads a small YAML subset. So
there were ordinary ways to write ``commercial_use: restricted`` that the
loader read as exactly that and the gate read as nothing:

    commercial_use: restricted  # the weights are CC BY-NC
    commercial_use: "restricted" # the weights are CC BY-NC
    Commercial_Use: restricted
    commercial_use : restricted
    commercial_use: >-
      restricted

and a comment on either fence line, or a line separator after the opening
fence. Each of those loaded under a commercial use intent with no licence
confirmed and with no notice, and Settings -> Licensing did not list the
Skill.

Now there is one reader: the gate takes the block as the loader parses it.
The value is compared without its quotes and in any case.

One document is read here and not by the loader: one that starts with a
byte-order mark. The loader takes no metadata from it at all, and the gate
took none either. The gate now skips the mark: a document saved by an editor
that writes one still declares what it declares.

What this does not do: ``restricted`` is still the one value that restricts.
``commercial_use: no`` declares nothing, as before.

Offline: nothing here is loaded into a kernel or dials out.
"""

from __future__ import annotations

import random
from pathlib import Path

import pytest

from openai4s import licensing
from openai4s.config import Config, LLMConfig
from openai4s.host.skills import SkillService
from openai4s.skills_loader.loader import _parse_frontmatter
from openai4s.store import get_store

HEAD = "name: weights-nc\ndescription: research-only weights\n"
BODY = "Load the weights and predict.\n"
UNUSED = Path("no-such-skill-directory")


def _document(declaration: str, opener: str = "---\n", closer: str = "---\n") -> str:
    return opener + HEAD + declaration + closer + BODY


#: Ways of writing the declaration. The loader reads each as ``restricted``,
#: but for the byte-order mark: from that document it reads no metadata.
RESTRICTED = {
    "plain": _document("commercial_use: restricted\n"),
    "inline comment": _document("commercial_use: restricted  # CC BY-NC weights\n"),
    "quoted": _document('commercial_use: "restricted"\n'),
    "single quoted": _document("commercial_use: 'restricted'\n"),
    "quoted, then a comment": _document('commercial_use: "restricted" # CC BY-NC\n'),
    "space inside the quotes": _document('commercial_use: "restricted "\n'),
    "key in another case": _document("Commercial_Use: restricted\n"),
    "key and value in capitals": _document("COMMERCIAL_USE: RESTRICTED\n"),
    "space before the colon": _document("commercial_use : restricted\n"),
    "no space after the colon": _document("commercial_use:restricted\n"),
    "tab after the colon": _document("commercial_use:\trestricted\n"),
    "folded block scalar": _document("commercial_use: >-\n  restricted\n"),
    "literal block scalar": _document("commercial_use: |\n  restricted\n"),
    "comment on the opening fence": _document(
        "commercial_use: restricted\n", opener="--- # metadata\n"
    ),
    "comment on the closing fence": _document(
        "commercial_use: restricted\n", closer="--- # end of metadata\n"
    ),
    "line separator after the opening fence": _document(
        "commercial_use: restricted\n", opener="---\u2028"
    ),
    "byte-order mark": "\ufeff" + _document("commercial_use: restricted\n"),
    "CRLF line ends": _document("commercial_use: restricted\n").replace("\n", "\r\n"),
    # What the loader reads leniently as a fence is read here as one too.
    "four dashes to open": _document("commercial_use: restricted\n", opener="----\n"),
    "text after the closing fence": _document(
        "commercial_use: restricted\n", closer="---8<---\n"
    ),
}

#: Documents that declare no restriction, to the loader and to the gate.
UNRESTRICTED = {
    "no such key": _document(""),
    "another value": _document("commercial_use: unrestricted\n"),
    "no value": _document("commercial_use:\n"),
    "a no": _document("commercial_use: no\n"),
    "nested under another key": _document("metadata:\n  commercial_use: restricted\n"),
    "inside another key's block": _document("notes: |\n  commercial_use: restricted\n"),
    "a comment line": _document("# commercial_use: restricted\n"),
    "a list item": _document("- commercial_use: restricted\n"),
    "said in the body": _document("") + "commercial_use: restricted\n",
    "no frontmatter": "commercial_use: restricted\n" + BODY,
    "the fence never closes": "---\n" + HEAD + "commercial_use: restricted\n" + BODY,
    "a later value wins": _document(
        "commercial_use: restricted\ncommercial_use: unrestricted\n"
    ),
}


@pytest.mark.parametrize("label", sorted(RESTRICTED))
def test_each_way_of_writing_it_declares_the_restriction(label):
    restriction = licensing.skill_restriction(UNUSED, RESTRICTED[label])

    assert restriction is not None, label
    assert restriction["note"] == "Its model or data licence restricts commercial use."


@pytest.mark.parametrize("label", sorted(UNRESTRICTED))
def test_what_the_loader_does_not_read_as_the_key_declares_nothing(label):
    assert licensing.skill_restriction(UNUSED, UNRESTRICTED[label]) is None, label


def _declares(text: str) -> bool:
    """The rule, stated once more: the loader's value for the key, unquoted."""

    meta, _body = _parse_frontmatter(text.lstrip("\ufeff"))
    value = str(meta.get("commercial_use", "")).strip().strip("'\"").strip()
    return value.lower() == "restricted"


def test_the_gate_and_the_loader_read_the_same_block():
    """Not twenty spellings: every combination of the parts they are made of."""

    openers = ["---\n", "--- # meta\n", "---  \n", "----\n", "---\u2028", "\ufeff---\n"]
    openers += ["", "\n---\n", "---"]
    before = ["", "name: x\n", "notes: |\n  commercial_use: restricted\n"]
    before += ["metadata:\n  commercial_use: restricted\n", "commercial_use: no\n"]
    keys = ["commercial_use", "Commercial_Use", "COMMERCIAL_USE", "commercial-use"]
    keys += ["commercial_use_note", " commercial_use", "#commercial_use"]
    joins = [": ", ":", " : ", ":\t", ": >-\n  ", ": |\n    ", ": >\n\n  ", " = "]
    values = ["restricted", "Restricted", '"restricted"', "'restricted'"]
    values += [
        "restricted # why",
        '"restricted" # why',
        '"restricted "',
        "restricted#x",
    ]
    values += ["unrestricted", "", "no", "restricted\n  and more", "'restricted\""]
    after = ["\n", "\ncommercial_use: unrestricted\n", "\nlicense: CC-BY-NC-4.0\n"]
    closers = ["---\n", "--- # end\n", "---x\n", "", "---"]
    rng = random.Random(20261203)
    declared = 0
    for _ in range(4000):
        text = (
            rng.choice(openers)
            + rng.choice(before)
            + rng.choice(keys)
            + rng.choice(joins)
            + rng.choice(values)
            + rng.choice(after)
            + rng.choice(closers)
            + "commercial_use: restricted\n"
        )
        expected = _declares(text)
        declared += expected
        found = licensing.skill_restriction(UNUSED, text) is not None
        assert found is expected, repr(text)

    # Both answers occur often: the comparison above is not vacuous.
    assert 250 < declared < 3750, declared


def test_the_note_and_the_licence_are_read_the_same_way():
    text = _document(
        "commercial_use: restricted\n"
        "commercial_use_note: >-\n"
        "  Model weights are released\n"
        "  for non-commercial research only.\n"
        'License: "CC-BY-NC-4.0"  # the weights, not this recipe\n'
    )

    assert licensing.skill_restriction(UNUSED, text) == {
        # Read as the two lines folded into one, not as the marker ">-".
        "note": "Model weights are released for non-commercial research only.",
        "license": "CC-BY-NC-4.0",
    }


@pytest.fixture
def service(tmp_path):
    root = tmp_path / "data" / "user-skills" / "weights-nc"
    root.mkdir(parents=True)
    (tmp_path / "skills").mkdir()
    config = Config(
        data_dir=tmp_path / "data",
        skills_dir=tmp_path / "skills",
        llm=LLMConfig(provider="deepseek", api_key="test-key"),
    )
    config.ensure_dirs()
    return SkillService(config), get_store(config.db_path), root / "SKILL.md"


def test_no_way_of_writing_it_is_loaded_under_a_commercial_intent(service):
    skills, store, document = service
    licensing.set_use_intent(store, "commercial")

    loaded = []
    for label, text in sorted(RESTRICTED.items()):
        document.write_bytes(text.encode("utf-8"))
        answer = skills.load("weights-nc")
        if "content" in answer or "Settings -> Licensing" not in answer["error"]:
            loaded.append(label)

    assert loaded == []


def test_each_way_of_writing_it_carries_the_notice_otherwise(service):
    skills, _store, document = service

    silent = []
    for label, text in sorted(RESTRICTED.items()):
        document.write_bytes(text.encode("utf-8"))
        answer = skills.load("weights-nc")
        if "content" not in answer or "license_notice" not in answer:
            silent.append(label)

    assert silent == []


def test_a_confirmed_licence_loads_it_with_the_notice(service):
    skills, store, document = service
    licensing.set_use_intent(store, "commercial")
    licensing.set_confirmed(store, "weights-nc", True)
    document.write_text(RESTRICTED["inline comment"], encoding="utf-8")

    answer = skills.load("weights-nc")

    assert answer["content"] == RESTRICTED["inline comment"]
    assert "restricts commercial use" in answer["license_notice"]


def test_an_unrestricted_skill_is_loaded_with_no_notice(service):
    skills, store, document = service
    licensing.set_use_intent(store, "commercial")

    for label, text in sorted(UNRESTRICTED.items()):
        document.write_bytes(text.encode("utf-8"))
        answer = skills.load("weights-nc")
        assert "content" in answer and "license_notice" not in answer, label
