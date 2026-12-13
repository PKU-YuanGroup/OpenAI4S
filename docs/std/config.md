# Configuration

The environment variables OpenAI4S reads. All of them have working defaults; most installations set a model provider in the web UI and nothing here.

## How a value is found

- The process environment comes first. A `.env` file at the root of a source checkout is loaded at import and never overrides a variable that is already set. `OPENAI4S_SKIP_DOTENV=1` skips the file.
- For the model provider, its key, base URL and model, what **Settings → Models** or `openai4s init` saved in the settings database is used before any environment variable.
- A provider's key is looked up as its own variable (`OPENAI4S_CLAUDE_API_KEY`), then the generic one (`OPENAI4S_LLM_API_KEY`), then the name the provider's own tools use (`ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `ARK_API_KEY`, …).

## About the table

The table is a scan of the package source for every `OPENAI4S_*` name it reads, so it is complete but terse: it shows where each variable is read and the default when the code states one as a constant. A name ending in `_` is a prefix the code completes at run time, for example with a provider or scope name. What each variable means, and the values it accepts, is in the two files the last column links to: `docs/configuration.md` and `.env.example`. A variable with neither link is internal — set by the daemon for its own child processes, or read only by tests and tooling.
