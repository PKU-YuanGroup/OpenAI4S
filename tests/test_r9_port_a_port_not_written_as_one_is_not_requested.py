"""R9-PORT-1: a port is read only where it is written in digits a socket has.

``http.client`` reads the port of an authority with ``int``, and ``int``
takes more for a number than a port is: white space around the digits, a
sign before them, an underscore between them. The client dialled the number
and named the server by the text that was typed: ``http://plain.example:
%208080/`` went out under ``Host: plain.example: 8080``, a tab, a vertical
tab or a form feed the same way, ``:+8080`` and ``:8_080`` as they stand. A
line feed and a space before the digits were sent as a ``Host`` header
folded over two lines. A carriage return or a line feed alone raised
``http.client``'s bare ``ValueError`` once the rules and the resolver had
been asked.

A port above 65535 was the resolver's to read. Measured through `_http_get`
and `web_probe` on loopback, in a container with no network (glibc, Python
3.12.16 and 3.10.22): it is taken modulo 65536, so a URL that named a port
65536 above the one a server listens on reached that server, which was named
by the number written. On macOS the resolver answers nothing for such a port
and nothing is dialled.

Now the host a URL is checked and dialled under is read only where the port
is written in ASCII digits and is one a socket has (`_dialled_host`). Any
other is the refusal a port that is no number already had: the URL names no
host and port a request can be sent to.

Offline, on the stand-in of
``tests/test_r9_idn_a_fetch_dials_the_name_the_rules_read.py``, with a hop
landed on it whatever port it is dialled on (`any_port`), so that what the
hop names the server is seen. The stand-in's resolver hands a port on as it
is, so one above 65535 lands there as well: what a resolver makes of such a
port is the platform's, and no test here depends on it.
"""

from __future__ import annotations

import re

import pytest

from openai4s import webtools
from openai4s.host import endpoints
from tests import test_r9_idn_a_fetch_dials_the_name_the_rules_read as idn
from tests import (
    test_r9_idn_a_host_in_escapes_or_a_redirect_is_dialled_by_that_name_too as idn2,
)
from tests import test_r9_idn_a_host_left_out_of_ascii_is_not_requested as idn3

scene = idn.scene
opted_out = idn.opted_out
any_port = idn3.any_port
asked_of_the_rules = idn3.asked_of_the_rules

NO_HOST = "names no host and port"

#: What ``int`` reads and no server is called by, after ``plain.example:``;
#: ``{port}`` is the stand-in's. Each was dialled on the number and named to
#: the server as it was typed.
SENT_AS_TYPED = {
    "a_space_before": " {port}",
    "a_space_after": "{port} ",
    "an_escaped_space_before": "%20{port}",
    "a_tab_before": "\t{port}",
    "an_escaped_tab_after": "{port}%09",
    "a_vertical_tab_before": "\x0b{port}",
    "a_form_feed_after": "{port}\x0c",
    "a_plus_sign": "+{port}",
    "an_escaped_plus_sign": "%2B{port}",
    "an_underscore_between_digits": "8_080",
    "an_escaped_underscore": "8%5F080",
    "a_line_feed_and_a_space": "%0A%20{port}",
    "a_carriage_return_a_line_feed_and_a_tab": "%0D%0A%09{port}",
}

#: Ended in ``http.client``'s bare ``ValueError`` ("Invalid header value")
#: once the rules and the resolver had been asked.
RAISED_BARE = {
    "a_line_feed_before": "%0A{port}",
    "a_carriage_return_after": "{port}%0D",
}

#: A number no socket has: what became of it was the resolver's to say.
#: ``{above}`` is 65536 above the stand-in's port.
NO_SOCKET_HAS = {
    "a_minus_sign": "-{port}",
    "one_above_the_last_port": "65536",
    "a_port_65536_above_the_stand_ins": "{above}",
    "far_above_it": "99999999999999999999",
}

NOT_A_PORT = {**SENT_AS_TYPED, **RAISED_BARE, **NO_SOCKET_HAS}


def _port(form: str, port: int) -> str:
    return NOT_A_PORT[form].format(port=port, above=port + 65536)


def test_the_forms_are_the_ones_measured():
    assert (len(SENT_AS_TYPED), len(RAISED_BARE), len(NO_SOCKET_HAS)) == (13, 2, 4)
    assert len(NOT_A_PORT) == 19


@pytest.mark.parametrize("call", ["fetch", "probe"])
@pytest.mark.parametrize("form", list(NOT_A_PORT))
def test_a_port_that_is_not_written_as_one_is_not_requested(any_port, form, call):
    url = f"http://plain.example:{_port(form, any_port.port)}/page"

    with pytest.raises(webtools.UnsupportedURL) as refusal:
        idn3._request(call, url)

    assert NO_HOST in str(refusal.value)
    # Nothing was resolved, dialled or sent for it.
    assert any_port.asked == []
    assert any_port.dialled == []
    assert any_port.hits == []


@pytest.mark.parametrize("form", list(NOT_A_PORT))
def test_the_client_is_asked_for_no_host_of_it(form):
    port = _port(form, 8080)

    assert webtools._dialled_host(f"http://plain.example:{port}/") == ""
    assert webtools._dialled_host(f"http://[2001:db8::1]:{port}/") == ""


@pytest.mark.parametrize("digit", [0xFF18, 0x0668, 0x0966])
def test_digits_that_are_not_ascii_are_no_port_to_it(digit):
    """``int`` reads a full-width, an Arabic-Indic and a Devanagari eight. A
    fetch and a probe refuse such a port before this is asked (R9-IDN-3);
    the guard other modules call asks only this."""

    url = f"http://plain.example:{chr(digit)}080/"

    assert webtools._dialled_host(url) == ""
    with pytest.raises(webtools.UnsupportedURL) as refusal:
        webtools.guard_url(url)
    assert NO_HOST in str(refusal.value)


@pytest.mark.parametrize("tool", ["web_fetch", "web_download"])
def test_the_tools_a_cell_calls_refuse_it_too(any_port, tmp_path, tool):
    url = f"http://plain.example:+{any_port.port}/page"
    kept = tmp_path / "kept.bin"

    with pytest.raises(webtools.UnsupportedURL) as refusal:
        if tool == "web_fetch":
            webtools.web_fetch(url)
        else:
            webtools.web_download(url, str(kept))

    assert NO_HOST in str(refusal.value)
    assert any_port.dialled == []
    assert any_port.hits == []
    assert not kept.exists()


def test_the_opt_out_of_the_address_check_is_no_way_round_it(opted_out):
    """With the address check opted out and ``requests`` installed: neither
    client is handed such a URL."""

    handed, dialled = opted_out

    for url in (
        "http://plain.example:+8080/x",
        "http://plain.example:%208080/x",
        "http://plain.example:65616/x",
    ):
        with pytest.raises(webtools.UnsupportedURL) as refusal:
            webtools._http_get(url, timeout=5)

        assert NO_HOST in str(refusal.value), url
    assert handed == []
    assert dialled == []


# -- the guard other modules call ----------------------------------------------


@pytest.mark.parametrize(
    "form",
    ["a_plus_sign", "an_escaped_space_before", "a_port_65536_above_the_stand_ins"],
)
def test_the_guard_other_modules_call_refuses_it(any_port, form):
    """`guard_url` is what an HTTP MCP connector, the Ollama web tools and an
    endpoint's readiness probe ask before a client of their own dials."""

    url = f"http://plain.example:{_port(form, any_port.port)}/mcp"

    with pytest.raises(webtools.UnsupportedURL) as refusal:
        webtools.guard_url(url)

    assert NO_HOST in str(refusal.value)
    assert any_port.asked == []


def test_an_endpoint_named_with_such_a_port_is_not_ready(any_port):
    """The readiness probe opens the URL with an opener of its own. An
    endpoint on a port in digits is found ready, so the answers below are
    not the answer for every URL."""

    port = any_port.port

    assert endpoints.probe_ready(f"http://plain.example:{port}", "/health") is True
    assert any_port.hits == [("GET", "/health", f"plain.example:{port}")]

    for written in (f"+{port}", f"%20{port}", str(port + 65536)):
        assert (
            endpoints.probe_ready(f"http://plain.example:{written}", "/health") is False
        ), written
    assert any_port.hits == [("GET", "/health", f"plain.example:{port}")]


# -- a redirect ----------------------------------------------------------------


@pytest.mark.parametrize(
    "form",
    [
        "an_escaped_space_before",
        "a_plus_sign",
        "a_carriage_return_a_line_feed_and_a_tab",
        "a_line_feed_before",
        "a_port_65536_above_the_stand_ins",
    ],
)
def test_a_redirect_to_such_a_port_is_refused_where_it_would_be_followed(
    any_port, form
):
    there = f"http://plain.example:{_port(form, any_port.port)}/x"
    first = idn2._moved_to(any_port, there.encode("ascii"))

    with pytest.raises(webtools.UnsupportedURL) as refusal:
        webtools._http_get(first, timeout=5)

    assert NO_HOST in str(refusal.value)
    # The hop that answered with the redirect, and nothing after it.
    assert any_port.names_asked() == ["plain.example"]
    assert any_port.hits == [("GET", "/moved", f"plain.example:{any_port.port}")]


# -- a port in digits ----------------------------------------------------------


@pytest.mark.parametrize("call", ["fetch", "probe"])
@pytest.mark.parametrize("written", ["{port}", "0{port}", "", "65535"])
def test_a_port_in_digits_is_read_as_it_was(any_port, written, call):
    port = written.format(port=any_port.port)

    idn3._request(call, f"http://plain.example:{port}/page")

    assert [host for _method, _path, host in any_port.hits] == [f"plain.example:{port}"]


def test_what_is_read_for_a_port_in_digits():
    read = webtools._dialled_host

    assert read("http://plain.example/") == "plain.example"
    assert read("http://plain.example:/") == "plain.example"
    assert read("http://plain.example:8080/") == "plain.example"
    assert read("http://plain.example:0080/") == "plain.example"
    assert read("http://plain.example:0/") == "plain.example"
    assert read("http://plain.example:65535/") == "plain.example"
    assert read("http://plain.example:65536/") == ""
    assert read("http://[2001:db8::1]/") == "2001:db8::1"
    assert read("http://[2001:db8::1]:/") == "2001:db8::1"
    assert read("http://[2001:db8::1]:8080/") == "2001:db8::1"
    assert read("http://[2001:db8::1]:65536/") == ""
    # The client takes a user name for part of the host, and the guard
    # refuses it for that (R7-LEAD-3): still read here as the client does.
    assert read("http://a@plain.example:80/") == "a@plain.example"


# -- every character beside a port ---------------------------------------------

#: How a swept call may end: answered, or one of the refusals.
ENDINGS = {"answered", "refused first", "UnsupportedURL", "SSRFBlocked"}

#: At least so many of the swept URLs still reach the stand-in. Measured:
#: 659 of the 2,956; on the commit before, 717, of which 20 went out under a
#: ``Host`` whose port was more than digits and 38 named a port above 65535.
SWEPT_AND_REACHED = 650


@pytest.mark.parametrize("call", ["fetch", "probe"])
def test_whatever_reaches_a_server_is_named_by_a_port_in_digits(
    any_port, asked_of_the_rules, call
):
    """The sweep of the R9-IDN-3 file, read for the port: no request reaches
    the stand-in under a ``Host`` with white space or a control character in
    it, or with anything after its last colon but ASCII digits a socket has;
    and no call ends in an exception that is not a refusal."""

    records = idn3._sweep(any_port, asked_of_the_rules, call)

    named = [host for record in records for host in record["named"]]
    assert len(named) >= SWEPT_AND_REACHED
    assert [
        ascii(host) for host in named if re.search(r"[\s\x00-\x20\x7f]", host)
    ] == []
    after_the_colon = [host.rpartition(":")[2] for host in named if ":" in host]
    assert [port for port in after_the_colon if re.search(r"[^0-9]", port)] == []
    assert [port for port in after_the_colon if port and int(port) > 65535] == []
    assert sorted({record["ended"] for record in records} - ENDINGS) == []
