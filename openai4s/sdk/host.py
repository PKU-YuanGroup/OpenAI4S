"""host.* SDK — worker-side facade.

Runs inside the kernel worker. Every method routes through the injected
`host_call(method, args)` RPC back to the host-side dispatcher: the SDK layer
is thin, all real work is host-side.

v0.1 surface: host.llm, host.artifacts, host.artifact_path, host.delegate,
host.submit_output. Enough to prove the Code-as-Action loop end-to-end.
"""

from __future__ import annotations

from typing import Any, Callable

from openai4s.sdk import delegation as _delegation
from openai4s.sdk.bash import BashExecutor
from openai4s.sdk.compute import (
    SessionConcurrencyFull,
    _Compute,
    _compute_call,
    _ComputeInstance,
    _ComputeJob,
    _normalize_provider_params,
    _relativize_local,
)

# Version of the worker-side Host RPC capability contract recorded in every
# Kernel bootstrap manifest.  Bump this only for a compatibility-affecting
# surface change; recovery compares the value observed inside the candidate
# worker with the frozen checkpoint value.
HOST_CAPABILITY_VERSION = "2"

# --- wire codec: SDK snake_case <-> wire camelCase (strict) -----
#
# openai4s's SDK layer speaks snake_case, but the host-side schema validator
# is camelCase and strict (unknown keys are rejected). Two rules each accessor
# must honor:
# 1. map its own top-level keys snake_case -> camelCase before the wire;
# 2. DROP keys whose value is None — a Python None becomes JSON null, and the
#    optional-string validator REJECTS null; the field must be OMITTED, not sent.
# The codec only touches the top-level keys of the arg dict; nested payloads
# (messages, output schemas, user data) are passed through verbatim.


def _to_camel(snake: str) -> str:
    head, *rest = snake.split("_")
    return head + "".join(p[:1].upper() + p[1:] for p in rest)


def _to_snake(camel: str) -> str:
    out: list[str] = []
    for ch in camel:
        if ch.isupper():
            out.append("_")
            out.append(ch.lower())
        else:
            out.append(ch)
    return "".join(out)


def encode_args(args: list) -> list:
    """Encode an args list for the wire (SDK side).

    For each dict element: camelCase its top-level keys and DROP any key whose
    value is None. Nested values (messages, schemas, user data) are untouched —
    each accessor maps only its own top-level keys.
    """
    out = []
    for a in args:
        if isinstance(a, dict):
            out.append({_to_camel(k): v for k, v in a.items() if v is not None})
        else:
            out.append(a)
    return out


def decode_args(args: list) -> list:
    """Host-side inverse of `encode_args`: camel->snake the top-level keys.

    Applied at the dispatcher boundary so every `_m_*` handler keeps reading
    snake_case keys, symmetric with `encode_args` and touching top-level only.
    """
    out = []
    for a in args:
        if isinstance(a, dict):
            out.append({_to_snake(k): v for k, v in a.items()})
        else:
            out.append(a)
    return out


# --- call attribution: which Skill's helper code made a Host call -----------
#
# A host_only Skill's manifest limits the network of that Skill's OWN helper
# code (its kernel.py sidecar), not the rest of the session. The SDK names the
# Skill whose sidecar is on the calling stack in a trailing marker the
# dispatcher strips before anything else reads the arguments. Attribution only
# ever narrows: a forged marker limits the caller to a Skill's domains, and a
# missing one leaves the call under the session's ordinary network policy.
CALLER_SKILL_MARKER = "__openai4s_caller_skill__"


def _sidecar_skill(frame: Any) -> str | None:
    """The Skill directory whose sidecar this stack frame runs, if any."""

    name = frame.f_globals.get("__name__")
    if isinstance(name, str) and name.endswith(".kernel"):
        parts = name.split(".")
        if len(parts) >= 2 and parts[-2]:
            return parts[-2]
    filename = getattr(frame.f_code, "co_filename", "")
    if isinstance(filename, str) and filename.replace("\\", "/").endswith("/kernel.py"):
        parent = filename.replace("\\", "/").rsplit("/", 2)[-2]
        return parent or None
    return None


def calling_skill() -> str | None:
    """The Skill whose sidecar code is on the current call stack, innermost."""

    import sys

    frame = sys._getframe(1)
    while frame is not None:
        skill = _sidecar_skill(frame)
        if skill:
            return skill
        frame = frame.f_back
    return None


def attribute_caller(args: list) -> list:
    """Append the calling Skill's marker to wire-encoded ``args``, if any."""

    skill = calling_skill()
    if not skill:
        return args
    return [*args, {CALLER_SKILL_MARKER: skill}]


def split_caller_skill(args: Any) -> tuple[Any, str | None]:
    """Host side: ``(args without the marker, the Skill it names or None)``."""

    if isinstance(args, list) and args:
        last = args[-1]
        if isinstance(last, dict) and len(last) == 1 and CALLER_SKILL_MARKER in last:
            skill = last[CALLER_SKILL_MARKER]
            named = skill.strip() if isinstance(skill, str) else ""
            return args[:-1], (named or None)
    return args, None


# capability gate: the analysis kernel (python/R) is spliced with only the
# ANALYSIS subset. These control-plane accessors are NOT attached there, so a
# reference is a genuine AttributeError (symbol absent) — not a runtime if-check.
_ANALYSIS_DENY = frozenset(
    {
        "frames",
        "query",
        "mcp",
        "compute",
        "delegate",
        "children",
        "collect",
        "stop_child",
        "send_message",
        "delegation_stats",
    }
)


class _Skills:
    """host.skills.* — SKILL.md lifecycle (list/get/read/edit/publish/delete).

    Mirrors openai4s's skills.py draft-authoring flow. `edit` with old_string=None
    creates/overwrites; otherwise it does a str_replace. Writing kernel.py runs
    the sidecar structure gate and returns its {ok, error?} result.
    """

    def __init__(self, host_call: Callable[[str, list], Any]):
        self._call = host_call

    def list(self) -> list[dict]:
        """Lightweight catalog: name/description/origin/has_kernel."""
        return self._call("skills_list", [])

    def get(self, name: str) -> dict:
        """Metadata for one skill (no file bodies)."""
        return self._call("skills_get", [name])

    def read(self, name: str, path: str = "SKILL.md") -> str:
        """Read a file inside a skill dir (SKILL.md or kernel.py)."""
        return self._call("skills_read", [{"name": name, "path": path}])

    def edit(
        self, name: str, path: str, content: str, old_string: str | None = None
    ) -> dict:
        """Create/overwrite (old_string=None) or str_replace inside a skill file.

        Returns {"ok",...}; when path is kernel.py the result also carries
        "sidecar_gate": {ok, error?}. Read-only origins (openai4s) are rejected.
        """
        return self._call(
            "skills_edit",
            [
                {
                    "name": name,
                    "path": path,
                    "content": content,
                    "old_string": old_string,
                }
            ],
        )

    def publish(self, name: str) -> dict:
        """Promote a draft skill to `personal` origin (makes it retrievable)."""
        return self._call("skills_publish", [name])

    def delete(self, name: str) -> dict:
        """Delete a skill dir. Read-only origins (openai4s) are rejected."""
        return self._call("skills_delete", [name])

    def status(self, name: str, scope: str = "personal") -> dict:
        """Inspect the active version for a personal/current-project Skill."""

        return self._call("skills_status", [{"name": name, "scope": scope}])

    def history(
        self,
        name: str,
        scope: str = "personal",
        limit: int = 50,
    ) -> dict:
        """List immutable manifests and lifecycle events without source bytes."""

        return self._call(
            "skills_history",
            [{"name": name, "scope": scope, "limit": int(limit)}],
        )

    def rollback(self, name: str, version_id: str, scope: str = "personal") -> dict:
        """Request approval, then activate an exact retained writable version."""

        return self._call(
            "skills_rollback",
            [{"name": name, "scope": scope, "version_id": version_id}],
        )


class _Query:
    """host.query — read-only SQL over the SQLite data model.

    Callable: host.query("SELECT...", params=[...], limit=100, df=False).
    denylisted tables (memories/host_call_log) are refused; 5s timeout.
    """

    def __init__(self, host_call: Callable[[str, list], Any]):
        self._call = host_call

    def __call__(
        self,
        sql: str,
        params: list | None = None,
        limit: int | None = None,
        df: bool = False,
        scope: str = "project",
    ) -> Any:
        """Run one read-only SQL statement; returns a list of row dicts.

        ``params`` binds the statement's placeholders and ``limit`` caps the
        rows returned. ``df=True`` returns a pandas DataFrame when pandas is
        importable in this kernel, else ``{"columns": [...], "rows": [...]}``.
        The host derives what this session may read from the session itself;
        ``scope`` is sent for compatibility and does not widen it.
        """
        res = self._call(
            "query",
            [
                {
                    "sql": sql,
                    "params": params or [],
                    "limit": limit,
                    "df": df,
                    "scope": scope,
                }
            ],
        )
        if df:
            try:
                import pandas as pd  # noqa: F401

                return pd.DataFrame(res["rows"], columns=res["columns"])
            except ImportError:
                return res
        return res

    def schema(self) -> dict:
        """{table: [col,...]} for readable tables."""
        return self._call("query_schema", [])


class _SkillGuidance(dict):
    """What ``host.load_skill`` returns: the result dict, sliceable as its text.

    R2-10: a model writes ``print(host.load_skill(name)[:3000])`` -- the first
    3,000 characters of the guidance -- and a plain dict answers that with
    ``KeyError: slice(None, 3000, None)``. A slice is that slice of
    ``content``; every key, and everything else a dict does, is unchanged.
    """

    def __getitem__(self, key: Any) -> Any:
        """A slice returns that slice of ``content``; any other key is a dict lookup."""
        if isinstance(key, slice):
            content = self.get("content")
            return (content if isinstance(content, str) else "")[key]
        return super().__getitem__(key)


class _LineageEntry(dict):
    """Return type of host.lineage[vid] — a dict with attribute access."""

    def __getattr__(self, item: str) -> Any:
        try:
            return self[item]
        except KeyError as e:  # noqa: TRY003
            raise AttributeError(item) from e


class _Lineage:
    """host.lineage[version_id] accessor + graph traversal."""

    def __init__(self, host_call: Callable[[str, list], Any]):
        self._call = host_call

    def __getitem__(self, version_id: str) -> _LineageEntry:
        """One version's lineage record: ``host.lineage[version_id]``.

        Carries ``artifact_id``, ``filename``, ``checksum``, ``frame_id``,
        ``producing_cell_id``, the producing cell's ``code`` and the ``inputs``
        it read; keys are also readable as attributes.
        """
        return _LineageEntry(self._call("lineage_get", [version_id]))

    def graph(
        self,
        version_id: str,
        direction: str = "up",
        max_depth: int | None = None,
        max_nodes: int | None = None,
    ) -> dict:
        """Walk the lineage graph from one version: ``{root, nodes, edges}``.

        ``direction="up"`` follows inputs, ``"down"`` follows what was derived
        from it. The walk is always bounded: omitted, ``max_depth`` is 32 and
        ``max_nodes`` 500. ``truncated: True`` is present when it stopped early.
        """
        return self._call(
            "lineage_graph",
            [
                {
                    "version_id": version_id,
                    "direction": direction,
                    "max_depth": max_depth,
                    "max_nodes": max_nodes,
                }
            ],
        )


class _Endpoints:
    """host.endpoints.* — managed inference endpoints."""

    def __init__(self, host_call: Callable[[str, list], Any]):
        self._call = host_call

    def list(self) -> list[dict]:
        """Every registered endpoint record."""
        return self._call("endpoints_list", [])

    def free_port(self) -> int:
        """Reserve a free port from the 20000-29999 band (port = mutex)."""
        return self._call("endpoints_free_port", [])

    def register(self, name: str, **spec: Any) -> dict:
        """Register or update an endpoint; returns ``{name, url, port, status}``.

        An ``https://`` ``url`` is recorded as a remote endpoint. Anything else
        is local: it gets a ``port`` (kept from the existing record, else a
        free one), ``start``/``stop`` scripts and a ``live`` route (default
        ``/health``). Re-registering an unchanged spec returns
        ``changed: False``; a changed spec is stored as ``awaiting_approval``
        with an ``approval`` block until it is approved.
        """
        spec["name"] = name
        return self._call("endpoints_register", [spec])

    def status(self, name: str) -> dict:
        """The stored record for one endpoint; an unknown name is an error."""
        return self._call("endpoints_status", [name])

    def probe(self, name: str) -> dict:
        """Poll the live route for HTTP 200; flips status to 'live'."""
        return self._call("endpoints_probe", [name])


class _Credentials:
    """host.credentials.* — secret vault, never persisted."""

    def __init__(self, host_call: Callable[[str, list], Any]):
        self._call = host_call

    def set(self, name: str, value: str) -> dict:
        """Store a secret in the session's in-memory vault.

        Overwriting a name invalidates every outstanding lease for it.
        """
        return self._call("credentials_set", [{"name": name, "value": value}])

    def get(self, name: str) -> str:
        """Return a secret's value: one ``issue`` redeemed at once."""
        lease = self.issue(name)
        return self.redeem(lease["token"])["value"]

    def issue(
        self,
        name: str,
        *,
        purpose: str = "host credential access",
        ttl_seconds: float = 30.0,
    ) -> dict:
        """Mint a single-use lease for a secret: ``{token, expires_in, ...}``.

        The lease is bound to the action that asked for it and expires after
        ``ttl_seconds`` (at most 300). The value is released only by `redeem`.
        """
        return self._call(
            "credentials_issue",
            [{"name": name, "purpose": purpose, "ttl_seconds": ttl_seconds}],
        )

    def redeem(self, token: str) -> dict:
        """Consume a lease and return ``{name, value, purpose}``.

        A token works once, and only from the action it was issued to; an
        unknown, expired or already used token is an error.
        """
        return self._call("credentials_redeem", [token])

    def list(self) -> list[str]:
        """Names of the stored secrets, never their values."""
        return self._call("credentials_list", [])


class _Mcp:
    """host.mcp.* — Model Context Protocol connectors."""

    def __init__(self, host_call: Callable[[str, list], Any]):
        self._call = host_call

    def list(self) -> list[dict]:
        """Enabled connectors: [{id, name, description}, ...]."""
        return self._call("mcp_list", [])

    def tools(self, server: str) -> Any:
        """Discover a connector's tools: {tools: [{name, description, inputSchema}]}."""
        return self._call("mcp_tools", [server])

    def resources(self, server: str, *, cursor: str | None = None) -> dict:
        """Discover URI-addressed resources and an optional nextCursor."""
        return self._call(
            "mcp_resources",
            [{"server": server, "cursor": cursor}],
        )

    def read_resource(self, server: str, uri: str) -> dict:
        """Read one MCP resource as its standard ``contents`` blocks."""
        return self._call(
            "mcp_resource_read",
            [{"server": server, "uri": uri}],
        )

    def prompts(self, server: str, *, cursor: str | None = None) -> dict:
        """Discover reusable prompts and an optional nextCursor."""
        return self._call(
            "mcp_prompts",
            [{"server": server, "cursor": cursor}],
        )

    def get_prompt(
        self,
        server: str,
        name: str,
        arguments: dict[str, str] | None = None,
    ) -> dict:
        """Render one MCP prompt into its standard message blocks."""
        return self._call(
            "mcp_prompt_get",
            [{"server": server, "name": name, "arguments": arguments or {}}],
        )

    def call(self, server: str, tool: str, args: dict | None = None) -> Any:
        """Invoke a connector tool → {is_error, text, raw}."""
        return self._call(
            "mcp_call", [{"server": server, "tool": tool, "args": args or {}}]
        )


class _Env:
    """host.env.* — inspect + select the PREBUILT runtime environments.

    Several environments ship ready (general data-science, structural biology,
    phylogenetics, R). Pick the one that already has what you need with
    `host.env.use("struct")` instead of pip-installing into one kernel every task.
    """

    def __init__(self, host_call: Callable[[str, list], Any]):
        self._call = host_call

    def list(self, packages: list[str] | None = None) -> dict:
        """The prebuilt environments (name, language, python_version, notable
        packages, description) + which one this kernel currently uses. Pass
        `packages` to also get per-env has/missing and a `recommend`ed env.
        Returns {environments:[…], current, recommend, missing}."""
        return self._call("env_list", [{"packages": list(packages or [])}])

    def use(self, name: str, reason: str | None = None) -> dict:
        """Switch the notebook kernel to a prebuilt environment for the following
        cells. Call it in its OWN cell, then import in a new one (the switch is
        applied before the next cell). `reason` (optional, one sentence) is
        shown to the user if the switch asks for approval. Returns
        {ok, env, note}."""
        spec: dict = {"name": name}
        if reason:
            spec["reason"] = str(reason)
        return self._call("env_use", [spec])

    def list_dependencies(self, packages: list[str] | None = None) -> dict:
        """Which of `packages` are missing from each environment. Alias of
        list(packages) kept for compatibility."""
        return self._call("env_list", [{"packages": list(packages or [])}])

    def create(
        self, name: str | None = None, packages: list[str] | None = None
    ) -> dict:
        """Install extra packages into the CURRENT kernel (pip) when no prebuilt
        env has them. Prefer host.env.use() first. Returns {name, installed, ok}."""
        return self._call(
            "env_setup", [{"name": name, "packages": list(packages or [])}]
        )


class _App:
    """host.app.* — UI tile rendering."""

    def __init__(self, host_call: Callable[[str, list], Any]):
        self._call = host_call

    def render(self, kind: str, payload: Any) -> dict:
        """Add a tile to the session's app surface; returns ``{ok, tile_id}``.

        A payload over 256,000 characters is refused, not truncated. The
        session keeps its 200 most recent tiles; once older ones have been
        dropped the result carries a ``dropped`` count.
        """
        return self._call("app_render", [{"kind": kind, "payload": payload}])

    def tiles(self) -> list[dict]:
        """The tiles this session currently keeps, oldest first."""
        return self._call("app_tiles", [])


class _Science:
    """Structured public database discovery and search.

    Results share a stable ``{id,title,url,type,attributes}`` record shape so a
    code cell can join sources without scraping provider-specific pages.
    """

    def __init__(self, host_call: Callable[[str, list], Any]):
        self._call = host_call

    def list_databases(self, domain: str = "all") -> dict:
        """The searchable databases: ``{domain, count, databases}``.

        ``domain`` is ``all``, ``biology``, ``chemistry``, ``literature``,
        ``ml`` or ``physics``. Databases switched off in Settings are left out.
        """
        return self._call("science_list_dbs", [{"domain": domain}])

    def search(
        self,
        database: str,
        query: str,
        *,
        limit: int = 10,
        cursor: str | None = None,
        filters: dict[str, Any] | None = None,
        timeout: float = 30.0,
    ) -> dict:
        """Search one database; returns ``{results, next_cursor, provenance}``.

        ``database`` is an id from `list_databases`. ``limit`` is 1-50, the
        query at most 500 characters, ``timeout`` 1-120 seconds. Pass
        ``next_cursor`` back as ``cursor`` for the next page. A filter the
        database does not support is an error, not ignored. ``provenance``
        records the source, the request URL and when it was retrieved.
        ``note``, when there is one, says what the source left out or could
        not find: papers whose details did not come, a term searched without,
        an identifier it has no record of.
        """
        return self._call(
            "science_search",
            [
                {
                    "database": database,
                    "query": query,
                    "limit": int(limit),
                    "cursor": cursor,
                    "filters": filters,
                    "timeout": float(timeout),
                }
            ],
        )


class _Segment:
    """Context manager for an explicit, scientifically meaningful segment."""

    def __init__(self, call: Callable[[str, list], Any], spec: dict[str, Any]):
        self._call = call
        self._spec = dict(spec)
        self._record: dict[str, Any] | None = None
        self._closed = False

    def __enter__(self) -> "_Segment":
        if self._record is not None:
            return self
        self._record = self._call("rl_segment_start", [self._spec])
        if isinstance(self._record, dict) and "error" in self._record:
            error = str(self._record["error"])
            self._record = None
            raise RuntimeError(error)
        return self

    def observe(self, value: Any, *, kind: str = "observation") -> dict:
        """Append an observation to this open phase's record."""
        if self._record is None:
            raise RuntimeError("segment is not active")
        return self._call(
            "rl_segment_observe",
            [
                {
                    "segment_id": self.segment_id,
                    "episode_id": self.episode_id,
                    "kind": kind,
                    "value": value,
                }
            ],
        )

    def set_output(self, value: Any) -> dict:
        """Record this phase's output value."""
        if self._record is None:
            raise RuntimeError("segment is not active")
        return self._call(
            "rl_segment_output",
            [
                {
                    "segment_id": self.segment_id,
                    "episode_id": self.episode_id,
                    "value": value,
                }
            ],
        )

    @property
    def segment_id(self) -> str:
        """Id of the phase; raises until the phase has been started."""
        if not isinstance(self._record, dict) or not self._record.get("segment_id"):
            raise RuntimeError("segment is not active")
        return str(self._record["segment_id"])

    @property
    def episode_id(self) -> str:
        """Id of the episode the phase belongs to."""
        if not isinstance(self._record, dict) or not self._record.get("episode_id"):
            raise RuntimeError("segment is not active")
        return str(self._record["episode_id"])

    def close(self, status: str = "completed", *, error: str | None = None) -> dict:
        """Close the phase with a final ``status``.

        Leaving a ``with`` block closes it as ``completed``, or ``failed`` when
        an exception escaped. ``open`` is not a closing status.
        """
        result = self._call(
            "rl_segment_close",
            [
                {
                    "segment_id": self.segment_id,
                    "episode_id": self.episode_id,
                    "status": status,
                    "error": error,
                }
            ],
        )
        if isinstance(result, dict) and "error" in result:
            raise RuntimeError(str(result["error"]))
        self._closed = True
        return result

    def __exit__(self, exc_type: Any, exc_value: Any, traceback: Any) -> bool:
        if self._record is not None and not self._closed:
            self.close(
                "failed" if exc_type else "completed",
                error=str(exc_value) if exc_value else None,
            )
        return False


# --- remote compute (host.compute) -----------------------------------
#
# Gated on the host advertising a remote-compute provider. Installs
# host.compute = namespace with one constructor (create). Two provider
# families: "ssh:<alias>" runs jobs over an SSH connection; "byoc:<id>"
# provisions a bring-your-own-compute sandbox (e.g. "byoc:nvidia").
# Every method routes through host_call("compute_<op>", [kw])
# back to the host-side dispatcher, which owns the real remote work.


class _Host:
    def __init__(
        self,
        host_call: Callable[[str, list], Any],
        denied: frozenset[str] = frozenset(),
        bash_authorizer: Callable[[str, list], Any] | None = None,
        generation: str | None = None,
    ):
        # Wrap the raw RPC so every SDK call encodes its args for the wire
        # (snake->camel + drop-None) exactly once, transparently to accessors,
        # and names the Skill whose helper code is calling (see
        # `attribute_caller`), after encoding so the marker key is untouched.
        def _encoded_call(method: str, args: list) -> Any:
            return host_call(method, attribute_caller(encode_args(args)))

        def _encoded_bash_authorizer(method: str, args: list) -> Any:
            target = bash_authorizer or host_call
            return target(method, attribute_caller(encode_args(args)))

        # `_denied` is the set of control-plane symbols this kernel was NOT
        # spliced with. Set FIRST so __getattribute__ can consult it
        # while the rest of __init__ runs.
        object.__setattr__(self, "_denied", frozenset(denied))
        self._call = _encoded_call
        self._bash = BashExecutor(
            self._call,
            authorization_call=_encoded_bash_authorizer,
            generation=generation,
        )
        self.skills = _Skills(self._call)
        # query/mcp are control-plane; only attach when not denied so that a
        # denied kernel has no such attribute at all (genuine AttributeError).
        if "query" not in self._denied:
            self.query = _Query(self._call)
        if "mcp" not in self._denied:
            self.mcp = _Mcp(self._call)
        # remote compute is control-plane and host-gated: only attach when the
        # kernel was spliced with it AND the host advertises a provider (the
        # manager passes compute in `denied` when no provider is configured).
        if "compute" not in self._denied:
            self.compute = _Compute(self._call)
        self.lineage = _Lineage(self._call)
        self.endpoints = _Endpoints(self._call)
        self.credentials = _Credentials(self._call)
        self.app = _App(self._call)
        self.env = _Env(self._call)
        self.science = _Science(self._call)

    def __getattribute__(self, name: str) -> Any:
        # Enforce the splice gate: a denied control-plane symbol is absent,
        # exactly as if its SDK fragment had never been concatenated in. This
        # covers class-level methods (delegate/children/...) that can't simply
        # be left unset in __init__.
        if name != "_denied" and not name.startswith("__"):
            denied = object.__getattribute__(self, "__dict__").get("_denied")
            if denied and name in denied:
                raise AttributeError(
                    f"'_Host' object has no attribute {name!r} "
                    f"(not available in this kernel)"
                )
        return object.__getattribute__(self, name)

    # --- model access -----------------------------------------------------
    def llm(
        self,
        request: str | dict | list,
        *,
        max_tokens: int = 1024,
        temperature: float = 0.7,
        max_concurrency: int | None = None,
    ) -> Any:
        """Sub-LLM call. Three input shapes, return type mirrors the input:

        - str -> single prompt, returns str
        - dict -> single request {"prompt"|"messages",...}, returns str
        - list -> parallel fan-out, returns list[str] (host caps concurrency)

        The system prompt is host-controlled; passing a `system` role here is
        rejected fail-fast.
        """

        def _norm(item: str | dict) -> dict:
            if isinstance(item, str):
                return {"messages": [{"role": "user", "content": item}]}
            if isinstance(item, dict):
                if "messages" in item:
                    msgs = item["messages"]
                elif "prompt" in item:
                    msgs = [{"role": "user", "content": item["prompt"]}]
                else:
                    raise ValueError("host.llm dict needs 'prompt' or 'messages'")
                for m in msgs:
                    if m.get("role") == "system":
                        raise ValueError(
                            "host.llm: 'system' role is not allowed; the system "
                            "prompt is host-controlled"
                        )
                out = {"messages": msgs}
                for k in ("max_tokens", "temperature"):
                    if k in item:
                        out[k] = item[k]
                return out
            raise TypeError(f"host.llm: unsupported request type {type(item)!r}")

        if isinstance(request, list):
            specs = [_norm(it) for it in request]
            return self._call(
                "llm",
                [
                    {
                        "batch": specs,
                        "max_tokens": max_tokens,
                        "temperature": temperature,
                        "max_concurrency": max_concurrency,
                    }
                ],
            )
        spec = _norm(request)
        spec.setdefault("max_tokens", max_tokens)
        spec.setdefault("temperature", temperature)
        return self._call("llm", [spec])

    def judge(self, template: str, state: Any, **params: Any) -> Any:
        """Typed judgment via a registered template.

        Four statuses (``ok`` / ``uncertain`` / ``unavailable`` / ``disabled``)
        are normal return values. A questions list is rejected; only a
        registered template may build what is sent outbound.
        """

        from openai4s.sdk.judgment import judge as _judge

        return _judge(self._call, template, state, **params)

    def segment(
        self,
        name: str,
        *,
        objective: str | None = None,
        metadata: dict[str, Any] | None = None,
        episode_id: str | None = None,
        parent_segment_id: str | None = None,
    ) -> _Segment:
        """Open a durable segment spanning one or more Host calls.

        ``parent_segment_id`` is an explicit hierarchy edge.  The Host does
        not infer parentage from call order, so a replay can distinguish a
        nested scientific phase from two adjacent phases.
        """
        return _Segment(
            self._call,
            {
                "name": name,
                "objective": objective,
                "metadata": metadata or {},
                "episode_id": episode_id,
                "parent_segment_id": parent_segment_id,
            },
        )

    def begin_segment(
        self,
        name: str,
        *,
        segment_id: str | None = None,
        objective: str | None = None,
        metadata: dict[str, Any] | None = None,
        parent_segment_id: str | None = None,
        episode_id: str | None = None,
    ) -> _Segment:
        """Begin an explicit phase that remains active across policy decisions."""
        handle = _Segment(
            self._call,
            {
                "name": name,
                "segment_id": segment_id,
                "objective": objective,
                "metadata": metadata or {},
                "parent_segment_id": parent_segment_id,
                "episode_id": episode_id,
                "persistent": True,
            },
        )
        return handle.__enter__()

    def resume_segment(
        self, segment_id: str, *, episode_id: str | None = None
    ) -> _Segment:
        """Validate and attach an existing open phase; never replay its work."""
        handle = _Segment(self._call, {})
        handle._record = self._call(
            "rl_segment_resume",
            [
                {
                    "segment_id": segment_id,
                    "episode_id": episode_id,
                }
            ],
        )
        if isinstance(handle._record, dict) and "error" in handle._record:
            raise RuntimeError(str(handle._record["error"]))
        return handle

    # --- artifacts / data discovery --------------------------------------
    def artifacts(self, **filters: Any) -> dict:
        """List versioned artifacts (cross-session store). Returns {count, artifacts:[...]}."""
        return self._call("artifacts", [filters])

    def artifact_path(self, version_id: str) -> str:
        """Resolve a version_id / artifact_id to a local filesystem path."""
        return self._call("artifact_path", [version_id])

    def save_artifact(
        self,
        path: str,
        filename: str | None = None,
        *,
        content_type: str | None = None,
        input_version_ids: list[str] | None = None,
        producing_cell_id: str | None = None,
        priority: int = 0,
        source: Any = None,
        description: str | None = None,
    ) -> dict:
        """Register a workspace file as a versioned artifact. Returns {version_id,...}.

        `description` is one line on what the file holds (G-105), shown beside
        it in the answer and in Files.

        `input_version_ids` records data lineage edges from those inputs to
        this output.

        `source` records where the data came from when the artifact was derived
        from something retrieved. Pass the `provenance` envelope a
        `host.science.search(...)` result carries: it names the database, the
        exact request, when it was fetched, and the hash of the bytes that came
        back. Without it a saved result answers "what is this" but not "when
        was this true, and was it the same data I am looking at" -- which is
        the difference between a file and evidence.
        """
        return self._call(
            "save_artifact",
            [
                {
                    "path": path,
                    "filename": filename,
                    "content_type": content_type,
                    "input_version_ids": input_version_ids or [],
                    "producing_cell_id": producing_cell_id,
                    "priority": priority,
                    "source": source,
                    **({"description": description} if description else {}),
                }
            ],
        )

    def view_image(
        self,
        version_id: str | None = None,
        *,
        path: str | None = None,
        crop: Any = None,
    ) -> dict:
        """Show an image (an artifact version or a workspace file).

        It renders a card in the host UI. When the session's model accepts
        images, the image is also attached to this cell's result, so the model
        sees it when the cell finishes; ``crop=[x0, y0, x1, y1]`` narrows that
        to one region (fractions of the width and height when all four are at
        most 1, else pixels of the saved file -- what ``panel_crops`` returns).
        The result's ``model_sees`` says whether the pixels go to the model,
        and ``note`` why not (a text-only model, a per-cell cap).

        A positional file name is taken as ``path``.
        """
        if (
            path is None
            and isinstance(version_id, str)
            and ("/" in version_id or "." in version_id)
        ):
            # Version ids are bare hex/UUID strings; a dot or slash is a file.
            path, version_id = version_id, None
        if isinstance(crop, tuple):
            crop = list(crop)
        return self._call(
            "view_image", [{"version_id": version_id, "path": path, "crop": crop}]
        )

    def artifact_marker(self, version_id: str) -> str:
        """Build a `{{artifact:VID}}` marker literal for a version id.

        Use this to embed a data artifact into a message/prompt handed to a
        delegate; the marker is resolved to the artifact content downstream.
        Constructed at runtime so the marker prefix never appears verbatim in
        source (avoids the kernel's static marker scanner).
        """
        return self._call("artifact_marker", [version_id])

    def frames(
        self,
        *,
        frame_id: str | None = None,
        pattern: str | None = None,
        project_id: str = "default",
        status: str | None = None,
        roots_only: bool = True,
        page: int = 0,
        page_size: int = 50,
        limit: int = 50,
    ) -> Any:
        """Inspect the turn/delegate tree. Three modes:

        - `frame_id=...` -> detail view (cells oldest-first; newest = last page)
        - `pattern=...` -> regex search over frame names + cell code/stdout
        - neither -> browse (roots by default; project_id='all' spans all)
        """
        return self._call(
            "frames",
            [
                {
                    "frame_id": frame_id,
                    "pattern": pattern,
                    "project_id": project_id,
                    "status": status,
                    "roots_only": roots_only,
                    "page": page,
                    "page_size": page_size,
                    "limit": limit,
                }
            ],
        )

    # --- model / identity / capabilities ----------------------------
    def current_model(self) -> str:
        """Resolve the current (expensive, high-reasoning) model id at runtime."""
        return self._call("current_model", [])

    def list_models(self) -> list[dict]:
        """Available model ids. Never hardcode a model id — resolve here."""
        return self._call("list_models", [])

    def capabilities(self) -> dict:
        """Probe host capabilities."""
        return self._call("capabilities", [])

    def get_user_email(self) -> str:
        """Return the user's contact email, or raise (deny-on-failure)."""
        return self._call("get_user_email", [])

    # --- backgrounded cells: peek / interrupt --------------------
    def exec_background(self, code: str, *, origin: str = "agent") -> dict:
        """Launch a long-running cell WITHOUT blocking; returns {exec_id}."""
        return self._call("exec_background", [{"code": code, "origin": origin}])

    def exec_peek(self, exec_id: str) -> dict:
        """Non-blocking read of a backgrounded cell's accumulated stdout."""
        return self._call("exec_peek", [exec_id])

    def exec_wait(self, exec_id: str, timeout: float = 600) -> dict:
        """Block until a backgrounded cell ends or ``timeout`` seconds pass.

        Returns its state and output tail; ``ended_by`` says why the wait
        ended. Prefer the native ``exec_wait`` tool: this call holds the cell.
        """
        return self._call("exec_wait", [{"exec_id": exec_id, "timeout_s": timeout}])

    def exec_interrupt(self, exec_id: str) -> dict:
        """Stop a backgrounded cell (one-shot SIGINT; kernel stays alive)."""
        return self._call("exec_interrupt", [exec_id])

    def exec_list(self) -> list[dict]:
        """Recent backgrounded cells, running and finished, newest first."""
        return self._call("exec_list", [])

    # --- delegation (fan-out) --------------------------------------------
    def delegate(
        self,
        request: Any = None,
        *,
        task: str | None = None,
        name: str | None = None,
        title: str | None = None,
        context: str | None = None,
        output_format: str | None = None,
        constraints: list[str] | str | None = None,
        context_summary: str | None = None,
        output_schema: dict | None = None,
        steps: int | None = None,
        max_steps: int | None = None,
        max_turns: int | None = None,
        permissions: dict[str, str] | None = None,
        capabilities: list[str] | None = None,
        unrestricted: bool | None = None,
        require_artifacts: list[str] | None = None,
        retries: int | None = None,
        inputs: list[str] | None = None,
        wait: bool = True,
    ) -> Any:
        """Spawn sub-agent(s). str/dict -> single; list -> list of results.

        Brief a child in four parts (G-69): `context` (what is known and
        done, exact file paths), `task` (the one thing to do, exact
        commands), `output_format` (fields/files to return and the checks
        that prove them) and `constraints` (what not to do). They reach the
        child under fixed headings; a free-text `request` still works, and a
        fan-out item (dict) may carry its own fields. `title` names the
        child for the user.

        wait=True (default) blocks for the result(s); wait=False returns child
        handle(s) immediately for later host.collect. output_schema
        ({"type": "object", "required": [...]}, with optional "properties"
        giving each field a type and a description) names the fields each
        child's result must carry: the child's brief lists them, a result
        missing one is sent back to the child once, and result["output"]
        then holds them; a child that still omits one is failed.
        require_artifacts names artifact files (exact names or trailing-star
        globs) the child must have produced — missing ones downgrade its
        task_status to at most partial. retries (0-2, clamped; wait=True only)
        re-runs a partial/blocked/failed child with its previous limitations
        appended to the request. inputs (H-77) names working-directory files
        every child must use as given (a script, data): their sha256 is
        recorded before any child starts and checked when each ends; each
        result carries `inputs` (unchanged or not), the child's declared
        `deviations`, and `inputs_check.same_bytes` across the call.

        The answer is the result dict (a list of them for a fan-out), and
        printing it shows one compact row per child (G-71); read fields by
        key, and `.raw` is the full structure.
        """
        return _delegation.wrap(
            self._call(
                "delegate",
                [
                    {
                        "request": request,
                        "task": task,
                        "name": name,
                        "title": title,
                        "context": context,
                        "output_format": output_format,
                        "constraints": constraints,
                        "context_summary": context_summary,
                        "output_schema": output_schema,
                        "steps": steps,
                        "max_steps": max_steps,
                        "max_turns": max_turns,
                        "permissions": permissions,
                        "capabilities": capabilities,
                        "unrestricted": unrestricted,
                        "require_artifacts": require_artifacts,
                        "retries": retries,
                        "inputs": inputs,
                        "wait": wait,
                    }
                ],
            )
        )

    def children(self) -> list[dict]:
        """List this agent's currently-tracked sub-agent children."""
        return self._call("children", [])

    def collect(
        self, child_ids: list[str] | str | None = None, *, timeout: float | None = None
    ) -> Any:
        """Wait for async children and return their latest status snapshots.

        ``child_ids`` names the children to collect. Leave it out, or pass
        None, to collect every direct child: ``host.collect()``. An empty list
        collects none: it returns an empty result at once, without waiting.

        ``timeout`` is the budget for this entire call, not for each child:
        a finite number from 0 through 3600 seconds (booleans are invalid).
        Zero returns immediately. None waits without a deadline, while still
        responding to parent cancellation. Expiry does not stop children.
        """
        if isinstance(child_ids, str):
            child_ids = [child_ids]
        return _delegation.wrap(
            self._call("collect", [{"child_ids": child_ids, "timeout": timeout}])
        )

    def stop_child(self, child_id: str) -> dict:
        """Signal a running child to stop."""
        return self._call("stop_child", [{"child_id": child_id}])

    def send_message(self, child_id: str, message: str) -> dict:
        """Steer a running child by sending it a message (direct parent→child)."""
        return self._call("send_message", [{"child_id": child_id, "message": message}])

    def delegation_stats(self) -> dict:
        """Aggregate stats over this agent's delegation subtree."""
        return self._call("delegation_stats", [])

    # --- structured output ------------------------------------------------
    def submit_output(
        self,
        output: Any,
        completion_bullets: list[str],
        *,
        output_schema: dict | None = None,
        task_status: str | None = None,
        source_files: list | None = None,
        entry_points: list | None = None,
        architecture_summary: str | None = None,
        test_evidence: list | None = None,
    ) -> dict:
        """Submit the task's structured result + human-facing completion bullets.

        completion_bullets must be 1-4 completed-action strings, in the
        conversation's language. English uses past-tense, verb-first wording;
        a bullet in another language (Chinese, Japanese, accented Latin, …) is
        accepted as written. If output_schema is given, `output` is
        validated against it. task_status optionally declares an honest
        machine-readable status (completed|partial|blocked|failed; omitted
        means completed) — a delegated parent reads it instead of parsing
        prose. A validation failure raises RuntimeError inside the cell —
        after any earlier statements in that cell have already run — so the
        model can repair the submission and retry.

        source_files ([{path, sha256?}]), entry_points ([path]),
        architecture_summary (str) and test_evidence ([{command,
        producing_cell_id}]) describe a code deliverable. They are optional for
        an ordinary analysis run and REQUIRED — and verified against the
        filesystem, the artifact store and the recorded cell output — when the
        turn runs in reusable_pipeline or codebase_change mode. There is
        deliberately no field for a test's output text: pass/fail is read off
        the stored stdout of the cell you name, never from what you say it
        printed.
        """
        return self._call(
            "submit_output",
            [
                {
                    "output": output,
                    "completion_bullets": completion_bullets,
                    "output_schema": output_schema,
                    "task_status": task_status,
                    "source_files": source_files,
                    "entry_points": entry_points,
                    "architecture_summary": architecture_summary,
                    "test_evidence": test_evidence,
                }
            ],
        )

    # --- skill retrieval (progressive disclosure) ------------------------
    def search_skills(self, query: str, *, limit: int = 5) -> list[dict]:
        """Retrieve full recipes for skills matching `query` (keyword overlap).

        The system prompt only lists skill names + one-line summaries; call this
        to pull the full doc of relevant skills on demand. Each result has
        {name, origin, description, import, score, doc, sidecar_gate}. Never use
        a skill you have not retrieved here.
        """
        return self._call("search_skills", [{"query": query, "limit": limit}])

    def skill(self, name: str) -> dict:
        """Return one skill's metadata by exact name, without its recipe body."""
        return self.skills.get(name)

    def load_skill(self, name: str) -> dict:
        """Load a skill's full SKILL.md guidance by name (fuzzy). Surfaces a
        'Loading <skill> skill guidance' step. Returns {name, description,
        content, ...}; a skill with kernel.py helpers also carries `import`,
        the line that imports them -- they are not imported for you -- and
        `helpers`, their signatures. Read `content`, then follow it while
        doing the analysis. A slice of the result (``loaded[:3000]``) is that
        slice of `content`."""
        loaded = self._call("load_skill", [name])
        return _SkillGuidance(loaded) if isinstance(loaded, dict) else loaded

    # --- opencode-parity harness tools -----------------------------------
    # A Code-as-Action cell can call these directly; they mirror opencode's
    # bash/read/write/edit/glob/grep/list/webfetch/websearch/todo tools. File
    # ops are confined to your working directory (the session workspace).
    def bash(
        self, command: str, *, timeout: float = 120, workdir: str | None = None
    ) -> dict:
        """Run a shell command INSIDE the kernel process. Returns
        {exit_code, stdout, stderr, workdir}. Networking is available.

        The host executes only python/R cells — shell work happens here in the
        worker, whose cwd is the session workspace and whose PATH already
        carries the active prebuilt env's bin/ (so pip/mafft/iqtree resolve).
        The static shell precheck and the egress fence still apply.
        """
        return self._bash.run(command, timeout=timeout, workdir=workdir)

    def read_file(self, path: str, *, offset: int = 0, limit: int = 2000) -> dict:
        """Read a workspace file (optionally a line window). Returns {content,...}."""
        return self._call(
            "read_file", [{"path": path, "offset": offset, "limit": limit}]
        )

    def write_file(self, path: str, content: str) -> dict:
        """Write (create/overwrite) a workspace file. Captured as an artifact."""
        return self._call("write_file", [{"path": path, "content": content}])

    def edit_file(
        self, path: str, old_string: str, new_string: str, *, replace_all: bool = False
    ) -> dict:
        """Exact-string replace in a workspace file (opencode `edit`)."""
        return self._call(
            "edit_file",
            [
                {
                    "path": path,
                    "old_string": old_string,
                    "new_string": new_string,
                    "replace_all": replace_all,
                }
            ],
        )

    def glob(self, pattern: str, *, path: str | None = None) -> dict:
        """Filename glob within the workspace, e.g. glob('**/*.csv')."""
        return self._call("glob", [{"pattern": pattern, "path": path}])

    def grep(
        self, pattern: str, *, path: str | None = None, include: str | None = None
    ) -> dict:
        """Regex content search within the workspace (opencode `grep`)."""
        return self._call(
            "grep", [{"pattern": pattern, "path": path, "include": include}]
        )

    def list_dir(self, path: str = ".") -> dict:
        """List a workspace directory."""
        return self._call("list_dir", [{"path": path}])

    def project_list_dir(self, path: str = ".") -> dict:
        """List one directory in the project's attached read-only source folder."""
        return self._call("project_list_dir", [{"path": path}])

    def project_read_file(
        self, path: str, *, offset: int = 0, limit: int = 2000
    ) -> dict:
        """Read a bounded text window using a project-relative path."""
        return self._call(
            "project_read_file", [{"path": path, "offset": offset, "limit": limit}]
        )

    def project_glob(self, pattern: str, *, path: str | None = None) -> dict:
        """Find project inputs recursively, e.g. project_glob('**/*.csv')."""
        return self._call("project_glob", [{"pattern": pattern, "path": path}])

    def project_grep(
        self, pattern: str, *, path: str | None = None, include: str | None = None
    ) -> dict:
        """Search text within the attached project folder recursively."""
        return self._call(
            "project_grep", [{"pattern": pattern, "path": path, "include": include}]
        )

    def project_import_file(
        self,
        source_path: str,
        *,
        path: str | None = None,
        max_bytes: int = 256 * 1024 * 1024,
    ) -> dict:
        """Copy one project input for analysis; returns its local path and SHA-256.

        The destination defaults to project-inputs/<source_path>. The source
        stays unchanged. Call in a foreground Cell or as a native action so
        the imported bytes receive their Artifact provenance.
        """
        return self._call(
            "project_import_file",
            [{"source_path": source_path, "path": path, "max_bytes": max_bytes}],
        )

    def materialise_artifact(
        self, version_id: str, *, filename: str | None = None
    ) -> dict:
        """Bring another session's artifact version into this session.

        Use this instead of opening another session's file by path. The file
        arrives as *this* session's Artifact, with a lineage edge back to where
        it came from, so an analysis built on it keeps a resolvable provenance
        even if the source session is later deleted or reverted.

        Same project only. A version in another project raises the same
        `KeyError` an absent one does.
        """
        spec: dict = {"version_id": version_id}
        if filename:
            spec["filename"] = filename
        return self._call("materialise_artifact", [spec])

    def web_fetch(
        self,
        url: str,
        *,
        format: str = "markdown",
        timeout: float = 30,
        max_chars: int = 20000,
        method: str = "GET",
        user_agent: str | None = None,
        offset: int = 0,
        fields: list[str] | None = None,
    ) -> dict:
        """Fetch a URL and return its content as markdown/text/html/json.

        ``fields`` (H-69) picks values out of a JSON answer by path, e.g.
        ``["message.items[].DOI"]``; they come back under ``result["fields"]``.

        ``method="HEAD"`` asks only whether the resource exists and returns
        ``{"exists": True, ...}`` with no content. ``user_agent`` overrides the
        default one, which Crossref and OpenAlex require before they will serve
        their polite pool. Both exist because without them a skill that needed
        either used raw ``urllib``, and such a request is subject to neither the
        egress allowlist nor the SSRF guard.

        A result cut at ``max_chars`` has ``truncated: True``, ``total_chars``,
        ``next_offset`` and a ``note``; pass ``offset=result["next_offset"]``
        to read on.

        A JSON response comes back parsed, whole, under ``result["json"]``
        (up to 2 MB of body); otherwise ``result["json_error"]`` says why not.
        ``content`` is then the body as sent, never re-indented.
        """
        return self._call(
            "web_fetch",
            [
                {
                    "url": url,
                    "format": format,
                    "timeout": timeout,
                    "max_chars": max_chars,
                    "method": method,
                    "user_agent": user_agent,
                    # Omitted at 0, so a default call's wire spec is unchanged.
                    "offset": offset or None,
                    "fields": list(fields) if fields else None,
                }
            ],
        )

    def verify_dois(self, dois: list[str | dict], *, timeout: float = 30) -> dict:
        """Check many DOIs in one call against their registration records.

        Crossref first (up to twenty DOIs per request), then DataCite (one
        request per DOI; title, creators and year, no retraction status) and
        doi.org (one HEAD, redirects not followed) for the DOIs Crossref does
        not hold. Returns
        ``{"results": [...], "count", "registered", "not_registered",
        "unverified", "retracted", ...}`` with one row per DOI, in order:
        ``registered`` (True / False / None = could not be checked),
        ``title``, ``year``, ``journal``, ``type``, ``first_author``,
        ``retraction`` (``none`` / ``retracted`` / ``withdrawn`` /
        ``reinstated`` / ``expression_of_concern`` / ``corrected`` /
        ``unknown``), the dated
        ``updates`` behind it, and ``verified_by``. A DOI that cannot be
        checked has an ``error``; it never fails the batch. At most 100.

        A registered DOI may still be another paper's. Pass a reference as
        ``{"doi", "title", "first_author", "year"}`` (any of the last three)
        to compare it with the record: its row gets ``citation``
        (``matches`` / ``mismatch`` / ``not compared``) and
        ``citation_mismatch`` ([{field, cited, record}], the record's values
        to correct with); the result counts ``mismatched``. Its ``note`` says
        in a sentence how many are registered, for how many of those the
        retraction status was read, and what it was.
        """
        targets = [dois] if isinstance(dois, (str, dict)) else list(dois)
        return self._call("verify_dois", [{"dois": targets, "timeout": timeout}])

    def resolve_doi(self, doi: str, *, timeout: float = 15) -> dict:
        """Where one DOI points: one HEAD to doi.org, redirect not followed (H-65).

        Returns ``{"doi", "registered", "status", "target_url", "target_host",
        "target_access", "note"}``. ``registered`` is True for doi.org's
        redirect (or 2xx), False for its 404, None when it could not be asked.
        ``target_access`` (``allowed`` / ``needs approval`` / ``blocked``) is
        this session's network access to the publisher's host: a blocked
        publisher is not an invalid DOI. Following the redirect yourself
        (``requests.head(..., allow_redirects=True)``) fails at the egress
        boundary for exactly that reason. For many DOIs use ``verify_dois``.
        """
        import re
        import urllib.parse

        text = str(doi or "").strip()
        text = re.sub(r"^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)", "", text, flags=re.I)
        out: dict = {"doi": text, "registered": None, "status": None}
        if not re.match(r"^10\.\d{4,9}/\S+$", text):
            out["error"] = f"not a DOI: {doi!r} (a DOI looks like 10.1234/abc)"
            return out
        url = "https://doi.org/" + urllib.parse.quote(text, safe="/:;._-()")
        try:
            answer = self.web_fetch(url, method="HEAD", timeout=timeout)
        except RuntimeError as error:
            if "host channel closed" in str(error):
                raise
            out["error"] = f"doi.org could not be asked: {error}"
            return out
        status = answer.get("status") if isinstance(answer, dict) else None
        out["status"] = status
        if isinstance(status, int):
            if 200 <= status < 400:
                out["registered"] = True
            elif status == 404:
                out["registered"] = False
                out["note"] = "doi.org has no such DOI: a typo or an invented DOI."
        if isinstance(answer, dict) and answer.get("location"):
            out["target_url"] = answer["location"]
            out["target_host"] = answer.get("location_host")
            out["target_access"] = answer.get("location_access")
            if answer.get("note"):
                out["note"] = answer["note"]
        return out

    def fetch_fulltext(
        self,
        dois: list[str],
        *,
        find: list[str] | None = None,
        summary: bool = False,
        max_chars: int = 200_000,
        timeout: float = 30,
    ) -> dict:
        """The open-access text of up to 20 papers, one row each (H-72).

        The same call as the native ``web_fetch_many`` tool with ``dois``: per
        DOI the Europe PMC / PMC full text, else the bioRxiv / medRxiv JATS,
        else the abstract. Each row of ``result["results"]`` has ``doi``,
        ``text_level`` (``full_text`` / ``abstract`` / ``none``), ``source``,
        ``title``, ``year``, ``journal``, ``sections``, ``chars``, ``excerpt``,
        ``matches`` for the ``find`` terms (count and short quotes), and with
        ``summary=False`` the headed plain ``text`` (up to ``max_chars``; a
        cut text has ``truncated``, ``total_chars`` and ``returned_chars`` and
        ends with a sentence saying so, and ``find`` reads the whole text).
        A DOI with no open-access copy is a row that says what was tried.
        """
        targets = [dois] if isinstance(dois, str) else list(dois)
        return self._call(
            "web_fetch_many",
            [
                {
                    "dois": targets,
                    "find": list(find) if find else None,
                    "summary": bool(summary),
                    "max_chars": max_chars,
                    "timeout": timeout,
                }
            ],
        )

    #: The most URLs one ``web_fetch_many`` call takes.
    WEB_FETCH_MANY_MAX = 50

    def web_fetch_many(
        self,
        urls: list[str],
        *,
        format: str = "markdown",
        timeout: float = 30,
        max_chars: int = 20000,
        user_agent: str | None = None,
    ) -> list[dict]:
        """Fetch several URLs in one cell, in order (G-134).

        Each URL is one ordinary ``host.web_fetch`` call, so each gets the
        same permission, egress and SSRF checks and its own activity card.
        A URL that fails does not stop the rest: its entry is
        ``{"requested_url": url, "error": "..."}``. Every entry carries
        ``requested_url``. At most ``WEB_FETCH_MANY_MAX`` URLs per call.
        """
        targets = [urls] if isinstance(urls, str) else list(urls)
        if len(targets) > self.WEB_FETCH_MANY_MAX:
            raise ValueError(
                f"web_fetch_many takes at most {self.WEB_FETCH_MANY_MAX} URLs per "
                f"call; got {len(targets)}. Call it again for the rest."
            )
        results: list[dict] = []
        for url in targets:
            try:
                result = self.web_fetch(
                    url,
                    format=format,
                    timeout=timeout,
                    max_chars=max_chars,
                    user_agent=user_agent,
                )
            except RuntimeError as error:
                # A lost host channel ends the cell; anything else is this
                # URL's answer. An interrupt is not an Exception and stops it.
                if "host channel closed" in str(error):
                    raise
                results.append({"requested_url": url, "error": str(error)})
                continue
            entry = dict(result) if isinstance(result, dict) else {"result": result}
            entry["requested_url"] = url
            results.append(entry)
        return results

    def web_download(
        self,
        url: str,
        path: str,
        *,
        max_bytes: int | None = None,
        timeout: float = 60,
        user_agent: str | None = None,
    ) -> dict:
        """Download a URL to a workspace file. Returns path/bytes/sha256.

        For content `web_fetch` cannot represent as text -- an archive, a
        compressed dataset, a binary structure file. ``path`` is resolved
        against the session workspace and an escape is refused before the
        request is made, so a rejected path does not even reveal whether the
        URL was reachable.
        """
        spec: dict = {"url": url, "path": path, "timeout": timeout}
        if max_bytes is not None:
            spec["max_bytes"] = max_bytes
        if user_agent:
            spec["user_agent"] = user_agent
        return self._call("web_download", [spec])

    def web_search(
        self, query: str, *, num_results: int = 8, timeout: float = 20
    ) -> dict:
        """Live search: Agent Plan uses Doubao; otherwise fallback engines.

        Returns ``{results: [{title, url, snippet}], source, count}``.
        """
        return self._call(
            "web_search",
            [{"query": query, "num_results": num_results, "timeout": timeout}],
        )

    def remote_gpu_status(self) -> dict:
        """Inspect configured remote GPU hosts and registered services.

        Use this before GPU-only workflows. If a host exists but a service such
        as `fold` or `score_mutations` is missing, delegate provisioning instead
        of reporting that the task is impossible.
        """
        return self._call("remote_gpu_status", [{}])

    def accelerator_status(self) -> dict:
        """Inspect local GPUs and SSH-remote GPU registrations separately.

        Hardware visibility does not imply that a model repository,
        environment, checkpoint, or canary has been admitted.
        """
        return self._call("accelerator_status", [{}])

    def stage_model_asset(
        self,
        source_path: str,
        *,
        asset_name: str | None = None,
        expected_sha256: str | None = None,
    ) -> dict:
        """Import a user-supplied local checkpoint, without admitting it."""
        return self._call(
            "stage_model_asset",
            [
                {
                    "source_path": source_path,
                    "asset_name": asset_name,
                    "expected_sha256": expected_sha256,
                }
            ],
        )

    def register_remote_capability(
        self,
        alias: str,
        capability: str,
        *,
        script: str = "",
        engine: str = "",
        invoke: str = "",
        markers: dict | None = None,
        notes: str = "",
        probe: dict[str, str] | None = None,
        verify_command: str = "",
    ) -> dict:
        """Register a verified remote GPU service on an SSH host.

        Prefer a structured probe::

            {"kind": "path_exists", "path": "/opt/service/run.sh"}
            {"kind": "executable_exists", "binary": "service-cli"}

        Paths are probed literally (quoted; no remote ``~``/``$VAR``
        expansion), so pass absolute paths. Providing both ``probe`` and the
        legacy ``verify_command`` is an error. With neither, ``script`` becomes
        a ``path_exists`` probe; ``verify_command`` — accepted only as exactly
        ``test -e <path>`` or ``which <binary>`` — takes precedence over
        ``script`` for verification. The registry is updated only after the
        probe exits 0.
        """
        return self._call(
            "register_remote_capability",
            [
                {
                    "alias": alias,
                    "capability": capability,
                    "script": script,
                    "engine": engine,
                    "invoke": invoke,
                    "markers": markers or {},
                    "notes": notes,
                    "probe": probe,
                    "verify_command": verify_command,
                }
            ],
        )

    def fold(
        self,
        sequence: str,
        *,
        name: str = "protein",
        gpu: int | str = 0,
        cycle: int | str = 10,
        step: int | str = 40,
    ) -> dict:
        """Predict a protein structure using the registered remote folding service.

        The sequence must contain only the 20 standard amino acids, up to
        1200 residues. Only case and whitespace are normalized; invalid
        residues and FASTA headers are rejected before contacting the host.
        GPU is a nonnegative integer; cycle and step are positive integers.
        Losslessly parsed integer strings are accepted; booleans and
        fractional or non-finite values are rejected.

        Returns {ok, pdb, plddt_csv, confidence, mean_plddt, ptm, length,
        engine, host, remote_dir, ...} only after zero remote exit and validated
        output. Metadata absent from the response or registry remains None.
        Save result["pdb"] with host.write_file(...) for the structure viewer.
        The service wrapper's pLDDT CSV uses chain,resid,resname,plddt.

        A service error raises RuntimeError through Host RPC. Report failure
        honestly; do not replace a failed prediction with synthetic geometry.
        Structural validation does not establish prediction accuracy.
        """
        return self._call(
            "fold",
            [
                {
                    "sequence": sequence,
                    "name": name,
                    "gpu": gpu,
                    "cycle": cycle,
                    "step": step,
                }
            ],
        )

    def score_mutations(
        self,
        sequence: str,
        *,
        name: str = "protein",
        positions: list | tuple | str | None = None,
        gpu: int | str = 0,
    ) -> dict:
        """Score single substitutions using the registered remote model service.

        Accepts up to 1024 standard amino acids, normalizing case and whitespace
        only. Positions may be an integer list, tuple or comma-separated integer
        string; they are 1-based and must lie within the sequence. None retains
        the service's all-position behavior. GPU must be a nonnegative integer.
        Losslessly parsed integer strings are accepted; booleans, fractions
        and non-finite numeric values are rejected.

        Returns {ok, scores_csv, summary, mean_score, top5, model, host} after
        validating the remote exit and results. scores_csv preserves either
        mutation,score or position,wt,mut,mutation,esm_score. Every mutation
        must match the input wild-type residue and requested position and have
        a finite score. Every requested position needs at least one row;
        optional top5 entries must match the CSV. With no declared aggregate
        statistic rule, mean_score is None; summary.mean_score is None when
        present and stays omitted when absent. Interpret scores
        using the actual service method; missing metadata is not inferred.

        Service failures raise RuntimeError through Host RPC. Report them
        honestly; do not fabricate scores or substitute an unrelated method.
        """
        return self._call(
            "score_mutations",
            [{"sequence": sequence, "name": name, "positions": positions, "gpu": gpu}],
        )

    def request_network_access(self, domain: str, *, reason: str | None = None) -> dict:
        """Ask the user to widen the outbound domain allowlist.

        When OPENAI4S_EGRESS=allowlist, host.web_fetch / host.bash to a domain
        outside the science / package-index / data-repo allowlist return a proxy
        403. Call this to request approval for `domain`; it routes through the
        permission broker, so the USER decides — you cannot widen it yourself.
        On approval the domain is added to the allowlist and the fetch/bash can be
        retried. Pass a short `reason` so the approval prompt has context."""
        return self._call(
            "request_network_access", [{"domain": domain, "reason": reason}]
        )

    def todo_write(self, todos: list[dict]) -> dict:
        """Set the session task list. Each todo = {content, status, priority, id}
        with status ∈ pending|in_progress|completed|cancelled."""
        return self._call("todo_write", [{"todos": todos}])

    def todo_read(self) -> dict:
        """Read the current session task list."""
        return self._call("todo_read", [])

    def plan_update(
        self,
        step_id: str,
        status: str,
        note: str | None = None,
        *,
        result: str | None = None,
    ) -> dict:
        """Tick a step of the APPROVED plan on the review card, live. Call this
        during auto-execution: `host.plan_update("s1", "in_progress")` when you
        start a step and `host.plan_update("s1", "completed", result="...")`
        once its deliverables exist, with a one-line result (the key numbers
        or finding) shown under the step.
        status ∈ pending|in_progress|completed|failed|skipped.
        """
        return self._call(
            "plan_update",
            [{"step_id": step_id, "status": status, "note": note, "result": result}],
        )

    def plan_read(self) -> dict:
        """Read the current session's approved plan (steps + live status)."""
        return self._call("plan_read", [])

    def review_status(self) -> dict:
        """Read evidence-review configuration and recent bounded verdicts."""
        return self._call("review_status", [])

    def remember(self, content: str, *, block: str = "general") -> dict:
        """Persist a durable fact the daemon re-injects into future sessions
        (takes effect when Memory is enabled in Settings → Memory)."""
        return self._call("remember", [{"content": content, "block": block}])


def build_host(
    host_call: Callable[[str, list], Any],
    mode: str = "repl",
    *,
    bash_authorizer: Callable[[str, list], Any] | None = None,
    generation: str | None = None,
) -> _Host:
    """Assemble the host.* facade for a kernel.

    `generation` is the worker's `authorization_generation`, which
    `host.bash` binds its one-shot token to. A local worker gets it from
    `OPENAI4S_KERNEL_GENERATION`; a remote one has no such environment and
    receives it on the handshake response instead, so it must be passed in
    *here* -- the BashExecutor reads its fallback once, at construction, and
    a value supplied afterwards would arrive too late.

    capability gate = splice trimming, not a runtime if-check. The `repl`
    (control-plane) kernel is spliced with the full OPENAI4S surface; the analysis
    kernel (`python`/`R`) gets only the ANALYSIS subset. We model openai4s's
    string-concatenation splice by making the control-plane symbols genuinely
    absent on the analysis host — `host.frames` / `host.query` / `host.delegate`
    etc. raise a real AttributeError and `hasattr(host,...)` is False, never a
    runtime "not allowed" error. Data reaches the analysis kernel via
    ./handoff/*.json instead of host.query/host.frames.
    """
    if mode == "repl":
        return _Host(host_call, bash_authorizer=bash_authorizer, generation=generation)
    if mode in ("python", "analysis", "r", "R"):
        return _Host(
            host_call,
            denied=_ANALYSIS_DENY,
            bash_authorizer=bash_authorizer,
            generation=generation,
        )
    raise ValueError(f"build_host: unknown kernel mode {mode!r}")
