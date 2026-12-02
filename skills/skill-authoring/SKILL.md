---
name: skill-authoring
title: Skill and specialist authoring
description: Turn a workflow into a personal Skill (SKILL.md plus optional kernel.py) by draft then publish, or draft a specialist. Load when the user asks to save something as a skill or create a specialist.
origin: openai4s
category: platform
capabilities:
  network:
    mode: none
---

# Authoring a Skill or a specialist for the user

A Skill is a **recipe of code**: a `SKILL.md` whose body tells a future agent
what to do and shows runnable code, plus an optional `kernel.py` of helper
functions that recipe imports. You write it for the user with the Host
authoring API, which keeps it a `draft` until you publish it as `personal`.
Every write asks the user for approval; that is expected, not an error.

## 1. Agree on what to capture

Before writing anything, settle with the user, in a sentence each:

- **Name**: lowercase words joined by hyphens (`plate-reader-qc`). It must not
  be a bundled Skill's name; check with `search_skills` or
  `host.skills.list()` first.
- **When to use it**: the one-line `description` a future agent reads to decide
  whether to load it. Start with what it does, end with "Load when ...".
- **Inputs and outputs**: file formats, columns, units, what it writes.
- **Steps that worked** in this conversation, in order, with the code that ran.

Leave out anything specific to this one dataset (paths, sample ids, values) and
anything secret: no keys, tokens, passwords or account names in a recipe.

## 2. Write the recipe as a draft

```python
recipe = """---
name: plate-reader-qc
title: Plate reader QC
description: Flag failed wells in a 96-well plate-reader export and plot the plate. Load when a task brings plate-reader CSV exports.
origin: draft
capabilities:
  network:
    mode: none
---

# Plate reader QC

1. Read the export with pandas; the first column is the well id.
2. Call `flag_wells(frame, z=3.0)` from the sidecar and save `qc.csv`.

    import importlib
    qc = importlib.import_module("plate-reader-qc.kernel")
    flagged = qc.flag_wells(frame, z=3.0)
"""
result = host.skills.edit("plate-reader-qc", "SKILL.md", recipe)
print(result)
```

`capabilities.network.mode` is required: `none` when the helpers never reach
the network, `host_only` with a `domains` list when they call
`host.web_fetch`/`host.web_search` for named hosts. A recipe that needs raw
network access cannot be loaded in this version.

## 3. Add helper code only when it earns its place

```python
helpers = '''
def flag_wells(frame, z=3.0):
    """Mark wells whose signal is more than z standard deviations out."""
    values = frame.iloc[:, 1]
    mean, spread = values.mean(), values.std()
    out = frame.copy()
    out["flagged"] = (values - mean).abs() > z * spread
    return out
'''
gate = host.skills.edit("plate-reader-qc", "kernel.py", helpers)
print(gate.get("sidecar_gate"))
```

The result carries `sidecar_gate`; if it is not `{"ok": True}`, fix the code
and write it again. The gate only proves the file compiles, so also import it
once in a cell and call it on a small example before publishing.

## 4. Check, then publish

```python
print(host.skills.read("plate-reader-qc", "SKILL.md")[:400])
print(host.skills.publish("plate-reader-qc"))
print(host.skills.status("plate-reader-qc"))
```

Publishing promotes the draft to `personal`: it is offered in every project,
listed under **Mine** in Settings → Skills, versioned (the user can roll it
back there), and editable from that page. Tell the user its name and where to
find it. To change it later, edit and publish again; earlier versions stay in
its history.

## Specialists

There is no Host call that creates a specialist; the user adds one in
Settings → Specialists → New specialist. Draft the fields for them and say so:

- **Name** and a one-sentence **description** of what it is for.
- **System prompt**: its role, what it must never do, what it hands back.
- **Skills** and **connectors** it may use (only what the role needs).

Give the draft as a short list the user can copy field by field, and do not
claim the specialist exists until they have saved it.
