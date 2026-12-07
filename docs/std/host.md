# The host library

`host` is the object every Python cell finds in its namespace. Each call on it is a synchronous request to the OpenAI4S daemon (the Host): the cell blocks, the Host does the work under the session's permissions and network policy, and the cell continues with the result.

## Calling convention

- `host` is already defined. A cell never imports or constructs it.
- A call blocks until the Host answers, and a cell can make any number of them, in loops and comprehensions as well as at the top level.
- A call the Host refuses or cannot complete raises `RuntimeError` in the cell, and the message starts with `host.<method> error:`. Statements earlier in the cell have already run.
- Arguments and results cross the boundary as JSON. A function that returns a record returns a `dict`; the types listed below are thin handles that hold an id and call back into the Host.
- R cells have no `host`. The R kernel is for analysis, and R and Python cells exchange data through files in the workspace.

## Control-plane names

Ten names exist only in a kernel started in control-plane mode, which is the mode OpenAI4S starts a session's Python kernel in: [`host.delegate`](std:host.delegate), [`host.collect`](std:host.collect), [`host.children`](std:host.children), [`host.send_message`](std:host.send_message), [`host.stop_child`](std:host.stop_child), [`host.delegation_stats`](std:host.delegation_stats), [`host.frames`](std:host.frames), [`host.query`](std:host.query), [`host.mcp`](std:host.mcp) and [`host.compute`](std:host.compute). A kernel started in analysis mode does not have them: the attribute is absent, so `hasattr(host, "delegate")` is false there rather than the call being refused.

## Finishing a task

A run is complete when a cell calls [`host.submit_output`](std:host.submit_output) with the result and one to four bullets saying what was done, or when the model makes a `finalize_response` tool call. Printing an answer, or simply stopping, is not completion.
