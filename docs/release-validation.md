# Release validation

OpenAI4S treats the installable artifacts as a separate contract from the
source checkout. A passing source-tree test run is not sufficient: the wheel
must contain the Web workbench, R worker, compute templates, bundled Skills,
and conda environment specifications, and it must remain importable without
installing optional science packages.


## Signing state, and why macOS has no publishable path in this version

The signing evidence used to be four separate fields — `developer_id`,
`adhoc`, `identity_configured`, `notarized: null` — from which a reader had to
assemble the answer. It is now one named state per image, computed from
evidence and never from configuration (treating a configured
`OPENAI4S_MACOS_SIGNING_IDENTITY` as proof of a signature is the specific
mistake that once let an ad-hoc image pass the release gate as
Developer-ID-signed):

| State | Meaning | Publishable |
| --- | --- | --- |
| `verified` | Developer ID signature **and** completed notarization | yes |
| `not_notarized` | Developer ID signature, notarization not established | no |
| `preview` | ad-hoc signature — verifies happily, says nothing about who produced it | no |
| `not_configured` | no signature evidence, or none that could be read | no |

**`verified` is reachable only through `scripts/notarize_macos_dmg.sh`.**
`build_macos_dmg.sh` uses a Developer ID certificate when
`OPENAI4S_MACOS_SIGNING_IDENTITY` names one that is available in the keychain;
otherwise it falls back to an ad-hoc signature. It never submits to Apple.
The release workflow input `macos_asset` defaults to `omit` and does not
upload a preview DMG. With `macos_asset=notarized` the macOS job fail-fast
prechecks the smallest Developer ID + notary secret set, then runs sign →
`notarytool submit --wait` → staple → `stapler validate` → `spctl`.
`describe_macos_image.py` records `developer_id`, `notarized`, stapler/spctl
return codes, and the **post-staple** digest bound to this image. A stale
ticket whose digest does not match is not notarized. `--mode release` still
refuses any image that is not both Developer-ID-signed and stapled; the
supported path without credentials is to omit the asset.

## The evidence bundle

Every run seals `openai4s-<version>-evidence.zip` beside the distributions,
in the archive format `openai4s.evidence.verify_package` already reads — the
product's own verifier, not a second implementation that could drift from it
and disagree about what "verified" means.

```bash
uv run openai4s verify-package dist/openai4s-X.Y.Z-evidence.zip
```

It establishes internal consistency: the manifest vouches for itself, every
listed file matches its recorded hash, and anything present but unlisted is a
problem — checking only the listed files would pass a bundle with an added
payload, which is exactly how a "verified" archive smuggles something. It does
**not** establish who produced the bundle; that is the signing question above,
and conflating the two is the failure this separation exists to prevent.

A run that *stopped* seals its record too. A failed release is the one somebody
most wants the evidence for. Sealing is best-effort: a release that succeeded
must not be reported as failed because a directory was read-only.

`--dry-run` seals nothing, like every other step. A dry run that left a real
bundle on disk would be a dry run with a side effect, and the next real run
would find a stale one sitting beside its artifacts.


## Local gate

Run the source scan before building. It considers Git-tracked and non-ignored
files, suppresses matched values from its output, and has a deterministic
filesystem fallback for unpacked source archives.

```bash
python scripts/source_secret_scan.py
python scripts/verify_release_tag.py vX.Y.Z   # the tag you are about to create
uv build --no-sources --out-dir dist --clear
python scripts/verify_release_artifacts.py dist
```

Then install the wheel in a new environment without resolving or downloading
runtime dependencies. Run the smoke script from outside the checkout so an
editable/source import cannot produce a false pass.

```bash
python -m venv /tmp/openai4s-release-venv
/tmp/openai4s-release-venv/bin/python -m pip install \
  --no-index --no-deps dist/openai4s-*.whl
(cd /tmp && env -u PYTHONPATH \
  /tmp/openai4s-release-venv/bin/python \
  "$OLDPWD/scripts/release_import_smoke.py")
```

The build backend itself is declared by `pyproject.toml` and may need to be
bootstrapped by `uv` on a cold machine. Artifact verification, wheel
installation, and import/CLI smoke use no package index and no application
credentials.

Existing databases with a schema newer than this program supports are refused before application initialization writes. The CLI reads configuration without creating directories, then performs a normal SQLite read-only preflight (including committed WAL state); Store rechecks its formal connection before hardening, DDL, seeds or migration. Foreground and detached startup report `future_schema` with actual/supported versions. Use a compatible program version; this protection does not downgrade a database or rewrite its version. A corrupt database retains its distinct SQLite failure.

That refusal exists from 0.3.0 on. It does not protect a downgrade to a release that predates it: 0.2.0 and earlier do not check the schema version, so 0.2.0 opens a database that 0.3.0 has migrated to schema 32 without a warning and writes to it. The migration's own pre-upgrade copy (`openai4s.db.v27.bak`) is deleted once the migration succeeds. Users who may roll back must therefore back up `<data_dir>/openai4s.db` before the first 0.3.0 start; [`upgrading.md`](upgrading.md) gives the procedure. Keep every migration additive while 0.2.x installs can still reach an upgraded database, since nothing on the 0.2.x side would refuse a table or column change it does not understand. Schema 33 rewrites stored `host_call_log.args_preview` text in place and changes no table or column; schema 34 only adds a table; schema 35 adds the nullable `projects.folder_path` column without granting any folder access to existing projects. An older release reads the redacted previews as ordinary text.

The [pre-upgrade snapshot design](pre-upgrade-snapshot-design.md) fixes a future
one-copy retention and independent-directory restore acceptance contract. It is
P2 preparation only. A successful upgrade keeps one copy of the database,
`openai4s.db.pre-upgrade.bak`, which the next successful upgrade replaces (an
upgrade across schema 33 keeps none); it is not the verified snapshot the design
specifies. DB-only recovery does not restore workspace bytes,
external/keychain/environment-injected credentials or external job state.
Legacy plaintext credentials stored in SQLite can be present in the database
copy.

[预升级快照约定](pre-upgrade-snapshot-design_zh.md) 仅完成 P2 保留及独立目录恢复
的验收准备。升级成功后会保留一份数据库副本 `openai4s.db.pre-upgrade.bak`，
下一次升级成功时替换它（跨过 schema 33 的升级不保留副本）；它不是该约定所规定
的、经过校验的快照。DB 恢复不包含完整工作区字节、外部／钥匙串／环境注入凭据
或外部任务状态；SQLite 中的遗留明文凭据仍可能存在于数据库副本中。

The [inbound connection design](inbound-connection-design.md) is also P2
preparation: separate header/body/upload/WS budgets, capacity refusal, status
headroom and observer detachment are future acceptance requirements. It enables
no new inbound deadlines or connection quotas. Status reserve does not promise
immediate service before headers identify a request, and losing an observation
connection never authorizes task cancellation or resubmission.

[入站连接约定](inbound-connection-design_zh.md) 同样仅为 P2 准备，未启用入站
期限或连接配额。状态余量不能保证请求头解析前立即可达；观察连接中断不授权
取消或重提已接受任务。

## macOS app image

The `.dmg` is a third contract, and neither of the checks above can see it. It
does not install the wheel: the kernel spawns its worker through
`sys.executable`, so the image embeds a relocatable standalone CPython with the
science stack from `scripts/bundled_packages.txt` pre-baked into it — the
pip-installable superset of the default `python.yml` kernel env, so a downloaded
app runs cheminformatics (rdkit), single-cell (scanpy), and dataframe workflows
offline with no `pip install` — and ships the source tree as loose `.py` files.
That manifest is the single source of truth: `build_macos_dmg.sh` installs its
pip names and `verify_macos_bundle.py` asserts each import resolves from inside
the bundle, so the installed set and the checked set cannot drift. What can
silently break is therefore different — a runtime that does not relocate, a
science stack that half-installed, a missing Web UI or R worker, an invalidated
signature, or a maintainer's `.env` swept into the bundle.

```bash
bash scripts/build_macos_dmg.sh                                  # Apple Silicon
python3 scripts/verify_macos_bundle.py dist/OpenAI4S-*.dmg
```

The verifier attaches the image read-only and fails closed on every one of those
cases. The build cannot be cross-compiled — the science wheels are native — so
the release job runs it on an Apple Silicon runner and Intel machines install
from PyPI instead.

Two properties of the image are deliberate. A local build without a configured
Developer ID identity is **ad-hoc signed**; a configured release build may use
Developer ID. The builder itself does not submit the image for notarization or
staple a ticket: `notarize_macos_dmg.sh` performs that separate step. Until it
succeeds, the release gate rejects even a correctly signed DMG.
For local preview images Gatekeeper may therefore refuse first launch,
and the shipped `READ ME` gives both the macOS 15+ ("Open Anyway" in Privacy &
Security) and the macOS 12–14 (right-click → Open) paths, since Sequoia removed
the latter. The image also bundles **Python only**: the R kernel needs a conda
environment, which is far too large to ship inside a DMG, so the R channel
reports that its interpreter is unavailable rather than silently falling back
to Python. The app therefore also ships the `openai4s` CLI at
`Contents/Resources/runtime/bin/openai4s` — without it, `openai4s setup` (the
one documented way to add that R environment) would be unreachable for anyone
who only downloaded the image.

Developer ID builds use `sign_macos_bundle.py` to sign every embedded Mach-O
before sealing the app. Signing only the outer bundle with `--deep` misses
Python and science libraries in Resources. Python alone receives
`allow-jit` for Numba/LLVM and ctypes callbacks,
`allow-unsigned-executable-memory` for UMAP's eager Numba compilation (which
terminates during import with `allow-jit` alone), and `disable-library-validation`
for scientific wheels installed into the user site. These executable-memory
exceptions are limited to Python; libraries receive no
entitlements. Every signature is verified, and distribution signatures require
a Developer ID authority and secure timestamp. `--sign -` exercises this order
locally with ad-hoc hardened-runtime signatures; it is not notarization evidence.

Two contracts hold the runtime to that promise from opposite ends. Bytecode is
precompiled with `--invalidation-mode unchecked-hash` **before** signing, so the
app never writes `__pycache__` into its own bundle — which would invalidate the
signature on first use and force a full recompile of the stdlib and science
stack on every launch from a read-only install. And `Contents/Resources/runtime/pip.conf`
redirects on-demand installs to a private user site under the data directory:
the kernel strips `PIP_*` from every Cell's environment, so config inside the
bundle is the only redirect that also covers `host.bash("pip install …")`.

## Linux app bundle

A fourth contract, and structurally the DMG's twin: the same embedded
relocatable CPython, the same pre-baked science stack from
`scripts/bundled_packages.txt`, the same loose source tree — packed as a
relocatable directory rather than a signed image. What differs is the desktop
integration. `Exec=` and `Icon=` in a `.desktop` entry are absolute paths, and a
tarball does not know where it will be unpacked, so the entry ships as a
template and `install.sh` substitutes the real location at install time.
Shipping a pre-baked path would produce a menu entry that launches nothing.
The installer encodes the executable path using the desktop-entry quoting and
escaping rules. Installation paths containing spaces or shell punctuation must
still launch the same bundled executable. A literal percent sign is doubled as
the specification requires, but that is where escaping ends: GLib (2.36 and
later, so GNOME and anything on `GDesktopAppInfo`) and KIO both check that the
`Exec` program exists *before* they expand `%%`, so a bundle unpacked under a
path containing `%` gets an entry those desktops drop. `install.sh` warns about
such a path rather than implying it works; the CLI link is unaffected. The
renderer also fails, without writing an entry, if the template no longer
carries exactly the `Exec` and `Icon` lines it replaces. Because the installer
now depends on the bundled interpreter, `verify_linux_bundle.py` runs the
shipped `install.sh` and `uninstall.sh` against the unpacked bundle on a
matching Linux host, rather than only reading them.

```bash
bash scripts/build_linux_bundle.sh                               # native
python3 scripts/verify_linux_bundle.py \
  --source-sha "$(git rev-parse HEAD)" \
  --smoke-report /tmp/runtime-smoke.json \
  dist/OpenAI4S-*-linux-x86_64.tar.gz
```

Unlike the DMG this **can** be cross-built, because nothing in it is compiled:
`uv` fetches a relocatable CPython built for the target and manylinux wheels
only, and bytecode magic tracks the CPython version rather than the machine.
What a foreign host cannot do is *execute* the result, so the verifier reports
two depths and names which one it reached — a static inspection anywhere, and on
a matching Linux host the import probe that proves the science stack imports
rather than merely being present on disk. The release build therefore runs on a
Linux runner, and a cross-build says out loud that it has not been run.

On that matching host the verifier also runs the shipped `install.sh`. The
following `linux-runtime-smoke` job downloads that tarball and runs
[`scripts/installed_runtime_smoke.py`](../scripts/installed_runtime_smoke.py)
against the archive the release is about to publish. It checks out the
workflow commit, not the product tree the dispatch selected: the smoke and
receipt scripts are release tooling, and running the product tree's package
scripts in that job would execute a dispatch-selected ref where it can write
the default branch's Actions cache. The receipt still names the frozen product
commit. Verification proves the bytes are well-formed; the smoke proves they
execute. It unpacks the archive into a
temporary directory whose name contains a space and starts the bundle's own
daemon on an isolated data directory and a random loopback port, with the
caller's `PYTHONPATH`, `PYTHONHOME`, `VIRTUAL_ENV`, `OPENAI4S_WEBUI`, model keys
and `OPENAI4S_LLM_*` settings removed from the child environment; the Notebook
REPL is enabled for that process only and the updater is kept offline. It then
runs the frozen scenario version 1:

* `serve` — `/health` answers `ok` within 90 s;
* `auth` — the daemon's access token is required (2xx with it, 401 without it);
* `kernel_origin` — the executing interpreter and the imported `openai4s` both
  resolve inside the unpacked bundle;
* `state_shared` — two Cells share one persistent kernel and the second reads
  the first's variable (42); both `cell.status` are `ok` with an empty
  `cell.error`, because HTTP success alone is not execution;
* `artifact_capture` — a Cell writes `smoke.csv` through the production capture
  path as an immutable version, and the bytes read back match their SHA-256;
* `figure` — a Cell draws with the packaged matplotlib without calling
  `savefig`; exactly one figure is captured and its bytes are a PNG;
* `exact_version` — a same-name rewrite mints a new version while the first
  version still returns its original bytes and remains listed;
* `restart_readback` — the daemon is stopped, its process group is confirmed
  gone, the same data directory is reopened, and both versions' bytes and
  digests are unchanged. This proves durable records, not memory variables;
* `clean_exit` — the final stop leaves no process in this run's process group
  and removes the temporary data directory.

Time budgets are F16's 90 s per service start, 60 s per Cell, 120 s for the
browser layer, 30 s to clean up and 420 s overall; a timeout fails the run with
a bounded diagnostic. The JSON report — scenario version, target, the input
tarball's SHA-256, platform, arch, interpreter version, the ten check results,
status, duration and at most one redacted failure — is written to
`dist/runtime-smoke-linux.json` by `linux-runtime-smoke` after it downloads the
tarball `linux-app` verified and before that job writes the build receipt.
The nightly `linux-bundle-smoke` job runs the same command so a packaging
regression shows up before release day. A host that
cannot execute a linux-x86_64 bundle fails the check with the missing runner
named rather than reporting a pass.

The installed wheel is held to the same scenario. `release_pipeline.py`'s
`smoke` step installs the wheel into a clean venv, runs the existing import and
daemon smokes, then runs this script with `--python <venv interpreter> --artifact
<wheel>`, recording the report in that step's facts. The wheel has no science
extras, so its `figure` check is `not_applicable`; every other step — the Cells,
capture, exact version and restart readback — still runs.

With `--browser`, the scenario's last step is a browser layer
([`tests/browser_bundle_smoke.mjs`](../tests/browser_bundle_smoke.mjs)) run
against the daemon it just restarted. The caller owns the lifecycle, so the
script reads everything from the environment: `OPENAI4S_BROWSER_URL` (the
loopback origin), `OPENAI4S_DATA_DIR` (for the access token) and
`OPENAI4S_SMOKE_EXPECT` (the session, its project, and for the CSV and PNG
artifacts the artifact id, exact version id, SHA-256 and filename). Inside a
120 s budget it authenticates through the same loopback-token hand-off as the
other browser harnesses and skips the first-run wizard, opens the session in
the workbench, opens the CSV's **first** version by its exact id and requires
the rendered table to contain 42 and not the second revision's 84, checks the
exact CSV bytes against the captured checksum, opens the PNG and requires the
image to decode with a non-zero size, and requires every HTTP request the page
made to be loopback. A failure prints a bounded, credential-redacted diagnostic
and exits non-zero, which the scenario records as `browser_open: failed`; a host
without a browser records `not_run`, never a pass.

`linux-runtime-smoke` installs the driver for this layer by copying the PR
browser job's `actions/setup-node` pin and its `npm ci --ignore-scripts` plus
`playwright install --with-deps chromium` commands — no new action is
introduced, because `release.yml` is a privileged workflow whose action majors
are an explicit decision (`tests/test_governance.py`). The layer runs only in
that job (the nightly bundle smoke exercises the HTTP scenario without it),
and `browser_open` is part of the same report the receipt binds.

The release job also runs an upgrade scenario after the fresh-install one,
with `--baseline-bundle` and `--baseline-sha256`. It starts from a fixed
earlier release, the baseline, whose Linux x86_64 bundle is pinned once, by
name, version and SHA-256, in the `linux-runtime-smoke` job's `env`. The
workflow and the receipts call it the previous bundle; it need not be the
release just before the candidate. The job downloads it into `$RUNNER_TEMP`,
never into `dist/`, and a failed download leaves no file. The smoke copies it
into its own temporary directory and compares the digest before unpacking
anything, so a missing file is `baseline_unavailable` and other bytes are
`baseline_digest_mismatch`. The two bundles are unpacked into separate
directories and share one isolated `HOME`, environment and data directory path.
The baseline bundle writes a project, a session, three Cells and two versions
of one CSV, and stops with its process group gone. The whole data directory is
then copied and the copy's manifest digest is recorded. The candidate takes over the same path
and migrates it; `preflight_schema`, loaded from each bundle's own
`migrations.py`, reads the schema before and after. The project and session
ids, every Cell record and both CSV versions must read back byte for byte, and
again after a candidate restart with the same execution count. Finally the
copy replaces the migrated directory at the same path, its manifest must match,
and the baseline bundle must read the same data from it; the copy itself must
still be unchanged. These fourteen checks, both bundles' names, versions,
SHA-256s and schemas, and the ids and raw digests read back are the report's
`upgrade_readback`. The scenario has its own 600 s total and keeps F16's
per-step budgets. It covers the Linux x86_64 bundle only; the wheel, the
container image, the Windows package and the macOS image keep their own
evidence.

### Upgrade paths: fixed baseline and adjacent release

The scenario proves one path, the fixed baseline. Data written by the stable
release just before the candidate, the adjacent release, is a second path, and
nothing in the workflow reads it back.

| | Fixed baseline | Adjacent release |
| --- | --- | --- |
| Question it answers | Does data from an older schema migrate and read back? | Does data from the release just before this one read back? |
| Version | 1.0.2 | To be verified |
| Linux x86_64 bundle | `OpenAI4S-1.0.2-linux-x86_64.tar.gz` | To be verified |
| SHA-256 | The one pinned in `release.yml` | To be verified |
| Schema it writes | 45 | To be verified |
| `linux-runtime-smoke` job time | 2 min 5 s in the [1.0.4 release run](https://github.com/PKU-YuanGroup/OpenAI4S/actions/runs/49301479964) | To be verified |
| Blocks a release | Yes, as `upgrade_readback` | No |

At candidate freeze the release owner fills in the open cells in that
release's own record, from what was published and what was measured:

- **Version, bundle, SHA-256.** The newest published GitHub Release (not a
  draft or a pre-release) with a lower version than the candidate that carries
  a Linux x86_64 bundle. The file name comes from its assets and the SHA-256
  from its published `SHA256SUMS`.
- **Schema.** Read by `preflight_schema` from data that bundle wrote.
- **Job time.** The `linux-runtime-smoke` duration of a finished run, against
  the job's 45-minute limit.

The version in `pyproject.toml`, `SCHEMA_VERSION` and a tag describe source,
not a published bundle, so none of them fills a cell. A value nobody has
checked stays "to be verified".

The adjacent path can become a release gate once all of this holds:

1. Both paths ran against the same candidate tarball, each in its own data
   directory: one `run_upgrade_readback` call per starting bundle
   (`scripts/installed_runtime_smoke.py`).
2. Each result passed `normalize_upgrade_readback`
   (`scripts/release_receipts.py`) with that bundle's own `baseline_pin` and
   the candidate's `artifact_name` and `artifact_sha256`. Without an explicit
   `baseline_pin` the function compares with the pin in `release.yml` and
   refuses the adjacent bundle.
3. On each path the project and session ids, the three Cells and both CSV
   versions, ids and bytes, matched after the first upgrade, after the restart
   and after the backup was restored.
4. The refusals were rehearsed for the adjacent bundle too: missing
   (`baseline_unavailable`), other bytes (`baseline_digest_mismatch`), and a
   starting version that is not older than the candidate.

What blocks it now: the adjacent bundle's name, version and SHA-256 have not
been checked for a candidate; nobody has measured the job with a second
download and a second scenario of up to 600 s; and a receipt holds one
`upgrade_readback`. Until these are settled the adjacent path adds no gate and
the fixed baseline stays as it is. Say that an upgrade from the adjacent
release was verified only where that path has its own read-back record.

## Windows package

Not a native Windows build. `openai4s/platform_support.py` refuses to start a
kernel on `win32`, so the Windows deliverable is a Windows launcher wrapped
around the Linux bundle, which it installs into WSL2 on first run — see
[`platforms.md`](platforms.md) for why that is the honest packaging rather than
a workaround. The Windows job consumes the receipted Linux artifact instead of
rebuilding, which is what makes the payload byte-identical to the Linux tarball
the same release publishes rather than a second build that ought to match.

```bash
bash scripts/build_windows_zip.sh
python3 scripts/verify_windows_zip.py dist/OpenAI4S-*-windows-x86_64.zip
```

The packaged path now carries the same operational baseline as the documented
WSL flow: Ubuntu 24.04 is preferred, WSL1 is refused, bubblewrap 0.8.0+ must
successfully apply the runtime lifecycle, IPC, UTS, and network namespace
flags, and the daemon starts with
`OPENAI4S_KERNEL_SANDBOX=enforce`. The browser target must come from
`openai4s url`; the bare root intentionally fails local authentication and is
not a valid first-launch URL. The verifier pins all of those strings and also
has negative tests that weaken the sandbox version or restore the bare URL.

The failure modes are specific to the format. `wsl/bootstrap.sh` must arrive
LF-only, because a carriage return makes WSL fail it with `bad interpreter` — on
the user's machine, not here. The payload's checksum sidecar must match its
bytes, or every install refuses for the wrong reason. And the launcher must not
have grown a native execution path: the verifier fails on any shipped `.exe`,
`.dll` or `.pyd`, and on a launcher that starts Python on the Windows side.

One check cannot run anywhere else. A syntax error in `openai4s.ps1` is
invisible to every Linux and macOS job and would surface on the first user's
machine, so a `windows-latest` job parses the packaged launcher with the
PowerShell parser and — on a runner that has no WSL, which is exactly the
machine the guidance was written for — asserts that it refuses with the
`wsl --install` instructions instead of proceeding.

## Enforced contracts

The release jobs in `.github/workflows/ci.yml` run on pull requests, pushes to
`main`/`next`, the nightly schedule, and manual dispatch. They enforce:

- no credential-shaped token or private-key material in release sources;
- exactly one wheel and one sdist with safe archive paths;
- no `.env`, VCS metadata, cache directories, or bytecode in either archive;
- `Requires-Python >=3.11`, a `py3-none-any` wheel, and the `openai4s` console
  entry point;
- no non-extra `Requires-Dist` metadata (the core remains zero-dependency);
- presence of Web UI, R, compute, Skills, environment, provider SDK, and worker
  runtime resources;
- install with `pip --no-index --no-deps`, representative architecture imports,
  installed-resource checks, and an isolated `python -m openai4s --help`;
- real Linux bubblewrap Python and R kernels under team read isolation, with
  private PID namespaces, the info-fd/procfs/pidfd command identity path,
  SIGINT delivery, and same-generation execution after the interrupt.

The Linux interrupt check deliberately allows raw worker networking so its
process-identity evidence is independent of private-network setup. It
therefore attests only the private-PID interrupt and persistence contract. On
Ubuntu 24.04 it loads the distribution's
`bwrap-userns-restrict` AppArmor profile, which permits bwrap's namespace setup
but strips capabilities from the worker; it does not turn off the host-wide
unprivileged-userns restriction.

The complete Linux filesystem-and-egress boundary now runs as the independent
CI job `Linux bubblewrap full filesystem/egress boundary` and is attested at
the frozen SHA as check-suite gate `ci-linux-sandbox-full`. That is
`ci_attestation`. The release workflow still does not re-execute that smoke
inside `platform-checks`; that absence is `release_reexecution: unproven`,
not a second status on the same fact. A receipt that flattens both into one
`passed`/`unproven` field is refused.

The container image runs Python 3.14. That series is in the full offline CI
matrix and in the quality-receipt check-suite gates. Container smoke is not a
substitute for that matrix.

A candidate SHA is not publishable on the strength of a `publish=true`
dispatch. Schema-3 build receipts record the candidate commit, the workflow
run id, the dispatch inputs, the builder platform and artifact checksums (the
macOS receipt also the notary/staple result). The Linux receipt additionally
carries `runtime_smoke`: the appendix-B.4 report of the scenario that ran inside
the packaged runtime, bound to that tarball's own SHA-256. The report names
`linux`/`x86_64`, the interpreter version, and the ten frozen checks; every one
of them must say `passed` — `figure` because the bundle pre-bakes the science
stack, and `browser_open` because the release job runs the browser layer — so a
skip, a `not_run` or a timeout is a refusal rather than an omission. The stored
copy is canonicalised to those fields, so no log text or unbounded diagnostic
enters the receipt. A receipt for a tarball whose file name carries a version
after 1.0.1 must also carry `upgrade_readback`, bound to that tarball's digest
and to the baseline bundle pinned in `release.yml`, with all fourteen checks
`passed`, both CSV versions and the three Cell ids recorded, and a schema that
did not go backwards. An unavailable baseline bundle, a wrong digest, a
scenario that did not run and a failed check are each refused with their own
message. The receipt schema stays 3, because the requirement follows the
version the receipt is for: receipts for 1.0.1 and older stay verifiable
without the field.

Staging re-validates the same report against the tarball it finds on disk, and
so do the finalize-time checks: a receipt whose evidence is missing, `not_run`,
failed, timed out, describes other bytes, was run on another platform, comes
from an older scenario, or claims success while carrying a failure is refused.
What this evidence does not prove is equally explicit: it is one Linux x86_64
Python scenario, not macOS or Windows packaging, not the R channel, not a real
model's scientific output, and not the full OS sandbox boundary — those have
their own gates, and a green runtime smoke does not stand in for them.

Check-run ids are recorded on the stage attestation only: they come from the
quality receipt, and the `--check-runs-json` slot on a build receipt exists but
the workflow does not fill it, so a build receipt's `check_runs` is `[]`.
`publish=false` is a rehearsal: PyPI and the public GitHub Release must not
change, and `macos_asset=omit` (or a missing notary success) means DMG count is
zero. Older schema-1 and schema-2 receipts remain readable JSON and cannot
satisfy this gate: they describe artifacts nothing executed.

## Trusted publication

Publishing is isolated in `.github/workflows/release.yml`, and only a
maintainer's dispatch starts it. No release event triggers it. A maintainer
creates a **draft** release for an annotated tag, then dispatches the workflow
from `main`, with that tag as the product source ([Draft-first](#draft-first-from-v02) below explains why).
A `publish=true` run builds from the immutable commit the tag peels to. It
re-runs the offline gates into a quality receipt, builds and verifies every
asset, stages the assets onto the draft, publishes the wheel and sdist to PyPI,
and only then makes the GitHub Release public. The build job requires an exact
`vMAJOR.MINOR.PATCH` match in both `pyproject.toml` and `openai4s.__version__`,
and it scans the sources before building. The PyPI job can only download the
verified distributions artifact and invoke PyPA's publisher. It is the only job
that receives `id-token: write`.

Before the first publication, a repository administrator must:

1. create the GitHub environment `pypi`, require a maintainer review on it, and
   restrict its deployment refs to `main` and `v*` tags. Without that
   restriction, a workflow dispatched from any branch can request the
   environment's OIDC token, and PyPI's trusted publisher checks the workflow
   file name and the environment, not the branch;
2. configure a PyPI trusted publisher for repository `PKU-YuanGroup/OpenAI4S`,
   workflow `release.yml`, environment `pypi`;
3. protect `v*` tags with a tag ruleset that restricts creation and blocks
   update and deletion;
4. give the `ghcr` environment the same review and ref restriction, because
   `publish-image.yml` pushes the container image from it.

To publish `vX.Y.Z` from a green `main` commit `S`:

1. Confirm that CI is green at `S`. The quality job attests the latest attempt
   of every required check recorded against `S`. A failed scheduled run at that
   commit therefore blocks the release until that job is re-run. Optionally,
   run the [Windows host acceptance](#windows-host-acceptance-before-approval)
   now on a tagless rehearsal's ZIP: tags are immutable, so a product fix found
   only at the `pypi` gate costs a new patch version.
2. Create and push an annotated tag. Both `publish` and `pypi_only` refuse a
   lightweight tag.

   ```bash
   git tag -a vX.Y.Z S -m "OpenAI4S vX.Y.Z"
   python scripts/verify_release_tag.py vX.Y.Z
   git push origin refs/tags/vX.Y.Z
   ```

3. Create the draft. Do not mark it as a prerelease; the guard refuses one.

   ```bash
   gh release create vX.Y.Z --draft --verify-tag --title "OpenAI4S vX.Y.Z" --notes-file notes.md
   ```

4. Optionally, rehearse. `gh workflow run release.yml --ref main -f tag=vX.Y.Z`
   builds and verifies everything, seals the evidence and checks the final
   download manifest without changing the draft or publishing either channel.
5. Publish. When the run asks for the `pypi` deployment, first run the
   [Windows host acceptance](#windows-host-acceptance-before-approval) on this
   run's ZIP, and approve only once its record verifies:

   ```bash
   gh workflow run release.yml --ref main -f tag=vX.Y.Z -f publish=true
   ```

   Add `-f macos_asset=notarized` only when the complete Developer ID and
   notary credential set exists. The default, `omit`, publishes no DMG.
6. Confirm the container image. Check that `publish-image.yml` ran for
   `vX.Y.Z`, and if it did not, dispatch it:
   `gh workflow run publish-image.yml --ref vX.Y.Z -f ref=vX.Y.Z`.

**Never publish the GitHub Release by hand.** A release that is already public
cannot be staged. The guard refuses it, and the only mode left, `pypi_only`,
uploads the wheel and sdist to PyPI and attaches nothing to the release. That
is how v0.2.0 shipped: its GitHub Release carries the Linux tarball, the DMG
and `SHA256SUMS`, and no wheel, sdist, SBOM, provenance or evidence bundle.
`pypi_only` exists only to recover from that state.

A version number can be uploaded to PyPI only once. If `finalize` fails after
the PyPI job has succeeded, re-run the failed job instead of dispatching a new
build. A new `publish=true` dispatch is refused by the guard once PyPI has the
version: the rebuild is not byte-identical, and staging it would overwrite the
draft's assets with files PyPI does not have.

The guard job holds `contents: write` although it only reads. GitHub shows a
draft release only to a caller with push access, so with the workflow's
read-only token the guard reported an existing draft as missing. That is how
v0.3.0's first publish dispatch stopped.

The workflow uses GitHub/PyPI OIDC and does not accept a long-lived PyPI token.
Its PyPI job also creates PyPI's default provenance attestations through the
official PyPA action.

### Windows host acceptance before approval

The `windows-launcher` job only parses the packaged launcher and checks its
refusal on a runner without WSL. Nothing in the workflow installs the ZIP,
starts it and reads data back on a real Windows/WSL2 host, so a maintainer
does that during the `pypi` approval wait, on the ZIP of the **same run**,
before approving. No job, runner or dependency is added for it. If no Windows
host is available, the full release waits. The approval itself is the `pypi`
environment's required review, a repository setting that no test can see.

**What binds the ZIP to the run.** Once every step of `attach` has passed,
`release_pipeline.py --step-summary "$GITHUB_STEP_SUMMARY"` adds a "Windows
candidate for host acceptance" summary to the run page: the frozen source SHA,
the workflow run id, the candidate ZIP's name, and its SHA-256, recomputed and
checked against that run's Windows build receipt, the digest taken when the
assets were collected, `SHA256SUMS` and the copy downloaded back from the
draft. It ends with a JSON `candidate` block. A run that stopped writes no
summary, and a run that passed but cannot bind exactly one ZIP fails `attach`,
so there is nothing to approve. The summary carries no URL and no token.
Its **Binding** row says **Yes** only on a publish run.

**The checklist.** Each item is a step of the host record below, named in
brackets. Keep the sign-in URL and the access token out of every note, log and
screenshot you keep.

1. **Download and verify the ZIP** (`zip_digest`). Take
   `OpenAI4S-X.Y.Z-windows-x86_64.zip` from the draft
   (`gh release download vX.Y.Z --pattern 'OpenAI4S-X.Y.Z-windows-x86_64.zip'`;
   a draft needs push access) or from the run's `windows-package` artifact
   (`gh run download <run id> -n windows-package`). Both are the same bytes on
   a publish run. `Get-FileHash .\OpenAI4S-X.Y.Z-windows-x86_64.zip -Algorithm SHA256`
   must equal the summary's SHA-256, ignoring case. Extract all files and work
   from the extracted folder for the rest of the checklist:

   ```powershell
   Expand-Archive .\OpenAI4S-X.Y.Z-windows-x86_64.zip -DestinationPath .
   Set-Location .\OpenAI4S-X.Y.Z-windows-x86_64
   ```

2. **Isolate the run** (`isolation`). Use a dedicated, throwaway WSL2
   distribution and Linux user, never your everyday ones: the bootstrap
   re-points `~/.local/bin/openai4s`, which lives outside the data directory.
   Create the distribution with
   `wsl --install -d Ubuntu-24.04 --name openai4s-release-check --no-launch`
   where your WSL supports `--name`, otherwise with `wsl --import` from a fresh
   Ubuntu 24.04 root filesystem. Then give it bubblewrap 0.8.0 or newer and a
   default user. This preparation uses the network; the candidate does not:

   ```powershell
   wsl -d openai4s-release-check -u root -- bash -lc 'apt-get update && apt-get install -y bubblewrap && useradd -m -s /bin/bash oa && printf ''[user]\ndefault=oa\n'' > /etc/wsl.conf'
   wsl --terminate openai4s-release-check
   wsl -d openai4s-release-check -- id -un                 # must print oa
   $env:OPENAI4S_WSL_DISTRO = 'openai4s-release-check'
   $env:OPENAI4S_WSL_DATA_DIR = '/home/oa/release-check'   # absolute, no spaces
   $env:OPENAI4S_PORT = '18760'                             # never the default 8760
   ```

   `id -un` must print `oa`. If it prints `root`, `/etc/wsl.conf` did not
   take, and step 3 stops because the bootstrap refuses to run as root. The
   first line has no double quote in it on purpose: Windows PowerShell 5.1,
   and PowerShell 7.0 to 7.2, pass an argument to `wsl.exe` without escaping
   the double quotes inside it, so a double-quoted `printf` format would reach
   the shell unquoted and write `[user]ndefault=oan`. The doubled single quotes
   reach Linux as single quotes in every PowerShell.

3. **Install and start** (`cmd_start`). Run `.\OpenAI4S.cmd`. It
   checks the payload digest inside WSL, installs, starts the daemon with
   `OPENAI4S_KERNEL_SANDBOX=enforce` and opens the Windows browser. It must
   exit 0, and `Invoke-RestMethod http://127.0.0.1:18760/health` must answer
   `ok`.
4. **Windows browser authentication** (`browser_auth`). The browser the
   launcher opened shows the authenticated workbench, not a 401 page. Without
   the token, `Invoke-WebRequest http://127.0.0.1:18760/api/v1/projects` is
   refused with 401.
5. **Offline Python sample** (`python_sample`). With no model credentials and
   no network use, run Python Cells in a new session's Notebook. One writes
   `windows-check.csv` and draws a matplotlib figure without saving it, and
   both are captured. A second Cell rewrites the CSV, which gives a second
   version while the first keeps its bytes. Note the first version's id and
   SHA-256 from the file's version list
   (`GET /api/v1/artifacts/<artifact id>/versions`).
6. **Read-back after an in-WSL restart** (`wsl_restart_readback`). Inside the
   throwaway distribution, run the shipped runtime smoke against this ZIP's
   own payload:

   ```powershell
   $encoding = [Console]::OutputEncoding
   [Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)   # wslpath answers in UTF-8
   $payload = (wsl -d openai4s-release-check --exec wslpath -a "$PWD\payload\OpenAI4S-X.Y.Z-linux-x86_64.tar.gz" | Out-String).Trim()
   [Console]::OutputEncoding = $encoding
   $app = '/home/oa/release-check/app/current'
   wsl -d openai4s-release-check --exec "$app/runtime/bin/python3" "$app/src/scripts/installed_runtime_smoke.py" --bundle $payload --report /home/oa/runtime-smoke-wsl.json
   ```

   The encoding lines around the `wslpath` call do what the launcher does for
   the same call. PowerShell decodes a native command's output with the
   console's code page unless told otherwise, so a folder name outside ASCII,
   such as a Chinese user name, would come back garbled, and the smoke would
   not find the payload. The smoke must exit 0 with `status: passed`, and
   `restart_readback` among the passed checks. It runs its own daemon on its
   own port and data directory, and its `browser_open` is `not_run`, because
   step 4 covers the browser.
7. **Read-back after a relaunch** (`relaunch_readback`). Run
   `.\OpenAI4S.cmd stop`, then start `.\OpenAI4S.cmd` again in the same
   PowerShell session. Reopen the session: both Cells and both CSV versions
   are listed. Read the first version's bytes over the authenticated API from
   Windows and compare their SHA-256 with step 5:

   ```powershell
   $token = (wsl -d openai4s-release-check -- cat /home/oa/release-check/access-token | Out-String).Trim()
   Invoke-WebRequest -Headers @{ 'X-OpenAI4S-Token' = $token } -OutFile readback.csv 'http://127.0.0.1:18760/api/v1/artifacts/versions/<version id>'
   Remove-Variable token
   (Get-FileHash readback.csv -Algorithm SHA256).Hash.ToLowerInvariant()
   ```

8. **R reports itself unavailable** (`r_unavailable`). R is not bundled in the
   Windows package, so this offline run cannot exercise it. In
   `.\OpenAI4S.cmd doctor --json` the `runtime` check reports `rscript: false`:
   R says it is unavailable rather than quietly running Python. Doctor exits
   non-zero because no model is configured. That `model` failure is expected,
   and any other `fail` is not. Do not run `OpenAI4S.cmd setup` on the
   candidate: it needs the network and changes what is under test.
9. **Sandbox enforced** (`sandbox_enforced`). The same report's `isolation`
   check shows backend `bubblewrap`, enforced, self-test passed, network
   blocked.
10. **Status and stop** (`status_stop`). `.\OpenAI4S.cmd status` reports the
    daemon, `.\OpenAI4S.cmd stop` stops it, and `status` then reports it
    stopped.
11. **Host facts** (`host`). Record the Windows edition, version and build
    (`winver`), `wsl --version`, the distribution's release
    (`/etc/os-release`), and the sandbox declaration (`bwrap --version` plus
    the doctor `isolation` facts). Afterwards remove the throwaway
    distribution with `wsl --unregister openai4s-release-check`.

**The host record.** Write the results as JSON, schema 1:

```json
{
  "format": "openai4s-windows-host-record",
  "schema_version": 1,
  "candidate": "<the summary's candidate block, unchanged>",
  "host": {
    "windows": "<edition, version and OS build>",
    "wsl": "<wsl --version: WSL and kernel versions>",
    "distro": "<distribution release>",
    "sandbox": "<bwrap version; doctor isolation facts>"
  },
  "isolation": {
    "wsl_distro": "openai4s-release-check",
    "throwaway_distro": true,
    "linux_user": "oa",
    "wsl_data_dir": "/home/oa/release-check",
    "port": 18760
  },
  "steps": {
    "zip_digest": {"status": "passed"},
    "cmd_start": {"status": "passed"},
    "browser_auth": {"status": "passed"},
    "python_sample": {"status": "passed"},
    "wsl_restart_readback": {"status": "passed"},
    "relaunch_readback": {"status": "passed"},
    "r_unavailable": {"status": "passed"},
    "sandbox_enforced": {"status": "passed"},
    "status_stop": {"status": "passed"}
  },
  "r_channel": "not_exercised",
  "recorded_at": "YYYY-MM-DD",
  "notes": "optional"
}
```

`candidate` is the JSON object itself, copied from the summary. A step's
`status` is `passed`, `failed` or `not_run`, with an optional short `detail`.
A failure keeps its stage and a redacted reason, for example
`{"status": "failed", "detail": "the dashboard answered 401"}`. Such a record
is refused, and the release waits for a fixed candidate: a new build is a new
run, and its ZIP gets a new host check. At the top level only `recorded_at`
and `notes` are optional. Both files may be UTF-8, with or without a
byte-order mark, or UTF-16 with one. `Set-Content -Encoding utf8` and
`Out-File` write one of those in Windows PowerShell 5.1 and in PowerShell 7,
and so do PowerShell 7's defaults. A file in an ANSI code page is refused as
unreadable once it holds a character outside ASCII, such as a Chinese Windows
edition name; that is what Windows PowerShell 5.1's `Set-Content` and
`Add-Content` write when no `-Encoding` is given.

**Verify, then approve.** From any checkout of `main` with Python 3.11 or
newer, save the summary's block as `candidate.json` and run:

```bash
python scripts/release_receipts.py verify-windows-host record.json \
  --candidate candidate.json --zip OpenAI4S-X.Y.Z-windows-x86_64.zip
```

It refuses a record from another workflow run; another source SHA, version,
ZIP name or SHA-256; a ZIP file whose recomputed digest differs; an isolation
that is not a throwaway distribution and user with its own data directory and
port; a missing host fact; a checklist step that is missing, unknown, failed
or not run; an `r_channel` other than `not_exercised`; and any URL- or
token-shaped value anywhere in the record. A refusal names the field, never
the value. When the record verifies, the command prints its SHA-256. Approve
the `pypi` deployment with a review comment such as
`Windows host record sha256 <digest>, run <run id>, ZIP <first 12 digits>`.

**After publication.** Once `finalize` has made the release public, attach
the unchanged record file as `OpenAI4S-X.Y.Z-windows-x86_64-validation.json`,
as the macOS validation record is attached. Its SHA-256 still matches the
review comment. Never attach it to the draft before `finalize`: the downloads
layout must match the attested asset set exactly, so an extra draft asset
makes `finalize` refuse after PyPI already holds the version.

**Early, non-binding run.** A tagless rehearsal
(`gh workflow run release.yml --ref main`) states its Windows ZIP too, and its
**Binding** row says **No**. Running the checklist on that ZIP before tagging
finds product problems while a fix is still cheap. It cannot approve a publish
run, because builds are not byte-reproducible: the publish run's ZIP has
another digest and another run id, and the verifier refuses the rehearsal's
record against it.

**`pypi_only`.** That mode publishes only the wheel and sdist for a release
that is already public. `attach` does not run, nothing is staged and no Windows
candidate exists, so approving the `pypi` deployment in that mode has no
Windows host step.

What this run does not establish: Windows on ARM, the Windows 10/11 host
matrix, a schema upgrade from an earlier release on WSL (the data directory is
fresh), or the R channel. It is one x86_64 host with one candidate. An
automated job on a hosted Windows runner with WSL2 would make the binding
structural instead of a recorded check. That is a separate proposal.

## Deliberate remaining external gates

Pull-request CI does not publish packages, sign/notarize native executables, or
perform live-provider, GPU, SSH, and laboratory validation. Publication needs
a non-prerelease draft release, a maintainer's `publish=true` dispatch, and the
separately protected OIDC environment above. The other operations require an
explicit identity, network service, or hardware and remain outside the
secret-free default gate.

Before a release, run the real-model evaluation in
[`harness/live_eval/`](../harness/live_eval/README.md) by hand:

```bash
uv run pytest harness/live_eval -m live_llm -s
```

It drives sixteen scored tasks through an isolated daemon with a real model.
It needs a real API key, which the daemon reads from the `OPENAI4S_*`
variables or the git-ignored `.env`, and it spends about 3 to 4 million input
tokens, so neither the default suite nor CI runs it. A person reads its scores
and compares them with the previous release's run; they gate nothing on their
own.


## Draft-first (from v0.2)

The pipeline no longer starts after the release is public. `release.yml` is
`workflow_dispatch` only: a maintainer creates the draft, then runs the
workflow from `main` with the release tag in the `tag` input. The freeze job
validates the immutable workflow commit against `origin/main`, resolves the
annotated tag once to a product source SHA, and requires that source to be an
ancestor of the tooling commit. Every product checkout uses the frozen SHA;
only the staging/finalization tools use `github.sha`. The evidence records
both identities. A tooling fix therefore does not require moving a release tag.
Remote tag revalidation still runs before staging, PyPI, and GitHub publication.
The source quality gate manifest must match the tooling's verifier; an
incompatible older receipt fails closed.

It used to trigger on `release: [created]`. GitHub does not emit that event for
a *draft*, so the intended entry point could never fire and the pipeline was
unreachable by construction — which is why the trigger is now explicit.

    build → test → assets → smoke → SBOM → provenance → verify → evidence →
    checksums → draft → upload → re-verify → publish

`publish` is last because it is the only step that cannot be undone. `verify`
runs before the evidence bundle and checksums are sealed, so signing and
notarization facts are part of the evidence and every resulting artifact is
covered before staging. `re-verify` reads the assets back *after* upload,
because a local checksum cannot see a transfer that dropped bytes.

Before upload and again after downloading the draft for publication, the
pipeline checks the relationships between assets: provenance and SBOM hashes,
the sealed evidence's artifact inventory and build receipts, and the Windows
package's embedded Linux payload must agree with the exact distributions being
released. The historical full layout also checks this chain during hand-run recovery. Updating `SHA256SUMS` after replacing a ZIP cannot make its older
build receipt valid. These checks establish consistency; the out-of-band stage
attestation remains the protection against replacing an entire draft and its
evidence together. When `--source-sha` or `--workflow-run-id` is supplied, the
sealed report and the sealed build receipts must also name that commit and that
run, as they must at staging.

The normal GitHub layout is `--github-layout downloads`: Linux and Windows
packages, `openai4s-<version>-evidence.zip`, and `SHA256SUMS` (plus a DMG only
when explicitly selected and notarized). With `macos_asset=omit` these are
exactly four attachments. GitHub also supplies its own two source archives.
Python wheel/sdist files are distributed by PyPI; containers by GHCR. SBOM,
provenance, build receipts, component inventories and quality evidence stay
inside the evidence ZIP. `SHA256SUMS` covers only the public download files.

Finalization downloads the original Python artifact from the **same workflow
run**, restores metadata from the attested evidence ZIP, and verifies the full
cross-channel evidence chain. It then requires exact Python filenames and
digests to match immutable PyPI. The out-of-band staging attestation is
mandatory for this layout; removing wheel/sdist from GitHub does not remove
the PyPI anchor. The distribution artifact and attestation are retained for
90 days. Prefer re-running the failed finalize job on the original run.
Manual recovery requires that run's tooling checkout, product checkout,
`--source-root`, `--source-sha`, `--workflow-run-id`, `--github-layout downloads`,
`--python-dist-dir` (the original artifact), and `--attestation`.

The default script layout `full` remains available for historical releases;
its hand-run finalizer must use the release tag's gate manifest. A staging
retry excludes previous evidence ZIPs from distribution collection.

If a draft asset was replaced, restore the original verified bytes and their
matching evidence. If the replacement changes the release source, merge the
fixes and build a new immutable tag through CI. Do not edit an old receipt to
claim the replacement was the build it originally recorded, move a release tag,
or rebuild wheel/sdist files already published under the same PyPI version.

All of it lives in [`scripts/release_pipeline.py`](../scripts/release_pipeline.py),
not in the workflow YAML, so it can be exercised without cutting a release:

```bash
uv run python scripts/release_pipeline.py --version X.Y.Z --dry-run
uv run python scripts/release_pipeline.py --version X.Y.Z --mode local
```

`--dry-run` performs no external call and is how the *ordering* is tested.
`--mode local` really builds, hashes, and writes `sbom.cdx.json` (CycloneDX
1.5) and `provenance.intoto.json` (in-toto/SLSA), and stops before anything is
published.

### What is and is not claimed about signing

* `--mode release` **fails closed** unless a `.dmg` is both
  Developer-ID-signed and notarized. The judgement comes from evidence — a
  receipt written by the macOS job, or inspection of the image — and the digest
  in that evidence must bind to the image being released.
* It deliberately does **not** consult `OPENAI4S_MACOS_SIGNING_IDENTITY`.
  Reading a non-empty environment variable as "this is signed" is exactly what
  once let an ad-hoc image pass the gate as Developer-ID-signed. The build
  script may use the named identity, but configuration is not evidence; the
  verifier inspects the resulting image instead.
* Consequence worth stating plainly: a DMG produced by `build_macos_dmg.sh`
  alone cannot pass `--mode release`. The publishable path is
  `macos_asset=notarized` with a complete credential set, which runs
  `scripts/notarize_macos_dmg.sh` and records the post-staple digest. Without
  those credentials the supported path is `macos_asset=omit` (the default),
  not uploading a preview image labelled as signed.
* `describe_macos_image.py` runs `xcrun stapler validate` and records the
  boolean result, stapler/spctl return codes, and `post_staple_sha256`. It
  validates existing notarization evidence; it does not submit the image or
  staple a ticket. The notary script is what creates that evidence. Default
  unit tests never contact Apple's notary: they cover credentials, ticket
  digest binding, and omission.

The provenance statement is **unsigned** and says so: it binds the listed
digests to the build's parameters, and it does not establish who produced them.
That needs a signature this format does not yet carry.
