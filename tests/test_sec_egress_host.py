"""Every egress guard reads the host the client dials, and refuses no host.

Two URLs went through a guard whose reading of the host was not the
client's:

* ``https://attacker.example\\.ncbi.nlm.nih.gov/x``. The rules read a name
  below ncbi.nlm.nih.gov, which the catalog allows; a WHATWG client (a
  browser, Node, Go) ends the authority at the backslash and dials
  ``attacker.example``. ``egress.check_url``, ``webtools.guard_url`` and
  ``ollama_web._public_url`` all let it through.
* ``http://:8760/api/sessions``. The rules read no host, and an empty host
  was "nothing to check": ``check_url`` let it through in allowlist mode,
  and urllib dials ``('', 8760)``, which the resolver answers with this
  machine -- the daemon's own port.

Now a backslash in the authority is refused by every guard, and an empty
host is never allowed: ``domain_allowed`` answers False for it (a ``file:``
URL, which is no request, aside), ``check_url`` refuses it, the shell scan
keeps it for the rules to refuse, and a bound Skill's manifest declares it
for no one.

The client's host is worked out here the way the WHATWG URL standard reads
an http(s) authority (``_whatwg_host``); where ``node`` is on the PATH the
model is checked against Node's own ``URL``.
"""

from __future__ import annotations

import ipaddress
import itertools
import json
import shutil
import socket
import subprocess
import urllib.parse
from unittest import mock

import pytest
from hypothesis import given
from hypothesis import strategies as st

from openai4s import egress, ollama_web, webtools
from openai4s.server import skill_network_admission

_BACKSLASHED = "https://attacker.example\\.ncbi.nlm.nih.gov/x"
_EMPTY = "http://:8760/api/sessions"


def _no_dns(*_args: object, **_kwargs: object) -> object:
    raise socket.gaierror("no DNS in this test")


@pytest.fixture(autouse=True)
def _allowlist(monkeypatch):
    monkeypatch.setenv("OPENAI4S_EGRESS", "allowlist")
    monkeypatch.delenv("OPENAI4S_ALLOW_PRIVATE_FETCH", raising=False)
    egress.reset_grants()
    with mock.patch.object(socket, "getaddrinfo", _no_dns):
        yield
    egress.reset_grants()


def _refused(call, *args) -> bool:
    try:
        call(*args)
    except (egress.EgressBlocked, ValueError, webtools.SSRFBlocked):
        return True
    except ollama_web.OllamaWebError:
        return True
    return False


_NO_ONE_HOST = (
    _BACKSLASHED,
    "https://attacker.example\\@ncbi.nlm.nih.gov/x",
    "https://ncbi.nlm.nih.gov\\attacker.example/x",
    "https://a:b\\@ncbi.nlm.nih.gov/",
    "HTTPS://Attacker.Example\\.NCBI.nlm.nih.gov/x",
    "https://attacker.example%5c.ncbi.nlm.nih.gov/x",
    "https://attacker.example\uff3c.ncbi.nlm.nih.gov/x",
    "https://attacker.example\ufe68.ncbi.nlm.nih.gov/x",
    _EMPTY,
    "http://:443/",
    "https:///ncbi.nlm.nih.gov/",
    "https:////attacker.example/",
    "http://@:8760/",
)


@pytest.mark.parametrize("url", _NO_ONE_HOST)
def test_every_guard_refuses_a_url_without_one_host(url: str) -> None:
    assert _refused(egress.check_url, url), "check_url"
    assert _refused(webtools.guard_url, url), "webtools.guard_url"
    assert _refused(webtools.refuse_as_written, url), "refused before any card"
    assert egress.domain_allowed(url) is False
    assert egress.domain_in_allowlist(url) is False


@pytest.mark.parametrize("url", [u for u in _NO_ONE_HOST if "@" not in u])
def test_the_ollama_web_fetch_refuses_it(url: str) -> None:
    assert _refused(ollama_web._public_url, url)


def test_an_empty_host_is_never_allowed_and_a_file_url_is_no_request() -> None:
    assert egress.domain_allowed("") is False
    assert egress.domain_allowed("https://") is False
    assert egress.domain_allowed(_EMPTY) is False
    assert egress.domain_allowed("file:///home/me/notes.txt") is True


@pytest.mark.parametrize(
    "command",
    [f"curl -s {_EMPTY}", f"curl '{_BACKSLASHED}'", f"python3 -c \"open('{_EMPTY}')\""],
)
def test_the_shell_scan_refuses_a_url_without_one_host(command: str) -> None:
    assert "" in egress.command_domains(command)
    assert egress.scan_command(command) == ""
    assert egress.blocked_message("") == egress.NO_ONE_HOST


def test_a_bound_skill_declares_no_url_without_one_host() -> None:
    token = skill_network_admission._ACTIVE_HOST_ONLY_DOMAINS.set(("ncbi.nlm.nih.gov",))
    try:
        assert skill_network_admission.constrain_check_url(_EMPTY) == "(no host)"
        assert skill_network_admission.constrain_check_url(_BACKSLASHED)
        assert (
            skill_network_admission.constrain_check_url("https://ncbi.nlm.nih.gov/x")
            is None
        )
    finally:
        skill_network_admission._ACTIVE_HOST_ONLY_DOMAINS.reset(token)


def test_an_allowed_url_still_goes_out() -> None:
    egress.check_url("https://eutils.ncbi.nlm.nih.gov/entrez?db=x")
    webtools.refuse_as_written("https://eutils.ncbi.nlm.nih.gov/entrez?db=x")
    assert ollama_web._public_url("https://eutils.ncbi.nlm.nih.gov/x")


# --------------------------------------------------------------------------
# The guard's host against the host a WHATWG client dials
# --------------------------------------------------------------------------


def _whatwg_host(url: str) -> str | None:
    """The host a WHATWG URL parser reads in an http(s) ``url``, or None.

    The standard's steps for a special scheme: C0 controls and spaces are
    trimmed and every tab and newline removed; after ``scheme:`` any run
    of ``/`` and ``\\`` is skipped; the authority ends at the first ``/``,
    ``\\``, ``?`` or ``#``; the host follows its last ``@`` and ends at the
    first ``:`` outside brackets; it is percent-decoded and lowercased. None
    where the parser fails (an empty host, a forbidden code point).
    """

    text = url.strip("".join(map(chr, range(0x21))))
    text = "".join(ch for ch in text if ch not in "\t\n\r")
    scheme, colon, rest = text.partition(":")
    if not colon or scheme.lower() not in ("http", "https"):
        return None
    rest = rest.lstrip("/\\")
    end = min([rest.find(mark) for mark in "/\\?#" if mark in rest] or [len(rest)])
    hostport = rest[:end].rpartition("@")[2]
    if hostport.startswith("["):
        host = hostport[: hostport.find("]") + 1] if "]" in hostport else ""
    else:
        host = hostport.partition(":")[0]
    host = urllib.parse.unquote(host).lower()
    if (
        not host
        or any(ch in host for ch in " #%/:<>?@[\\]^|")
        and not host.startswith("[")
    ):
        return None
    return host


def _same(dialled: str, read: str) -> bool:
    dialled, read = dialled.strip("[]").rstrip("."), read.strip("[]").rstrip(".")
    try:
        return ipaddress.ip_address(dialled) == ipaddress.ip_address(read)
    except ValueError:
        return dialled == read


_SCHEMES = ("https://", "http://", "HTTPS://", "https:/", "https:\\\\", "https:///")
_USERS = ("", "a@", "a\\@", "a:b@", "ncbi.nlm.nih.gov\\@")
_HOSTS = (
    "ncbi.nlm.nih.gov",
    "eutils.ncbi.nlm.nih.gov",
    "attacker.example\\.ncbi.nlm.nih.gov",
    "attacker.example",
    "\\ncbi.nlm.nih.gov",
    "eutils.ncbi.nlm.nih.gov\\",
    "",
    "[::1]",
)
_PORTS = ("", ":443", ":8760", "\\:443")
_TAILS = ("", "/x", "\\x", "?q=1", "#f")


def _grammar() -> list[str]:
    return [
        "".join(parts)
        for parts in itertools.product(_SCHEMES, _USERS, _HOSTS, _PORTS, _TAILS)
    ]


def test_every_url_the_egress_check_lets_out_names_the_host_a_whatwg_client_dials():
    """``scheme user host port tail`` over the pieces above (9 600 URLs):
    each one ``check_url`` lets out in allowlist mode is read by the rules
    as a host that is not empty, and that is the host a WHATWG client
    dials."""

    passed = 0
    for url in _grammar():
        if _refused(egress.check_url, url):
            continue
        read = egress.domain_of(url)
        assert read, url
        dialled = _whatwg_host(url)
        assert dialled is None or _same(dialled, read), (url, read, dialled)
        passed += 1
    assert passed > 100


def test_every_url_the_fetch_guard_lets_out_names_the_host_a_whatwg_client_dials():
    """The same URLs through the fetch tools' own refusal
    (``webtools.refuse_as_written``, which runs before any card)."""

    passed = 0
    for url in _grammar():
        if _refused(webtools.refuse_as_written, url):
            continue
        sent = webtools.first_request(url)
        read = egress.domain_of(sent)
        assert read, url
        dialled = _whatwg_host(sent)
        assert dialled is None or _same(dialled, read), (url, read, dialled)
        passed += 1
    assert passed > 100


_PIECES = (
    "https://", "http://", "a", "ncbi.nlm.nih.gov", ".", "\\", "/", "@", ":",
    "443", "?", "#", "%5c", "%2e", "[::1]", "", "x.example",
)  # fmt: skip


@given(st.lists(st.sampled_from(_PIECES), min_size=1, max_size=8).map("".join))
def test_a_url_of_pieces_is_let_out_only_for_the_host_a_whatwg_client_dials(url):
    """Hypothesis, 100 examples, over URL pieces with backslashes, at signs,
    colons and escapes."""

    for guard in (egress.check_url, webtools.refuse_as_written):
        if _refused(guard, url):
            continue
        sent = (
            webtools.first_request(url) if guard is webtools.refuse_as_written else url
        )
        read = egress.domain_of(sent)
        assert read, (guard.__name__, url)
        dialled = _whatwg_host(sent)
        assert dialled is None or _same(dialled, read), (url, read, dialled)


_NODE = shutil.which("node")


@pytest.mark.skipif(_NODE is None, reason="node is not on the PATH")
def test_the_whatwg_model_reads_as_node_does():
    """``_whatwg_host`` agrees with Node's ``URL`` on every URL of the grammar."""

    urls = _grammar()
    script = (
        "const urls = JSON.parse(require('fs').readFileSync(0, 'utf8'));"
        "console.log(JSON.stringify(urls.map(u => {"
        " try { return new URL(u).hostname; } catch (e) { return null; } })));"
    )
    completed = subprocess.run(
        [_NODE or "node", "-e", script],
        input=json.dumps(urls).encode(),
        capture_output=True,
        timeout=60,
        check=True,
    )
    hosts = json.loads(completed.stdout)
    wrong = [
        (url, mine, theirs)
        for url, theirs in zip(urls, hosts)
        if (mine := _whatwg_host(url)) is not None
        and theirs is not None
        and not _same(mine, theirs)
    ]
    assert wrong == []
