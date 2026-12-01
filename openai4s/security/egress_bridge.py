"""Relay a private network namespace's loopback port to the egress proxy (G-76).

A Linux kernel runs under bubblewrap with ``--unshare-net``: its network
namespace is private, its loopback is its own, and the daemon's 127.0.0.1 is
unreachable from it. That is the boundary and it stays. What crosses it is a
*file*: the egress proxy also listens on a unix socket
(``EgressProxy.unix_socket``), which the sandbox can see through its read-only
view of the host. This script is how a Cell's ordinary HTTP client reaches it.

It runs inside the sandbox, in front of the worker command::

    python -I -S egress_bridge.py <unix-socket> <port> -- <worker argv...>

It binds ``127.0.0.1:<port>`` inside the namespace, forks one forwarder that
relays each accepted connection to the unix socket byte for byte, and then
**execs the worker in its own process**, so the worker keeps the PID bubblewrap
started and the single-user interrupt path, which pins bubblewrap's one direct
child, still finds it. The forwarder is the worker's child: it closes every
inherited descriptor (the protocol pipes included), dies with the worker
(``PR_SET_PDEATHSIG``, with a parent-PID watch as the fallback), and shares its
process group, so stopping the kernel stops it too.

It decides nothing. Every connection still has to present the kernel's token
to the proxy, which applies the allowlist. And it never stands between the
worker and its start: if the port cannot be bound or the fork fails, the worker
is exec'd anyway, with no network -- today's posture.

Run as a script under ``-I -S``: stdlib only, no package imports, no site.
"""

from __future__ import annotations

import os
import selectors
import signal
import socket
import sys
import threading
import time

_CHUNK = 64 * 1024
_IDLE_TIMEOUT_S = 300.0
_MAX_CONNECTIONS = 64


def _set_parent_death_signal() -> None:
    if not sys.platform.startswith("linux"):
        return
    try:
        import ctypes

        libc = ctypes.CDLL(None, use_errno=True)
        PR_SET_PDEATHSIG = 1
        libc.prctl(PR_SET_PDEATHSIG, int(signal.SIGKILL), 0, 0, 0)
    except Exception:  # noqa: BLE001 - the parent watch below still applies
        pass


def _watch_parent(parent: int) -> None:
    while True:
        if os.getppid() != parent:
            os._exit(0)
        time.sleep(1.0)


def _relay(client: socket.socket, upstream: socket.socket) -> None:
    peer = {client: upstream, upstream: client}
    reading = {client: True, upstream: True}
    selector = selectors.DefaultSelector()
    try:
        for sock in (client, upstream):
            sock.settimeout(_IDLE_TIMEOUT_S)
            selector.register(sock, selectors.EVENT_READ)
        while reading[client] or reading[upstream]:
            events = selector.select(timeout=_IDLE_TIMEOUT_S)
            if not events:
                return
            for key, _mask in events:
                sock = key.fileobj
                try:
                    data = sock.recv(_CHUNK)  # type: ignore[union-attr]
                except OSError:
                    return
                if not data:
                    reading[sock] = False  # type: ignore[index]
                    selector.unregister(sock)
                    try:
                        peer[sock].shutdown(socket.SHUT_WR)  # type: ignore[index]
                    except OSError:
                        pass
                    continue
                try:
                    peer[sock].sendall(data)  # type: ignore[index]
                except OSError:
                    return
    finally:
        selector.close()


def _serve_one(client: socket.socket, socket_path: str, slots) -> None:
    upstream = None
    try:
        upstream = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        upstream.settimeout(15.0)
        upstream.connect(socket_path)
        _relay(client, upstream)
    except OSError:
        pass
    finally:
        for sock in (upstream, client):
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass
        slots.release()


def serve(listener: socket.socket, socket_path: str) -> None:
    """Accept forever, one thread per connection, at most 64 at once."""

    slots = threading.BoundedSemaphore(_MAX_CONNECTIONS)
    while True:
        try:
            client, _addr = listener.accept()
        except OSError:
            return
        if not slots.acquire(blocking=False):
            client.close()
            continue
        threading.Thread(
            target=_serve_one, args=(client, socket_path, slots), daemon=True
        ).start()


def _forwarder(listener: socket.socket, socket_path: str, parent: int) -> None:
    _set_parent_death_signal()
    if os.getppid() != parent:  # the worker is already gone
        os._exit(0)
    # Hold none of the worker's descriptors: a protocol pipe kept open here
    # would hide the worker's exit from the Host's reader.
    devnull = os.open(os.devnull, os.O_RDWR)
    for fd in (0, 1, 2):
        os.dup2(devnull, fd)
    kept = listener.fileno()
    os.closerange(3, kept)
    os.closerange(kept + 1, 1 << 16)
    threading.Thread(target=_watch_parent, args=(parent,), daemon=True).start()
    serve(listener, socket_path)
    os._exit(0)


def _exec_worker(command: list[str]) -> None:
    # This interpreter ignores SIGPIPE and SIGXFSZ at start-up, and an ignored
    # disposition survives exec. The worker must start with the defaults it
    # would have had from bubblewrap directly (an R `system()` child, say).
    for name in ("SIGPIPE", "SIGXFSZ"):
        number = getattr(signal, name, None)
        if number is not None:
            try:
                signal.signal(number, signal.SIG_DFL)
            except (OSError, ValueError):
                pass
    os.execvp(command[0], command)


def main(argv: list[str]) -> None:
    try:
        separator = argv.index("--")
    except ValueError:
        sys.stderr.write("egress_bridge: usage: <socket> <port> -- <command...>\n")
        raise SystemExit(64)
    head, command = argv[:separator], argv[separator + 1 :]
    if len(head) != 2 or not command:
        sys.stderr.write("egress_bridge: usage: <socket> <port> -- <command...>\n")
        raise SystemExit(64)
    socket_path, port_text = head
    try:
        port = int(port_text)
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(("127.0.0.1", port))
        listener.listen(64)
        parent = os.getpid()
        child = os.fork()
    except (OSError, ValueError) as exc:
        sys.stderr.write(
            f"[openai4s] egress bridge unavailable ({exc}); cells have no network\n"
        )
        _exec_worker(command)
    if child == 0:
        _forwarder(listener, socket_path, parent)
    listener.close()
    _exec_worker(command)


if __name__ == "__main__":
    main(sys.argv[1:])
