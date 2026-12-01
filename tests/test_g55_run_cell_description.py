"""G-55: every step has a title a person can read.

``run_cell`` took only ``language`` and ``code``, so a cell's title depended on
the model happening to write a leading comment: cards read "Running analysis ·
cell 12" and eighteen Action Timeline rows read "import pandas as pd". The
call now takes an optional ``description`` that becomes the cell's title in
the one field every surface reads (its leading comment), and the prompt asks
for a title on every cell.
"""

from __future__ import annotations

from openai4s.agent.actions import (
    CELL_DESCRIPTION_MAX_CHARS,
    CodeCell,
    NativeToolCall,
    route_action,
    run_cell_tool_spec,
    titled_cell_code,
)
from openai4s.agent.loop import SYSTEM_PROMPT
from openai4s.server import action_timeline
from openai4s.server.cell_run import activity_title
from openai4s.server.gateway import _GATEWAY_PROMPT_EXTRA


def _run_cell(**arguments) -> NativeToolCall:
    return NativeToolCall(
        id="call-1",
        wire_id="call-1",
        name="run_cell",
        ordinal=0,
        raw_arguments="{}",
        arguments=arguments,
    )


def test_the_schema_offers_an_optional_description():
    schema = run_cell_tool_spec().input_schema
    assert "description" in schema["properties"]
    assert schema["properties"]["description"]["type"] == "string"
    assert schema["required"] == ["code"]
    assert "imperative sentence" in schema["properties"]["description"]["description"]


def test_a_description_becomes_the_cells_title_everywhere():
    action = route_action(
        "",
        [
            _run_cell(
                language="python",
                code="import pandas as pd\ndf = pd.read_csv('plate1.csv')",
                description="Load the plate reads and check the columns",
            )
        ],
        run_cell_offered=True,
    )

    assert isinstance(action, CodeCell)
    first, rest = action.code.split("\n", 1)
    assert first == "# Load the plate reads and check the columns"
    assert rest == "import pandas as pd\ndf = pd.read_csv('plate1.csv')"
    # The step card / Notebook title (live and reopened) ...
    assert activity_title(action.code, 12) == (
        "Load the plate reads and check the columns"
    )
    # ... and the Action Timeline label read the same comment.
    group = {"kind": "code"}
    events = [
        {
            "type": "proposed",
            "arguments": {"language": action.language, "code": action.code},
        }
    ]
    assert action_timeline._title(group, events) == (
        "Load the plate reads and check the columns"
    )


def test_without_a_description_the_code_is_unchanged():
    code = "import pandas as pd"
    action = route_action("", [_run_cell(code=code)], run_cell_offered=True)
    assert isinstance(action, CodeCell)
    assert action.code == code
    assert activity_title(code, 12) == "Running analysis · cell 12"


def test_a_description_is_normalised_and_never_doubled():
    assert titled_cell_code("x = 1", "  Fit\nthe   model  ") == "# Fit the model\nx = 1"
    assert titled_cell_code("x = 1", "# Fit") == "# Fit\nx = 1"
    assert titled_cell_code("# Fit\nx = 1", "Fit") == "# Fit\nx = 1"
    assert titled_cell_code("x = 1", "   ") == "x = 1"
    assert titled_cell_code("x = 1", 42) == "x = 1"
    long = titled_cell_code("x = 1", "w" * 500).split("\n", 1)[0]
    assert len(long) == len("# ") + CELL_DESCRIPTION_MAX_CHARS
    assert long.endswith("…")
    # R comments are `#` too.
    action = route_action(
        "",
        [_run_cell(language="r", code="summary(df)", description="Summarise")],
        run_cell_offered=True,
    )
    assert isinstance(action, CodeCell)
    assert action.language == "r"
    assert action.code == "# Summarise\nsummary(df)"


def test_the_prompt_asks_for_a_title_on_every_cell():
    web = SYSTEM_PROMPT + _GATEWAY_PROMPT_EXTRA
    for prompt in (SYSTEM_PROMPT, web):
        assert "Start EVERY cell with a one-line `# comment`" in prompt
        assert "one short imperative sentence" in prompt
        assert "as `description` instead" in prompt
    assert "gerund comment" not in _GATEWAY_PROMPT_EXTRA
