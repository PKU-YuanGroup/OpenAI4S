# Remote Compute Modal Provider Skill

A progressive-disclosure runbook for Modal Sandboxes, sitting on top of a **trusted compute-provider boundary** the Host recognizes. [`provider.py`](provider.py) is not a `kernel.py` sidecar: it is provider implementation code, loaded by the confined compute-provider helper, and [`provider.json`](provider.json) declares the narrow environment and egress surface that helper gets.

The files being here is what makes `byoc:modal` discoverable in a compatible OpenAI4S composition. It says nothing about whether a job will actually run: that needs the `modal` Python package in the interpreter the daemon runs and a Modal token pair (`MODAL_TOKEN_ID`, `MODAL_TOKEN_SECRET`), saved in Settings → Compute or set in the daemon's environment. Submitting a job stays permission-gated and spends the user's Modal credit.

**Not exercised against the live Modal service.** The provider was written from Modal's public SDK reference and is tested offline against a stand-in `modal` module ([`tests/test_compute_modal.py`](../../tests/test_compute_modal.py)). The SDK calls it relies on are listed at the top of [`provider.py`](provider.py). They were checked against the real `modal` 1.7.0 package: every call and keyword exists, and a made-up token is refused by the live service and reported as `unauthorized`. That check found one call the stand-in had accepted and the SDK has deprecated (listing sandboxes with no `app_id`), now fixed. No sandbox has been created on a live account, so a maintainer with one should still run a job.

## Install

A Skill is a directory of files, so installing one is copying that directory
somewhere an agent looks. With Node 18+ and `git` on `PATH` (npm resolves a
`github:` spec through it), and nothing cloned:

```bash
npx github:PKU-YuanGroup/OpenAI4S install remote-compute-modal --target claude
```

`--target claude` writes to `~/.claude/skills`, `claude-project` to
`./.claude/skills`, `openai4s` to `<data_dir>/user-skills`, and `--dir <path>`
to anywhere you name. The resolved absolute path is printed before anything is
written there, and `--dry-run` stops at that plan. A reinstall refuses to
overwrite a copy you have edited or one it did not install, and `uninstall`
removes only the files it wrote. npm 0.3.0 does not include this recipe. Use the
GitHub installation command above.

Without Node, take the directory itself — and turn it into a `.zip` if an upload
field wants one. The tarball is the whole repository (over 100 MB), and the pipe
is a POSIX shell recipe (macOS, Linux, WSL) that extracts only this directory:

```bash
curl -L https://codeload.github.com/PKU-YuanGroup/OpenAI4S/tar.gz/refs/heads/main \
  | tar -xz --strip-components=2 OpenAI4S-main/skills/remote-compute-modal
python3 -m zipfile -c remote-compute-modal.zip remote-compute-modal
```

The click-through form of that same download is the
[repository zip](https://github.com/PKU-YuanGroup/OpenAI4S/archive/main.zip),
which is also the route to take on Windows: extract it and copy
`skills/remote-compute-modal/` out
(`unzip main.zip 'OpenAI4S-main/skills/remote-compute-modal/*'` unpacks only
that directory). If you already run OpenAI4S there is nothing to install — the
wheel ships every bundled Skill, and a bundled Skill takes precedence over a
same-named copy in `<data_dir>/user-skills`. Targets, provenance, and what the
installer refuses to do:
[`tools/skills-installer/`](../../tools/skills-installer/README.md).

## Files

| File | Responsibility |
| --- | --- |
| [`SKILL.md`](SKILL.md) | The runbook: what the user must set up first, the `provider_params` keys (`timeout`, `gpu`, `cpu`, `memory`, `image`, `add_python`) and why `timeout` should always be given, the `host.compute` create → submit → poll `.result()` → harvest flow, what each error kind means, and warm reuse ending in `close()`. |
| [`provider.json`](provider.json) | The trusted manifest for provider ID `modal`. It declares exactly two secret inputs, `MODAL_TOKEN_ID` and `MODAL_TOKEN_SECRET`; the helper needs Python with the `modal` package; the declared control host is `api.modal.com`; at most eight jobs run concurrently. |
| [`provider.py`](provider.py) | The trusted implementation and the only file that imports the Modal SDK, inside `import_and_patch` after both environment scrubs. The token arrives over the helper's credential channel and goes straight to `modal.Client.from_credentials`; the environment is never read for it. A missing package or a missing half of the token fails loudly with a structured kind. `create_sandbox` makes a Modal Sandbox under the `openai4s` App whose main process only sleeps, with the requested image, GPU, CPU, memory and lifetime, and with the caller's tags plus the install-id owner tag merged last; unknown `provider_params` keys are refused. Ownership is read back from the sandbox's tags, listing filters on the owner tag, terminate is idempotent, whether a sandbox has ended is read from its exit status, exec streams bytes both ways, Modal's exceptions map onto structured error kinds, and `ak-`/`as-` token shapes are scrubbed from tails. |
