# Experiments

[中文说明](README_zh.md)

Research experiments with separate source data, executable code, results and explicit reproduction scope. These are local research artifacts, outside the production import graph and the bundled Skill package. Large generated data files that a rerun reproduces byte for byte are not tracked: each experiment's README gives the run command that regenerates them and the `generated-files.sha256` check.

## Contents

- `did-arxiv-replication/`: two arXiv DiD methods checked against official public examples, using the panel-data-preprocessing Skill. See [the experiment](did-arxiv-replication/README.md).
- `panel-cleaning-synthetic/`: fixed-seed random panels testing fit-only cleaning, encoding, window readiness and visual event discovery against a separately retained generation truth. See [the experiment](panel-cleaning-synthetic/README.md).
- `did-skill-validation/`: Prespecified synthetic DiD, placebo, event-study and derivative analyses with independent cluster-inference comparisons and repeated fixed-seed simulations. [the experiment](did-skill-validation/README.md).
- `raman-rruff-phase-id/`: the raman-phase-identification Skill on 670 measured RRUFF RAW spectra (query specimens removed from the library) and 260 two- and three-phase mixtures of measured spectra, against the shipped mineral_spectra_analysis Skill on the same files; thresholds calibrated on a separate development split. See [the experiment](raman-rruff-phase-id/README.md).
- `trpl-tcspc-validation/`: the trpl-decay-analysis Skill on 15 measured Oxford TCSPC decays (pile-up against the authors' values, t(1/e) definitions), 7 Bath 715 temperatures against an independent reference, and a global rate-equation assessment with a known-truth copy of the design. See [the experiment](trpl-tcspc-validation/README.md).
- `sem-particle-validation/`: the sem-particle-analysis Skill on the Aversa/NFFA instance set (153 expert-verified scans; zero-shot vs session-grouped 3-fold fine-tuning) and across labs on nPSize SEM (BAM, LNE; zero-shot, Aversa-trained and few-shot models, with and without the explicit edge level). See [the experiment](sem-particle-validation/README.md).
- `xrd-rruff-phase-id/`: held-out powder XRD phase identification of 383 measured RRUFF patterns with the xrd-phase-identification Skill, a mixture-flag test and full rerun verification. See [the experiment](xrd-rruff-phase-id/README.md).
