"""Built-in runnable environments — the prebuilt (conda) envs the host ships with.

Instead of pip-installing a scientific stack into ONE kernel on every task, the
session kernel can run in any of several **prebuilt environments**, each already
stocked for a domain (general data-science, structural biology, phylogenetics,
R). The agent (or the user, from the Notebook env selector) simply *picks* the
environment that already has what the task needs — `host.env.use("struct")` —
instead of installing packages every time.

Discovery is cheap-ish and cached module-wide:
  - `bin/python` / `bin/Rscript` probe → language + interpreter path (a
    product environment's language comes from its shipped manifest instead);
  - `pkgscan.collect_packages` → the env's installed package set (lazy, cached
    per Environment);
  - a curated description derived from a handful of notable packages.

Discovery roots, in priority order:
  1. ``OPENAI4S_ENV_ROOTS`` — ``:``-separated *envs* directories (override);
  2. Conda/Mamba's own environment-root variables and active prefix;
  3. the base interpreter behind the daemon's venv;
  4. the usual conda/mamba install locations under ``$HOME``.

A synthetic ``base`` environment (the daemon's own interpreter, ``sys.executable``,
carrying the preinstalled stack from :mod:`openai4s.kernel.preinstall`) is
always present so env selection never leaves the user without a Python kernel.

Pure stdlib (+ :mod:`openai4s.pkgscan`), so it imports under any of the
prebuilt interpreters as well as the control kernel.
"""

from __future__ import annotations

import os
import subprocess
import sys
import threading
from dataclasses import dataclass, field
from pathlib import Path

from openai4s import pkgscan

# Envs that exist on disk but must never be offered as a user runtime.
# Populate via OPENAI4S_ENV_HIDE (comma-separated names).
_ALWAYS_HIDE: set[str] = set()

# Notable packages, in the order we surface them, used to auto-describe an env.
_HIGHLIGHT = [
    "numpy",
    "pandas",
    "openpyxl",
    "scipy",
    "matplotlib",
    "seaborn",
    "scikit-learn",
    "statsmodels",
    "sympy",
    "networkx",
    "biopython",
    "biotite",
    "scanpy",
    "anndata",
    "rdkit",
    "torch",
    "tensorflow",
    "requests",
    "mafft",
    "iqtree",
    "trimal",
    "fasttree",
    "raxml",
    "ete3",
    "dendropy",
]

# Curated one-liners for the well-known reference envs (fall back to a derived
# description for anything else).
_KNOWN_DESC = {
    "python": "通用数据科学：numpy / pandas / scipy / matplotlib / biopython 等",
    "struct": "结构生物学：biotite / biotraj，mmCIF/PDB 解析、坐标与接触分析",
    "phylo": "系统发育：真实的 MAFFT / IQ-TREE / trimAl / FastTree + biopython",
    "r": "R 统计与绘图：tidyverse / ggplot2（用 ```r 单元格在持久 R 内核中运行）",
}
# `base` has no curated line. It is whatever the daemon's own interpreter has,
# and the line it used to carry ("启动即预装 numpy/pandas/scipy/matplotlib/联网栈")
# promised a networking stack no install ever had: a model that read it went
# looking for openpyxl, found the promise false, and stopped trusting the list.
_BASE_DESC = "内置默认内核"


@dataclass
class Environment:
    """One runnable environment (a conda env or the synthetic ``base``)."""

    name: str
    language: str  # "python" | "r"
    root: Path  # env prefix
    python: str | None = None  # interpreter that runs worker.py (None ⇒ R-only)
    rscript: str | None = None
    is_conda: bool = True  # base is synthetic; conda envs prepend bin to PATH
    builtin: bool = True
    #: Set when this environment is the *current generation* of an applied
    #: `openai4s env` transaction, so a caller can tell an environment someone
    #: deliberately switched to from one that happened to be on disk.
    generation_id: str | None = None
    _packages: set[str] | None = field(default=None, repr=False, compare=False)
    _pyversion: str | None = field(default=None, repr=False, compare=False)

    # -- interpreter / activation -----------------------------------------
    @property
    def interpreter(self) -> str | None:
        """Path to the Python that should run the notebook kernel, or None when
        the env has no Python (R-only) and so cannot host a Python kernel."""
        return self.python

    @property
    def bin_dir(self) -> str | None:
        """`<root>/bin` for conda envs (prepended to PATH so the env's CLI tools —
        mafft, iqtree, Rscript — resolve); None for the synthetic base env."""
        if not self.is_conda:
            return None
        b = self.root / "bin"
        return str(b) if b.is_dir() else None

    # -- packages ----------------------------------------------------------
    def package_set(self) -> set[str]:
        """Normalized installed-package set (cached). Scanned via pkgscan
        (conda-meta ∪ dist-info ∪ R DESCRIPTION)."""
        if self._packages is None:
            try:
                self._packages = pkgscan.collect_packages(
                    self.root, language=self.language
                )
            except Exception:  # noqa: BLE001 — a broken env must not crash discovery
                self._packages = set()
        return self._packages

    def has_package(self, name: str) -> bool:
        return pkgscan.normalize_pkg(name) in self.package_set()

    def notable(self, limit: int = 12) -> list[str]:
        pkgs = self.package_set()
        return [h for h in _HIGHLIGHT if pkgscan.normalize_pkg(h) in pkgs][:limit]

    def description(self) -> str:
        if self.name in _KNOWN_DESC:
            return _KNOWN_DESC[self.name]
        if self.name == "base":
            installed = self.notable(8)
            if installed:
                return f"{_BASE_DESC}：已安装 {', '.join(installed)}"
            return f"{_BASE_DESC}：未检测到常用科学计算包"
        note = self.notable(6)
        if note:
            return f"{self.language} 环境：{', '.join(note)}"
        return f"{self.language} 环境（{len(self.package_set())} 个包）"

    def python_version(self) -> str | None:
        """Interpreter version string, probed once and cached (empty for R-only).

        A *foreign* interpreter runs its site startup — ``.pth`` files and
        ``sitecustomize`` — before the ``-c`` code, so a malicious generation
        could execute code merely by being *listed* (``env_list`` and
        session-status paths call this). Probing our own interpreter is done
        in-process; any other one goes through the same confined probe a kernel
        cell gets, so its startup runs inside the OS boundary, not with the
        daemon's reach.
        """
        if self.python is None:
            return None
        if self._pyversion is None:
            if self.python == sys.executable:
                # Our own interpreter — read it in-process, no subprocess at all.
                import platform

                self._pyversion = platform.python_version()
            else:
                self._pyversion = self._probe_python_version_confined()
        return self._pyversion

    def _probe_python_version_confined(self) -> str:
        try:
            from openai4s.kernel import preinstall

            out = preinstall.run_confined_probe(
                [
                    self.python,
                    "-c",
                    "import platform;print(platform.python_version())",
                ],
                timeout=8,
            )
            stdout = out.stdout
            if isinstance(stdout, bytes):
                stdout = stdout.decode("utf-8", "replace")
            return (stdout or "").strip() or "?"
        except Exception:  # noqa: BLE001 - unreadable, or confinement refused it
            return "?"

    def to_dict(self, with_packages: bool = False) -> dict:
        d = {
            "name": self.name,
            "language": self.language,
            "root": str(self.root),
            "runnable": self.python is not None,  # can host the notebook kernel
            "is_conda": self.is_conda,
            "builtin": self.builtin,
            "description": self.description(),
            "notable": self.notable(),
            "python_version": self.python_version(),
        }
        if with_packages:
            d["package_count"] = len(self.package_set())
        return d


# --------------------------------------------------------------------------- #
#  Discovery (cached)
# --------------------------------------------------------------------------- #
_LOCK = threading.Lock()
_CACHE: list[Environment] | None = None
#: The generation-pointer fingerprint the cache was built for. When it differs
#: from the live one — an `env apply`/`rollback` in another process moved a
#: pointer — the cache is rebuilt even without an explicit invalidation.
_CACHE_POINTERS: tuple = ()


def _hidden_names() -> set[str]:
    extra = os.environ.get("OPENAI4S_ENV_HIDE", "")
    return _ALWAYS_HIDE | {n.strip() for n in extra.split(",") if n.strip()}


def _envs_roots_from_prefix(prefix: str | os.PathLike[str]) -> list[Path]:
    """Candidate sibling-environment directories for a Conda prefix.

    Conda exposes either a base/root prefix (``<base>``, which stores named
    environments under ``<base>/envs``) or an activated environment.  An
    activated environment is *not* always ``<base>/envs/<name>``: ``envs_dirs``
    can point anywhere (``/data/myenvs/proj``) and ``conda create -p`` puts a
    prefix at an arbitrary path.  So the parent is classified *structurally*
    rather than by directory name — a named environment carries ``conda-meta``
    and neither of the two markers only a root prefix has: ``envs`` (its named
    environments) and ``pkgs`` (the shared package cache).  ``pkgs`` matters
    because ``envs`` alone is not enough: a base installation on which no
    environment has been created yet has no ``envs`` directory, and mistaking
    it for a named environment would put ``$HOME`` on the scan list.

    Returns every plausible root; callers de-duplicate and drop the ones that
    do not exist.  Blindly treating ``<base>.parent`` as an env root would
    scan unrelated directories and offer the base installation itself as a
    named environment.
    """

    path = Path(prefix).expanduser()
    roots = [path / "envs"]
    is_root_prefix = (path / "envs").is_dir() or (path / "pkgs").is_dir()
    looks_named = path.parent.name == "envs" or (
        (path / "conda-meta").is_dir() and not is_root_prefix
    )
    if looks_named:
        roots.append(path.parent)
    return roots


def _env_roots() -> list[Path]:
    """Candidate *envs* directories to scan, de-duplicated, in priority order."""
    roots: list[Path] = []
    seen: set[Path] = set()

    def add(p: Path) -> None:
        try:
            p = p.expanduser()
        except Exception:  # noqa: BLE001
            return
        if p in seen:
            return
        seen.add(p)
        roots.append(p)

    override = os.environ.get("OPENAI4S_ENV_ROOTS", "")
    for chunk in override.split(os.pathsep):
        if chunk.strip():
            add(Path(chunk.strip()))

    # Respect Conda's configured environment directories before inferred
    # locations.  CONDA_ENVS_DIRS is canonical; CONDA_ENVS_PATH is the
    # deprecated alias.  Both may carry several os.pathsep-joined roots.
    for var in ("CONDA_ENVS_DIRS", "CONDA_ENVS_PATH"):
        for chunk in os.environ.get(var, "").split(os.pathsep):
            entry = chunk.strip()
            # A relative entry would resolve against the daemon's cwd, which
            # is nondeterministic — conda itself only honours absolute roots.
            if entry and os.path.isabs(entry):
                add(Path(entry))

    mamba_root = os.environ.get("MAMBA_ROOT_PREFIX", "").strip()
    if mamba_root:
        add(Path(mamba_root) / "envs")

    prefix = os.environ.get("CONDA_PREFIX", "").strip()
    if prefix:
        for root in _envs_roots_from_prefix(prefix):
            add(root)

    # ``start.sh`` executes the project venv directly.  Even when the caller
    # did not activate Conda (and CONDA_PREFIX is therefore absent), a venv
    # created from a Conda Python retains that installation as sys.base_prefix.
    base_prefix = str(getattr(sys, "base_prefix", "") or "").strip()
    if base_prefix:
        for root in _envs_roots_from_prefix(base_prefix):
            add(root)

    home = Path.home()
    for base in ("miniconda3", "miniforge3", "anaconda3", "mambaforge", "micromamba"):
        add(home / base / "envs")
    return roots


#: Environments ``openai4s setup`` builds from ``envs/*.yml`` (the CLI's
#: ``_DEFAULT_ENVS``). They live in whatever conda root the user has, so the
#: name, not the location, is what marks them as OpenAI4S's own.
PRODUCT_ENV_NAMES = frozenset({"python", "phylo", "r", "struct"})


def _explicit_env_roots() -> set[Path]:
    """Roots the operator named in ``OPENAI4S_ENV_ROOTS`` for OpenAI4S."""
    roots: set[Path] = set()
    for chunk in os.environ.get("OPENAI4S_ENV_ROOTS", "").split(os.pathsep):
        if chunk.strip():
            try:
                roots.add(Path(chunk.strip()).expanduser())
            except Exception:  # noqa: BLE001
                continue
    return roots


#: Language per product environment, read once from its shipped manifest.
_MANAGED_LANGUAGE: dict[str, str] = {}


def managed_language(name: str | None) -> str | None:
    """The language a product environment was built for, or None for any other.

    Read from the environment's name and its shipped ``envs/<name>.yml``: a
    manifest whose direct dependencies include ``r-base`` builds an R
    environment. Probing ``bin/`` cannot tell, because the managed ``r``
    environment carries a ``bin/python`` too (a dependency of its
    toolchain); the probe called it Python, and readiness then reported all
    twelve of its R packages missing from an environment that loads them.
    An unreadable manifest falls back to the name.
    """
    if name not in PRODUCT_ENV_NAMES:
        return None
    language = _MANAGED_LANGUAGE.get(name)
    if language is None:
        try:
            from openai4s.kernel.readiness import manifest_direct_dependencies

            direct = manifest_direct_dependencies(name)
            language = "r" if "r-base" in direct else "python"
        except Exception:  # noqa: BLE001 - the name still says what it is
            language = "r" if name == "r" else "python"
        _MANAGED_LANGUAGE[name] = language
    return language


def _detect_env(env_dir: Path, language: str | None = None) -> Environment | None:
    """Build an Environment for one env directory, or None if it has no usable
    interpreter.

    ``language`` is the declared language of a product environment
    (:func:`managed_language`). A declared R environment offers no Python
    kernel: the ``python`` in its ``bin/`` is not the one sessions run in.
    Anything else is classified by its binaries."""
    bindir = env_dir / "bin"
    py = bindir / "python"
    if not py.exists():
        py = bindir / "python3"
    rscript = bindir / "Rscript"
    has_py = py.exists()
    has_r = rscript.exists()
    if not has_py and not has_r:
        return None
    if language is None:
        language = "r" if (has_r and not has_py) else "python"
    return Environment(
        name=env_dir.name,
        language=language,
        root=env_dir,
        python=str(py) if has_py and language != "r" else None,
        rscript=str(rscript) if has_r else None,
        is_conda=True,
        builtin=True,
    )


def _generation_root() -> Path | None:
    """Where ``openai4s env apply`` writes generations, or None if unknown.

    An explicit override first, so a test or a relocated install does not have
    to construct a Config just to be discoverable.
    """
    override = os.environ.get("OPENAI4S_ENV_GENERATIONS_ROOT", "").strip()
    if override:
        return Path(override).expanduser()
    try:
        from openai4s.config import Config

        # Constructing Config only resolves local values. ``get_config()`` also
        # calls ``ensure_dirs()``, so a readiness *read* used to create the data
        # directory and four children while claiming ``mutation_performed`` was
        # false. Discovery must remain a read even in a fresh process.
        return Path(Config().data_dir) / "environments"
    except Exception:  # noqa: BLE001 - discovery must not depend on config
        return None


def _generation_environments() -> list[Environment]:
    """The environments an applied transaction actually points at.

    This is the half that was missing. ``env apply`` built a generation, proved
    it, and moved ``<root>/<name>/current`` — while discovery scanned Conda
    roots and nothing else. Neither apply nor rollback could change the
    interpreter a cell ran under, so a verified, immutable, atomically-swapped
    transaction was also completely inert.

    A pointer is read, never a directory listing: only the *current* generation
    is offerable, and a superseded one is on disk precisely so a rollback can
    return to it, not so a kernel can wander into it.
    """
    root = _generation_root()
    if root is None or not root.is_dir():
        return []
    from openai4s.kernel.env_generations import (
        READY,
        SUPERSEDED,
        EnvironmentStore,
    )

    store = EnvironmentStore(root)
    try:
        names = store.environments()
    except OSError:
        return []
    found: list[Environment] = []
    for name in names:
        env_dir = root / name
        # Managed applies create a real directory. Refuse an environment tree
        # symlink rather than letting a pointer and manifest outside the store
        # inherit a trusted built-in name.
        if env_dir.is_symlink():
            continue
        generation = store.current(name)
        if (
            generation is None
            or generation.state not in (READY, SUPERSEDED)
            or not generation.prefix
        ):
            continue
        prefix = Path(generation.prefix)
        if not prefix.is_dir():
            continue
        environment = _detect_env(prefix, managed_language(name))
        if environment is None:
            continue
        environment.name = name
        environment.generation_id = generation.id
        found.append(environment)
    return found


def standard_generation_layout_is_safe() -> bool:
    """Validate the managed ``python``/``r`` tree without creating it."""

    root = _generation_root()
    if root is None or not root.exists():
        return True
    if not root.is_dir():
        return False
    from openai4s.kernel.env_generations import EnvironmentStore

    store = EnvironmentStore(root)
    return all(store.layout_is_safe(name) for name in ("python", "r"))


def _pointer_fingerprint() -> tuple:
    """A cheap signature of every environment's ``current`` pointer.

    ``invalidate_cache`` only clears the cache of the process that moved the
    pointer. ``openai4s env apply`` and ``rollback`` run in a *separate*
    process from a live daemon, so the daemon kept serving its old
    ``Environment`` objects and newly spawned sessions ran the pre-switch
    interpreter until a restart. Discovery therefore compares this fingerprint
    on every call and rescans when it changes, so a pointer moved by any
    process is seen by every process — a few tiny file reads, against the cost
    of a stale interpreter.
    """
    root = _generation_root()
    if root is None or not root.is_dir():
        return ()
    marks: list[tuple] = []
    try:
        children = sorted(root.iterdir())
    except OSError:
        return ()
    for env_dir in children:
        pointer = env_dir / "current"
        try:
            stat = pointer.stat()
            marks.append(
                (env_dir.name, pointer.read_text("utf-8").strip(), stat.st_mtime_ns)
            )
        except OSError:
            continue
    return tuple(marks)


def _base_environment() -> Environment:
    """The daemon's own interpreter as a first-class env (the preinstalled
    stack lives here). Never prepends anything to PATH."""
    return Environment(
        name="base",
        language="python",
        root=Path(sys.prefix),
        python=sys.executable,
        rscript=None,
        is_conda=False,
        builtin=True,
    )


def discover_environments(force: bool = False) -> list[Environment]:
    """All offerable environments (cached). ``base`` first, then the discovered
    conda envs sorted by name. Set ``force`` to rescan the disk.

    The cache is also invalidated implicitly when a ``current`` pointer moves —
    including from another process — so a daemon does not keep serving the
    interpreter from before an ``env apply``/``rollback`` run by the CLI."""
    global _CACHE, _CACHE_POINTERS
    with _LOCK:
        pointers = _pointer_fingerprint()
        if _CACHE is not None and not force and pointers == _CACHE_POINTERS:
            return _CACHE
        _CACHE_POINTERS = pointers
        hidden = _hidden_names()
        found: dict[str, Environment] = {"base": _base_environment()}
        # Applied generations first: the pointer is an explicit act by the
        # person running this install, and a scanned Conda directory is an
        # inference. On a name collision the deliberate one has to win, or
        # `env apply` would report success and change nothing observable.
        for environment in _generation_environments():
            if environment.name in hidden or environment.name == "base":
                continue
            found.setdefault(environment.name, environment)
        explicit_roots = _explicit_env_roots()
        for root in _env_roots():
            if not root.is_dir():
                continue
            for child in sorted(root.iterdir()):
                if not child.is_dir():
                    continue
                if child.name in hidden or child.name.startswith("."):
                    continue
                if child.name in found:  # first root wins on name collision
                    continue
                env = _detect_env(child, managed_language(child.name))
                if env is not None:
                    # A conda env found by scanning the user's own conda
                    # installation is theirs (a "local" env), not one OpenAI4S
                    # set up. It used to be reported as builtin, so a personal
                    # research environment read as part of the product and the
                    # agent switched into it without asking.
                    env.builtin = (
                        root in explicit_roots or child.name in PRODUCT_ENV_NAMES
                    )
                    found[env.name] = env
        base = found.pop("base")
        ordered = [base] + [found[k] for k in sorted(found)]
        _CACHE = ordered
        return _CACHE


def invalidate_cache() -> None:
    """Forget the discovered set. Called whenever a pointer moves.

    Discovery is cached module-wide, so an ``apply`` or ``rollback`` that moved
    the current generation would otherwise keep serving the interpreter from
    before the switch until the daemon restarted — a transaction that took
    effect only for processes that had not looked yet.
    """
    global _CACHE
    with _LOCK:
        _CACHE = None


def get_environment(name: str | None) -> Environment | None:
    if not name:
        return None
    for env in discover_environments():
        if env.name == name:
            return env
    # A conda environment can be created by an operator while the daemon is
    # already running. Ordinary conda roots have no generation pointer whose
    # fingerprint could invalidate our cache, so retry a miss with one forced
    # scan before declaring the requested environment unknown.
    for env in discover_environments(force=True):
        if env.name == name:
            return env
    return None


def default_env_name() -> str:
    """Which env a brand-new session's kernel runs in.

    ``OPENAI4S_DEFAULT_ENV`` wins; otherwise prefer the general-purpose
    ``python`` env -- the applied managed generation when there is one (it
    wins the name over a scanned Conda env), else a ``python`` Conda env
    ``openai4s setup`` built in place -- falling back to ``base``, the
    daemon's own interpreter, when neither exists."""
    override = os.environ.get("OPENAI4S_DEFAULT_ENV", "").strip()
    envs = discover_environments()
    names = {e.name for e in envs}
    if override and override in names:
        return override
    if "python" in names:
        return "python"
    return "base"


def default_kernel_environment() -> Environment | None:
    """The environment a kernel with no explicit selection runs in (G-23).

    ``None`` means the daemon's own interpreter. Both the Web session (through
    :func:`default_env_name`) and ``openai4s run`` resolve the same answer,
    so a CLI run no longer executes in the application's virtualenv -- with
    its test and lint tooling recorded as the artifact's environment -- while
    a managed ``python`` generation sits next to it unused.
    """
    environment = get_environment(default_env_name())
    if environment is None or environment.name == "base":
        return None
    if environment.interpreter is None:
        return None
    return environment


#: Environments made for one task (``env_create_task``, G-21) are named
#: ``task-<slug>``; every other environment is shared by every session in it.
TASK_ENV_PREFIX = "task-"


def is_task_environment(name: str | None) -> bool:
    """Whether ``name`` is an environment created for a single task."""
    return str(name or "").startswith(TASK_ENV_PREFIX)


#: What ``r-tidyverse`` brings with it (tidyverse 2.0.0's Imports), so a
#: missing ``dplyr`` is known to be in the managed R environment although
#: ``envs/r.yml`` only names the meta-package.
TIDYVERSE_MEMBERS: tuple[str, ...] = (
    "broom",
    "conflicted",
    "cli",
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
    "rstudioapi",
    "rvest",
    "stringr",
    "tibble",
    "tidyr",
    "xml2",
)


def managed_r_packages() -> frozenset[str]:
    """R packages the managed ``r`` environment ships, normalized (G-20).

    The direct ``r-*`` entries of the shipped ``envs/r.yml`` plus the
    tidyverse members. Not the whole solved tree: a package that only
    arrives as somebody's dependency is not promised.
    """
    from openai4s.kernel.readiness import load_standard_profile_requirements

    names: set[str] = {pkgscan.normalize_pkg(name) for name in TIDYVERSE_MEMBERS}
    try:
        direct = load_standard_profile_requirements()["r"]
    except Exception:  # noqa: BLE001 - an unreadable spec promises nothing extra
        direct = ()
    for name in direct:
        if name.startswith("r-") and name != "r-base":
            names.add(pkgscan.normalize_pkg(name[2:]))
    return frozenset(names)


def managed_r_provides(package: str) -> bool:
    """Whether the managed ``r`` environment ships ``package``."""
    return pkgscan.normalize_pkg(str(package or "")) in managed_r_packages()


def environment_name_for_bin(bin_dir: str | os.PathLike[str] | None) -> str:
    """The name of the environment whose ``bin`` directory this is.

    The session's environment is carried as its ``bin`` directory
    (``active_env_bin``), and its name used to be read back as that
    directory's parent -- right for ``<conda>/envs/python/bin``, but a
    managed generation lives at ``<root>/python/generations/<id>/prefix/bin``,
    so the kernel reported running in "prefix" and an install card named
    "prefix" as its target. Discovery is asked first; the generation layout
    is recognised without it; anything else keeps the old reading.
    """
    if not bin_dir:
        return "base"
    target = Path(bin_dir)
    try:
        for environment in discover_environments():
            if environment.bin_dir and Path(environment.bin_dir) == target:
                return environment.name
    except Exception:  # noqa: BLE001 - discovery is a refinement here
        pass
    parents = target.parents
    if (
        len(target.parts) >= 5
        and target.parent.name == "prefix"
        and parents[2].name == "generations"
    ):
        return parents[3].name
    return target.parent.name


def list_environments(with_packages: bool = True) -> list[dict]:
    return [e.to_dict(with_packages=with_packages) for e in discover_environments()]
