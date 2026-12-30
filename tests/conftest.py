"""Pytest fixtures + path setup for the openai4s test suite."""

import atexit
import copy
import functools
import os
import re
import shutil
import sys
import tempfile
import traceback
from pathlib import Path

import pytest

# The repository's ignored .env belongs to the running app, never to offline
# tests — but ``openai4s.config`` loads it into os.environ the moment any test
# imports it. Refusing the load outright is what makes the suite hermetic: a
# developer's real OPENAI4S_ARK_BASE_URL / OPENAI4S_LLM_MODEL turned three
# model-catalog contracts red, and definition-time defaults such as
# OPENAI4S_LLM_MAX_TOKENS are frozen at import, where no fixture can reach a
# leaked value afterwards.
os.environ["OPENAI4S_SKIP_DOTENV"] = "1"

# Shell-exported config leaks exactly the same way the .env did, so drop every
# endpoint/model/key variable ``LLMConfig.__post_init__`` consults before the
# fakes below re-pin the ones the suite needs. The pattern spans the
# per-provider names (OPENAI4S_ARK_MODEL, OPENAI4S_CLAUDE_BASE_URL, ...) and
# the whole generic OPENAI4S_LLM_* family.
_LLM_ENV_LEAK = re.compile(
    r"^OPENAI4S_(?:LLM_[A-Z0-9_]+|[A-Z0-9_]*(?:BASE_URL|MODEL|API_KEY))$"
)
# The experimental judgment layer is the same class of input as the rollout
# flags below: opt-in, default-off, and read fresh on every Config. A developer
# who exported the master switch to try it locally must not have the offline
# suite quietly exercise the enabled path. `OPENAI4S_JUDGMENT_MODEL` and
# `OPENAI4S_TYPESAFE_API_KEY` are already covered by `_LLM_ENV_LEAK` above
# (`*MODEL` / `*API_KEY`), which is why live judgment tests read their key from
# `OPENAI4S_JUDGMENT_LIVE_KEY` instead -- the suite must never see a real one.
# The fake endpoint is here for a different reason: a leftover value would
# point every test at whatever is (or is not) listening on that port.
_JUDGMENT_ENV_LEAK = (
    "OPENAI4S_EXPERIMENTAL_JUDGMENT",
    "OPENAI4S_JUDGMENT_SKILL_SUGGEST",
    "OPENAI4S_JUDGMENT_LITERATURE",
    "OPENAI4S_JUDGMENT_TEXT_FEATURES",
    "OPENAI4S_JUDGMENT_SAFETY_SHADOW",
    "OPENAI4S_JUDGMENT_TASK_MODE_SHADOW",
    "OPENAI4S_JUDGMENT_PROVIDER",
    "OPENAI4S_JUDGMENT_TIMEOUT_S",
    "OPENAI4S_JUDGMENT_FAKE_ENDPOINT",
)
_ROADMAP_ENV_LEAK = (
    "OPENAI4S_STAGE1_TRUSTED_DELIVERY",
    "OPENAI4S_STAGE2_AUTO_RUN_STORAGE",
    "OPENAI4S_STAGE3_SCIENTIFIC_REVIEW_SHADOW",
    "OPENAI4S_STAGE4_REVIEW_COMPLETION_GATE",
    "OPENAI4S_STAGE5_AUTO_REPAIR",
    "OPENAI4S_STAGE6_GUARDIAN_SHADOW",
    "OPENAI4S_STAGE7_GUARDIAN_ENFORCEMENT",
    "OPENAI4S_STAGE8_LIVE_NOTEBOOK_LINEAGE",
    "OPENAI4S_STAGE9_ARTIFACT_WORKBENCH",
    "OPENAI4S_STAGE10_SCIENTIFIC_CONNECTORS",
    "OPENAI4S_STAGE11_DURABLE_REMOTE_COMPUTE",
    "OPENAI4S_STAGE12_AUTO_MODE_GA",
)
for _name in [n for n in os.environ if _LLM_ENV_LEAK.match(n)]:
    del os.environ[_name]
for _name in _ROADMAP_ENV_LEAK:
    os.environ.pop(_name, None)
# `scripts/release_pipeline.Pipeline` defaults its workflow run id from the
# runner's GITHUB_RUN_ID and now compares it against every build receipt. On
# an Actions runner that variable is the real run, the fixtures record 7100,
# and every release test refused its own receipts -- green on a laptop, red
# only in CI. A test that wants the runner's id sets it explicitly.
os.environ.pop("GITHUB_RUN_ID", None)

# The non-LLM definition-time defaults leak the same way and are frozen at the
# same moment: ``Config``'s field defaults read these at class definition, so
# a developer's `export OPENAI4S_PORT=9760` (the documented second-daemon
# setup) or a stray OPENAI4S_RECORD_TAPE=1 silently reshapes every test in the
# session with no fixture able to undo it.
for _name in (
    "OPENAI4S_HOST",
    "OPENAI4S_PORT",
    "OPENAI4S_MAX_TURNS",
    "OPENAI4S_EXPLORE_MAX_TURNS",
    "OPENAI4S_CONTEXT_WINDOW",
    "OPENAI4S_COMPACTION_TRIGGER_RATIO",
    "OPENAI4S_RECORD_TAPE",
    # Team-server posture. `Config` reads both on *every* construction
    # (`_env_flag("OPENAI4S_TEAM_MODE")`, `_data_roots()`), and
    # docs/team-server.md tells operators to export them — so the developer
    # most likely to have them set is the one running this suite. Measured
    # rather than assumed: a green subset produced 11 failures in
    # tests/test_gateway.py under OPENAI4S_TEAM_MODE=1 (token gate,
    # DNS-rebind, WS upgrade, error envelopes), and OPENAI4S_DATA_ROOTS
    # turned test_team_files.py's unconfigured-roots shape from 404 into
    # 200. Neither is matched by the `_LLM_ENV_LEAK` regex above, which
    # wants a MODEL/BASE_URL/API_KEY suffix — `MODE` is not `MODEL`.
    "OPENAI4S_TEAM_MODE",
    "OPENAI4S_DATA_ROOTS",
    "OPENAI4S_TRUSTED_PROXY_ORIGINS",
    # G-10: an exported base path would move every gateway route under it.
    "OPENAI4S_BASE_PATH",
    # The worker listener, for the same reason: an exported value would
    # start a real socket in tests that assert the feature is off.
    "OPENAI4S_WORKER_LISTEN",
    "OPENAI4S_WORKER_CONNECT",
    "OPENAI4S_WORKER_ADVERTISE",
    "OPENAI4S_RECONCILE_INTERVAL",
    # SPA-shell escape hatch. Read at request time by gateway._serve_index;
    # a leftover OPENAI4S_WEBUI=legacy would serve webui/index.html (or 404
    # in fixtures that planted only dist/).
    "OPENAI4S_WEBUI",
    "OPENAI4S_WEBUI_NEXT",
):
    os.environ.pop(_name, None)

# These must exist before any test module imports ``openai4s.config`` because
# several dataclass defaults are resolved at module/class definition time.
os.environ["OPENAI4S_LLM_PROVIDER"] = "deepseek"
os.environ["OPENAI4S_DEEPSEEK_API_KEY"] = "test-key"
os.environ["OPENAI4S_LLM_API_KEY"] = "test-key"
os.environ["OPENAI4S_UNATTENDED_APPROVAL"] = "deny"
os.environ["OPENAI4S_NOTEBOOK_REPL"] = "0"
os.environ["OPENAI4S_ALLOW_PRIVATE_FETCH"] = "0"
os.environ["OPENAI4S_ALLOW_FAKE_IP_DNS"] = "0"
# G-87 made the category allowlist (`ask`) the product default. The suite was
# written against `off`, so it pins `off` and tests of the new default set or
# delete the variable themselves; the meaning of every other test is unchanged.
os.environ["OPENAI4S_EGRESS"] = "off"
# G-125 turned automatic memory capture on: after a completed turn it makes
# one extra model call. Scripted models answer in order, so the suite pins it
# off; tests of capture delete the variable themselves.
os.environ["OPENAI4S_MEMORY_AUTO_CAPTURE"] = "0"
# G-102 made auto-review the product default: every completed Web turn would
# make a reviewer model call, which offline means a request to the fake
# provider. The suite pins the old default; tests of the new one delete it.
os.environ["OPENAI4S_AUTO_REVIEW_DEFAULT"] = "off"
# G-16 added `POST /environments/provision`, which starts a real conda build.
# Anything in the suite that drives the whole route surface reached it and
# downloaded gigabytes into the developer's package cache. The suite turns
# daemon-started builds off; tests of the route turn them back on around an
# injected runner.
os.environ["OPENAI4S_ENV_PROVISION"] = "off"
# Keep the suite out of the developer's real login keychain, for the same
# reason ~/.openai4s is redirected below. Left on `auto`, every Store that
# touched a credential would write to it — and the broker's resolution
# self-test would round-trip through it on top. Tests that mean to exercise a
# keychain backend construct it explicitly.
os.environ["OPENAI4S_SECRET_STORE"] = "plaintext"
# The Volcengine bridge resolves `arkcli` from PATH when no path is configured,
# and the response-contract sweep drives the /volcengine/* routes against the
# real service. On a machine that installed the CLI (the startup guide's own
# advice), the "offline" suite would spawn real arkcli subprocesses — including
# `auth login --no-browser`, a live SSO round trip — and a schema capture would
# freeze that machine's account state into docs/response-schemas.json. Pinning
# the configured path to a nonexistent sentinel makes executable() resolve to
# "" everywhere, so every test and capture records the deterministic
# "not installed" projection. Tests that exercise the bridge inject their own
# executable or runner explicitly.
os.environ["OPENAI4S_ARKCLI_PATH"] = "/nonexistent/openai4s-offline-arkcli"
# A session builds its ComputeManager on the first compute route or call, and
# every ComputeManager resolves the BYOC owner tag. The tag now lives under the
# data dir, which the fixture below redirects per test. Resolution still falls
# back to the pre-move `~/.openai4s/install-id` to keep an existing install's
# id, and that is the developer's real one. A module- or session-scoped fixture
# also builds its runner before the redirect. Pinning the id keeps both off the
# real home. Tests of the resolution itself delete it.
os.environ["OPENAI4S_INSTALL_ID"] = "offline-suite-install-id"
# Nothing in the offline suite may reach the real telemetry endpoint, for the
# same reason the share relay is cleared below — and this one is not
# hypothetical. A benchmark case granted consent to itself, sealed a payload
# under that just-minted identity and called `sender.send`, so every refusal in
# `_send_locked` passed and `uv run pytest` really POSTed a fresh install id to
# log.openai4s.org from every developer machine and CI runner.
#
# Belt to the braces: the two live-send paths are fixed at their source (the
# benchmark step takes a recording transport, and the overflow test stubs its
# opener like every sibling), so this is what catches the *next* one rather
# than what rescues those.
#
# Loopback rather than an unroutable name: `endpoint()` must still return a
# *valid* https URL so its own validation keeps running normally and the
# transmission tests still exercise a send, and 127.0.0.1 means no DNS query
# either — the sender's docstring counts a lookup of the real host as egress in
# itself. Port 1 needs root to bind, so nothing can be listening. A test that
# means to assert the built-in default clears this var explicitly.
os.environ["OPENAI4S_TELEMETRY_ENDPOINT"] = "https://127.0.0.1:1/v1/events"
# The updater's release sources are pinned off for the whole suite. This is a
# mechanism, not a convenience: `openai4s.update.discovery.check` short-circuits
# on this variable before it reads its cache and before it resolves its source,
# so no test and no response-shape capture can reach pypi.org or github.com by
# accident. It is deliberately belt-and-braces with the offline posture above --
# the check is an *explicit user action* that networking is allowed to perform,
# so nothing else in the suite would stop it.
os.environ["OPENAI4S_UPDATE_SOURCE"] = "offline"
# A developer's mirror must not decide which URL the offline tests assert, and
# a channel override must not decide what `detect()` answers for the suite.
for _name in (
    "OPENAI4S_UPDATE_INDEX",
    "OPENAI4S_CHANNEL",
    "OPENAI4S_BUNDLE_ID",
):
    os.environ.pop(_name, None)
# Importing the package installs an importable OpenMHS adapter's native tools
# into the process-global registry and HostDispatcher, so with the submodule
# checked out every test would inherit them and the suite would answer
# differently on a machine that has it. Discovery is floored off, as the
# response captures already run it; a lab run opts back in by exporting the
# checkout path (``OPENAI4S_OPENMHS=third_party/OpenMHS``).
os.environ.setdefault("OPENAI4S_OPENMHS", "off")
# `init`, `doctor` and `setup` speak Chinese under a Chinese locale (CLI-35),
# and the suite asserts their English prose. A developer or runner whose
# `LANG` is `zh_CN.UTF-8` must not turn those assertions red, so the CLI's own
# override pins English here and per test below; subprocesses inherit it. The
# language tests set or delete it themselves.
os.environ["OPENAI4S_LANG"] = "en"

_REPO = Path(__file__).resolve().parent.parent
if str(_REPO) not in sys.path:
    sys.path.insert(0, str(_REPO))


# ---------------------------------------------------------------------------
# the developer's real data dir is off limits
# ---------------------------------------------------------------------------
#
# `isolated_openai4s_home` redirects OPENAI4S_DATA_DIR per test, which only
# reaches code that resolves its data dir *after* that fixture has run. A
# module- or session-scoped fixture is instantiated before it, and whatever it
# caches keeps the developer's real ~/.openai4s for the rest of the process.
# That is not hypothetical: the Skill-suggestion eval built its SkillLoader in a
# module-scoped fixture, and every later search in the process opened the real
# openai4s.db -- a FutureSchemaError against a newer one, a silent create or
# migration against an older one, and green on CI only because runners have no
# ~/.openai4s at all. The response-contract drives did the same through a
# turn's global-config lookup, and five Skill fixtures created and chmod-ed the
# real data dir through `get_config()`. The redirect cannot reach state built
# before it, so the two ways in -- opening a Store and `Config.ensure_dirs` --
# refuse the real data dir themselves, on every machine, whether or not that
# directory exists.


def _real_data_dirs() -> tuple[Path, ...]:
    """Where this developer's data lives, read before any fixture moves it."""

    roots: list[Path] = []
    # An exported OPENAI4S_DATA_DIR is the real data dir just as much as the
    # default is; the per-test fixture only shadows it.
    exported = os.environ.get("OPENAI4S_DATA_DIR")
    if exported:
        roots.append(Path(exported).expanduser())
    try:
        roots.append(Path.home() / ".openai4s")
    except RuntimeError:  # no resolvable home directory
        pass
    return tuple(dict.fromkeys(root.resolve() for root in roots))


class RealDataDirError(RuntimeError):
    """A test tried to write under the developer's real data dir."""


class _RealDataDirGuard:
    """Refuse, and remember, every Store or data dir under a real data dir.

    Refusing protects the data; remembering is what fails the test. Code
    under test routinely catches ``Exception`` -- the eval's ``run_system``
    turns every error into a row, the task-mode shadow reads "off" -- so a
    raise alone can be swallowed into a pass. ``isolated_openai4s_home``
    drains the record at teardown instead.
    """

    def __init__(self, roots: tuple[Path, ...]) -> None:
        self.roots = roots
        self.violations: list[str] = []

    def covers(self, path) -> bool:
        # Relative paths resolve against the cwd, exactly as sqlite opens them.
        target = Path(path).resolve()
        return any(target == root or root in target.parents for root in self.roots)

    def check(self, path, action: str) -> None:
        if not self.covers(path):
            return
        message = (
            f"refused to {action} {path} under the developer's real data dir "
            f"({', '.join(map(str, self.roots))}); something resolved its data "
            "dir before isolated_openai4s_home redirected it -- a module/"
            "session-scoped fixture, a cache built by one, or a thread that "
            "outlived its test."
        )
        stack = "".join(traceback.format_stack(limit=12)[:-2])
        self.violations.append(f"{message}\n{stack}")
        raise RealDataDirError(message)

    def drain(self) -> list[str]:
        drained, self.violations = self.violations, []
        return drained


_REAL_DATA_DIR_GUARD = _RealDataDirGuard(_real_data_dirs())


def _deactivate_openmhs_native_surface() -> None:
    """Remove optional OpenMHS native tools leaked across a test boundary.

    The OpenMHS developer-preview installer mutates OpenAI4S's process-global
    registry and HostDispatcher class. Some lab routes intentionally call it
    during a test, and a run that opts into OpenMHS (see the floor above) has
    already installed it while importing the package. Clean both sides of the
    function boundary so later registry/catalog contracts see the built-in
    surface only.
    """
    if sys.modules.get("openai4s_mhs") is None:
        # Nothing imported the adapter, so nothing installed its tools: leave
        # the registry, and any tool a wider-scoped fixture registered, alone.
        return
    # The pinned adapter keeps ``deactivate`` in ``openai4s_mhs.tools``; its
    # package exports only ``install``. The manual sweep below cannot reset the
    # adapter's install mark or its ``_m_mhs_*`` handlers, and with the mark
    # left set the next ``install()`` returns True without registering a tool.
    for name in ("openai4s_mhs", "openai4s_mhs.tools"):
        deactivate = getattr(sys.modules.get(name), "deactivate", None)
        if callable(deactivate):
            deactivate()
            break

    from openai4s.tools import registry

    for tool in tuple(registry.REGISTRY):
        if type(tool) not in registry.TOOL_TYPES:
            registry._unregister_tool(tool.name)
    registry.BUILTIN_CONTROL_HOST_METHODS = frozenset(
        tool.host_method for tool in registry.REGISTRY
    )
    host_dispatch = sys.modules.get("openai4s.host_dispatch")
    if host_dispatch is not None:
        host_dispatch.BUILTIN_CONTROL_HOST_METHODS = (
            registry.BUILTIN_CONTROL_HOST_METHODS
        )


# The per-test redirect in `isolated_openai4s_home` is function-scoped, but
# collection imports every test module first and pytest sets up module- and
# session-scoped fixtures before any function-scoped one. In that window the
# data dir was whatever the shell had, usually nothing, so it resolved to
# ~/.openai4s. With this floor, that window -- and the redirect's undo --
# resolve a scratch directory rather than the developer's. The guard above
# still catches what bypasses it (`Path.home()`, a test that deletes the
# variable, a script outside pytest).
#
# Order matters: the guard must read the real roots first. Set before it, the
# floor would be taken for the developer's exported data dir, and the guard
# would refuse every pre-redirect Store in scratch space.
_SUITE_DATA_DIR = tempfile.mkdtemp(prefix="openai4s-suite-data-")
os.environ["OPENAI4S_DATA_DIR"] = _SUITE_DATA_DIR
atexit.register(shutil.rmtree, _SUITE_DATA_DIR, ignore_errors=True)


@pytest.fixture(scope="session", autouse=True)
def real_data_dir_guard():
    """Install the guard on ``Store`` and ``Config.ensure_dirs`` for the session.

    Session-scoped so it is in place before any module-scoped fixture runs,
    and a fixture rather than import-time code so the imports of
    ``openai4s.store`` and ``openai4s.config`` happen after collection: a test
    module that sets an environment variable before its own import still gets
    the definition-time default it asked for.
    """

    from openai4s import config as config_mod
    from openai4s import store as store_mod

    original_init = store_mod.Store.__init__
    original_ensure_dirs = config_mod.Config.ensure_dirs

    @functools.wraps(original_init)
    def guarded_init(self, db_path, *args, **kwargs):
        _REAL_DATA_DIR_GUARD.check(db_path, "open a Store at")
        original_init(self, db_path, *args, **kwargs)

    @functools.wraps(original_ensure_dirs)
    def guarded_ensure_dirs(self, *args, **kwargs):
        _REAL_DATA_DIR_GUARD.check(self.data_dir, "create the data dir")
        return original_ensure_dirs(self, *args, **kwargs)

    store_mod.Store.__init__ = guarded_init
    config_mod.Config.ensure_dirs = guarded_ensure_dirs
    try:
        yield _REAL_DATA_DIR_GUARD
    finally:
        store_mod.Store.__init__ = original_init
        config_mod.Config.ensure_dirs = original_ensure_dirs
        # Module/session finalizers run after the last function-scoped check.
        # A swallowed refusal there must fail this worker too.
        _fail_on_real_data_dir_violations()


@pytest.fixture(autouse=True)
def isolated_openai4s_home(tmp_path, monkeypatch):
    """Keep tests off the developer's real ~/.openai4s database."""
    import openai4s.config as config_mod
    import openai4s.store as store_mod

    # A run that opts into OpenMHS installs it while importing the package,
    # before this function-scoped fixture can run. Clear that process-global
    # overlay first, then again in teardown for tests that install it
    # themselves. Without the adapter loaded both calls return at once.
    _deactivate_openmhs_native_surface()

    def reset_singletons():
        for st in list(store_mod._STORES.values()):
            try:
                st.close()
            except Exception:
                pass
        store_mod._STORES.clear()
        config_mod._CONFIG = None

    reset_singletons()
    # Re-applied per test, for the same reason as the module-level purge:
    # ``LLMConfig.__post_init__`` reads these fresh on every construction, and
    # a test that exported one directly into os.environ (instead of via
    # monkeypatch) must not hand it to the next test.
    monkeypatch.setenv("OPENAI4S_SKIP_DOTENV", "1")
    for name in [n for n in os.environ if _LLM_ENV_LEAK.match(n)]:
        monkeypatch.delenv(name, raising=False)
    # Rollout flags are also configuration inputs. A developer exercising an
    # opt-in stage locally must not silently change the default response-shape
    # capture or activate later-stage behavior in the offline suite. Tests
    # that cover a stage set an explicit Config or set the variable after this
    # fixture has established the off baseline.
    for name in _ROADMAP_ENV_LEAK:
        monkeypatch.delenv(name, raising=False)
    for name in _JUDGMENT_ENV_LEAK:
        monkeypatch.delenv(name, raising=False)
    # The provider-native last-resort keys (ANTHROPIC_API_KEY, OPENAI_API_KEY,
    # ...) feed the same resolver: a developer's real export would make a
    # keyless-config test see a configured provider.
    for native in sorted(
        {v for names in config_mod._NATIVE_KEY_ENV.values() for v in names}
    ):
        monkeypatch.delenv(native, raising=False)
    monkeypatch.setenv("OPENAI4S_DATA_DIR", str(tmp_path / "openai4s-data"))
    # A bubblewrap sandbox creates the missing credential folders of the
    # default ~/.openai4s too, and HOME is not moved here: a test building one
    # would create them in the developer's real data dir.
    from openai4s.security import sandbox as sandbox_mod

    # What one test's kernel found out about a sandbox tool, real or made up,
    # is what Diagnostics and the prompts would say in the next one.
    monkeypatch.setattr(sandbox_mod, "_self_test_outcomes", {})
    hold_credential_folders = sandbox_mod._hold_credential_folders

    def hold_off_the_real_data_dir(data_dir):
        if not _REAL_DATA_DIR_GUARD.covers(data_dir):
            hold_credential_folders(data_dir)

    monkeypatch.setattr(
        sandbox_mod, "_hold_credential_folders", hold_off_the_real_data_dir
    )
    monkeypatch.setenv("OPENAI4S_LLM_PROVIDER", "deepseek")
    monkeypatch.setenv("OPENAI4S_DEEPSEEK_API_KEY", "test-key")
    monkeypatch.setenv("OPENAI4S_LLM_API_KEY", "test-key")
    # A developer may intentionally run the local app fail-open via .env, but
    # the offline suite must keep a deterministic deny-by-default baseline.
    monkeypatch.setenv("OPENAI4S_UNATTENDED_APPROVAL", "deny")
    monkeypatch.setenv("OPENAI4S_NOTEBOOK_REPL", "0")
    monkeypatch.setenv("OPENAI4S_ALLOW_PRIVATE_FETCH", "0")
    # Re-applied per test — see the module-level default (G-87).
    monkeypatch.setenv("OPENAI4S_EGRESS", "off")
    # Re-applied per test — see the module-level default (G-102).
    monkeypatch.setenv("OPENAI4S_AUTO_REVIEW_DEFAULT", "off")
    # Re-applied per test — see the module-level default (G-16).
    monkeypatch.setenv("OPENAI4S_ENV_PROVISION", "off")
    # Never the developer's real keychain — see the module-level default.
    monkeypatch.setenv("OPENAI4S_SECRET_STORE", "plaintext")
    # Never the developer's real Ark CLI — see the module-level default.
    monkeypatch.setenv("OPENAI4S_ARKCLI_PATH", "/nonexistent/openai4s-offline-arkcli")
    # Never the developer's real install id — see the module-level default.
    monkeypatch.setenv("OPENAI4S_INSTALL_ID", "offline-suite-install-id")
    # Re-applied per test: a test that overrode the endpoint for its own reasons
    # must not leave the next one pointed at the real host. See the module-level
    # default for why this is set at all.
    monkeypatch.setenv("OPENAI4S_TELEMETRY_ENDPOINT", "https://127.0.0.1:1/v1/events")
    # Re-applied per test — see the module-level default. A test that means to
    # exercise the live discovery path replaces the source seam explicitly;
    # nothing gets there by forgetting to.
    monkeypatch.setenv("OPENAI4S_UPDATE_SOURCE", "offline")
    # Re-applied per test — see the module-level default (CLI-35).
    monkeypatch.setenv("OPENAI4S_LANG", "en")
    for name in ("OPENAI4S_UPDATE_INDEX", "OPENAI4S_CHANNEL", "OPENAI4S_BUNDLE_ID"):
        monkeypatch.delenv(name, raising=False)
    # A developer's git-ignored .env (loaded at import) may configure web sharing;
    # the offline suite must never inherit it (it would try a real relay). The
    # same rule, not the same subject: a machine that sets the MCP deadline
    # would give every timeout assertion in the suite a different budget from
    # CI's, which is a test that measures the developer's environment.
    for var in (
        "OPENAI4S_SHARE_RELAY_URL",
        "OPENAI4S_SHARE_AUTH_TOKEN",
        "OPENAI4S_SHARE_BASE_DOMAIN",
        "OPENAI4S_SHARE_ALLOW_INSECURE",
        "OPENAI4S_MCP_DEADLINE_S",
        # Request-time SPA-shell switch. A leftover OPENAI4S_WEBUI=legacy
        # would make GET / serve webui/index.html (or 404 in fixtures that
        # only planted dist/). OPENAI4S_WEBUI_NEXT is the retired F-04 name.
        "OPENAI4S_WEBUI",
        "OPENAI4S_WEBUI_NEXT",
        # G-10 sub-path. `openai4s serve --base-path` writes it straight into
        # os.environ, so a leftover `/bio` sends every later redirect to
        # `/bio/...` and puts the base meta into every served page. The serial
        # suite (the release quality gate) failed 13 tests this way.
        "OPENAI4S_BASE_PATH",
        # A real You.com key would turn the stubbed search tests into a live
        # POST to ydc-index.io.
        "YDC_API_KEY",
        # Likewise a real SpecStream key would reach api.specstream.ai.
        "SPECSTREAM_API_KEY",
        # And a real TinyFish key would reach api.search.tinyfish.ai.
        "TINYFISH_API_KEY",
        # And a real SearchApi key would reach www.searchapi.io.
        "SEARCHAPI_API_KEY",
    ):
        monkeypatch.delenv(var, raising=False)
    # The BYOC confinement self-test caches its verdict process-wide, keyed by
    # the backend binary and the home directory. A test that stubs
    # `subprocess.Popen` for its own reasons can make that probe answer
    # something meaningless, and the answer would then stand for every test
    # after it. Cleared on both sides so no verdict is inherited.
    _reset_confinement_self_test()
    _reset_preinstall_status()
    # Same hazard, third cache. On macOS the first HTTPS context a process
    # builds exports Apple's roots with `security` and keeps the answer. Under
    # a test that stubs `subprocess` that call would land in the stub; pinning
    # "nothing to add" keeps the suite from shelling out at all, and makes the
    # trust store the same on a laptop as in CI. `tests/test_tls_trust.py`
    # injects its own platform, runner and roots.
    import openai4s.tls_trust as tls_trust_mod

    monkeypatch.setattr(tls_trust_mod, "_apple_roots", "")
    yield
    _reset_confinement_self_test()
    _reset_preinstall_status()
    # Before reset_singletons and before monkeypatch undoes the redirect.
    try:
        _quiesce_judgment_shadows()
    finally:
        try:
            _deactivate_openmhs_native_surface()
        finally:
            reset_singletons()
    # Not drained at setup: higher-scoped fixtures this test instantiated ran
    # before this fixture did, and their refusals belong to this test.
    _fail_on_real_data_dir_violations()


def _fail_on_real_data_dir_violations() -> None:
    touched = _REAL_DATA_DIR_GUARD.drain()
    if touched:
        pytest.fail(
            "test code attempted to access the developer's real data dir:\n\n"
            + "\n".join(touched),
            pytrace=False,
        )


_SHADOW_DRAIN_TIMEOUT_S = 10.0


def _quiesce_judgment_shadows() -> None:
    """Let shadow workers finish while this test's data dir is still in effect.

    Both judgment shadows run on process-wide daemon workers that resolve the
    process-global config when a job *starts* (`_live_config()` /
    `get_config()`). A job a test left queued -- or one a busy runner
    descheduled between dequeue and start -- could start after monkeypatch
    restored the environment and resolve the real ~/.openai4s: the guard
    caught exactly that on CI, from `judgment/shadow.py`'s worker. Under the
    suite-wide floor such a job would land in scratch space instead, unseen,
    but it would still run under the next test's data dir; waiting the workers
    out here keeps every job inside the test that submitted it. Use Queue's
    unfinished-task accounting: the shadow modules' own fixture finalizers
    can reset their in-flight counters before this teardown, and a worker can
    be descheduled between dequeue and incrementing its counter. Neither
    makes its queue task complete. A timeout fails the test instead of
    silently letting the work escape into another test's data directory.
    """

    for name, queue_name in (
        ("openai4s.judgment.shadow", "_queue"),
        ("openai4s.judgment.task_mode_shadow", "_QUEUE"),
    ):
        module = sys.modules.get(name)
        if module is None:
            continue
        work_queue = getattr(module, queue_name)
        # Queue.join's predicate and condition, with a bounded wait. Both
        # workers call task_done only after their job exits, even after reset.
        with work_queue.all_tasks_done:
            drained = work_queue.all_tasks_done.wait_for(
                lambda: work_queue.unfinished_tasks == 0,
                timeout=_SHADOW_DRAIN_TIMEOUT_S,
            )
        if not drained:
            pytest.fail(f"{name} workers did not drain before data-dir teardown")


def _reset_confinement_self_test() -> None:
    try:
        from openai4s.security import byoc_confinement

        byoc_confinement.reset_self_test_cache()
    except Exception:  # noqa: BLE001
        pass


#: ``preinstall.STATUS`` as it stood before any test body ran in this process.
_PREINSTALL_STATUS_AT_START: dict | None = None


def _reset_preinstall_status() -> None:
    """Put the process-wide install progress back the way the process had it.

    ``GET /kernel/packages`` serialises ``preinstall.STATUS``. Tests that set
    ``missing``/``installing`` or timestamps and left them there made a later
    route sweep in the same xdist worker capture typed array items and numeric
    timestamps, so the schema gate reported drift that depended only on which
    files shared a worker -- and a recapture could have frozen it.
    """
    global _PREINSTALL_STATUS_AT_START
    try:
        from openai4s.kernel import preinstall
    except Exception:  # noqa: BLE001
        return
    with preinstall._LOCK:
        if _PREINSTALL_STATUS_AT_START is None:
            _PREINSTALL_STATUS_AT_START = copy.deepcopy(preinstall.STATUS)
        preinstall.STATUS.clear()
        preinstall.STATUS.update(copy.deepcopy(_PREINSTALL_STATUS_AT_START))


# ---------------------------------------------------------------------------
# property tests (Hypothesis)
# ---------------------------------------------------------------------------
#
# The default profile is derandomized: the examples a property sees are a
# function of the test alone, so the offline gate gives the same verdict on
# every run and a red property is never the luck of one CI job. No example
# database either: it would write `.hypothesis/` into the checkout, and the
# directory-README gate counts untracked files. To search wider than the gate
# does, pick the other profile:
#
#   OPENAI4S_HYPOTHESIS_PROFILE=explore uv run pytest tests/test_prop_*.py

from hypothesis import HealthCheck  # noqa: E402
from hypothesis import settings as _hypothesis_settings  # noqa: E402

_hypothesis_settings.register_profile(
    "gate",
    derandomize=True,
    database=None,
    deadline=None,
    max_examples=100,
    print_blob=True,
    suppress_health_check=[HealthCheck.too_slow],
)
_hypothesis_settings.register_profile(
    "explore",
    database=None,
    deadline=None,
    max_examples=2000,
    print_blob=True,
    suppress_health_check=[HealthCheck.too_slow],
)
_HYPOTHESIS_PROFILE = os.environ.get("OPENAI4S_HYPOTHESIS_PROFILE", "gate")
_hypothesis_settings.load_profile(_HYPOTHESIS_PROFILE)

if _HYPOTHESIS_PROFILE == "gate":
    # `derandomize` fixes Hypothesis's own choices, but about one draw in twenty
    # comes from a pool of literals it collects from every local module the
    # process has imported so far. That pool grows with whatever test files an
    # xdist worker ran first and with any literal added anywhere in the code
    # base, so with it the examples a property sees are NOT a function of the
    # test alone. The gate keeps the pool empty (which also stops Hypothesis
    # caching what it collected under `.hypothesis/`); the explore profile
    # keeps it. `tests/test_hypothesis_gate_profile.py` holds this in place.
    from hypothesis.internal import constants_ast as _hypothesis_constants
    from hypothesis.internal.conjecture import providers as _hypothesis_providers

    if not callable(getattr(_hypothesis_providers, "_get_local_constants", None)):
        raise RuntimeError(
            "this Hypothesis no longer has providers._get_local_constants: find "
            "where it collects literals from local modules and keep that pool "
            "empty under the gate profile, or the gate's examples move with "
            "test order (see tests/test_hypothesis_gate_profile.py)"
        )
    _NO_LOCAL_CONSTANTS = _hypothesis_constants.Constants()
    _hypothesis_providers._get_local_constants = lambda: _NO_LOCAL_CONSTANTS


# ---------------------------------------------------------------------------
# response-shape capture (off unless asked for)
# ---------------------------------------------------------------------------
#
# `scripts/capture_response_schemas.py` sets OPENAI4S_CAPTURE_SCHEMAS to a path
# and reruns this suite; every gateway response the tests provoke along the way
# is generalised into a shape and frozen. Without the variable this costs one
# environment lookup at collection time and changes nothing.


def pytest_configure(config):
    destination = os.environ.get("OPENAI4S_CAPTURE_SCHEMAS")
    if not destination:
        return
    from openai4s.server import gateway as gateway_mod
    from openai4s.server import response_capture

    recorder = response_capture.Recorder()
    response_capture.install(gateway_mod, recorder)
    # Notes each test that has a response recorded while it replaced a process
    # start or a network call without `stubbed_backend`; the capture script
    # names them afterwards. Here, before any test runs, so "replaced" is
    # measured against what those names were when the run started.
    from scripts import capture_response_schemas

    capture_response_schemas.install_stub_probe(recorder, Path(destination))
    config._openai4s_recorder = (recorder, Path(destination))


@pytest.fixture(autouse=True)
def _pause_capture_for_stubbed_backends(request):
    """A test that stubs the service must not publish a response shape.

    `docs/response-schemas.json` claims to be captured from real responses. A
    test that replaces `runner.restart_kernel` with a lambda returning
    `{"ok": ...}` would otherwise freeze that fabrication as the route's
    contract -- provenance that is wrong rather than absent, which is the worse
    failure because a reader believes it.
    """
    captured = getattr(request.config, "_openai4s_recorder", None)
    if not captured or request.node.get_closest_marker("stubbed_backend") is None:
        yield
        return
    recorder = captured[0]
    previous, recorder.paused = recorder.paused, True
    try:
        yield
    finally:
        recorder.paused = previous


@pytest.hookimpl(trylast=True)
def pytest_sessionfinish(session, exitstatus):
    config = session.config
    captured = getattr(config, "_openai4s_recorder", None)
    if not captured:
        return
    recorder, destination = captured
    from openai4s.server import response_capture

    # Split runs. Publish inside sessionfinish, before xdist's hook wrapper sends
    # `workerfinished`; pytest_unconfigure is too late, because a write failure
    # there occurs after the controller has already accepted exit status 0.
    worker_input = getattr(config, "workerinput", {})
    worker = worker_input.get("workerid")
    if worker:
        try:
            response_capture.save_partial(
                recorder,
                destination,
                worker,
                worker_count=worker_input.get("workercount"),
                run_id=worker_input.get("testrunuid"),
            )
        except Exception as error:
            # Xdist snapshots the original exit status before yielding to this
            # hook, so mutate the worker output it is about to send as well as
            # the local session. Do not raise once that is done: since 3.9 an
            # exception here skips `workerfinished`, and the controller takes
            # the worker for crashed, replaces it and exits 0. Assembly's
            # expected-count check remains the independent backstop if the
            # worker disappears entirely.
            message = (
                f"response capture share for {worker} could not be published: "
                f"{type(error).__name__}: {error}"
            )
            session.shouldfail = message
            session.exitstatus = pytest.ExitCode.INTERNAL_ERROR
            worker_output = getattr(config, "workeroutput", None)
            if isinstance(worker_output, dict):
                worker_output["shouldfail"] = message
                worker_output["exitstatus"] = int(pytest.ExitCode.INTERNAL_ERROR)
                return
            raise
        return
    # The controller of a split run executes no tests, so its recorder is
    # empty. Writing it would put an empty capture where the merge is about to
    # put the real one -- harmless today because `assemble` overwrites it, and
    # a fabricated "the suite reached no route" the moment anything reads the
    # file before the merge.
    if getattr(config.option, "numprocesses", None):
        return
    response_capture.save(recorder.document(), destination)
