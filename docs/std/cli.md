# The openai4s command

Everything a person runs from a terminal: starting and stopping the daemon, a one-off run without the web UI, first-time setup, diagnostics, and the commands for sharing, clusters, accounts and the lab.

## Starting out

```bash
openai4s init        # choose a provider and store its key
openai4s doctor      # check the install: model, runtime, sandbox, disk
openai4s serve       # start the daemon and open the web UI
```

`openai4s serve` listens on `127.0.0.1:8760` unless told otherwise and runs until Ctrl-C or `openai4s stop`. `openai4s run "<task>"` runs one task in the terminal instead, with no daemon.

## Conventions

- `openai4s <command> --help` prints the text each command page here is generated from. `openai4s --help` lists the commands in the same three groups as this chapter.
- The command speaks English or Chinese. `OPENAI4S_LANG=zh` or `OPENAI4S_LANG=en` chooses; without it the locale (`LC_ALL`, `LC_MESSAGES`, `LANG`) decides.
- Sessions, settings and logs live in the data directory, `~/.openai4s` unless [`OPENAI4S_DATA_DIR`](std:config) names another. Two instances that share a data directory share their sessions, so a second instance needs its own.
