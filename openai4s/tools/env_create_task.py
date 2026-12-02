"""Create a task-specific managed environment and switch to it (G-21).

``env_use`` only switched between environments that already existed, and
``env_create`` installs into the environment the kernel already runs in, so a
task that needed a package no environment had either changed a shared
environment or did without. This tool builds a new environment for the task:

* from an explicit package list, conda-forge only (``--override-channels -c
  conda-forge``), no paths, URLs or other channels;
* in the data directory, as a managed generation named ``task-<name>``
  (the same transaction as ``openai4s env apply``: built at its final prefix,
  started and verified before its pointer exists, so a failed build leaves
  nothing selectable);
* then queued as the session's Python kernel for the next cell.

It asks every time with a card that lists the packages and the target, a
standing rule never answers for it (``ONCE_ONLY_TOOLS``), and it is refused
outright when nobody can answer the card (an unattended run).
"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path
from typing import Any, Callable, Sequence

from openai4s.tools.base import Tool

_NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")
#: A conda package name with an optional version constraint: no channel
#: (``::``), no path, no URL, no extras -- nothing that could fetch from
#: somewhere other than conda-forge or run a build of its own.
_PACKAGE = re.compile(
    r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}"
    r"(?:\s*(?:==|>=|<=|!=|~=|=|>|<)\s*[A-Za-z0-9][A-Za-z0-9.*+_-]{0,39})?$"
)
_PYTHON = re.compile(r"^3\.\d{1,2}$")
MAX_PACKAGES = 40
DEFAULT_PYTHON = "3.11"
BUILD_TIMEOUT_S = 3600

UNATTENDED_REFUSAL = (
    "creating an environment needs a person to approve it, and nobody can "
    "answer an approval card in this run; ask the user to create it, or use an "
    "environment env_list shows"
)


def task_environment_name(name: str) -> str:
    from openai4s.kernel.environments import TASK_ENV_PREFIX

    slug = str(name or "").strip().lower()
    if slug.startswith(TASK_ENV_PREFIX):
        slug = slug[len(TASK_ENV_PREFIX) :]
    return TASK_ENV_PREFIX + slug


def validate(arguments: Any) -> tuple[str, list[str], str] | str:
    """``(environment name, packages, python)`` or an error message."""
    if not isinstance(arguments, dict):
        return "expected an object with `name` and `packages`"
    raw_name = str(arguments.get("name") or "").strip().lower()
    from openai4s.kernel.environments import TASK_ENV_PREFIX

    if raw_name.startswith(TASK_ENV_PREFIX):
        raw_name = raw_name[len(TASK_ENV_PREFIX) :]
    if not _NAME.match(raw_name):
        return (
            "`name` must be 1-40 lowercase letters, digits or '-', starting with "
            "a letter or digit"
        )
    packages_in = arguments.get("packages")
    if not isinstance(packages_in, list) or not packages_in:
        return "`packages` must be a non-empty list of conda-forge package names"
    if len(packages_in) > MAX_PACKAGES:
        return f"at most {MAX_PACKAGES} packages"
    packages: list[str] = []
    for item in packages_in:
        text = str(item or "").strip()
        if not _PACKAGE.match(text):
            return (
                f"{text!r} is not a conda-forge package name (optionally with a "
                "version, e.g. 'scikit-learn>=1.5'); channels, paths and URLs "
                "are not accepted"
            )
        if re.split(r"[<>=!~\s]", text, maxsplit=1)[0].lower() == "python":
            return "give the Python version with `python`, not in `packages`"
        if text not in packages:
            packages.append(text)
    python = str(arguments.get("python") or DEFAULT_PYTHON).strip()
    if not _PYTHON.match(python):
        return "`python` must look like '3.11'"
    return task_environment_name(raw_name), packages, python


def task_build_argv(
    tool: str, prefix: str | os.PathLike[str], packages: Sequence[str], python: str
) -> list[str]:
    """conda-forge only, whatever the user's ``.condarc`` lists."""
    return [
        str(tool),
        "create",
        "--yes",
        "--prefix",
        str(prefix),
        "--override-channels",
        "-c",
        "conda-forge",
        f"python={python}",
        *packages,
    ]


def task_spec_text(name: str, packages: Sequence[str], python: str) -> str:
    """The spec recorded with the generation (its hash is its identity)."""
    lines = [
        f"name: {name}",
        "channels:",
        "  - conda-forge",
        "  - nodefaults",
        "dependencies:",
        f"  - python={python}",
    ]
    lines += [f"  - {package}" for package in sorted(packages)]
    return "\n".join(lines) + "\n"


def approval_view(arguments: Any) -> tuple[str, str, dict[str, Any]]:
    """What the step and approval cards show: the packages and the target."""
    checked = validate(arguments)
    reason = " ".join(
        str((arguments or {}).get("reason") or "").split()
        if isinstance(arguments, dict)
        else []
    )[:300]
    if isinstance(checked, str):
        return ("env", "Creating a task environment", {"error": checked})
    name, packages, python = checked
    data: dict[str, Any] = {
        "environment": name,
        "target_env_name": name,
        "packages": packages,
        "python": python,
        "channel": "conda-forge",
        "location": "OpenAI4S data folder",
        "target_is_app_env": False,
        "affects_all_sessions": False,
    }
    if reason:
        data["reason"] = reason
    return (
        "env",
        f"Creating environment {name} with " + ", ".join(packages),
        data,
    )


def unattended_refusal(store: Any, frame_id: str | None) -> str | None:
    """The refusal for a run nobody can approve, or None when someone can."""
    try:
        from openai4s.permissions import broker

        if broker().human_reachable(store=store, frame_id=frame_id):
            return None
    except Exception:  # noqa: BLE001 - unknown attendance is not attendance
        pass
    return UNATTENDED_REFUSAL


def _settings() -> Callable[[str], Any] | None:
    try:
        from openai4s.config import Config
        from openai4s.store import get_store

        return get_store(Config().db_path).get_setting
    except Exception:  # noqa: BLE001 - a build works without settings
        return None


def _default_runner(env: dict[str, str]) -> Callable[..., Any]:
    def run(argv: Sequence[str], cwd: Path) -> "subprocess.CompletedProcess[bytes]":
        completed = subprocess.run(
            [str(part) for part in argv],
            cwd=str(cwd),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=BUILD_TIMEOUT_S,
        )
        # The merged output is what the failure tail quotes.
        return subprocess.CompletedProcess(
            completed.args, completed.returncode, b"", completed.stdout or b""
        )

    return run


#: Injection points for tests: no package manager runs in the offline suite.
RUNNER_FACTORY: Callable[[dict[str, str]], Callable[..., Any]] = _default_runner
VERIFY: Callable[[Path], tuple[str, list[str]]] | None = None


class EnvCreateTaskTool(Tool):
    """Build a conda-forge environment for this task and switch to it."""

    name = "env_create_task"
    host_method = "env_create_task"
    description = (
        "Create a new environment for this task from an explicit list of "
        "conda-forge packages, in OpenAI4S's data folder, and switch the "
        "session's Python kernel to it from the next cell. Use it only when no "
        "environment env_list shows has what the task needs; the user approves "
        "every one, and the build can take minutes."
    )
    parameters = {
        "properties": {
            "name": {
                "type": "string",
                "minLength": 1,
                "maxLength": 45,
                "description": (
                    "Short name for the task, e.g. 'ml-regression'; the "
                    "environment is called task-<name>."
                ),
            },
            "packages": {
                "type": "array",
                "items": {"type": "string", "minLength": 1},
                "minItems": 1,
                "maxItems": MAX_PACKAGES,
                "description": (
                    "conda-forge package names, optionally with a version "
                    "('scikit-learn>=1.5')."
                ),
            },
            "python": {
                "type": "string",
                "description": "Python version, e.g. '3.11' (default 3.11).",
            },
            "reason": {
                "type": "string",
                "maxLength": 300,
                "description": (
                    "One sentence on why no existing environment will do; "
                    "shown on the approval card."
                ),
            },
        },
        "required": ["name", "packages"],
    }
    requires_approval = True
    read_only = False
    needs_network = True
    # The package manager's own output comes back in `output_tail`.
    screen_untrusted_output = True
    side_effect_class = "runtime_mutation"
    resource_key_prefix = "kernel"
    resource_target_default = "environment"

    def permission_target(self, arguments: Any) -> str:
        checked = validate(arguments)
        if isinstance(checked, str):
            return ""
        name, packages, python = checked
        return f"{name}: python={python} " + " ".join(packages)

    def native_precheck(self, arguments: dict) -> str | None:
        checked = validate(arguments)
        return checked if isinstance(checked, str) else None

    def execute(self, runtime: Any, arguments: dict) -> dict:
        checked = validate(arguments)
        if isinstance(checked, str):
            return {"error": checked}
        name, packages, python = checked
        if getattr(runtime, "on_env_switch", None) is None:
            return {
                "error": (
                    "environment switching is not available in this runtime, so "
                    "a task environment would be built and never used"
                )
            }
        from openai4s.kernel import env_provision
        from openai4s.kernel import environments as envmod
        from openai4s.kernel.env_generations import (
            EnvironmentError_,
            EnvironmentStore,
            probe_interpreter,
        )

        root = envmod._generation_root()
        if root is None:
            return {"error": "the OpenAI4S data folder could not be located"}
        data_dir = root.parent
        provisioner = env_provision.Provisioner(data_dir, settings=_settings())
        try:
            tool, source = env_provision.resolve_build_tool(provisioner)
        except env_provision.ToolUnavailable as exc:
            return {"error": f"no package manager to build with: {exc}"}
        env = env_provision.build_environment(
            os.environ,
            provisioner.settings,
            tool=tool,
            root_prefix=data_dir / "micromamba",
            own_root=source == "bootstrap",
        )
        specs = data_dir / "env-provision" / "task-specs"
        specs.mkdir(parents=True, exist_ok=True)
        spec = specs / f"{name}.yml"
        spec.write_text(task_spec_text(name, packages, python), encoding="utf-8")
        store = EnvironmentStore(root, runner=RUNNER_FACTORY(env))
        kind = env_provision.tool_kind(tool)
        try:
            plan = store.plan(name, spec, tool=kind)
            result = store.apply(
                plan,
                spec,
                tool=kind,
                build=lambda prefix, _staged: task_build_argv(
                    tool, prefix, packages, python
                ),
                verify=VERIFY or probe_interpreter,
            )
        except EnvironmentError_ as exc:
            return {"ok": False, "environment": name, "error": str(exc)}
        if not result.ok:
            tail = [
                line for line in (result.stderr_tail or "").splitlines() if line.strip()
            ][-20:]
            return {
                "ok": False,
                "environment": name,
                "error": f"the environment could not be built: {result.detail}",
                "output_tail": tail,
            }
        envmod.invalidate_cache()
        try:
            runtime.on_env_switch(name)
        except Exception as exc:  # noqa: BLE001
            return {
                "ok": False,
                "environment": name,
                "error": f"built, but the switch was refused: {exc}",
            }
        return {
            "ok": True,
            "environment": name,
            "packages": packages,
            "python": python,
            "generation_id": result.generation.id if result.generation else None,
            "reused": not plan.changes,
            "note": (
                f"switching to '{name}' before the next cell; put your imports in "
                "a new cell"
            ),
        }


__all__ = [
    "EnvCreateTaskTool",
    "UNATTENDED_REFUSAL",
    "task_build_argv",
    "task_environment_name",
    "task_spec_text",
    "unattended_refusal",
    "validate",
]
