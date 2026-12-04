"""Managed endpoint registration and readiness behavior for host RPC calls.

The service preserves the legacy metadata/approval model.  It stores start and
stop scripts but never executes them, and its readiness probe does not add a new
permission or egress policy; those security changes require a separate design.
"""

from __future__ import annotations

import hashlib
import socket
import threading
import urllib.parse as urllib_parse
from typing import Callable, Protocol


class EndpointStore(Protocol):
    def list_endpoints(self) -> list[dict]: ...

    def upsert_endpoint(self, name: str, **fields) -> None: ...


_FALLBACK_PORT_LOCK = threading.Lock()
_FALLBACK_PORT_NEXT = 19999


def fallback_port(lo: int, hi: int) -> int:
    global _FALLBACK_PORT_NEXT
    with _FALLBACK_PORT_LOCK:
        if _FALLBACK_PORT_NEXT < lo or _FALLBACK_PORT_NEXT >= hi:
            _FALLBACK_PORT_NEXT = lo
        else:
            _FALLBACK_PORT_NEXT += 1
        return _FALLBACK_PORT_NEXT


def free_port(lo: int = 20000, hi: int = 29999, tries: int | None = None) -> int:
    """Pick a free port from the managed endpoint band."""
    attempts = tries if tries is not None else max(0, hi - lo + 1)
    permission_denied = False
    for port in range(lo, hi + 1):
        if attempts <= 0:
            break
        attempts -= 1
        candidate = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            candidate.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            candidate.bind(("127.0.0.1", port))
            return port
        except PermissionError:
            permission_denied = True
            continue
        except OSError:
            continue
        finally:
            candidate.close()
    if permission_denied:
        return fallback_port(lo, hi)
    raise RuntimeError(f"free_port: no free port found in {lo}-{hi}")


def endpoint_fingerprint(url, start, stop, live, skill, credential) -> str:
    """Hash every identity-bearing field used for no-op/change detection."""
    blob = "\x00".join(
        str(value or "") for value in (url, start, stop, live, skill, credential)
    )
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def _is_own_managed_endpoint(url: str, own_port: int | None) -> bool:
    """True only for loopback on the port this daemon allocated for it.

    Deliberately not "starts with http://127.0.0.1": an agent may register any
    URL, and `127.0.0.1:<some other service>` is exactly the local port scan
    the guard exists to stop.
    """
    if not own_port:
        return False
    if any(dropped in url for dropped in "\t\r\n"):
        # R9-PORT-3: `urlsplit` reads a URL with these dropped, and the
        # opener sends them. `http://127.0.0.1:\t8080` was this port to the
        # lines below, and went out with the tab in `Host`.
        return False
    try:
        parts = urllib_parse.urlsplit(url)
        # R9-PORT-2: read here, where a port that is no port is caught. Read
        # below, it raised out of `probe_ready` for a loopback URL.
        port = parts.port
    except ValueError:
        return False
    if parts.hostname not in ("127.0.0.1", "::1", "localhost"):
        return False
    return port == int(own_port)


def _probe_opener(pin: tuple | None = None):
    """The opener a readiness probe is sent with (R7-LEAD-4).

    ``urlopen`` follows a redirect wherever it points, and only the URL that
    was registered had been checked. An endpoint that answered its live route
    with ``Location: http://127.0.0.1:<port>/`` turned the probe's boolean
    into "does that loopback port answer", and so could the daemon's own
    managed endpoint, whose URL is not checked at all. A redirect is followed
    only to the origin the probe was sent to: the same scheme, host and port,
    as urllib reads them. ``/health`` to ``/health/`` still works.

    ``pin``: what the SSRF check found for the probe's host (R9-REV-1). The
    opener dials those addresses. ``None`` when the URL was not checked: the
    daemon's own endpoint, or a guard that is opted out.
    """
    import urllib.request

    from openai4s import tls_trust, webtools

    class _SameOrigin(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
            # A location urllib refuses is a ``ValueError``: not ready.
            target = urllib.request.Request(newurl)
            asked = (req.type, (req.host or "").lower())
            if (target.type, (target.host or "").lower()) != asked:
                return None
            return super().redirect_request(req, fp, code, msg, headers, newurl)

    handlers = (
        (tls_trust.https_handler(),) if pin is None else webtools.pinned_handlers(pin)
    )
    return urllib.request.build_opener(_SameOrigin, *handlers)


def probe_ready(
    url: str, live_route: str, timeout: float = 2.0, own_port: int | None = None
) -> bool:
    """Return whether the endpoint's live route responds with any 2xx status.

    The URL is agent-supplied: `register` takes `spec["url"]` and only falls
    back to `http://127.0.0.1:<port>` when none was given. So this used to be a
    blind SSRF oracle — a cell could register an endpoint pointing at
    `169.254.169.254` or any host on the daemon's network, call probe, and read
    existence off the boolean. It returns no body, which is why "oracle"
    rather than "exfiltration", but a port scanner is a real capability and
    cloud metadata endpoints are a real target.

    It now goes through the same two guards every other outbound request in
    this codebase does: the egress allowlist first (so a blocked domain
    short-circuits with no DNS at all), then the SSRF check on the resolved
    address. A refusal is reported as "not ready" rather than raised, because
    that is what the caller asked -- whether the endpoint is live -- and an
    endpoint the daemon may not reach is not live to it.

    `own_port` is the exception that keeps the feature working. A managed local
    endpoint *is* a loopback service on a port this daemon allocated, so the
    SSRF guard would refuse the normal case along with the attack. Guarding
    everything and then exempting the one address the daemon chose itself is
    narrower than trusting whatever URL was registered.
    """
    import http.client
    import urllib.error

    from openai4s import webtools

    route = live_route or "/health"
    probe_url = url.rstrip("/") + "/" + route.lstrip("/")
    if not probe_url.lower().startswith(("http://", "https://")):
        # R7-LEAD-4: the daemon's own endpoint is not checked below, and the
        # opener has a handler for other schemes (``ftp://`` was dialled).
        return False

    pin = None
    if not _is_own_managed_endpoint(url, own_port):
        # Anything that is not this daemon's own loopback service goes through
        # the two guards every other outbound request here uses: the egress
        # allowlist first, so a blocked domain short-circuits with no DNS, then
        # the SSRF check on the resolved address.
        from openai4s import egress

        try:
            egress.check_url(probe_url)
            # R9-REV-1: and the probe dials what that check found. urllib
            # resolved the name a second time, so a name that answered the
            # check with nothing, or with a public address, could answer the
            # probe with an inner one.
            pin = webtools.guard_url(probe_url)
        except Exception:  # noqa: BLE001 - a refusal is "not ready", not a raise
            return False
    try:
        with _probe_opener(pin).open(probe_url, timeout=timeout) as response:
            return 200 <= getattr(response, "status", response.getcode()) < 300
    except (
        urllib.error.URLError,
        OSError,
        ValueError,
        webtools.SSRFBlocked,
        http.client.HTTPException,
    ):
        # ``SSRFBlocked``: the check a connection makes for a name the first
        # check got no answer for.
        # R9-PORT-3: ``HTTPException``, which urllib hands on as it is: a
        # URL `http.client` will not send (a tab, a line break or a space
        # in it), and an answer that is not HTTP.
        return False


class EndpointService:
    """Own managed endpoint metadata, change detection, and readiness probes."""

    def __init__(
        self,
        store: EndpointStore,
        *,
        allocate_port: Callable[[], int] = free_port,
        readiness_probe: Callable[..., bool] = probe_ready,
        fingerprint: Callable[..., str] = endpoint_fingerprint,
    ) -> None:
        self.store = store
        self.allocate_port = allocate_port
        self.readiness_probe = readiness_probe
        self.fingerprint = fingerprint

    def free_port(self) -> int:
        return self.allocate_port()

    def list(self) -> list[dict]:
        return self.store.list_endpoints()

    def register(self, spec: dict) -> dict:
        name = spec["name"]
        url = spec.get("url") or ""
        is_remote = url.startswith("https://")
        existing = next(
            (
                endpoint
                for endpoint in self.store.list_endpoints()
                if endpoint["name"] == name
            ),
            None,
        )

        if is_remote:
            start = stop = live = None
            port = None
        else:
            port = (
                spec.get("port") or (existing or {}).get("port") or self.allocate_port()
            )
            url = url or f"http://127.0.0.1:{port}"
            start = spec.get("start") or spec.get("start_script")
            stop = spec.get("stop") or spec.get("stop_script")
            live = spec.get("live") or spec.get("live_route") or "/health"

        credential = spec.get("credential")
        new_fingerprint = self.fingerprint(
            url,
            start,
            stop,
            live,
            spec.get("skill"),
            credential,
        )
        approval = None
        if existing is not None:
            old_fingerprint = self.fingerprint(
                existing.get("url"),
                existing.get("start_script"),
                existing.get("stop_script"),
                existing.get("live_route"),
                existing.get("skill"),
                existing.get("credential"),
            )
            if old_fingerprint == new_fingerprint:
                return {
                    "name": name,
                    "url": url,
                    "port": port,
                    "status": existing.get("status", "registered"),
                    "changed": False,
                }
            if not spec.get("approved"):
                approval = {
                    "required": True,
                    "reason": "endpoint script changed",
                    "start_script": start,
                    "stop_script": stop,
                }

        status = "registered" if approval is None else "awaiting_approval"
        self.store.upsert_endpoint(
            name,
            url=url,
            skill=spec.get("skill"),
            port=port,
            status=status,
            credential=credential,
            start_script=start,
            stop_script=stop,
            live_route=live,
        )
        result = {
            "name": name,
            "url": url,
            "port": port,
            "status": status,
            "remote": is_remote,
            "changed": True,
        }
        if approval is not None:
            result["approval"] = approval
        return result

    def status(self, name: str) -> dict:
        for endpoint in self.store.list_endpoints():
            if endpoint["name"] == name:
                return endpoint
        raise KeyError(f"no endpoint {name!r}")

    def probe(self, name: str) -> dict:
        endpoint = self.status(name)
        url = endpoint.get("url") or ""
        if url.startswith("https://"):
            ready = True
        else:
            ready = self.readiness_probe(
                url,
                endpoint.get("live_route") or "/health",
                own_port=endpoint.get("port"),
            )
        status = "live" if ready else "starting"
        self.store.upsert_endpoint(name, status=status)
        return {"name": name, "url": url, "ready": ready, "status": status}


__all__ = [
    "EndpointService",
    "endpoint_fingerprint",
    "fallback_port",
    "free_port",
    "probe_ready",
]
