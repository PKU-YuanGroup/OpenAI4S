"""Compatibility contract for backend modules that will become facades.

The refactor may move implementations into packages such as ``openai4s.host``
or ``openai4s.storage``.  Code in this repository already imports the legacy
module paths below, so those paths must remain small forwarding facades during
the migration.

This test deliberately does *not* inspect ``obj.__module__``, source files, or
class internals.  A facade export may therefore forward to any new
implementation.  The AST scan has two purposes:

* make the currently consumed public surface explicit; and
* reject new dependencies on undeclared legacy-module internals.

The small ``LEGACY_INTERNAL_IMPORT_DEBT`` allowlist records existing private
cross-module imports.  It is an upper bound, not a required surface, so entries
may disappear as consumers migrate without making those internals permanent.
"""

from __future__ import annotations

import ast
import importlib
import importlib.util
from collections import defaultdict
from pathlib import Path

_REPO = Path(__file__).resolve().parents[1]
_MODULE_REFERENCE = "<module>"

# Public names currently consumed by the project's own Python sources.  Keep
# these names importable from the old path even when their implementations move.
FACADE_EXPORTS: dict[str, frozenset[str]] = {
    "openai4s.host_dispatch": frozenset(
        # `step_view`: the chat's step-card wording of a Host call, which the
        # Action Timeline reuses so both name a call alike (VIEW-1).
        # `delegate_child_view`: the step card's bounded view of one child
        # result, which the sub-agent's own page reuses so both describe a
        # child alike (H-74).
        {"HostDispatcher", "build_dispatcher", "delegate_child_view", "step_view"}
    ),
    # `open_store`: the already-open singleton for a path, or None -- for
    # passive Diagnostics reads that must never open or migrate a Store (SET-3).
    "openai4s.store": frozenset(
        {"SECRET_ARG_HOST_CALLS", "Store", "get_store", "open_store"}
    ),
    "openai4s.llm": frozenset(
        {
            "ARK_PLAN_MODELS",
            "LLMError",
            "PROVIDERS",
            "chat",
            "get_model_capabilities",
            # The failed turn's cause, as one of a closed set (no credential,
            # rejected key, quota, unknown model, unreachable). The gateway
            # sends it with the event so the page can say what to fix instead
            # of "the LLM call failed"; classifying there from the exception's
            # text would be a second, drifting copy of the client's own rules.
            "llm_error_kind",
            "llm_failure_code",
            "provider_specs",
            "supports_vision",
            # The triple-aware sibling. `supports_vision` answers for the
            # provider's default model at its default endpoint, which is not
            # what a configured session sends; the gateway's pre-flight has to
            # ask about the exact provider+endpoint+model a call would use.
            "supports_vision_for",
        }
    ),
    "openai4s.webtools": frozenset(
        {
            "NetworkDisabled",
            # The text window and "where it stopped, how to read on" note a
            # truncated page carries. The Ollama fetch path returns the same
            # window as the direct fetch, so both call this one helper (CLI-3).
            "content_window",
            # Both refusals are part of the public surface because the control
            # tools have to catch them by name: the Host's soft-fail contract
            # turns a single-key {"error": ...} into a RuntimeError the cell can
            # handle, and a traceback escaping the dispatcher is not that.
            "ResponseTooLarge",
            "SSRFBlocked",
            # The updater's JSON read. It is surface rather than debt for the
            # same reason `guard_url` below is: the alternative was a module
            # under `openai4s/update/` opening its own connection, and
            # `tests/test_egress_surface.py` freezes the set of modules allowed
            # to do that at thirteen. `_open_http_response` is also the only
            # path in the tree that follows a redirect manually and re-applies
            # the egress allowlist and the SSRF guard on every hop, which both
            # of the updater's sources need because both redirect.
            "fetch_json",
            # The SSRF check itself, not just the exception it raises. Two
            # subsystems apply it now: `_http_get` per redirect hop, and the
            # managed-endpoint readiness probe, whose target URL is
            # agent-supplied. A guard two subsystems depend on is surface; the
            # alternative was `host/endpoints.py` reaching for `_guard_url`
            # across a package boundary, which this test refused.
            "guard_url",
            # R9-REV-1: what a caller of `guard_url` dials with. The guard
            # hands back the addresses it checked, and a caller that opens the
            # URL with a client of its own must dial those: the endpoint probe
            # builds a urllib opener (`pinned_handlers`), the HTTP MCP
            # connector a deadline connection that asks for address rows
            # (`pinned_records`). Without them each client resolved the name a
            # second time and dialled that answer unchecked.
            "pinned_handlers",
            "pinned_records",
            # G-94: the Host adds a key saved on Settings -> Credentials to a
            # fetch addressed to exactly that key's API host, per redirect hop,
            # inside `_open_guarded_response`. The context manager is how the
            # dispatcher says which keys apply without the key ever being a
            # `web_fetch` argument a cell could see or pass.
            "bound_headers",
            # R9-CARD-1: the URL a fetch asks for first, as the tools read
            # what a cell wrote. The approval card is asked about the host in
            # it; read with a rule of the card's own, a host written before
            # ``://`` was requested with no card.
            "first_request",
            # R9-CARD-2: the refusal the tools give a URL for the way it is
            # written, raised for whoever asks a user about a call first.
            "refuse_as_written",
            # R9-RULE-1: the text a rule for a fetch or a download is asked
            # about, read once for the two tools, the gate and the step
            # titles: the host the request goes to, not the URL as typed.
            "rule_target",
            # R9-RULE-3: what a deny or an ask for one is asked about besides
            # that: the host with the ``www.`` the request names, and the
            # text every release asked by. An allow is asked about neither.
            "also_asked",
            "network_allowed",
            # Shared transfer preflight and cancellation are consumed by both
            # the URL downloader and the exact dataset importer.
            "validate_download_expectation",
            "check_download_cancelled",
            "web_download",
            "web_fetch",
            # One HEAD through the same network switch, egress allowlist, SSRF
            # guard and trust store as a fetch. `openai4s doctor --network`
            # asks each science host through it, so "reachable" there means
            # reachable for the agent, not for a second connection path.
            "web_probe",
            "web_search",
            # The engine ids `web_search(engines=...)` accepts, in default
            # order. `search_settings.py` stores the user's order of exactly
            # these ids; a second copy of the list there would drift.
            "SEARCH_ENGINES",
            "AVAILABLE_SEARCH_ENGINES",
        }
    ),
    "openai4s.mcp_client": frozenset(
        {
            "disconnect_if_initialized",
            "manager",
            # Operator lab discovery shares the bounded transport and filtered
            # environment through public operations, not connection internals.
            "connector_environment",
            "list_stdio_tools",
        }
    ),
    "openai4s.permissions": frozenset(
        {"PermissionBroker", "broker", "guardian_denial_history"}
    ),
    "openai4s.egress": frozenset(
        {
            "EGRESS_BOUNDARY_UNAVAILABLE",
            "EGRESS_CATEGORY_IDS",
            "EGRESS_GROUPS",
            "EGRESS_MODES",
            "EgressBlocked",
            "EgressBoundaryUnavailable",
            # G-87: the domain card for a host outside the enabled categories.
            "ask_host_for_call",
            "ask_refusal",
            # R9-CARD-2: a call whose URL no request is made for is refused
            # before that card, or the tool's own, is raised.
            "unsent_for_call",
            # R1-NET-3: a redirect hop is decided by that same rule.
            "ASK_TOOLS",
            "check_redirect_hop",
            "hop_access",
            "redirect_hops_decided_by",
            # R1-NET-5: the Network page lists and revokes process-wide grants.
            "grant_records",
            "revoke_domain",
            # R1-NET-13: the proxy asks about an address for the session it serves.
            "address_granted",
            # R2-16: the Network page tells a rule that names a host from a glob.
            "rule_names_host",
            # R2-17: a deleted session takes its grants with it.
            "forget_session",
            # R3-NET-3: one session's grant is revoked for that session alone.
            "revoke_session_grant",
            # R3-NET-6: a network rule is stored under the host it names.
            "rule_pattern",
            # R7-REV-6: a deny or an ask keeps a character class as typed.
            "deny_rule_pattern",
            # R9-REV-5: the gate reads a deny or an ask each way it may be meant.
            "deny_readings",
            # R9-REV-3: and is asked about a host in each spelling of its name.
            "asked_readings",
            # R3-NET-8: the Network page says when a deny closes a listed grant.
            "closed_by_deny",
            # R4-LEAD-2: the Network page leaves out a rule no request can match.
            "rule_matches_nothing",
            # Item 14: and the Store refuses to save one, a deny as the gate
            # reads a deny.
            "deny_matches_nothing",
            # Item 9: migration 52 rewrites a kept deny or ask only where it
            # matches no less, and an ask only where no allow may outrank it.
            "deny_reads_no_less",
            "may_both_match",
            # Owner decision 9: and keeps an allow it would store as a glob
            # with no text of a name in it, and compares an allow with the
            # names an ask is asked about in IDNA 2008.
            "names_no_part_of_a_name",
            "idna_spellings",
            # Owner decision 9, after a fourth review: and its report reads a
            # rule's text in the spelling the save path reads it in.
            "spelled_in_ascii",
            # R7-REV-1: a fetch is sent only to the host the rules read in its URL.
            "reads_as",
            # R7-LEAD-6: a host written as numbers is asked about by nobody.
            "numbers_for_an_address",
            # R10-REV-1: nor is a host longer than a name can be.
            "LONGEST_HOST_NAME",
            # Nor one whose authority holds a backslash (every guard refuses it).
            "backslash_in_authority",
            # G-88: the Network page's runtime settings.
            "attach_settings_store",
            "blocked_error",
            "blocked_message",
            "boundary_refusal_decision",
            "category_state",
            "cell_admission_refusal",
            "check_url",
            "command_domains",
            "domain_allowed",
            "domain_in_allowlist",
            "domain_of",
            "egress_mode",
            "egress_mode_state",
            "env_egress_mode",
            "grant_domain",
            "granted_domains",
            "is_boundary_refusal",
            "parse_egress_mode",
            "scan_command",
            "set_category_enabled",
            "set_stored_egress_mode",
            "settings_store",
        }
    ),
    # `--auto`'s two composition entry points, and the `--allow-test-command`
    # validator `cmd_run` applies before a rule exists. Public surface of the
    # CLI composition module, not internals reached across a boundary, so they
    # belong here rather than in the private-debt allowlist below.
    "openai4s.agent.loop": frozenset(
        {
            "Agent",
            "run_task",
            "allowed_test_command_error",
            "enable_auto_run_environment",
            "review_cli_result",
        }
    ),
    "openai4s.server.gateway": frozenset(
        {"build_app_server", "run_server", "serve_app"}
    ),
}

# Existing boundary violations.  Do not add to this list: move the consumer to
# a public facade instead.  These symbols are intentionally *not* checked as
# stable exports, so the refactor is free to remove them with their consumers.
LEGACY_INTERNAL_IMPORT_DEBT: dict[str, frozenset[str]] = {
    "openai4s.agent.loop": frozenset({"SYSTEM_PROMPT", "_format_observation"}),
}

# Tests are consumers of the public API but often import private helpers in
# order to characterize them.  Scan production packages and the deterministic
# harness, not tests themselves, so a unit-test fixture cannot accidentally
# enlarge the compatibility facade.
_SOURCE_ROOTS = (
    "openai4s",
    "openai4s_compute_provider",
    "openai4s_worker_runtime",
    "harness",
)
_FACADE_MODULES = frozenset(FACADE_EXPORTS)


def _module_name(path: Path) -> str:
    parts = list(path.relative_to(_REPO).with_suffix("").parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def _resolve_from(node: ast.ImportFrom, current: str, path: Path) -> str:
    if node.level == 0:
        return node.module or ""
    package = current if path.name == "__init__.py" else current.rpartition(".")[0]
    return importlib.util.resolve_name("." * node.level + (node.module or ""), package)


def _dotted_name(node: ast.AST) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        base = _dotted_name(node.value)
        return f"{base}.{node.attr}" if base else None
    return None


def _literal_import_module(node: ast.AST) -> str | None:
    """Recognize ``importlib.import_module("openai4s...")`` in the harness."""
    if not isinstance(node, ast.Call) or not node.args:
        return None
    if not isinstance(node.func, ast.Attribute) or node.func.attr != "import_module":
        return None
    first = node.args[0]
    if not isinstance(first, ast.Constant) or not isinstance(first.value, str):
        return None
    return first.value if first.value in _FACADE_MODULES else None


def _scan_backend_imports() -> (
    tuple[dict[str, set[str]], dict[tuple[str, str], list[str]]]
):
    observed: dict[str, set[str]] = defaultdict(set)
    locations: dict[tuple[str, str], list[str]] = defaultdict(list)

    def record(module: str, name: str, path: Path, line: int) -> None:
        observed[module].add(name)
        locations[(module, name)].append(f"{path.relative_to(_REPO).as_posix()}:{line}")

    for root_name in _SOURCE_ROOTS:
        root = _REPO / root_name
        if not root.exists():
            continue
        for path in root.rglob("*.py"):
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            current = _module_name(path)
            module_aliases: dict[str, str] = {}

            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom):
                    base = _resolve_from(node, current, path)
                    if base in _FACADE_MODULES:
                        for alias in node.names:
                            record(base, alias.name, path, node.lineno)
                    for alias in node.names:
                        imported = f"{base}.{alias.name}" if base else alias.name
                        if imported in _FACADE_MODULES:
                            record(imported, _MODULE_REFERENCE, path, node.lineno)
                            module_aliases[alias.asname or alias.name] = imported
                elif isinstance(node, ast.Import):
                    for alias in node.names:
                        if alias.name not in _FACADE_MODULES:
                            continue
                        record(alias.name, _MODULE_REFERENCE, path, node.lineno)
                        # ``import a.b`` binds ``a``; an explicit alias binds the
                        # whole module.  Fully-qualified attribute uses are also
                        # recognized in the second pass below.
                        if alias.asname:
                            module_aliases[alias.asname] = alias.name
                else:
                    imported = _literal_import_module(node)
                    if imported is not None:
                        record(imported, _MODULE_REFERENCE, path, node.lineno)

            # Track aliases assigned from literal importlib.import_module calls.
            for node in ast.walk(tree):
                if not isinstance(node, (ast.Assign, ast.AnnAssign)):
                    continue
                imported = _literal_import_module(node.value)
                if imported is None:
                    continue
                targets = (
                    node.targets if isinstance(node, ast.Assign) else [node.target]
                )
                for target in targets:
                    if isinstance(target, ast.Name):
                        module_aliases[target.id] = imported

            # ``from openai4s import egress`` and the harness' literal dynamic
            # imports consume attributes through a module alias.
            for node in ast.walk(tree):
                if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
                    module = module_aliases.get(node.value.id)
                    if module is not None:
                        record(module, node.attr, path, node.lineno)

                dotted = _dotted_name(node) if isinstance(node, ast.Attribute) else None
                if dotted is None:
                    continue
                for module in _FACADE_MODULES:
                    prefix = module + "."
                    if dotted.startswith(prefix):
                        name = dotted[len(prefix) :].split(".", 1)[0]
                        record(module, name, path, node.lineno)

    return dict(observed), dict(locations)


def test_backend_imports_only_use_declared_facade_surface():
    observed, locations = _scan_backend_imports()
    unexpected: list[str] = []
    for module, names in sorted(observed.items()):
        allowed = (
            FACADE_EXPORTS[module]
            | LEGACY_INTERNAL_IMPORT_DEBT.get(module, frozenset())
            | {_MODULE_REFERENCE}
        )
        for name in sorted(names - allowed):
            refs = ", ".join(sorted(set(locations[(module, name)])))
            unexpected.append(f"{module}.{name} imported at {refs}")

    assert not unexpected, (
        "New imports from a legacy backend module must go through a declared "
        "public facade (or migrate to the new package); do not grow the private "
        "debt allowlist:\n" + "\n".join(unexpected)
    )


def test_backend_facade_exports_remain_importable():
    missing: list[str] = []
    for module_name, exports in sorted(FACADE_EXPORTS.items()):
        module = importlib.import_module(module_name)
        for name in sorted(exports):
            if not hasattr(module, name):
                missing.append(f"{module_name}.{name}")

    assert not missing, (
        "Backend compatibility facades may forward to new implementations, but "
        "must keep these currently consumed exports importable:\n" + "\n".join(missing)
    )
