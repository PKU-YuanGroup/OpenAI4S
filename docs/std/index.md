# The OpenAI4S Standard Library

The reference for what OpenAI4S gives a research session to work with: the `host` library a Python cell calls, the native JSON tools the model calls, the `openai4s` command, and the environment variables the package reads.

## Where each part runs

OpenAI4S drives a model with two kinds of action. In one step the model either makes native JSON tool calls, or writes one cell of Python or R that runs in a kernel whose state lasts for the whole session. Tool calls are the control plane: files, permissions, workflow state, outside services. Cells are where the computation happens, and a Python cell can call back into the daemon while it runs.

| Module | Called by | What it is |
|---|---|---|
| [`host`](std:host) | code in a Python cell | functions on the `host` object; each call is a synchronous request to the daemon |
| [`tools`](std:tools) | the model, as provider-native tool calls | one structured request each, validated against a JSON Schema |
| [`cli`](std:cli) | a person at a terminal | the `openai4s` command and its subcommands |
| [`config`](std:config) | the daemon and the command line, at start | `OPENAI4S_*` environment variables |

## A first cell

`host` is already in the cell's namespace. This cell does an analysis step with ordinary Python, registers the result as an artifact, asks a model for a summary, and finishes the task.

```python
import pandas as pd

counts = pd.read_csv("data/counts.csv")
top = counts.nlargest(20, "tpm")
top.to_csv("top20.csv", index=False)

host.save_artifact("top20.csv", description="The 20 most expressed genes")
summary = host.llm("Summarise this table in two sentences:\n" + top.to_string())
host.submit_output(
    {"top_genes": top["gene"].tolist(), "summary": summary},
    ["Ranked genes by TPM and saved the top 20 as top20.csv"],
)
```

## How this book is made

Every signature, description, parameter schema and command option in it is read from the package when the book is built. The examples and the Chinese text are written by hand; the build checks each example against the signature it calls and each translation against the English it was written from, and a test in the repository fails when either falls behind.

The version and commit a page was generated from are at the bottom of every page, and each item links to its definition in the source at that commit. Press `/` to search.
