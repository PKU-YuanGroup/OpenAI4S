"""What the ``docker`` command needs and cannot see from behind the macOS boundary.

A provider's helper cannot read the home folder. Docker Desktop, OrbStack, Colima and
Rancher Desktop keep the settings of the command in there (``~/.docker``), and often
the command as well. Without its settings it looks for the daemon at
``/var/run/docker.sock``, where there may be none. Before it pulls an image it asks
the keychain for a password, and since that does not answer in there, the pull fails.

So the host, which sees all this, gives the helper of the provider that needs Docker a
``PATH`` that leads to the command, and settings of its own: the context in use, and no
password or key.

Who can talk to the daemon can have it mount the home folder. So the host names the one
provider that gets this. It goes by the folder that the provider is in, and by nothing that
the provider says of itself. The boundary keeps the helpers of all others from connecting to
the daemon's socket. On Linux it hides the default socket from every helper.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any

from openai4s.security.byoc_confinement import hides

#: The folder of the provider that needs Docker, in the folder of skills that the daemon
#: uses. Whoever chooses that folder (``OPENAI4S_SKILLS_DIR``) chooses what is in there.
PROVIDER = "remote-compute-nvidia"

#: What the command reads of a context to find the daemon. An old one can have the way
#: to a Kubernetes cluster in the same file, with the password.
_CONTEXT = {
    "Name": str,
    "Metadata": {"GODEBUG": str},
    "Endpoints": {"docker": {"Host": str, "SkipTLSVerify": bool}},
}


def given_to(provider_py: str) -> bool:
    """Whether the helper of this provider gets Docker, behind the boundary of here."""
    return sys.platform == "darwin" and Path(provider_py).parent.name == PROVIDER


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
    """The name of the current context, and the way to the one in use.

    What cannot be read is left out: the command then finds no such context."""
    # With no entry at all, the command takes the keychain for its password store.
    # No registry has this address.
    config: dict[str, Any] = {"auths": {"none.invalid": {}}}
    config |= _read(settings / "config.json", {"currentContext": str})
    own.mkdir()
    (own / "config.json").write_text(json.dumps(config), encoding="utf-8")
    named = named or config.get("currentContext")
    if not named:
        return
    kept = hashlib.sha256(named.encode("utf-8", "replace")).hexdigest()
    meta = Path("contexts", "meta", kept, "meta.json")
    if known := _read(settings / meta, _CONTEXT):
        (own / meta).parent.mkdir(parents=True)
        (own / meta).write_text(json.dumps(known), encoding="utf-8")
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
    try:
        authority = (settings / tls / "ca.pem").read_bytes()
    except OSError:
        return
    (own / tls / "ca.pem").write_bytes(authority)


def _read(file: Path, known: dict[str, Any]) -> dict[str, Any]:
    """What is ``known`` of the JSON object in a file, {} if that cannot be read.

    By the rules of the command, or the helper would end up at another daemon than a
    terminal: a byte that is not UTF-8 is no obstacle, nor is what follows the object.
    """
    try:
        text = file.read_bytes().decode("utf-8", "replace").lstrip(" \t\r\n")
        found, _ = json.JSONDecoder().raw_decode(text)
        read: dict[str, Any] = _only(known, found)
    except (OSError, ValueError, RecursionError):
        return {}
    return read


def _only(known: Any, found: Any) -> Any:
    """The fields that are ``known``, with a value of the right kind. A name counts in
    upper and in lower case, and null as if it was not there."""
    kind = known if isinstance(known, type) else dict
    if not isinstance(found, kind):
        raise ValueError(f"not a {kind.__name__}")
    if kind is not dict:
        return found
    names = {name.lower(): name for name in known}
    return {
        names[name.lower()]: _only(known[names[name.lower()]], value)
        for name, value in found.items()
        if name.lower() in names and value is not None
    }
