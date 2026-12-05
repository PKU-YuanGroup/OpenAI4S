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

``restricted`` was the one value that restricted: ``commercial_use: no`` and
``commercial_use: non-commercial`` declared nothing. They restrict now, in
any case and quoted or not; any other value still declares nothing.

Offline: nothing here is loaded into a kernel or dials out.
"""

from __future__ import annotations

import random
from pathlib import Path

import pytest

from openai4s import licensing
from openai4s.config import Config, LLMConfig
from openai4s.host.skills import SkillService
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
    "a no": _document("commercial_use: no\n"),
    "a No, quoted": _document('commercial_use: "No"\n'),
    "non-commercial": _document("commercial_use: non-commercial\n"),
    "Non-Commercial, then a comment": _document(
        "commercial_use: Non-Commercial  # CC BY-NC\n"
    ),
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
    "a yes": _document("commercial_use: yes\n"),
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


#: The parts a declaration is put together from, each with whether it lets
#: the declaration through. The verdicts are written out by hand from what
#: the loader's frontmatter reader documents (a small YAML subset: fences,
#: top-level keys in any case, inline comments, block scalars), not worked
#: out by that reader. The review of R6 found the expectation here computed
#: by a copy of the code under test, which agreed with the gate whatever the
#: two read. A document declares the restriction exactly when every part does.
OPENERS = [
    ("---\n", True),
    ("--- # meta\n", True),  # a comment on the fence line
    ("---  \n", True),  # spaces after the fence
    ("----\n", True),  # a fence, then a "-" line that is no key
    ("---\u2028", True),  # a line separator ends the fence line
    ("\ufeff---\n", True),  # the gate skips a byte-order mark
    ("---", True),  # the block starts right after the three dashes
    ("", False),  # no frontmatter
    ("\n---\n", False),  # a fence that is not the first line
]
#: Each is ignored or overridden: the declaration comes after it.
BEFORE = [
    "",
    "name: x\n",
    "notes: |\n  commercial_use: restricted\n",
    "metadata:\n  commercial_use: restricted\n",
    "commercial_use: yes\n",
]
KEYS = [
    ("commercial_use", True),
    ("Commercial_Use", True),
    ("COMMERCIAL_USE", True),
    ("commercial-use", False),  # another key
    ("commercial_use_note", False),
    (" commercial_use", False),  # indented: nested, not top level
    ("#commercial_use", False),  # a comment
]
JOINS = [
    (": ", True),
    (":", True),
    (" : ", True),
    (":\t", True),
    (": >-\n  ", True),  # folded block scalar
    (": |\n    ", True),  # literal block scalar
    (": >\n\n  ", True),  # folded, after a blank line
    (" = ", False),  # no colon: no key
]
#: Values read alike inline and in a block scalar.
VALUES = [
    ("restricted", True),
    ("Restricted", True),  # in any case
    ('"restricted"', True),  # without its quotes
    ("'restricted'", True),
    ('"restricted "', True),
    ("'restricted\"", True),  # without its quotes, whichever they are
    ("restricted#x", False),  # "#" with no space before it is no comment
    ("unrestricted", False),
    ("", False),
    ("no", True),
    ("NO", True),
    ("'no'", True),
    ("non-commercial", True),
    ('"Non-Commercial"', True),
    ("yes", False),
]
AFTER = [
    ("\n", True),
    ("\ncommercial_use: unrestricted\n", False),  # a later value wins
    ("\nlicense: CC-BY-NC-4.0\n", True),
]
CLOSERS = [
    ("---\n", True),
    ("--- # end\n", True),
    ("---x\n", True),  # text after the closing fence
    ("---", True),  # the body starts right after the three dashes
    ("", False),  # the block never closes
]
#: Values whose reading depends on the scalar's style, one row each.
STYLED = [
    # Inline, `#` after a space starts a comment; in a block scalar it is text.
    ("restricted # why", ": ", True),
    ("restricted # why", ": >-\n  ", False),
    ("restricted # why", ": |\n    ", False),
    ('"restricted" # why', ": ", True),
    ('"restricted" # why', ": >-\n  ", False),
    ('"restricted" # why', ": |\n    ", False),
    # Inline, an indented line after the value is not read on; in a block
    # scalar it is part of it ("restricted and more").
    ("restricted\n  and more", ": ", True),
    ("restricted\n  and more", ": >-\n  ", False),
    ("restricted\n  and more", ": |\n    ", False),
]


def test_each_combination_of_parts_declares_what_its_parts_say():
    """Not twenty spellings: combinations of the parts they are made of."""

    rng = random.Random(20261203)
    declared = 0
    for _ in range(4000):
        parts = [
            rng.choice(OPENERS),
            (rng.choice(BEFORE), True),
            rng.choice(KEYS),
            rng.choice(JOINS),
            rng.choice(VALUES),
            rng.choice(AFTER),
            rng.choice(CLOSERS),
        ]
        # A body line that would declare it, were it read as frontmatter.
        text = "".join(part for part, _ok in parts) + "commercial_use: restricted\n"
        expected = all(ok for _part, ok in parts)
        declared += expected
        found = licensing.skill_restriction(UNUSED, text) is not None
        assert found is expected, repr(text)

    # Both answers occur often: the comparison above is not vacuous.
    assert 250 < declared < 3750, declared


@pytest.mark.parametrize(("value", "join", "expected"), STYLED)
def test_a_comment_or_a_further_line_is_read_as_the_scalar_style_says(
    value, join, expected
):
    text = "---\ncommercial_use" + join + value + "\n---\n" + BODY

    assert (licensing.skill_restriction(UNUSED, text) is not None) is expected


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
    licensing.set_confirmed(
        store,
        "weights-nc",
        licensing.document_digest(RESTRICTED["inline comment"]),
        True,
    )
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
