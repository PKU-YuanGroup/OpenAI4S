"""Shared constants for the BYOC provider runtime.

Kept in one place so the resident, the control channel, and any provider shim
all agree on the same wire limits, exit codes, and sandbox paths.
"""

from __future__ import annotations

import re

# ── stream / harvest limits ──────────────────────────────────────────────────
TAIL_BYTES = 8 * 1024
TAIL_RING_BYTES = 256 * 1024
CHUNK = 64 * 1024
IDLE_TIMEOUT_S = 15 * 60
# Compressed-bytes default if the host omits output_cap_bytes (it normally
# doesn't). Intentionally 2x the host's 5 GiB decompressed cap.
COMPRESSED_CAP_DEFAULT = 10 * 2**30

# ── the exchange directory ───────────────────────────────────────────────────
# How the name of the directory begins through which the host and the helper
# exchange files. It is not a path: the host decides where to make the directory
# (`_exchange_dir` in `openai4s/compute/manager.py`) and starts the helper on it.
#
# The files of an install can be replaced while its host goes on running. A helper of
# 1.0.4 or before must not serve a host of now: it knows of no directory for each job,
# would run them all in `/work` itself, and the host would take what the last one left
# there for the results of each. It takes only a directory with the former name.
STAGE_PREFIX = "openai4s-byoc-exchange-"
# A host of that time is still served. Its requests are for `/work` itself.
FORMER_STAGE_PREFIX = "openai4s-byoc-stage-"

# ── sandbox paths ────────────────────────────────────────────────────────────
# Remote workdir under the provider sandbox; the wrapper + harvest paths are
# all relative to this. A local-subprocess simulator may rewrite it for tests.
WORK = "/work"

# ── exit codes ───────────────────────────────────────────────────────────────
EXIT_PROTOCOL = 70  # auth-handshake violation or signal — sysexits.h EX_SOFTWARE
EXIT_UNCONFINED = 71  # oneshot self-enforced confinement check failed

# ── fd-3 control channel (repl mode only) ────────────────────────────────────
# The per-op oneshot helper reads its credential from stdin (read_auth(fd=0))
# and writes nothing back; it has no fd-3. The repl kernel uses fd-3 because
# its stdin/stdout are the cell-execution channel, so the bidirectional
# ready/auth/event side-band needs a separate fd. fd 3 is a host-owned
# socketpair end carrying newline-framed JSON, 256 KiB line-capped on both
# sides.
FD_CTRL = 3
LINE_CAP = 256 * 1024

# ── classification ───────────────────────────────────────────────────────────
# .job_env keys that look like forwarded credentials (the only values worth
# scrubbing from stdout/stderr tails — agent-supplied job_env values aren't).
CRED_KEY_RE = re.compile(
    r"(?i)(?:^|_)(?:TOKEN|SECRET|KEY|PASS(?:WORD|WD)?|PWD|PW|PAT|CREDENTIAL|AUTH|BEARER|COOKIE)(?:_|$)"
)
# Provider/cloud secret env-var prefixes scrubbed from the process environment
# BEFORE any provider module is imported (see scrub_secret_env). This is the
# provider-agnostic baseline; each provider additionally declares its own
# `secret_env_prefixes`, which the resident prologue folds in. Names matching
# CRED_KEY_RE (e.g. *_API_KEY, *_TOKEN) are scrubbed regardless of prefix, so
# this list only needs the secret-bearing prefixes whose var NAMES are not
# already credential-shaped (e.g. a bare `NGC_` / `INFER_` namespace).
BASELINE_SECRET_PREFIXES = (
    "NGC_",
    "NVIDIA_",
    "HF_",
    "HUGGING",
    "INFER_",
    "AWS_",
    "AZURE_",
    "GCP_",
    "GOOGLE_APPLICATION",
    "OPENAI_",
    "ANTHROPIC_",
    "GEMINI_",
    "COHERE_",
    "REPLICATE_",
    "MODAL_",
    "WANDB_",
    "OPENAI4S_LLM_",
    "OPENAI4S_ARK_",
    "OPENAI4S_CLAUDE_",
    "OPENAI4S_CHATGPT_",
    "OPENAI4S_GEMINI_",
    "OPENAI4S_DEEPSEEK_",
)
BASE_ERROR_KINDS = frozenset(
    {
        "not_found",
        "unauthorized",
        "rate_limited",
        "quota_exhausted",
        "invalid_request",
        "transient",
        "image_build_failed",
        "network_denied",
        "network_bridge_down",
        "ownership_mismatch",
        "provider_degraded",
        "result_rejected",
    }
)
# How a submit is refused because the sandbox it names is not there, or is not
# ours. To the host every kind but `transient` means that nothing of the job has
# started, and these two that it may send it to a new sandbox. To a poll or a stop
# `not_found` says that the provider does not know the sandbox, and no more: asked
# with other credentials, or as another Docker, it would not know one that runs.
SANDBOX_GONE_KINDS = frozenset({"not_found", "ownership_mismatch"})
