# Bundled Skills

[中文说明](README_zh.md)

This tree exposes 618 bundled Skills: 57 curated OpenAI4S recipes plus the 561
recipes in the pinned GPTomics/bioSkills collection. A Skill is a recipe—code
plus the operational knowledge needed to run it—not a provider JSON Tool.
Disclosure is progressive: curated Skills receive one summary line each, while
the large third-party collection receives one line total and expands through
search or exact loading. Only a selected Skill's `SKILL.md` and optional
`kernel.py` sidecar are loaded.

## Install

These recipes are not OpenAI4S-specific, and every Skill page below repeats this
section with its own name filled in. With Node 18+ and `git` on `PATH` (npm
resolves a `github:` spec through it), and nothing cloned:

```bash
npx github:PKU-YuanGroup/OpenAI4S install --all --target claude
npx github:PKU-YuanGroup/OpenAI4S install --collection bioskills --target claude
npx github:PKU-YuanGroup/OpenAI4S install alphafold2 boltz --dir ./my-skills
```

`--target claude` writes to `~/.claude/skills`, `claude-project` to
`./.claude/skills`, `openai4s` to `<data_dir>/user-skills`, and `--dir <path>`
to anywhere you name. The resolved absolute path is printed before anything is
written there, and `--dry-run` stops at that plan. A reinstall refuses to
overwrite a copy you have edited or one it did not install, and `uninstall`
removes only the files it wrote. To install recipes included in the npm release,
use `npx @pku-yuangroup/openai4s-skills …`. The npm catalog can differ from this
repository; use `@pku-yuangroup/openai4s-skills@0.3.0` to fix the release at 604
Skills (43 curated + 561 bioSkills).

Without Node, one directory comes out of the source tarball on its own, and
`python3 -m zipfile -c <name>.zip <name>` turns it into something an upload
field will take. The tarball is the whole repository (over 100 MB), and the pipe
is a POSIX shell recipe (macOS, Linux, WSL):

```bash
curl -L https://codeload.github.com/PKU-YuanGroup/OpenAI4S/tar.gz/refs/heads/main \
  | tar -xz --strip-components=2 OpenAI4S-main/skills/alphafold2
```

The click-through form of that same download is the
[repository zip](https://github.com/PKU-YuanGroup/OpenAI4S/archive/main.zip),
which is also the route to take on Windows: extract it and copy `skills/<name>/`
out. If you already run OpenAI4S there is nothing to install — the wheel ships
every Skill in this tree, and a bundled Skill takes precedence over a same-named
copy in `<data_dir>/user-skills`. Targets, provenance, and what the installer
refuses to do:
[`../tools/skills-installer/`](../tools/skills-installer/README.md).

## Subdirectories

| Directory | Responsibility |
| --- | --- |
| [`is-research-design/`](is-research-design/) | IS theory, constructs and rival explanations; design-science principles and evaluation plans, adapted from pinned MISQ methods/theory guidance with attribution. Reuses existing literature and causal-analysis Skills. |
| [`is-survey-measurement/`](is-survey-measurement/) | Survey constructs, item coding, ordinal CFA/SEM and measurement invariance, adapted from AlterLab's MIT psychometrics module. Statistical packages remain optional kernel dependencies. |
| [`is-qualitative-analysis/`](is-qualitative-analysis/) | Interview/case-study evidence, codebook versus reflexive thematic analysis, and bounded nominal coding-agreement diagnostics, adapted from AlterLab with traceable sources. |
| [`did-analysis/`](did-analysis/) | Audited traditional DiD, dynamic event studies, fake-time/fake-group placebo checks and bounded staggered group-time ATT or common-time triple differences; explicit researcher design, assignment clusters, sample loss and uncertainty. |
| [`raman-phase-identification/`](raman-phase-identification/) | Raman phase identification against a multi-specimen library: fluorescence baseline removal, ranking by best-matching specimen with margin-based confidence, and a data-driven 1-3 phase decision by NNLS plus unique-peak evidence with dev-calibrated thresholds; held-out top-1 0.779 on 670 measured RRUFF spectra (shipped mineral_spectra_analysis 0.397). |
| [`trpl-decay-analysis/`](trpl-decay-analysis/) | TCSPC photoluminescence decays: pile-up, inter-pulse carry-over and background checks, t(1/e) by stated definition with Poisson-bootstrap intervals, Poisson-likelihood multi-exponential tail fits, and a global thin-film rate-equation fit that reports k2 only after grid-convergence, known-truth recovery and profile checks; validated on Oxford and Bath measured decays. |
| [`sem-particle-analysis/`](sem-particle-analysis/) | SEM particle segmentation and sizing: info-bar removal, Cellpose-SAM (GPU) or a CPU fallback, regime diagnostics (particle size in px, crowding), an explicit model-independent edge level, nm size tables with bootstrap intervals, and few-shot fine-tuning on the researcher's own partially outlined images; validated with session-grouped CV on 153 Aversa scans and across labs on nPSize (BAM, LNE). |
| [`xrd-phase-identification/`](xrd-phase-identification/) | Single-phase powder XRD identification against RRUFF DIF peak lists: d-spacing conversion to the query wavelength, ALS background, shift-tolerant correlation, ranked minerals with ambiguity / low-score flags; validated held-out on 383 measured RRUFF patterns. |
| [`panel-data-preprocessing/`](panel-data-preprocessing/) | Profile-guided or researcher-chosen fit-only cleaning and category/text encoding, explicit panel construction, calendar/window audits and visual persistent-change discovery. Records imputation and distinguishes documented events, exposure transitions and exploratory candidates; estimates no causal effect. |
| [`admet_genetic/`](admet_genetic/) | A genetic loop over seed SMILES, scored with RDKit descriptors, QED, SA-Score, and ADMET-AI. The sidecar ships no GA engine on purpose: mutation, crossover, filters, and scoring weights are yours to design for the objective at hand. Every logged candidate must carry the lineage that produced it. |
| [`alphafold2/`](alphafold2/) | AF2 and AF2-Multimer through the ColabFold `colabfold_batch` runner, so a prediction is one FASTA and one command instead of a local database mount. The MSA comes from the public MMseqs2 server, which means the sequence is sent there. Proteins only. For ligands or nucleic acids, route to `boltz`, `chai1`, or `openfold3`. |
| [`audit-dataset/`](audit-dataset/) | The check to run before anything is trained or published: schema drift, missingness, duplicate rows and IDs, target imbalance, and entities shared across train, validation, and test. Pure stdlib. A clean structural audit still says nothing about whether the data is representative or the labels are right. |
| [`bioprobench/`](bioprobench/) | Scoring a model's protocol reasoning against the BioProBench benchmark: question answering, step ordering, error correction, generation, and LLM-judged error reasoning. The contract is the trap — it scores one file that already merges ground truth into each model response, and a plain model-output file returns zeros under `"status": "failed"`. Check `Failed_Rate`. |
| [`bioskills/`](bioskills/) | A pinned, read-only import of all 561 MIT-licensed GPTomics/bioSkills recipes across 63 bioinformatics categories. Its bilingual boundary docs, upstream license, and SHA-256 manifest preserve provenance; individual recipes remain searchable/loadable without placing 561 descriptions in every system prompt. |
| [`boltz/`](boltz/) | Open-weights co-folding of protein, DNA, RNA, and ligand chains, with an optional small-molecule affinity head. Among the four co-folders it is the default for binder-validation campaigns: fully open MIT weights and the fastest sampler. |
| [`borzoi/`](borzoi/) | DNA in, predicted assay coverage out: RNA-seq, CAGE, DNase, and ChIP tracks over roughly 524 kb windows. Score a non-coding variant by running ref and alt windows and comparing the per-track delta. Reach for `evo2` instead when you want sequence likelihood rather than assay tracks. |
| [`catalyst_sar_screening/`](catalyst_sar_screening/) | Single-atom-catalyst SAR on graphene M–N–C sites, hard-locked to FAIRChem UMA. Heuristics, lookup tables, and other MLIPs are forbidden, and so is handing the repo's committed demo outputs to a user as a result: every answer must come from a fresh pipeline run. If the weights hub is unreachable it stops and asks rather than substituting a method. |
| [`chai1/`](chai1/) | The same co-folding surface as `boltz` from a different model, which is the point: run both and keep the designs that pass either. Its Python entry point makes it the easier of the two to drive from inside a loop, and Apache-2.0 explicitly permits commercial use. |
| [`diffdock/`](diffdock/) | Blind docking. No search box: the diffusion model places the ligand anywhere on the surface, and a confidence head ranks the samples. That confidence tracks pose correctness, not binding free energy, and the values are not comparable across complexes, so pair it with a scorer before triaging hits. |
| [`esmfold2/`](esmfold2/) | The Biohub ESM release: all-atom co-folding that works from a single sequence, plus the ESMC language models for embeddings, mutation scoring, and contacts. Pick it over the other co-folders when you can live without an MSA. |
| [`evaluate-model/`](evaluate-model/) | Held-out scoring for binary classification and regression, with tie-aware ROC AUC and a deterministic bootstrap. Half of it is discipline rather than arithmetic: choose the metric before seeing the test set, compare against a baseline, check subgroups. Bootstrap intervals describe sampling variability and do not correct leakage or dataset shift. |
| [`evidence-walkthrough/`](evidence-walkthrough/) | The reference end-to-end pass, and the one to run first: fixed query, local analysis, versioned artifacts that declare the inputs they were derived from, then a session package a recipient verifies with `openai4s verify-package` and no daemon. The accessions are fixed so two runs are comparable, which is also what makes it usable as a benchmark case. A pass means the package is intact, not authentic — the format carries no signature. |
| [`evo2/`](evo2/) | A long-context DNA language model. Per-nucleotide likelihoods for variant-effect scoring, embeddings of genomic windows, and generation from a prefix. It gives sequence probability, where `borzoi` predicts the assay tracks. |
| [`example_stats/`](example_stats/) | The worked example of a user-authored Skill (`origin: personal`), and a usable one: mean, std, median, quantiles, z-scores, and Pearson correlation over plain Python lists, no NumPy or pandas. Read this one when you are about to write your own. |
| [`fair-esm2/`](fair-esm2/) | Meta's ESM-2 through the `fair-esm` package: per-residue and per-sequence embeddings, masked-LM mutation scoring, contact prediction. Mind the namespace collision. `fair-esm` and the Biohub fork behind `esmfold2` both import as `esm` and are different libraries. |
| [`figure-composer/`](figure-composer/) | The middle tier of the three figure Skills: make one multi-panel figure good. It turns a one-sentence claim into a panel outline on a 12-column grid, fans out a sub-agent per panel, tiles and letters the result, then runs an adversarial composite review for at most three rounds. |
| [`figure-style/`](figure-style/) | The inner tier: the rules for one plot. Deliberately a checklist and not a house look, covering data fidelity, label economy, chart choice by data shape, and a render-then-verify pass. The correctness sections bind everywhere; the aesthetic sections are defaults a deliberate alternative can override. Every panel sub-agent loads this. |
| [`indication-dossier/`](indication-dossier/) | Five resumable phases that build a dossier on one indication framed as a patient population rather than a disease: who they are, epidemiology, biology, standard of care, regulatory precedent, landmark trials. It expects the clinical-trials and pubmed MCP servers and falls back to web search against the public sources when they are not connected. |
| [`ligandmpnn/`](ligandmpnn/) | Inverse folding when the design surface is not protein alone. Small molecules, nucleic acids, and metals are atoms the network can see, and `proteinmpnn` would simply ignore them. Its runner is also the one that threads designed sequences back onto the structure and writes PDBs. |
| [`literature-review/`](literature-review/) | From "what is the seminal paper for X" to a full multi-source review. The discipline is the content: retrieve before writing, resolve every DOI instead of recalling it, check CrossRef for retractions, and produce paragraphs that open on your synthetic claim rather than on an author's name. |
| [`mineral_spectra_analysis/`](mineral_spectra_analysis/) | Unmixing the Raman spectrum of an unknown mineral mixture. Preprocess once, then loop: detect residual peaks, match the library, refit all components with NNLS, subtract. The blind loop must not read `truth.json`; ground-truth evaluation is a separate step that only runs once the answer is fixed. |
| [`molecular-dynamics/`](molecular-dynamics/) | OpenMM simulation and MDAnalysis trajectory analysis for protein/small-molecule systems: preparation, minimization, staged NVT/NPT, RMSD/RMSF, contacts, and relative free-energy surfaces. Imported from K-Dense-AI/scientific-agent-skills; force fields, sampling limits, periodic geometry, and provenance stay explicit. |
| [`openfold3/`](openfold3/) | An Apache-2.0 reproduction of AlphaFold3, so this is the co-folder to reach for when AF3-faithful behaviour is the point. Weights are gated on HuggingFace and need an accepted access form. The MSA server is on by default, so the sequence leaves the machine unless you opt out. |
| [`paper-narrative/`](paper-narrative/) | The outermost figure tier, and it starts a step earlier than expected: it reads the manuscript and the whole deck, then a handling-editor reviewer answers whether Figure 1 would get the paper sent out. Out comes the arc, panels sitting in the wrong figure, analyses that are missing, and what to kill. The brief it derives from your manuscript is model-generated, so review it before acting. |
| [`pdf-explore/`](pdf-explore/) | Parse a PDF once in the kernel and keep the page text, then work from an outline, relevance search, per-page extraction, and figure crops. Built for answers that draw on several places at once, or on every page. For a single lookup of one to four pages you will quote immediately, skip it and read the pages directly. |
| [`plan-ml-experiment/`](plan-ml-experiment/) | What gets written down before training starts: hypothesis, baseline, metric, decision rule, and a split boundary that survives grouped or chronological structure. Reproducibility is mechanical here, resting on config fingerprints, dataset checksums, recorded seeds, and artifact manifests. Determinism does not prove validity, and repeating one biased split does not repair it. |
| [`protein-design-mcp/`](protein-design-mcp/) | Composing the bundled protein-design MCP tools rather than driving any one model: target-conditioned binder backbones, constrained sequence design, monomer and complex prediction, physical scoring and relaxation, sequence-naturalness scoring, minimization, and reproducible candidate comparison. It states its own boundary — the RFdiffusion tool behind it requires target hotspots and expresses no epitope-free, motif-scaffolding, unconditional or membrane-aware generation — and vendors no weights or GPU environment; the connector and its backends are configured separately. |
| [`protein-mutation-enhancement/`](protein-mutation-enhancement/) | An orchestration layer, not a model. It builds deterministic mutant libraries with stable IDs such as `A12V+G47D`, merges sequence, structure, property, and assay scores into one ranking, and decides whether a gain-of-function round stops or expands. The heavy model calls are delegated to `fair-esm2` and `esmfold2`. |
| [`proteinmpnn/`](proteinmpnn/) | The default inverse-folding step when the design surface is protein only: backbone geometry in, sequence out, small enough to run on CPU for a handful of designs. It writes sequences and nothing else, so use the `ligandmpnn` runner if you need threaded PDBs, and switch skills as soon as a cofactor or soluble expression is in play. |
| [`reaction-atom-mapping/`](reaction-atom-mapping/) | RXNMapper atom correspondence and changed-bond extraction for a complete reaction. It requires both reaction sides and must not be used as a target-only retrosynthesis model or feasibility test. |
| [`reaction-condition-recommendation/`](reaction-condition-recommendation/) | Parrot condition hypotheses for a fixed reaction, preserving checkpoint-specific label vocabularies and temperature support while separating model output from literature or ELN evidence. |
| [`reaction-forward-prediction/`](reaction-forward-prediction/) | ReactionT5v2 forward product prediction and round-trip recovery checks for proposed retrosynthetic steps. Product rank is model agreement, not experimental feasibility. |
| [`reaction-yield-estimation/`](reaction-yield-estimation/) | Bounded ReactionT5v2 yield screening for fully specified reactions, with an explicit domain gate and no route-wide success-probability claim. |
| [`rfdiffusion/`](rfdiffusion/) | Backbone generation for de novo binders, hotspot conditioning, and motif scaffolding. The recipe fixes Hydra quoting and contig semantics, preserves `.trb` mappings and batch provenance, and requires downstream sequence design plus independent monomer/complex validation; generation alone is not binding evidence. |
| [`remote-compute-modal/`](remote-compute-modal/) | G-81: dispatch jobs to Modal Sandboxes on the user's own Modal account, with or without a GPU, through the same submit, poll and harvest contract as every byoc provider. Needs the `modal` package in the daemon's interpreter and a Modal token pair, which reaches the confined helper over its credential channel only. Not yet exercised against the live Modal service. |
| [`remote-compute-nvidia/`](remote-compute-nvidia/) | Dispatch to NVIDIA NIM in either of two forms that share one job contract. `self_hosted` runs an nvcr.io container on your own GPU; `hosted` needs no GPU but every job request leaves for NVIDIA's managed gateway. Only the declared key variables are forwarded to the confined helper, and they are scrubbed from the log tails that leave the sandbox. |
| [`remote-compute-ssh/`](remote-compute-ssh/) | The orchestration half of running on the user's own SSH or SLURM host: partitions, env activation, job scripts, staging, harvest, recovery. Not the science. Each submit puts an approval modal in front of the user and spends their allocation, so the shape of a good run is to read what is already known about the host, ask once for what is not, land the first submit, and write down what you learned. |
| [`retrosynthesis_planning/`](retrosynthesis_planning/) | The multi-step scientific task: AiZynthFinder searches from a target to a declared stock, after which routes are normalized, de-duplicated, ranked, structurally audited, and rendered for chemist review. Single-step, forward, mapping, condition, and yield questions have their own Skills. |
| [`scgpt/`](scgpt/) | A transformer foundation model for single-cell data: cell embeddings for clustering, zero-shot or fine-tuned cell-type annotation, and gene-level representations for perturbation or GRN work. Checkpoints are raw directories rather than HuggingFace repos. The code is MIT and no source states a license for the weights. |
| [`single-cell-rna-analysis/`](single-cell-rna-analysis/) | CPU-first Scanpy workflow for cell-called human/mouse 10x scRNA-seq and snRNA-seq counts: single-sample descriptive QC/clustering or donor-aware comparative inference, explicit-only Harmony, evidence-assisted annotation, checkpoints and a checksummed result bundle. |
| [`skill-authoring/`](skill-authoring/) | G-124: walks the agent through turning a workflow the user wants to reuse into a personal Skill with the Host authoring API (`host.skills.edit` writes a draft with a declared network mode, an optional `kernel.py` is fixed until its compile gate passes, `host.skills.publish` promotes it to `personal`), and through drafting a specialist's fields for the user to add in Settings → Specialists, since no Host call creates one. |
| [`scvi-tools/`](scvi-tools/) | The probabilistic counterpart to `scgpt`: scVI for a batch-corrected latent space, scANVI for label transfer from a partly annotated reference, and Bayesian differential expression. It needs raw integer UMI counts. For spatial deconvolution or mapping, use cell2location, DestVI, or Tangram instead. |
| [`solublempnn/`](solublempnn/) | ProteinMPNN's architecture retrained on a soluble-PDB subset, which shifts the output away from the surface hydrophobics the full-PDB model happily places. Reach for it when designs are aggregating or going to inclusion bodies. It trades a few points of native recovery for that bias, and a sequence-only prior is not a solubility measurement. |
| [`single-step-retrosynthesis/`](single-step-retrosynthesis/) | RetroChimera one-step precursor proposals through the existing isolated, manifest-checked Syntheseus adapter. It deliberately stops before stock search or recursive route planning. |
| [`using-model-endpoint/`](using-model-endpoint/) | Documents a planned endpoint-scoped inference workflow: a Python kernel whose egress is scoped to one registered endpoint, with `BASE_URL` preloaded and no job lifecycle. The current Host implements endpoint registration and probes, but does not wire this provider into `ComputeManager` or create the scoped kernel yet. |
| [`target_druggability_screening/`](target_druggability_screening/) | Preliminary target and ligand screening from STRING and BindingDB, optional RDKit descriptors, and a dossier preserving source snapshots, unknowns, and assay limitations. |
| [`volcengine-datapro/`](volcengine-datapro/) | A deliberately narrow MCP recipe for professional-dataset search: discover `dataPro_search`, make the real query call, and accept only an integer structured result code of zero as usable. Tool discovery alone is never an authentication verdict. |
| [`text-features/`](text-features/) | Experimental text feature engineering: the main model proposes Noul/Score questions, TypeSafe Jev turns each selected row into calibrated numeric columns, and the sidecar reuses `audit-dataset` / `plan-ml-experiment` / `evaluate-model` so the test split is judged once after freeze. Features keep their source question and are not a human gold standard. |

## Where this fits

- `openai4s/skills_loader/` discovers these directories. When a writable user
  Skill declares a name a bundled one already owns, the bundled Skill keeps it.
- A directory holding `COLLECTION.json` is one catalog entry rather than N peer
  Skills, and its members live one level below it. The marker is the whole rule:
  no directory name or retrieval policy is hardcoded in the loader, and a
  writable package may not claim a member directory either.
- Everything here is a read-only application resource. User-authored Skills live
  under the configured data directory and cannot replace a bundled name.
- A `kernel.py` sidecar holds definitions only. It is compile-checked before use
  and then injected into the scientific Python kernel; it must not add a hard
  dependency to the core.
- Provider shims are trusted extension code and run across compute or endpoint
  boundaries documented elsewhere. A manifest on its own does not make a
  capability operational.
