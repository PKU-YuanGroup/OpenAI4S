"""Single-user bubblewrap's process shape, for hosts that have no bubblewrap.

On Linux a kernel's ``Popen`` starts ``bwrap``, not the worker. In single-user
mode (no ``--unshare-pid``) that launcher:

- runs the worker as its one child, in the session and process group the
  manager created for it (``PipeTransport`` sets ``start_new_session``, and
  ``KernelSandbox.wrap_command`` drops ``--new-session``), so the worker is a
  member of that group and the launcher leads it;
- exits with the worker's status, and a worker killed by signal N as 128 + N
  (bubblewrap's ``propagate_exit_status``), where Popen would say -N;
- goes when the manager goes (``--die-with-parent``). On the GitHub Ubuntu
  runners the worker outlived it (PR #317: the ``host.bash`` case of
  ``test_r1_run_orphan_worker`` passed, so the worker's watch ran after the
  launcher died), so this stand-in leaves its child running too.

``--die-with-parent`` is also documented to end the command with bwrap: it
sets ``PR_SET_PDEATHSIG`` (SIGKILL) on the command, and exec keeps that. The
``pdeathsig`` variant does the same to the worker, so there the worker
outlives its launcher only if it clears the signal. It is Linux only, as
``prctl`` is.

The ``group`` variant puts an intermediate between the launcher and the
worker. It leads a process group of its own inside the launcher's session,
starts a sibling ``sleep`` in that group before the worker, writes the
sibling's pid to ``sibling.pid`` beside the launcher, and goes when the
launcher goes. The worker's parent then leads the worker's group but not its
session, which no product path does.

:func:`bwrap_shaped_sandbox` is a real ``KernelSandbox`` that reports enforced
bubblewrap and starts the worker through this launcher, so the Linux branches
run on macOS. It proves nothing about bubblewrap itself: namespaces, mounts
and the AppArmor policy of a real host are out of its reach.
"""

from __future__ import annotations

import sys
import textwrap
from pathlib import Path

LAUNCHER_SOURCE = textwrap.dedent("""
    import os
    import signal
    import subprocess
    import sys
    import threading
    import time

    variant = sys.argv[1]
    command = sys.argv[sys.argv.index("--") + 1 :]
    parent = os.getppid()
    options = {}
    if variant == "pdeathsig":
        import ctypes

        prctl = ctypes.CDLL(None, use_errno=True).prctl

        def die_with_launcher():
            # In the child, before exec. PR_SET_PDEATHSIG is 1.
            if prctl(1, int(signal.SIGKILL), 0, 0, 0) != 0:
                raise OSError(ctypes.get_errno(), "prctl(PR_SET_PDEATHSIG)")

        options["preexec_fn"] = die_with_launcher
    elif variant == "group":
        command = [sys.executable, "-I", __file__, "intermediate", "--", *command]
        options["preexec_fn"] = os.setpgrp  # the intermediate's own group
    elif variant == "intermediate":
        sibling = subprocess.Popen(
            ["sleep", "600"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        pid_file = os.path.join(os.path.dirname(__file__), "sibling.pid")
        with open(pid_file, "w") as out:
            out.write(str(sibling.pid))
    # No session of its own, and no group but in the group variant: the child
    # joins the launcher's.
    child = subprocess.Popen(command, **options)


    def die_with_parent():
        while os.getppid() == parent:
            time.sleep(0.1)
        os.kill(os.getpid(), signal.SIGKILL)


    threading.Thread(target=die_with_parent, daemon=True).start()
    status = child.wait()
    os._exit(128 - status if status < 0 else status)
    """)


def write_launcher(directory: Path) -> Path:
    """Write the launcher script into ``directory`` and return its path."""
    path = Path(directory) / "bwrap_launcher.py"
    path.write_text(LAUNCHER_SOURCE, encoding="utf-8")
    return path


def bwrap_shaped_sandbox(
    launcher: Path, workspace: Path, temp_dir: Path, variant: str = "plain"
):
    """An enforced-bubblewrap ``KernelSandbox`` whose launcher is the stand-in.

    ``variant`` is ``"plain"``, ``"group"``, or ``"pdeathsig"`` on Linux (see
    above).
    """
    from openai4s.security.sandbox import KernelSandbox, SandboxStatus

    class _BwrapShaped(KernelSandbox):
        def wrap_command(self, command):
            launch = [sys.executable, "-I", str(launcher), variant, "--"]
            return [*launch, *map(str, command)]

    return _BwrapShaped(
        status=SandboxStatus(
            mode="auto",
            state="enabled",
            backend="bubblewrap",
            enforced=True,
            self_test_passed=True,
            network_policy="blocked",
            workspace=str(workspace),
            temp_dir=str(temp_dir),
            detail="stand-in for single-user bubblewrap's process shape",
        ),
        executable=str(launcher),
        temp_dir=str(temp_dir),
    )
