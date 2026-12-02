/**
 * G-55: a Cell is named by its own title -- the model's description, or its
 * leading comment -- in the Action Timeline and the Notebook, never by its
 * first line of code ("import pandas as pd" eighteen times over).
 */

import { beforeEach, describe, expect, it } from "vitest";
import { cells, liveCells } from "../../stores/notebook";
import { resetStoreFields } from "../../stores/signal-field";
import { timelineGroupTitle } from "./island";
import { cellOwnTitle, timelineCellTitle } from "./model";

beforeEach(() => {
  resetStoreFields();
});

describe("cellOwnTitle", () => {
  it("is the model's description or a leading comment, never the generated title", () => {
    expect(cellOwnTitle("Check control edge effects and outliers")).toBe("Check control edge effects and outliers");
    expect(cellOwnTitle("  检查对照的边缘效应  ")).toBe("检查对照的边缘效应");
    expect(cellOwnTitle("Running analysis · cell 12")).toBe("");
    expect(cellOwnTitle("")).toBe("");
    expect(cellOwnTitle(null)).toBe("");
  });

  it("is nothing where the code already opens with it as a comment (the Notebook)", () => {
    expect(cellOwnTitle("Load the plates", "# Load the plates\nimport pandas as pd")).toBe("");
    expect(cellOwnTitle("QC", "# ---------- QC ----------\nqc()")).toBe("");
    expect(cellOwnTitle("Load the plates", "import pandas as pd")).toBe("Load the plates");
  });
});

describe("timelineCellTitle", () => {
  const group = {
    kind: "code",
    title: "import pandas as pd",
    attempts: [{ producing_cell_id: "c-1" }, { producing_cell_id: "c-2" }],
  };

  it("labels a Cell's row with the latest attempt's own title", () => {
    const titles: Record<string, string> = { "c-1": "First try", "c-2": "Fit the growth curves" };
    expect(timelineCellTitle(group, (id) => titles[id])).toBe("Fit the growth curves");
    expect(timelineCellTitle(group, (id) => (id === "c-1" ? "First try" : "Running analysis · cell 2"))).toBe("First try");
  });

  it("leaves other rows, and Cells with no title, to the server's title", () => {
    expect(timelineCellTitle(group, () => undefined)).toBe("");
    expect(timelineCellTitle({ ...group, kind: "native_tools" }, () => "Anything")).toBe("");
  });
});

describe("the Action Timeline row", () => {
  it("is named by the Cell's title from the Notebook, not its first line of code", () => {
    cells.value = [{ producing_cell_id: "c-1", cell_index: 1, source: "import pandas as pd", title: "Load the three plates" }];
    const row = { kind: "execution", title: "import pandas as pd", attempts: [{ producing_cell_id: "c-1" }] };
    expect(timelineGroupTitle(row)).toBe("Load the three plates");
    // A live Cell's title counts too.
    cells.value = [];
    liveCells.value = [{ producing_cell_id: "c-1", title: "Load the three plates", live: true }];
    expect(timelineGroupTitle(row)).toBe("Load the three plates");
    // No title of its own: the server's label stays.
    liveCells.value = [{ producing_cell_id: "c-1", title: "Running analysis · cell 1", live: true }];
    expect(timelineGroupTitle(row)).toBe("import pandas as pd");
  });
});
