#!/usr/bin/env python3
"""Build the OpenAI4S standard-library reference: a static, bilingual HTML book.

The book documents what a cell and a person at a terminal can call: the
in-kernel ``host`` library, the native JSON tools, the ``openai4s`` commands and
the environment variables the package reads. Every signature, description,
schema and option on its pages is read from the importable package when the
book is built. What is written by hand lives in ``docs/std/``: how the ``host``
functions are grouped (``book.json``), the Chinese text of every item
(``zh.md``), the examples (``examples.md``) and the chapter prose.

``--check`` holds those hand-written files to the source: an item that is not
placed in the book, a Chinese entry that is missing or was written against a
docstring that has since changed, an entry that names something that no longer
exists, or an example that no longer matches the signature it calls, each fail
it. ``tests/test_std_book.py`` runs it, so the book cannot fall behind the API
without a test saying so.

Stdlib only. Usage::

    uv run python scripts/build_std_book.py --out /tmp/std      # build
    uv run python scripts/build_std_book.py --check             # verify sources
    uv run python scripts/build_std_book.py --restamp host.llm  # after re-translating
"""

from __future__ import annotations

import argparse
import ast
import atexit
import dataclasses
import hashlib
import html
import inspect
import io
import json
import keyword
import os
import posixpath
import re
import shutil
import subprocess
import sys
import tempfile
import tokenize
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

ROOT = Path(__file__).resolve().parents[1]
BOOK = ROOT / "docs" / "std"
REPOSITORY = "https://github.com/PKU-YuanGroup/OpenAI4S"
LANGS = ("en", "zh")
MARKER = ".openai4s-std-book"

#: The files a build needs beside the package itself.
CHAPTERS = ("index", "host", "tools", "cli", "config")


# --------------------------------------------------------------------------
# Runtime isolation
# --------------------------------------------------------------------------


def isolate_runtime() -> None:
    """Import the package from this checkout, away from any real data dir.

    The CLI and tool modules read configuration at import. A build must not
    read a developer's ``.env`` or create ``~/.openai4s``, and it must describe
    the tree this script sits in rather than another installed copy.
    """
    os.environ.setdefault("OPENAI4S_SKIP_DOTENV", "1")
    # The CLI words its own help by locale; a build is the same everywhere.
    os.environ["OPENAI4S_LANG"] = "en"
    if not os.environ.get("OPENAI4S_DATA_DIR"):
        scratch = tempfile.mkdtemp(prefix="openai4s-std-book-")
        os.environ["OPENAI4S_DATA_DIR"] = scratch
        atexit.register(shutil.rmtree, scratch, ignore_errors=True)
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    import openai4s

    origin = Path(inspect.getfile(openai4s)).resolve()
    if ROOT not in origin.parents:
        raise SystemExit(
            f"build_std_book: `openai4s` resolved to {origin}, outside {ROOT}; "
            "run it with this checkout's interpreter"
        )


# --------------------------------------------------------------------------
# Text helpers
# --------------------------------------------------------------------------

_TICKET = r"[A-Z]\d?-(?:[A-Z]+-)?\d+"
_TICKET_PAREN = re.compile(rf"\s*\((?:{_TICKET})(?:\s*/\s*{_TICKET})*\)")
_TICKET_LEAD = re.compile(rf"(?m)^(?:{_TICKET})(?:/{_TICKET})*:\s+(\S)")


def digest(text: str) -> str:
    """Identity of an English description, insensitive to re-wrapping."""
    return hashlib.sha256(" ".join(text.split()).encode("utf-8")).hexdigest()[:10]


def public_text(doc: str) -> str:
    """A docstring without the internal ticket ids it cites.

    ``(G-71)`` and a leading ``R2-10:`` point at a tracker a reader of the book
    cannot open. The digest is taken over the raw text, so this is display only.
    """
    text = _TICKET_PAREN.sub("", doc)
    return _TICKET_LEAD.sub(lambda match: match.group(1).upper(), text)


def summary_of(doc: str, *, limit: int = 180) -> str:
    """The first sentence of a description, for index tables and search."""
    first = public_text(doc).strip().split("\n\n", 1)[0]
    first = " ".join(first.split())
    in_code = False
    for index, char in enumerate(first):
        if char == "`":
            in_code = not in_code
            continue
        if in_code:
            continue
        if char in "。！？":
            return first[: index + 1]
        if char in ".!?" and (index + 1 == len(first) or first[index + 1] == " "):
            head = first[: index + 1]
            if re.search(r"\b(?:e\.g|i\.e|vs|etc|cf)\.$", head):
                continue
            return head
    if len(first) <= limit:
        return first.rstrip(":")
    return first[:limit].rsplit(" ", 1)[0] + "…"


def slug(text: str) -> str:
    cleaned = re.sub(r"[^\w一-鿿]+", "-", text.strip().lower()).strip("-")
    return cleaned or "section"


def esc(text: Any) -> str:
    return html.escape(str(text), quote=True)


# --------------------------------------------------------------------------
# The model
# --------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class Param:
    name: str
    kind: str  # positional | keyword | var_positional | var_keyword
    annotation: str
    default: str | None  # source form of the default; None when required


@dataclasses.dataclass
class Item:
    id: str  # stable key: host.llm, host.skills.list, tools.web_fetch
    kind: str  # function method property call index namespace class tool command
    name: str  # last component, as written in code
    display: str  # how a reader writes it: host.llm, job.result, web_fetch
    doc: str = ""
    params: tuple[Param, ...] = ()
    returns: str = ""
    path: str = ""  # repository-relative source file
    line: int = 0
    qualname: str = ""  # qualified name inside `path`
    url: str = ""  # page, relative to a language root; may carry #anchor
    extra: dict[str, Any] = dataclasses.field(default_factory=dict)
    children: list["Item"] = dataclasses.field(default_factory=list)

    @property
    def digest(self) -> str:
        return digest(self.doc)


@dataclasses.dataclass
class Surface:
    version: str
    functions: dict[str, Item]  # host.<name>
    namespaces: dict[str, Item]  # host.<attr>, children = members
    types: dict[str, Item]  # host.<TypeName>, children = members
    unplaced_classes: list[str]
    denied: frozenset[str]
    tools: dict[str, Item]
    tool_groups: list[dict[str, Any]]
    commands: dict[str, Item]
    command_groups: list[tuple[str, tuple[str, ...]]]
    cli_copy: dict[str, dict[str, str]]
    variables: list[dict[str, Any]]

    def items(self) -> Iterable[Item]:
        """Every item that carries a description of its own."""
        for group in (self.functions, self.namespaces, self.types):
            for item in group.values():
                yield item
                yield from item.children
        yield from self.tools.values()
        for command in self.commands.values():
            yield command
            yield from command.children

    def by_id(self) -> dict[str, Item]:
        return {item.id: item for item in self.items()}


# --------------------------------------------------------------------------
# Introspection: host
# --------------------------------------------------------------------------


def _source_of(obj: Any) -> tuple[str, int]:
    try:
        path = Path(inspect.getsourcefile(obj) or "").resolve()
        line = inspect.getsourcelines(obj)[1]
        return path.relative_to(ROOT).as_posix(), line
    except (OSError, TypeError, ValueError):
        return "", 0


def _own_doc(obj: Any) -> str:
    """The docstring written on `obj` itself, never one found on a base class.

    ``inspect.getdoc`` falls back to the base class, and a builtin's docstring
    (``dict.__getitem__``) is worded differently from one Python to the next.
    """
    doc = vars(obj).get("__doc__") if inspect.isclass(obj) else obj.__doc__
    return inspect.cleandoc(doc) if isinstance(doc, str) and doc.strip() else ""


def _default_text(value: Any) -> str:
    if isinstance(value, bool) or value is None:
        return repr(value)
    if isinstance(value, int) and abs(value) >= 100_000:
        return f"{value:_}"
    return repr(value).replace("'", '"') if isinstance(value, str) else repr(value)


def _params(function: Any, rename: Mapping[str, str]) -> tuple[tuple[Param, ...], str]:
    signature = inspect.signature(function)
    kinds = {
        inspect.Parameter.POSITIONAL_ONLY: "positional",
        inspect.Parameter.POSITIONAL_OR_KEYWORD: "positional",
        inspect.Parameter.KEYWORD_ONLY: "keyword",
        inspect.Parameter.VAR_POSITIONAL: "var_positional",
        inspect.Parameter.VAR_KEYWORD: "var_keyword",
    }
    params: list[Param] = []
    for index, parameter in enumerate(signature.parameters.values()):
        if index == 0 and parameter.name in ("self", "cls"):
            continue
        annotation = (
            ""
            if parameter.annotation is inspect.Parameter.empty
            else _type_text(parameter.annotation, rename)
        )
        default = (
            None
            if parameter.default is inspect.Parameter.empty
            else _default_text(parameter.default)
        )
        params.append(Param(parameter.name, kinds[parameter.kind], annotation, default))
    returns = (
        ""
        if signature.return_annotation is inspect.Signature.empty
        else _type_text(signature.return_annotation, rename)
    )
    return tuple(params), returns


def _type_text(annotation: Any, rename: Mapping[str, str]) -> str:
    text = (
        annotation
        if isinstance(annotation, str)
        else getattr(annotation, "__name__", repr(annotation))
    )
    text = text.strip("'\"")
    for private, public in rename.items():
        text = re.sub(rf"\b{re.escape(private)}\b", public, text)
    return text


def _members(cls: type, owner: Item, var: str, rename: Mapping[str, str]) -> list[Item]:
    members: list[Item] = []
    seen: dict[int, str] = {}
    for name, value in vars(cls).items():
        special = name in ("__call__", "__getitem__")
        if name.startswith("_") and not special:
            continue
        if isinstance(value, property):
            function, kind = value.fget, "property"
        elif inspect.isfunction(value):
            function, kind = value, "method"
        else:
            continue
        doc = _own_doc(function)
        if special and not doc:
            continue
        if id(value) in seen:
            members.append(
                Item(
                    id=f"{owner.id}.{name}",
                    kind="alias",
                    name=name,
                    display=f"{var}.{name}",
                    doc=f"Alias of `{seen[id(value)]}`.",
                    extra={"alias_of": seen[id(value)]},
                )
            )
            continue
        seen[id(value)] = name
        params, returns = _params(function, rename) if kind == "method" else ((), "")
        path, line = _source_of(function)
        if name == "__call__":
            kind, display = "call", var
        elif name == "__getitem__":
            kind, display = "index", var
        else:
            display = f"{var}.{name}"
        members.append(
            Item(
                id=f"{owner.id}.{name}",
                kind=kind,
                name=name,
                display=display,
                doc=doc,
                params=params,
                returns=returns,
                path=path,
                line=line,
                qualname=getattr(function, "__qualname__", ""),
            )
        )
    return members


def collect_host(book: Mapping[str, Any]) -> dict[str, Any]:
    from openai4s.sdk import compute as sdk_compute
    from openai4s.sdk import delegation as sdk_delegation
    from openai4s.sdk import host as sdk_host

    type_specs = list(book.get("types", []))
    rename = {spec["class"].split(":", 1)[1]: spec["name"] for spec in type_specs}

    def refuse(method: str, args: list) -> Any:
        raise RuntimeError(f"the book build made a host call: {method}")

    instance = sdk_host.build_host(refuse)
    host_class = type(instance)

    functions: dict[str, Item] = {}
    for name, value in vars(host_class).items():
        if name.startswith("_") or not inspect.isfunction(value):
            continue
        params, returns = _params(value, rename)
        path, line = _source_of(value)
        functions[name] = Item(
            id=f"host.{name}",
            kind="function",
            name=name,
            display=f"host.{name}",
            doc=_own_doc(value),
            params=params,
            returns=returns,
            path=path,
            line=line,
            qualname=value.__qualname__,
            url=f"host/fn.{name}.html",
        )

    namespaces: dict[str, Item] = {}
    namespace_classes: set[type] = set()
    for attr, value in vars(instance).items():
        cls = type(value)
        if attr.startswith("_") or not cls.__module__.startswith("openai4s.sdk."):
            continue
        namespace_classes.add(cls)
        path, line = _source_of(cls)
        item = Item(
            id=f"host.{attr}",
            kind="namespace",
            name=attr,
            display=f"host.{attr}",
            doc=_own_doc(cls),
            path=path,
            line=line,
            qualname=cls.__qualname__,
            url=f"host/{attr}/index.html",
        )
        item.children = _members(cls, item, f"host.{attr}", rename)
        for child in item.children:
            child.url = f"{item.url}#{_anchor(child)}"
        namespaces[attr] = item

    modules = {
        "openai4s.sdk.host": sdk_host,
        "openai4s.sdk.compute": sdk_compute,
        "openai4s.sdk.delegation": sdk_delegation,
    }
    types: dict[str, Item] = {}
    placed: set[type] = {host_class, *namespace_classes}
    for spec in type_specs:
        module_name, class_name = spec["class"].split(":", 1)
        cls = getattr(modules[module_name], class_name, None)
        if not inspect.isclass(cls):
            types[spec["name"]] = Item(
                id=f"host.{spec['name']}",
                kind="class",
                name=spec["name"],
                display=spec["name"],
                extra={"missing": spec["class"]},
            )
            continue
        placed.add(cls)
        path, line = _source_of(cls)
        item = Item(
            id=f"host.{spec['name']}",
            kind="class",
            name=spec["name"],
            display=spec["name"],
            doc=_own_doc(cls),
            path=path,
            line=line,
            qualname=cls.__qualname__,
            url=f"host/class.{spec['name']}.html",
            extra={
                "var": spec.get("var", spec["name"].lower()),
                "bases": [
                    base.__name__
                    for base in cls.__mro__[1:]
                    if base is not object and base.__module__ == "builtins"
                ][:1],
            },
        )
        item.children = _members(cls, item, item.extra["var"], rename)
        for child in item.children:
            child.url = f"{item.url}#{_anchor(child)}"
        types[spec["name"]] = item

    internal = set(book.get("internal_classes", []))
    unplaced = sorted(
        f"{module_name}:{name}"
        for module_name, module in modules.items()
        for name, value in vars(module).items()
        if inspect.isclass(value)
        and value.__module__ == module_name
        and value not in placed
        and f"{module_name}:{name}" not in internal
    )
    return {
        "functions": functions,
        "namespaces": namespaces,
        "types": types,
        "unplaced_classes": unplaced,
        "denied": frozenset(sdk_host._ANALYSIS_DENY),
    }


def _anchor(item: Item) -> str:
    prefix = {"property": "property", "alias": "property"}.get(item.kind, "method")
    return f"{prefix}.{item.name.strip('_')}"


# --------------------------------------------------------------------------
# Introspection: native tools
# --------------------------------------------------------------------------


def collect_tools() -> tuple[dict[str, Item], list[dict[str, Any]]]:
    from openai4s.tools import catalog
    from openai4s.tools.registry import all_tools

    groups = [
        {
            "id": str(group["id"]),
            "always": bool(group["always"]),
            "description": str(group["description"]),
        }
        for group in catalog._GROUPS
    ]
    known = {group["id"] for group in groups}
    tools: dict[str, Item] = {}
    for tool in all_tools():
        cls = type(tool)
        path, line = _source_of(cls)
        group = catalog.SessionToolCatalog._group_for(tool)
        if group not in known:
            group = "core"
        schema = tool.parameters if isinstance(tool.parameters, dict) else {}
        tools[tool.name] = Item(
            id=f"tools.{tool.name}",
            kind="tool",
            name=tool.name,
            display=tool.name,
            doc=str(tool.description or ""),
            path=path,
            line=line,
            qualname=cls.__qualname__,
            url=f"tools/tool.{tool.name}.html",
            extra={
                "group": group,
                "schema": schema,
                "host_method": str(tool.host_method or ""),
                "read_only": bool(tool.read_only),
                "writes_files": bool(tool.writes_files),
                "needs_network": bool(tool.needs_network),
                "requires_approval": bool(tool.requires_approval),
                "dangerous": bool(tool.dangerous),
                "side_effect_class": str(tool.side_effect_class),
            },
        )
    return tools, groups


# --------------------------------------------------------------------------
# Introspection: the command line
# --------------------------------------------------------------------------


def _usage(parser: argparse.ArgumentParser) -> str:
    formatter = argparse.HelpFormatter(prog=parser.prog, width=84)
    formatter.add_usage(
        parser.usage, parser._actions, parser._mutually_exclusive_groups, prefix=""
    )
    return formatter.format_help().strip()


def _help_text(parser: argparse.ArgumentParser, text: str | None) -> str:
    """A description or epilog, laid out the way ``--help`` would print it.

    The default formatter re-wraps the text into one paragraph; a parser that
    asks for `RawDescriptionHelpFormatter` keeps its own line breaks.
    """
    if not text:
        return ""
    if issubclass(parser.formatter_class, argparse.RawDescriptionHelpFormatter):
        return inspect.cleandoc(text)
    return " ".join(text.split())


def _options(parser: argparse.ArgumentParser) -> list[dict[str, Any]]:
    options: list[dict[str, Any]] = []
    for action in parser._actions:
        if isinstance(action, (argparse._HelpAction, argparse._SubParsersAction)):
            continue
        if action.help is argparse.SUPPRESS:
            continue
        flags = list(action.option_strings)
        takes_value = action.nargs != 0
        metavar = ""
        if takes_value:
            raw = action.metavar or (action.dest.upper() if flags else action.dest)
            metavar = "|".join(raw) if isinstance(raw, tuple) else str(raw)
            if action.nargs in ("*", "+", argparse.REMAINDER):
                metavar += " ..."
        default = action.default
        show_default = (
            takes_value
            and default is not None
            and default is not argparse.SUPPRESS
            and default != ""
            and default != []
        )
        text = action.help or ""
        if "%(" in text:
            try:
                text = text % {**vars(action), "prog": parser.prog}
            except (KeyError, TypeError, ValueError):
                pass
        options.append(
            {
                "flags": flags,
                "name": flags[0] if flags else metavar or action.dest,
                "metavar": metavar if flags else "",
                "positional": not flags,
                "required": bool(getattr(action, "required", False)) or not flags,
                "choices": [str(choice) for choice in (action.choices or [])],
                "default": _default_text(default) if show_default else "",
                "help": " ".join(str(text).split()),
            }
        )
    return options


def _subcommands(
    parser: argparse.ArgumentParser, owner: Item, depth: int = 1
) -> list[Item]:
    children: list[Item] = []
    for action in parser._actions:
        if not isinstance(action, argparse._SubParsersAction):
            continue
        helps = {choice.dest: choice.help for choice in action._choices_actions}
        for name, sub in action.choices.items():
            item = Item(
                id=f"{owner.id}.{name}",
                kind="subcommand",
                name=name,
                display=f"{owner.display} {name}",
                doc=" ".join(str(helps.get(name) or "").split()),
                url=f"{owner.url.split('#')[0]}#cmd.{name}",
                extra={
                    "usage": _usage(sub),
                    "description": _help_text(sub, sub.description),
                    "epilog": _help_text(sub, sub.epilog),
                    "options": _options(sub),
                    "depth": depth,
                },
            )
            children.append(item)
            children.extend(_subcommands(sub, item, depth + 1))
    return children


def collect_cli() -> dict[str, Any]:
    import importlib

    from openai4s.cli import lang

    # `openai4s.cli` rebinds the name `main` to the entry function.
    cli_main = importlib.import_module("openai4s.cli.main")

    parser = cli_main.build_parser()
    path, line = _source_of(cli_main.build_parser)
    commands: dict[str, Item] = {}
    for action in parser._actions:
        if not isinstance(action, argparse._SubParsersAction):
            continue
        helps = {choice.dest: choice.help for choice in action._choices_actions}
        for name, sub in action.choices.items():
            item = Item(
                id=f"cli.{name}",
                kind="command",
                name=name,
                display=f"openai4s {name}",
                doc=" ".join(str(helps.get(name) or "").split()),
                path=path,
                line=line,
                qualname="build_parser",
                url=f"cli/cmd.{name}.html",
                extra={
                    "usage": _usage(sub),
                    "description": _help_text(sub, sub.description),
                    "epilog": _help_text(sub, sub.epilog),
                    "options": _options(sub),
                },
            )
            item.children = _subcommands(sub, item)
            commands[name] = item
    copy = {
        language: {
            key: value
            for key, value in lang._COPY.get(language, {}).items()
            if key.startswith("help.")
        }
        for language in LANGS
    }
    return {
        "commands": commands,
        "groups": [(group, tuple(names)) for group, names in cli_main._COMMAND_GROUPS],
        "copy": copy,
        "global_options": _options(parser),
    }


# --------------------------------------------------------------------------
# Introspection: environment variables
# --------------------------------------------------------------------------

_ENV_NAME = re.compile(r"OPENAI4S_[A-Z0-9_]+")
#: Design notes, plans and evidence logs under docs/: a reader looking up a
#: variable wants the guides, not the notes that happen to mention it.
_WORKING_NOTE = re.compile(
    r"design|plan|progress|decisions|evidence|audit|TODO|next-|refactor|release-"
    r"|-prep|experimental-"
)


def collect_config() -> list[dict[str, Any]]:
    """Every ``OPENAI4S_*`` name that appears as a string in the package.

    A scan, not a registry: the package reads its environment in many places
    and declares it in none. A name ending in ``_`` is a prefix the code
    completes at run time. The scan records where a name is read and which
    documents mention it; it does not guess a default, because the fallback
    one call site states is not always the value the product ends up using.
    """
    found: dict[str, dict[str, Any]] = {}
    for path in sorted((ROOT / "openai4s").rglob("*.py")):
        relative = path.relative_to(ROOT).as_posix()
        if "/webui/" in relative:
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except (SyntaxError, UnicodeDecodeError):
            continue
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Constant) and isinstance(node.value, str)):
                continue
            if not _ENV_NAME.fullmatch(node.value):
                continue
            entry = found.setdefault(node.value, {"name": node.value, "sites": []})
            if relative not in entry["sites"]:
                entry["sites"].append(relative)
    documents = [ROOT / "docs" / "configuration.md", ROOT / ".env.example"]
    documents += sorted(
        path
        for path in (ROOT / "docs").glob("*.md")
        if not path.name.endswith("_zh.md")
        and path.name not in ("configuration.md", "README.md")
        and not _WORKING_NOTE.search(path.name)
    )
    texts = {
        path.relative_to(ROOT).as_posix(): path.read_text(encoding="utf-8")
        for path in documents
        if path.is_file()
    }
    variables = []
    for name in sorted(found):
        entry = found[name]
        entry["prefix"] = name.endswith("_")
        boundary = "" if entry["prefix"] else r"(?![A-Z0-9_])"
        pattern = re.compile(r"(?<![A-Z0-9_])" + re.escape(name) + boundary)
        entry["documents"] = [
            relative for relative, text in texts.items() if pattern.search(text)
        ]
        variables.append(entry)
    return variables


# --------------------------------------------------------------------------
# The whole surface
# --------------------------------------------------------------------------


def load_book() -> dict[str, Any]:
    return json.loads((BOOK / "book.json").read_text(encoding="utf-8"))


def load_surface(book: Mapping[str, Any]) -> Surface:
    isolate_runtime()
    import openai4s

    host = collect_host(book)
    tools, tool_groups = collect_tools()
    cli = collect_cli()
    return Surface(
        version=str(openai4s.__version__),
        functions=host["functions"],
        namespaces=host["namespaces"],
        types=host["types"],
        unplaced_classes=host["unplaced_classes"],
        denied=host["denied"],
        tools=tools,
        tool_groups=tool_groups,
        commands=cli["commands"],
        command_groups=cli["groups"],
        cli_copy={**cli["copy"], "global_options": cli["global_options"]},
        variables=collect_config(),
    )


# --------------------------------------------------------------------------
# Hand-written sources: sections keyed by item id
# --------------------------------------------------------------------------

_SECTION = re.compile(r"^## +`?([^`\n]+?)`? *$")
_STAMP = re.compile(r"^[ \t]*<!--\s*en:\s*([0-9a-f]{10})\s*-->[ \t]*\n?")


def read_sections(path: Path) -> dict[str, str]:
    """``## id`` headed sections of a Markdown file, in file order.

    A ``## `` line inside a fenced block is code, not a heading.
    """
    if not path.is_file():
        return {}
    sections: dict[str, list[str]] = {}
    current: list[str] | None = None
    fenced = False
    for line in path.read_text(encoding="utf-8").split("\n"):
        if line.lstrip().startswith("```"):
            fenced = not fenced
        match = None if fenced else _SECTION.match(line)
        if match:
            key = match.group(1).strip()
            if key in sections:
                raise SystemExit(f"{path.name}: section `{key}` appears twice")
            current = sections.setdefault(key, [])
        elif current is not None:
            current.append(line)
    return {key: "\n".join(lines).strip("\n") for key, lines in sections.items()}


def read_translations(path: Path) -> dict[str, tuple[str, str]]:
    """id -> (the English digest it was written against, the Chinese text)."""
    result: dict[str, tuple[str, str]] = {}
    for key, body in read_sections(path).items():
        match = _STAMP.match(body)
        stamp = match.group(1) if match else ""
        text = body[match.end() :] if match else body
        result[key] = (stamp, text.strip())
    return result


def read_examples(path: Path) -> dict[str, list[tuple[str, str]]]:
    """id -> [(language, code)] for every fenced block under its heading."""
    result: dict[str, list[tuple[str, str]]] = {}
    for key, body in read_sections(path).items():
        blocks = re.findall(r"(?ms)^```(\w*)\n(.*?)^```\s*$", body)
        result[key] = [
            (language or "python", code.rstrip("\n")) for language, code in blocks
        ]
    return result


# --------------------------------------------------------------------------
# Checks
# --------------------------------------------------------------------------


@dataclasses.dataclass
class Sources:
    book: dict[str, Any]
    zh: dict[str, tuple[str, str]]
    examples: dict[str, list[tuple[str, str]]]
    chapters: dict[tuple[str, str], str]


def load_sources(book: dict[str, Any]) -> Sources:
    chapters: dict[tuple[str, str], str] = {}
    for name in CHAPTERS:
        for language in LANGS:
            path = BOOK / (f"{name}.md" if language == "en" else f"{name}_zh.md")
            chapters[(name, language)] = (
                path.read_text(encoding="utf-8") if path.is_file() else ""
            )
    return Sources(
        book=book,
        zh=read_translations(BOOK / "zh.md"),
        examples=read_examples(BOOK / "examples.md"),
        chapters=chapters,
    )


def translatable(surface: Surface) -> dict[str, Item]:
    """Items whose English description needs a Chinese counterpart."""
    wanted: dict[str, Item] = {}
    for item in surface.items():
        if item.kind == "alias" or not item.doc:
            continue
        if item.kind == "command":
            continue  # the CLI's own table (`cli/lang.py`) has both languages
        wanted[item.id] = item
    return wanted


def check(surface: Surface, sources: Sources) -> list[str]:
    errors: list[str] = []
    book = sources.book

    # 1. every public host function sits in exactly one group
    grouped: dict[str, str] = {}
    for group in book.get("host_groups", []):
        for name in group.get("items", []):
            if name in grouped:
                errors.append(
                    f"book.json: host.{name} is in both `{grouped[name]}` and "
                    f"`{group['id']}`"
                )
            grouped[name] = group["id"]
            if name not in surface.functions:
                errors.append(
                    f"book.json: group `{group['id']}` lists host.{name}, which "
                    "the SDK no longer defines"
                )
    for name in surface.functions:
        if name not in grouped:
            errors.append(
                f"host.{name} is not in any group; add it to a `host_groups` "
                "entry in docs/std/book.json"
            )

    # 2. namespaces and handle types
    listed = list(book.get("namespaces", []))
    for attr in surface.namespaces:
        if attr not in listed:
            errors.append(
                f"host.{attr} is a namespace the book does not list; add it to "
                "`namespaces` in docs/std/book.json"
            )
    for attr in listed:
        if attr not in surface.namespaces:
            errors.append(f"book.json: namespace host.{attr} no longer exists")
    for name, item in surface.types.items():
        if item.extra.get("missing"):
            errors.append(
                f"book.json: type {name} names {item.extra['missing']}, which is gone"
            )
    for qualified in surface.unplaced_classes:
        errors.append(
            f"{qualified} is a class of the host SDK the book does not place; "
            "list it under `types`, or under `internal_classes` if a cell never "
            "holds one, in docs/std/book.json"
        )

    # 3. an item with no description cannot be documented
    for item in surface.items():
        if item.kind in ("alias",) or item.extra.get("missing"):
            continue
        if not item.doc:
            where = f" ({item.path}:{item.line})" if item.path else ""
            errors.append(f"{item.id} has no description in the source{where}")

    # 4. tool groups have titles in both languages
    titles = book.get("tool_groups", {})
    for group in surface.tool_groups:
        entry = titles.get(group["id"], {})
        for language in LANGS:
            if not entry.get(language):
                errors.append(
                    f"book.json: tool group `{group['id']}` has no `{language}` title"
                )
        if not entry.get("zh_description"):
            errors.append(
                f"book.json: tool group `{group['id']}` has no `zh_description`"
            )

    # 5. Chinese text: present, and written against the current English
    wanted = translatable(surface)
    for item_id, item in wanted.items():
        if item_id not in sources.zh:
            errors.append(f"zh.md: no section for `{item_id}`")
            continue
        stamp, text = sources.zh[item_id]
        if not text:
            errors.append(f"zh.md: section `{item_id}` is empty")
        if stamp != item.digest:
            errors.append(
                f"zh.md: `{item_id}` was written against an English description "
                f"that has changed (stamp {stamp or 'missing'}, now {item.digest}). "
                "Update the Chinese text, then run "
                f"`scripts/build_std_book.py --restamp {item_id}`"
            )
    for item_id in sources.zh:
        if item_id not in wanted:
            errors.append(f"zh.md: section `{item_id}` matches no item")

    # 6. examples name real items and call them the way their signatures allow
    known = surface.by_id()
    for item_id, blocks in sources.examples.items():
        if item_id not in known:
            errors.append(f"examples.md: section `{item_id}` matches no item")
            continue
        if not blocks:
            errors.append(f"examples.md: section `{item_id}` has no code block")
        for language, code in blocks:
            if language != "python":
                continue
            for problem in check_example(code, surface):
                errors.append(f"examples.md: `{item_id}`: {problem}")

    for item in [*surface.functions.values(), *surface.namespaces.values()]:
        if item.id not in sources.examples:
            errors.append(f"examples.md: no example for `{item.id}`")

    # 7. chapters exist in both languages, link to real pages, and their
    #    Python is held to the same signatures as the examples
    for (name, language), text in sources.chapters.items():
        suffix = "" if language == "en" else "_zh"
        label = f"docs/std/{name}{suffix}.md"
        if not text.strip():
            errors.append(f"{label} is missing or empty")
            continue
        for target in re.findall(r"\]\(std:([^)\s]+)\)", text):
            if target not in MODULE_URLS and target not in known:
                errors.append(f"{label}: link std:{target} matches no page")
        for code_language, code in re.findall(r"(?ms)^```(\w*)\n(.*?)^```\s*$", text):
            if code_language == "python":
                for problem in check_example(code, surface):
                    errors.append(f"{label}: {problem}")
    english = {
        name: text
        for (name, language), text in sources.chapters.items()
        if language == "en"
    }
    for (name, language), text in sources.chapters.items():
        if language == "en" or not text.strip():
            continue
        shape = [
            re.findall(r"(?m)^(#{1,4}) ", body)
            for body in (english.get(name, ""), text)
        ]
        if shape[0] != shape[1]:
            errors.append(
                f"docs/std/{name}_zh.md does not have the same headings as {name}.md"
            )
    return errors


def check_example(code: str, surface: Surface) -> list[str]:
    """Statically bind every ``host`` call in an example to its signature."""
    try:
        tree = ast.parse(code)
    except SyntaxError as error:
        return [f"does not parse: {error.msg} (line {error.lineno})"]

    by_returns = {item.name: item for item in surface.types.values()}
    variables: dict[str, Item] = {}
    problems: list[str] = []

    def chain(node: ast.AST) -> list[str] | None:
        parts: list[str] = []
        while isinstance(node, ast.Attribute):
            parts.append(node.attr)
            node = node.value
        if isinstance(node, ast.Name):
            parts.append(node.id)
            return parts[::-1]
        return None

    def resolve(parts: list[str]) -> tuple[Item | None, str]:
        dotted = ".".join(parts)
        if parts[0] == "host":
            if len(parts) == 1:
                return None, ""
            if len(parts) == 2:
                if parts[1] in surface.functions:
                    return surface.functions[parts[1]], ""
                namespace = surface.namespaces.get(parts[1])
                if namespace is not None:
                    call = next(
                        (c for c in namespace.children if c.kind == "call"), None
                    )
                    return call, "" if call else f"host.{parts[1]} is not callable"
                return None, f"{dotted} does not exist"
            if len(parts) == 3 and parts[1] in surface.namespaces:
                namespace = surface.namespaces[parts[1]]
                member = next(
                    (c for c in namespace.children if c.name == parts[2]), None
                )
                return member, "" if member else f"{dotted} does not exist"
            return None, f"{dotted} does not exist"
        owner = variables.get(parts[0])
        if owner is not None and len(parts) == 2:
            member = next((c for c in owner.children if c.name == parts[1]), None)
            if member is None and not owner.extra.get("bases"):
                return None, f"{owner.name} has no member `{parts[1]}`"
            return member, ""
        return None, ""

    def returned_type(item: Item | None) -> Item | None:
        if item is None:
            return None
        return by_returns.get(item.returns)

    def bind(item: Item, call: ast.Call, dotted: str) -> None:
        if any(isinstance(arg, ast.Starred) for arg in call.args) or any(
            keyword_.arg is None for keyword_ in call.keywords
        ):
            return
        if item.kind in ("property", "alias"):
            problems.append(f"{dotted} is a property, not a call")
            return
        positional = [p for p in item.params if p.kind == "positional"]
        accepts_extra = any(p.kind == "var_positional" for p in item.params)
        accepts_kwargs = any(p.kind == "var_keyword" for p in item.params)
        if len(call.args) > len(positional) and not accepts_extra:
            problems.append(
                f"{dotted}() takes {len(positional)} positional argument(s), "
                f"the example passes {len(call.args)}"
            )
        names = {p.name for p in item.params if p.kind in ("positional", "keyword")}
        given = {p.name for p in positional[: len(call.args)]}
        for keyword_ in call.keywords:
            if keyword_.arg not in names and not accepts_kwargs:
                problems.append(f"{dotted}() has no parameter `{keyword_.arg}`")
            given.add(str(keyword_.arg))
        for parameter in item.params:
            if (
                parameter.default is None
                and parameter.kind in ("positional", "keyword")
                and parameter.name not in given
            ):
                problems.append(f"{dotted}() is missing required `{parameter.name}`")

    def target_names(node: ast.AST) -> list[str]:
        return [node.id] if isinstance(node, ast.Name) else []

    for node in ast.walk(tree):
        value: ast.AST | None = None
        targets: list[str] = []
        if isinstance(node, ast.Assign):
            value = node.value
            for target in node.targets:
                targets.extend(target_names(target))
        elif isinstance(node, (ast.With, ast.AsyncWith)):
            for with_item in node.items:
                if with_item.optional_vars is not None and isinstance(
                    with_item.context_expr, ast.Call
                ):
                    parts = chain(with_item.context_expr.func)
                    if parts:
                        owner = returned_type(resolve(parts)[0])
                        if owner is not None:
                            for name in target_names(with_item.optional_vars):
                                variables[name] = owner
        if isinstance(value, ast.Call):
            parts = chain(value.func)
            if parts:
                owner = returned_type(resolve(parts)[0])
                if owner is not None:
                    for name in targets:
                        variables[name] = owner

    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            parts = chain(node.func)
            if not parts:
                continue
            item, problem = resolve(parts)
            if problem:
                problems.append(problem)
            elif item is not None:
                bind(item, node, ".".join(parts))
        elif isinstance(node, ast.Subscript):
            parts = chain(node.value)
            if parts == ["host", "lineage"] or (
                parts and len(parts) == 2 and parts[0] == "host"
            ):
                namespace = surface.namespaces.get(parts[1])
                if namespace is not None and not any(
                    c.kind == "index" for c in namespace.children
                ):
                    problems.append(f"host.{parts[1]} is not subscriptable")
        elif isinstance(node, ast.Attribute):
            parts = chain(node)
            if parts and parts[0] == "host" and len(parts) >= 2:
                if (
                    parts[1] not in surface.functions
                    and parts[1] not in surface.namespaces
                ):
                    problems.append(f"host.{parts[1]} does not exist")
    return sorted(set(problems))


def restamp(surface: Surface, ids: list[str]) -> int:
    """Rewrite the ``<!-- en: … -->`` stamp of the named zh.md sections."""
    path = BOOK / "zh.md"
    text = path.read_text(encoding="utf-8")
    wanted = translatable(surface)
    targets = list(wanted) if ids == ["all"] else ids
    changed = 0
    for item_id in targets:
        item = wanted.get(item_id)
        if item is None:
            print(f"restamp: `{item_id}` matches no item", file=sys.stderr)
            return 1
        heading = re.search(rf"(?m)^## +`?{re.escape(item_id)}`? *$\n", text)
        if heading is None:
            print(f"restamp: zh.md has no section `{item_id}`", file=sys.stderr)
            return 1
        rest = text[heading.end() :]
        stamp = f"<!-- en: {item.digest} -->\n"
        match = _STAMP.match(rest)
        if match:
            if match.group(1) == item.digest:
                continue
            rest = stamp + rest[match.end() :]
        else:
            rest = stamp + ("\n" if not rest.startswith("\n") else "") + rest
        text = text[: heading.end()] + rest
        changed += 1
    path.write_text(text, encoding="utf-8")
    print(f"restamp: {changed} section(s) updated")
    return 0


# --------------------------------------------------------------------------
# Source links, resolved against a published commit
# --------------------------------------------------------------------------


class SourceLinks:
    """Links into the repository at a commit GitHub already has.

    Line numbers come from that commit's own files, found by qualified name,
    so a link lands on the definition even when the working tree has moved it.
    """

    def __init__(self, ref: str | None) -> None:
        self.ref = ref or self._published_ref()
        self.short = self.ref[:7] if self.ref else ""
        self._lines: dict[str, dict[str, int] | None] = {}

    @staticmethod
    def _git(*args: str) -> str:
        try:
            result = subprocess.run(
                ["git", *args], cwd=ROOT, capture_output=True, text=True, check=False
            )
        except OSError:
            return ""
        return result.stdout.strip() if result.returncode == 0 else ""

    def _published_ref(self) -> str:
        for upstream in ("origin/main", "main"):
            base = self._git("merge-base", "HEAD", upstream)
            if base:
                return base
        return self._git("rev-parse", "HEAD")

    def _table(self, path: str) -> dict[str, int] | None:
        if path not in self._lines:
            table: dict[str, int] | None = None
            if self.ref:
                try:
                    result = subprocess.run(
                        ["git", "show", f"{self.ref}:{path}"],
                        cwd=ROOT,
                        capture_output=True,
                        check=False,
                    )
                except OSError:
                    result = None
                if result is not None and result.returncode == 0:
                    table = {}
                    try:
                        tree = ast.parse(result.stdout.decode("utf-8"))
                    except (SyntaxError, UnicodeDecodeError):
                        tree = None
                    if tree is not None:
                        self._walk(tree, "", table)
            self._lines[path] = table
        return self._lines[path]

    def _walk(self, node: ast.AST, prefix: str, table: dict[str, int]) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                name = f"{prefix}{child.name}"
                table.setdefault(name, child.lineno)
                if isinstance(child, ast.ClassDef):
                    self._walk(child, f"{name}.", table)

    def url(self, path: str, qualname: str = "") -> str:
        if not path or not self.ref:
            return ""
        table = self._table(path)
        if table is None:
            return ""
        base = f"{REPOSITORY}/blob/{self.ref}/{path}"
        line = table.get(qualname)
        return f"{base}#L{line}" if line else base


# --------------------------------------------------------------------------
# Rendering: Python highlighting
# --------------------------------------------------------------------------

_BUILTINS = frozenset(
    "print len range list dict set tuple str int float bool sorted enumerate zip "
    "open sum min max any all isinstance repr type".split()
)


def highlight_python(code: str) -> str:
    """Token-accurate highlighting; falls back to plain text if it won't lex."""
    lines = code.split("\n")
    out: list[str] = []
    row, col = 1, 0

    def emit_gap(to_row: int, to_col: int) -> None:
        nonlocal row, col
        while row < to_row:
            out.append(esc(lines[row - 1][col:]) + "\n")
            row, col = row + 1, 0
        if to_col > col:
            out.append(esc(lines[row - 1][col:to_col]))
            col = to_col

    try:
        tokens = list(tokenize.generate_tokens(io.StringIO(code).readline))
    except (tokenize.TokenError, IndentationError, SyntaxError):
        return esc(code)
    previous = ""
    for token in tokens:
        if token.type in (
            tokenize.ENCODING,
            tokenize.NEWLINE,
            tokenize.NL,
            tokenize.INDENT,
            tokenize.DEDENT,
            tokenize.ENDMARKER,
        ):
            continue
        (start_row, start_col), (end_row, end_col) = token.start, token.end
        if start_row > len(lines):
            break
        emit_gap(start_row, start_col)
        text = token.string
        css = ""
        if token.type == tokenize.COMMENT:
            css = "c"
        elif token.type == tokenize.STRING or token.type in (
            getattr(tokenize, "FSTRING_START", -1),
            getattr(tokenize, "FSTRING_MIDDLE", -1),
            getattr(tokenize, "FSTRING_END", -1),
        ):
            css = "s"
        elif token.type == tokenize.NUMBER:
            css = "n"
        elif token.type == tokenize.NAME:
            if keyword.iskeyword(text):
                css = "k"
            elif text == "host" and previous != ".":
                css = "h"
            elif text in _BUILTINS and previous != ".":
                css = "b"
            elif previous == ".":
                css = "a"
        out.append(f'<span class="{css}">{esc(text)}</span>' if css else esc(text))
        previous = text
        row, col = end_row, end_col
        if end_row > start_row:
            col = end_col
    if row <= len(lines):
        out.append(esc(lines[row - 1][col:]))
        for remaining in lines[row:]:
            out.append("\n" + esc(remaining))
    return "".join(out)


def code_block(language: str, code: str) -> str:
    body = highlight_python(code) if language in ("python", "py") else esc(code)
    return (
        f'<div class="code" data-lang="{esc(language or "text")}">'
        f"<pre><code>{body}</code></pre></div>"
    )


# --------------------------------------------------------------------------
# Rendering: Markdown subset
# --------------------------------------------------------------------------

_CODE_SPAN = re.compile(r"``(.+?)``|`([^`\n]+)`")
_LINK = re.compile(r"\[([^\]]+)\]\(([^)\s]+)\)")
_BOLD = re.compile(r"\*\*(.+?)\*\*")
_BULLET = re.compile(r"^(\s*)(?:[-*]|\d+[.)])\s+(.*)$")
_DEFINITION = re.compile(r"^\s{2,}([\w.]+) — (.*)$")


class Markdown:
    """The subset the book's own sources use, and nothing a docstring is not.

    ``mode="doc"`` renders a docstring: code spans, bullet lists, reST ``::``
    literal blocks and ``name — text`` parameter lists, no headings and no
    emphasis (a docstring's ``**kwargs`` is not bold). ``mode="md"`` adds
    headings, tables, links and bold for the chapter files.
    """

    def __init__(
        self,
        link_code: Callable[[str, str], str | None],
        link_std: Callable[[str], str | None],
    ):
        self._link_code = link_code
        self._link_std = link_std
        self.headings: list[tuple[int, str, str]] = []

    # -- inline ------------------------------------------------------------
    def inline(self, text: str, *, mode: str) -> str:
        if mode != "md":
            return self._spans(text, mode, link=True)
        code = [match.span() for match in _CODE_SPAN.finditer(text)]
        out: list[str] = []
        position = 0
        for match in _LINK.finditer(text):
            if match.start() < position or any(
                start < match.start() < end for start, end in code
            ):
                continue  # `a[0](x)` inside a code span is code, not a link
            out.append(self._spans(text[position : match.start()], mode, link=True))
            out.append(self._link(match.group(1), match.group(2), mode))
            position = match.end()
        out.append(self._spans(text[position:], mode, link=True))
        return "".join(out)

    def _spans(self, text: str, mode: str, *, link: bool) -> str:
        out: list[str] = []
        position = 0
        for match in _CODE_SPAN.finditer(text):
            out.append(self._plain(text[position : match.start()], mode))
            code = match.group(1) or match.group(2)
            target = (
                self._link_code(code, text[match.end() : match.end() + 8])
                if link
                else None
            )
            rendered = f"<code>{esc(code)}</code>"
            out.append(
                f'<a href="{esc(target)}">{rendered}</a>' if target else rendered
            )
            position = match.end()
        out.append(self._plain(text[position:], mode))
        return "".join(out)

    def _link(self, label: str, target: str, mode: str) -> str:
        if target.startswith("std:"):
            resolved = self._link_std(target[4:])
            if resolved is None:
                raise SystemExit(f"link std:{target[4:]} matches no page")
            target = resolved
        external = target.startswith(("http://", "https://"))
        rel = ' rel="noopener"' if external else ""
        return (
            f'<a href="{esc(target)}"{rel}>'
            f"{self._spans(label, mode, link=False)}</a>"
        )

    def _plain(self, text: str, mode: str) -> str:
        escaped = html.escape(text, quote=False)
        if mode != "md":
            return escaped
        return _BOLD.sub(r"<strong>\1</strong>", escaped)

    # -- blocks ------------------------------------------------------------
    def render(self, text: str, *, mode: str, heading_shift: int = 0) -> str:
        lines = text.expandtabs(4).split("\n")
        out: list[str] = []
        index = 0
        literal_next = False
        while index < len(lines):
            line = lines[index]
            if not line.strip():
                index += 1
                continue
            fence = re.match(r"^\s*```(\w*)\s*$", line)
            if fence:
                body: list[str] = []
                index += 1
                while index < len(lines) and not re.match(r"^\s*```\s*$", lines[index]):
                    body.append(lines[index])
                    index += 1
                index += 1
                out.append(code_block(fence.group(1), "\n".join(body)))
                continue
            if mode == "md":
                heading = re.match(r"^(#{1,4})\s+(.*)$", line)
                if heading:
                    level = min(6, len(heading.group(1)) + heading_shift)
                    title = heading.group(2).strip()
                    anchor = slug(re.sub(r"[`*]", "", title))
                    self.headings.append((level, anchor, re.sub(r"[`*]", "", title)))
                    out.append(
                        f'<h{level} id="{esc(anchor)}">'
                        f'<a class="anchor" href="#{esc(anchor)}">'
                        f"{self.inline(title, mode=mode)}</a></h{level}>"
                    )
                    index += 1
                    continue
                if (
                    line.lstrip().startswith("|")
                    and index + 1 < len(lines)
                    and re.match(r"^\s*\|[\s:|-]+\|\s*$", lines[index + 1])
                ):
                    rows: list[str] = []
                    while index < len(lines) and lines[index].lstrip().startswith("|"):
                        rows.append(lines[index])
                        index += 1
                    out.append(self._table(rows, mode))
                    continue
                if line.startswith(">"):
                    quoted: list[str] = []
                    while index < len(lines) and lines[index].startswith(">"):
                        quoted.append(lines[index][1:].lstrip())
                        index += 1
                    out.append(
                        '<blockquote class="note">'
                        + self.render("\n".join(quoted), mode=mode)
                        + "</blockquote>"
                    )
                    continue
            if _BULLET.match(line):
                items: list[list[str]] = []
                ordered = bool(re.match(r"^\s*\d+[.)]\s", line))
                while index < len(lines) and lines[index].strip():
                    bullet = _BULLET.match(lines[index])
                    if bullet:
                        items.append([bullet.group(2)])
                    elif items and lines[index].startswith(" "):
                        items[-1].append(lines[index].strip())
                    else:
                        break
                    index += 1
                tag = "ol" if ordered else "ul"
                out.append(
                    f"<{tag}>"
                    + "".join(
                        f"<li>{self.inline(' '.join(item), mode=mode)}</li>"
                        for item in items
                    )
                    + f"</{tag}>"
                )
                continue
            if mode == "doc" and line.startswith("  "):
                block: list[str] = []
                while index < len(lines) and (
                    lines[index].startswith("  ") or not lines[index].strip()
                ):
                    if not lines[index].strip():
                        if literal_next or not _DEFINITION.match(
                            block[0] if block else ""
                        ):
                            lookahead = index + 1
                            if lookahead < len(lines) and lines[lookahead].startswith(
                                "  "
                            ):
                                block.append("")
                                index += 1
                                continue
                        break
                    block.append(lines[index])
                    index += 1
                if not literal_next and block and _DEFINITION.match(block[0]):
                    out.append(self._definitions(block, mode))
                else:
                    indent = min(
                        len(entry) - len(entry.lstrip())
                        for entry in block
                        if entry.strip()
                    )
                    out.append(
                        code_block("text", "\n".join(entry[indent:] for entry in block))
                    )
                literal_next = False
                continue
            paragraph: list[str] = []
            while index < len(lines) and lines[index].strip():
                current = lines[index]
                if paragraph and (
                    _BULLET.match(current)
                    or re.match(r"^\s*```", current)
                    or (mode == "doc" and current.startswith("  "))
                    or (mode == "md" and re.match(r"^#{1,4}\s", current))
                ):
                    break
                paragraph.append(current.strip())
                index += 1
            joined = " ".join(paragraph)
            literal_next = mode == "doc" and joined.endswith("::")
            if literal_next:
                joined = joined[:-1]
            out.append(f"<p>{self.inline(joined, mode=mode)}</p>")
        return "\n".join(out)

    def _definitions(self, block: list[str], mode: str) -> str:
        entries: list[tuple[str, list[str]]] = []
        for line in block:
            match = _DEFINITION.match(line)
            if match and (not entries or len(line) - len(line.lstrip()) <= 2):
                entries.append((match.group(1), [match.group(2)]))
            elif entries:
                entries[-1][1].append(line.strip())
        return (
            '<dl class="params">'
            + "".join(
                f"<dt><code>{esc(name)}</code></dt>"
                f"<dd>{self.inline(' '.join(parts), mode=mode)}</dd>"
                for name, parts in entries
            )
            + "</dl>"
        )

    def _table(self, rows: list[str], mode: str) -> str:
        def cells(row: str) -> list[str]:
            return [cell.strip() for cell in row.strip().strip("|").split("|")]

        header, body = cells(rows[0]), [cells(row) for row in rows[2:]]
        head = "".join(f"<th>{self.inline(cell, mode=mode)}</th>" for cell in header)
        lines = "".join(
            "<tr>"
            + "".join(f"<td>{self.inline(cell, mode=mode)}</td>" for cell in row)
            + "</tr>"
            for row in body
        )
        return (
            '<div class="table"><table><thead><tr>'
            f"{head}</tr></thead><tbody>{lines}</tbody></table></div>"
        )


# --------------------------------------------------------------------------
# Rendering: the site
# --------------------------------------------------------------------------

UI = {
    "en": {
        "book": "The OpenAI4S Standard Library",
        "short": "std",
        "search": "Search the library",
        "search_hint": "Press / to search",
        "no_results": "No matches.",
        "menu": "Menu",
        "theme": "Switch theme",
        "language": "中文",
        "language_title": "Read this page in Chinese",
        "home": "OpenAI4S",
        "docs": "Docs",
        "source": "source",
        "on_this_page": "On this page",
        "modules": "Modules",
        "functions": "Functions",
        "namespaces": "Namespaces",
        "types": "Types",
        "methods": "Methods",
        "properties": "Properties",
        "parameters": "Parameters",
        "returns": "Returns",
        "examples": "Examples",
        "name": "Name",
        "type": "Type",
        "default": "Default",
        "description": "Description",
        "required": "required",
        "optional": "optional",
        "keyword_only": "keyword-only",
        "function": "Function",
        "namespace": "Namespace",
        "class": "Type",
        "tool": "Tool",
        "command": "Command",
        "module": "Module",
        "all_items": "All items",
        "tools": "Native tools",
        "commands": "Commands",
        "subcommands": "Subcommands",
        "options": "Options",
        "arguments": "Arguments",
        "usage": "Usage",
        "variables": "Environment variables",
        "variable": "Variable",
        "read_in": "Read in",
        "documented_in": "Documented in",
        "prefix": "prefix",
        "control_only": "Control-plane mode only",
        "control_only_text": (
            "Present when the kernel is started in control-plane mode, as a "
            "session's Python kernel is. A kernel started in analysis mode does "
            "not have the attribute: "
            "<code>hasattr(host, &quot;{name}&quot;)</code> is false there."
        ),
        "handle_text": "Returned by {origins}; a cell does not construct one.",
        "callable": "Calling the namespace",
        "indexing": "Indexing the namespace",
        "alias_of": "Alias of {target}.",
        "same_as_tool": "Native tool",
        "same_as_host": "In a cell",
        "group": "Group",
        "always_on": "always available",
        "on_demand": "activated on demand",
        "behaviour": "Behaviour",
        "flag_read_only": "read-only",
        "flag_mutates": "changes state",
        "flag_approval": "permission-gated",
        "flag_no_approval": "not permission-gated",
        "flag_network": "uses the network",
        "flag_writes": "writes workspace files",
        "flag_dangerous": "marked dangerous",
        "side_effect": "Side-effect class",
        "schema_note": (
            "Descriptions are the schema text the model is given, verbatim."
        ),
        "no_parameters": "Takes no arguments.",
        "options_note": "Option text is the program's own help output.",
        "stale": (
            "The English description of this item changed after this "
            "translation was written. The English text is shown."
        ),
        "untranslated": "This item has no Chinese text yet. The English text is shown.",
        "generated": (
            "Generated from OpenAI4S {version} on {date} by "
            "<code>scripts/build_std_book.py</code>. Source links point at "
            "commit {commit}."
        ),
        "license": "MIT licensed.",
        "items": "{count} items",
        "skip": "Skip to content",
        "group_everyday": "Everyday",
        "group_maintenance": "Setup and maintenance",
        "group_advanced": "Advanced",
        "global_options": "Global options",
        "yes": "yes",
        "kind_function": "fn",
        "kind_method": "method",
        "kind_property": "property",
        "kind_call": "call",
        "kind_index": "index",
        "kind_alias": "alias",
        "kind_namespace": "namespace",
        "kind_class": "type",
        "kind_tool": "tool",
        "kind_command": "command",
        "kind_subcommand": "command",
        "kind_variable": "env",
        "kind_module": "module",
    },
    "zh": {
        "book": "OpenAI4S 标准库",
        "short": "std",
        "search": "搜索标准库",
        "search_hint": "按 / 搜索",
        "no_results": "没有匹配项。",
        "menu": "目录",
        "theme": "切换主题",
        "language": "English",
        "language_title": "阅读本页的英文版",
        "home": "OpenAI4S",
        "docs": "文档",
        "source": "源码",
        "on_this_page": "本页目录",
        "modules": "模块",
        "functions": "函数",
        "namespaces": "命名空间",
        "types": "类型",
        "methods": "方法",
        "properties": "属性",
        "parameters": "参数",
        "returns": "返回",
        "examples": "示例",
        "name": "名称",
        "type": "类型",
        "default": "默认值",
        "description": "说明",
        "required": "必填",
        "optional": "可选",
        "keyword_only": "仅关键字",
        "function": "函数",
        "namespace": "命名空间",
        "class": "类型",
        "tool": "工具",
        "command": "命令",
        "module": "模块",
        "all_items": "全部条目",
        "tools": "原生工具",
        "commands": "命令",
        "subcommands": "子命令",
        "options": "选项",
        "arguments": "参数",
        "usage": "用法",
        "variables": "环境变量",
        "variable": "变量",
        "read_in": "读取位置",
        "documented_in": "文档位置",
        "prefix": "前缀",
        "control_only": "仅控制面模式可用",
        "control_only_text": (
            "内核以控制面模式启动时才有，会话的 Python 内核就是这种模式。"
            "以分析模式启动的内核里没有这个属性："
            "在那里 <code>hasattr(host, &quot;{name}&quot;)</code> 为 False。"
        ),
        "handle_text": "由 {origins} 返回；Cell 不直接构造它。",
        "callable": "直接调用命名空间",
        "indexing": "对命名空间取下标",
        "alias_of": "{target} 的别名。",
        "same_as_tool": "对应的原生工具",
        "same_as_host": "在 Cell 里",
        "group": "分组",
        "always_on": "始终可用",
        "on_demand": "按需激活",
        "behaviour": "行为",
        "flag_read_only": "只读",
        "flag_mutates": "会修改状态",
        "flag_approval": "经过权限闸门",
        "flag_no_approval": "不经权限闸门",
        "flag_network": "访问网络",
        "flag_writes": "写入工作区文件",
        "flag_dangerous": "标记为危险",
        "side_effect": "副作用类别",
        "schema_note": "说明一栏是模型拿到的 schema 原文，未作翻译。",
        "no_parameters": "不接受参数。",
        "options_note": "选项说明是程序自带的帮助原文。",
        "stale": "这一条的英文说明在译文写成之后有过改动，下面显示的是英文原文。",
        "untranslated": "这一条还没有中文说明，下面显示的是英文原文。",
        "generated": (
            "由 <code>scripts/build_std_book.py</code> 于 {date} 从 OpenAI4S "
            "{version} 生成，源码链接指向提交 {commit}。"
        ),
        "license": "MIT 许可。",
        "items": "{count} 项",
        "skip": "跳到正文",
        "group_everyday": "日常使用",
        "group_maintenance": "安装与维护",
        "group_advanced": "进阶",
        "global_options": "全局选项",
        "yes": "是",
        "kind_function": "函数",
        "kind_method": "方法",
        "kind_property": "属性",
        "kind_call": "调用",
        "kind_index": "下标",
        "kind_alias": "别名",
        "kind_namespace": "命名空间",
        "kind_class": "类型",
        "kind_tool": "工具",
        "kind_command": "命令",
        "kind_subcommand": "命令",
        "kind_variable": "环境变量",
        "kind_module": "模块",
    },
}

MODULE_URLS = {
    "std": "index.html",
    "host": "host/index.html",
    "tools": "tools/index.html",
    "cli": "cli/index.html",
    "config": "config/index.html",
    "all": "all.html",
}


class Site:
    def __init__(
        self,
        surface: Surface,
        sources: Sources,
        *,
        links: SourceLinks,
        site_url: str,
        base_url: str,
        date: str,
        commit: str,
    ) -> None:
        self.surface = surface
        self.sources = sources
        self.links = links
        self.site_url = site_url.rstrip("/")
        self.base_url = base_url.rstrip("/") + "/"
        self.date = date
        self.commit = commit
        self.by_id = surface.by_id()
        self.pages: dict[str, str] = {}
        self.index: dict[str, list[dict[str, str]]] = {
            language: [] for language in LANGS
        }
        self.assets: dict[str, str] = {}
        self._member_names: dict[str, list[Item]] = {}
        for item in surface.items():
            if item.kind in ("method", "property", "function"):
                self._member_names.setdefault(item.name, []).append(item)
        self._origins: dict[str, list[Item]] = {}
        for item in surface.items():
            if item.returns in surface.types:
                self._origins.setdefault(item.returns, []).append(item)

    # -- text in the page's language ----------------------------------------
    def t(self, language: str, key: str, **values: Any) -> str:
        text = UI[language][key]
        return text.format(**values) if values else text

    def localized(self, item: Item, language: str) -> tuple[str, str]:
        """(text, notice) for an item in a language; notice is a UI key or ''."""
        if language == "en" or not item.doc:
            return public_text(item.doc), ""
        if item.kind == "command":
            text = self.surface.cli_copy["zh"].get(f"help.cmd.{item.name}")
            return (text, "") if text else (item.doc, "untranslated")
        if item.kind == "alias":
            return item.doc, ""
        entry = self.sources.zh.get(item.id)
        if entry is None or not entry[1]:
            return public_text(item.doc), "untranslated"
        if entry[0] != item.digest:
            return public_text(item.doc), "stale"
        return entry[1], ""

    def summary(self, item: Item, language: str) -> str:
        if item.kind == "command" and language == "en":
            text = self.surface.cli_copy["en"].get(f"help.cmd.{item.name}")
            if text:
                return text
        text, _notice = self.localized(item, language)
        return summary_of(text)

    # -- links -------------------------------------------------------------
    def href(self, page: str, target: str) -> str:
        """`target` (relative to the language root) as seen from `page`."""
        path, _, anchor = target.partition("#")
        relative = posixpath.relpath(path, posixpath.dirname(page) or ".")
        return relative + (f"#{anchor}" if anchor else "")

    def markdown(self, page: str, context: Item | None) -> Markdown:
        def link_code(code: str, following: str) -> str | None:
            target = self.resolve_reference(code, context, following)
            if target is None or (context is not None and target is context):
                return None
            return self.href(page, target.url)

        def link_std(key: str) -> str | None:
            if key in MODULE_URLS:
                return self.href(page, MODULE_URLS[key])
            item = self.by_id.get(key)
            return self.href(page, item.url) if item else None

        return Markdown(link_code, link_std)

    def resolve_reference(
        self, code: str, context: Item | None, following: str = ""
    ) -> Item | None:
        text = code.strip()
        called = bool(re.search(r"\(.*\)$", text))
        name = re.sub(r"\(.*\)$", "", text).strip()
        if not re.fullmatch(r"[A-Za-z_][\w.]*", name):
            return None
        if following.lstrip().startswith("tool") and name in self.surface.tools:
            return self.surface.tools[name]
        if name.startswith("host."):
            direct = self.by_id.get(name)
            if direct is not None:
                return direct
            head, _, tail = name.rpartition(".")
            owner = self.by_id.get(head)
            if owner is not None:
                return next((c for c in owner.children if c.name == tail), None)
            return None
        if "." in name:
            return None
        if context is not None and context.kind == "tool":
            return self.surface.tools.get(name) if name != context.name else None
        if name in self.surface.types:
            return self.surface.types[name]
        siblings: list[Item] = []
        if context is not None:
            owner_id = context.id.rsplit(".", 1)[0]
            owner = self.by_id.get(owner_id)
            if owner is not None:
                siblings = owner.children
            elif owner_id == "host":
                siblings = list(self.surface.functions.values())
            if context.children:
                siblings = [*context.children, *siblings]
        for sibling in siblings:
            if sibling.name == name and sibling.kind != "alias":
                return sibling
        candidates = self._member_names.get(name, [])
        if len(candidates) == 1 and (called or "_" in name):
            return candidates[0]
        return None

    # -- signatures --------------------------------------------------------
    def type_html(self, page: str, annotation: str) -> str:
        def link(match: re.Match[str]) -> str:
            word = match.group(0)
            target = self.surface.types.get(word)
            if target is None:
                return esc(word)
            return f'<a href="{esc(self.href(page, target.url))}">{esc(word)}</a>'

        return re.sub(r"[A-Za-z_]\w*|[^A-Za-z_]+", link, annotation)

    def signature_html(self, page: str, item: Item) -> str:
        if item.kind == "property":
            return f'<span class="sig-name">{esc(item.display)}</span>'
        if item.kind == "index":
            parameter = item.params[0] if item.params else None
            inner = esc(parameter.name) if parameter else ""
            returns = (
                f' <span class="sig-arrow">-&gt;</span> {self.type_html(page, item.returns)}'
                if item.returns
                else ""
            )
            return (
                f'<span class="sig-name">{esc(item.display)}</span>[{inner}]{returns}'
            )
        parts: list[str] = []
        star_emitted = False
        for parameter in item.params:
            if parameter.kind == "var_positional":
                star_emitted = True
                text = f"*{esc(parameter.name)}"
            elif parameter.kind == "var_keyword":
                text = f"**{esc(parameter.name)}"
            else:
                if parameter.kind == "keyword" and not star_emitted:
                    parts.append('<span class="sig-star">*</span>')
                    star_emitted = True
                text = f'<span class="sig-param">{esc(parameter.name)}</span>'
            if parameter.annotation:
                text += f': <span class="sig-type">{self.type_html(page, parameter.annotation)}</span>'
            if parameter.default is not None:
                separator = " = " if parameter.annotation else "="
                text += f'{separator}<span class="sig-default">{esc(parameter.default)}</span>'
            parts.append(text)
        returns = (
            f' <span class="sig-arrow">-&gt;</span> '
            f'<span class="sig-type">{self.type_html(page, item.returns)}</span>'
            if item.returns
            else ""
        )
        plain = sum(len(re.sub(r"<[^>]+>", "", part)) + 2 for part in parts)
        name = f'<span class="sig-name">{esc(item.display)}</span>'
        if plain + len(item.display) > 72 and len(parts) > 1:
            body = "".join(f"\n    {part}," for part in parts)
            return f"{name}({body}\n){returns}"
        return f"{name}({', '.join(parts)}){returns}"

    # -- blocks shared by pages ---------------------------------------------
    def doc_html(self, page: str, item: Item, language: str) -> str:
        text, notice = self.localized(item, language)
        if not text:
            return ""
        mode = "doc" if (language == "en" or notice) else "md"
        if item.kind in ("tool", "command", "subcommand") and language == "en":
            mode = "doc"
        rendered = self.markdown(page, item).render(text, mode=mode, heading_shift=2)
        if notice:
            rendered = f'<p class="notice">{self.t(language, notice)}</p>' + rendered
        return rendered

    def source_html(self, item: Item, language: str) -> str:
        url = self.links.url(item.path, item.qualname)
        if not url:
            return ""
        return (
            f'<a class="src" href="{esc(url)}" rel="noopener">'
            f"{self.t(language, 'source')}</a>"
        )

    def params_table(self, page: str, item: Item, language: str) -> str:
        if not item.params:
            return ""
        rows = []
        for parameter in item.params:
            name = parameter.name
            if parameter.kind == "var_positional":
                name = f"*{name}"
            elif parameter.kind == "var_keyword":
                name = f"**{name}"
            notes = []
            if parameter.kind == "keyword":
                notes.append(self.t(language, "keyword_only"))
            if parameter.default is None and parameter.kind in (
                "positional",
                "keyword",
            ):
                default = f'<span class="req">{self.t(language, "required")}</span>'
            elif parameter.default is None:
                default = ""
            else:
                default = f"<code>{esc(parameter.default)}</code>"
            note = f' <span class="muted">{", ".join(notes)}</span>' if notes else ""
            rows.append(
                f"<tr><td><code>{esc(name)}</code>{note}</td>"
                f"<td><code>{self.type_html(page, parameter.annotation)}</code></td>"
                f"<td>{default}</td></tr>"
            )
        head = (
            f"<tr><th>{self.t(language, 'name')}</th><th>{self.t(language, 'type')}</th>"
            f"<th>{self.t(language, 'default')}</th></tr>"
        )
        return (
            f'<div class="table"><table class="params-table"><thead>{head}</thead>'
            f"<tbody>{''.join(rows)}</tbody></table></div>"
        )

    def examples_html(self, item: Item, language: str, level: int = 2) -> str:
        blocks = self.sources.examples.get(item.id)
        if not blocks:
            return ""
        anchor = f"examples-{slug(item.id)}" if level > 2 else "examples"
        return (
            f'<h{level} id="{anchor}">{self.t(language, "examples")}</h{level}>'
            + "".join(code_block(code_language, code) for code_language, code in blocks)
        )

    def member_html(self, page: str, member: Item, language: str) -> str:
        anchor = _anchor(member)
        kind = self.t(language, f"kind_{member.kind}")
        if member.kind == "alias":
            target = member.extra["alias_of"]
            body = (
                "<p>"
                + self.t(language, "alias_of", target=f"<code>{esc(target)}</code>")
                + "</p>"
            )
            signature = f'<span class="sig-name">{esc(member.display)}</span>'
        else:
            signature = self.signature_html(page, member)
            body = self.doc_html(page, member, language)
            body += self.examples_html(member, language, level=4)
        return (
            f'<section class="member" id="{esc(anchor)}">'
            f'<div class="member-head"><pre class="sig"><code>{signature}</code></pre>'
            f'<span class="member-meta"><span class="kind">{kind}</span>'
            f"{self.source_html(member, language)}"
            f'<a class="anchor-link" href="#{esc(anchor)}" aria-label="link">§</a></span></div>'
            f'<div class="member-body">{body}</div></section>'
        )

    def summary_table(self, page: str, items: Iterable[Item], language: str) -> str:
        rows = []
        for item in items:
            label = item.name if item.kind != "command" else item.name
            rows.append(
                f'<tr><td><a href="{esc(self.href(page, item.url))}">'
                f"<code>{esc(label)}</code></a></td>"
                f"<td>{self.markdown(page, None).inline(self.summary(item, language), mode='doc')}</td></tr>"
            )
        return f'<div class="table"><table class="index"><tbody>{"".join(rows)}</tbody></table></div>'

    # -- search index ------------------------------------------------------
    def add_index(self, language: str, item: Item, name: str | None = None) -> None:
        self.index[language].append(
            {
                "n": name or item.display,
                "k": self.t(language, f"kind_{item.kind}"),
                "u": item.url,
                "s": re.sub(r"`", "", self.summary(item, language))[:160],
            }
        )

    # -- page shell --------------------------------------------------------
    def _pinned_commit(self) -> str:
        """The commit the source links use, linked when GitHub has it.

        A build from an unpushed branch has a HEAD nobody else can open, so
        the footer names the published commit the links point into instead.
        """
        ref = self.links.ref
        if not ref:
            return f"<code>{esc(self.commit[:7])}</code>"
        return (
            f'<a href="{REPOSITORY}/commit/{esc(ref)}" rel="noopener">'
            f"<code>{esc(ref[:7])}</code></a>"
        )

    def shell(
        self,
        *,
        language: str,
        page: str,
        title: str,
        body: str,
        section: str,
        current: str = "",
        toc: list[tuple[int, str, str]] | None = None,
        description: str = "",
    ) -> str:
        t = lambda key, **values: self.t(language, key, **values)  # noqa: E731
        depth = page.count("/")
        root = "../" * depth
        prefix = "" if language == "en" else "zh/"
        other = "zh" if language == "en" else "en"
        other_root = (root + "zh/") if language == "en" else (root + "../")
        other_href = other_root + page
        asset_root = root if language == "en" else root + "../"
        canonical = f"{self.base_url}{prefix}{page}"
        alternate = f"{self.base_url}{'' if other == 'en' else 'zh/'}{page}"
        html_lang = "en" if language == "en" else "zh-CN"
        full_title = title if page == "index.html" else f"{title} · {t('book')}"
        toc_html = ""
        if toc and len(toc) >= 3:
            entries = "".join(
                f'<li class="toc-{level}"><a href="#{esc(anchor)}">{esc(text)}</a></li>'
                for level, anchor, text in toc
            )
            toc_html = (
                f'<aside class="toc" aria-label="{esc(t("on_this_page"))}">'
                f'<p class="toc-title">{t("on_this_page")}</p><ul>{entries}</ul></aside>'
            )
        css = self.assets["std.css"]
        script = self.assets["std.js"]
        search = self.assets[f"search-index.{language}.js"]
        return f"""<!doctype html>
<html lang="{html_lang}" data-lang="{language}">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{esc(full_title)}</title>
<meta name="description" content="{esc(description or title)}">
<meta name="color-scheme" content="dark light">
<link rel="canonical" href="{esc(canonical)}">
<link rel="alternate" hreflang="{'en' if language == 'en' else 'zh-CN'}" href="{esc(canonical)}">
<link rel="alternate" hreflang="{'zh-CN' if other == 'zh' else 'en'}" href="{esc(alternate)}">
<link rel="icon" type="image/png" href="{esc(self.site_url)}/favicon-512.png">
<script>(function(){{try{{var t=localStorage.getItem('theme');if(t!=='light'&&t!=='dark'){{t=window.matchMedia('(prefers-color-scheme: light)').matches?'light':'dark'}}document.documentElement.dataset.theme=t}}catch(e){{document.documentElement.dataset.theme='dark'}}}})();</script>
<link rel="stylesheet" href="{asset_root}{css}">
</head>
<body data-root="{root}" data-other="{esc(other_href)}">
<a class="skip" href="#main">{t('skip')}</a>
<header class="top">
  <button class="menu" type="button" aria-controls="sidebar" aria-expanded="false" aria-label="{esc(t('menu'))}"><span></span><span></span><span></span></button>
  <a class="brand" href="{root}index.html"><span class="brand-mark" aria-hidden="true">&gt;_</span><span class="brand-name">OpenAI4S</span><span class="brand-std">std</span></a>
  <div class="search" role="search">
    <input id="search" type="search" autocomplete="off" spellcheck="false" placeholder="{esc(t('search'))}" aria-label="{esc(t('search'))}" aria-controls="results" data-empty="{esc(t('no_results'))}">
    <kbd>/</kbd>
    <div id="results" class="results" role="listbox" hidden></div>
  </div>
  <nav class="top-links" aria-label="site">
    <span class="version">{esc(self.surface.version)}</span>
    <a href="{esc(self.site_url)}/">{t('home')}</a>
    <a href="{esc(self.site_url)}/docs/{'zh/' if language == 'zh' else ''}">{t('docs')}</a>
    <a href="{REPOSITORY}" rel="noopener">GitHub</a>
    <a class="lang" href="{esc(other_href)}" hreflang="{'zh-CN' if other == 'zh' else 'en'}" data-set-lang="{other}" title="{esc(t('language_title'))}">{t('language')}</a>
    <button class="theme" type="button" aria-label="{esc(t('theme'))}" title="{esc(t('theme'))}"><span aria-hidden="true"></span></button>
  </nav>
</header>
<div class="frame">
<nav id="sidebar" class="sidebar" aria-label="{esc(t('menu'))}">
{self.sidebar(language, page, section, current)}
</nav>
<main id="main" class="content">
{body}
<footer class="foot">
  <p>{t('generated', version=esc(self.surface.version), commit=self._pinned_commit(), date=esc(self.date))} {t('license')}</p>
</footer>
</main>
{toc_html}
</div>
<script src="{asset_root}{search}" defer></script>
<script src="{asset_root}{script}" defer></script>
</body>
</html>
"""

    def sidebar(self, language: str, page: str, section: str, current: str) -> str:
        t = lambda key: self.t(language, key)  # noqa: E731
        book = self.sources.book

        def entry(url: str, label: str, *, item_id: str = "", code: bool = True) -> str:
            active = (
                ' aria-current="page"'
                if (item_id and item_id == current) or url == page
                else ""
            )
            text = f"<code>{esc(label)}</code>" if code else esc(label)
            return f'<li><a href="{esc(self.href(page, url))}"{active}>{text}</a></li>'

        def block(title: str, entries: list[str]) -> str:
            return f'<p class="side-title">{esc(title)}</p><ul>{"".join(entries)}</ul>'

        modules = [
            ("std", t("book"), "index.html"),
            ("host", "host", "host/index.html"),
            ("tools", "tools", "tools/index.html"),
            ("cli", "cli", "cli/index.html"),
            ("config", "config", "config/index.html"),
            ("all", t("all_items"), "all.html"),
        ]
        parts = ['<ul class="side-modules">']
        for key, label, url in modules:
            active = ' class="open"' if key == section else ""
            current_attr = ' aria-current="page"' if url == page else ""
            inner = (
                f"<code>{esc(label)}</code>"
                if key in ("host", "tools", "cli", "config")
                else esc(label)
            )
            parts.append(
                f'<li{active}><a href="{esc(self.href(page, url))}"{current_attr}>{inner}</a></li>'
            )
        parts.append("</ul>")
        if section == "host":
            for group in book.get("host_groups", []):
                names = [
                    n for n in group.get("items", []) if n in self.surface.functions
                ]
                parts.append(
                    block(
                        group["title"][language],
                        [
                            entry(self.surface.functions[n].url, n, item_id=f"host.{n}")
                            for n in names
                        ],
                    )
                )
            parts.append(
                block(
                    t("namespaces"),
                    [
                        entry(item.url, f"host.{name}", item_id=item.id)
                        for name, item in self.ordered_namespaces()
                    ],
                )
            )
            parts.append(
                block(
                    t("types"),
                    [
                        entry(item.url, name, item_id=item.id)
                        for name, item in self.surface.types.items()
                    ],
                )
            )
        elif section == "tools":
            titles = book.get("tool_groups", {})
            for group in self.surface.tool_groups:
                members = [
                    tool
                    for tool in self.surface.tools.values()
                    if tool.extra["group"] == group["id"]
                ]
                if not members:
                    continue
                parts.append(
                    block(
                        titles.get(group["id"], {}).get(language, group["id"]),
                        [
                            entry(tool.url, tool.name, item_id=tool.id)
                            for tool in members
                        ],
                    )
                )
        elif section == "cli":
            for group, names in self.surface.command_groups:
                parts.append(
                    block(
                        t(f"group_{group}"),
                        [
                            entry(self.surface.commands[n].url, n, item_id=f"cli.{n}")
                            for n in names
                            if n in self.surface.commands
                        ],
                    )
                )
        return "\n".join(parts)

    def ordered_namespaces(self) -> list[tuple[str, Item]]:
        order = list(self.sources.book.get("namespaces", []))
        names = [n for n in order if n in self.surface.namespaces]
        names += [n for n in self.surface.namespaces if n not in names]
        return [(name, self.surface.namespaces[name]) for name in names]

    # -- pages -------------------------------------------------------------
    def chapter(
        self, page: str, name: str, language: str
    ) -> tuple[str, list[tuple[int, str, str]]]:
        renderer = self.markdown(page, None)
        text = self.sources.chapters.get((name, language)) or self.sources.chapters.get(
            (name, "en"), ""
        )
        # The chapter's own H1 is the page title; drop it from the body.
        text = re.sub(r"\A\s*# .*\n", "", text, count=1)
        return renderer.render(text, mode="md"), renderer.headings

    def chapter_title(self, name: str, language: str, fallback: str) -> str:
        text = self.sources.chapters.get((name, language), "")
        match = re.match(r"\s*# +(.*)", text)
        return match.group(1).strip() if match else fallback

    def crumbs(self, page: str, language: str, trail: list[tuple[str, str]]) -> str:
        links = [
            (
                f'<a href="{esc(self.href(page, url))}">{esc(label)}</a>'
                if url
                else f"<span>{esc(label)}</span>"
            )
            for label, url in trail
        ]
        return f'<nav class="crumbs" aria-label="breadcrumb">{"<i>::</i>".join(links)}</nav>'

    def build(self) -> None:
        for language in LANGS:
            self.page_home(language)
            self.page_host(language)
            for item in self.surface.functions.values():
                self.page_function(item, language)
            for _name, item in self.ordered_namespaces():
                self.page_container(item, language)
            for item in self.surface.types.values():
                self.page_container(item, language)
            self.page_tools(language)
            for tool in self.surface.tools.values():
                self.page_tool(tool, language)
            self.page_cli(language)
            for command in self.surface.commands.values():
                self.page_command(command, language)
            self.page_config(language)
            self.page_all(language)

    def emit(self, language: str, page: str, html_text: str) -> None:
        key = page if language == "en" else f"zh/{page}"
        if key in self.pages:
            raise SystemExit(f"two pages want {key}")
        self.pages[key] = html_text

    def page_home(self, language: str) -> None:
        page = "index.html"
        t = lambda key, **values: self.t(language, key, **values)  # noqa: E731
        body, headings = self.chapter(page, "index", language)
        counts = {
            "host": len(self.surface.functions)
            + sum(len(n.children) for n in self.surface.namespaces.values())
            + sum(len(n.children) for n in self.surface.types.values()),
            "tools": len(self.surface.tools),
            "cli": len(self.surface.commands)
            + sum(len(c.children) for c in self.surface.commands.values()),
            "config": len(self.surface.variables),
        }
        rows = []
        for key in ("host", "tools", "cli", "config"):
            title = self.chapter_title(key, language, key)
            lead = self.module_lead(key, language)
            rows.append(
                f'<tr><td><a href="{esc(self.href(page, MODULE_URLS[key]))}"><code>{key}</code></a>'
                f'<span class="count">{t("items", count=counts[key])}</span></td>'
                f"<td><strong>{esc(title)}</strong><br>{self.markdown(page, None).inline(lead, mode='md')}</td></tr>"
            )
        modules = (
            f'<h2 id="modules">{t("modules")}</h2>'
            f'<div class="table"><table class="index modules"><tbody>{"".join(rows)}</tbody></table></div>'
        )
        title = t("book")
        head = (
            f'<header class="page-head"><p class="eyebrow">OpenAI4S {esc(self.surface.version)}</p>'
            f"<h1>{esc(title)}</h1></header>"
        )
        self.emit(
            language,
            page,
            self.shell(
                language=language,
                page=page,
                title=title,
                body=head + body + modules,
                section="std",
                toc=[*headings, (2, "modules", t("modules"))],
                description=self.module_lead("index", language),
            ),
        )

    def module_lead(self, name: str, language: str) -> str:
        text = self.sources.chapters.get((name, language)) or self.sources.chapters.get(
            (name, "en"), ""
        )
        text = re.sub(r"\A\s*# .*\n", "", text, count=1).strip()
        return " ".join(text.split("\n\n", 1)[0].split())

    def page_host(self, language: str) -> None:
        page = MODULE_URLS["host"]
        t = lambda key, **values: self.t(language, key, **values)  # noqa: E731
        body, headings = self.chapter(page, "host", language)
        toc = list(headings)
        sections = []
        for group in self.sources.book.get("host_groups", []):
            names = [n for n in group.get("items", []) if n in self.surface.functions]
            if not names:
                continue
            anchor = f"group-{group['id']}"
            toc.append((2, anchor, group["title"][language]))
            blurb = group.get("blurb", {}).get(language, "")
            sections.append(
                f'<h2 id="{anchor}">{esc(group["title"][language])}</h2>'
                + (
                    f"<p>{self.markdown(page, None).inline(blurb, mode='md')}</p>"
                    if blurb
                    else ""
                )
                + self.summary_table(
                    page, [self.surface.functions[n] for n in names], language
                )
            )
        toc.append((2, "namespaces", t("namespaces")))
        namespace_rows = []
        for _name, item in self.ordered_namespaces():
            namespace_rows.append(
                f'<tr><td><a href="{esc(self.href(page, item.url))}"><code>{esc(item.display)}</code></a></td>'
                f"<td>{self.markdown(page, None).inline(self.summary(item, language), mode='doc')}</td></tr>"
            )
        sections.append(
            f'<h2 id="namespaces">{t("namespaces")}</h2>'
            f'<div class="table"><table class="index"><tbody>{"".join(namespace_rows)}</tbody></table></div>'
        )
        toc.append((2, "types", t("types")))
        sections.append(
            f'<h2 id="types">{t("types")}</h2>'
            + self.summary_table(page, self.surface.types.values(), language)
        )
        title = self.chapter_title("host", language, "host")
        head = (
            self.crumbs(page, language, [("std", "index.html"), ("host", "")])
            + f'<header class="page-head"><p class="eyebrow">{t("module")}</p>'
            f"<h1><code>host</code> <span>{esc(title)}</span></h1></header>"
        )
        self.emit(
            language,
            page,
            self.shell(
                language=language,
                page=page,
                title=f"host — {title}",
                body=head + body + "".join(sections),
                section="host",
                toc=toc,
                description=self.module_lead("host", language),
            ),
        )

    def tool_for(self, item: Item) -> Item | None:
        for tool in self.surface.tools.values():
            if tool.extra["host_method"] == item.name:
                return tool
        return None

    def page_function(self, item: Item, language: str) -> None:
        page = item.url
        t = lambda key, **values: self.t(language, key, **values)  # noqa: E731
        aside = []
        if item.name in self.surface.denied:
            aside.append(
                f'<div class="callout"><strong>{t("control_only")}</strong> '
                f"{t('control_only_text', name=esc(item.name))}</div>"
            )
        tool = self.tool_for(item)
        related = ""
        if tool is not None:
            related = (
                f'<p class="related">{t("same_as_tool")}: '
                f'<a href="{esc(self.href(page, tool.url))}"><code>{esc(tool.name)}</code></a></p>'
            )
        toc = []
        body = (
            self.crumbs(
                page,
                language,
                [("std", "index.html"), ("host", MODULE_URLS["host"]), (item.name, "")],
            )
            + f'<header class="page-head"><p class="eyebrow">{t("function")}</p>'
            f"<h1><code>{esc(item.display)}</code></h1>{self.source_html(item, language)}</header>"
            f'<pre class="sig main"><code>{self.signature_html(page, item)}</code></pre>'
            + "".join(aside)
            + f'<div class="doc">{self.doc_html(page, item, language)}</div>'
            + related
        )
        table = self.params_table(page, item, language)
        if table:
            toc.append((2, "parameters", t("parameters")))
            body += f'<h2 id="parameters">{t("parameters")}</h2>{table}'
        examples = self.examples_html(item, language)
        if examples:
            toc.append((2, "examples", t("examples")))
            body += examples
        self.add_index(language, item)
        self.emit(
            language,
            page,
            self.shell(
                language=language,
                page=page,
                title=item.display,
                body=body,
                section="host",
                current=item.id,
                toc=toc,
                description=self.summary(item, language),
            ),
        )

    def page_container(self, item: Item, language: str) -> None:
        """A namespace (``host.skills``) or a handle type (``Segment``)."""
        page = item.url
        t = lambda key, **values: self.t(language, key, **values)  # noqa: E731
        is_type = item.kind == "class"
        aside = []
        if not is_type and item.name in self.surface.denied:
            aside.append(
                f'<div class="callout"><strong>{t("control_only")}</strong> '
                f"{t('control_only_text', name=esc(item.name))}</div>"
            )
        if is_type:
            origins = self._origins.get(item.name, [])
            if origins:
                links = ", ".join(
                    f'<a href="{esc(self.href(page, origin.url))}"><code>{esc(origin.display)}</code></a>'
                    for origin in origins
                )
                aside.append(
                    f'<p class="related">{t("handle_text", origins=links)}</p>'
                )
            bases = item.extra.get("bases") or []
            declaration = f'<span class="k">class</span> <span class="sig-name">{esc(item.name)}</span>'
            if bases:
                declaration += f"({esc(bases[0])})"
        else:
            declaration = ""
        toc: list[tuple[int, str, str]] = []
        sections = []
        calls = [c for c in item.children if c.kind in ("call", "index")]
        methods = [c for c in item.children if c.kind == "method"]
        properties = [c for c in item.children if c.kind in ("property", "alias")]
        for label, members in (
            (
                (
                    t("callable")
                    if any(c.kind == "call" for c in calls)
                    else t("indexing")
                ),
                calls,
            ),
            (t("methods"), methods),
            (t("properties"), properties),
        ):
            if not members:
                continue
            anchor = slug(label)
            toc.append((2, anchor, label))
            sections.append(f'<h2 id="{esc(anchor)}">{esc(label)}</h2>')
            for member in members:
                toc.append(
                    (
                        3,
                        _anchor(member),
                        (
                            member.name.strip("_")
                            if member.kind in ("call", "index")
                            else member.name
                        ),
                    )
                )
                sections.append(self.member_html(page, member, language))
                if member.kind != "alias":
                    self.add_index(language, member, name=self.index_name(member))
        examples = self.examples_html(item, language)
        if examples:
            toc.insert(0, (2, "examples", t("examples")))
        head = (
            self.crumbs(
                page,
                language,
                [("std", "index.html"), ("host", MODULE_URLS["host"]), (item.name, "")],
            )
            + f'<header class="page-head"><p class="eyebrow">{t("class") if is_type else t("namespace")}</p>'
            f"<h1><code>{esc(item.display)}</code></h1>{self.source_html(item, language)}</header>"
            + (
                f'<pre class="sig main"><code>{declaration}</code></pre>'
                if declaration
                else ""
            )
            + "".join(aside)
            + f'<div class="doc">{self.doc_html(page, item, language)}</div>'
            + examples
        )
        self.add_index(language, item)
        self.emit(
            language,
            page,
            self.shell(
                language=language,
                page=page,
                title=item.display,
                body=head + "".join(sections),
                section="host",
                current=item.id,
                toc=toc,
                description=self.summary(item, language),
            ),
        )

    def index_name(self, member: Item) -> str:
        owner = self.by_id.get(member.id.rsplit(".", 1)[0])
        if owner is not None and owner.kind == "class":
            return f"{owner.name}.{member.name}"
        if member.kind == "call":
            return f"{member.display}()"
        if member.kind == "index":
            return f"{member.display}[]"
        return member.display

    def page_tools(self, language: str) -> None:
        page = MODULE_URLS["tools"]
        t = lambda key, **values: self.t(language, key, **values)  # noqa: E731
        body, headings = self.chapter(page, "tools", language)
        toc = list(headings)
        titles = self.sources.book.get("tool_groups", {})
        sections = []
        for group in self.surface.tool_groups:
            members = [
                tool
                for tool in self.surface.tools.values()
                if tool.extra["group"] == group["id"]
            ]
            if not members:
                continue
            entry = titles.get(group["id"], {})
            title = entry.get(language, group["id"])
            description = (
                group["description"]
                if language == "en"
                else entry.get("zh_description", group["description"])
            )
            anchor = f"group-{group['id']}"
            toc.append((2, anchor, title))
            badge = t("always_on") if group["always"] else t("on_demand")
            sections.append(
                f'<h2 id="{anchor}">{esc(title)} <span class="badge">{badge}</span></h2>'
                f"<p>{esc(description)}</p>"
                + self.summary_table(page, members, language)
            )
        title = self.chapter_title("tools", language, "tools")
        head = (
            self.crumbs(page, language, [("std", "index.html"), ("tools", "")])
            + f'<header class="page-head"><p class="eyebrow">{t("module")}</p>'
            f"<h1><code>tools</code> <span>{esc(title)}</span></h1></header>"
        )
        self.emit(
            language,
            page,
            self.shell(
                language=language,
                page=page,
                title=f"tools — {title}",
                body=head + body + "".join(sections),
                section="tools",
                toc=toc,
                description=self.module_lead("tools", language),
            ),
        )

    def schema_type(self, schema: Mapping[str, Any]) -> str:
        if "enum" in schema:
            return " | ".join(
                json.dumps(value, ensure_ascii=False) for value in schema["enum"]
            )
        kind = schema.get("type")
        if isinstance(kind, list):
            return " | ".join(str(entry) for entry in kind)
        if kind == "array":
            inner = schema.get("items")
            return (
                f"array<{self.schema_type(inner)}>"
                if isinstance(inner, dict)
                else "array"
            )
        for key in ("anyOf", "oneOf"):
            if key in schema:
                return " | ".join(self.schema_type(option) for option in schema[key])
        return str(kind or "any")

    def schema_limits(self, schema: Mapping[str, Any]) -> str:
        labels = {
            "minimum": "≥ {}",
            "maximum": "≤ {}",
            "minLength": "length ≥ {}",
            "maxLength": "length ≤ {}",
            "minItems": "items ≥ {}",
            "maxItems": "items ≤ {}",
        }
        parts = [
            template.format(schema[key])
            for key, template in labels.items()
            if key in schema
        ]
        if "default" in schema:
            parts.append(f"default {json.dumps(schema['default'], ensure_ascii=False)}")
        return ", ".join(parts)

    def page_tool(self, tool: Item, language: str) -> None:
        page = tool.url
        t = lambda key, **values: self.t(language, key, **values)  # noqa: E731
        extra = tool.extra
        titles = self.sources.book.get("tool_groups", {})
        group = next(g for g in self.surface.tool_groups if g["id"] == extra["group"])
        group_title = titles.get(group["id"], {}).get(language, group["id"])
        flags = [
            t("flag_read_only") if extra["read_only"] else t("flag_mutates"),
            t("flag_approval") if extra["requires_approval"] else t("flag_no_approval"),
        ]
        if extra["needs_network"]:
            flags.append(t("flag_network"))
        if extra["writes_files"]:
            flags.append(t("flag_writes"))
        if extra["dangerous"]:
            flags.append(t("flag_dangerous"))
        facts = [
            (
                t("group"),
                f'<a href="{esc(self.href(page, MODULE_URLS["tools"]))}#group-{esc(group["id"])}">{esc(group_title)}</a>'
                f' <span class="muted">({t("always_on") if group["always"] else t("on_demand")})</span>',
            ),
            (t("behaviour"), " · ".join(esc(flag) for flag in flags)),
            (t("side_effect"), f"<code>{esc(extra['side_effect_class'])}</code>"),
        ]
        twin = self.surface.functions.get(extra["host_method"])
        if twin is not None:
            facts.append(
                (
                    t("same_as_host"),
                    f'<a href="{esc(self.href(page, twin.url))}"><code>{esc(twin.display)}</code></a>',
                )
            )
        facts_html = "".join(
            f"<dt>{label}</dt><dd>{value}</dd>" for label, value in facts
        )
        schema = extra["schema"]
        properties = schema.get("properties") or {}
        required = set(schema.get("required") or [])
        toc = []
        if properties:
            rows = []
            for name, spec in properties.items():
                spec = spec if isinstance(spec, dict) else {}
                limits = self.schema_limits(spec)
                need = (
                    f'<span class="req">{t("required")}</span>'
                    if name in required
                    else f'<span class="muted">{t("optional")}</span>'
                )
                description = self.markdown(page, tool).inline(
                    str(spec.get("description", "")), mode="doc"
                )
                rows.append(
                    f"<tr><td><code>{esc(name)}</code><br>{need}</td>"
                    f"<td><code>{esc(self.schema_type(spec))}</code>"
                    + (
                        f'<br><span class="muted">{esc(limits)}</span>'
                        if limits
                        else ""
                    )
                    + f"</td><td>{description}</td></tr>"
                )
            head = f"<tr><th>{t('name')}</th><th>{t('type')}</th><th>{t('description')}</th></tr>"
            note = (
                f'<p class="muted">{t("schema_note")}</p>' if language == "zh" else ""
            )
            params = (
                f'<h2 id="parameters">{t("parameters")}</h2>{note}'
                f'<div class="table"><table class="params-table"><thead>{head}</thead>'
                f"<tbody>{''.join(rows)}</tbody></table></div>"
            )
            toc.append((2, "parameters", t("parameters")))
        else:
            params = (
                f'<h2 id="parameters">{t("parameters")}</h2><p>{t("no_parameters")}</p>'
            )
        call = {
            name: self.example_value(spec if isinstance(spec, dict) else {})
            for name, spec in properties.items()
            if name in required
        }
        signature = (
            f'<span class="sig-name">{esc(tool.name)}</span>'
            f'<span class="sig-type">({esc(json.dumps(call, ensure_ascii=False))})</span>'
        )
        body = (
            self.crumbs(
                page,
                language,
                [
                    ("std", "index.html"),
                    ("tools", MODULE_URLS["tools"]),
                    (tool.name, ""),
                ],
            )
            + f'<header class="page-head"><p class="eyebrow">{t("tool")}</p>'
            f"<h1><code>{esc(tool.name)}</code></h1>{self.source_html(tool, language)}</header>"
            f'<pre class="sig main"><code>{signature}</code></pre>'
            f'<div class="doc">{self.doc_html(page, tool, language)}</div>'
            f'<dl class="facts">{facts_html}</dl>'
            + params
            + self.examples_html(tool, language)
        )
        self.add_index(language, tool)
        self.emit(
            language,
            page,
            self.shell(
                language=language,
                page=page,
                title=tool.name,
                body=body,
                section="tools",
                current=tool.id,
                toc=toc,
                description=self.summary(tool, language),
            ),
        )

    @staticmethod
    def example_value(spec: Mapping[str, Any]) -> Any:
        if "enum" in spec and spec["enum"]:
            return spec["enum"][0]
        kind = spec.get("type")
        if isinstance(kind, list):
            kind = kind[0]
        return {
            "string": "…",
            "integer": 0,
            "number": 0,
            "boolean": False,
            "array": [],
            "object": {},
        }.get(str(kind), "…")

    def options_table(
        self, page: str, options: list[dict[str, Any]], language: str
    ) -> str:
        if not options:
            return ""
        t = lambda key: self.t(language, key)  # noqa: E731
        rows = []
        for option in options:
            if option["positional"]:
                name = f"<code>{esc(option['name'])}</code>"
            else:
                name = ", ".join(
                    f"<code>{esc(flag)}</code>" for flag in option["flags"]
                )
                if option["metavar"]:
                    name += f" <var>{esc(option['metavar'])}</var>"
            extras = []
            if option["choices"]:
                extras.append(
                    " | ".join(f"<code>{esc(c)}</code>" for c in option["choices"])
                )
            if option["default"]:
                extras.append(f"{t('default')}: <code>{esc(option['default'])}</code>")
            if option["required"] and not option["positional"]:
                extras.append(f'<span class="req">{t("required")}</span>')
            description = self.markdown(page, None).inline(option["help"], mode="doc")
            if extras:
                description += f'<br><span class="muted">{" · ".join(extras)}</span>'
            rows.append(f"<tr><td>{name}</td><td>{description}</td></tr>")
        return f'<div class="table"><table class="options"><tbody>{"".join(rows)}</tbody></table></div>'

    def command_body(self, page: str, item: Item, language: str, level: int) -> str:
        t = lambda key: self.t(language, key)  # noqa: E731
        extra = item.extra
        parts = [f'<pre class="sig"><code>{esc(extra["usage"])}</code></pre>']
        description = extra.get("description", "")
        if description and language == "en":
            parts.append(self.markdown(page, None).render(description, mode="doc"))
        elif description:
            parts.append(
                f'<details class="original"><summary>{esc(item.display)} --help</summary>'
                + self.markdown(page, None).render(description, mode="doc")
                + "</details>"
            )
        positionals = [o for o in extra["options"] if o["positional"]]
        flags = [o for o in extra["options"] if not o["positional"]]
        if positionals:
            parts.append(f"<h{level}>{t('arguments')}</h{level}>")
            parts.append(self.options_table(page, positionals, language))
        if flags:
            parts.append(f"<h{level}>{t('options')}</h{level}>")
            parts.append(self.options_table(page, flags, language))
        if extra.get("epilog"):
            parts.append(code_block("text", extra["epilog"]))
        return "".join(parts)

    def page_command(self, command: Item, language: str) -> None:
        page = command.url
        t = lambda key, **values: self.t(language, key, **values)  # noqa: E731
        toc: list[tuple[int, str, str]] = []
        note = f'<p class="muted">{t("options_note")}</p>' if language == "zh" else ""
        body = (
            self.crumbs(
                page,
                language,
                [
                    ("std", "index.html"),
                    ("cli", MODULE_URLS["cli"]),
                    (command.name, ""),
                ],
            )
            + f'<header class="page-head"><p class="eyebrow">{t("command")}</p>'
            f"<h1><code>{esc(command.display)}</code></h1>{self.source_html(command, language)}</header>"
            f'<div class="doc"><p>{self.markdown(page, None).inline(self.summary(command, language), mode="doc")}</p></div>'
            + note
            + self.command_body(page, command, language, 2)
            + self.examples_html(command, language)
        )
        if command.children:
            toc.append((2, "subcommands", t("subcommands")))
            body += f'<h2 id="subcommands">{t("subcommands")}</h2>'
            for child in command.children:
                anchor = child.url.split("#", 1)[1]
                toc.append((3, anchor, child.display.removeprefix("openai4s ")))
                text, notice = self.localized(child, language)
                lead = self.markdown(page, None).inline(text, mode="doc")
                if notice:
                    lead = f'<span class="notice">{t(notice)}</span> ' + lead
                body += (
                    f'<section class="member" id="{esc(anchor)}">'
                    f"<h3><code>{esc(child.display)}</code>"
                    f'<a class="anchor-link" href="#{esc(anchor)}" aria-label="link">§</a></h3>'
                    f"<p>{lead}</p>{self.command_body(page, child, language, 4)}</section>"
                )
                self.add_index(language, child)
        self.add_index(language, command)
        self.emit(
            language,
            page,
            self.shell(
                language=language,
                page=page,
                title=command.display,
                body=body,
                section="cli",
                current=command.id,
                toc=toc,
                description=self.summary(command, language),
            ),
        )

    def page_cli(self, language: str) -> None:
        page = MODULE_URLS["cli"]
        t = lambda key, **values: self.t(language, key, **values)  # noqa: E731
        body, headings = self.chapter(page, "cli", language)
        toc = list(headings)
        sections = []
        grouped: set[str] = set()
        for group, names in self.surface.command_groups:
            members = [
                self.surface.commands[n] for n in names if n in self.surface.commands
            ]
            grouped.update(c.name for c in members)
            anchor = f"group-{group}"
            toc.append((2, anchor, t(f"group_{group}")))
            sections.append(
                f'<h2 id="{anchor}">{t(f"group_{group}")}</h2>'
                + self.summary_table(page, members, language)
            )
        rest = [c for name, c in self.surface.commands.items() if name not in grouped]
        if rest:
            sections.append(self.summary_table(page, rest, language))
        global_options = self.surface.cli_copy.get("global_options") or []
        if global_options:
            toc.append((2, "global-options", t("global_options")))
            sections.append(
                f'<h2 id="global-options">{t("global_options")}</h2>'
                + self.options_table(page, global_options, language)  # type: ignore[arg-type]
            )
        title = self.chapter_title("cli", language, "cli")
        head = (
            self.crumbs(page, language, [("std", "index.html"), ("cli", "")])
            + f'<header class="page-head"><p class="eyebrow">{t("module")}</p>'
            f"<h1><code>cli</code> <span>{esc(title)}</span></h1></header>"
        )
        self.emit(
            language,
            page,
            self.shell(
                language=language,
                page=page,
                title=f"cli — {title}",
                body=head + body + "".join(sections),
                section="cli",
                toc=toc,
                description=self.module_lead("cli", language),
            ),
        )

    def page_config(self, language: str) -> None:
        page = MODULE_URLS["config"]
        t = lambda key, **values: self.t(language, key, **values)  # noqa: E731
        body, headings = self.chapter(page, "config", language)
        toc = [*headings, (2, "variables", t("variables"))]
        rows = []
        blob = f"{REPOSITORY}/blob/{self.links.ref}" if self.links.ref else ""
        for variable in self.surface.variables:
            name = variable["name"]
            label = f"{name}*" if variable["prefix"] else name
            anchor = f"var.{name}"
            sites = []
            for path in variable["sites"][:3]:
                short = path.removeprefix("openai4s/")
                target = self.links.url(path)
                sites.append(
                    f'<a href="{esc(target)}" rel="noopener"><code>{esc(short)}</code></a>'
                    if target
                    else f"<code>{esc(short)}</code>"
                )
            more = len(variable["sites"]) - 3
            if more > 0:
                sites.append(f'<span class="muted">+{more}</span>')
            documented = []
            for document in variable["documents"][:3]:
                label_text = document.removeprefix("docs/")
                documented.append(
                    f'<a href="{blob}/{esc(document)}" rel="noopener">{esc(label_text)}</a>'
                    if blob
                    else esc(label_text)
                )
            extra = len(variable["documents"]) - 3
            if extra > 0:
                documented.append(f'<span class="muted">+{extra}</span>')
            tag = (
                f' <span class="badge">{t("prefix")}</span>'
                if variable["prefix"]
                else ""
            )
            rows.append(
                f'<tr id="{esc(anchor)}"><td><a class="anchor" href="#{esc(anchor)}"><code>{esc(label)}</code></a>{tag}</td>'
                f"<td>{'<br>'.join(sites)}</td><td>{'<br>'.join(documented)}</td></tr>"
            )
            self.index[language].append(
                {
                    "n": label,
                    "k": t("kind_variable"),
                    "u": f"{page}#{anchor}",
                    "s": ", ".join(variable["sites"][:2]),
                }
            )
        head_row = (
            f"<tr><th>{t('variable')}</th>"
            f"<th>{t('read_in')}</th><th>{t('documented_in')}</th></tr>"
        )
        table = (
            f'<h2 id="variables">{t("variables")} <span class="count">{t("items", count=len(rows))}</span></h2>'
            f'<div class="table"><table class="variables"><thead>{head_row}</thead>'
            f"<tbody>{''.join(rows)}</tbody></table></div>"
        )
        title = self.chapter_title("config", language, "config")
        head = (
            self.crumbs(page, language, [("std", "index.html"), ("config", "")])
            + f'<header class="page-head"><p class="eyebrow">{t("module")}</p>'
            f"<h1><code>config</code> <span>{esc(title)}</span></h1></header>"
        )
        self.emit(
            language,
            page,
            self.shell(
                language=language,
                page=page,
                title=f"config — {title}",
                body=head + body + table,
                section="config",
                toc=toc,
                description=self.module_lead("config", language),
            ),
        )

    def page_all(self, language: str) -> None:
        page = MODULE_URLS["all"]
        t = lambda key, **values: self.t(language, key, **values)  # noqa: E731

        def listing(title: str, anchor: str, entries: list[tuple[str, str]]) -> str:
            links = "".join(
                f'<li><a href="{esc(self.href(page, url))}"><code>{esc(label)}</code></a></li>'
                for label, url in entries
            )
            return (
                f'<h2 id="{anchor}">{esc(title)} <span class="count">{t("items", count=len(entries))}</span></h2>'
                f'<ul class="all">{links}</ul>'
            )

        members = [
            (self.index_name(child), child.url)
            for owner in [
                *self.surface.namespaces.values(),
                *self.surface.types.values(),
            ]
            for child in owner.children
            if child.kind != "alias"
        ]
        sections = [
            (
                "functions",
                t("functions"),
                [(i.display, i.url) for i in self.surface.functions.values()],
            ),
            (
                "namespaces",
                t("namespaces"),
                [(i.display, i.url) for _n, i in self.ordered_namespaces()],
            ),
            (
                "types",
                t("types"),
                [(i.display, i.url) for i in self.surface.types.values()],
            ),
            ("methods", t("methods"), members),
            (
                "tools",
                t("tools"),
                [(i.name, i.url) for i in self.surface.tools.values()],
            ),
            (
                "commands",
                t("commands"),
                [(i.display, i.url) for i in self.surface.commands.values()],
            ),
        ]
        body = (
            self.crumbs(page, language, [("std", "index.html"), (t("all_items"), "")])
            + f'<header class="page-head"><h1>{t("all_items")}</h1></header>'
            + "".join(
                listing(title, anchor, sorted(entries))
                for anchor, title, entries in sections
            )
        )
        self.emit(
            language,
            page,
            self.shell(
                language=language,
                page=page,
                title=t("all_items"),
                body=body,
                section="all",
                toc=[(2, anchor, title) for anchor, title, _entries in sections],
            ),
        )

    # -- writing -----------------------------------------------------------
    def prepare_assets(self) -> dict[str, bytes]:
        """Name the assets by content hash before any page refers to them."""
        files: dict[str, bytes] = {}
        for name in ("std.css", "std.js"):
            data = (BOOK / name).read_bytes()
            stem, suffix = name.rsplit(".", 1)
            hashed = f"{stem}.{hashlib.sha256(data).hexdigest()[:10]}.{suffix}"
            self.assets[name] = hashed
            files[hashed] = data
        return files

    def write(self, out: Path) -> int:
        files = self.prepare_assets()
        # Search indexes are named after the pages are built, so pages refer to
        # a fixed name and the index carries a cache-busting query instead.
        for language in LANGS:
            self.assets[f"search-index.{language}.js"] = (
                f"search-index.{language}.js?v={self.commit[:10]}"
            )
        self.build()
        for language in LANGS:
            payload = json.dumps(
                self.index[language], ensure_ascii=False, separators=(",", ":")
            )
            files[f"search-index.{language}.js"] = (
                f"window.STD_INDEX={payload};\n".encode("utf-8")
            )
        for key, text in self.pages.items():
            files[key] = text.encode("utf-8")
        files["sitemap.xml"] = self.sitemap().encode("utf-8")
        files[MARKER] = (
            json.dumps(
                {
                    "version": self.surface.version,
                    "commit": self.commit,
                    "date": self.date,
                },
                indent=2,
            )
            + "\n"
        ).encode("utf-8")
        _prepare_output(out)
        for relative, data in files.items():
            target = out / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        return len(self.pages)

    def sitemap(self) -> str:
        urls = "".join(
            f"<url><loc>{esc(self.base_url + key)}</loc><lastmod>{esc(self.date)}</lastmod></url>"
            for key in sorted(self.pages)
        )
        return (
            '<?xml version="1.0" encoding="UTF-8"?>'
            f'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{urls}</urlset>\n'
        )


def _prepare_output(out: Path) -> None:
    """Empty `out` for a rebuild, but only if a previous build made it."""
    if out.exists():
        if not out.is_dir():
            raise SystemExit(f"{out} exists and is not a directory")
        if any(out.iterdir()) and not (out / MARKER).is_file():
            raise SystemExit(
                f"{out} is not empty and was not written by this script "
                f"(no {MARKER}); refusing to replace it"
            )
        for entry in out.iterdir():
            if entry.is_dir() and not entry.is_symlink():
                shutil.rmtree(entry)
            else:
                entry.unlink()
    out.mkdir(parents=True, exist_ok=True)


# --------------------------------------------------------------------------
# Command line
# --------------------------------------------------------------------------


def _git(*args: str) -> str:
    return SourceLinks._git(*args)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0])
    parser.add_argument("--out", type=Path, help="directory to write the site into")
    parser.add_argument(
        "--check", action="store_true", help="verify docs/std/ against the source"
    )
    parser.add_argument(
        "--restamp",
        nargs="+",
        metavar="ID",
        help="record that these zh.md sections match the current English (or `all`)",
    )
    parser.add_argument(
        "--dump-items",
        action="store_true",
        help="print every translatable item as JSON (id, kind, digest, text)",
    )
    parser.add_argument(
        "--source-ref",
        help="commit the source links point at (default: merge base with origin/main)",
    )
    parser.add_argument(
        "--book",
        type=Path,
        help="read the hand-written sources from here instead of docs/std/",
    )
    parser.add_argument("--site-url", default="https://openai4s.org")
    parser.add_argument("--base-url", default="https://openai4s.org/std/")
    parser.add_argument(
        "--date", help="build date shown in the footer (default: commit date)"
    )
    args = parser.parse_args(argv)
    if args.book:
        global BOOK
        BOOK = args.book.resolve()

    book = load_book()
    surface = load_surface(book)
    if args.dump_items:
        payload = [
            {"id": item.id, "kind": item.kind, "digest": item.digest, "text": item.doc}
            for item in translatable(surface).values()
        ]
        json.dump(payload, sys.stdout, ensure_ascii=False, indent=1)
        print()
        return 0
    if args.restamp:
        return restamp(surface, args.restamp)
    sources = load_sources(book)
    errors = check(surface, sources)
    if args.check or errors:
        for error in errors:
            print(f"std book: {error}", file=sys.stderr)
        if errors:
            print(f"std book: {len(errors)} problem(s)", file=sys.stderr)
            if args.check or not args.out:
                return 1
        elif args.check and not args.out:
            items = len(surface.by_id())
            print(f"std book: sources match the API ({items} items)")
            return 0
    if not args.out:
        parser.error(
            "nothing to do: pass --out DIR, --check, --restamp or --dump-items"
        )
    commit = _git("rev-parse", "HEAD") or "unknown"
    date = args.date or _git("log", "-1", "--format=%cs") or "unknown"
    site = Site(
        surface,
        sources,
        links=SourceLinks(args.source_ref),
        site_url=args.site_url,
        base_url=args.base_url,
        date=date,
        commit=commit,
    )
    count = site.write(args.out)
    print(f"std book: wrote {count} pages to {args.out}")
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
