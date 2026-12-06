"""A literal permission pattern names its one text, and no text names nothing.

``literal_permission_pattern`` writes a command as a rule pattern that
matches that command alone. For the empty text it returned ``""``, and
``perm_match`` reads an empty pattern as ``*``: an "exact command" rule for
nothing allowed every command. The one caller refuses an empty command
first, so the rule was never written; the helper is exported, and its answer
was the widest rule there is.

Now the helper refuses the empty text, and for every other text the pattern
matches that text (and its own bracketed spelling) and nothing else.
"""

from __future__ import annotations

import itertools

import pytest

from openai4s.storage.permissions import literal_permission_pattern, perm_match


def test_the_empty_text_has_no_literal_pattern():
    with pytest.raises(ValueError):
        literal_permission_pattern("")


def test_a_literal_pattern_never_reads_as_every_command():
    for text in (" ", "*", "?", "[", "[*]", "a *"):
        pattern = literal_permission_pattern(text)
        assert pattern not in ("", "*")
        assert not perm_match("rm -rf ~", pattern)


def test_every_short_text_is_matched_by_its_pattern_alone():
    """P (exhaustive): every text of one to three characters over
    ``a * ? [ ] ! - space`` (584 texts), against every text of up to three
    (585). The pattern matches the text and, by ``perm_match``'s equality
    shortcut, its own spelling; nothing else."""

    alphabet = "a*?[]!- "
    texts = [
        "".join(letters)
        for length in range(4)
        for letters in itertools.product(alphabet, repeat=length)
    ]
    checked = 0
    for text in texts[1:]:
        pattern = literal_permission_pattern(text)
        assert perm_match(text, pattern), (text, pattern)
        for other in texts:
            if perm_match(other, pattern):
                assert other in (text, pattern), (text, pattern, other)
            checked += 1
    assert checked == (len(texts) - 1) * len(texts)
