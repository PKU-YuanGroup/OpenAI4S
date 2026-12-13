# Native tools

The JSON tools the model can call directly, as provider-native tool calls. They are the control plane: discovery, files, permissions, workflow state and calls to outside services, each one a single structured request that the Host validates against the schema shown on the tool's page.

## Tools and cells

In one step the model makes tool calls or runs one cell. When a response contains both, the tool calls are carried out and the cell is not.

Many tools are the same Host operation a cell reaches through `host`: the [`web_fetch`](std:tools.web_fetch) tool and [`host.web_fetch`](std:host.web_fetch), [`save_artifact`](std:tools.save_artifact) and [`host.save_artifact`](std:host.save_artifact). A tool page links to its `host` counterpart where there is one. Use a tool for one bounded step; use a cell when the step is part of a computation, or when its result feeds straight into more code.

## Groups

A session does not begin with every tool in the model's tool list. The groups marked always available are offered from the first turn. Each of the others is added when the conversation mentions one of the group's keywords, or when the model calls [`search_capabilities`](std:tools.search_capabilities) with a query that matches it. A group that has been added stays for the rest of the session.

## Reading a tool page

- **Behaviour** says whether the tool only reads or changes state, whether a call passes through the permission gate (where a rule allows it, denies it, or asks the user), and whether it uses the network or writes workspace files.
- **Side-effect class** is one of `read_only`, `workspace_write`, `runtime_mutation`, `external_write` and `high_risk`. The Host records it with every call.
- **Parameters** is the JSON Schema the provider is given. An argument the schema does not name is rejected.

## Tools that are not listed

Two tools belong to the engine and are not in the registry this chapter is read from: `finalize_response`, which ends a run, and `run_cell`, which the engine offers to models that call a tool where others write a fenced cell. Tools a session defines with [`define_dynamic_tool`](std:tools.define_dynamic_tool), and tools that come from MCP connectors, exist per session and are not listed either.
