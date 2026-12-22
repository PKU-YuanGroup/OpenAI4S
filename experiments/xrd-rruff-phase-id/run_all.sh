#!/bin/bash
# Regenerate all archived results and verify them (sequential, ~25 min on 1 CPU). Run after fetch_inputs.py.
set -e
cd "$(dirname "$0")"
python -P run_experiment.py --variant default
python -P run_experiment.py --variant reference
python -P calibrate_mixture_flag.py
python -P verify_experiment.py "$@"
