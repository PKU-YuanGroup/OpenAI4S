"""What the ``docker`` command needs and cannot see from behind the macOS boundary.

A provider's helper cannot read the home folder. Docker Desktop, OrbStack, Colima and
Rancher Desktop keep the settings of the command in there (``~/.docker``), and often
the command as well. Without its settings it looks for the daemon at
``/var/run/docker.sock``, where there may be none. Before it pulls an image it asks
the keychain for a password, and since that does not answer in there, the pull fails.

So the host, which sees all this, gives the helper of such a provider a ``PATH`` that
leads to the command, and settings of its own: the context in use, and no password
or key.

Not on Linux, where the boundary hides the daemon's socket too, and on purpose: who
can talk to the daemon can have it mount the home folder.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
from pathlib import Path

from openai4s.security.byoc_confinement import hides


def confined_settings(env: dict[str, str], stage: Path) -> dict[str, str]:
    """The variables that have to differ from ``env`` for a helper behind the boundary.

    The settings go to a new folder in ``stage``, the directory of the operation,
    where the helper can read them and a ``docker login`` can write.
    """
    changed = {}
    path = _leading_to_docker(env.get("PATH", ""))
    if path != env.get("PATH", ""):
        changed["PATH"] = path
    settings = Path(env.get("DOCKER_CONFIG") or Path.home() / ".docker")
    if hides(settings):
        # Moved in when it is complete. What an earlier helper left running can
        # write in there too, and put a link where a file is about to go.
        with tempfile.TemporaryDirectory(
            prefix="docker-", dir=stage.parent, ignore_cleanup_errors=True
        ) as made:
            _copy_context(settings, Path(made, "own"), env.get("DOCKER_CONTEXT"))
            own = os.path.join(stage, os.path.basename(made))
            os.rename(os.path.join(made, "own"), own)
        changed["DOCKER_CONFIG"] = own
    return changed


def _leading_to_docker(path: str) -> str:
    """After each folder with a hidden link to the command, the command's own folder."""
    folders = []
    for folder in path.split(os.pathsep):
        folders.append(folder)
        found = shutil.which("docker", path=folder) if folder else None
        if found and hides(found):
            command = Path(found).resolve()
            if command.name == "docker" and not hides(command):
                folders.append(str(command.parent))
    return os.pathsep.join(folders)


def _copy_context(settings: Path, own: Path, named: str | None) -> None:
    """The name of the current context, and what is known of the one in use.

    What cannot be read is left out: the command then says what it says to the user."""
    config: dict[str, object] = {
        # With no entry at all, the command takes the keychain for its password
        # store. No registry has this address.
        "auths": {"none.invalid": {}}
    }
    try:
        read = json.loads((settings / "config.json").read_text("utf-8"))
        current = read["currentContext"]
    except (OSError, ValueError, LookupError, TypeError):
        current = None
    if isinstance(current, str):
        config["currentContext"] = current
        named = named or current
    own.mkdir()
    (own / "config.json").write_text(json.dumps(config), encoding="utf-8")
    if not named:
        return
    kept = hashlib.sha256(named.encode("utf-8", "replace")).hexdigest()
    _copy_file(settings, own, Path("contexts", "meta", kept, "meta.json"))
    # The folder for its TLS files keeps the command to TLS, also when it is empty.
    # Without one it goes on in plain text, so only a folder that is certainly not
    # there is left out. Whom to trust is no secret, unlike the key beside it.
    tls = Path("contexts", "tls", kept, "docker")
    try:
        os.stat(settings / tls)
    except (FileNotFoundError, NotADirectoryError):
        return
    except OSError:
        pass
    (own / tls).mkdir(parents=True)
    _copy_file(settings, own, tls / "ca.pem")


def _copy_file(settings: Path, own: Path, name: Path) -> None:
    try:
        content = (settings / name).read_bytes()
    except OSError:
        return
    (own / name).parent.mkdir(parents=True, exist_ok=True)
    (own / name).write_bytes(content)
