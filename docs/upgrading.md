# Upgrading

[中文说明](upgrading_zh.md)

An install that is already on 1.0.2 reads "Upgrading to 1.0.3" before the
first start of 1.0.3; that release changes no schema, so an install that
goes straight to it from an older release reads that section after the
ones below.
An install that is already on 1.0.1 reads "Upgrading to 1.0.2" before the
first start of 1.0.2. An install that is already on 1.0.0 reads
"Upgrading to 1.0.1" before the first start of 1.0.1; one that goes straight
to 1.0.2 reads that section and "Upgrading to 1.0.2", and its first open
migrates schema 36 to 45. An install that is already on 0.3.1 reads "Upgrading to 1.0.0"
before the first start of 1.0.0; one that goes straight to 1.0.1 reads that
section and "Upgrading to 1.0.1", and its first open migrates schema 35 to 43.
An install that is already on 0.3.0 reads "Upgrading to 0.3.1" before the first
start of 0.3.1. A database still on 0.2.x is migrated by 0.3.1 straight to
schema 35 in one open: read "Upgrading from 0.2.x to 0.3.0" for the steps up to
schema 32 and "Upgrading to 0.3.1" for 33 through 35. Any jump across releases
works the same way: the first open runs every migration in between, so read
each section from the release after yours up to the one you install. A 0.3.0
install that goes straight to 1.0.1 also crosses schema 33, which rewrites
stored judge rows (see "Upgrading to 0.3.1"). Each release after 1.0.1 is
tested on one upgrade path before it is published; "How a release tests the
upgrade" at the end of this page says which data and which channel that covers
and how to roll back.

## Upgrading to 1.0.3 (schema 45 → 45)

1.0.3 is a security release for the web requests the daemon makes itself:
`web_fetch`, `web_download`, `web_probe`, an endpoint's readiness probe, an
HTTP MCP connector and `openai4s share import`. The schema stays at 45:
nothing is migrated, no `.bak` copy is written, and 1.0.2 opens the same data
directory again. Copy the data directory before you upgrade all the same
(`openai4s stop`, then check `openai4s status`):

```bash
cp -a ~/.openai4s ~/.openai4s-before-1.0.3
```

For an existing PyPI installation, activate its environment and run
`python -m pip install --upgrade "openai4s[science]==1.0.3"`. For a source
checkout, `git fetch --tags && git checkout v1.0.3 && git submodule update --init third_party/OpenMHS`,
then `./setup.sh`. To go back, install 1.0.2 again
(`python -m pip install "openai4s[science]==1.0.2"`); the database needs
nothing.

Check these in the daemon's environment before you upgrade:

- **`requests` beside the daemon.** Where the optional `requests` package is
  installed, 1.0.2 sent the `GET` of every `web_fetch` and `web_download`
  through it. A checked request now goes through the standard library, which
  dials the address that was checked, so what `requests` read on its own is
  no longer read for it: its `certifi` bundle, `REQUESTS_CA_BUNDLE` and
  `CURL_CA_BUNDLE` (name the bundle in `SSL_CERT_FILE` instead, or these
  requests fail to verify a server behind a corporate root), credentials for
  the host from a netrc file, a SOCKS proxy, and a network range in
  `NO_PROXY` (`10.0.0.0/8`: list hosts by name or by address). Where neither
  `REQUESTS_CA_BUNDLE` nor `CURL_CA_BUNDLE` was set, these `https://`
  requests were verified against the roots `certifi` ships; they are now
  verified as on an install without `requests`, against the roots OpenSSL
  finds by default or where `SSL_CERT_FILE` and `SSL_CERT_DIR` point, and on
  macOS, unless one of those is set, against Apple's as well. The netrc file
  was the one `NETRC` names where that is set, and otherwise `~/.netrc`, or
  `~/_netrc` where there is no `~/.netrc`; its `default` entry answered for
  a host it does not name. An IPv6 address in `NO_PROXY` is matched the
  other way round by the two: the standard library matches one written in
  brackets (`[2001:db8::5]`), `requests` one written without them
  (`2001:db8::5`), as tried with `requests` 2.34.2. Where it is written
  without brackets, add it in brackets and keep the other: with the address
  check opted out, a `web_fetch` `GET` or a `web_download` of a URL written
  with an address in brackets still goes through `requests` (below). Four
  more things read differently on such an install: an
  `https://` URL whose host is written with a dot at its end fails to
  verify, a time-out is a `TimeoutError` and an error status a
  `urllib.error.HTTPError` whose text names no URL, the URL handed back
  keeps the case it was typed in, and a `%` that begins no escape is sent
  as typed, where `requests` wrote every `%` of such a URL as `%25`. With
  the address check opted out (`OPENAI4S_ALLOW_PRIVATE_FETCH=1`) `requests`
  still carries a request whose authority is a plain name or a bracketed
  address with a port in digits, and reads all of the above for it as
  before: `SSL_CERT_FILE` alone is not enough there. An install without
  `requests` already used the standard library for all of this.
- **Proxy variables.** `ALL_PROXY` is honoured by `web_fetch`,
  `web_download`, `web_probe` and `web_search` where `HTTP_PROXY` or
  `HTTPS_PROXY` names no proxy for the scheme. 1.0.2 ignored it and
  connected directly wherever the standard library carried the request:
  everywhere without `requests`, and for `web_probe` and a keyed
  `web_search` `POST` with it. A SOCKS proxy in any of the three makes
  `web_fetch`, `web_download` and `web_probe` fail with a sentence naming
  the variable, and `web_search` come back with no results: set an
  `http://` proxy, or list the host in `NO_PROXY`. The daemon's own other
  HTTP clients do not read `ALL_PROXY`, as before, among them the model
  client, the endpoint probe, an HTTP MCP connector (and so the Parallel
  search engine), the Ollama web tools, the Doubao search and `share import`.
- **A proxy whose URL begins with `https://`.** Through such a proxy, a
  checked request (every one, unless the address check is opted out) to an
  `https://` URL now begins with a `CONNECT` sent to the proxy in the clear,
  and so does an opted-out request that `requests` no longer carries (above);
  where the proxy's URL holds both a user name and a password, they go with the
  `CONNECT` in a `Proxy-Authorization` header. So does a checked request to an
  `http://` URL where that proxy is also named for `https://` URLs and
  `NO_PROXY` does not name the proxy's own host. 1.0.2 beside `requests`
  2.34.2 (`urllib3` 2.8.0) spoke TLS to such a proxy from the first byte for
  a `web_fetch` `GET` and for `web_download`, and, read from the code, for
  the `GET`s `web_search` makes itself (search engines, Crossref, arXiv) and
  the update check (science-database queries and dataset imports go through
  the first two); other versions of the two packages were
  not tried. Where `HTTP_PROXY` and `HTTPS_PROXY` name the proxy, 1.0.2 sent
  the same `CONNECT` in the clear without `requests`, and for `web_probe`
  and a keyed `web_search` `POST` with it. Where only `ALL_PROXY` names it,
  1.0.2 connected directly wherever the standard library carried the
  request, and `requests` spoke TLS to the proxy, so the `CONNECT` in the
  clear is new on every install. Where `HTTP_PROXY` and `HTTPS_PROXY` name
  the proxy this was tried with a stand-in proxy on loopback: the `GET`
  `web_fetch` makes, with and without `requests`, and `web_download`,
  `web_probe` and the keyed `POST` with `requests` and an `https://` URL,
  each called directly. The rest was read from the code. This is not fixed
  in 1.0.3.
- **A proxy and the address check.** Through a proxy, the address check is
  made on what this machine's resolver answers, and the proxy then looks the
  name up for itself. A name the two answer differently is fetched from
  where the proxy goes, and a name only the proxy can resolve is not checked
  at all (`share import` refuses that one). That is so in every release,
  this one included, and a proxy set in the system's network settings
  (macOS, Windows) counts as one. Where the daemon must not reach private
  addresses through its proxy, the proxy is the place to refuse them.
- **Addresses that are not the public internet.** The address check refuses
  100.64.0.0/10, the shared address space of RFC 6598: what a carrier-grade
  NAT hands out, where one cloud keeps its metadata service
  (100.100.100.200) and where the peers of a mesh VPN such as Tailscale
  live. It asked six `ipaddress` flags and none of them is set for that
  range, so a URL that named such an address, resolved to one or redirected
  to one was fetched and its body returned to the model, in every release
  from 0.1.0 to 1.0.2. It now refuses whatever is not globally routable,
  for `web_fetch`, `web_download`, `web_probe`, the requests `web_search`
  makes itself, the update check, the endpoint probe, an HTTP MCP connector
  (and so the Parallel search engine), the Ollama web tools, the Doubao
  search and `openai4s share import`. To reach an address there on purpose,
  an MCP server on a mesh VPN for one, set `OPENAI4S_ALLOW_PRIVATE_FETCH=1`,
  as for any other private address. An endpoint there needs it only where
  its URL is `http://`, for the probe to report it ready: one with an
  `https://` URL is reported ready without a probe, as before.
  `share import` has no such switch. The check also refuses `fec0::/10`, the
  site-local IPv6 range that was retired in 2004 and that `ipaddress` still
  counts as global; 1.0.2 let it through.
- **An endpoint whose live route redirects.** An endpoint's readiness probe
  follows a redirect only within the origin it was sent to: the same scheme,
  host and port. It used to follow any redirect, so an endpoint that
  answered its live route with `Location: http://127.0.0.1:<port>/...` made
  the probe report whether that loopback port answers, which is the scan
  the probe's address check exists to stop (0.3.0 and 1.0.2 answer that
  way). A live route that redirects to another host, port or scheme now
  reads as not ready: point `live` at the final URL. The three are compared
  as they are written, so a `Location` that spells out the scheme's own port
  (`https://host:443/...`) where the endpoint's URL does not, or the
  reverse, is another origin too. An endpoint whose URL is not `http://` or
  `https://` is never ready, the daemon's own included.
- **Allow rules for `web_fetch` and `web_download`.** A permission rule for
  either tool is asked about the host the request goes to (below). An allow
  stored under another spelling stops answering for the URLs it was stored
  for: `Plain.Example` and `HTTPS:` answer for no request that is sent,
  `plain.example:443` only for a URL that names port 443 over `http://`,
  and an IPv6 address in brackets with no port (`[2606:4700:4700::1111]`,
  as an earlier card stored it) for none. Where no other allow answers, the
  call is asked about again, and refused where nobody is there to answer:
  that is `web_download`, and `web_fetch` where its shipped allow of `*` was
  removed. Delete such a rule in Settings → Permissions and allow the host
  again. A deny or an ask answers for no less than it did.

URLs that were requested and are now refused, each before anything is
resolved or sent:

- A redirect to a URL that is not `http://` or `https://`. A redirect to
  `file:///...` used to be opened like any other hop, and the fetch returned
  that file of the daemon's machine as the page: to the model, the
  transcript and the model's provider. `data:` came back as a page,
  `ftp://` was dialled, and `Location: URL:http://127.0.0.1:8760/...` was
  followed to loopback. That was so wherever the standard library carried
  the request, which is every install without the optional `requests`
  package (the `science` extra installs none, `singlecell` brings it in),
  in every release from 0.2.0 to 1.0.2 that was tried (0.2.0, 0.3.0,
  1.0.2). `file:` and the `URL:` form were followed under every egress
  mode; the allowlist stopped `data:` and asked about the host of an
  `ftp://` hop. `requests` has no adapter for another scheme: 1.0.2 beside
  `requests` 2.34.2 stopped at such a redirect.
- A URL the address check and the client read as different hosts. The check
  is now made for the host the request dials. A port written with an escaped
  colon (`http://127.0.0.1%3A8760/`) used to be checked as a name no
  resolver knows and then fetched from 127.0.0.1 by the standard library;
  0.2.0, 0.3.0 and 1.0.2 answer that way without `requests`, which asks a
  resolver for the text as typed and gets no answer. A URL with a user
  name before the host (`http://a@host/`) was checked as `host` while
  urllib resolved `a@host`. Such a URL is not
  requested, nor is one whose escapes decode to a `/`, an `@` or a space in
  the host, or one with no host; send credentials in a header. A host
  written with other escapes is checked as the host it is:
  `http://gr%61nted.example/` used to be checked by the egress allowlist as
  `gr%61nted.example` and fetched from `granted.example`.
- Where `requests` is installed, a URL with a backslash in its authority.
  `http://127.0.0.1:8760\@public.example/` passed the loopback check as
  `public.example`, and `requests`, which ends the authority at the
  backslash, fetched it from 127.0.0.1 (0.2.0 and 1.0.2 return the loopback
  page that way, tried with `requests` 2.34.2).
- A host written as numbers that is not an address in dotted form. A
  resolver reads `16843009`, `0x01010101`, `1.1.257` and `01.01.01.01` as
  1.1.1.1 (and `2130706433` or `127.1` as loopback) and dials that address,
  while the rules read the text. Write the address as `a.b.c.d`; a name with
  digits in it (`3com.example`) is read as before.
- A port that is not written in ASCII digits, or is above 65535. The port
  was read with `int`, which takes white space around the digits, a sign and
  an underscore: `http://host:%208080/`, `http://host:+8080/` and
  `http://host:8_080/` were dialled on 8080 and named to the server by the
  text that was typed, `http://host:%0D%0A%098080/` in a `Host` header
  folded over two lines. A port above 65535 was dialled modulo 65536 on
  Linux (glibc) and failed to resolve on macOS. 1.0.2 behaves so from
  `web_probe`, and from `web_fetch` where `requests` is not installed. An
  endpoint's readiness probe reports such a URL as not ready.
- A host and port that are not in ASCII and cannot be written as the ASCII
  name below: a name with an escape beside it (`https://bücher%65.example/`),
  with a no-break space or a character like `!` in it, written in escapes
  that are not UTF-8 (`https://b%FCcher.example/`), or a port in digits that
  are not ASCII. In 1.0.2 without `requests`, three of these five kinds
  were sent with the `Host` header in raw bytes and two failed further down
  (`UnicodeEncodeError`), after the resolver had been asked; with
  `requests` none failed that way and some were fetched. Write the host in
  ASCII, an international name in its `xn--` form. This kind is refused by
  `web_fetch`, `web_download` and `web_probe`; the endpoint probe and an
  HTTP MCP connector still send such a host as it is written.
- A host longer than a host's name can be, 253 characters. Nothing is asked
  or requested for it; 1.0.2 handed it to the resolver, which answers for
  none.

All of these hold with `OPENAI4S_ALLOW_PRIVATE_FETCH=1` too. It opts out of
the address check, and where `requests` is installed it hands the request
to `requests` again (above); it opts out of nothing else.

What else changes:

- A checked request dials the address that was checked. The address check
  looks a host name up once, and the client that then opened the URL looked
  it up again: a name that answered a public address, or nothing, to the
  first lookup and 169.254.169.254 to the second passed the check and was
  fetched from the metadata address. `web_fetch` returned that page's body
  in every release from 0.1.0 to 1.0.2; in 0.2.0 to 1.0.2 the endpoint probe
  answered ready for such a name, and an HTTP MCP connector sent its
  `initialize` POST, with the headers configured for it, to that address.
  `web_fetch`, `web_download`, `web_probe`, the endpoint probe and the
  connector now dial the addresses the check returned, and a name with no
  answer at check time is checked when it is dialled. HTTPS still verifies
  the certificate against the name. Through a proxy none of this applies:
  the proxy resolves the name, as before (above).
- `web_fetch`, `web_download` and `web_probe` request a URL whose host is
  an international name under the name's ASCII form, the one the rules
  read: `https://例子.example/` is requested
  as `https://xn--fsqu00a.example/`, and that is the URL a fetch hands
  back. A host typed in the percent-escapes of its UTF-8 bytes is requested
  under that name too, and so is a redirect whose `Location` names such a
  host. 1.0.2 reached such a host only where `requests` was installed;
  without it a name outside Latin-1 failed before anything was sent, and one
  within Latin-1 (`bücher.example`) was sent with its `Host` header in raw
  bytes. The name is spelled by IDNA 2003, as the standard library does:
  `straße.de` is requested as `strasse.de`, where 1.0.2 with `requests`
  requested `xn--strae-oqa.de`. Write the URL with that ASCII name to reach
  the 2008 host. `NO_PROXY` is read against the ASCII name. The endpoint
  probe, an HTTP MCP connector and `share import` send a host as it is
  written: write theirs in ASCII.
- A URL with a space or a character outside ASCII in its path or query is
  requested with those written as percent-escapes
  (`https://zh.wikipedia.org/wiki/蛋白质`); without `requests`, 1.0.2 failed
  on it before anything was sent. So is one with any of ``"<>\^`{|}``,
  which an old DOI (`...35:4<425::AID-JBM3>3.0.CO;2-G`) and many a query
  are written with: `requests` sent those escaped, and without it 1.0.2
  sent them as they are, which some servers answer with a 400. A URL
  rewritten this way is put together again from its parts, so a tab or a
  line break in it is dropped, as a browser reads it. A URL with a tab or a
  line break and nothing else to rewrite fails (`InvalidURL`), as it did
  without `requests`; `requests` sent the tab as `%09`.
- An IPv6 address is one host in every spelling to the egress allowlist and
  to a permission rule: `2606:4700:4700::1111`, the same address with its
  zeros written out, and an IPv4-mapped address (`[::ffff:1.1.1.1]`, read as
  `1.1.1.1`). In every release from 0.1.0 to 1.0.2 the egress allowlist read
  no IPv6 address at all: each was the text before its first colon, and one
  that begins with `::` was read as no host and passed the allowlist with no
  grant. With the allowlist on and 1.1.1.1 not on it, a `web_fetch` of
  `http://[::ffff:1.1.1.1]/` dialled `::ffff:1.1.1.1` in each of those
  releases, and on macOS a connection to `::ffff:127.0.0.1` reached a
  listener on 127.0.0.1, so such a connection goes out over IPv4 (nothing
  was sent to 1.1.1.1). From 0.3.0 on, under every egress mode, the egress
  check also holds requests to the domains a bound `host_only` Skill
  declares (through 1.0.1 every request the Host made for the frame the
  Skill was bound to, from 1.0.2 on only those its own helper code asks
  for), and a host read as no host passed that limit as well. Which requests
  it holds was read from the code; that a host read as no host passed it was
  tried by asking the check alone, with the domains set by hand rather than
  by a bound Skill. A permission rule was asked about the address as typed,
  brackets included.
- A permission rule for `web_fetch` or `web_download` is asked about the
  host the request goes to. It was asked about the URL as typed: what
  followed a lower-case `http://` or `https://` (and a `www.`), up to the
  first slash. So a deny of `plain.example` denied `https://plain.example/x`
  and let the same host through written with `:443`, in capitals, with a dot
  after it, with `?x` or `#x` and no slash, with an escaped letter, or after
  `HTTPS://`. For a URL after `HTTPS://` the text was `HTTPS:`: that was the
  target on the approval card, an "always allow" stored it, and the rule
  then answered for every URL written that way, whatever its host. Every
  release through 1.0.2 asks its rules about the same text (`web_download`
  since 0.2.0). Now the text is the host as the egress allowlist reads it:
  in lower case and in ASCII, without `www.`, and with the port where the
  URL names one that is not its scheme's own (`plain.example`,
  `plain.example:8443`, `[::1]:8080`). The card shows it and a wider scope
  stores it. A deny or an ask is matched against that host in whatever
  spelling the rule holds, short of percent-escapes in a rule written
  without a scheme (`pl%61in.example`) and of a host written as numbers
  that is not an address in dotted form (`16843009`), for every port where
  the rule names none and for its own where it names one; a rule typed with
  80 or 443 is also one for a URL that names no port, and one typed with
  `www.` is one for the host without it (`www.plain.example` denies
  `https://plain.example/`). So that no deny or ask answers for less than it
  did, it is asked about two more texts: the host with the `www.` the
  request names, and the text every release asked by. A deny of
  `*.plain.example` therefore answers for `https://www.plain.example/`,
  which 1.0.2 denied only written as `WWW.` or with no scheme, and a deny
  kept from an earlier card (`pl%61in.example`, `plain.example?x`, `HTTP:`),
  or one with a pattern in its port (`plain.example:4*` for a URL typed with
  `:443`), still answers for the URL it answered for. A deny or an ask
  stored with a blank before or after it (`' *'`) is read without the
  blank. The Permissions tab and the approval card trim a blank typed
  there; a rule sent to `POST /permissions` or `POST /frames/<id>/decision`,
  or brought in with an imported session, keeps it, and in 1.0.2 a decision
  sent without a rule stored the call's target as it was cut from the URL,
  blank included (`' plain.example'`). In 1.0.2 such a rule matched only
  where the text it was asked about had the same blank at the same end
  (`' *'` matched `https:// plain.example/x`); now it matches what its text
  does.
- An allow of `web_fetch` or `web_download` for an IPv6 address with a port
  answers for that address alone. The card of such a URL holds
  `[2001:db8::1]:8443`, and "always allow" stores it. A rule's text is a
  pattern, in which brackets hold a set of characters, so the allow also
  answered for a host named by one character of the address on that port
  (`http://d:8443/`, `http://b:8443/`), in every release through 1.0.2. Now
  an allow whose text begins with an address in brackets must match with
  the brackets read as text as well. It is never wider than the pattern
  typed: with a pattern after the address (`[::1]:*`) it answered for no
  address before and answers for none now. To allow an address on every
  port a URL names, write the opening bracket as text, `[[]::1]:*`; on its
  scheme's own port the text is the address without brackets, `::1`: an
  allow stored as `[2606:4700:4700::1111]` by an earlier card, for a URL
  with no port, answers for nothing now. A deny or an ask still reads
  brackets as a set and is read as the address as well, so a deny of
  `[::1]:*` now answers for `http://[::1]:8080/` and for `http://[::1]/`.
- A redirect to a host that a deny of `web_fetch` or `web_download` names is
  not followed. The tool's rule was asked about the first URL of a call and
  about no other, so a server the rule let through could answer with a
  `Location` on a host it denies, and the request went there. Now a deny is
  asked about every redirect too, by the same texts. An ask is for the call
  and is asked about the first URL alone. Fetches the daemon makes for
  another tool follow redirects as before. So does a page fetched by the
  Ollama web tools, where those are configured: that service follows a
  redirect on its own side, and the tool's deny is not asked about it.
- `openai4s share import` checks every redirect of the download itself, and
  follows three at most. Until now the download was handed to a client that
  follows redirects on its own, so only the link that was typed was checked:
  a share server could answer with a `Location` on plain `http://`, on
  `ftp://`, or on a loopback, private or metadata address, and the import
  went there (every release that has the command, through 1.0.2). The
  import also dials the address it checked, so a name that answers a public
  address to the check and another one to the client is not followed there,
  unless a proxy carries the request: the proxy then resolves the name
  itself (above). The loopback exemption of `OPENAI4S_SHARE_ALLOW_INSECURE=1`
  is for the link that was typed and for a redirect a loopback server sends;
  a redirect from a public server into this machine is refused. A redirect
  keeps the path it names; one whose `Location` names a host outside ASCII
  is not followed, and one whose `Location` is no URL ends the import.
- A response that ends before the length it declared is an error
  (`ResponseCutShort`), not a shorter page. The standard library hands back
  what arrived, so without `requests` 1.0.2 returned half a file as the
  whole of it, and `web_download` put it in place of the file that was
  there; with `requests` 1.0.2 failed on it, as every install does now. A
  body sent in chunks, or with no declared length, is read as before.
- A `user_agent` with a line break in it is refused before anything is
  sent, and so is any other request header. The standard library refuses a
  bare line break and lets one followed by a space or a tab through, which
  goes out as a second line.
- `science_import_dataset` reads a deny of `web_download` the way the tool
  does before it starts: a deny of the repository's host written
  `ZENODO.ORG`, `zenodo.org:443`, `www.zenodo.org` or `zenodo.org.` now
  refuses the import. 1.0.2 did not read such a deny as one for
  `zenodo.org` and went on to the import's own permission check: it asked,
  or, where an allow of `science_import_dataset` answered, went ahead
  without asking.

## Upgrading to 1.0.2 (schema 43 → 45)

Stop the daemon (`openai4s stop`, then check `openai4s status`) and copy the
whole data directory while nothing is running, including any
`openai4s.db-wal` or `openai4s.db-journal` file:

```bash
cp -a ~/.openai4s ~/.openai4s-before-1.0.2
```

Where the data directory is, and what to back up for a container, is the same
as in "Upgrading to 1.0.1" below. For an existing PyPI installation, activate
its environment and run
`python -m pip install --upgrade "openai4s[science]==1.0.2"`. For a source
checkout, `git fetch --tags && git checkout v1.0.2 && git submodule update --init third_party/OpenMHS`,
then `./setup.sh`.

The first command that opens the database migrates it from schema 43 to 45.
Migration 44 adds one nullable column and migration 45 creates one table,
which starts empty; each records itself in `schema_migrations`, and no row
that 1.0.1 stored is rewritten or removed:

| Version | Adds |
| --- | --- |
| 44 | `execution_log_inlined_script`: the `inlined_script` column of `execution_log`. A Cell whose code only runs a workspace script (`exec(open("x.py").read())`, `runpy.run_path`, `%run`, R `source("x.R")`) keeps that script as it was when it ran, up to 256 KB, so the Notebook and both `.ipynb` exports still show and re-run it after the file is edited or deleted. Cells recorded before the upgrade keep NULL |
| 45 | `message_admissions`: submission receipts for plain messages, so a browser whose `POST /frames/{fid}/message` answer was lost asks what happened instead of sending the turn again |

This upgrade path — data written by the 1.0.1 Linux x86_64 bundle, migrated
and read back by the 1.0.2 bundle, then the pre-migration copy restored and
read by 1.0.1 again — is the one the release ran before it was published; see
"How a release tests the upgrade" at the end of this page.

As in every upgrade, the migration first copies the database to a file named
for the schema it is leaving (`openai4s.db.v43.bak` for a 1.0.1 database) and
deletes that copy once it succeeds, so it is not a way back. Downgrade is
unsupported: 1.0.1 refuses a schema 45 database with `future_schema` before it
writes anything. To go back to 1.0.1, stop 1.0.2 and restore the copy you
made:

```bash
mv ~/.openai4s ~/.openai4s-1.0.2
cp -a ~/.openai4s-before-1.0.2 ~/.openai4s
```

Install 1.0.1 again before anything opens the restored copy: for PyPI,
`python -m pip install "openai4s[science]==1.0.1"`. Anything created under
1.0.2 is absent from that copy.

What an API client sees change:

- Each entry of `GET /frames/{fid}/execution-log` and each
  `notebook_cell_finished` event carry `inlined_script`, which is null for
  every other Cell.
- `POST /frames/{fid}/message` accepts an optional `client_request_id`
  (32 lowercase hex characters, `wait:false`, no `annotation_ids`), and its
  202 then carries `admission_state`. `GET /frames/{fid}/message-admissions/{client_request_id}`
  answers what became of it. A request without the field gets the 1.0.1
  response unchanged.
- The public failure `code` of a model call that the provider refused is now
  named by what was proven: `llm_authentication_failed` (HTTP 401),
  `llm_access_denied` (403), `llm_model_unavailable` (404 with the provider
  code `model_not_found`), `llm_request_target_not_found` (any other 404) and
  `llm_endpoint_unreachable` (connection refused or host not resolved before
  a request was sent). In 1.0.1 a 401 or 403 read `llm_auth_rejected` and a
  404 read `llm_model_not_found`; those two codes remain only for the same
  provider codes on another status. Failures stored by 1.0.1 keep their codes.
- `GET /onboarding` adds `completed_explicitly`; `complete` keeps its meaning.
- A package install is approved one request at a time. A standing allow rule
  for an install that 1.0.1 stored is ignored, and `POST /permissions` refuses
  a new one with 400 `install_rule_refused`.

## Upgrading to 1.0.1 (schema 36 → 43)

Stop the daemon (`openai4s stop`, then check `openai4s status`) and copy the
whole data directory while nothing is running, including any
`openai4s.db-wal` or `openai4s.db-journal` file:

```bash
cp -a ~/.openai4s ~/.openai4s-before-1.0.1
```

The data directory is `~/.openai4s` unless `OPENAI4S_DATA_DIR` names another
one. The container image keeps its data at `/data` (`OPENAI4S_DATA_DIR=/data`):
that is the `openai4s-data` named volume in `compose.yaml`, or the
`openai4s-data` PersistentVolumeClaim in `deploy/kubernetes.yaml`. Stop the
container, or scale the Deployment to zero, and back up the volume or the PVC
before you start the 1.0.1 image.

For an existing PyPI installation, activate its environment and run
`python -m pip install --upgrade "openai4s[science]==1.0.1"`. For a source
checkout, `git fetch --tags && git checkout v1.0.1 && git submodule update --init third_party/OpenMHS`,
then `./setup.sh`.

The first command that opens the database migrates it from schema 36 to 43.
`doctor` and `diagnostics` inspect the schema without upgrading it: `doctor`
reports the pending upgrade as a warning, and `diagnostics` records it in its
bundle. Migrations 37 through 43 belong to the agentic RL runtime (see
[rl/README.md](rl/README.md)). They create `rl_*` tables and indexes, which
start empty, and record themselves in `schema_migrations`; no table, index or
row that 1.0.0 stored is altered or removed. Each one adds:

| Version | Adds |
| --- | --- |
| 37 | `rl_runtime`: the trajectory tables (episodes, observations, decisions, segments, execution events, reward annotations, cost records) and the run receipts table |
| 38 | `rl_dataset_snapshots`: dataset snapshot metadata |
| 39 | `rl_segment_parent`: the `parent_segment_id` column of `rl_segments` and its index, only where they are missing; migration 37 already creates both, so on this upgrade it adds nothing |
| 40 | `rl_budget_ledger`: budget ledgers and their allocations |
| 41 | `rl_resource_admission`: resource admissions and their allocations |
| 42 | `rl_phase_bindings`: owner-fenced phase bindings |
| 43 | `rl_run_results`: run requests, frozen run results and step receipts |

The only `ALTER TABLE` among them is in migration 39, and it runs only when
`rl_segments` lacks `parent_segment_id`. Migration 37 creates `rl_segments`
with that column in the same upgrade, so the `ALTER TABLE` does not run. The
table definitions are in `openai4s/storage/rl.py` and
`openai4s/storage/rl_runs.py`.

Before it changes anything, the migration copies the database to a file named
for the schema it is leaving (`openai4s.db.v36.bak` for a 1.0.0 database). A
successful migration deletes that copy, so it is not a way back. If a step
fails, the database is rolled back to the schema it had (36 for a 1.0.0
database), the copy is kept, and the command stops with one `error:` line that
names it; `openai4s serve` and `openai4s run` then exit with status 2, and
re-running the upgrade is safe.
Until an upgrade succeeds, `doctor` fails its data check (exit 2) and names the
kept copy.

Downgrade is unsupported. A 1.0.0 daemon pointed at the upgraded database stops
before it writes and reports `future_schema` with both version numbers. That
stop does not restore the previous rows. Stop 1.0.1 first. The way back is the
directory copy you made before upgrading:

```bash
mv ~/.openai4s ~/.openai4s-1.0.1
cp -a ~/.openai4s-before-1.0.1 ~/.openai4s
```

Install 1.0.0 again before anything opens the restored copy: for PyPI,
`python -m pip install "openai4s[science]==1.0.0"`; for a source checkout, the
`v1.0.0` steps in the next section; for a container, the 1.0.0 image on the
restored volume. A 1.0.1 command that opens the copy migrates it to schema 43
again. Anything created under 1.0.1 is absent from that copy.

## Upgrading to 1.0.0 (schema 35 → 36)

Stop the daemon (`openai4s stop`, then check `openai4s status`) and copy the
whole data directory while nothing is running, including any
`openai4s.db-wal` or `openai4s.db-journal` file:

```bash
cp -a ~/.openai4s ~/.openai4s-before-1.0.0
```

For an existing PyPI installation, activate its environment and run
`python -m pip install --upgrade "openai4s[science]==1.0.0"`. For a source
checkout, `git fetch --tags && git checkout v1.0.0 && git submodule update --init third_party/OpenMHS`,
then `./setup.sh`.

The first command that opens the database migrates it from schema 35 to 36.
Schema 36 adds the `dataset_verification_receipts` table: a dataset's
verification is shown only with a Host-owned receipt bound to the exact
version, source and bytes. Historical artifact sources are kept unchanged and
no receipt is inferred for them, so their verification status reads as
unknown. `doctor` and `diagnostics` inspect the schema without upgrading it.
Downgrade is unsupported: 0.3.1 refuses schema 36, and the copy you made is the
way back.

The OpenMHS lab is opt-in. An installation that never runs `openai4s lab`
changes nothing else; `OPENAI4S_OPENMHS=off` turns OpenMHS discovery off. See
[openmhs.md](openmhs.md).

## Upgrading to 0.3.1 (schema 32 → 35)

Schema 33 rewrites judge audit rows that are already stored, and a successful
migration then deletes its own pre-upgrade copy. That copy is not a way back
to the previous release. Copy the data directory yourself before you upgrade.

### Stop the daemon and copy the data directory

Stop the daemon before you install or start 0.3.1. Run
`openai4s stop`, or quit the app, and check with `openai4s status` that no
daemon is still running. A process still running a build that has
`host.judge` but not this release's audit projection, such as a source
checkout made during 0.3.1 development that still reported 0.3.0, can store a `judge`
row with the original arguments after this upgrade has committed, and step 33
does not run again. The published 0.3.0 package has no `host.judge` and writes
no `judge` rows. The committed `user_version` is 35.

Then copy the whole data directory while nothing is running. It holds
artifacts, logs, and the access token, as well as the database. Include any
`openai4s.db-wal` or `openai4s.db-journal` file beside `openai4s.db`:

```bash
cp -a ~/.openai4s ~/.openai4s-before-0.3.1
```

The data directory is `~/.openai4s` unless `OPENAI4S_DATA_DIR` names another
one.

The container image keeps its data at `/data` (`OPENAI4S_DATA_DIR=/data`).
That is the `openai4s-data` named volume in `compose.yaml`, or the
`openai4s-data` PersistentVolumeClaim in `deploy/kubernetes.yaml`. Stop the
container, or scale the Deployment to zero, and back up the volume or the PVC
before you start the 0.3.1 image.

This release stops at schema 35. Later releases go further: 1.0.0 opens
schema **36** and 1.0.1 opens schema **43**. Migration 36 adds the
`dataset_verification_receipts` table (see the 1.0.0 section above); migrations
37 through 43 add the `rl_*` tables of the agentic RL runtime (see the 1.0.1
section above). All of them are additive after the 0.3.1 schema-35 boundary.

### Install 0.3.1 after the backup

For an existing PyPI installation, activate its virtual environment and install
the [0.3.1 package](https://pypi.org/project/openai4s/0.3.1/):

```bash
source ~/.venvs/openai4s/bin/activate   # use your existing environment's path
python -m pip install --upgrade "openai4s[science]==0.3.1"
openai4s --version
```

For a new environment or a move from an older macOS app, follow the
[startup guide](startup-guide.md). The core-only package is `openai4s==0.3.1`;
use `openai4s[science,chemistry]==0.3.1` if you also need RDKit.

Linux and Windows/WSL2 packages, `SHA256SUMS`, and the evidence archive are on
the [GitHub release](https://github.com/PKU-YuanGroup/OpenAI4S/releases/tag/v0.3.1).
Follow the [Linux instructions](../README.md#linux-app-no-toolchain-required)
or [Windows/WSL2 guide](windows-wsl.md#english) after stopping the old daemon.
The release ZIP is complete; no split-file restoration is needed.
macOS uses PyPI because 0.3.1 does not include a DMG.

Containers use the public
[`ghcr.io/pku-yuangroup/openai4s:0.3.1`](https://github.com/orgs/PKU-YuanGroup/packages/container/package/openai4s)
image (`linux/amd64`). Recreate the stopped container with the same backed-up
data volume; the [Docker guide](docker.md) covers the settings. Keep the tag
pinned to `0.3.1` instead of `latest` when you need a fixed version.

After installation, `openai4s --version` should report `0.3.1`. Start the new
daemon only after completing the backup; the first database open performs
the migration below.

### What schemas 33 through 35 change

The first command of 0.3.1 that opens the database migrates
`<data_dir>/openai4s.db` from schema 32 to schema **35**. Starting the daemon
or running `openai4s run` both do this. `openai4s doctor` and
`openai4s diagnostics` still only read the schema version. The upgrade
commits the new schema in one transaction. A failure rolls the database back
to the schema it had.

The copy beside the database is named for the schema being left. A database
at schema 32 is copied to `openai4s.db.v32.bak`. A successful migration
deletes `openai4s.db.v32.bak`. A database still below schema 32 uses the name
in the 0.2.x section (`openai4s.db.v27.bak` when it is leaving schema 27) and
is migrated through to the new schema in that same open. On failure the
database stays at the schema it had, the copy is kept, and the command stops
with one `error:` line that names the copy. `openai4s serve` and
`openai4s run` then exit status 2. Re-running the upgrade is safe.

The copy holds the original judge text. After a successful upgrade it is
gone. Keep the directory copy from the previous section if you may need the
old data.

| Version | Change |
| --- | --- |
| 33 | `redact_judge_host_call_args`: rewrite stored `judge` rows in `host_call_log` |
| 34 | `background_exec_receipts`: add the table; existing rows stay as they are |
| 35 | `project_source_folder`: add nullable `projects.folder_path`; existing projects have no folder attached |

During the rewrite the connection sets `PRAGMA secure_delete = ON`, then
restores the previous mode by name (`OFF`, `ON`, or `FAST`) before the
transaction commits. With `secure_delete` on, SQLite overwrites the bytes
that the `UPDATE` replaces with zeros.

A preview that is already byte for byte what a new write stores is left
unchanged, including `<invalid template>`, `<unknown template>`, and a params
marker. A preview that names a template id counts as one only while the
judgment registry still resolves that id; otherwise it is treated as raw,
becomes `<unknown template>`, and loses its params marker. A
raw preview that begins with a template id the judgment registry can resolve
keeps that id, replaces the state with `<redacted judge state>`, and drops
params. A raw preview that begins with an id matching
`^[A-Za-z0-9_.:-]{1,100}$` which the registry does not resolve becomes
`<unknown template>`. Every other raw preview becomes the state-only marker
`[{"state": "<redacted judge state>"}]`.

Bytes from a row deleted before the upgrade can remain in free pages. This
migration does not read those pages. Stop the daemon and run `VACUUM` when
those leftover bytes have to be gone:

```bash
sqlite3 ~/.openai4s/openai4s.db 'VACUUM'
```

The container image has no `sqlite3` command. With the service stopped, run
`VACUUM` on `/data/openai4s.db` through Python's `sqlite3` module from a
one-off container that mounts the same volume.

### Downgrade

Downgrade to the previous release is not supported.

A 0.3.0 daemon pointed at the upgraded database stops before it writes and
reports `future_schema` with both version numbers. That stop does not restore
the previous rows. 0.2.0 does not check the schema version, so pointed at
this database it opens it and writes. Stop 0.3.1 first. The way
back to the previous data is the directory copy you made before upgrading:

```bash
mv ~/.openai4s ~/.openai4s-0.3.1
cp -a ~/.openai4s-before-0.3.1 ~/.openai4s
```

Anything created under 0.3.1 is absent from that copy. A
`.v32.bak` kept after a failed migration is the pre-migration file for that
failed attempt. It is the wrong file to keep as your rollback copy: a
successful migration deletes it, and until then it holds the unredacted judge
text.

### Local project source folders

A standalone loopback daemon can now attach a local source folder to a project.
Existing projects remain unbound until you choose a folder. The grant is read-only:
browse and read its subfolders, then import selected files into the separate
session workspace for Python/R analysis. Source folders are not moved or deleted
when you delete a project. Team mode and remote deployments cannot attach host
folders. See [the workbench guide](webapp.md).

### Egress allowlist

`OPENAI4S_EGRESS=allowlist` still keeps host-side `web_fetch`, `web_search`,
and the authorized `host.bash` preflight on the domain allowlist. A new
Python or R Cell is admitted only when that Cell's kernel has measured a raw
network block: `enforced` is true, `self_test_passed` is true, and
`network_policy` is `blocked`. Otherwise the Cell ends with
`egress_boundary_unavailable`.

`OPENAI4S_KERNEL_SANDBOX=auto` admits the Cell when the self-test passes and
still reports `network_policy=blocked`. `enforce` refuses to start the kernel
instead of degrading. A remote kernel reports `network_policy` `unproven` and
is refused for as long as allowlist stays on. The default
`OPENAI4S_EGRESS=off` does not add this gate. A Cell that is already running
is left alone; the mode is read again at the next Cell.

In an unprivileged container, bubblewrap cannot create its namespaces, so
`auto` degrades and allowlist refuses every new Python and R Cell. Admitting
Cells there means `OPENAI4S_EGRESS=off`, or a container privileged enough for
`enforce` to establish the boundary. See [docker.md](docker.md).

A Web Agent Cell carries `egress_boundary` on its result. The Notebook REPL
route returns only an `error` that starts with
`egress_boundary_unavailable:`. Inside the daemon, a Python bootstrap that
fails before the worker is published raises an error that starts with
`kernel bootstrap failed: egress_boundary_unavailable:`, and a new R worker's
refusal reaches the Cell service as
`R kernel unavailable: R kernel bootstrap failed: egress_boundary_unavailable:`.
While allowlist is on, both end the Cell as `egress_boundary_refused`.

These limits match [security.md](security.md) and stay for a later version:

- Lifecycle entry points do not project `egress_boundary_refused`.
  `start_kernel` and `set_env` answer a boundary refusal with a generic
  HTTP 500. `restart_kernel` on a live worker reports success, and the next
  Cell is refused. A pending environment change applied at the start of an
  Agent turn fails that turn.
- Recovery replay, the Jupyter bridge, and benchmark steps let
  `EgressBoundaryUnavailable` propagate as an ordinary error.
- A cluster allocation is released the first time a Cell is refused for this
  boundary.
- A delegated sub-agent inside the Web daemon may write the refusal line to
  stderr.
- The gate runs once per Cell. Code the interpreter runs while the worker
  process starts, including `.pth` files and `sitecustomize`, is outside the
  Cell admission check.

### Access token in logs and launchers

Startup logs and container logs omit the access token. The listening line,
the already-running notice, and daemon logs print the plain origin. Under
that line, single-user mode tells you to run `openai4s url`, and team mode
prints `/login`.

In single-user mode, `openai4s url` prints the sign-in URL. That URL carries
`?token=`. Team mode prints `/login`. Inside a container, run
`docker exec <container> openai4s url`. A script that used to read the token
out of the log has to call `openai4s url` instead.

`openai4s serve` still opens a local browser unless `OPENAI4S_NO_OPEN` is
set or `--no-open` is passed. Single-user mode opens the token URL. Team mode
opens `/login`.

When the desktop app is opened again while something already listens on its
port, it opens the sign-in URL from `openai4s url` (the token URL in
single-user mode, `/login` in team mode) only when `openai4s status` verifies
this data directory's daemon (pidfile, process start token, and `/health`).
Otherwise it opens the bare origin.

### Judge audit rows

New `host_call_log` rows with `method="judge"` are projected by
`HostCallRepository.log` before they are stored. A template id is kept only
when the judgment registry resolves it. A string that matches
`^[A-Za-z0-9_.:-]{1,100}$` and is not registered is stored as
`<unknown template>`. Any other template value, including a missing one, is
stored as `<invalid template>`. State is always `<redacted judge state>`. When the
call carried params, those are `<redacted judge params>`. Arguments that are
not a one-element list of an object store only the state marker.

`result_preview` is unchanged. A soft-fail error result is stored with no
`result_digest`: the error text can repeat the caller's template id or
params, and a short id can be recovered by trying SHA-256 candidates. Other
results still store a digest.

The original text can remain outside that row. The places listed in
[security.md](security.md) are the rollback journal or a WAL file, free
pages, a backup you took yourself, `openai4s_tape.json` written while
`OPENAI4S_RECORD_TAPE` is set, a session package exported before the upgrade,
and `openai4s.db.v32.bak` until a successful migration deletes it. This build
leaves `journal_mode` on the rollback journal. Stop the daemon and run
`VACUUM`, as in the schema section, when free-page bytes have to be gone.

### Background-cell receipts

A Web session's background cell writes a row to `background_exec_receipts`
before the worker starts. The row keeps the code's SHA-256 and character
count. The submitted source is not stored. A failed cell's stored traceback,
and the output it printed, can still quote lines of that source.

Stdout kept for one job is a head of at most 256 KiB. While the job prints,
that head is written at least once a second.

A cleanup pass runs the first time a session runtime in a daemon process
uses background execution (`exec_background`, `exec_peek`, `exec_list`, or
`exec_interrupt`), and again after a terminal receipt is written, at most once
every ten minutes in that process. Each pass first stores `outcome_unknown` on
rows that another daemon process left unfinished, with `ended_at` set to the
time of that pass; from then on they are terminal rows like any other. It
then clears the output of each owner's oldest terminal rows until that
owner's stored output is within 128 MiB, and deletes terminal rows that ended
more than seven days ago. The output quota is per owner: in team mode one
member's background jobs never clear another member's stored output. A pass never deletes an unfinished row. Between passes the table can
run over either limit.

A row that had not finished reads as `outcome_unknown` when another daemon
recorded it, which is the case after a restart, and also when this process
no longer holds the job. The daemon does not replay it and does not reattach
a worker that is still running.

A CLI job and a sub-agent job are not stored. Their result has
`persistent: false`. Web `exec_*` results include `persistent`. A result
read from the receipt also has `source: "receipt"`, `output_truncated`,
`code_sha256`, and `created_at`. When the receipt write failed, `exec_peek`
includes `receipt_degraded: true`. That key is present only in that case.

When `exec_interrupt` finds only the receipt, `interrupt_undelivered` and
`reason` are set to the same sentence: `the daemon has restarted; delivery
cannot be confirmed` when another daemon process recorded the job;
`another session runtime in this process holds this job; this session cannot
deliver the stop` when the job is still running elsewhere in this process;
otherwise `this process no longer has a handle for this job; delivery cannot
be confirmed`. When a live worker did not receive
the stop, `interrupt_undelivered` is that delivery's reason, or
`the stop request did not reach the worker`.

The table is on `QUERY_DENYLIST`. Deleting the session removes the rows. The
data directory is mode `0700` and the database file is mode `0600`.

### REST clients

`GET /frames/{fid}/delegations` changes shape. The child objects omit the
`result` and `output` keys. The keys are absent, not `null`: a client that
reads `child["result"]` or compares it with `=== null` has to test whether the
key exists. `artifact_refs` omit `durable_path`, and they omit an
absolute `path` or `filename`. When the stored result has evidence, the child
carries `artifact_evidence`, including `checked_at`. The key is absent when
the result has none.

`POST /frames/{fid}/delegations/{child}/stop` and
`POST /frames/{fid}/delegations/{child}/continue` return that same
projection. Continue returns the stored child, not this run's result
envelope.

Delegate step cards keep their keys, on the `step_update` WebSocket event
and on `GET /frames/{fid}/steps`. Their `raw` string now drops host paths
before it is truncated: absolute paths inside `environment` (the
interpreter, `env_root`), every `durable_path`, and an absolute `path` or
`filename`. The child's output text, completion bullets, and conclusion stay
as the child wrote them, so text that names a host path still carries it.
Steps stored before the upgrade are not rewritten.

`docs/response-schemas.json` was captured again from real responses.

### Workbench

The control that branches from a user message is shown only when the session
capability `fork_from_message` is true. The workbench sets
`documentElement.dataset.forkFromMessage` to `on` or `off`, and the `.msg-fork`
rule shows the button from that flag. The request is
`POST /frames/{fid}/branches/fork` with exactly `{from_message_id}`. A message
with no checkpoint returns 409. The button stays unavailable and shows the
server's sentence; an empty message shows "Could not branch from this
question." The new branch has its own workspace and stays inactive until you
activate it.

`@` completion asks the project artifact index for one filename page (20
rows) and merges this session's files. Hidden artifacts, those with
`priority` below 0, stay out of the list. The popup shows at most 8. While
that search is in flight, Enter, Tab, and the send button wait for the page,
then complete the token that was in the composer when the key was pressed. A
request that runs past 8 seconds shows "Project file search failed. Showing
only this session's files." This session's files stay in the list.

The delegation evidence panel is a record-consistency check made when the
sub-agent finishes. It compares the version record, the checksum, the
snapshot file's presence and size, and the producing Cell. The host records
the producing Cell as the Cell it is executing when it reads the call,
provided the worker's own claim is absent or names that same Cell; a claim
that disagrees is recorded as `unattributed` and never verifies. It does not
authorize the child, and a later read shows the stored record (`checked_at`)
instead of running the check again while the panel is open. At most 12 items
are kept. When there are more, the panel says it is showing the first 12.

### Auto Mode

This release ships the specification only. The last section of
[auto-mode.md](auto-mode.md), "Workbench status surface (specification — not
shipped)", says: this section specifies how the default workbench will show
Auto Mode. It is not implemented. This version adds no control, no menu row,
and no call to `/auto-mode` or `/auto-audits`.

### Known limits left for a later version

- The Windows launcher warns that the URL carries no sign-in token when
  `openai4s url` has an empty query, which is what team mode's `/login`
  address looks like.
- The egress gate applies per Cell. `.pth` files and `sitecustomize` that run
  while the worker starts sit outside it, and `start_kernel`, `set_env`, and
  `restart_kernel` do not project `egress_boundary_refused`.
- Under `OPENAI4S_KERNEL_SANDBOX=enforce`, R has no automated test that can
  tell a raw-network block apart from the message an unsandboxed Rscript
  prints for a refused connection.

## Upgrading from 0.2.x to 0.3.0

Read this before the first 0.3.0 start. Two changes cannot be undone by
reinstalling the old version. 0.3.0 upgrades the database in place. It also
removes the switch that let a local daemon run without an access token.

### 1. Back up the database first

The first 0.3.0 command that opens the database migrates
`<data_dir>/openai4s.db` from schema **27** to schema **32**. Starting the
daemon or running `openai4s run` both do this. `openai4s doctor` does not: it
reads the schema version without opening the database for writing, reports
the pending upgrade as a warning (so it does not exit 0) and leaves the
database unchanged. `openai4s diagnostics` does not either: its bundle records
the pending upgrade in `report.json` and leaves the database unchanged.
The data directory is `~/.openai4s` unless `OPENAI4S_DATA_DIR` names another
one. A `pip` install, the Linux tarball and the macOS app all use that
default.

The migration copies the database to `openai4s.db.v27.bak` before it changes
anything. It keeps that copy if the migration fails, and **deletes it once the
migration succeeds**. After a normal upgrade, no copy of the 0.2.x database is
left.

If the migration fails, the database is rolled back and stays at schema 27, the
copy is kept, and the command stops with one `error:` line that names where the
copy is. `openai4s serve` (with or without `--detached`) and `openai4s run`
then exit with status 2. Until an upgrade succeeds, `openai4s doctor` fails its
data check (exit 2) and names the kept copy.

If you might want to go back to 0.2.x, make your own copy first:

1. Stop OpenAI4S: run `openai4s stop` or quit the app. Check with
   `openai4s status` that no daemon is still running.
2. Copy the whole data directory. It also holds your artifacts, logs and the
   access token, not only the database:

   ```bash
   cp -a ~/.openai4s ~/.openai4s-0.2-backup
   ```

   If the directory is too large to copy, copy at least `openai4s.db` together
   with any `openai4s.db-wal` or `openai4s.db-journal` file next to it. Copy
   them while nothing is running.
3. Install 0.3.0 and start it.

The container image keeps its data directory at `/data`
(`OPENAI4S_DATA_DIR=/data`). That is the `openai4s-data` named volume in
`compose.yaml` or the `openai4s-data` PersistentVolumeClaim in
`deploy/kubernetes.yaml`. The 0.3.0 image migrates that database the same way.
For Docker or Kubernetes, stop the container (or scale the Deployment to zero)
and back up the volume or the PVC before you start the 0.3.0 image.

Migrations 28 to 32 add tables, columns and indexes and remove nothing:

| Version | Adds |
| --- | --- |
| 28 | the generation id on execution records and a task status on delegated children |
| 29 | Auto Mode budget admission |
| 30 | delegation requests and attempts |
| 31 | model capability receipts |
| 32 | an index for browsing artifacts |

### 2. Going back to 0.2.x is not supported

0.2.0 does not check the schema version of the database it opens: it skips
migration whenever the stored version is at or above the one it knows. Pointed
at a data directory that 0.3.0 has already upgraded, it starts without a warning
and writes to that database, but it does not maintain anything migrations 28 to
32 added. Those migrations only add tables, columns and indexes. That does not
make the combination supported: nothing checks that the two versions agree
about the rows they both write.

To go back, stop 0.3.0 and restore the copy you made before upgrading:

```bash
mv ~/.openai4s ~/.openai4s-0.3
cp -a ~/.openai4s-0.2-backup ~/.openai4s
```

Anything you created under 0.3.0 is not in that copy.

From 0.3.0 on, the refusal exists. A 0.3.x release that opens a database from a
newer schema stops before it writes anything and reports `future_schema` with
both version numbers.

### 3. The access token is always required

0.2.x let a loopback daemon run without a credential when
`OPENAI4S_REQUIRE_TOKEN=0` was set, and printed a warning that the switch would
be removed in the next minor release. 0.3.0 removes it. The variable is ignored,
and every daemon requires its access token, including one bound to
`127.0.0.1`.

* Open the workbench through the URL that `openai4s serve` opens and prints, or
  print it again with `openai4s url`. The bare `http://127.0.0.1:8760/` answers
  with the "access token required" page.
* `openai4s status` no longer prints the token-bearing URL. Use `openai4s url`.
* The token is stored in `<data_dir>/access-token` and survives restarts. Scripts
  send it as `Authorization: Bearer <token>` or `X-OpenAI4S-Token: <token>`.
  A `token` query parameter on a request that changes state is refused.

### 4. Other changes you may notice

* **The workbench is new.** The Preact/TypeScript workbench is the default UI.
  `OPENAI4S_WEBUI=legacy` still serves the old `app.js` UI, which receives no new
  features. Artifact links that 0.2.x wrote into chat messages
  (`/api/artifacts/<id>`) open only in the default workbench, which rewrites
  them to `/api/v1`. The legacy UI uses them as written, and the server answers
  them with 404.
* **Artifacts made by 0.2.x.** Their environment provenance now shows a Python
  kernel whose package list is unknown. 0.2.x recorded a Python kernel by its
  mode, `repl`, and did not read its packages. 0.3.0 corrects that label when it
  reads the record; it does not re-measure the environment or invent a package
  list.
* **`openai4s run` exit status.** The command exits `0` only when the run
  submitted a result. A run that stops for any other reason, such as the turn
  limit, no progress or cancellation, exits `3`. The `--json` output still
  carries `stop_reason`. A script that treated any finished run as success
  should check the exit status. A refusal before the run starts also exits
  `2`: an empty task, an invalid `--allow-test-command`, an explicit code mode
  whose test command nothing can authorize, or a database it will not open,
  one newer than this build (`future_schema`) or one whose upgrade failed
  (`migration_failed`, see section 1). With `--json` the error and its code
  are printed on stdout.
* **`openai4s stop` waits longer.** 0.2.x waited about 5s for the daemon to
  exit before it reported failure or, with `--force`, sent SIGKILL. 0.3.0 waits
  up to `--timeout`, 30s by default, first. A daemon still running after the
  first 5s gets a `shutting down…` line on stderr while the wait goes on; one
  that exits sooner prints only `daemon stopped`. A script that relied on the
  short wait can pass `--timeout 5` (with `--force` for the old SIGKILL).
* **Container image.** The image runs Python 3.14; the 0.2.0 image ran 3.12. If
  you extended the image or installed packages into a running container,
  rebuild or reinstall them for 3.14.
* **The macOS disk image is a preview.** v0.3.0 carries an ad-hoc-signed,
  un-notarized `.dmg` for Apple Silicon; on an Intel Mac, install from PyPI (see
  the [startup guide](startup-guide.md)). Replacing the v0.2.0 app with it
  upgrades the data directory on first launch, so back up first. The v0.2.0 app
  still opens a 0.2.x data directory, but section 2 applies to it: do not point
  it at a data directory that 0.3.0 has upgraded.
* **Skills installer.** The npm package `@pku-yuangroup/openai4s-skills@0.2.0`
  stays installable and contains 603 Skills. The repository and the 0.3.0 wheel
  carry 604.

## How a release tests the upgrade

Before a release after 1.0.1 is published, the release workflow opens data
written by the previous stable release with the new one. This runs in the
workflow's Linux x86_64 job, `linux-runtime-smoke`:

1. The previous stable Linux x86_64 bundle is pinned by file name, version and
   SHA-256 in `.github/workflows/release.yml`. The job downloads it into the
   runner's temporary directory, not into the directory that holds the
   release's own files. The smoke copies it into its own directory and checks
   the SHA-256 against the pin before it unpacks anything. The previous bundle
   and the new one are unpacked into separate directories.
2. The previous bundle starts on an empty data directory, with the same
   isolated `HOME`, environment and loopback port as the fresh-install check.
   It creates a project and a session, runs three Cells and writes two versions
   of one CSV file. It then stops through `openai4s stop`, and the check waits
   until none of its processes is left.
3. The whole data directory is copied. Nothing opens the copy.
4. The new bundle starts on the same data directory path and migrates it.
   `preflight_schema` reads the schema before and after. The project and
   session ids, the Cell records and both CSV versions must come back
   unchanged, byte for byte. The new bundle is restarted and must report the
   same execution history and the same bytes.
5. After the new bundle stops, the copy replaces the migrated directory at the
   same path, and the previous bundle must read the same project, session,
   Cells and both CSV versions from it.

The result is stored as `upgrade_readback` in the Linux bundle's build receipt:
both bundles' names, versions and SHA-256s, both schemas, every check, and the
project, session, Cell, Artifact and CSV version ids with each version's raw
SHA-256. A Linux bundle whose receipt lacks it is not released. Neither is one
whose previous bundle could not be downloaded, did not match the pinned
SHA-256, or failed a check, and each of these stops the release with its own
error.

The tested data is what the pinned previous release (1.0.1, schema 43) wrote,
opened by the release being published. The tested channel is the Linux x86_64
bundle. This check does not cover the PyPI wheel, the container image, the
Windows/WSL2 package or the macOS app, data written by a release older than the
pinned one, or a data directory moved to another path. An upgrade across
several releases runs every migration in between; `tests/test_schema_migrations.py`
tests those steps on their own.

To roll back a Linux bundle install the way the check does, stop the new
release, then put the copy you made before upgrading back at the same path:

```bash
openai4s stop                                       # then check `openai4s status`
mv ~/.openai4s ~/.openai4s-after-upgrade
cp -a ~/.openai4s-before-<new-version> ~/.openai4s
```

Use the path the data directory had (`~/.openai4s` unless `OPENAI4S_DATA_DIR`
names another one): the check restores to the original path only. Then start
the previous release with its own launcher, `bin/openai4s` in the directory you
unpacked it into, or run its `install.sh` again so that `openai4s` on your
`PATH` points back to it. Anything created after the upgrade is not in the
copy, and a newer release that opens the copy migrates it again.
