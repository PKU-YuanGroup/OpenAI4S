"""``openai4s share import <url>``: every hop is validated, and dialled where
it was checked.

The download said it re-validated every redirect hop (``docs/webshare.md``),
and held a loop for it. ``urlopen`` followed a redirect by itself, so the loop
never saw one: the server of a share link could send the daemon's download on
to plain http, to another scheme, to this machine, or to an address of the
network the daemon is in, and the answer came back as the bundle.

Three more things the link's own check did not hold:

* the address check asked six ``ipaddress`` flags, which set nothing for the
  shared address space (100.64.0.0/10: a carrier-grade NAT, one cloud's
  metadata service, the peers of a mesh VPN) nor for an inner IPv4 address
  carried in a 6to4 one (R8-REV-5);
* the name was resolved once to be checked and again to be dialled, and
  whoever answers for a name answers both times;
* ``allow_insecure`` exempts a loopback link, for a relay under development
  on this machine. A redirect followed by hand would have handed the same
  exemption to any public server's ``Location``.

Nothing here reaches the network: every server is a loopback stand-in, names
are answered by the test, and a connect to anything else is refused by the
test itself (``dialled``) whatever the code under test does.
"""

from __future__ import annotations

import email
import errno
import http.server
import io
import ipaddress
import socket
import threading
import urllib.error
import urllib.request

import pytest

from openai4s.share import fetch
from openai4s.share.fetch import BundleFetchError, fetch_bundle

#: An address of the public internet (the one this suite's other network
#: tests answer a name with). Nothing is ever sent to it: see ``dialled``.
PUBLIC = "93.184.216.34"
BUNDLE = b"a share bundle, as far as the download is concerned"


class _StandIn:
    """A loopback HTTP server that answers each path as ``routes`` says:
    ``path -> (status, Location or None, body)``."""

    def __init__(self) -> None:
        self.routes: dict[str, tuple[int, str | None, bytes]] = {}
        self.seen: list[str] = []
        self.connections = 0
        outer = self

        class _Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802 - the stdlib's name
                outer.seen.append(self.path)
                status, location, body = outer.routes.get(self.path, (404, None, b""))
                self.send_response(status)
                if location is not None:
                    self.send_header("Location", location)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_CONNECT(self) -> None:  # noqa: N802 - the stdlib's name
                outer.seen.append(f"CONNECT {self.path}")
                self.send_error(502)

            def log_message(self, *_args: object) -> None:
                return None

        class _Server(http.server.ThreadingHTTPServer):
            daemon_threads = True

            def get_request(self):  # noqa: ANN202 - the stdlib's signature
                outer.connections += 1
                return super().get_request()

        self._server = _Server(("127.0.0.1", 0), _Handler)
        self.port = int(self._server.server_address[1])
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def url(self, path: str = "/bundle") -> str:
        return f"http://127.0.0.1:{self.port}{path}"

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()


@pytest.fixture
def stand_in():
    made: list[_StandIn] = []

    def make() -> _StandIn:
        made.append(_StandIn())
        return made[-1]

    yield make
    for server in made:
        server.close()


@pytest.fixture(autouse=True)
def _no_proxy_of_this_machine(monkeypatch):
    """urllib asks the environment and, on macOS, the system settings for a
    proxy. The developer's own must not carry a test's request."""
    for name in ("http_proxy", "https_proxy", "all_proxy", "no_proxy"):
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.upper(), raising=False)
    monkeypatch.setattr(urllib.request, "getproxies", lambda: {})


@pytest.fixture(autouse=True)
def dialled(monkeypatch):
    """Every address a socket of this process was asked to connect to.

    Only this machine is ever connected to. Anything else is written down
    and refused here, as an unreachable network would refuse it.
    """
    asked: list[tuple[str, int]] = []
    connect = socket.socket.connect

    def recorded(self, address):  # noqa: ANN001, ANN202
        if not isinstance(address, tuple):
            return connect(self, address)
        host, port = str(address[0]), int(address[1])
        asked.append((host, port))
        if not ipaddress.ip_address(host.split("%", 1)[0]).is_loopback:
            raise OSError(errno.ENETUNREACH, "refused by the test: not this machine")
        return connect(self, address)

    monkeypatch.setattr(socket.socket, "connect", recorded)
    return asked


@pytest.fixture
def answers(monkeypatch):
    """Answer names by hand: ``answers({name: [first, then, ...]})``.

    Each lookup of a name takes its next answer, and the last one repeats, so
    a name can be answered differently the second time it is asked. An
    address resolves to itself; any other name does not resolve. Returns the
    names that were looked up, in order.
    """
    asked: list[str] = []
    table: dict[str, list[str]] = {}
    real = socket.getaddrinfo

    def getaddrinfo(host, port, *args, **kwargs):
        if not isinstance(host, str):
            return real(host, port, *args, **kwargs)
        try:
            address = str(ipaddress.ip_address(host.split("%", 1)[0]))
        except ValueError:
            asked.append(host)
            if host not in table:
                raise socket.gaierror(socket.EAI_NONAME, "not answered by the test")
            queue = table[host]
            address = queue.pop(0) if len(queue) > 1 else queue[0]
        if ":" in address:
            return [
                (
                    socket.AF_INET6,
                    socket.SOCK_STREAM,
                    socket.IPPROTO_TCP,
                    "",
                    (address, port or 0, 0, 0),
                )
            ]
        return [
            (
                socket.AF_INET,
                socket.SOCK_STREAM,
                socket.IPPROTO_TCP,
                "",
                (address, port or 0),
            )
        ]

    def answer(names: dict[str, list[str]]) -> list[str]:
        table.update({name: list(given) for name, given in names.items()})
        return asked

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    return answer


def _scripted(monkeypatch, *script: str | bytes) -> list[tuple[str, object]]:
    """Answer the download's hops without a socket: a ``str`` is a redirect
    to it, ``bytes`` the body. Returns ``(url, pin)`` of each hop opened."""
    opened: list[tuple[str, object]] = []
    left = list(script)

    def _open(request, *, timeout, pin):  # noqa: ANN001, ANN202
        opened.append((request.full_url, pin))
        answer = left.pop(0)
        if isinstance(answer, bytes):
            response = io.BytesIO(answer)
            response.headers = email.message_from_string("\n")  # type: ignore[attr-defined]
            return response
        raise urllib.error.HTTPError(
            request.full_url,
            302,
            "Found",
            email.message_from_string(f"Location: {answer}\n\n"),  # type: ignore[arg-type]
            io.BytesIO(b""),
        )

    # ``raising=False``: on a tree without this seam the download still goes
    # out by its own client, and the test fails on what that client does.
    monkeypatch.setattr(fetch, "_open", _open, raising=False)
    return opened


# --------------------------------------------------------------------------
# a redirect is validated like the link
# --------------------------------------------------------------------------


@pytest.mark.parametrize("code", [301, 302, 303, 307, 308])
def test_a_redirect_is_followed_where_the_link_itself_may_go(stand_in, code):
    relay = stand_in()
    relay.routes["/bundle"] = (code, "/moved", b"")
    relay.routes["/moved"] = (200, None, BUNDLE)

    assert fetch_bundle(relay.url(), allow_insecure=True, timeout=5) == BUNDLE
    # A ``Location`` is read against the URL that answered with it.
    assert relay.seen == ["/bundle", "/moved"]


def test_a_redirect_keeps_the_path_it_names(stand_in):
    """A bare link gets the ``/bundle`` path because of how share links are
    written. A redirect names its own path, and that is the one requested."""
    relay, store = stand_in(), stand_in()
    relay.routes["/bundle"] = (302, f"http://127.0.0.1:{store.port}/", b"")
    store.routes["/"] = (200, None, BUNDLE)

    assert fetch_bundle(relay.url(), allow_insecure=True, timeout=5) == BUNDLE
    assert store.seen == ["/"]


@pytest.mark.parametrize("host", ["127.1", "inner.example"])
def test_a_redirect_to_plain_http_is_not_followed(stand_in, answers, host):
    """The link itself may be plain http only on loopback, written as
    loopback. So may a hop: this one is to a server of this machine by a name
    the check does not take for one, and it answered with its own content."""
    relay, inner = stand_in(), stand_in()
    relay.routes["/bundle"] = (302, f"http://{host}:{inner.port}/x", b"")
    inner.routes["/x"] = (200, None, b"what only this machine was to read")
    asked = answers({"inner.example": ["127.0.0.1"]})

    with pytest.raises(BundleFetchError, match="plaintext http"):
        fetch_bundle(relay.url(), allow_insecure=True, timeout=5)

    assert inner.seen == []
    assert inner.connections == 0
    assert asked == [], "a hop that is refused for its scheme is not looked up"


@pytest.mark.parametrize(
    "target",
    [
        "https://10.0.0.5/x",
        "https://192.168.1.1/admin",
        "https://169.254.169.254/latest/meta-data/",
        "https://100.100.100.200/latest/meta-data/",
        "https://[fd00::5]/x",
    ],
)
def test_a_redirect_to_an_address_of_the_inner_network_is_not_dialled(
    stand_in, dialled, target
):
    relay = stand_in()
    relay.routes["/bundle"] = (302, target, b"")

    with pytest.raises(BundleFetchError, match="private address"):
        fetch_bundle(relay.url(), allow_insecure=True, timeout=5)

    assert dialled == [("127.0.0.1", relay.port)]


def test_a_redirect_to_another_scheme_is_not_followed(stand_in):
    """urllib's own redirect handler follows one to ``ftp://``."""
    relay, other = stand_in(), stand_in()
    relay.routes["/bundle"] = (302, f"ftp://127.0.0.1:{other.port}/x", b"")

    with pytest.raises(BundleFetchError, match="must be https"):
        fetch_bundle(relay.url(), allow_insecure=True, timeout=2)

    assert other.connections == 0


def test_no_more_than_three_redirects_are_followed(stand_in):
    relay = stand_in()
    relay.routes.update(
        {
            "/bundle": (302, "/1", b""),
            "/1": (302, "/2", b""),
            "/2": (302, "/3", b""),
            "/3": (200, None, BUNDLE),
        }
    )
    assert fetch_bundle(relay.url(), allow_insecure=True, timeout=5) == BUNDLE

    relay.seen.clear()
    relay.routes["/3"] = (302, "/4", b"")
    relay.routes["/4"] = (200, None, BUNDLE)
    with pytest.raises(BundleFetchError, match="too many redirects"):
        fetch_bundle(relay.url(), allow_insecure=True, timeout=5)
    assert relay.seen == ["/bundle", "/1", "/2", "/3"]


def test_a_redirect_that_names_nowhere_is_an_error_of_the_download(stand_in):
    relay = stand_in()
    relay.routes["/bundle"] = (302, None, b"")

    with pytest.raises(BundleFetchError, match="redirect without a Location"):
        fetch_bundle(relay.url(), allow_insecure=True, timeout=5)


def test_a_redirect_to_no_url_is_an_error_of_the_download(monkeypatch, answers):
    """Not a traceback out of the route: the import answers 400 for a
    ``BundleFetchError`` and 500 for anything else."""
    answers({"relay.example": [PUBLIC]})
    _scripted(monkeypatch, "https://[::1/x")

    with pytest.raises(BundleFetchError, match="not valid"):
        fetch_bundle("https://relay.example/bundle", timeout=3)


@pytest.mark.parametrize("location", ["https://[::1/x", "//[::1/x", "https://[zz]/x"])
def test_so_is_one_a_server_sends(stand_in, location):
    """R10-REV-4: asked of a server this time. The test above hands the
    download its hops, and so never ran the handler urllib reads a redirect
    with: that one parses the ``Location`` before it asks whether to follow
    it, and its ``ValueError`` for a header it cannot parse came out of the
    download as it was."""
    relay = stand_in()
    relay.routes["/bundle"] = (302, location, b"")

    with pytest.raises(BundleFetchError):
        fetch_bundle(relay.url(), allow_insecure=True, timeout=5)

    assert relay.seen == ["/bundle"]


def test_a_redirect_to_a_port_that_is_no_number_is_one_too(stand_in, answers, dialled):
    relay = stand_in()
    relay.routes["/bundle"] = (302, "https://relay.example:x/", b"")
    answers({"relay.example": [PUBLIC]})

    with pytest.raises(BundleFetchError, match="not valid"):
        fetch_bundle(relay.url(), allow_insecure=True, timeout=3)

    assert dialled == [("127.0.0.1", relay.port)]


@pytest.mark.parametrize("how", ["the link", "a redirect"])
@pytest.mark.parametrize("port", [65536, 65979])
def test_a_port_above_65535_is_not_looked_up_or_dialled(
    stand_in, answers, dialled, how, port
):
    """No port is above 65535. Such a port was dialled, and glibc's resolver
    takes it modulo 65536: 65979 is 443 there (webtools' R9-PORT-1)."""
    link, relayed = f"https://relay.example:{port}/bundle", []
    if how == "a redirect":
        relay = stand_in()
        relay.routes["/bundle"] = (302, link, b"")
        link, relayed = relay.url(), [("127.0.0.1", relay.port)]
    asked = answers({"relay.example": [PUBLIC]})

    with pytest.raises(BundleFetchError) as refused:
        fetch_bundle(link, allow_insecure=True, timeout=3)

    assert dialled == relayed
    assert asked == []
    assert "not valid" in str(refused.value)


# --------------------------------------------------------------------------
# `allow_insecure` is for the link, not for where a public server sends it
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("target", "refused_as"),
    [
        ("http://127.0.0.1:9/x", "plaintext http"),
        ("http://localhost:9/x", "plaintext http"),
        ("http://[::1]:9/x", "plaintext http"),
        ("https://127.0.0.1/x", "private address"),
    ],
)
def test_a_public_servers_redirect_is_not_let_into_this_machine(
    monkeypatch, answers, dialled, target, refused_as
):
    answers({"relay.example": [PUBLIC]})
    opened = _scripted(monkeypatch, target, b"what only this machine was to read")

    with pytest.raises(BundleFetchError, match=refused_as):
        fetch_bundle("https://relay.example/bundle", allow_insecure=True, timeout=3)

    assert [url for url, _pin in opened] == ["https://relay.example/bundle"]
    assert dialled == []


def test_the_exemption_is_not_taken_up_again_after_a_public_hop(monkeypatch, answers):
    """Loopback, then a public server, then loopback again: the last hop is
    the public server's to name, and it is not exempt."""
    answers({"relay.example": [PUBLIC]})
    opened = _scripted(
        monkeypatch,
        "https://relay.example/x",
        "http://127.0.0.1:9/y",
        b"what only this machine was to read",
    )

    with pytest.raises(BundleFetchError, match="plaintext http"):
        fetch_bundle("http://127.0.0.1:9/bundle", allow_insecure=True, timeout=3)

    assert [url for url, _pin in opened] == [
        "http://127.0.0.1:9/bundle",
        "https://relay.example/x",
    ]


# --------------------------------------------------------------------------
# a hop is dialled at the addresses it was checked at
# --------------------------------------------------------------------------


def test_the_download_dials_the_address_that_was_checked(answers, dialled):
    """Whoever answers for the link's name answers twice: a public address
    to be checked, this machine to be dialled."""
    asked = answers({"relay.example": [PUBLIC, "127.0.0.1"]})

    with pytest.raises(BundleFetchError, match="download failed"):
        fetch_bundle("https://relay.example/bundle", timeout=3)

    assert dialled == [(PUBLIC, 443)]
    assert asked == ["relay.example"]


def test_each_hop_is_opened_with_what_was_checked_for_it(monkeypatch, answers):
    answers({"relay.example": [PUBLIC], "store.example": ["93.184.216.35"]})
    opened = _scripted(monkeypatch, "https://store.example/b", BUNDLE)

    assert fetch_bundle("https://relay.example/bundle", timeout=3) == BUNDLE
    assert opened == [
        ("https://relay.example/bundle", ("relay.example", (PUBLIC,))),
        ("https://store.example/b", ("store.example", ("93.184.216.35",))),
    ]


def test_a_host_the_client_reads_differently_is_not_dialled(answers, dialled):
    """The check reads the host after the ``@``; the client dials the whole
    authority. Here a resolver answers for that too, with this machine."""
    answers({"relay.example": [PUBLIC], "@relay.example": ["127.0.0.1"]})

    with pytest.raises(BundleFetchError, match="download failed"):
        fetch_bundle("https://@relay.example/bundle", timeout=3)

    assert dialled == []


def test_a_proxy_still_carries_the_download(stand_in, monkeypatch, answers, dialled):
    """Through a proxy the proxy resolves the name, as it always did: the
    link's host is checked here and the request is handed to the proxy."""
    proxy = stand_in()
    monkeypatch.setenv("https_proxy", f"http://127.0.0.1:{proxy.port}")
    monkeypatch.setattr(
        urllib.request, "getproxies", urllib.request.getproxies_environment
    )
    asked = answers({"relay.example": [PUBLIC]})

    with pytest.raises(BundleFetchError, match="download failed"):
        fetch_bundle("https://relay.example/bundle", timeout=3)

    assert proxy.seen == ["CONNECT relay.example:443"]
    assert dialled == [("127.0.0.1", proxy.port)]
    assert asked == ["relay.example"]


# --------------------------------------------------------------------------
# R8-REV-5: what is not the public internet
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "address",
    [
        "100.64.0.1",  # the shared address space of RFC 6598
        "100.100.100.200",  # one cloud's metadata service
        "100.127.255.254",
        "2002:a00:1::1",  # 6to4 of 10.0.0.1
        "2002:6464:64c8::1",  # 6to4 of 100.100.100.200
    ],
)
def test_a_link_to_what_is_not_the_public_internet_is_refused(address, dialled):
    host = f"[{address}]" if ":" in address else address

    with pytest.raises(BundleFetchError, match="private address"):
        fetch_bundle(f"https://{host}/bundle", timeout=3)

    assert dialled == []


def test_a_name_that_resolves_there_is_refused(answers, dialled):
    asked = answers({"relay.example": ["100.100.100.200"]})

    with pytest.raises(BundleFetchError, match="private address"):
        fetch_bundle("https://relay.example/bundle", timeout=3)

    assert dialled == []
    assert asked == ["relay.example"]


def test_a_name_with_no_answer_is_not_dialled(answers, dialled):
    answers({})

    with pytest.raises(BundleFetchError, match="could not resolve"):
        fetch_bundle("https://relay.example/bundle", timeout=3)

    assert dialled == []


# --------------------------------------------------------------------------
# a link that is refused is refused before anything is asked or dialled
# --------------------------------------------------------------------------
#
# The tests above ask a refusal for its words. Let through, a link to this
# machine is refused in other words a line later, and those tests fail; one
# to a public name was looked up and requested, and no test asked. These ask
# what was done.


@pytest.mark.parametrize("allow_insecure", [False, True])
def test_a_link_in_plain_http_to_a_public_name_is_not_requested(
    answers, dialled, allow_insecure
):
    asked = answers({"public.example": [PUBLIC]})

    with pytest.raises(BundleFetchError):
        fetch_bundle(
            "http://public.example/bundle", allow_insecure=allow_insecure, timeout=3
        )

    assert asked == []
    assert dialled == []


def test_nor_is_a_redirect_to_one(stand_in, answers, dialled):
    relay = stand_in()
    relay.routes["/bundle"] = (302, "http://public.example/x", b"")
    asked = answers({"public.example": [PUBLIC]})

    with pytest.raises(BundleFetchError):
        fetch_bundle(relay.url(), allow_insecure=True, timeout=5)

    assert asked == []
    assert dialled == [("127.0.0.1", relay.port)]


@pytest.mark.parametrize("how", ["the link", "a redirect"])
def test_a_link_of_another_scheme_to_a_public_name_is_not_looked_up(
    stand_in, monkeypatch, answers, dialled, how
):
    """urllib has a client for ``ftp:``, and that client looks its host up by
    itself (``gethostbyname``), beside the pin."""
    asked = answers({"public.example": [PUBLIC]})
    by_name: list[str] = []

    def gethostbyname(name):  # noqa: ANN001, ANN202
        by_name.append(str(name))
        raise socket.gaierror(socket.EAI_NONAME, "not answered by the test")

    monkeypatch.setattr(socket, "gethostbyname", gethostbyname)
    link, relayed = "ftp://public.example/bundle", []
    if how == "a redirect":
        relay = stand_in()
        relay.routes["/bundle"] = (302, link, b"")
        link, relayed = relay.url(), [("127.0.0.1", relay.port)]

    with pytest.raises(BundleFetchError):
        fetch_bundle(link, allow_insecure=True, timeout=3)

    assert asked == [] and by_name == []
    assert dialled == relayed


@pytest.mark.parametrize(
    "link",
    [
        "https://u:secret@share.example/bundle",
        "https://user@share.example/bundle",
        # The one hop no address is checked for: a client that takes the
        # whole authority for the host asks a resolver for it, secret and all.
        "http://u:secret@127.0.0.1:9/bundle",
        "http://user@localhost:9/bundle",
    ],
)
def test_a_link_with_credentials_is_refused_before_a_name_is_asked_for(
    answers, dialled, link
):
    asked = answers({"share.example": [PUBLIC]})

    with pytest.raises(BundleFetchError):
        fetch_bundle(link, allow_insecure=True, timeout=3)

    assert asked == []
    assert dialled == []


@pytest.mark.parametrize(
    "answered",
    [
        [PUBLIC, "10.0.0.5"],
        ["10.0.0.5", PUBLIC],
        [PUBLIC, "100.100.100.200"],
        [PUBLIC, "fd00::5"],
    ],
)
def test_a_name_answered_with_a_public_and_an_inner_address_is_not_dialled(
    monkeypatch, dialled, answered
):
    """Refused for the inner one. With that answer passed over instead, the
    public one was dialled, and whoever answers for the name chooses the
    order the next time."""
    asked: list[str] = []

    def getaddrinfo(host, port, *_args, **_kwargs):  # noqa: ANN001, ANN202
        try:
            rows = [str(ipaddress.ip_address(str(host)))]  # an address is itself
        except ValueError:
            asked.append(str(host))
            if host != "both.example":
                raise socket.gaierror(socket.EAI_NONAME, "not answered by the test")
            rows = answered
        return [
            (
                socket.AF_INET6 if ":" in address else socket.AF_INET,
                socket.SOCK_STREAM,
                socket.IPPROTO_TCP,
                "",
                (address, port or 0, 0, 0) if ":" in address else (address, port or 0),
            )
            for address in rows
        ]

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)

    with pytest.raises(BundleFetchError):
        fetch_bundle("https://both.example/bundle", timeout=3)

    assert asked == ["both.example"]
    assert dialled == []
