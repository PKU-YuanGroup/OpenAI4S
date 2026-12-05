"""R3-CMP-3: a past-tense bullet written with a Unicode hyphen is not refused.

R2-1 stopped refusing "Re-ran the stats" -- a hyphenated irregular past --
because each refusal costs a whole model call. It read only the ASCII
hyphen-minus. Some models write compound words with U+2011 (non-breaking
hyphen) or U+2010 (hyphen): "Re‑ran the stats" was still refused as "must
start with a past-tense verb", the same send-back R2-1 was there to stop.
"""

from __future__ import annotations

import pytest

from openai4s.host.completion import first_english_word, validate_completion_bullets


@pytest.mark.parametrize("hyphen", ["‑", "‐"])
@pytest.mark.parametrize(
    "bullet",
    ["Re{h}ran the stats", "Re{h}wrote the loader", "Re{h}fit the model"],
)
def test_a_unicode_hyphen_reads_as_the_ascii_one(hyphen, bullet):
    text = bullet.format(h=hyphen)

    assert validate_completion_bullets([text]) is None
    assert first_english_word(text) == bullet.format(h="-").split()[0].lower()


@pytest.mark.parametrize("hyphen", ["‑", "‐"])
def test_a_base_form_stays_refused_whatever_the_hyphen(hyphen):
    error = validate_completion_bullets([f"Re{hyphen}run the stats"])

    assert error is not None and "past-tense verb" in error
