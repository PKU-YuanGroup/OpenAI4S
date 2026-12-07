"""Access tokens, sign-in codes, team identity and update witnesses, settled.

P rows are exhaustive over the domain stated in the test's docstring, through
the real code; C rows pin a minimal counterexample as a strict xfail and leave
the product code alone. ``OPENAI4S_INV_DEPTH`` raises the depth bounds for a
longer run.

| invariant | class | domain |
|---|---|---|
| TOKEN-CONST-TIME-TOTAL | P | every string of <= 2 characters over the 64-character token alphabet and 6 separators (4,971) and None, against 6 expected values; every prefix and one-character extension of a token |
| TOKEN-MINT-SINGLE | P | every interleaving of 2 minters at their file-system steps, also with either one dying at any one of those steps: 90 schedules |
| SIGNIN-ONCE | P | every sequence of <= 5 operations from 6 (mint, redeem first / last / unknown / malformed, tick) on an injected clock: 9,331 |
| TEAM-NEXT-SAME-ORIGIN | P | every string of <= 4 atoms from 15, and both sides of the length bound: 54,243, each through ``safe_next_path`` and the real ``nextPath`` in node |
| TEAM-NEXT-SAME-ORIGIN (bare root with a query) | C | ``/?`` |
| TEAM-USERNAME-KEY | P | every ordered pair of creations from 27 names in 9 case and compatibility families, and every triple from one name per family: 1,458 sequences |
| TEAM-LOOPBACK-SERVICE | P | 14 peer addresses x 15 credential presentations x 2 proxy settings: 420 |
| UPD-WITNESS-ORDER | P | 3 artifact names x 4 x 4 digest states x 2 wheels x 2 witness modes: 16,384 agreements, each asked for 4 names |
| UPD-DIGEST-STRICT | P | every one-character substitution of a digest over 141 characters at all 64 positions, every one-character prefix and suffix, lengths 0..66, and non-strings: 9,379 |
"""

from __future__ import annotations

import http.client
import ipaddress
import itertools
import json
import os
import sqlite3
import string
import subprocess
import threading
import types
import unicodedata
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import pytest

from openai4s.config import Config, LLMConfig
from openai4s.server import local_auth, signin_codes
from openai4s.server.file_area import FileArea
from openai4s.server.team_auth import SERVICE_IDENTITY, safe_next_path
from openai4s.storage import team as team_mod
from openai4s.update import UpdateRefusal, verify

_WEBUI = Path(__file__).resolve().parents[1] / "openai4s" / "server" / "webui"


def _depth(default: int) -> int:
    """The enumeration depth: ``default``, or more when the env asks for it."""
    return max(default, int(os.environ.get("OPENAI4S_INV_DEPTH") or 0))


def _strings(alphabet: str | list[str], longest: int) -> list[str]:
    """Every concatenation of 0..longest items of ``alphabet``."""
    return [
        "".join(parts)
        for n in range(longest + 1)
        for parts in itertools.product(alphabet, repeat=n)
    ]


# --------------------------------------------------------------------------- #
#  TOKEN-CONST-TIME-TOTAL
# --------------------------------------------------------------------------- #

_TOKEN_ALPHABET = string.ascii_letters + string.digits + "-_"
_SEPARATORS = " \t=;,\x00"
#: The shape `secrets.token_urlsafe(32)` mints: 43 characters.
_A_TOKEN = ("Ab0-_" * 9)[:43]


def test_token_comparison_is_total_and_exact():
    """TOKEN-CONST-TIME-TOTAL, proven on: every string of length <= 2 over the
    64-character token alphabet plus space, tab, '=', ';', ',' and NUL
    (4,971 strings; length 3 with ``OPENAI4S_INV_DEPTH`` >= 3) and None,
    against the expected values None, '', 'a', 'ab', 'a b' and a 43-character
    token; then every prefix of that token and every one-character extension
    of it at either end. ``matches`` returns a bool for each and is True
    exactly when the two are equal and the expected value is non-empty."""
    alphabet = _TOKEN_ALPHABET + _SEPARATORS
    supplied: list[str | None] = [None, *_strings(alphabet, min(_depth(2), 3))]
    for expected in (None, "", "a", "ab", "a b", _A_TOKEN):
        for value in supplied:
            got = local_auth.matches(value, expected)
            assert got is (value == expected and bool(expected)), (value, expected)
    for cut in range(len(_A_TOKEN) + 1):
        prefix = _A_TOKEN[:cut]
        assert local_auth.matches(prefix, _A_TOKEN) is (cut == len(_A_TOKEN))
    for ch in alphabet:
        assert local_auth.matches(_A_TOKEN + ch, _A_TOKEN) is False
        assert local_auth.matches(ch + _A_TOKEN, _A_TOKEN) is False


# --------------------------------------------------------------------------- #
#  TOKEN-MINT-SINGLE
# --------------------------------------------------------------------------- #


class _Died(BaseException):
    """A minter's process ending at a step: it runs no cleanup after it."""


class _Interleaving:
    """Minters on threads, run one at a time.

    Each minter pauses before every file-system step it takes (reading the
    token, linking the candidate onto the final name, removing the
    temporary), and the schedule decides which paused minter goes next and
    whether it takes the step or dies there. Only one thread ever runs, so a
    schedule names exactly one execution.
    """

    _WAIT_S = 10.0

    def __init__(self, count: int) -> None:
        self.count = count
        self.cond = threading.Condition()
        self.state = ["new"] * count
        self.action: list[str | None] = [None] * count
        self.died = [False] * count
        self.result: list[tuple[str, object]] = [("none", None)] * count
        self.link_attempts = 0
        self.links = 0
        self.linker: int | None = None
        self._index: dict[int, int] = {}

    def me(self) -> int | None:
        return self._index.get(threading.get_ident())

    def pause(self) -> None:
        i = self.me()
        if i is None:
            return
        with self.cond:
            self.state[i] = "paused"
            self.cond.notify_all()
            assert self.cond.wait_for(lambda: self.state[i] == "running", self._WAIT_S)
            action = self.action[i]
        if action == "die":
            self.died[i] = True
            raise _Died()

    def _work(self, i: int, mint) -> None:
        self._index[threading.get_ident()] = i
        try:
            self.result[i] = ("ok", mint())
        except _Died:
            self.result[i] = ("died", None)
        except BaseException as exc:  # noqa: BLE001 - reported by the check
            self.result[i] = ("raised", exc)
        finally:
            with self.cond:
                self.state[i] = "done"
                self.cond.notify_all()

    def _settle(self, i: int) -> None:
        assert self.cond.wait_for(
            lambda: self.state[i] in ("paused", "done"), self._WAIT_S
        )

    def run(self, mint, schedule: list[tuple[int, str]], *, deaths: int) -> list:
        """Run ``schedule`` (then the first option at every later step) and
        return each step's options with the one taken."""
        threads = []
        for i in range(self.count):
            thread = threading.Thread(target=self._work, args=(i, mint), daemon=True)
            with self.cond:
                self.state[i] = "running"
            thread.start()
            with self.cond:
                self._settle(i)
            threads.append(thread)
        decisions = []
        while True:
            paused = [i for i in range(self.count) if self.state[i] == "paused"]
            if not paused:
                break
            options = [(i, "step") for i in paused]
            if sum(self.died) < deaths:
                options += [(i, "die") for i in paused]
            step = len(decisions)
            chosen = schedule[step] if step < len(schedule) else options[0]
            assert chosen in options, (schedule, step, options)
            decisions.append((options, chosen))
            i, action = chosen
            with self.cond:
                self.action[i] = action
                self.state[i] = "running"
                self.cond.notify_all()
                self._settle(i)
        for thread in threads:
            thread.join(self._WAIT_S)
        return decisions


class _OsWithSteps:
    """``os`` as `local_auth` sees it, with a pause before each step."""

    def __init__(self, holder: list) -> None:
        self._holder = holder

    def __getattr__(self, name: str):
        return getattr(os, name)

    def link(self, src, dst) -> None:
        run = self._holder[0]
        if run is not None:
            run.pause()
            run.link_attempts += 1
        os.link(src, dst)
        if run is not None:
            run.links += 1
            run.linker = run.me()

    def unlink(self, path) -> None:
        run = self._holder[0]
        if run is not None:
            i = run.me()
            if i is not None and run.died[i]:
                return  # a process that has died removes nothing
            run.pause()
        os.unlink(path)

    def fsync(self, fd) -> None:
        return None  # durability is not what this checks, and fsync is slow


def _explore(run_one) -> int:
    """Run every schedule once (stateless model checking): each run follows
    a prefix, then the first option; every option it did not take at a step
    past the prefix becomes a new prefix."""
    pending: list[list] = [[]]
    runs = 0
    while pending:
        prefix = pending.pop()
        decisions = run_one(prefix)
        runs += 1
        for depth in range(len(prefix), len(decisions)):
            options, chosen = decisions[depth]
            taken = [c for _, c in decisions[:depth]]
            pending.extend(taken + [alt] for alt in options if alt != chosen)
    return runs


def test_concurrent_minters_settle_on_the_one_published_token(tmp_path, monkeypatch):
    """TOKEN-MINT-SINGLE, proven on: every interleaving of 2 concurrent
    ``load_or_mint`` calls (3 with ``OPENAI4S_INV_DEPTH`` >= 3) at the steps
    where they can race -- each read of the token file, the link onto the
    final name, the removal of the temporary -- and every such interleaving in
    which one minter dies at any one of those steps: 90 schedules on this
    code (14,700 with 3 minters). In each: every minter that finishes
    returns the token on disk, exactly one link ever succeeds, and a later
    minter alone gets that same token.

    The threads are real, but only one runs at a time, so the schedule is
    the whole nondeterminism. fsync is skipped: durability is not what this
    checks."""
    holder: list = [None]
    real_read = local_auth.read_token

    def read_with_step(data_dir):
        run = holder[0]
        if run is not None:
            run.pause()
        return real_read(data_dir)

    monkeypatch.setattr(local_auth, "read_token", read_with_step)
    monkeypatch.setattr(local_auth, "os", _OsWithSteps(holder))
    monkeypatch.setattr(local_auth, "_fsync_dir", lambda directory: None)

    minters = min(_depth(2), 3)
    seen = {"raced": 0, "died_after_link": 0, "died_before_link": 0}
    counter = itertools.count()

    def run_one(schedule):
        directory = tmp_path / f"run{next(counter)}"
        run = _Interleaving(minters)
        holder[0] = run
        try:
            decisions = run.run(
                lambda: local_auth.load_or_mint(directory), schedule, deaths=1
            )
        finally:
            holder[0] = None
        on_disk = real_read(directory)
        assert on_disk, schedule
        for kind, value in run.result:
            assert kind in ("ok", "died"), (schedule, kind, value)
            if kind == "ok":
                assert value == on_disk, schedule
        assert run.links == 1, schedule
        assert local_auth.load_or_mint(directory) == on_disk
        if run.link_attempts > 1:
            seen["raced"] += 1
        if any(run.died):
            linker_died = run.linker is not None and run.died[run.linker]
            seen["died_after_link" if linker_died else "died_before_link"] += 1
        return decisions

    runs = _explore(run_one)
    # Not vacuous: some schedule had both minters try the link, and some had
    # a minter die before, and some after, publishing.
    assert all(seen.values()), (runs, seen)


# --------------------------------------------------------------------------- #
#  SIGNIN-ONCE
# --------------------------------------------------------------------------- #

_SIGNIN_OPS = ("mint", "first", "last", "unknown", "malformed", "tick")
_TTL = 2.0
_OUTSTANDING = 2
_FAILURES = 2
_WINDOW = 2.0


def test_a_signin_code_redeems_once_within_its_lifetime(monkeypatch):
    """SIGNIN-ONCE, proven on: every sequence of <= 5 operations (6 with
    ``OPENAI4S_INV_DEPTH`` >= 6) from mint, redeem the first / the last code
    minted, redeem a well-formed code never minted, redeem a malformed one,
    and advance the injected clock by one second -- 9,331 sequences, with
    the lifetime, the outstanding bound, the failure bound and its window all
    shrunk to 2 so each is reached inside the bound.

    Checked after every operation: a code redeems OK at most once, never at
    or after its lifetime, and only if it was minted; at most
    ``MAX_OUTSTANDING`` codes are outstanding; THROTTLED only after
    ``MAX_FAILURES`` refusals inside the window. And, so the rest is not
    vacuous: the newest code, untried, inside its lifetime and not throttled,
    redeems OK."""
    monkeypatch.setattr(signin_codes, "MAX_OUTSTANDING", _OUTSTANDING)
    monkeypatch.setattr(signin_codes, "MAX_FAILURES", _FAILURES)
    monkeypatch.setattr(signin_codes, "FAILURE_WINDOW_S", _WINDOW)
    serial = itertools.count()
    monkeypatch.setattr(
        signin_codes,
        "secrets",
        types.SimpleNamespace(token_urlsafe=lambda n: f"c{next(serial):042d}"),
    )
    unknown = "u" * 43
    redeemed_ok = 0
    for length in range(_depth(5) + 1):
        for ops in itertools.product(_SIGNIN_OPS, repeat=length):
            now = [0.0]
            codes = signin_codes.SignInCodes(ttl_s=_TTL, clock=lambda: now[0])
            minted: list[tuple[str, float]] = []
            tried: set[int] = set()
            succeeded: set[int] = set()
            refusals: list[float] = []
            for op in ops:
                if op == "tick":
                    now[0] += 1.0
                elif op == "mint":
                    out = codes.mint()
                    assert out["expires_in"] == int(_TTL)
                    minted.append((out["code"], now[0]))
                else:
                    index: int | None = None
                    if op in ("first", "last") and minted:
                        index = 0 if op == "first" else len(minted) - 1
                    code = (
                        minted[index][0]
                        if index is not None
                        else "x" if op == "malformed" else unknown
                    )
                    recent = sum(1 for t in refusals if t > now[0] - _WINDOW)
                    result = codes.redeem(code)
                    assert result in (
                        signin_codes.OK,
                        signin_codes.INVALID,
                        signin_codes.THROTTLED,
                    ), ops
                    if result == signin_codes.THROTTLED:
                        assert recent >= _FAILURES, ops
                    if result == signin_codes.OK:
                        assert index is not None, ops
                        assert index not in succeeded, ops
                        assert now[0] - minted[index][1] < _TTL, ops
                        succeeded.add(index)
                        redeemed_ok += 1
                    if (
                        index is not None
                        and index == len(minted) - 1
                        and index not in tried
                        and now[0] - minted[index][1] < _TTL
                        and recent < _FAILURES
                    ):
                        assert result == signin_codes.OK, ops
                    if result == signin_codes.INVALID:
                        refusals.append(now[0])
                    if result != signin_codes.THROTTLED and index is not None:
                        tried.add(index)
                assert codes.outstanding() <= _OUTSTANDING, ops
    assert redeemed_ok > 0


# --------------------------------------------------------------------------- #
#  TEAM-NEXT-SAME-ORIGIN
# --------------------------------------------------------------------------- #

NODE = __import__("shutil").which("node")
_ORIGIN = "http://h.test"
_LOGIN_PAGE = _ORIGIN + "/login?next=x"
_NEXT_ATOMS = [
    "/",
    "\\",
    "a",
    ".",
    "?",
    "#",
    ":",
    "@",
    "%2f",
    "login",
    "api",
    "\t",
    " ",
    "é",
    "h.test",
]

# Runs the page's own `nextPath` (cut out of login.js, not copied) for each
# value, with `location` the login page carrying it as `?next=`, and resolves
# each value against the login page with the WHATWG URL parser.
_NEXT_HARNESS = r"""
const fs = require("fs");
const src = fs.readFileSync(process.argv[1], "utf8");
const start = src.indexOf("function nextPath()");
const end = src.indexOf("function go()", start);
if (start < 0 || end < 0) throw new Error("nextPath not found in login.js");
const make = new Function("location", src.slice(start, end) + "\nreturn nextPath;");
const [origin, page, values] = JSON.parse(fs.readFileSync(0, "utf8"));
const out = values.map((value) => {
  const search = "?next=" + encodeURIComponent(value);
  const got = make({ search, origin })();
  let resolved = null;
  try { resolved = new URL(value, page).origin; } catch (e) { resolved = null; }
  return [got, resolved, new URLSearchParams(search).get("next") === value];
});
process.stdout.write(JSON.stringify(out));
"""


def _next_values() -> list[str]:
    values = _strings(_NEXT_ATOMS, _depth(4))
    return [*values, "/" + "a" * 2047, "/" + "a" * 2048]


def _run_next_path(values: list[str]) -> list[tuple[str, str | None, bool]]:
    assert NODE is not None
    proc = subprocess.run(
        [NODE, "-e", _NEXT_HARNESS, str(_WEBUI / "login.js")],
        input=json.dumps([_ORIGIN, _LOGIN_PAGE, values]),
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    return [tuple(row) for row in json.loads(proc.stdout)]


def _bare_root(value: str) -> bool:
    return value.split("?", 1)[0].split("#", 1)[0] == "/"


@pytest.mark.skipif(NODE is None, reason="no node on this machine")
def test_server_and_page_accept_the_same_same_origin_next_paths():
    """TEAM-NEXT-SAME-ORIGIN, proven on: every string of <= 4 atoms (5 with
    ``OPENAI4S_INV_DEPTH`` >= 5) from '/', '\\', 'a', '.', '?', '#', ':',
    '@', '%2f', 'login', 'api', TAB, space, 'é' and 'h.test', plus the
    longest accepted length and one past it: 54,243 values, each through
    ``team_auth.safe_next_path`` and the login page's real ``nextPath``.

    Every value either side accepts resolves, in the WHATWG parser and in
    ``urljoin``, to the page's own origin; every value the server accepts the
    page accepts too; and apart from a bare root with a query or fragment (the
    C row below) the page accepts nothing the server refuses."""
    values = _next_values()
    rows = _run_next_path(values)
    assert len(rows) == len(values)
    accepted = 0
    for value, (page_gives, resolved, round_trips) in zip(values, rows):
        assert round_trips, value
        server = safe_next_path(value)
        assert server in (None, value), value
        server_ok = server == value
        page_ok = page_gives == value and value != "/"
        assert page_ok or page_gives == "/", (value, page_gives)
        if server_ok or page_ok:
            accepted += 1
            assert resolved == _ORIGIN, (value, resolved)
            joined = urlsplit(urljoin(_LOGIN_PAGE, value))
            assert (joined.scheme, joined.netloc) == ("http", "h.test"), value
        if server_ok:
            assert page_ok, value
        elif page_ok:
            assert _bare_root(value), value
    assert accepted > 1000


@pytest.mark.skipif(NODE is None, reason="no node on this machine")
@pytest.mark.xfail(
    strict=True,
    reason=(
        "TEAM-NEXT-SAME-ORIGIN: the page accepts a bare root with a query "
        "('/?') that safe_next_path refuses; both stay on the origin"
    ),
)
def test_server_and_page_agree_on_a_bare_root_with_a_query():
    """TEAM-NEXT-SAME-ORIGIN counterexample: ``/?``. The server refuses every
    value whose path is ``/``; the page refuses only ``/`` itself."""
    [(page_gives, _resolved, _)] = _run_next_path(["/?"])
    assert (safe_next_path("/?") == "/?") == (page_gives == "/?")


# --------------------------------------------------------------------------- #
#  TEAM-USERNAME-KEY
# --------------------------------------------------------------------------- #

#: Names in case and compatibility families: within a family every spelling
#: has the same key, across families none does.
_NAME_FAMILIES = [
    ["alice", "Alice", "ALICE", "ａｌｉｃｅ"],
    ["k", "K", "K"],
    ["ss", "SS", "ß", "ẞ"],
    ["fi", "FI", "ﬁ"],
    ["é", "É"],
    ["ix", "IX", "Ⅸ"],
    ["1", "①"],
    ["ǆ", "ǅ", "Ǆ"],
    ["σ", "Σ", "ς"],
]
_NAMES = [name for family in _NAME_FAMILIES for name in family]


def _spec_key(name: str) -> str:
    """The identity the invariant names: NFKC, then casefold."""
    return unicodedata.normalize("NFKC", name).casefold()


def test_no_two_accounts_share_a_key_and_each_owns_its_directory(tmp_path, monkeypatch):
    """TEAM-USERNAME-KEY, proven on: every ordered pair of account creations
    from 27 names in 9 families (case, width, Kelvin sign, sharp s, ligature,
    Roman numeral, circled digit, titlecase digraph, final sigma) and every
    triple from the first name of each family (with ``OPENAI4S_INV_DEPTH`` >=
    3, every triple from all 27): 1,458 sequences through the real
    ``TeamRepository`` on an in-memory database.

    After each sequence no two stored usernames share a key, a name is
    refused exactly when an earlier one has its key, and each account's
    personal upload area is a directory on disk named exactly its username
    -- the volume's own case or normalization folding included -- that
    ``personal_area_owner`` attributes to it."""
    monkeypatch.setattr(team_mod, "PBKDF2_ITERATIONS", 1)
    leaders = [family[0] for family in _NAME_FAMILIES]
    triples_from = _NAMES if _depth(2) >= 3 else leaders
    sequences = [
        *itertools.product(_NAMES, repeat=2),
        *itertools.product(triples_from, repeat=3),
    ]
    for number, names in enumerate(sequences):
        conn = sqlite3.connect(":memory:")
        try:
            team_mod.create_team_schema(conn)
            repo = team_mod.TeamRepository(conn, threading.Lock(), clock_ms=lambda: 0)
            created: list[str] = []
            for name in names:
                clash = any(_spec_key(name) == _spec_key(old) for old in created)
                try:
                    user = repo.create_user(username=name, password="pw")
                except ValueError:
                    assert clash, (names, name)
                    continue
                assert not clash, (names, name)
                assert user["username"] == name
                created.append(name)
            stored = [row[0] for row in conn.execute("SELECT username FROM users")]
        finally:
            conn.close()
        assert sorted(stored) == sorted(created), names
        assert len({_spec_key(name) for name in stored}) == len(stored), names

        root = tmp_path / f"area{number}"
        root.mkdir()
        area = FileArea([root])
        for name in created:
            target = area.resolve_upload_target("", "f", owner=name)
            assert target.parent == area.roots[0] / "users" / name, (names, name)
            assert area.personal_area_owner(area.roots[0], target.parent) == name
        assert sorted(os.listdir(root / "users") if created else []) == sorted(
            created
        ), names


# --------------------------------------------------------------------------- #
#  TEAM-LOOPBACK-SERVICE
# --------------------------------------------------------------------------- #

_PEERS = [
    "127.0.0.1",
    "::1",
    "::ffff:127.0.0.1",
    "127.0.0.2",
    "127.1",
    "0.0.0.0",
    "::",
    "0:0:0:0:0:0:0:1",
    "10.0.0.1",
    "192.0.2.1",
    "fe80::1",
    "localhost",
    "",
    None,
]
_LOOPBACK_AS_ACCEPTED = ("127.0.0.1", "::1")
_TOKEN_HEADER = local_auth.TOKEN_HEADER


def _presentations(token: str) -> list[tuple[str, dict[str, str], bool]]:
    """(label, headers, whether this presents the daemon token)."""
    return [
        ("nothing", {}, False),
        ("header", {_TOKEN_HEADER: token}, True),
        ("header wrong", {_TOKEN_HEADER: "wrong"}, False),
        ("header empty", {_TOKEN_HEADER: ""}, False),
        ("header prefix", {_TOKEN_HEADER: token[:-1]}, False),
        ("header extended", {_TOKEN_HEADER: token + "x"}, False),
        ("bearer", {"Authorization": "Bearer " + token}, True),
        ("bearer lowercase", {"Authorization": "bearer " + token}, True),
        ("basic", {"Authorization": "Basic " + token}, False),
        ("bearer wrong", {"Authorization": "Bearer wrong"}, False),
        ("bare token", {"Authorization": token}, False),
        (
            "wrong header, right bearer",
            {_TOKEN_HEADER: "wrong", "Authorization": "Bearer " + token},
            False,
        ),
        ("single-user cookie", {"Cookie": "os_token=" + token}, False),
        ("junk team cookie", {"Cookie": "os_user=junk"}, False),
        (
            "junk team cookie and header",
            {"Cookie": "os_user=junk", _TOKEN_HEADER: token},
            True,
        ),
    ]


def _is_loopback_address(peer: str | None) -> bool:
    """Whether ``peer`` is an IP address in a loopback range (a name is not)."""
    try:
        return ipaddress.ip_address(peer or "").is_loopback
    except ValueError:
        return False


def _team_handler(data_dir: Path, proxies: tuple[str, ...]):
    from openai4s.server import gateway as gateway_mod

    cfg = Config(
        data_dir=data_dir,
        llm=LLMConfig(provider="deepseek", api_key="test-key"),
        max_turns=3,
        host="127.0.0.1",
        port=8760,
        trusted_proxy_origins=proxies,
    )
    cfg.team_mode = True
    cfg.ensure_dirs()
    hub = gateway_mod.WSHub()
    runner = gateway_mod.SessionRunner(cfg, hub)
    return gateway_mod.make_handler(cfg, hub, runner), runner


def test_the_service_identity_needs_a_loopback_peer_and_no_proxy(tmp_path):
    """TEAM-LOOPBACK-SERVICE, proven on: 14 peer addresses (the two loopback
    spellings a socket reports, other loopback and mapped spellings, the
    unspecified addresses, private, documentation and link-local addresses, a
    host name, empty and absent) x 15 ways of presenting or not presenting the
    daemon token in headers and cookies x {no trusted proxy, one}: 420
    requests to the team guard's identity resolution on a real team-mode
    handler (the method, not a route: no request reaches a backend).

    The service identity is granted only to a loopback peer presenting the
    token with no trusted proxy configured; and it is granted to
    127.0.0.1 and ::1 whenever they present it with no proxy."""
    granted = 0
    for proxies in ((), ("https://lab.example",)):
        data_dir = tmp_path / ("proxy" if proxies else "direct")
        handler_cls, runner = _team_handler(data_dir, proxies)
        try:
            token = local_auth.read_token(data_dir)
            assert token
            for peer in _PEERS:
                for label, headers, presents in _presentations(token):
                    handler = handler_cls.__new__(handler_cls)
                    if peer is None:
                        handler.client_address = ()
                    elif ":" in peer:
                        handler.client_address = (peer, 50000, 0, 0)
                    else:
                        handler.client_address = (peer, 50000)
                    message = http.client.HTTPMessage()
                    for name, value in headers.items():
                        message[name] = value
                    handler.headers = message
                    identity = handler._team_identity_from_request()
                    case = (peer, label, proxies)
                    if identity is SERVICE_IDENTITY:
                        granted += 1
                        assert _is_loopback_address(peer), case
                        assert presents and not proxies, case
                    else:
                        assert identity is None, case
                        assert not (
                            presents and not proxies and peer in _LOOPBACK_AS_ACCEPTED
                        ), case
        finally:
            runner.close()
    assert granted == 2 * 4


# --------------------------------------------------------------------------- #
#  UPD-WITNESS-ORDER
# --------------------------------------------------------------------------- #

_D1 = "1" * 64
_D2 = "2" * 64
_STATES = (None, _D1, _D2, "not-a-digest")
_ARTIFACTS = ("pkg.whl", "bundle.tar.gz", "other.zip")


def test_a_manifest_only_digest_needs_the_wheel_agreed_by_both():
    """UPD-WITNESS-ORDER, proven on: for each of 3 artifact names (a wheel, a
    bundle, another file) every PyPI state x every SHA256SUMS state from
    {absent, digest 1, digest 2, malformed} (16^3 = 4,096 pairs of maps), x
    the wheel named being the first artifact or one neither map describes, x
    single witness allowed or not: 16,384 calls to ``agree``, and each
    agreement asked ``digest_for`` the 3 names and one unknown name.

    ``agree`` refuses (UpdateRefusal, nothing else) or returns witnesses for
    which every shared name carries one digest; ``digest_for`` answers a name
    PyPI describes from PyPI, and answers a name only SHA256SUMS describes
    only when the wheel was in both maps with the same digest. And it does
    answer such names, so the rule is not vacuous."""
    manifest_only_answers = 0
    for states in itertools.product(itertools.product(_STATES, _STATES), repeat=3):
        pypi = {n: s[0] for n, s in zip(_ARTIFACTS, states) if s[0] is not None}
        github = {n: s[1] for n, s in zip(_ARTIFACTS, states) if s[1] is not None}
        for wheel in ("pkg.whl", "absent.whl"):
            for single in (False, True):
                try:
                    witnesses = verify.agree(
                        "1.2.3", pypi, github, wheel=wheel, allow_single_witness=single
                    )
                except UpdateRefusal:
                    continue
                for name in set(pypi) & set(github):
                    assert pypi[name] == github[name], (pypi, github)
                wheel_agreed = (
                    wheel in pypi and wheel in github and pypi[wheel] == github[wheel]
                )
                for name in (*_ARTIFACTS, "unknown"):
                    try:
                        got = verify.digest_for(witnesses, name)
                    except UpdateRefusal:
                        continue
                    if name in pypi:
                        assert got == pypi[name]
                    else:
                        assert name in github and got == github[name]
                        assert wheel_agreed and not witnesses.single_witness, (
                            pypi,
                            github,
                            wheel,
                            single,
                        )
                        manifest_only_answers += 1
    assert manifest_only_answers > 0


# --------------------------------------------------------------------------- #
#  UPD-DIGEST-STRICT
# --------------------------------------------------------------------------- #

_HEX = "0123456789abcdef"
_A_DIGEST = _HEX * 4
#: Every printable and control ASCII character, plus non-ASCII digits,
#: letters and spaces that a looser pattern would take for hex.
_PROBE_CHARS = [chr(c) for c in range(128)] + [
    "٠",  # ARABIC-INDIC DIGIT ZERO
    "०",  # DEVANAGARI DIGIT ZERO
    "０",  # FULLWIDTH DIGIT ZERO
    "ａ",  # FULLWIDTH LATIN SMALL LETTER A
    "à",
    "а",  # CYRILLIC SMALL LETTER A
    " ",
    " ",
    "\u0085",
    "ᵃ",  # MODIFIER LETTER SMALL A
    "⁰",  # SUPERSCRIPT ZERO
    "²",
    "\U0001d7ce",  # MATHEMATICAL BOLD DIGIT ZERO
]


def _strict_hex(text: object) -> bool:
    """The invariant, stated without a pattern: 64 characters, each one of
    the sixteen lowercase hex digits."""
    return isinstance(text, str) and len(text) == 64 and all(c in _HEX for c in text)


def test_a_digest_is_exactly_64_lowercase_hex_characters():
    """UPD-DIGEST-STRICT, proven on: a 64-character digest with each of its
    64 positions replaced by each of 141 characters (all 128 ASCII, and
    non-ASCII digits, letters, spaces and line separators), each of those
    characters as a one-character prefix and suffix, every all-'a' length
    0..66, the digest upper-cased, and non-string values: 9,379 inputs.
    ``is_digest`` agrees with the character-by-character statement on every
    one."""
    inputs: list[object] = [_A_DIGEST, _A_DIGEST.upper(), None, b"0" * 64, 0, ["a"]]
    for position in range(64):
        for ch in _PROBE_CHARS:
            inputs.append(_A_DIGEST[:position] + ch + _A_DIGEST[position + 1 :])
    for ch in _PROBE_CHARS:
        inputs.extend((ch + _A_DIGEST, _A_DIGEST + ch))
    inputs.extend("a" * n for n in range(67))
    accepted = 0
    for text in inputs:
        assert verify.is_digest(text) is _strict_hex(text), repr(text)
        accepted += _strict_hex(text)
    assert accepted > 1000
