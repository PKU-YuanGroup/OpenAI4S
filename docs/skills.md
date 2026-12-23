# Skills — capabilities as code, not schemas

A Skill is a directory under [`skills/`](../skills):

```
skills/example_stats/
    SKILL.md      recipe-centric doc (code examples, not a JSON schema)
    kernel.py     importable sidecar module (helper functions)
```

Skills are consumed by **writing code**. The loader surfaces each `SKILL.md` to the model via *progressive disclosure* (only a one-line summary up front; the full doc is fetched on demand with `host.search_skills(query)`), the kernel bootstrap finder binds each permitted Skill package to its exact discovered directory, and the agent runs e.g. `from example_stats.kernel import summary`. A Skill's capability lands as **callable Python inside the kernel** — the same principle as the core paradigm, not another tool schema.

## Bundled Skills (618)

The catalog has two maintenance tiers: 57 curated OpenAI4S Skills and a pinned,
read-only import of all 561 MIT-licensed
[GPTomics/bioSkills](../skills/bioskills/) recipes. Every imported recipe is
individually searchable and loadable, but the system prompt represents the
collection with one aggregate line rather than 561 descriptions.

A **collection** is any directory under `skills/` that holds a
`COLLECTION.json` (`id`, plus the `prompt_line` it wants in the system prompt,
where `{count}` is the number of members the caller can see) and keeps its
member Skills one level lower. The loader discovers collections from that
marker alone — no directory name, id, or retrieval policy lives in
`skills_loader/loader.py` — and every surface reads the same object:
`system_context` prints one line per collection, `list_skills` returns curated
names plus one entry per collection (pass `collection=<id>` with `offset=0`,
then follow every returned `next_offset`, to enumerate one), and the Web catalog
renders it as a single collapsed row. The bundle's
source commit, conversion rules, license, complete inventory, and per-file
hashes live at its linked boundary; importing it installs no scientific
packages and does not imply that every optional tool is ready locally.

### Curated OpenAI4S Skills (57)

| category | Skills |
|---|---|
| **Empirical data preparation** | `panel-data-preprocessing` |
| **Information systems research** | `is-research-design` · `is-survey-measurement` · `is-qualitative-analysis` |
| **Empirical causal analysis** | `did-analysis` |
| **Structure prediction** (GPU) | `alphafold2` · `openfold3` · `boltz` · `chai1` · `esmfold2` |
| **Sequence / omics / docking** (GPU) | `fair-esm2` · `evo2` · `borzoi` · `scgpt` · `scvi-tools` · `diffdock` |
| **Single-cell analysis** (CPU) | `single-cell-rna-analysis` |
| **Protein design** (GPU) | `rfdiffusion` · `proteinmpnn` · `ligandmpnn` · `solublempnn` · `protein-design-mcp` |
| **Chemistry / materials** (GPU) | `catalyst_sar_screening` · `sem-particle-analysis` |
| **Molecular simulation** | `molecular-dynamics` |
| **Reaction chemistry** | `reaction-atom-mapping` · `reaction-condition-recommendation` · `reaction-forward-prediction` · `reaction-yield-estimation` · `single-step-retrosynthesis` |
| **Research workflow** | `literature-review` · `pdf-explore` · `paper-narrative` · `figure-composer` · `figure-style` · `indication-dossier` · `evidence-walkthrough` · `retrosynthesis_planning` · `mineral_spectra_analysis` · `xrd-phase-identification` · `trpl-decay-analysis` · `raman-phase-identification` · `admet_genetic` · `protein-mutation-enhancement` · `target_druggability_screening` |
| **ML methodology / benchmarks** | `plan-ml-experiment` · `audit-dataset` · `evaluate-model` · `bioprobench` · `text-features` |
| **Platform** | `remote-compute-modal` · `remote-compute-nvidia` · `remote-compute-ssh` · `skill-authoring` · `using-model-endpoint` · `volcengine-datapro` |

`example_stats` is the reference example Skill (pure-stdlib descriptive-statistics helpers).

The three `is-*` Skills fill information-systems research gaps without replacing
existing retrieval, writing, panel preparation or DiD estimation. Start with
`is-research-design` to record the theory, constructs, rival explanations and
evaluation plan. Use `is-survey-measurement` for survey/measurement models or
`is-qualitative-analysis` for interview and case-study evidence. Their method
checks guide the researcher; they are not Engine-enforced completion gates.
Each package carries a pinned `UPSTREAM.json`, the upstream MIT `LICENSE`, and
an adaptation record. The design recipe derives from Awesome Journal Skills;
the measurement and qualitative recipes derive from the individual MIT-licensed
AlterLab modules, not its separately licensed core pipeline. `origin: openai4s`
identifies bundled distribution, not original authorship. These recipes add no
core dependencies, and installing them does not install optional R/Python
statistics packages. They are included in source builds, not in npm 0.3.0 or earlier.

`panel-data-preprocessing` profiles variable types and missingness, then applies
explicit fit-only mean/median/KNN imputation and categorical/text encoding after
recording a researcher- or profile-based method choice. It converts mapped long/wide records to
entity-period panels, audits full-calendar and observed-grid coverage,
summarizes outcomes and screens abrupt persistent within-entity changes.
Optional matplotlib facets overlay candidate and supplied event dates; gaps
break lines and sample coverage is plotted separately. Imputed cells are marked
and excluded from event-window eligibility; encoding features are covariates,
not automatically screened outcomes. It exports source-row maps, fitted cleaner,
cleaning audit, configuration and checksums. Development is recorded in
[`docs/skill-development.md`](skill-development.md). Candidates are exploratory, not inferred
exogenous shocks. Its actual sidecar is replayed offline with
`python -m harness.evals.panel_data --json`.

`did-analysis` receives a researcher-defined intervention and observed panel,
then runs traditional DiD before dynamic event study and fake-time/fake-group
placebos. It requires an independent event source, identifying argument and
explicit assignment cluster; incomplete samples and filled outcomes cannot silently
enter an analysis. Its stdlib sidecar supports cluster CR1 Student-t inference,
joint dynamic covariance, unconditional staggered group-time ATT with explicit
controls/weights, and common-time 2×2×2 triple differences. It preserves every
requested placebo and exports design/sample/provenance evidence. It does not
implement conditional/DR estimators, simultaneous bands or general staggered DDD.
Random fake-group tail fractions are descriptive, not calibrated randomization
p-values. See [`skills/did-analysis/`](../skills/did-analysis/README.md) and the
independent [`experiments/did-skill-validation/`](../experiments/did-skill-validation/README.md).

`volcengine-datapro` is intentionally limited to discovering and calling the
configured `dataPro_search` MCP tool. Discovery is not an authentication check;
only an integer `raw.structuredContent.code` of zero from a real search call is
treated as usable.

### Experimental judgment

A default-off [semantic judgment layer](experimental-judgment.md) can send
Skill text, paper passages, or selected data rows to TypeSafe Jev
(`api.typesafe.ai`, hosted in the United States) when you enable it under
Settings → General and acknowledge the disclosure. Affected Skills:

| Skill | What changes when the matching capability is on |
| --- | --- |
| *(all searchable Skills)* | `skill_suggest` appends up to three semantic recommendations on `search_skills`. Lexical hits are unchanged. The workbench shows experimental chips. |
| `literature-review` | `literature_check` adds `screen_passages` and `check_claims`. Quote location and number/unit comparison stay in the sidecar. `verify_dois` / `crossref_lookup` / `search_openalex` / `expand_citations` / `extract_dois` / `style_pass` are unchanged. Frontmatter lists `api.typesafe.ai` as `host_only`. |
| `text-features` | New Skill. `text_features` turns selected row text into calibrated Noul/Score columns via `host.judge("features.custom", …)`, then reuses `audit-dataset`, `plan-ml-experiment`, and `evaluate-model`. Features are not a human gold standard. Frontmatter lists `api.typesafe.ai` as `host_only`. |

When the capability is off, those helpers return `status: "disabled"` and send
nothing. `OPENAI4S_EXPERIMENTAL_JUDGMENT=0` is the kill switch.

## Writing a Skill

1. Create `skills/<name>/SKILL.md` with a short YAML frontmatter (`name`, `description`, optional `title`, `origin`, `category`, `requirements: [gpu]`) followed by a body of **runnable code examples**. `title` is the name Settings → Skills shows; without it the page shows a name made from the id (`did-analysis` → "DiD analysis"), and the id stays visible beside it and remains the key.
2. Optionally add a `kernel.py` with importable helper functions.
   Skill directories are loaded as pinned namespace packages: executable
   `__init__.py` files are intentionally not run. Put all executable sidecar
   initialization in `kernel.py`, whose exact bytes are hashed and captured.
3. Give the directory its bilingual `README.md` + `README_zh.md` pair
   (`scripts/check_directory_readmes.py` enforces it) and run
   `python scripts/render_skill_install_sections.py` to stamp the pair's
   Install section; `tests/test_skills_installer_contract.py` fails until you do.
4. That's it — the loader discovers it on the next run and surfaces its one-line summary to the agent. Bundled skills (`origin: openai4s`) are read-only; skills you author or import are editable from the UI (**Settings → Skills**).
   A directory whose name starts with a dot is not a Skill: saves and deletes stage their own copies beside a Skill under such names (`.<name>.stage-<id>`, `.<name>.backup-<id>`, `.<name>.delete-<id>`). When the daemon starts it removes each `.backup-` and `.delete-` copy that is over a day old, in the personal Skill directory and in each project's. A copy whose permissions refuse the removal is left as it was; a removal that something else stops part way (a file with an immutable flag, say) leaves the copy part removed. `openai4s doctor` lists under its `skills` check each copy still there and over a day old; a removal that stopped part way can make the copy new again, so the doctor may list it only a day later. A `.stage-` copy left behind by a daemon that stopped mid-save can be removed by hand.

GPU/model Skills (`requirements: [gpu]`) run their heavy step on a remote GPU through [`host.compute`](compute.md); everything else runs directly in the kernel.

### Commercial-use restrictions (G-97)

A Skill whose model weights or data are licensed for non-commercial use only
says so in its frontmatter:

```yaml
commercial_use: restricted
commercial_use_note: The model weights are released for non-commercial research only.
```

`commercial_use: no` and `commercial_use: non-commercial` say the same.
Loading such a Skill always carries a `license_notice`. When Settings → Licensing
records the intended use as commercial, the Skill is not loaded, and none of
its files is read out through `host.skills.read` or the `read_skill_file`
tool, until someone confirms there that they hold a licence allowing that
use. No bundled Skill declares a restriction today; the field is for Skills
you import or write, and for bundled ones whose upstream terms call for it.

Settings → Licensing lists the restricted Skills by the name each goes by:
the bundled ones, the members of a collection, the personal ones, and those
installed for a project. In team mode a member reads the rows of their own
projects; an administrator reads every project's, and is the one who
confirms. A confirmation is recorded for the name and the SHA-256 of the
Skill's `SKILL.md` (`digest`), so a row is one document: the same Skill
installed in several places is one row, two Skills that share a name but
whose `SKILL.md` differ are a row each and are confirmed apart, and a Skill
whose `SKILL.md` changes is refused again until its new row is confirmed.

The declaration is read the way the rest of the frontmatter is read: the key
in any case, the value quoted or not, with a comment after it, or written as
a block scalar. `restricted`, `no` and `non-commercial` restrict, in any case;
any other value declares nothing. The gate covers the
recipe and the files beside it, and the imports of a session's kernel: a
Python kernel a session starts while the Skill is refused cannot import its
`kernel.py` or any other
module in its directory, by any spelling (`<dir>.kernel`, `skills.<dir>.kernel`,
`<collection>.<dir>.kernel`). A kernel reads the licence when it starts, so a
confirmation, or its withdrawal, reaches a kernel already running at its next
start: a restart, a respawn after a crash, and a recovery. A recovery replays
its checkpoint's bootstrap and then judges the licence as it stands when the
recovery runs, so a confirmation given after the checkpoint holds in the
recovered kernel; a recovery that would install a refused Skill's frozen
`kernel.py` fails and says why. The bootstrap a recovery replays imports each
Skill from the directory it named when the checkpointed kernel started, so
under a commercial use intent the recovered kernel also refuses a Skill that
bootstrap imports from another directory than the Skill now installed under
that name, which is the one whose licence was judged (a project Skill added
after the checkpoint under a personal Skill's name, say), or that no Skill is
now installed under, by each spelling that bootstrap imports it under; a
restart imports the Skill installed now. Under that intent a recovery from a
checkpoint whose bootstrap names no directory for each Skill, as 0.1.0's did,
fails. The licence gate is part of the Skill bootstrap a session's kernel
runs: at its first start, a restart, a respawn and a recovery. A background
kernel (`host.exec_background`) and a kernel the Jupyter bridge starts run
no Skill bootstrap, and have no licence gate. A Cell can still read the
Skill's files from disk where its sandbox allows it; what is refused is the
import.

### Network manifest

A Skill declares its network in frontmatter (`capabilities.network.mode`: `none`,
`host_only` with a `domains` list, or `raw_required`). A `host_only` list limits
only the requests the Skill's **own helper code** (its `kernel.py`) makes through
the Host: a helper's `host.web_fetch` / `host.web_search` / `host.bash` URL /
`host.request_network_access` outside the list is refused before it is sent,
and approving it cannot widen the list. The rest of the session is not limited:
native tools (`web_fetch`, `web_search`, `science_search`), the agent's own Cell
code and its `host.bash` keep the session's ordinary network policy. Loading a
`host_only` Skill still needs a kernel whose sandbox blocks raw network, so the
helpers cannot go around the Host; `raw_required` Skills are refused in this
version. See [security.md](security.md) for how a call is attributed.

## Three different things a Skill can give an agent

These look alike in a step card and are mechanically unrelated. Telling them
apart is what stops "the reference is unreadable" from being the wrong
diagnosis.

| | What it does | How | Where it lands |
| --- | --- | --- | --- |
| **SKILL.md loaded** | Pulls the whole recipe into the model's context | `load_skill` (native) / `host.load_skill(...)` | Model context. Step card: *Loading `<name>` skill guidance* |
| **Reference read** | Returns the bytes of ONE file inside the Skill directory | `read_skill_file` (native) / `host.skills.read(name, path)` | Model context. Step card: *Reading `<name>/<path>`* |
| **Sidecar imported** | Makes `kernel.py`'s functions callable | `import <name>.kernel` inside a Python cell | The kernel process, via the sealed import gate |

A recipe that says "read `references/data_contracts.md` before running the
pipeline" needs the second one. Until `read_skill_file` existed, the only route
was `host.skills.read(...)` from inside a Python cell — so an agent working
purely in the tool plane, and a delegated child that never runs a cell most of
all, structurally could not follow that instruction. Its natural fallback,
`read_text_file`, is confined to the session workspace and a Skill directory is
not in it, so the failure surfaced as a path error that reads exactly like "the
file does not exist".

`read_skill_file` maps to the same `skills_read` host method, so nothing about
the safety envelope changes: the Skill allowlist applies (a Skill this agent
may not see is reported as "no such skill", indistinguishable from absent, so
refusals cannot be used to enumerate), capability state applies, and the
loader's containment guard refuses any path — symlinks included — that resolves
outside the Skill directory. Output is bounded at 50,000 characters with an
explicit truncation marker, matching `load_skill`, because a data contract
silently cut mid-table is one the agent half-read while believing it had all of
it.

Only the sidecar import touches the kernel, only it needs a running worker of
the right generation, and only it is invalidated by editing `kernel.py`
mid-session.

## Writable Skill versions and rollback

Bundled `openai4s` Skills remain authoritative and read-only. Writable Skills
have two explicit distribution scopes:

- `personal` lives under `<data_dir>/user-skills` and is available to every
  project unless capability policy disables it;
- `project` lives in a project-identity-isolated overlay and is discovered only
  by a `SkillLoader` scoped to that project. A project Skill overrides a
  same-named personal Skill, but neither can shadow a bundled Skill.

`SkillVersionService` is the narrow stdlib API for installing, upgrading,
publishing, listing history, and rolling back these packages. Every operation
captures `SKILL.md`, the exact `kernel.py` bytes, and bounded resource files.
SQLite stores immutable SHA-256-addressed blobs, an immutable canonical
manifest, and append-only installation events. The active version is changed
with compare-and-swap semantics; the runtime directory is staged and verified
before replacement, and a failed pointer update restores the prior directory.
Newer versions are retained after rollback or deletion.

```python
from openai4s.skills_loader import SkillVersionService

versions = SkillVersionService()
installed = versions.install(
    "assay-qc",
    {
        "SKILL.md": "---\nname: assay-qc\norigin: personal\n---\nQC recipe\n",
        "kernel.py": "def accepted(x): return x >= 0.9\n",
    },
)
history = versions.history("assay-qc")
versions.rollback("assay-qc", installed["version_id"])
```

For project-local content, pass `scope="project", project_id="..."` to the
same methods and construct the runtime loader with the matching `project_id`.
Package ingestion rejects traversal paths, symlinks, oversized files/packages,
invalid UTF-8 documents, trusted-origin claims, and (for install/publish) a
`kernel.py` that fails the compile gate. Draft editors may retain a broken
sidecar as a versioned draft, but publishing still fails closed until it
compiles.

The same lifecycle is available through three named JSON control-tool classes:
`skill_status`, `skill_history`, and `rollback_skill_version`. Status/history
are read-only; rollback declares a runtime mutation, requires approval, is
audited by `HostDispatcher`, and can address only `personal` or the dispatcher's
current `project` scope. Python cells expose the matching
`host.skills.status(...)`, `host.skills.history(...)`, and
`host.skills.rollback(...)` methods.

Every model-authored `host.skills.edit(...)` asks for human approval by default.
This includes `SKILL.md` because its instructions enter later agent prompts, and
`kernel.py` because the compile gate proves only that the sidecar parses, not
that it is trustworthy. In team mode all Host-originated Skill mutations
(`edit`, `publish`, `delete`, and `rollback`) additionally require an
administrator. Project membership continues to authorize the authenticated
human project routes below; it does not authorize a member's model to plant a
recipe or sidecar that another project member may load. A member may roll back
to a retained, recipe-only version whose activation history proves it came
from Web Customize. A project version containing `kernel.py`, or legacy
history whose authoring boundary cannot be proven, requires an administrator
to reactivate it. The compile gate is not an authorization decision.

Customize uses narrow HTTP routes. Personal history/rollback lives at
`/api/v1/skills/<name>/versions` and `/api/v1/skills/<name>/rollback`;
project-local state uses
`/api/v1/projects/<project_id>/skills/<name>/versions` and `.../rollback`. Project IDs are path-scoped and checked against the Store;
bundled Skills never expose a rollback action.

## Importing Skills from GitHub

Settings → Skills → **Import from GitHub** takes `owner/repo[@ref][/path]`
(G-121). The daemon downloads the repository archive through the shared
guarded download (network switch, egress allowlist, SSRF guard on each
redirect; at most 32 MiB) and reads it in memory with the installer's
extraction rules before anything is written: an absolute path, a `..` segment,
a drive letter or a NUL refuses the archive, a link member aborts it, and
member count and file sizes are capped. Every directory holding `SKILL.md` is
offered (plugin-marketplace layouts such as `plugins/*/skills/*` included); you
pick which to import. Each picked Skill is installed as a personal Skill through
the version store with `imported_from: github:owner/repo@<commit>/<dir>` in its
frontmatter and the repository, commit and path in its version metadata, so the
Skills page lists it under **Imported** with its source. A `kernel.py` sidecar
is compile-checked by the install gate and never imported or run; one that does
not compile is refused. A bundled Skill's name or directory wins: that import
is refused. The routes are `POST /api/v1/skills/import/github/scan` and
`.../install` (admin-only in team mode).

## Installing the Skill library elsewhere (`npx`)

A Skill is a recipe, not an OpenAI4S API object, so the library is useful to
any agent that reads Markdown instructions. `tools/skills-installer/` is a
zero-dependency Node CLI available on npm and directly from GitHub. The latest
npm release, `@pku-yuangroup/openai4s-skills@0.3.0`, includes 604 Skills: 43 curated Skills and
561 pinned bioSkills recipes.

```bash
npx @pku-yuangroup/openai4s-skills@0.3.0 list
npx @pku-yuangroup/openai4s-skills@0.3.0 install --all                  # v0.3.0: 43 curated Skills
npx @pku-yuangroup/openai4s-skills@0.3.0 install --collection bioskills # v0.3.0: 561 pinned recipes
npx @pku-yuangroup/openai4s-skills@0.3.0 install alphafold2 --target claude
npx @pku-yuangroup/openai4s-skills@0.3.0 installed
npx @pku-yuangroup/openai4s-skills@0.3.0 uninstall --all
```

`npx @pku-yuangroup/openai4s-skills <command>` selects the latest npm release. The GitHub form
follows the repository's default branch, whose current catalog contains 618
Skills (57 curated + 561 pinned bioSkills):

```bash
npx github:PKU-YuanGroup/OpenAI4S install --all                  # the 57 curated Skills
npx github:PKU-YuanGroup/OpenAI4S install --collection bioskills # the 561 pinned recipes
```

Every curated Skill page
and the collection root under `skills/` carry an **Install** section with their
own name already filled in, rendered and checked by `scripts/render_skill_install_sections.py`, so you can
install from whichever page you landed on and a new Skill directory cannot land
without one.

**Targets.** `--target claude` → `~/.claude/skills`, `--target claude-project`
→ `./.claude/skills`, `--target openai4s` → `<data_dir>/user-skills` (honouring
`OPENAI4S_DATA_DIR`), or `--dir <path>` for anything else. Targets are
repeatable. With none given the command picks `claude` when `~/.claude` exists
and `openai4s` otherwise — detection, not preference — and prints the resolved
absolute path before writing.

**Discovery is the loader's rule, restated.** A directory is a Skill when it
holds `SKILL.md`; a directory holding `COLLECTION.json` is a collection whose
members sit one level below and are addressable by name like any other Skill.
Neither side hardcodes a directory name, so a new bundled collection is
installable the moment its marker exists.

**Source.** The npm package carries `skills/` (about 6.5 MiB packed), so the
common path needs no second download; `--remote`, `--repo`, or `--ref` fetch
the source tarball from codeload.github.com instead, cached per ref under
`~/.cache/openai4s-skills`. A download records the ref, the URL, and the
SHA-256 of the tarball it actually received — not a commit SHA, because
resolving a branch to a commit is a second request whose answer nothing checks
against the archive that was unpacked. `--ref <commit-sha>` is the
reproducible form.

**What it will not do.** It will not overwrite a Skill whose files no longer
match the SHA-256 the manifest recorded, will not remove a file it did not
write, and will not extract an archive member whose path escapes the target —
absolute paths, `..`, drive letters and NUL are rejected, and a link member
aborts the extraction rather than being skipped.

**For an OpenAI4S user this is mostly redundant.** A wheel built from this
checkout ships all 618 Skills and a bundled Skill takes precedence over a same-named one in
`<data_dir>/user-skills`. The command exists to put these recipes in front of
an agent that is not OpenAI4S.

Its gates are `node tools/skills-installer/selftest.mjs` (behaviour and
extraction safety), `node tools/skills-installer/check_package.mjs` (the npm
manifest still ships the CLI and the Skill tree), and
`tests/test_skills_installer_contract.py` (the assumptions the CLI makes about
`skills/` and `package.json`, asserted with no Node required).
