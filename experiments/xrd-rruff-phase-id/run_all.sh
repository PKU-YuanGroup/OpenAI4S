#!/bin/bash
# Rerun everything into a temporary directory and compare it with the archived results (sequential, ~25 min on 1 CPU).
# Run after fetch_inputs.py. results/ is never overwritten, except verification.json; the README says how to replace it.
set -e
cd "$(dirname "$0")"
out="$(mktemp -d)"
trap 'rm -rf "$out"' EXIT
python -P calibrate_mixture_flag.py --out "$out"
cmp "$out/mixture_flag_calibration.json" results/mixture_flag_calibration.json
python -P verify_experiment.py "$@"  # reruns both variants of run_experiment.py
