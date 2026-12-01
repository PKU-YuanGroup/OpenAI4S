/**
 * G-20: the R packages the managed `r` environment ships, so a failed R cell
 * can say whether building it would fix the failure.
 *
 * The same set as `openai4s.kernel.environments.managed_r_packages()` (the
 * direct `r-*` entries of `envs/r.yml` plus the tidyverse members), in its
 * normalized form; `tests/test_managed_r_parity.py` fails when the two drift.
 */
export const MANAGED_R_PACKAGES: readonly string[] = [
  "broom",
  "cli",
  "conflicted",
  "data-table",
  "dbplyr",
  "dplyr",
  "dtplyr",
  "forcats",
  "ggplot2",
  "googledrive",
  "googlesheets4",
  "haven",
  "hms",
  "httr",
  "jsonlite",
  "knitr",
  "lme4",
  "lubridate",
  "magrittr",
  "modelr",
  "pillar",
  "purrr",
  "ragg",
  "readr",
  "readxl",
  "reprex",
  "rlang",
  "rmarkdown",
  "rstudioapi",
  "rvest",
  "stringr",
  "survival",
  "survminer",
  "tibble",
  "tidyr",
  "tidyverse",
  "xml2",
];

const MANAGED = new Set(MANAGED_R_PACKAGES);

/** `pkgscan.normalize_pkg`: runs of `-`, `_`, `.` become one `-`, lower case. */
export function normalizeRPackage(name: string): string {
  return String(name || "")
    .trim()
    .replace(/[-_.]+/g, "-")
    .toLowerCase();
}

/** Whether the managed R environment ships `name` (e.g. `data.table`). */
export function managedRProvides(name: string): boolean {
  return MANAGED.has(normalizeRPackage(name));
}
