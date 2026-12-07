"""Invariants of the permission rules, settled on stated domains.

P is a proof by exhaustive enumeration of the real code over the whole stated
finite domain; S is a Hypothesis search, which proves nothing; C pins a
counterexample under a strict xfail. ``OPENAI4S_INV_DEPTH=<n>`` raises the
P bounds by ``n`` for a longer run than the gate's.

| id | class | domain |
|---|---|---|
| PERM-BASH-SIMPLE | P | grammar G: one to three words, two words around an operator, a wrapped word, an open quote (71 610 commands) |
| PERM-DENY-VETO | P | every rule set of at most 2 rules over 10 keys x 3 decisions (436 sets), x every fresh deny, x 9 calls (~32 000 checks) |
| PERM-ALLOW-NEVER-WIDER | P | every pattern of length 1..3 over a 9-letter alphabet (819), kept as typed under 3 tools, x 88 hosts (216 216 resolutions) |
| PERM-EDIT-ONE-ROW | P | every sequence of 3 `set_rule` calls over 27 (tool, text, decision) triples (20 439 calls) |
| PERM-RULE-UNIQUE-KEY | P | the same sequences |
| PERM-REQ-ONE-RESOLUTION | P | every sequence of 4 operations over 8 (4 096 sequences), for an open and an expired request |
| PERM-REQ-DIGEST | S | Hypothesis: actions with shuffled and repeated resource keys |
| PERM-LITERAL-PATTERN | P | every non-empty text of length <= 3 over an 8-letter alphabet (584), x every text of that domain (~342 000 matches) |
| PERM-INSTALL-NEVER-ALLOWED | P | grammar of install commands (6 125) x 5 standing allow rules, and the two install tools |
| PERM-RANK-TOTAL | C | two equal-rank rules saved in one millisecond |
| PERM-PREFIX-STEM | P | every stem of length <= 3 over a 6-letter alphabet (259) x every text of length <= 4 (1 555): ~403 000 matches |
| PERM-PREFIX-STEM | C | the stem `[*]`: two texts beyond the glob, not one |
"""

from __future__ import annotations

import fnmatch
import itertools
import os
import sqlite3
import threading

import pytest
from hypothesis import given
from hypothesis import strategies as st

from openai4s.egress import rule_pattern
from openai4s.storage.permissions import (
    InstallRuleRefused,
    NetworkRuleRefused,
    PermissionRuleRepository,
    RuleChangeRefused,
    bash_command_is_simple,
    installs_packages,
    literal_permission_pattern,
    network_rule_text,
    perm_match,
    permission_action_digest,
)
from openai4s.store import _SCHEMA

#: Added to every P bound for a longer run than the gate's.
DEPTH = int(os.environ.get("OPENAI4S_INV_DEPTH", "0") or 0)

NET = "request_network_access"
REFUSALS = (RuleChangeRefused, NetworkRuleRefused, InstallRuleRefused)


def _repository(clock=None):
    """The real repository on a private in-memory database with the real schema."""

    connection = sqlite3.connect(":memory:")
    connection.row_factory = sqlite3.Row
    connection.executescript(_SCHEMA)
    ticks = itertools.count(1000)
    repository = PermissionRuleRepository(
        connection,
        threading.RLock(),
        clock_ms=clock or (lambda: next(ticks)),
        get_setting=lambda key, default=None: default,
        set_setting=lambda key, value: None,
    )
    return connection, repository


def _strings(alphabet, longest, shortest=0):
    for length in range(shortest, longest + 1):
        for letters in itertools.product(alphabet, repeat=length):
            yield "".join(letters)


def _rows(connection, table="permission_rules", key="rule_id"):
    return {row[key]: dict(row) for row in connection.execute(f"SELECT * FROM {table}")}


def _restore(connection, rows, table="permission_rules"):
    connection.execute(f"DELETE FROM {table}")
    for row in rows.values():
        names = list(row)
        connection.execute(
            f"INSERT INTO {table}({','.join(names)}) "
            f"VALUES({','.join('?' for _ in names)})",
            [row[name] for name in names],
        )
    connection.commit()


# ---------------------------------------------------------------------------
# PERM-BASH-SIMPLE
# ---------------------------------------------------------------------------

#: Words with no operator outside quotes: plain words, quoted words carrying
#: each operator character, and operator characters after a backslash.
_WORDS = (
    "a",
    "-x",
    "a=b",
    "./a.b",
    "'a;b'",
    "'a|b'",
    "'&&'",
    "'(a)'",
    "'<a>'",
    "'`a`'",
    "'$(a)'",
    "'\"'",
    "'\\'",
    "'a\nb'",
    '"a;b"',
    '"a|b"',
    '"(a)&"',
    '"<>"',
    '"\\""',
    '"\'"',
    '"\\\\"',
    '"a\nb"',
    "\\;",
    "\\|",
    "\\&",
    "\\(",
    "\\>",
    "\\'",
    '\\"',
    "a'b;c'\"d|e\"",
)
#: What joins or redirects two commands.
_OPERATORS = (";", "&&", "||", "|", "|&", "&", ">", "<", ">>", "&>", "2>&1", "\n")
#: What runs a word as a command of its own.
_WRAPPERS = (
    "({})",
    "$({})",
    "`{}`",
    '"$({})"',
    '"`{}`"',
    "<({})",
    "{} &",
)


def _bash_grammar():
    """(command, simple?) for every command of the grammar G."""

    for count in range(1, 4):
        for words in itertools.product(_WORDS, repeat=count):
            yield " ".join(words), True
    for left, operator, right in itertools.product(_WORDS, _OPERATORS, _WORDS):
        for before, after in itertools.product(("", " "), repeat=2):
            yield f"{left}{before}{operator}{after}{right}", False
    for word, wrapper in itertools.product(_WORDS, _WRAPPERS):
        yield wrapper.format(word), False
        yield "a " + wrapper.format(word), False
    for word in _WORDS:
        yield word + " '", False
        yield word + ' "', False


def test_perm_bash_simple_agrees_with_the_grammar():
    """PERM-BASH-SIMPLE, P on the grammar G (71 610 commands).

    G: one to three words of ``_WORDS`` joined by spaces is one simple
    command; two words of ``_WORDS`` around an operator of ``_OPERATORS``
    (with or without spaces), a word inside a subshell, a substitution or
    a process substitution or sent to the background, and a word followed
    by a quote that is never closed are not. ``_WORDS`` holds plain words,
    single- and double-quoted words that carry each operator character,
    and operator characters after a backslash. ``bash_command_is_simple``
    answers every command of G as G does.
    """

    wrong = [
        (command, simple)
        for command, simple in _bash_grammar()
        if bash_command_is_simple(command) != simple
    ]
    assert wrong == []


# ---------------------------------------------------------------------------
# PERM-DENY-VETO
# ---------------------------------------------------------------------------

#: (scope, scope_id, tool, pattern): ten keys a rule can be saved under.
_KEYS = (
    ("global", "", "bash", "*"),
    ("global", "", "bash", "a *"),
    ("conversation", "r1", "bash", "a b"),
    ("project", "p1", "*", "*"),
    ("global", "", "ba*", "*b"),
    ("conversation", "r1", NET, "example.org"),
    ("global", "", NET, "*.example.org"),
    ("project", "p1", "request_*", "*"),
    ("global", "", "web_fetch", "example.org"),
    ("conversation", "r2", "*", "*"),
)
#: (tool, target, root_frame_id, project_id): calls the rules are asked about.
_CALLS = (
    ("bash", "a b", "r1", "p1"),
    ("bash", "a; b", "r1", "p1"),
    ("bash", "pip install x", "r1", "p1"),
    ("bash", "ab", None, None),
    (NET, "example.org", "r1", "p1"),
    (NET, "x.example.org", "r1", None),
    ("web_fetch", "example.org", "r1", "p1"),
    ("web_fetch", "www.example.org", None, "p1"),
    ("read_file", "x.env", "r2", None),
)


def _save(repository, key, decision):
    scope, scope_id, tool, pattern = key
    return repository.set_rule(
        scope=scope, scope_id=scope_id, tool=tool, pattern=pattern, decision=decision
    )


def _answers(repository):
    return [
        repository.resolve(
            tool=tool, pattern_input=target, root_frame_id=root, project_id=project
        )
        for tool, target, root, project in _CALLS
    ]


def test_perm_deny_is_a_veto_and_inert_where_it_does_not_match():
    """PERM-DENY-VETO, P: every rule set S of at most ``2 + DEPTH`` rules.

    S ranges over every set of distinct keys of ``_KEYS`` (three scopes,
    tools by name and by glob, network and fetch rules), each with each of
    the three decisions; d over every deny whose key S does not hold; the
    call over ``_CALLS``. With ``alone`` the answer for ``{d}``:
    ``alone == deny`` implies the answer for ``S + {d}`` is deny (a veto),
    and otherwise ``S + {d}`` answers as ``S`` does (inert). Together: adding
    a deny never turns an answer into allow or ask. All through the real
    ``set_rule`` and ``resolve``.
    """

    connection, repository = _repository()
    alone = {}
    for key in _KEYS:
        rule_id = _save(repository, key, "deny")
        alone[key] = _answers(repository)
        repository.delete_rule(rule_id)
    assert (
        connection.execute("SELECT COUNT(*) FROM permission_rules").fetchone()[0] == 0
    )

    checked = 0
    for size in range(0, 3 + DEPTH):
        for keys in itertools.combinations(_KEYS, size):
            for decisions in itertools.product(("allow", "ask", "deny"), repeat=size):
                connection.execute("DELETE FROM permission_rules")
                for key, decision in zip(keys, decisions):
                    _save(repository, key, decision)
                before = _answers(repository)
                for deny in _KEYS:
                    if deny in keys:
                        continue
                    rule_id = _save(repository, deny, "deny")
                    after = _answers(repository)
                    repository.delete_rule(rule_id)
                    for call, was, now, single in zip(
                        _CALLS, before, after, alone[deny]
                    ):
                        expected = "deny" if single == "deny" else was
                        assert now == expected, (keys, decisions, deny, call)
                        checked += 1
    assert checked > 30_000


# ---------------------------------------------------------------------------
# PERM-ALLOW-NEVER-WIDER
# ---------------------------------------------------------------------------

_PATTERN_LETTERS = ("a", "A", ".", "*", "?", "[", "]", ":", "1")
_HOSTS = (
    *_strings(("a", ".", "1", ":"), 3, shortest=1),
    "a.a.a",
    "1.1.1.1",
    "::1",
    "example.org",
)


def test_perm_an_allow_kept_as_typed_never_answers_wider_than_either_reading():
    """PERM-ALLOW-NEVER-WIDER, P: every pattern t of length <= ``3 + DEPTH``.

    t over ``_PATTERN_LETTERS`` (a letter in both cases, the glob
    characters, a dot, a colon, a digit), kept as typed in one allow row:
    as a ``request_network_access`` row saved before patterns were stored
    as hosts, and as the rows ``set_rule`` keeps as typed because their
    tool covers the card (``*``, ``request_*``). For every host h of
    ``_HOSTS`` (88): if ``resolve`` allows h, then t matches h as typed AND
    the stored reading ``rule_pattern(t)`` matches h.
    """

    connection, repository = _repository()
    checked = 0
    for pattern in _strings(_PATTERN_LETTERS, 3 + DEPTH, shortest=1):
        stored = rule_pattern(pattern)
        for tool in (NET, "*", "request_*"):
            connection.execute("DELETE FROM permission_rules")
            connection.execute(
                "INSERT INTO permission_rules VALUES('r','global','',?,?,'allow',1,1)",
                (tool, pattern),
            )
            for host in _HOSTS:
                if repository.resolve(tool=NET, pattern_input=host) == "allow":
                    assert perm_match(host, pattern), (tool, pattern, host)
                    assert perm_match(host, stored), (tool, pattern, stored, host)
                    checked += 1
    assert checked > 1_000


# ---------------------------------------------------------------------------
# PERM-EDIT-ONE-ROW, PERM-RULE-UNIQUE-KEY
# ---------------------------------------------------------------------------

#: Texts typed for the network card: a name in capitals, its stored form, a
#: URL, character classes in both cases, a glob, a range (refused), a
#: bracketed class; and a bash text.
_EDIT_TEXTS = (
    (NET, "Example.ORG"),
    (NET, "example.org"),
    (NET, "https://example.org/x"),
    (NET, "[!A-Z]*.Example.ORG"),
    (NET, "[!a-z]*.example.org"),
    (NET, "*.example.org"),
    (NET, "10.0.0.0/8"),
    (NET, "[::1]*"),
    ("bash", "a *"),
)
_EDITS = tuple(
    (tool, text, decision)
    for tool, text in _EDIT_TEXTS
    for decision in ("allow", "deny", "ask")
)


#: Rows an earlier build kept as typed (``set_rule`` stores neither text so).
_KEPT_AS_TYPED = (
    ("kept-1", "Example.ORG", "deny"),
    ("kept-2", "[::1]*", "allow"),
)


def _stored(tool, text, decision):
    return network_rule_text(text, decision) if tool == NET else text


@pytest.mark.parametrize("start", ["empty", "kept_as_typed"])
def test_perm_set_rule_changes_one_row_or_nothing(start):
    """PERM-EDIT-ONE-ROW and PERM-RULE-UNIQUE-KEY, P: every sequence of
    ``3 + DEPTH`` ``set_rule`` calls over ``_EDITS`` (27 triples of tool,
    text and decision; 20 439 calls in all), from an empty table and from
    one holding the two network rows of ``_KEPT_AS_TYPED``.

    After each call: either it raised one of the three refusals and the
    table is unchanged, byte for byte; or it returned a rule id, exactly
    that row was inserted or changed, no other row changed, the row holds
    the decision sent and the text ``network_rule_text`` stores for it
    (the text as sent for another tool). No other exception, so no call
    ever runs into the unique key. Then:

    * sending the stored text with the stored decision finds the same row
      and changes nothing but its time;
    * where the call changed the decision of a row that was there, sending
      the row's new text back with its old decision gives the row it was,
      its text as that decision stores it today; it may be refused (with
      nothing written) only for a row that held a text this build does
      not store.
    """

    connection, repository = _repository()
    if start == "kept_as_typed":
        for rule_id, text, decision in _KEPT_AS_TYPED:
            connection.execute(
                "INSERT INTO permission_rules VALUES(?,'global','',?,?,?,1,1)",
                (rule_id, NET, text, decision),
            )
        connection.commit()
    calls = 0

    def explore(depth):
        nonlocal calls
        if depth == 0:
            return
        start = _rows(connection)
        for tool, text, decision in _EDITS:
            _restore(connection, start)
            calls += 1
            try:
                rule_id = repository.set_rule(
                    scope="global", tool=tool, pattern=text, decision=decision
                )
            except REFUSALS:
                assert _rows(connection) == start, (start, tool, text, decision)
                continue
            after = _rows(connection)
            changed = {
                key
                for key in start.keys() | after.keys()
                if start.get(key) != after.get(key)
            }
            assert changed == {rule_id}, (start, tool, text, decision)
            row = after[rule_id]
            assert (row["tool"], row["pattern"], row["decision"]) == (
                tool,
                _stored(tool, text, decision),
                decision,
            )
            if rule_id in start:
                was = start[rule_id]
                assert (was["scope"], was["tool"], was["created_at"]) == (
                    row["scope"],
                    row["tool"],
                    row["created_at"],
                )
            # Re-sent as stored: the same row, nothing but its time changed.
            again = repository.set_rule(
                scope="global", tool=tool, pattern=row["pattern"], decision=decision
            )
            assert again == rule_id
            resent = _rows(connection)
            assert {k: v for k, v in resent[rule_id].items() if k != "updated_at"} == {
                k: v for k, v in row.items() if k != "updated_at"
            }
            assert {k: v for k, v in resent.items() if k != rule_id} == {
                k: v for k, v in after.items() if k != rule_id
            }
            if rule_id in start and start[rule_id]["decision"] != decision:
                was = start[rule_id]
                stored_so = was["pattern"] == _stored(
                    tool, was["pattern"], was["decision"]
                )
                before = _rows(connection)
                try:
                    back = repository.set_rule(
                        scope="global",
                        tool=tool,
                        pattern=row["pattern"],
                        decision=was["decision"],
                    )
                except REFUSALS:
                    # Only a row kept as typed may refuse to come back.
                    assert not stored_so, (was, row)
                    assert _rows(connection) == before
                else:
                    restored = _rows(connection)[back]
                    assert back == rule_id
                    assert (restored["pattern"], restored["decision"]) == (
                        _stored(tool, was["pattern"], was["decision"]),
                        was["decision"],
                    )
                _restore(connection, after)
            explore(depth - 1)

    explore(3 + DEPTH)
    keys = connection.execute(
        "SELECT COUNT(*) FROM (SELECT DISTINCT scope, scope_id, tool, pattern "
        "FROM permission_rules)"
    ).fetchone()[0]
    assert (
        keys
        == connection.execute("SELECT COUNT(*) FROM permission_rules").fetchone()[0]
    )
    assert calls > 1_000


# ---------------------------------------------------------------------------
# PERM-REQ-ONE-RESOLUTION
# ---------------------------------------------------------------------------

_ACTION = {"tool": "bash", "target": "a b", "canonical_arguments": {"command": "a b"}}
_OTHER = {"tool": "bash", "target": "a b", "canonical_arguments": {"command": "a c"}}
_TERMINAL = ("allowed", "denied", "timed_out", "cancelled")
_REQUEST_OPS = (
    *(("resolve", state, None) for state in _TERMINAL),
    ("resolve", "allowed", "after_restart"),
    ("activate", None, None),
    ("consume", "same", None),
    ("consume", "other", None),
)


def _request_op(repository, op):
    kind, what, context = op
    if kind == "resolve":
        return repository.resolve_request(
            "d1",
            state=what,
            scope="once",
            resolution_context=context,
            continuation_required=False,
        )
    if kind == "activate":
        return repository.activate_restart_continuation("d1", expires_at=10**12)
    action = _ACTION if what == "same" else _OTHER
    return repository.consume_restart_once_grant(
        root_frame_id="r1",
        project_id="p1",
        tool=action["tool"],
        target=action["target"],
        canonical_arguments=action["canonical_arguments"],
    )


@pytest.mark.parametrize("expires_at", [None, 1], ids=["open", "expired"])
def test_perm_a_request_is_resolved_once_and_a_restart_grant_used_once(expires_at):
    """PERM-REQ-ONE-RESOLUTION, P: every sequence of ``4 + DEPTH`` operations
    of ``_REQUEST_OPS`` (resolve to each terminal state, resolve allowed after
    a restart, activate the continuation, consume it for the same action and
    for another), on one request that is open or already expired.

    The state leaves ``pending`` once and never changes again; a second
    resolution to another state raises and writes nothing; one to the same
    state writes nothing. A restart grant is consumed at most once, only
    for an allowed after-restart request that was activated, and never for
    another action.
    """

    connection, repository = _repository()
    repository.create_request(
        decision_id="d1",
        root_frame_id="r1",
        project_id="p1",
        tool=_ACTION["tool"],
        target=_ACTION["target"],
        canonical_arguments=_ACTION["canonical_arguments"],
        expires_at=expires_at,
    )
    table, key = "permission_requests", "decision_id"
    sequences = 0

    def explore(depth, consumed):
        nonlocal sequences
        if depth == 0:
            sequences += 1
            return
        start = _rows(connection, table, key)
        for op in _REQUEST_OPS:
            _restore(connection, start, table)
            was = start["d1"]
            try:
                answer = _request_op(repository, op)
                failed = False
            except RuntimeError:
                answer, failed = None, True
            now = _rows(connection, table, key)["d1"]
            kind, what, _context = op
            if failed:
                assert now == was, op
            if was["state"] != "pending":
                assert now["state"] == was["state"], op
                if kind == "resolve":
                    assert failed == (what != was["state"]), op
                    assert now == was, op
            elif kind == "resolve":
                expected = "timed_out" if what == "allowed" and expires_at else what
                assert now["state"] == expected, op
            used = kind == "consume" and answer is not None
            if used:
                assert what == "same" and not consumed, op
                assert was["state"] == "allowed", op
                assert was["resolution_context"] == "after_restart", op
                assert was["continuation_expires_at"] is not None, op
                assert now["continuation_consumed_at"] is not None, op
            explore(depth - 1, consumed or used)

    explore(4 + DEPTH, False)
    assert sequences == len(_REQUEST_OPS) ** (4 + DEPTH)


# ---------------------------------------------------------------------------
# PERM-REQ-DIGEST
# ---------------------------------------------------------------------------

_json = st.recursive(
    st.none() | st.booleans() | st.integers() | st.text(max_size=8),
    lambda inner: st.lists(inner, max_size=3)
    | st.dictionaries(st.text(max_size=4), inner, max_size=3),
    max_leaves=8,
)


@given(
    root=st.none() | st.text(min_size=1, max_size=6),
    project=st.none() | st.text(min_size=1, max_size=6),
    tool=st.text(min_size=1, max_size=6),
    target=st.text(max_size=12),
    side_effect=st.none() | st.sampled_from(["read", "write", "network"]),
    resources=st.lists(st.text(min_size=1, max_size=4), max_size=5),
    dangerous=st.booleans(),
    arguments=_json,
    order=st.randoms(use_true_random=False),
)
def test_perm_request_digest_round_trips_through_its_stored_envelope(
    root, project, tool, target, side_effect, resources, dangerous, arguments, order
):
    """PERM-REQ-DIGEST, S (a search, not a proof): Hypothesis actions.

    The digest stored with a request equals the digest recomputed from the
    stored row (``request_action_digest``), and equals the digest of the
    same action with its resource keys shuffled and repeated: the identity
    is the action, not the order its keys were listed in.
    """

    _connection, repository = _repository()
    row = repository.create_request(
        decision_id="d1",
        root_frame_id=root,
        project_id=project,
        tool=tool,
        target=target,
        side_effect_class=side_effect,
        resource_keys=resources,
        dangerous=dangerous,
        canonical_arguments=arguments,
    )
    assert repository.request_action_digest("d1") == row["action_digest"]
    shuffled = resources + resources[:1]
    order.shuffle(shuffled)
    _arguments, digest = permission_action_digest(
        root_frame_id=root,
        project_id=project,
        tool=tool,
        target=target,
        side_effect_class=side_effect,
        resource_keys=shuffled,
        dangerous=dangerous,
        canonical_arguments=arguments,
    )
    assert digest == row["action_digest"]


# ---------------------------------------------------------------------------
# PERM-LITERAL-PATTERN
# ---------------------------------------------------------------------------


def test_perm_a_literal_pattern_matches_its_text_alone():
    """PERM-LITERAL-PATTERN, P: every non-empty text t of length <= ``3 + DEPTH``
    over ``* ? [ ] ! - a`` and the space (the glob metacharacters, what a
    class is written with, a letter), against every text u of length
    <= ``3 + DEPTH`` over the same letters (about 340 000 matches):
    ``perm_match(u, literal_permission_pattern(t))`` holds iff u is t or the
    pattern itself.
    """

    letters = ("*", "?", "[", "]", "!", "-", "a", " ")
    texts = list(_strings(letters, 3 + DEPTH))
    for text in texts:
        if not text:
            continue
        pattern = literal_permission_pattern(text)
        for other in (*texts, pattern):
            assert perm_match(other, pattern) == (other in (text, pattern)), (
                text,
                other,
            )


# ---------------------------------------------------------------------------
# PERM-INSTALL-NEVER-ALLOWED
# ---------------------------------------------------------------------------

_MANAGERS = (
    "pip",
    "pip3",
    "pip3.12",
    "pipx",
    "uv",
    "poetry",
    "conda",
    "mamba",
    "micromamba",
    "npm",
    "pnpm",
    "yarn",
    "gem",
    "cargo",
    "apt",
    "apt-get",
    "brew",
)


def _install_commands():
    """Install commands: a prefix, a manager, an option or none, ``env`` or
    ``tool`` or neither, an install verb, an argument or none; and R's
    installers inside ``Rscript -e``."""

    for prefix, manager, option, sub, verb, argument in itertools.product(
        ("", "python3 -m ", "/usr/bin/", "a && ", "a;"),
        _MANAGERS,
        ("", "-q "),
        ("", "env ", "tool "),
        ("install", "add", "sync", "create", "ci", "i"),
        ("", " x"),
    ):
        yield f"{prefix}{manager} {option}{sub}{verb}{argument}"
    for call in (
        "install.packages('x')",
        "install.packages ('x')",
        "BiocManager::install('x')",
        "remotes::install_github('a/x')",
        "devtools::install_local('.')",
    ):
        yield f'Rscript -e "{call}"'


def test_perm_a_package_install_is_never_allowed():
    """PERM-INSTALL-NEVER-ALLOWED, P on the install grammar (6 125 commands,
    ``_install_commands``) x 5 standing allow rules.

    Each command is read as an install; no allow rule answers it (``*``,
    ``<manager> *``, ``a *``, the command as a literal pattern, an allow
    for every tool), so ``resolve`` never says allow; and
    ``set_rule`` refuses to save an allow whose pattern is the command, with
    nothing written. ``env_setup`` and ``env_create_task`` are never allowed
    whatever their target.
    """

    connection, repository = _repository()
    for command in _install_commands():
        assert installs_packages("bash", command), command
        manager = command.split()[0]
        rules = (
            ("bash", "*"),
            ("bash", f"{manager} *"),
            ("bash", "a *"),
            ("bash", literal_permission_pattern(command)),
            ("*", "*"),
        )
        for tool, pattern in rules:
            connection.execute("DELETE FROM permission_rules")
            connection.execute(
                "INSERT INTO permission_rules VALUES('r','global','',?,?,'allow',1,1)",
                (tool, pattern),
            )
            assert repository.resolve(tool="bash", pattern_input=command) != "allow", (
                command,
                pattern,
            )
        connection.execute("DELETE FROM permission_rules")
        with pytest.raises(InstallRuleRefused):
            repository.set_rule(
                scope="global", tool="bash", pattern=command, decision="allow"
            )
        assert (
            connection.execute("SELECT COUNT(*) FROM permission_rules").fetchone()[0]
            == 0
        )
    for tool in ("env_setup", "env_create_task"):
        for target in ("", "*", "numpy", "a b"):
            connection.execute("DELETE FROM permission_rules")
            connection.execute(
                "INSERT INTO permission_rules VALUES('r','global','','*','*','allow',1,1)"
            )
            assert repository.resolve(tool=tool, pattern_input=target) != "allow"
            with pytest.raises(InstallRuleRefused):
                repository.set_rule(
                    scope="global", tool=tool, pattern=target, decision="allow"
                )


# ---------------------------------------------------------------------------
# PERM-RANK-TOTAL
# ---------------------------------------------------------------------------


@pytest.mark.xfail(
    strict=True,
    reason=(
        "PERM-RANK-TOTAL counterexample: two rules of one scope and tool whose "
        "patterns have one length and both match ('a*' allow, '*b' ask for "
        "'ab'), saved in the same millisecond, rank equal; the one the table "
        "returns first answers, so the answer depends on the order they were "
        "saved in"
    ),
)
def test_perm_the_answer_does_not_depend_on_the_order_rules_were_saved():
    """PERM-RANK-TOTAL, C: ``resolve`` is the same for one rule set saved in
    either order. Counterexample pinned: 'a*' allow and '*b' ask at one time.
    """

    answers = set()
    for order in ((("a*", "allow"), ("*b", "ask")), (("*b", "ask"), ("a*", "allow"))):
        _connection, repository = _repository(clock=lambda: 1000)
        for pattern, decision in order:
            repository.set_rule(
                scope="global", tool="bash", pattern=pattern, decision=decision
            )
        answers.add(repository.resolve(tool="bash", pattern_input="ab"))
    assert len(answers) == 1, answers


# ---------------------------------------------------------------------------
# PERM-PREFIX-STEM
# ---------------------------------------------------------------------------


_STEM_LETTERS = ("a", " ", "*", "?", "[", "]")


def _beyond_the_glob(stem, texts):
    """The texts ``<stem> *`` matches that its glob and its own text do not."""

    pattern = f"{stem} *"
    return [
        text
        for text in texts
        if perm_match(text, pattern)
        and text != pattern
        and not fnmatch.fnmatchcase(text, pattern)
    ]


def test_perm_a_prefix_rule_adds_at_most_the_one_text_its_stem_names():
    """PERM-PREFIX-STEM, P: every stem of length <= ``3 + DEPTH`` over
    ``a``, the space, ``*``, ``?``, ``[`` and ``]``, as the rule
    ``<stem> *``, against every text of length <= ``4 + DEPTH`` over the same
    letters (about 400 000 matches).

    Beyond what the glob matches (and the pattern's own text), the rule
    matches the stem as written and at most one text the stem matches as a
    glob, nothing else; for a stem of letters and spaces that is not blank,
    exactly that stem. So a stem with a wildcard of its own adds nothing.
    """

    texts = list(_strings(_STEM_LETTERS, 4 + DEPTH))
    for stem in _strings(_STEM_LETTERS, 3 + DEPTH):
        extra = _beyond_the_glob(stem, texts)
        for text in extra:
            assert text == stem or fnmatch.fnmatchcase(text, stem), (stem, text)
        assert len([text for text in extra if text != stem]) <= 1, (stem, extra[:5])
        if set(stem) <= {"a", " "} and stem.strip():
            assert extra == [stem], (stem, extra)


@pytest.mark.xfail(
    strict=True,
    reason=(
        "PERM-PREFIX-STEM counterexample: the rule '[*] *' matches both '*' "
        "(what its stem stands for) and '[*]' (the stem as written), two texts "
        "beyond its glob where the matcher's docstring says one"
    ),
)
def test_perm_a_prefix_rule_adds_exactly_one_text():
    """PERM-PREFIX-STEM, C: '<stem> *' adds exactly one matched text.
    Counterexample pinned: the stem '[*]', a literal star written as a class.
    """

    texts = list(_strings(_STEM_LETTERS, 4))
    assert len(_beyond_the_glob("[*]", texts)) <= 1
