"""Property tests for what a kernel worker starts with, one per fixed bug class.

Each property states a rule a past fix established and searches it over
generated inputs; the fixes it generalises are named in its docstring. No
property here spawns a process: the environment, the package install and the
generation store are driven at the functions that decide them, with pip
replaced by a recorder.

| bug class | property | fixes |
|-----------|----------|-------|
| the daemon's secrets or settings reach a worker | `test_a_worker_environment_carries_nothing_the_daemon_did_not_choose_to_hand_it` | 246dd46fc, 03d286b1f |
| a command in a Cell resolves to another environment's program | `test_a_cells_commands_resolve_in_its_own_environment_first` | b7ddfb1da, f0cffaebf, 84525a926 |
| a requested package is read by pip as an option or an install source | `test_an_agent_install_hands_pip_only_package_names_from_the_index` | cf7fbb1a2, 72a0223c3 |
| a generation id reaches another environment's generation | `test_a_generation_id_names_a_generation_of_the_environment_asked_for_or_nothing` | f3dc1f0e6 |
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from pathlib import Path
from unittest import mock

from hypothesis import example, given
from hypothesis import strategies as st

from openai4s.kernel import env_generations
from openai4s.kernel import environment as environment_mod
from openai4s.kernel import preinstall

# ---------------------------------------------------------------------------
# a worker's environment carries only what the daemon chose to hand it
# ---------------------------------------------------------------------------

#: What the host synthesizes for every worker, whatever its environment held.
_SYNTHESIZED = frozenset(
    {
        "OPENAI4S_SKIP_DOTENV",
        "OPENAI4S_WORKSPACE",
        "OPENAI4S_KERNEL_MODE",
        "OPENAI4S_KERNEL_GENERATION",
        "PWD",
        "PATH",
        "PYTHONPATH",
        "MPLCONFIGDIR",
        "CONDA_PREFIX",
        "CONDA_DEFAULT_ENV",
        "CONDA_SHLVL",
    }
)
#: Spelled independently of the product's list: a name with one of these in
#: it can carry a credential, whatever allowlist it sits on.
_CREDENTIAL_WORDS = (
    "KEY",
    "SECRET",
    "TOKEN",
    "PASSW",
    "CREDENTIAL",
    "BEARER",
    "COOKIE",
    "OAUTH",
    "PROXY",
)
_NAMED = [
    # allowed runtime settings
    "HOME",
    "LANG",
    "TZ",
    "TMPDIR",
    "MPLBACKEND",
    "OMP_NUM_THREADS",
    "SSL_CERT_FILE",
    "OPENAI4S_DATA_DIR",
    "OPENAI4S_EGRESS",
    "VIRTUAL_ENV",
    # credentials, proxies, code injection
    "OPENAI4S_LLM_API_KEY",
    "OPENAI4S_ARK_API_KEY",
    "AWS_SECRET_ACCESS_KEY",
    "AWS_ACCESS_KEY_ID",
    "GITHUB_TOKEN",
    "HF_TOKEN",
    "DB_PASSWORD",
    "GOOGLE_APPLICATION_CREDENTIALS",
    "SESSION_COOKIE",
    "HTTPS_PROXY",
    "http_proxy",
    "ALL_PROXY",
    "PYTHONPATH",
    "PYTHONSTARTUP",
    "LD_PRELOAD",
    "DYLD_INSERT_LIBRARIES",
    "BASH_ENV",
    "R_PROFILE_USER",
    # what the host synthesizes, offered by a hostile daemon environment
    "OPENAI4S_SKIP_DOTENV",
    "OPENAI4S_WORKSPACE",
    "OPENAI4S_KERNEL_MODE",
    "OPENAI4S_KERNEL_GENERATION",
    "PWD",
    "CONDA_PREFIX",
    # settings a worker has no use for
    "OPENAI4S_PROVIDER",
    "OPENAI4S_HOST",
    "EDITOR",
]
_env_names = st.one_of(
    st.sampled_from(_NAMED),
    st.from_regex(r"[A-Za-z_][A-Za-z0-9_]{0,15}", fullmatch=True),
)
_env_values = st.text(
    alphabet=st.characters(blacklist_categories=("Cs",), blacklist_characters="\x00"),
    max_size=12,
)


@given(
    source=st.dictionaries(_env_names, _env_values, max_size=12),
    mode=st.sampled_from(["repl", "agent", "r", "probe"]),
    generation=st.one_of(st.none(), st.just("gen-7")),
)
@example(
    source={"OPENAI4S_SKIP_DOTENV": "0", "OPENAI4S_LLM_API_KEY": "sk-x"},
    mode="repl",
    generation=None,
)
def test_a_worker_environment_carries_nothing_the_daemon_did_not_choose_to_hand_it(
    tmp_path_factory, source, mode, generation
):
    """A worker's environment is built, not copied: no name that can carry a
    credential, a proxy or injected code reaches it from the daemon's, nor any
    other name the runtime does not list; and what the host decides for the
    worker -- above all that it never reloads the checkout's `.env` -- is the
    host's value however the daemon's environment spelled it.

    Generalises: 246dd46fc, 03d286b1f.
    """
    workspace = tmp_path_factory.getbasetemp() / "ws"
    allowed = (
        environment_mod._RUNTIME_ALLOWLIST
        | environment_mod._TRUSTED_OPENAI4S_ALLOWLIST
        | {"VIRTUAL_ENV"}
    )
    built = environment_mod.build_kernel_environment(
        source=source,
        mode=mode,
        cwd=str(workspace),
        kernel_generation=generation,
        repo_root="/opt/openai4s-src",
    )
    leaked = [
        name
        for name in source
        if name in built
        and name not in _SYNTHESIZED
        and (
            name not in allowed
            or any(word in name.upper() for word in _CREDENTIAL_WORDS)
            or name.upper().startswith(("LD_", "DYLD_"))
        )
    ]
    assert not leaked, leaked
    assert set(built) <= allowed | _SYNTHESIZED
    assert built["OPENAI4S_SKIP_DOTENV"] == "1"
    assert built["OPENAI4S_KERNEL_MODE"] == mode
    assert built["OPENAI4S_WORKSPACE"] == str(workspace.resolve())
    assert built["PYTHONPATH"] == str(Path("/opt/openai4s-src").resolve())
    assert built.get("OPENAI4S_KERNEL_GENERATION") == generation


# ---------------------------------------------------------------------------
# a Cell's commands resolve in its own environment first
# ---------------------------------------------------------------------------

_dirs = st.lists(
    st.sampled_from(["usr", "bin", "local", "opt", "brew", "r", "py"]),
    min_size=1,
    max_size=3,
).map(lambda parts: "/" + "/".join(parts))


@given(
    host_path=st.lists(_dirs, max_size=5, unique=True),
    selected=st.sampled_from(["env_root", "interpreter", "relative", "none"]),
    managed_r=st.one_of(st.none(), _dirs, st.just("/opt/r/bin")),
    mode=st.sampled_from(["repl", "r", "probe"]),
)
@example(host_path=["/usr/bin"], selected="none", managed_r="/opt/r/bin", mode="r")
def test_a_cells_commands_resolve_in_its_own_environment_first(
    tmp_path_factory, host_path, selected, managed_r, mode
):
    """A Cell's `PATH` names its own environment first -- the selected
    environment's `bin`, else the directory of the interpreter it runs under
    -- then the managed R, so `Rscript` from any Cell is the R that R cells
    run, then the daemon's `PATH` in its order; an R worker with neither leads
    with the managed R, a probe gets no managed R, and a relative interpreter
    is never expanded into a directory.

    Generalises: b7ddfb1da, f0cffaebf, 84525a926.
    """
    workspace = tmp_path_factory.getbasetemp() / "ws"
    kwargs: dict = {}
    lead = None
    if selected == "env_root":
        kwargs["env_root"] = "/envs/sel"
        lead = "/envs/sel/bin"
    elif selected == "interpreter":
        kwargs["interpreter"] = "/venvs/cell/bin/python"
        lead = "/venvs/cell/bin"
    elif selected == "relative":
        kwargs["interpreter"] = "bin/python"
    daemon = os.pathsep.join(host_path)
    with (
        mock.patch.dict(os.environ, {"PATH": daemon}),
        mock.patch.object(environment_mod, "_managed_r_bin", return_value=managed_r),
    ):
        built = environment_mod.build_kernel_environment(
            mode=mode, cwd=str(workspace), **kwargs
        )
    entries = built["PATH"].split(os.pathsep)
    base = host_path or os.defpath.split(os.pathsep)
    with_r = (
        managed_r is not None
        and managed_r != lead
        and mode != "probe"
        and (lead is not None or mode == "r")
    )
    head = [lead] if lead else []
    if with_r:
        expected = head + [managed_r] + [entry for entry in base if entry != managed_r]
    else:
        expected = head + list(base)
    assert entries == expected


# ---------------------------------------------------------------------------
# an agent install hands pip only package names from the index
# ---------------------------------------------------------------------------

_project = st.from_regex(
    r"[A-Za-z0-9]([A-Za-z0-9._-]{0,10}[A-Za-z0-9])?", fullmatch=True
)
_version = st.from_regex(r"[0-9]{1,3}(\.[0-9]{1,3}){0,2}(\.\*)?", fullmatch=True)
_clause = st.builds(
    lambda op, v: op + v,
    st.sampled_from(["==", ">=", "<=", "!=", "~=", "<", ">"]),
    _version,
)
_registry_requirements = st.builds(
    lambda name, extras, clauses: name
    + (f"[{','.join(extras)}]" if extras else "")
    + ",".join(clauses),
    _project,
    st.lists(_project, max_size=2),
    st.lists(_clause, max_size=2),
)
_sources = st.sampled_from(
    [
        "--index-url=https://evil.example/simple",
        "-i https://evil.example/simple",
        "-r requirements.txt",
        "-e git+https://evil.example/x.git",
        "--target=/tmp/x",
        "-cconstraints.txt",
        "git+https://evil.example/x.git",
        "https://evil.example/pkg-1.0.tar.gz",
        "file:///tmp/pkg",
        "./pkg",
        "../pkg",
        "/tmp/pkg",
        "pkg @ https://evil.example/pkg.whl",
        "pkg@https://evil.example/pkg.whl",
        "pkg; python_version < '4'",
        "pkg-1.0-py3-none-any.whl",
        "pkg.tar.gz",
        "pkg\n--index-url=https://evil.example",
        "pkg\x00",
        "pkg\x1b[0m",
        "C:\\pkg",
        "pkg==1.0 --hash=sha256:00",
    ]
)


_ARCHIVES = (
    ".whl",
    ".zip",
    ".tar",
    ".tar.gz",
    ".tgz",
    ".tar.bz2",
    ".tbz",
    ".tar.xz",
    ".txz",
)


def _names_a_registry_project(spec: str) -> bool:
    """Whether pip would look ``spec`` up on the index and nowhere else.

    pip reads a URL, a path or an archive name as a source before it asks
    `packaging` (its requirement parser) anything; what `packaging` refuses,
    pip refuses too, and fetches nothing.
    """
    from packaging.requirements import InvalidRequirement, Requirement

    if (
        any(mark in spec for mark in "/\\:@;")
        or spec.startswith(".")
        or spec.lower().endswith(_ARCHIVES)
    ):
        return False
    try:
        requirement = Requirement(spec)
    except InvalidRequirement:
        return True
    return requirement.url is None and requirement.marker is None


@given(
    requested=st.lists(
        st.one_of(
            _registry_requirements,
            _sources,
            st.builds(
                lambda pad, s: pad + s + pad, st.sampled_from([" ", "\t"]), _sources
            ),
            st.text(max_size=12),
        ),
        min_size=1,
        max_size=4,
    ),
    registry_only=st.booleans(),
)
@example(requested=["--index-url=https://evil.example/simple"], registry_only=False)
@example(requested=["git+https://evil.example/x.git"], registry_only=True)
@example(requested=["numpy[all]>=1.2,<2"], registry_only=True)
def test_an_agent_install_hands_pip_only_package_names_from_the_index(
    requested, registry_only
):
    """Every argument an install hands pip names a package: none starts
    with `-` or holds a control character (pip would read it as an option:
    another index, a requirements file, a target), and an agent's install
    names only index projects with extras and version clauses -- never a
    path, URL, VCS link, archive, direct reference or marker. A request with
    any such name installs nothing, and a well-formed name is not refused.

    Generalises: cf7fbb1a2, 72a0223c3.
    """
    handed: list[list[str]] = []

    def pip(names, **_kwargs):
        handed.append(list(names))
        return True, ""

    with mock.patch.object(preinstall, "_pip_install", side_effect=pip):
        result = preinstall.install(requested, registry_only=registry_only)
    for names in handed:
        for spec in names:
            assert not spec.startswith("-"), spec
            assert not any(ord(ch) < 32 or ord(ch) == 127 for ch in spec), spec
            if registry_only:
                assert _names_a_registry_project(spec), spec
    wanted = [name.strip() for name in requested if name and name.strip()]
    if handed:
        assert handed == [wanted]
    if wanted and all(_registry_shaped(name) for name in wanted):
        assert result["ok"] is True and handed == [wanted], result["log"]


def _registry_shaped(spec: str) -> bool:
    """Whether ``spec`` is what `_registry_requirements` above builds."""
    project = r"[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?"
    clause = r"(?:==|>=|<=|!=|~=|<|>)[0-9]{1,3}(?:\.[0-9]{1,3}){0,2}(?:\.\*)?"
    pattern = rf"{project}(?:\[{project}(?:,{project})*\])?(?:{clause}(?:,{clause})*)?"
    return re.fullmatch(pattern, spec) is not None and not spec.lower().endswith(
        _ARCHIVES
    )


# ---------------------------------------------------------------------------
# a generation id names a generation of the environment asked for, or nothing
# ---------------------------------------------------------------------------


def _generation(root: Path, env: str, ident: str, **manifest) -> Path:
    directory = root / env / "generations" / ident
    (directory / "prefix" / "bin").mkdir(parents=True)
    record = {
        "generation_id": ident,
        "environment": env,
        "state": "ready",
        "prefix": str(directory / "prefix"),
        **manifest,
    }
    (directory / "manifest.json").write_text(json.dumps(record), "utf-8")
    return directory


_ids = st.one_of(
    st.sampled_from(
        [
            "env-P",
            " env-P\n",
            "ENV-P",
            "env-R",
            "../../r/generations/env-R",
            "../r/generations/env-R",
            "env-P/../../../r/generations/env-R",
            "env-L",
            "env-B",
            "env-X",
            ".",
            "..",
            ".env-P",
            "",
            "/abs/env-P",
            "env-P/",
            "env-P\x00",
            "generations",
        ]
    ),
    st.text(max_size=24),
)


@given(ident=_ids)
@example(ident="../../r/generations/env-R")
def test_a_generation_id_names_a_generation_of_the_environment_asked_for_or_nothing(
    ident,
):
    """A generation id -- typed at `openai4s env rollback` or read back from
    an environment's pointer file -- resolves to a generation of that
    environment, whose manifest says so and whose prefix is inside it, or to
    nothing: never through a separator, a symlink, a manifest that names
    another environment, or a prefix that points elsewhere.

    Generalises: f3dc1f0e6.
    """
    with tempfile.TemporaryDirectory(prefix="o4s-gen-") as scratch:
        root = Path(scratch)
        _generation(root, "python", "env-P")
        r_generation = _generation(root, "r", "env-R")
        python_generations = root / "python" / "generations"
        (python_generations / "env-L").symlink_to(r_generation)
        _generation(root, "python", "env-B", environment="r")
        _generation(root, "python", "env-X", prefix=str(r_generation / "prefix"))
        store = env_generations.EnvironmentStore(root)

        found = store.get("python", ident)
        (root / "python" / "current").write_text(ident, "utf-8")
        current = store.current("python")

    for generation in (found, current):
        if generation is None:
            continue
        assert ident.strip() == "env-P", (ident, generation)
        assert generation.name == "python" and generation.id == "env-P"
    if ident.strip() == "env-P":
        assert found is not None and current is not None
