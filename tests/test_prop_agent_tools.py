"""Property tests for the host a network tool asks about and records.

Every property here starts from fixes: the rule each fix established for one
input, stated for all of them.

| bug class | property | fixes |
| --- | --- | --- |
| a network request whose card or remembered rule names no one host | ``test_a_network_request_asks_about_and_remembers_one_host`` | 81ccc17d2 |
| a batch of URLs recorded under hosts a fetch of each would not name | ``test_a_batch_names_each_host_as_a_fetch_of_it_does`` | 23f60d2bc |
"""

from __future__ import annotations

from hypothesis import example, given, settings
from hypothesis import strategies as st

from openai4s import egress
from openai4s.storage.permissions import network_rule_refusal, network_rule_text
from openai4s.tools.literature import WebFetchManyTool
from openai4s.tools.network_access import (
    RequestNetworkAccessTool,
    requested_host_refusal,
)
from openai4s.tools.taxonomy import resource_key
from openai4s.tools.web_fetch import WebFetchTool

#: Pieces of a typed domain that read one way to a client and another to a
#: rule: labels, ASCII and full-width or small dots, wildcards and brackets,
#: separators, invisible characters, spaces and letters the IDNA codec folds.
_PARTS = [
    *["a", "com", "example", "org", "xn--", "-", "0", "192", "2001", "db8"],
    *[".", ".", "．", "。", "｡", "﹒"],
    *["*", "＊", "﹡", "∗", "?", "？", "[", "]", "［"],
    *[":", "：", "/", "／", "@", "%", "%2a", "\\"],
    *["\xad", "​", "‌", "‍", "⁠", "﻿", "͏"],
    *[" ", "　", "\t"],
    *["ß", "ü", "İ", "K", "ſ", "ﬀ", "⒈"],
]


@settings(max_examples=500)  # ~60 confusable parts: 100 rarely meets a pair
@given(parts=st.lists(st.sampled_from(_PARTS), min_size=1, max_size=8))
@example(parts=["＊", ".", "com", ".", "\xad"]).via("81ccc17d2")
@example(parts=["＊", ".", "example", ".", "​"]).via("81ccc17d2")
@example(parts=["［"]).via("81ccc17d2")
@example(parts=[".", " ", "."]).via("81ccc17d2")
@example(parts=[".", "com"]).via("discovered failure")
@example(parts=["。", "a", ".", "com", "。", "。"]).via("discovered failure")
def test_a_network_request_asks_about_and_remembers_one_host(parts: list[str]) -> None:
    """A network request is refused, or asks about one host and remembers one.

    Whatever text a request names as its domain, either it is refused before
    any card, or its card names a host in ASCII and the rule each answer to
    that card would store, as an allow and as a deny, is that host -- not a
    glob, and not another host -- and is saved. (``.com`` asked about
    ``.com`` and remembered ``com``, every name below it.)

    Generalises: 81ccc17d2.
    """
    domain = "".join(parts)
    if requested_host_refusal({"domain": domain}) is not None:
        return
    target = RequestNetworkAccessTool().permission_target({"domain": domain})

    assert target and target.isascii()
    for decision in ("allow", "deny"):
        stored = network_rule_text(target, decision)
        assert stored == target, (decision, stored)
        assert egress.rule_names_host(stored), (decision, stored)
        assert network_rule_refusal(target, decision) is None


_URL = st.builds(
    "".join,
    st.tuples(
        st.sampled_from(["https://", "http://", "HTTPS://", "Http://", ""]),
        st.sampled_from(["", "", "user@", "a:b@"]),
        st.sampled_from(
            [
                "plain.example",
                "WWW.Plain.Example",
                "www.plain.example",
                "pl%61in.example",
                "bücher.example",
                "Other.Example.",
                "192.0.2.1",
                "[2001:db8::1]",
            ]
        ),
        st.sampled_from(["", "", ":443", ":8443", ":80"]),
        st.sampled_from(["", "/", "/x", "/a/b.json"]),
        st.sampled_from(["", "", "?x", "?q=1#frag"]),
    ),
)


@given(urls=st.lists(_URL, max_size=6))
@example(
    urls=[
        "HTTPS://WWW.Plain.Example:443/x",
        "https://plain.example/z",
        "http://Other.Example:8443/",
        "http://pl%61in.example?x",
    ]
).via("23f60d2bc")
def test_a_batch_names_each_host_as_a_fetch_of_it_does(urls: list[str]) -> None:
    """A batch of URLs is recorded under the hosts a fetch of each would name.

    ``web_fetch_many`` hands each URL to ``web_fetch``; the resource keys the
    batch is recorded under are its fixed literature hosts and, for each URL,
    exactly the key a ``web_fetch`` of that URL is recorded under, once each.

    Generalises: 23f60d2bc.
    """
    fixed = [
        resource_key("network", host)
        for host in ("www.ebi.ac.uk", "eutils.ncbi.nlm.nih.gov", "api.biorxiv.org")
    ]
    fetched = [WebFetchTool().resource_keys({"url": url})[0] for url in urls]

    keys = WebFetchManyTool().resource_keys({"urls": urls})

    assert keys == tuple(dict.fromkeys([*fixed, *fetched]))
