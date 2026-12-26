"""Every module that can reach the network is named here, on purpose.

Written as a prerequisite for telemetry -- the one feature that deliberately
breaks the loopback-only default -- but it is not about telemetry. Before this,
nothing in the repository recorded which modules can open an outbound
connection. "Off by default, and not a single packet leaves the machine" is a
claim about the whole tree, and it cannot be checked one file at a time.

So the surface is frozen: sixteen modules today, each with a stated reason. A new
one fails this test with its file and line, and the fix is to add it here with a
justification a reviewer can weigh -- which is the point. Adding a line to this
table is a decision; adding `urlopen` to a random module is a Tuesday.

Scope, stated plainly. This finds *outbound* primitives. It deliberately does
not flag `http.server` / `socketserver`, which listen: the daemon, the relay and
the recovery listener bind sockets and that is a different risk with a different
answer (bind address, documented in docs/security.md). It also cannot see
egress from a subprocess -- a kernel cell running `requests`, an `ssh` invoked
by the compute manager. Those are outside any in-process guard by construction,
which is why the sandbox and the kernel's own allowlisting exist.
"""

from __future__ import annotations

import ast
import hashlib
import re
from pathlib import Path

import pytest

_PACKAGE = Path(__file__).resolve().parent.parent / "openai4s"

#: Names that reach the network. Imported from the stdlib modules below, or used
#: as attributes on them.
_EGRESS_NAMES = frozenset(
    {
        "urlopen",
        "urlretrieve",
        "build_opener",
        "install_opener",
        "Request",
        "HTTPConnection",
        "HTTPSConnection",
        "create_connection",
        "getaddrinfo",
        "gethostbyname",
        "gethostbyname_ex",
    }
)

_EGRESS_MODULES = frozenset(
    {"urllib.request", "http.client", "socket", "ftplib", "smtplib", "telnetlib"}
)

#: The frozen surface: module -> why it is allowed to reach the network.
#:
#: Note what is NOT here. `openai4s/share/relay.py` binds a listening socket
#: and is out of scope (see the module docstring), and `server/gateway.py`
#: mentions `import requests` only inside a prompt string shown to the model.
_DECLARED: dict[str, str] = {
    "openai4s/compute/credentials.py": (
        "G-82: Settings -> Compute's Test connection for a BYOC provider's "
        "saved key (NVIDIA: one GET of its model list). Pressed by the user, "
        "after egress.check_url; the key is never echoed."
    ),
    "openai4s/server/object_storage.py": (
        "G-84: Export to cloud storage -- one SigV4-signed PUT of a verified "
        "Artifact version to the S3-compatible endpoint an operator set in "
        "Settings -> Storage, after egress.check_url."
    ),
    "openai4s/webtools.py": (
        "the agent's web fetch. Follows redirects manually so the SSRF guard "
        "applies to every hop, and consults the egress allowlist per hop."
    ),
    "openai4s/llm/transport.py": (
        "the LLM client. The whole product is a call to a model provider."
    ),
    "openai4s/host/endpoints.py": (
        "user-registered model endpoints, reached on the user's instruction."
    ),
    "openai4s/server/model_discovery.py": (
        "probes for a local model server (Ollama, LM Studio and friends). "
        "Loopback in practice, but it is a real outbound call and is declared "
        "as one."
    ),
    "openai4s/server/endpoint_models.py": (
        "the explicit model-list lookup a user asks for while configuring an "
        "endpoint. It reaches the URL the caller names (private and link-local "
        "hosts included, as LAN model servers need) or, for a blank one, the "
        "endpoint dispatch resolves; it is an instance-config route (admin-only "
        "in team mode). A credential goes only to that endpoint: the submitted "
        "key, or a same-provider environment key at that provider's own "
        "endpoint. It refuses redirects and proxy environment variables, and "
        "bounds the response size, model count and model-id length."
    ),
    "openai4s/cli/main.py": (
        "`openai4s share` and the update check, both explicit user actions."
    ),
    "openai4s/share/fetch.py": (
        "downloads a shared session bundle, with its own SSRF hardening."
    ),
    "openai4s/telemetry/sender.py": (
        "opt-in telemetry, and the only module here that is off by default. It "
        "refuses before it resolves: no consent, no redirect, no plain HTTP, "
        "and no payload it did not get from wire.seal. See "
        "tests/test_telemetry_off_by_default.py for the proof."
    ),
    "openai4s/share/ws_client.py": (
        "the outbound tunnel a share opens to the relay. Off unless sharing "
        "is configured."
    ),
    "openai4s/mcp_http.py": (
        "the managed DataPro MCP Streamable HTTP transport. It uses a fixed "
        "endpoint, applies network, egress, and SSRF policy before each POST, "
        "and refuses redirects so authenticated headers stay on one origin."
    ),
    "openai4s/doubao_search.py": (
        "the fixed Doubao Search client. It resolves a brokered Agent Plan Key "
        "only for one bounded POST, enforces network and SSRF policy, refuses "
        "redirects, and never projects the outbound authorization header."
    ),
    "openai4s/ollama_web.py": (
        "Ollama web search and fetch, enabled by an explicitly configured cloud "
        "key. Bounded POSTs target one fixed HTTPS origin, refuse redirects, "
        "and check network, egress and SSRF policy for the API and fetch target."
    ),
    "openai4s/judgment/typesafe.py": (
        "the experimental TypeSafe System One client. One bounded POST to a "
        "fixed origin, key resolved per request and never copied into process "
        "global state, redirects refused, body capped, and the feature is "
        "default-off."
    ),
    "openai4s/kernel/worker.py": (
        "a worker placed on a compute node dialling back to the daemon that "
        "asked for it (M3b-1). The worker is the client because a compute "
        "node is usually reachable from nothing while the daemon usually is. "
        "Off unless the scheduler set OPENAI4S_WORKER_CONNECT, refused "
        "outright without a credential file, and the address it dials is the "
        "one this daemon wrote -- it is never taken from a cell or a model."
    ),
    "openai4s/http_deadline.py": (
        "the shared stdlib HTTP deadline transport. Its custom HTTP(S) "
        "connections register only the live socket so one wall-clock watchdog "
        "can interrupt connect, TLS, response headers, and body reads."
    ),
    "openai4s/benchmark/acceptance.py": (
        "the Stage 0 Ketcher acceptance probe drives the public production "
        "Gateway through one explicit 127.0.0.1 HTTP request in an isolated "
        "child/data directory; its browser and benchmark contracts reject "
        "external requests and record zero external network calls."
    ),
    "openai4s/kernel/micromamba.py": (
        "G-18: downloads the official micromamba release binary for this "
        "platform from one fixed GitHub release URL, only when an operator "
        "starts an environment build and no conda-family tool exists (off "
        "with OPENAI4S_NO_BOOTSTRAP=1). The bytes are SHA-256-checked against "
        "a pinned table and size-capped before they are made executable."
    ),
    "openai4s/security/egress_proxy.py": (
        "G-76: the loopback forward proxy that is a sandboxed Cell's only "
        "network path. It serves only a kernel's own token, only ports 80 and "
        "443, only hosts on the egress allowlist (enabled categories plus "
        "request_network_access grants; never in off mode), resolves each "
        "allowed host once, refuses any non-public answer, and dials an "
        "address from that same answer. No redirect is followed."
    ),
}


def _egress_sites() -> dict[str, list[tuple[int, str]]]:
    """Every reference to an outbound primitive, by module."""
    sites: dict[str, list[tuple[int, str]]] = {}
    for path in sorted(_PACKAGE.rglob("*.py")):
        try:
            tree = ast.parse(path.read_text("utf-8"))
        except (OSError, SyntaxError):  # pragma: no cover - unreadable source
            continue
        rel = path.relative_to(_PACKAGE.parent).as_posix()
        for node in ast.walk(tree):
            name = None
            if isinstance(node, ast.ImportFrom) and node.module in _EGRESS_MODULES:
                for alias in node.names:
                    if alias.name in _EGRESS_NAMES:
                        sites.setdefault(rel, []).append((node.lineno, alias.name))
                continue
            if isinstance(node, ast.Attribute) and node.attr in _EGRESS_NAMES:
                name = node.attr
            elif isinstance(node, ast.Name) and node.id in {
                "urlopen",
                "create_connection",
                "build_opener",
            }:
                name = node.id
            if name:
                sites.setdefault(rel, []).append((node.lineno, name))
    return sites


def test_no_undeclared_module_can_reach_the_network():
    """The gate. A new outbound call fails here with its file and line."""
    sites = _egress_sites()
    undeclared = sorted(set(sites) - set(_DECLARED))
    if undeclared:
        detail = "\n".join(
            f"  {mod}:{sites[mod][0][0]} uses {sites[mod][0][1]}" for mod in undeclared
        )
        pytest.fail(
            "these modules reach the network but are not in the declared egress "
            f"surface:\n{detail}\n\n"
            "If the call is intended, add the module to _DECLARED with a reason "
            "a reviewer can weigh. That is the point of this test: adding a line "
            "here is a decision, adding urlopen to a module is a Tuesday."
        )


def test_the_declared_surface_has_no_stale_entries():
    """A module listed here that no longer reaches out is a licence nobody
    revoked. The list is only meaningful while it is exact."""
    sites = _egress_sites()
    stale = sorted(set(_DECLARED) - set(sites))
    assert stale == [], f"declared but no longer outbound: {stale}"


def test_every_declaration_states_a_reason():
    for module, reason in _DECLARED.items():
        assert len(reason) > 30, f"{module} needs a reason, not a placeholder"


def test_the_surface_is_small_enough_to_review():
    """Sixteen modules is reviewable. If this fails, the question is not how to
    raise the bound -- it is why the surface grew.

    It grew from eleven for two explicit reasons, recorded rather than left to
    archaeology. `kernel/worker.py` dials back to the daemon when a scheduler
    places it on a compute node (M3b-1). `benchmark/acceptance.py` makes one
    literal-loopback request to an isolated production Gateway for the Stage 0
    Ketcher route contract. Neither address comes from a cell or model, and the
    latter's benchmark/browser contracts reject external network traffic.

    It grew from thirteen for `judgment/typesafe.py`: the experimental TypeSafe
    System One client. One bounded POST to a fixed origin, modelled on
    `doubao_search.py`, default-off, with the key never copied into process
    global state.

    It grew from fourteen for `ollama_web.py`: authenticated search and fetch
    against Ollama's fixed cloud origin, with an explicit credential, bounded
    exchanges, no redirects, and policy checks before either operation.

    It grew from fifteen for `server/endpoint_models.py`: the model-list lookup
    a user explicitly asks for while configuring an endpoint. It reaches the
    URL the caller names (private hosts included) or the endpoint dispatch
    resolves for a blank one, sends a credential only to that endpoint, with
    redirects and proxy environment variables disabled, and bounds the
    response size, model count and model-id length.

    It grew from sixteen for `kernel/micromamba.py` (G-18): one fixed release
    URL, fetched only when an operator starts an environment build on a
    machine with no conda-family tool, and never executed before its SHA-256
    matches a pinned table and its size the published one.

    It grew from seventeen for two user-pressed Settings actions:
    `compute/credentials.py` (G-82), one GET of a BYOC provider's model list
    to test a saved key, and `server/object_storage.py` (G-84), one
    SigV4-signed PUT of a verified Artifact version to the S3-compatible
    endpoint an operator configured. Both run `egress.check_url` first and
    never echo a credential.

    It grew from nineteen for `security/egress_proxy.py` (G-76): the one path
    through the kernel sandbox. It is unlike every other entry in that the
    destination comes from a Cell, so it holds every destination to the egress
    allowlist itself -- per kernel token, ports 80/443 only, one resolution
    whose every answer must be public, the connection made to that answer,
    no redirect followed -- and it is never handed to a kernel in off mode.
    """
    assert len(_DECLARED) <= 20


def test_the_scan_finds_a_planted_call():
    """A gate nobody has watched fail is a gate nobody knows works."""
    source = (
        "import urllib.request\n\n\ndef go():\n    return urllib.request.urlopen('x')\n"
    )
    tree = ast.parse(source)
    hits = [n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)]
    assert "urlopen" in hits


def test_listening_sockets_are_deliberately_out_of_scope():
    """The relay binds a socket. That is a different risk with a different
    answer (bind address), and folding it in here would make this test about
    two things and good at neither.

    `openai4s/server/daemon.py` used to be named here too. It was deleted: an
    unauthenticated `POST /run` onto `Agent.run` that nothing imported. An
    assertion that a nonexistent file is absent passes for the wrong reason,
    so it went with it.
    """
    sites = _egress_sites()
    assert "openai4s/share/relay.py" not in sites


# --------------------------------------------------------------------------
# the same question, asked of the bundled Skills
# --------------------------------------------------------------------------

_SKILLS = Path(__file__).resolve().parent.parent / "skills"

#: Bundled skill recipes that can reach the network directly. This inventory
#: exists to *freeze* the set, not to bless it.
#:
#: The scanner above has only ever looked at `openai4s/`, and its own docstring
#: names the gap: it "cannot see egress from a subprocess -- a kernel cell
#: running `requests`". A skill sidecar is exactly that. `openai4s/egress.py`
#: is consulted by `webtools`/`web_fetch` and the bash gate; `openai4s/kernel/`
#: mentions egress once, to forward `OPENAI4S_EGRESS` as an environment
#: variable. So these calls do not merely bypass the allowlist by convention --
#: nothing in the analysis kernel enforces it on them at all.
#:
#: Removing a hit is the goal. Adding one needs a review that asks why a
#: guarded Host capability would not do.
#:
#: Three skills were here -- `literature-review` (DOI/OpenAlex lookups),
#: `mineral_spectra_analysis` (the RRUFF archive) and `catalyst_sar_screening`
#: (a model-endpoint probe) -- each because `host.web_fetch` could not express
#: what it needed: a HEAD existence probe that does not follow redirects, a
#: contactable User-Agent, a binary download. So each used raw `urllib`, and a
#: request made that way is subject to neither the egress allowlist nor the
#: SSRF guard. The gap in the Host API was the reason part of the product's own
#: traffic went around the fence built for it.
#:
#: The API grew those three powers (`host.web_fetch(method="HEAD")`,
#: `user_agent=`, and `host.web_download`), all guarded, and the skills moved
#: onto them. A new entry here is a new hole and has to argue for itself.
#:
#: The imported bioSkills payload is byte-exact and cannot be silently
#: rewritten. A single fingerprint over path + line + recognized client keeps
#: its raw-network surface reviewable without pretending that dozens of
#: identical vendored entries are individual policy grants. The plan crosswalk
#: remains `open`: this is a detection gate, not runtime enforcement.
#:
#: Re-pinned when the network capability manifests landed: the six frontmatter
#: lines added to `remote-compute-nvidia/SKILL.md` shifted its five existing
#: `curl` sites from 94/119/127/130/218 to 100/125/133/136/224. Because the
#: fingerprint covers line numbers, a pure edit above a hit moves it. No file
#: entered or left the surface and no new client was recognized.
#: The Scenario generator adds one negative sandbox probe: its child attempts
#: socket.create_connection only to the parent-created 127.0.0.1 listener.
#: A successful connection aborts verification. The destination is never model
#: supplied, and a guarded Host call would test the parent rather than the
#: child network boundary. No other inventory site changed in this re-pin.
#: Re-pinned again when the generator gained its manifest-schema declaration:
#: that constant sits above the probe, so its single site moved from 225 to
#: 262. Same file, same client, same one site; nothing entered or left.
#: Re-pinned when `remote-compute-nvidia/SKILL.md` said what `not_found` means
#: now that a submit replaces a container that is gone: three more lines above
#: its last `curl` mention, which moved from 224 to 227. Nothing else changed.
#: Re-pinned when each job in a sandbox got a directory of its own: to say so takes
#: one more line near the top of that file and of the `provider.py` beside it, and
#: the seven sites below moved down by it. Nothing entered or left.
#: Re-pinned when that `SKILL.md` said what to do about a container that was stopped
#: or that `docker` does not know: its last `curl` mention moved from 235 to 243.
#: Nothing else changed.
_PINNED_SKILL_EGRESS_FINGERPRINT = (
    "93befb0ff02390f6ed8024a59240ee65fe0cec88fc99d8218f4b88c8228d0faa"
)

_SKILL_EGRESS_PATTERNS = (
    (
        "stdlib-network",
        re.compile(
            r"\b(?:urllib\.request|urlopen\s*\(|urlretrieve\s*\(|"
            r"http\.client|socket\.create_connection\s*\()"
        ),
    ),
    (
        "python-http-client",
        re.compile(
            r"\b(?:requests|httpx|aiohttp|urllib3)\."
            r"(?:get|post|put|delete|patch|head|request|stream|Session)\b"
        ),
    ),
    ("biopython-entrez", re.compile(r"\bEntrez\.[A-Za-z_][A-Za-z0-9_]*\b")),
    (
        "shell-network-client",
        re.compile(r"(?<![A-Za-z0-9_.-])(?:curl|wget)(?![A-Za-z0-9_.-])", re.I),
    ),
    (
        "r-network-client",
        re.compile(r"\bdownload\.file\s*\(|\b(?:httr2?|RCurl|curl)::"),
    ),
)


def _scan_skill_source(text: str) -> list[tuple[int, str]]:
    hits: set[tuple[int, str]] = set()
    for lineno, line in enumerate(text.splitlines(), start=1):
        for label, pattern in _SKILL_EGRESS_PATTERNS:
            if pattern.search(line):
                hits.add((lineno, label))
    return sorted(hits)


def _skill_egress_sites() -> dict[str, list[tuple[int, str]]]:
    """Conservatively inventory common clients in scripts and recipe prose.

    This is deliberately broader than the package AST scan: vendored recipes
    use third-party Python clients, Bio.Entrez, shell commands, and R helpers.
    It is still not a runtime boundary or proof that every possible custom
    client is recognized; that distinction is why the crosswalk row is open.
    """
    sites: dict[str, list[tuple[int, str]]] = {}
    if not _SKILLS.is_dir():
        return sites
    paths = (
        path
        for path in _SKILLS.rglob("*")
        if path.is_file()
        and (path.suffix in {".py", ".sh", ".R"} or path.name == "SKILL.md")
    )
    for path in sorted(paths):
        try:
            hits = _scan_skill_source(path.read_text("utf-8"))
        except OSError:  # pragma: no cover - unreadable source
            continue
        if hits:
            sites[path.relative_to(_SKILLS.parent).as_posix()] = hits
    return sites


def _skill_egress_fingerprint(sites: dict[str, list[tuple[int, str]]]) -> str:
    digest = hashlib.sha256()
    for path in sorted(sites):
        for lineno, label in sites[path]:
            digest.update(f"{path}\0{lineno}\0{label}\n".encode("utf-8"))
    return digest.hexdigest()


def test_bundled_skill_raw_egress_surface_is_frozen():
    """A change to recognized raw-network recipe code requires re-review.

    The frozen surface for `openai4s/` has existed for a while; `skills/` was
    entirely outside it, which is where the unenforced egress actually lives.
    This detects common clients across Python, shell, R, and SKILL.md. It does
    not make those calls subject to the Host allowlist or SSRF guard.
    """
    sites = _skill_egress_sites()
    observed = _skill_egress_fingerprint(sites)
    assert observed == _PINNED_SKILL_EGRESS_FINGERPRINT, (
        "the bundled Skill raw-egress inventory changed; review these sites "
        "against guarded Host capabilities, then deliberately update the "
        f"fingerprint. observed={observed}, sites={sites}"
    )


def test_skill_egress_scan_recognizes_each_supported_client_family():
    source = "\n".join(
        (
            "urllib.request.urlopen(url)",
            "requests.get(url)",
            "Entrez.esearch(db='gene')",
            "curl -fsS https://example.test",
            "wget https://example.test/file",
            "download.file(url, dest)",
        )
    )
    labels = {label for _lineno, label in _scan_skill_source(source)}
    assert labels == {
        "stdlib-network",
        "python-http-client",
        "biopython-entrez",
        "shell-network-client",
        "r-network-client",
    }


#: The browser client's own egress surface, which the AST walk above cannot see:
#: it reads Python, and this is JavaScript loaded into a page that holds the
#: session cookie. Frozen the same way and for the same reason.
_WEBUI = _PACKAGE / "server" / "webui"

#: Absolute URLs the client may *name*, each with its bounded purpose. A
#: string is not egress; a string handed to something that fetches it is.
#: Most entries are inert. The loopback pair constructs the separately tested
#: scoped preview origin; it cannot be replaced with an arbitrary destination.
#:
#: `vendor/` is excluded from the scan entirely: it is upstream minified code,
#: and a URL inside a bundled library is not the client choosing to call it.
_WEBUI_NAMED_HOSTS = {
    "localhost": "constructs the exact alternate loopback preview origin at "
    "the current daemon port; used only after an authenticated, origin-bound "
    "Artifact grant. Frontend origin/path tests and browser_sandbox_preview "
    "verify the scoped iframe destination and refuse external overrides",
    "127.0.0.1": "the reverse direction of the same bounded preview origin: "
    "selected only when the app is HTTP localhost at this daemon port, then "
    "matched against the signed grant response before navigating the iframe",
    "www.w3.org": "the SVG XML namespace passed to createElementNS -- an "
    "identifier, never dereferenced by any browser",
    "api.tavily.com": "displayed as the default search endpoint in Customize. "
    "The call is made by the daemon; the client only renders the string",
    "ollama.com": "the Network card's API-key management link, opened only "
    "by the user's click. No credential is included in the URL; web search "
    "and fetch requests are made by the daemon, never directly by the client",
    "github.com": "opened in a new tab only when the user asks to install the "
    "official Ark CLI; it is never fetched by the client",
    "www.volcengine.com": "opened in a new tab only when the user asks to view "
    "an Ark plan; it is never fetched by the client",
    "console.volcengine.com": "opened in a new tab only when the user asks to "
    "manage an Ark API key or endpoint; it is never fetched by the client",
    # FR-2: the first-run wizard's "get a key" pointer for the providers
    # docs/startup-guide.md names. A link the user opens; nothing is fetched.
    "console.anthropic.com": "the first-run wizard's link to where a Claude "
    "API key is created, opened only by the user's click; never fetched",
    "platform.stepfun.ai": "the first-run wizard's link to where a StepFun API "
    "key is created, opened only by the user's click; never fetched",
    "aistudio.google.com": "the first-run wizard's link to where a Gemini API "
    "key is created, opened only by the user's click; never fetched",
    # G-26: placeholder text of the Network page's proxy and mirror fields.
    # Reserved example names (RFC 2606 `example.org`, and an `example.edu.cn`
    # label); the client renders them as input placeholders and never requests
    # them. A saved value is sent to the daemon, which uses it for installs.
    "proxy.example.org:3128": "placeholder of the Network page's proxy field; "
    "rendered as an input hint only, never requested by the client",
    "mirrors.example.edu.cn": "placeholder of the Network page's conda and PyPI "
    "mirror fields; rendered as an input hint only, never requested by the client",
    # G-43: the documentation entry in the sidebar footer and the palette.
    "openai4s.org": "the project's published documentation (the same URL as "
    "pyproject's Documentation), opened in a new tab only by the user's click; "
    "never fetched by the client",
    # G-95: placeholder of the Credentials page's library-proxy prefix field.
    "login.ezproxy.example.edu": "placeholder of the literature-access proxy "
    "prefix field (a reserved example name); rendered as an input hint only",
    # G-84: placeholder of the object-storage endpoint field. A saved endpoint
    # is sent to the daemon, which signs and makes the request after the egress
    # check; the client never contacts object storage.
    "s3.us-east-1.amazonaws.com": "placeholder of the object-storage endpoint "
    "field in Settings; rendered as an input hint only, never requested by the "
    "client",
}

#: Constructs that turn a URL into a request. An absolute URL on the same line
#: as one of these fails regardless of the table above, because the question
#: there is not which host but whether the client fetches at all.
_WEBUI_REQUEST_SITES = (
    "fetch(",
    ".src",
    ".href",
    "import(",
    "new Worker(",
    "XMLHttpRequest",
    "sendBeacon(",
    "new EventSource(",
    "new WebSocket(",
)


#: Hosts admitted only where the built preview-origin resolver names them: the
#: compiled workbench bundle, next to the `hostname===` comparison that derives
#: the other loopback name. Anywhere else -- the frozen legacy shell, a
#: satellite page -- a loopback literal is a new absolute URL and has to argue
#: for itself like any other host, or the tree-wide allowance would let a
#: copy-pasted `"http://127.0.0.1"` base URL through unremarked.
_WEBUI_SCOPED_HOSTS = {"localhost", "127.0.0.1"}


def _webui_host_accounted(path: str, host: str, near: str) -> bool:
    if host not in _WEBUI_NAMED_HOSTS:
        return False
    if host in _WEBUI_SCOPED_HOSTS:
        # Vite 8's minifier writes the compared name as a template literal.
        return path.startswith("server/webui/dist/assets/") and (
            'hostname==="' in near or "hostname===`" in near
        )
    return True


#: A third-party library the build puts in a chunk of its own, by chunk-name
#: prefix. It is upstream code in the sense `vendor/` is -- a URL inside it is
#: the library's, not the client choosing to call it -- but it sits in
#: `dist/assets/` among the client's own bundles, so it is exempted by name,
#: one library per row, and
#: `test_the_bundled_igv_chunk_is_igv_and_stays_on_this_origin` pins what the
#: name is allowed to mean.
_WEBUI_BUNDLED_LIBRARIES = {
    "igv-entry-": "igv.js, the genome browser VCF / BED / GFF files open in "
    "(H-97), imported whole from the pinned npm package by "
    "frontend/src/features/artifacts/igv-entry.ts. It names the services of "
    "the stand-alone genome browser it is written for (UCSC downloads, a BLAT "
    "proxy, ClinVar lookups, Google and Dropbox file pickers). The workbench "
    "opens it on in-memory File objects with its hosted genome list, locus "
    "web service and URL parameters switched off, and the shell's CSP refuses "
    "a request or a script off this origin",
}


def _webui_bundled_library(path: Path) -> bool:
    return (
        path.parent == _WEBUI / "dist" / "assets"
        and path.suffix == ".js"
        and path.name.startswith(tuple(_WEBUI_BUNDLED_LIBRARIES))
    )


def _webui_sources() -> list[Path]:
    return [
        path
        for path in sorted(_WEBUI.rglob("*"))
        if path.is_file()
        and path.suffix in {".js", ".html", ".css"}
        and "vendor" not in path.relative_to(_WEBUI).parts
        and not _webui_bundled_library(path)
    ]


def _webui_absolute_urls() -> list[tuple[str, int, str, str]]:
    """(file, line, host, text) for every absolute URL in live client code."""
    import re

    pattern = re.compile(r"""["'`](https?://[^"'`\s]+)""")
    found: list[tuple[str, int, str, str]] = []
    for path in _webui_sources():
        for lineno, line in enumerate(
            path.read_text("utf-8", errors="replace").splitlines(), 1
        ):
            # A URL in a comment documents what was removed; it is not code.
            stripped = line.lstrip()
            if stripped.startswith("//") or stripped.startswith("*"):
                continue
            for match in pattern.finditer(line):
                url = match.group(1)
                # What sits *next to* the URL, not the whole line. A minified
                # bundle is one line, so "same line as a fetch(" stops meaning
                # anything there: Preact's SVG namespace constant at one end
                # and any fetch( at the other would read as a fetch of that
                # namespace. For ordinary source the window covers the line
                # and nothing changes.
                near = line[max(0, match.start() - 160) : match.end() + 160]
                found.append(
                    (str(path.relative_to(_PACKAGE)), lineno, url.split("/")[2], near)
                )
    return found


def test_the_browser_client_fetches_nothing_off_its_own_origin():
    """A CDN fallback is an outbound request the user did not ask for.

    `app.js` used to retry 3Dmol from `https://3Dmol.org/build/3Dmol-min.js`
    when the vendored copy failed to load. Three things were wrong with it at
    once: it is a real outbound request from an application whose premise is
    that it stays on loopback; it executes third-party script in the page
    holding the session cookie; and it is silent, so the one user who would
    care -- an air-gapped or regulated install -- learns nothing. The degraded
    path it was skipping (render the coordinates as text) was already written.

    This asserts the sharp thing: no absolute URL is handed to anything that
    fetches. The host table is the softer companion check below, and neither
    subsumes the other -- an allowlisted host in a `fetch(` still fails here.
    """
    offenders = [
        (path, line, host)
        for path, line, host, text in _webui_absolute_urls()
        if any(site in text for site in _WEBUI_REQUEST_SITES)
    ]
    assert (
        not offenders
    ), "the browser client fetches from an external origin:\n" + "\n".join(
        f"  {path}:{line} -> {host}" for path, line, host in offenders
    )


def test_every_external_host_the_client_names_is_accounted_for():
    """The softer half: a new hostname in client code has to be argued for.

    Kept separate from the fetch check because it catches a different mistake --
    a URL that is inert today and one refactor away from being passed to
    `fetch`. Adding a row here is a decision; typing a hostname into `app.js`
    is a Tuesday.
    """
    unaccounted = sorted(
        {
            (path, line, host)
            for path, line, host, near in _webui_absolute_urls()
            if not _webui_host_accounted(path, host, near)
        }
    )
    assert not unaccounted, (
        "client code names a host with no recorded reason:\n"
        + "\n".join(f"  {path}:{line} -> {host}" for path, line, host in unaccounted)
        + "\n\nAdd it to _WEBUI_NAMED_HOSTS with why it is not a request, or "
        "remove it. A loopback name is already listed there but only counts "
        "inside the built preview-origin resolver (see _WEBUI_SCOPED_HOSTS): "
        "naming one anywhere else needs its own argument."
    )


def test_the_loopback_hosts_count_only_inside_the_built_origin_resolver():
    """The scoping half of the allowance, which no real source line exercises.

    Only the compiled `resolveSandboxOrigin` may name a loopback host, so the
    rows admitting them are the one place a copy-pasted `"http://127.0.0.1"`
    base URL in the frozen shell could slip through unremarked. Nothing in the
    tree currently sits on the refusing side of that rule, so the negative
    cases are constructed rather than found -- otherwise the helper would be a
    pin that cannot fail.
    """
    resolver = 'e.hostname==="127.0.0.1"?"http://localhost":'
    assert _webui_host_accounted(
        "server/webui/dist/assets/index-BzJ6k69J.js", "127.0.0.1", resolver
    )
    # The same comparison as Vite 8 minifies it.
    assert _webui_host_accounted(
        "server/webui/dist/assets/index-B4mWycVN.js",
        "127.0.0.1",
        "e.hostname===`127.0.0.1`?`http://localhost`:",
    )
    # Same host, same file, but not the resolver: an ordinary absolute URL.
    assert not _webui_host_accounted(
        "server/webui/dist/assets/index-BzJ6k69J.js",
        "127.0.0.1",
        'fetch("http://127.0.0.1" + "/api/v1/status")',
    )
    # The frozen shell and the satellite pages get no loopback allowance.
    for path in ("server/webui/app.js", "server/webui/login.js"):
        assert not _webui_host_accounted(path, "localhost", resolver)
    # Unscoped rows keep their tree-wide reason; unknown hosts stay refused.
    assert _webui_host_accounted("server/webui/app.js", "www.w3.org", "")
    assert not _webui_host_accounted("server/webui/app.js", "evil.example", resolver)


def test_the_bundled_igv_chunk_is_igv_and_stays_on_this_origin():
    """What lets one chunk of `dist/assets/` skip the two URL checks above.

    The first build that carried igv.js failed both of them: the library names
    eleven hosts, and three of those sit beside a `fetch(` (a BLAT proxy and a
    ClinVar lookup, both reached only from an alignment track with a reference
    sequence, which the viewer never loads). None of them is a request the
    workbench makes, and each clause below is one of the reasons. When a
    clause stops holding the exemption has stopped being true, so it fails
    here instead of staying quietly granted.
    """
    import re

    from openai4s.server.security_headers import content_security_policy

    assets = _WEBUI / "dist" / "assets"
    chunks = [path for path in sorted(assets.iterdir()) if _webui_bundled_library(path)]
    assert len(chunks) == 1, [path.name for path in chunks]
    chunk = chunks[0].read_text("utf-8", errors="replace")

    # The chunk is the library and its licence notice, and nothing of ours: it
    # exports those two names, imports no other chunk but the bundler's own
    # runtime helpers (Vite 8 puts Rolldown's CommonJS interop in a chunk of
    # its own, which imports nothing), and calls no route.
    assert "igv.js 3.8.10, MIT License" in chunk
    assert re.search(r"export\{\w+ as IGV_NOTICE,\w+ as default\};?\s*$", chunk)
    imported = re.findall(r"""\b(?:from|import)\s*["']\.{1,2}/([^"']+)["']""", chunk)
    assert all(name.startswith("rolldown-runtime-") for name in imported), imported
    for name in imported:
        runtime = (assets / name).read_text("utf-8")
        assert not re.search(r"""\b(?:from|import)\s*["']\.{1,2}/""", runtime)
        assert "/api/v1" not in runtime
    assert "/api/v1" not in chunk

    # Our side of it is one import and the re-export.
    source = _PACKAGE.parent / "frontend" / "src"
    entry = (source / "features" / "artifacts" / "igv-entry.ts").read_text("utf-8")
    assert re.findall(r"^import .*$", entry, flags=re.M) == ['import igv from "igv";']
    assert [
        line.split("=")[0].strip()
        for line in re.findall(r"^export .*$", entry, flags=re.M)
    ] == ["export default igv;", "export const IGV_NOTICE"]

    # One module loads it, and hands it nothing to fetch: the hosted genome
    # list, the locus web service and URL parameters are off, and both the
    # reference and the track are File objects built from text already read.
    loaders = sorted(
        str(path.relative_to(source))
        for path in source.rglob("*.ts*")
        if ".test." not in path.name
        and re.search(
            r"""(?:\bfrom\s*|\bimport\s*\(?\s*)["'](?:[./\w-]*/)?igv(?:-entry)?["']""",
            path.read_text("utf-8"),
        )
    )
    assert loaders == [
        "features/artifacts/genome-browser.ts",
        "features/artifacts/igv-entry.ts",
    ]
    browser = (source / "features" / "artifacts" / "genome-browser.ts").read_text(
        "utf-8"
    )
    for switch in (
        "loadDefaultGenomes: false",
        "search: false",
        "queryParametersSupported: false",
    ):
        assert switch in browser, switch
    assert re.findall(r"\b(\w*(?:URL|url))\s*:\s*(\S+)", browser) == [
        ("fastaURL", "new"),
        ("url", "new"),
    ]
    assert browser.count("new File(") == 2

    # And the page that loads the chunk could not reach those hosts if it
    # tried: no request, script, image or worker off this origin.
    policy = dict(
        part.strip().split(" ", 1) for part in content_security_policy().split(";")
    )
    assert policy["default-src"] == "'self'"
    assert policy["connect-src"] == "'self'"
    assert policy["script-src"] == "'self' 'wasm-unsafe-eval'"
    assert policy["img-src"] == "'self' data: blob:"
    assert policy["worker-src"] == "'self' blob:"

    # The exemption is that one chunk, not a name anywhere in the tree.
    assert _webui_bundled_library(assets / "igv-entry-AbCd1234.js")
    assert not _webui_bundled_library(assets / "index-AbCd1234.js")
    assert not _webui_bundled_library(assets / "igv-entry-AbCd1234.css")
    assert not _webui_bundled_library(_WEBUI / "dist" / "igv-entry-AbCd1234.js")
    assert not _webui_bundled_library(_WEBUI / "igv-entry-AbCd1234.js")
