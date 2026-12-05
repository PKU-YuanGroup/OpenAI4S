"""R2-2: a main table whose row does not fit its columns is refused at once.

A real completion gave the row ``["Treated", "8", "8", "6.125", "0.604"]``
under four columns. The answer body cut the row to four cells, so the table
showed the group's mean in its SD column. Nothing said so: an automatic
review found it afterwards, and a repair turn of four more model calls fixed
one repeated cell. The completion is now refused with the row named, and the
model corrects it in the same step.
"""

from __future__ import annotations

from openai4s.agent.finalize import validate_finalize_arguments
from openai4s.host.completion import CompletionService, main_table_shape_error

COLUMNS = ["Group", "n", "Mean", "SD"]
GOOD = ["Control", "8", "4.350", "0.411"]
REPEATED = ["Treated", "8", "8", "6.125", "0.604"]


def _submit(table: dict) -> dict:
    return CompletionService().submit(
        {
            "output": {"summary": "Treated is higher.", "main_table": table},
            "completion_bullets": ["Computed the group means"],
        }
    )


def test_submit_output_refuses_a_row_with_a_cell_too_many() -> None:
    answer = _submit({"columns": COLUMNS, "rows": [GOOD, REPEATED]})

    assert "main_table row 2 has 5 cells" in answer["error"]
    assert "4 columns (Group, n, Mean, SD)" in answer["error"]
    assert "host.submit_output again" in answer["error"]


def test_finalize_response_refuses_the_same_row() -> None:
    error = validate_finalize_arguments(
        {
            "summary": "Treated is higher.",
            "completion_bullets": ["Computed the group means"],
            "main_table": {"columns": COLUMNS, "rows": [GOOD, REPEATED]},
        }
    )

    assert error is not None and "main_table row 2 has 5 cells" in error


def test_a_short_row_and_a_row_that_is_not_a_list_are_named_too() -> None:
    short = main_table_shape_error({"columns": COLUMNS, "rows": [GOOD, ["Treated"]]})
    assert short is not None and "row 2 has 1 cell but" in short

    keyed = main_table_shape_error(
        {"columns": COLUMNS, "rows": [GOOD, {"Group": "Treated", "n": 8}]}
    )
    assert keyed is not None and "row 2 is not a list of cells" in keyed


def test_the_first_row_is_the_header_when_no_columns_are_given() -> None:
    # As the answer body reads it: rows[0] names the columns.
    error = main_table_shape_error({"rows": [COLUMNS, GOOD, REPEATED]})
    assert error is not None and "row 3 has 5 cells" in error
    assert main_table_shape_error({"rows": [COLUMNS, GOOD]}) is None


def test_a_table_that_fits_and_a_table_from_a_file_pass() -> None:
    assert _submit({"columns": COLUMNS, "rows": [GOOD, GOOD]}) == {"status": "ok"}
    assert _submit({"path": "results.csv"}) == {"status": "ok"}
    assert main_table_shape_error(None) is None
    assert main_table_shape_error({"columns": COLUMNS, "rows": []}) is None
    assert (
        validate_finalize_arguments(
            {
                "summary": "x",
                "completion_bullets": ["Computed x"],
                "main_table": {"columns": COLUMNS, "rows": [GOOD]},
            }
        )
        is None
    )
