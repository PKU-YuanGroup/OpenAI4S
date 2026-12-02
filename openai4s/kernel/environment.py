"""Sanitized environment construction for scientific kernel workers.

Kernel code is intentionally powerful, but it must not inherit credentials
owned by the daemon.  Build the worker environment from a small, explicit
allowlist instead of copying :data:`os.environ`: LLM/provider keys, cloud
tokens, OAuth material, password/credential variables, agent sockets, and
dynamic-loader injection settings therefore never cross the process boundary.

The resulting mapping is also inherited by subprocesses launched from a cell
(including ``host.bash``), unless the cell explicitly obtains and injects a
credential through a Host broker.  This module is pure stdlib and contains no
protocol or process-lifecycle code.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path

# Exact host variables that are safe and useful in a non-interactive science
# runtime.  Keep this list deliberately boring: adding a name here is a trust
# decision because every program launched by a kernel will inherit it.
_RUNTIME_ALLOWLIST = frozenset(
    {
        # User/runtime identity and command resolution.
        "HOME",
        "USER",
        "LOGNAME",
        "SHELL",
        "PATH",
        "TERM",
        "COLORTERM",
        "NO_COLOR",
        # Locale and time-zone configuration.
        "LANG",
        "LANGUAGE",
        "LC_ALL",
        "LC_ADDRESS",
        "LC_COLLATE",
        "LC_CTYPE",
        "LC_IDENTIFICATION",
        "LC_MEASUREMENT",
        "LC_MESSAGES",
        "LC_MONETARY",
        "LC_NAME",
        "LC_NUMERIC",
        "LC_PAPER",
        "LC_TELEPHONE",
        "LC_TIME",
        "TZ",
        # Temporary-directory and platform runtime paths.
        "TMPDIR",
        "TMP",
        "TEMP",
        "SYSTEMROOT",
        "WINDIR",
        "COMSPEC",
        "PATHEXT",
        "USERPROFILE",
        # TLS trust stores.  Proxy variables are intentionally absent because
        # proxy URLs frequently embed credentials.
        "SSL_CERT_FILE",
        "SSL_CERT_DIR",
        "REQUESTS_CA_BUNDLE",
        "CURL_CA_BUNDLE",
        # Where on-demand ``pip install`` puts packages, so a cell can import
        # what the Host just installed.  Distributions that cannot write to
        # their own interpreter (the signed macOS .app) redirect pip to a
        # private user site; the worker must resolve that same directory or the
        # install is invisible to the code that asked for it.  It carries no
        # credential.  (``PYTHONPATH`` stays excluded and is synthesized below:
        # an inherited one is arbitrary import-time code injection.)
        "PYTHONUSERBASE",
        # Reproducible/headless scientific runtime controls.
        "MPLBACKEND",
        "MPLCONFIGDIR",
        "OMP_NUM_THREADS",
        "OMP_THREAD_LIMIT",
        "MKL_NUM_THREADS",
        "OPENBLAS_NUM_THREADS",
        "NUMEXPR_NUM_THREADS",
        "VECLIB_MAXIMUM_THREADS",
        "BLIS_NUM_THREADS",
        "CUDA_VISIBLE_DEVICES",
        "HIP_VISIBLE_DEVICES",
        "ROCR_VISIBLE_DEVICES",
    }
)

# These OPENAI4S settings are read by code that genuinely runs inside the
# worker.  Provider/model/network credentials and host-only toggles do not
# belong here.  OPENAI4S_KERNEL_MODE and OPENAI4S_WORKSPACE are synthesized
# below and cannot be overridden by the daemon environment.
_TRUSTED_OPENAI4S_ALLOWLIST = frozenset(
    {
        "OPENAI4S_ARTIFACTS_ROOTS",
        "OPENAI4S_DATA_DIR",
        "OPENAI4S_DLOPEN_BLOCK_ROOTS",
        "OPENAI4S_EGRESS",
        "OPENAI4S_GUARDS_OFF",
        "OPENAI4S_PROVENANCE_OFF",
        "OPENAI4S_SAFETY_AUDIT_HOOK",
    }
)

_SECRET_MARKERS = (
    "API_KEY",
    "APIKEY",
    "ACCESS_KEY",
    "PRIVATE_KEY",
    "CLIENT_SECRET",
    "SECRET",
    "TOKEN",
    "OAUTH",
    "PASSWORD",
    "PASSWD",
    "CREDENTIAL",
    "BEARER",
    "COOKIE",
)

_INJECTION_NAMES = frozenset(
    {
        "BASH_ENV",
        "ENV",
        "NODE_OPTIONS",
        "PERL5OPT",
        "PYTHONHOME",
        "PYTHONINSPECT",
        "PYTHONPATH",
        "PYTHONSTARTUP",
        "R_ENVIRON",
        "R_ENVIRON_USER",
        "R_PROFILE",
        "R_PROFILE_USER",
        "RUBYOPT",
    }
)


#: The proxy variables a kernel worker gets when its sandbox hands it the
#: Host's egress proxy (G-76). Never inherited from the daemon: an operator's
#: own proxy URL can carry a credential, and a worker that kept it would also
#: route around the egress proxy. Both spellings, because the clients
#: disagree -- curl (and so git and R's ``download.file``) reads only the
#: lowercase ``http_proxy``, urllib prefers lowercase, and pip, conda and
#: ``requests`` accept either.
EGRESS_PROXY_NAMES = (
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "http_proxy",
    "https_proxy",
    "NO_PROXY",
    "no_proxy",
)
_NO_PROXY_LOOPBACK = "localhost,127.0.0.1,::1"


def egress_proxy_variables(proxy_url: str) -> dict[str, str]:
    """The environment that routes a worker's HTTP(S) through ``proxy_url``.

    Loopback is excluded so a local URL fails at the sandbox, the way it does
    today, instead of being sent to the proxy, which refuses it anyway.
    ``ALL_PROXY`` is left unset: a SOCKS-only client gets no network, which is
    the posture it had before.
    """

    url = str(proxy_url)
    return {
        "HTTP_PROXY": url,
        "HTTPS_PROXY": url,
        "http_proxy": url,
        "https_proxy": url,
        "NO_PROXY": _NO_PROXY_LOOPBACK,
        "no_proxy": _NO_PROXY_LOOPBACK,
    }


def name_can_carry_a_secret(name: str) -> bool:
    """Public spelling of `_forbidden_name`, for callers outside the kernel.

    The scheduler path needs the same answer -- a job's environment is
    readable with `scontrol show job` -- and had grown its own narrower
    regex, which is how `AWS_ACCESS_KEY_ID`, `*_OAUTH`, `*_BEARER` and
    `*_COOKIE` reached a queue record that INV-9 exists to keep them out of.
    One list, so adding a marker protects every child the daemon starts.
    """
    return _forbidden_name(name)


def _forbidden_name(name: str) -> bool:
    """Return whether an environment name can carry a secret or inject code.

    The exact allowlist is the primary boundary.  This deny check is a second
    layer so a future allowlist edit cannot accidentally admit an obviously
    credential-shaped or loader-injection variable.
    """
    upper = str(name).upper()
    if upper.startswith(("DYLD_", "LD_")) or upper in _INJECTION_NAMES:
        return True
    return any(marker in upper for marker in _SECRET_MARKERS)


def _copy_allowed(source: Mapping[str, str], names: frozenset[str]) -> dict[str, str]:
    env: dict[str, str] = {}
    for name in names:
        value = source.get(name)
        if value is None or _forbidden_name(name):
            continue
        env[name] = str(value)
    return env


def _managed_r_bin() -> str | None:
    """The ``bin`` of the environment named ``r``, the R kernel's default.

    The same first choice as ``r_kernel.resolve_r_interpreter`` with no
    selection, without its probe: the discovered environment literally named
    ``r`` that carries an ``Rscript``.
    """
    try:
        from openai4s.kernel.environments import discover_environments

        for environment in discover_environments():
            if environment.name == "r" and environment.rscript:
                return str(Path(environment.rscript).parent)
    except Exception:  # noqa: BLE001 - discovery must never break a spawn
        return None
    return None


def _with_managed_r(path: str, lead: str | None) -> str:
    """Put the managed R's ``bin`` right after the kernel's own (H-54).

    Without it ``Rscript`` in a Python cell's subprocess resolved to whatever
    R was on the host ``PATH`` (Homebrew's, with other packages and another
    version) while R cells ran the managed one. After ``lead`` so the
    kernel's own environment still wins for every name, ``python`` included.
    Nothing new becomes executable: the prefix is already readable by a cell
    and the sandbox does not restrict exec by path; only resolution order
    changes.

    With no ``lead`` (an R worker with no selected environment, which runs
    the managed R: ``r_kernel.resolve_r_interpreter``) the managed ``bin``
    leads, so ``Rscript`` from an R cell's subprocess is that same R rather
    than the host's (R1-LIT-11): selected env, then the managed ``r``, then
    the host ``PATH``, as the R kernel resolves it.
    """
    r_bin = _managed_r_bin()
    if not r_bin or r_bin == lead:
        return path
    if lead is None:
        rest = [part for part in path.split(os.pathsep) if part != r_bin]
        return os.pathsep.join([r_bin, *rest])
    rest = [part for part in path.split(os.pathsep)[1:] if part != r_bin]
    return os.pathsep.join([lead, r_bin, *rest])


def build_kernel_environment(
    *,
    source: Mapping[str, str] | None = None,
    mode: str = "repl",
    cwd: str | None = None,
    env_root: str | None = None,
    env_name: str | None = None,
    kernel_generation: str | None = None,
    repo_root: str | None = None,
    interpreter: str | None = None,
) -> dict[str, str]:
    """Build the complete environment for a Python or R kernel child.

    ``source`` exists for deterministic tests; production callers leave it
    unset and still receive a newly allocated mapping, never a copy of the full
    host environment.  Selected-environment metadata and all Host-owned values
    are synthesized after filtering, so hostile source values cannot override
    them.

    ``interpreter`` is the absolute Python a worker runs under. With no
    selected ``env_root`` its directory leads ``PATH``, so a shell the Cell
    starts (``host.bash("python -m pytest -q")``) resolves ``python`` to the
    Cell's own interpreter even when the daemon or CLI was launched by absolute
    path from a venv nobody activated.

    When the kernel has such a leading directory, the ``bin`` of the managed
    ``r`` environment follows it, so ``Rscript`` from a Cell's subprocess is
    the R that R cells run (H-54); an R worker with no selected environment
    gets that ``bin`` first (R1-LIT-11). An explicit ``source`` (a
    deterministic caller) and the ``probe`` mode get exactly what they name.
    """
    host_env: Mapping[str, str] = os.environ if source is None else source
    env = _copy_allowed(host_env, _RUNTIME_ALLOWLIST)
    env.update(_copy_allowed(host_env, _TRUSTED_OPENAI4S_ALLOWLIST))

    # A worker must never rediscover the daemon's checkout-local ``.env``.
    # The allowlist intentionally does not inherit arbitrary configuration,
    # but config.py's zero-dependency loader would otherwise find that file
    # when the worker imports OpenAI4S and reintroduce a provider key from disk.
    # Synthesize the guard after filtering so a hostile source cannot turn it
    # off for a child process.
    env["OPENAI4S_SKIP_DOTENV"] = "1"

    # A usable command path is required even under a deliberately sparse host
    # environment.  The selected conda prefix wins for all kernel subprocesses.
    path = env.get("PATH") or os.defpath
    lead: str | None = None
    if env_root:
        bindir = str(Path(env_root) / ("Scripts" if os.name == "nt" else "bin"))
        lead = bindir
        path = bindir + os.pathsep + path
        env["CONDA_PREFIX"] = str(env_root)
        env["CONDA_DEFAULT_ENV"] = str(env_name or Path(env_root).name)
        env["CONDA_SHLVL"] = "1"
    else:
        if interpreter and os.path.isabs(interpreter):
            # Unresolved on purpose: a venv's `bin/python` is usually a symlink
            # to a base interpreter whose directory has none of the venv's
            # packages. A bare or relative name is never expanded, which would
            # put the workspace itself on PATH.
            lead = str(Path(interpreter).parent)
            path = lead + os.pathsep + path
        if host_env.get("VIRTUAL_ENV") and not _forbidden_name("VIRTUAL_ENV"):
            # The base kernel may be the daemon's uv/venv interpreter.  This
            # path carries no credential and helps its pip/CLI subprocesses
            # stay bound to that same environment.
            env["VIRTUAL_ENV"] = str(host_env["VIRTUAL_ENV"])
    if (lead or mode == "r") and source is None and mode != "probe":
        path = _with_managed_r(path, lead)
    # On WSL the inherited PATH ends in the whole Windows PATH, so `which
    # python`/`which git` inside a Cell can resolve to a Windows .exe reached
    # over the interop bridge the sandbox exists to close. Doing it here rather
    # than only in the CLI entrypoint covers every kernel spawn: the Jupyter
    # KernelSpec bridge, the harness and in-process embedders never call
    # `openai4s.cli.main.main()`.
    from openai4s.security.wsl import is_wsl, linux_path

    env["PATH"] = linux_path(path) if is_wsl() else path

    workspace = Path(cwd or os.getcwd()).resolve(strict=False)
    env["PWD"] = str(workspace)
    env["OPENAI4S_WORKSPACE"] = str(workspace)
    env["OPENAI4S_KERNEL_MODE"] = str(mode)
    if not env.get("MPLCONFIGDIR"):
        # Matplotlib otherwise falls back to a new random directory whenever
        # $HOME is read-only, rebuilding its font cache for every Kernel. Use a
        # stable, non-secret runtime cache; an enforced OS sandbox replaces it
        # with its own private temp path in KernelSandbox.apply_environment().
        runtime_tmp = env.get("TMPDIR") or env.get("TEMP") or env.get("TMP")
        cache_root = (
            Path(runtime_tmp) if runtime_tmp else workspace / ".openai4s-runtime"
        )
        env["MPLCONFIGDIR"] = str(cache_root / "openai4s-matplotlib")
    if kernel_generation:
        # Synthesized by the trusted manager for this exact worker spawn.  It
        # is never inherited from the daemon environment and is used only to
        # bind one-shot host.bash capabilities to the originating process.
        env["OPENAI4S_KERNEL_GENERATION"] = str(kernel_generation)

    # Do not inherit a host PYTHONPATH: arbitrary entries are import-time code
    # injection.  The worker only needs the trusted OpenAI4S source root when a
    # selected conda interpreter differs from the daemon interpreter.
    root = Path(repo_root or Path(__file__).resolve().parents[2]).resolve(strict=False)
    env["PYTHONPATH"] = str(root)
    return env


__all__ = [
    "EGRESS_PROXY_NAMES",
    "build_kernel_environment",
    "egress_proxy_variables",
    "name_can_carry_a_secret",
]
