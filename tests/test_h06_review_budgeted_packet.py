"""H-6: the review packet is allocated by budget, not a fixed last-8 at 700 chars.

Two real reviews failed on the cut itself: a ten-Cell probe was reported as
"B1/B2 execution record missing" (only the last eight Cells were sent), and a
fifteen-line statistics table arrived as its first five lines (stdout was cut
at 700 characters). Every Cell now gets one index line with its first and last
output line; the budget left goes to cited Cells first; whatever is cut is
named with the exact span.
"""

from __future__ import annotations

import json

from openai4s import review as review_mod


def _cell(index: int, stdout: str, *, turn: str = "this", **extra) -> dict:
    return {
        "cell_index": index,
        "turn": turn,
        "status": "ok",
        "source": f"step_{index}()",
        "stdout": stdout,
        "stderr": "",
        "error": "",
        **extra,
    }


def _packet(execution: list[dict], answer: str = "Done.") -> dict:
    raw = review_mod._bounded_packet(
        {
            "user_request": "Run the probe",
            "final_answer": answer,
            "execution": execution,
        }
    )
    assert len(raw) <= 60_000
    return json.loads(raw)


def test_every_cell_of_a_ten_cell_turn_reaches_the_reviewer():
    packet = _packet([_cell(i, f"B{i} done in {i}.0 s\n") for i in range(1, 11)])
    assert [entry["cell"] for entry in packet["execution_index"]] == list(range(1, 11))
    assert packet["execution_index"][0]["first"] == "B1 done in 1.0 s"
    assert [cell["cell_index"] for cell in packet["execution"]] == list(range(1, 11))
    assert packet["execution_overview"]["cells_index_only"] == 0


def test_a_fifteen_line_table_arrives_whole():
    table = "\n".join(
        f"row {row:02d}  mean={row * 1.5:.3f}  sd={row / 7:.4f}  n=1200  p=0.0{row:02d}"
        for row in range(1, 16)
    )
    assert len(table) > 700
    packet = _packet([_cell(1, table)])
    stdout = packet["execution"][0]["stdout"]
    assert stdout == table
    assert packet["execution_index"][0]["last"].startswith("row 15")


def test_long_outputs_keep_head_and_tail_and_name_the_cut_span():
    noisy = [
        _cell(
            i,
            f"cell {i} start\n" + ("x" * 20_000) + f"\nRESULT_{i} = {i * 3}\n",
            turn="earlier" if i <= 50 else "this",
        )
        for i in range(1, 61)
    ]
    packet = _packet(noisy, answer="The key number comes from cell 3.")
    index = {entry["cell"]: entry for entry in packet["execution_index"]}
    assert set(index) == set(range(1, 61))
    # Every index line carries the last output line, where results usually are.
    assert index[42]["last"] == "RESULT_42 = 126"
    detail = {cell["cell_index"]: cell for cell in packet["execution"]}
    # The cited earlier-turn Cell is detailed first, with its head and tail.
    assert detail[3]["cited"] is True
    assert detail[3]["stdout"].startswith("cell 3 start")
    assert detail[3]["stdout"].rstrip().endswith("RESULT_3 = 9")
    trimmed = packet["execution_overview"]["trimmed"]
    cut = next(item for item in trimmed if item["cell"] == 3)
    assert cut["field"] == "stdout"
    assert cut["chars"] == len(noisy[2]["stdout"])
    start, end = cut["omitted"]
    assert 0 < start < end < cut["chars"]
    assert f"chars {start}-{end} of {cut['chars']} omitted" in detail[3]["stdout"]
    # The rest of the budget went to the newest Cells, not a fixed eight.
    assert 60 in detail
    assert packet["execution_overview"]["cells_index_only"] == 60 - len(detail)
    assert "execution log" in packet["execution_overview"]["note"]


def test_thousands_of_cells_collapse_only_the_oldest_uncited_ones():
    cells = [
        _cell(i, f"line {i}\n", turn="earlier" if i <= 2_990 else "this")
        for i in range(1, 3_001)
    ]
    packet = _packet(cells, answer="See cell 7.")
    index = packet["execution_index"]
    ranges = [entry for entry in index if "cells" in entry]
    singles = {entry["cell"] for entry in index if "cell" in entry}
    assert ranges and ranges[0]["cells"].startswith("1-")
    assert sum(entry["count"] for entry in ranges) + len(singles) == 3_000
    assert 7 in singles
    assert set(range(2_991, 3_001)) <= singles
