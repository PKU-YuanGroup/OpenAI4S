"""Best-effort, dependency-free Cell namespace metadata.

The execution log is immutable, so dependency metadata is captured beside the
source at record time.  Python uses :mod:`ast`; R uses a deliberately small
lexer that recognizes the common assignment/delete forms without importing an
R runtime into the stdlib-only host.

This is a conservative *projection*, not a security boundary and not a claim
that arbitrary Python/R effects can be proven statically.  ``uncertain`` is
set when a construct can mutate the namespace without exposing stable names.
"""

from __future__ import annotations

import ast
import hashlib
import re
from dataclasses import dataclass
from typing import Any, Iterable, Mapping, Sequence

VISIBILITIES = frozenset({"scientific", "scratch", "recovery", "system"})
REPLAY_POLICIES = frozenset({"safe", "conditional", "never"})

#: The Notebook runtime segment a background cell is shown under. It ran in a
#: kernel of its own, so nothing it defined exists in the session's kernel.
BACKGROUND_KERNEL_ID = "python — background"


def ran_in_own_kernel(cell: Mapping[str, Any]) -> bool:
    """True for the Cell of a background job.

    What it read, assigned and deleted were the names of a kernel that ended with
    it, so they say nothing about the session's kernel. The Cells of an environment
    that is named "background" have the same label. Those ran in a generation of the
    session's kernel, and a job has none.
    """

    return cell.get("kernel_id") == BACKGROUND_KERNEL_ID and not cell.get(
        "generation_id"
    )


@dataclass(frozen=True)
class CellDependencyMetadata:
    code_hash: str
    reads: tuple[str, ...]
    writes: tuple[str, ...]
    deletes: tuple[str, ...]
    uncertain: bool = False

    def as_record(self) -> dict[str, Any]:
        return {
            "code_hash": self.code_hash,
            "variable_reads": list(self.reads),
            "variable_writes": list(self.writes),
            "variable_deletes": list(self.deletes),
            "mutation_uncertain": self.uncertain,
        }


@dataclass(frozen=True)
class _Scope:
    locals: frozenset[str]
    globals: frozenset[str] = frozenset()
    deferred: bool = False
    comprehension: bool = False


def _own_name(node: ast.AST) -> str | None:
    """What a pattern of `match`, or an `except ... as`, binds by itself."""

    return getattr(node, "rest" if isinstance(node, ast.MatchMapping) else "name")


class _Bindings(ast.NodeVisitor):
    """Collect bindings in one function scope, excluding nested scopes."""

    def __init__(self, arguments: ast.arguments | None = None) -> None:
        self.locals: set[str] = set()
        self.globals: set[str] = set()
        self.nonlocals: set[str] = set()
        if arguments is not None:
            for arg in (
                *arguments.posonlyargs,
                *arguments.args,
                *arguments.kwonlyargs,
            ):
                self.locals.add(arg.arg)
            if arguments.vararg is not None:
                self.locals.add(arguments.vararg.arg)
            if arguments.kwarg is not None:
                self.locals.add(arguments.kwarg.arg)

    def visit_Name(self, node: ast.Name) -> None:  # noqa: N802
        if isinstance(node.ctx, (ast.Store, ast.Del)):
            self.locals.add(node.id)

    def visit_Global(self, node: ast.Global) -> None:  # noqa: N802
        self.globals.update(node.names)

    def visit_Nonlocal(self, node: ast.Nonlocal) -> None:  # noqa: N802
        self.nonlocals.update(node.names)

    def visit_Import(self, node: ast.Import) -> None:  # noqa: N802
        for alias in node.names:
            self.locals.add(alias.asname or alias.name.split(".", 1)[0])

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:  # noqa: N802
        for alias in node.names:
            if alias.name != "*":
                self.locals.add(alias.asname or alias.name)

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:  # noqa: N802
        self.locals.add(node.name)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:  # noqa: N802
        self.locals.add(node.name)

    def visit_ClassDef(self, node: ast.ClassDef) -> None:  # noqa: N802
        self.locals.add(node.name)

    def visit_Lambda(self, node: ast.Lambda) -> None:  # noqa: N802
        del node

    def _visit_named(self, node: ast.AST) -> None:
        self.generic_visit(node)
        if name := _own_name(node):
            self.locals.add(name)

    visit_ExceptHandler = _visit_named
    visit_MatchAs = visit_MatchStar = visit_MatchMapping = _visit_named


def _function_scope(arguments: ast.arguments, body: Iterable[ast.AST]) -> _Scope:
    bindings = _Bindings(arguments)
    for node in body:
        bindings.visit(node)
    locals_ = bindings.locals - bindings.globals - bindings.nonlocals
    return _Scope(frozenset(locals_), frozenset(bindings.globals), deferred=True)


def _target_names(node: ast.AST) -> set[str]:
    names: set[str] = set()
    if isinstance(node, ast.Name):
        names.add(node.id)
    elif isinstance(node, (ast.Tuple, ast.List)):
        for item in node.elts:
            names.update(_target_names(item))
    return names


def _root_name(node: ast.AST) -> str | None:
    current = node
    while isinstance(current, (ast.Attribute, ast.Subscript)):
        current = current.value
    return current.id if isinstance(current, ast.Name) else None


class _PythonDependencies(ast.NodeVisitor):
    _MUTATING_METHODS = frozenset(
        {
            "add",
            "append",
            "clear",
            "discard",
            "extend",
            "fit",
            "partial_fit",
            "insert",
            "itemset",
            "pop",
            "popitem",
            "put",
            "remove",
            "resize",
            "reverse",
            "setflags",
            "setdefault",
            "sort",
            "step",
            "update",
            "zero_grad",
            "__delitem__",
            "__setitem__",
        }
    )
    _DYNAMIC_MUTATORS = frozenset({"exec", "setattr", "delattr"})

    def __init__(self) -> None:
        self.reads: set[str] = set()
        self.writes: set[str] = set()
        self.deletes: set[str] = set()
        self.uncertain = False
        #: Deleted after the last place that binds them for certain. That place or
        #: this one may not have run, so nobody can say whether they exist.
        self.gone: set[str] = set()
        #: Bound only where Python may never come: in the pattern of a `case`, or
        #: by a `:=` in a comprehension over nothing.
        self.perhaps: set[str] = set()
        self._scopes: list[_Scope] = []
        self._defined_in_cell: set[str] = set()

    def _is_external(self, name: str) -> bool:
        for scope in reversed(self._scopes):
            if name in scope.globals:
                return True
            if name in scope.locals:
                return False
        return True

    def _is_deferred(self) -> bool:
        return any(scope.deferred for scope in self._scopes)

    def _is_a_variable(self, name: str) -> bool:
        """Whether what binds a name here binds a variable of the kernel."""
        if not self._scopes:
            return True
        return name in self._scopes[-1].globals and not self._is_deferred()

    def _write_name(
        self, name: str, *, delete: bool = False, perhaps: bool = False
    ) -> None:
        if not self._is_a_variable(name):
            return
        if delete:
            self.gone.add(name)
        elif not perhaps:
            self.gone.discard(name)
            self.perhaps.discard(name)
        elif name not in self.writes:
            self.perhaps.add(name)
        (self.deletes if delete else self.writes).add(name)
        self._defined_in_cell.add(name)

    def _forget_perhaps(self, before: set[str]) -> None:
        """What follows may read the value that such a name had before the cell."""
        self._defined_in_cell -= self.perhaps - before

    def _mutate_root(self, node: ast.AST, *, delete: bool = False) -> None:
        name = _root_name(node)
        if name is None or not self._is_external(name):
            return
        if name not in self._defined_in_cell:
            self.reads.add(name)
        if not self._is_deferred():
            (self.deletes if delete else self.writes).add(name)
            self._defined_in_cell.add(name)

    def visit_Name(self, node: ast.Name) -> None:  # noqa: N802
        if isinstance(node.ctx, ast.Load):
            if self._is_external(node.id) and node.id not in self._defined_in_cell:
                self.reads.add(node.id)
        elif isinstance(node.ctx, ast.Store):
            self._write_name(node.id)
        elif isinstance(node.ctx, ast.Del):
            self._write_name(node.id, delete=True)

    def visit_Assign(self, node: ast.Assign) -> None:  # noqa: N802
        self.visit(node.value)
        for target in node.targets:
            self._visit_assignment_target(target)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:  # noqa: N802
        self.visit(node.annotation)
        if node.value is not None:
            self.visit(node.value)
        elif isinstance(node.target, ast.Name):
            return  # `x: int` alone binds nothing.
        self._visit_assignment_target(node.target)

    def visit_NamedExpr(self, node: ast.NamedExpr) -> None:  # noqa: N802
        self.visit(node.value)
        scopes = self._scopes
        # In a comprehension it binds the name outside.
        while self._scopes and self._scopes[-1].comprehension:
            self._scopes = self._scopes[:-1]
        self._write_name(node.target.id, perhaps=self._scopes is not scopes)
        self._scopes = scopes

    def _visit_pattern(self, node: ast.AST) -> None:
        self.generic_visit(node)
        if name := _own_name(node):
            self._write_name(name, perhaps=True)

    visit_MatchAs = visit_MatchStar = visit_MatchMapping = _visit_pattern

    def visit_match_case(self, node: ast.match_case) -> None:
        before = set(self._defined_in_cell)
        self.generic_visit(node)
        self._forget_perhaps(before)

    def visit_ExceptHandler(self, node: ast.ExceptHandler) -> None:  # noqa: N802
        if node.type is not None:
            self.visit(node.type)
        inside = {node.name} - self._defined_in_cell if node.name else set()
        self._defined_in_cell |= inside
        for item in node.body:
            self.visit(item)
        self._defined_in_cell -= inside
        # Python deletes the name when the handler ends, whoever had bound it.
        if node.name and self._is_a_variable(node.name):
            self.gone.add(node.name)

    def visit_AugAssign(self, node: ast.AugAssign) -> None:  # noqa: N802
        if isinstance(node.target, ast.Name):
            if (
                self._is_external(node.target.id)
                and node.target.id not in self._defined_in_cell
            ):
                self.reads.add(node.target.id)
            self._write_name(node.target.id)
        else:
            self.visit(node.target)
            self._mutate_root(node.target)
        self.visit(node.value)

    def visit_Delete(self, node: ast.Delete) -> None:  # noqa: N802
        for target in node.targets:
            if isinstance(target, ast.Name):
                self._write_name(target.id, delete=True)
            else:
                self.visit(target)
                # ``del value[key]`` mutates ``value``; it does not remove the
                # root binding itself, so record an in-place write.
                self._mutate_root(target)

    def _visit_assignment_target(self, target: ast.AST) -> None:
        if isinstance(target, ast.Name):
            self._write_name(target.id)
            return
        if isinstance(target, (ast.Tuple, ast.List)):
            for item in target.elts:
                self._visit_assignment_target(item)
            return
        self.visit(target)
        self._mutate_root(target)

    def visit_Import(self, node: ast.Import) -> None:  # noqa: N802
        for alias in node.names:
            self._write_name(alias.asname or alias.name.split(".", 1)[0])

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:  # noqa: N802
        for alias in node.names:
            if alias.name == "*":
                self.uncertain = True
            else:
                self._write_name(alias.asname or alias.name)

    def _visit_function(
        self,
        node: ast.FunctionDef | ast.AsyncFunctionDef,
    ) -> None:
        self._write_name(node.name)
        for decorator in node.decorator_list:
            self.visit(decorator)
        for default in (*node.args.defaults, *node.args.kw_defaults):
            if default is not None:
                self.visit(default)
        if node.returns is not None:
            self.visit(node.returns)
        scope = _function_scope(node.args, node.body)
        self._scopes.append(scope)
        try:
            for item in node.body:
                self.visit(item)
        finally:
            self._scopes.pop()

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:  # noqa: N802
        self._visit_function(node)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:  # noqa: N802
        self._visit_function(node)

    def visit_Lambda(self, node: ast.Lambda) -> None:  # noqa: N802
        scope = _function_scope(node.args, (node.body,))
        self._scopes.append(scope)
        try:
            self.visit(node.body)
        finally:
            self._scopes.pop()

    def visit_ClassDef(self, node: ast.ClassDef) -> None:  # noqa: N802
        self._write_name(node.name)
        for decorator in node.decorator_list:
            self.visit(decorator)
        for base in node.bases:
            self.visit(base)
        for keyword in node.keywords:
            self.visit(keyword.value)
        # A class body executes immediately.  Name stores belong to the class
        # namespace (not the kernel globals), while external loads still form
        # dependencies of the produced class object.
        class_bindings = _Bindings()
        for item in node.body:
            class_bindings.visit(item)
        self._scopes.append(
            _Scope(
                frozenset(class_bindings.locals - class_bindings.globals),
                frozenset(class_bindings.globals),
            )
        )
        try:
            for item in node.body:
                self.visit(item)
        finally:
            self._scopes.pop()

    def _visit_comprehension(
        self,
        generators: Sequence[ast.comprehension],
        values: Sequence[ast.AST],
    ) -> None:
        bound: set[str] = set()
        before = set(self._defined_in_cell)
        # Only the first iterable is evaluated in the enclosing scope.  Every
        # target is local to the implicit scope in Python 3, so a later
        # ``for b in rows[i + 1:]`` reads the comprehension's own ``i``.
        self.visit(generators[0].iter)
        for generator in generators:
            bound.update(_target_names(generator.target))
        self._scopes.append(_Scope(frozenset(bound), comprehension=True))
        try:
            for generator in generators[1:]:
                self.visit(generator.iter)
            for generator in generators:
                for condition in generator.ifs:
                    self.visit(condition)
            for value in values:
                self.visit(value)
        finally:
            self._scopes.pop()
        self._forget_perhaps(before)

    def visit_ListComp(self, node: ast.ListComp) -> None:  # noqa: N802
        self._visit_comprehension(node.generators, (node.elt,))

    def visit_SetComp(self, node: ast.SetComp) -> None:  # noqa: N802
        self._visit_comprehension(node.generators, (node.elt,))

    def visit_GeneratorExp(self, node: ast.GeneratorExp) -> None:  # noqa: N802
        self._visit_comprehension(node.generators, (node.elt,))

    def visit_DictComp(self, node: ast.DictComp) -> None:  # noqa: N802
        self._visit_comprehension(node.generators, (node.key, node.value))

    def visit_Call(self, node: ast.Call) -> None:  # noqa: N802
        self.generic_visit(node)
        if (
            isinstance(node.func, ast.Name)
            and node.func.id in self._DYNAMIC_MUTATORS
            and not self._is_deferred()
        ):
            self.uncertain = True
        if isinstance(node.func, ast.Attribute):
            mutates = (
                node.func.attr in self._MUTATING_METHODS
                or (
                    node.func.attr.endswith("_") and not node.func.attr.startswith("__")
                )
                or any(
                    keyword.arg == "inplace"
                    and isinstance(keyword.value, ast.Constant)
                    and keyword.value.value is True
                    for keyword in node.keywords
                )
            )
            if mutates:
                root = _root_name(node.func.value)
                if root is None:
                    # e.g. ``globals().__setitem__(...)``
                    if not self._is_deferred():
                        self.uncertain = True
                elif self._is_external(root):
                    if root not in self._defined_in_cell:
                        self.reads.add(root)
                    if not self._is_deferred():
                        self.writes.add(root)
                        self._defined_in_cell.add(root)


_R_IDENTIFIER = re.compile(r"(?<![A-Za-z0-9._])([A-Za-z.][A-Za-z0-9._]*)")
_R_RESERVED = frozenset(
    {
        "break",
        "else",
        "FALSE",
        "for",
        "function",
        "if",
        "Inf",
        "in",
        "NA",
        "NaN",
        "next",
        "NULL",
        "repeat",
        "TRUE",
        "while",
    }
)


def _strip_r_literals(code: str) -> tuple[str, bool]:
    """Blank comments/string bodies while preserving offsets and line breaks."""

    output = list(code)
    quote: str | None = None
    escaped = False
    comment = False
    for index, char in enumerate(code):
        if comment:
            if char == "\n":
                comment = False
            else:
                output[index] = " "
            continue
        if quote is not None:
            if escaped:
                escaped = False
                output[index] = " "
            elif char == "\\":
                escaped = True
                output[index] = " "
            elif char == quote:
                quote = None
            else:
                if char != "\n":
                    output[index] = " "
            continue
        if char == "#":
            comment = True
            output[index] = " "
        elif char in {"'", '"', "`"}:
            quote = char
    return "".join(output), quote is not None


def _r_dependencies(code: str) -> tuple[set[str], set[str], set[str], set[str], bool]:
    clean, uncertain = _strip_r_literals(code)
    writes: set[str] = set()
    deletes: set[str] = set()
    removed_at: dict[str, int] = {}
    assignments: list[tuple[str, int, bool]] = []
    target_spans: set[tuple[int, int]] = set()
    ignored_read_spans: set[tuple[int, int]] = set()

    # Ordinary and in-place left assignment.  The optional selector makes
    # ``table$column <-`` and ``table[i] <-`` writes to ``table``.
    selector = r"(?:\$[A-Za-z.][A-Za-z0-9._]*|\[[^\n;]*?\])?"
    left_arrow = re.compile(
        r"(?<![A-Za-z0-9._])([A-Za-z.][A-Za-z0-9._]*)" rf"\s*({selector})\s*(<<-|<-)"
    )
    for match in left_arrow.finditer(clean):
        name = match.group(1)
        in_place = bool(match.group(2))
        writes.add(name)
        assignments.append((name, match.start(1), in_place))
        target_spans.add(match.span(1))
        if match.group(2).lstrip().startswith("$"):
            selector_name = re.search(r"[A-Za-z.][A-Za-z0-9._]*", match.group(2)[1:])
            if selector_name is not None:
                offset = match.start(2) + 1
                ignored_read_spans.add(
                    (
                        offset + selector_name.start(),
                        offset + selector_name.end(),
                    )
                )

    # ``=`` is assignment only at a statement boundary here.  This avoids
    # misclassifying named call arguments such as ``na.rm = TRUE``.
    left_equal = re.compile(
        rf"(?:^|[;\n{{}}])\s*([A-Za-z.][A-Za-z0-9._]*)" rf"\s*({selector})\s*=(?!=)",
        re.MULTILINE,
    )
    for match in left_equal.finditer(clean):
        name = match.group(1)
        in_place = bool(match.group(2))
        writes.add(name)
        assignments.append((name, match.start(1), in_place))
        target_spans.add(match.span(1))
        if match.group(2).lstrip().startswith("$"):
            selector_name = re.search(r"[A-Za-z.][A-Za-z0-9._]*", match.group(2)[1:])
            if selector_name is not None:
                offset = match.start(2) + 1
                ignored_read_spans.add(
                    (
                        offset + selector_name.start(),
                        offset + selector_name.end(),
                    )
                )

    for match in re.finditer(r"(?:->>|->)\s*([A-Za-z.][A-Za-z0-9._]*)", clean):
        writes.add(match.group(1))
        assignments.append((match.group(1), match.start(1), False))
        target_spans.add(match.span(1))

    for match in re.finditer(r"\bfor\s*\(\s*([A-Za-z.][A-Za-z0-9._]*)\s+in\b", clean):
        writes.add(match.group(1))
        assignments.append((match.group(1), match.start(1), False))
        target_spans.add(match.span(1))

    # Only literal symbol arguments are safe to resolve. ``rm(list=...)`` and
    # computed calls deliberately trip the conservative flag.
    for match in re.finditer(r"\b(?:rm|remove)\s*\(([^)]*)\)", clean):
        callee = re.search(r"(?:rm|remove)", match.group(0))
        if callee is not None:
            ignored_read_spans.add(
                (
                    match.start() + callee.start(),
                    match.start() + callee.end(),
                )
            )
        body = match.group(1)
        if re.search(r"\blist\s*=", body):
            uncertain = True
            continue
        pieces = [piece.strip() for piece in body.split(",") if piece.strip()]
        if pieces and all(re.fullmatch(r"[A-Za-z.][A-Za-z0-9._]*", p) for p in pieces):
            deletes.update(pieces)
            removed_at.update(dict.fromkeys(pieces, match.start()))
            body_start = match.start(1)
            for symbol in re.finditer(r"[A-Za-z.][A-Za-z0-9._]*", body):
                ignored_read_spans.add(
                    (
                        body_start + symbol.start(),
                        body_start + symbol.end(),
                    )
                )
        elif pieces:
            uncertain = True

    if re.search(r"\b(?:assign|delayedAssign|dyn.load|load|source)\s*\(", clean):
        uncertain = True
    if re.search(r"\beval\s*\(\s*parse\s*\(", clean):
        uncertain = True

    for match in re.finditer(
        r"(?<![A-Za-z0-9._])([A-Za-z.][A-Za-z0-9._]*)\s*=(?!=)",
        clean,
    ):
        ignored_read_spans.add(match.span(1))

    reads: set[str] = set()
    for match in _R_IDENTIFIER.finditer(clean):
        name = match.group(1)
        span = match.span(1)
        if name in _R_RESERVED or span in target_spans or span in ignored_read_spans:
            continue
        # A value produced earlier in this same Cell is not an input from the
        # previous state revision.
        if any(
            assigned_name == name and position < match.start(1)
            for assigned_name, position, _in_place in assignments
        ):
            continue
        reads.add(name)
    for name, position, in_place in assignments:
        if in_place and not any(
            previous_name == name and previous_position < position
            for previous_name, previous_position, _ in assignments
        ):
            reads.add(name)
    # Removed after its last assignment.
    gone = writes & deletes
    for name, position, _in_place in assignments:
        if position > removed_at.get(name, position):
            gone.discard(name)
    return reads, writes, deletes, gone, uncertain


def analyze_code(code: str, language: str = "python") -> CellDependencyMetadata:
    """Return deterministic static metadata; malformed source never escapes."""

    source = str(code or "")
    code_hash = hashlib.sha256(source.encode("utf-8")).hexdigest()
    normalized_language = str(language or "python").strip().lower()
    if normalized_language == "python":
        try:
            tree = ast.parse(source, mode="exec")
        except (SyntaxError, ValueError, TypeError, MemoryError, RecursionError):
            return CellDependencyMetadata(code_hash, (), (), (), True)
        analyzer = _PythonDependencies()
        try:
            analyzer.visit(tree)
        except (MemoryError, RecursionError):
            return CellDependencyMetadata(code_hash, (), (), (), True)
        return CellDependencyMetadata(
            code_hash,
            tuple(sorted(analyzer.reads)),
            tuple(sorted(analyzer.writes)),
            tuple(sorted(analyzer.deletes)),
            analyzer.uncertain,
        )
    if normalized_language == "r":
        reads, writes, deletes, _gone, uncertain = _r_dependencies(source)
        return CellDependencyMetadata(
            code_hash,
            tuple(sorted(reads)),
            tuple(sorted(writes)),
            tuple(sorted(deletes)),
            uncertain,
        )
    return CellDependencyMetadata(code_hash, (), (), (), True)


def default_visibility(origin: str | None) -> str:
    value = str(origin or "").strip().lower()
    if value == "system":
        return "system"
    if value == "recovery":
        return "recovery"
    return "scientific"


def default_replay_policy(visibility: str) -> str:
    if visibility == "system":
        return "never"
    if visibility == "recovery":
        return "safe"
    return "conditional"


def normalize_string_list(value: Any) -> tuple[str, ...]:
    if not isinstance(value, (list, tuple, set, frozenset)):
        return ()
    return tuple(
        sorted(
            {item.strip() for item in value if isinstance(item, str) and item.strip()}
        )
    )


def _cell_id(cell: Mapping[str, Any], index: int) -> str:
    value = cell.get("producing_cell_id")
    if value:
        return str(value)
    revision = cell.get("state_revision") or cell.get("cell_index") or index + 1
    return f"cell-S{revision}"


#: The report of a Python cell that never compiled: the error itself, after nothing
#: but the place in the cell. Older releases put the frames of the worker before it.
#: A cell that ran can end with the same words, such as the output of a script.
_COMPILE_FAILURE = re.compile(
    r"\A(?:(?>(?:Traceback \(most recent call last\):\n(?:.*\n)*?)?"
    r'  File "<(?:kernel:\d+|cell \d+(?:\.\d+)?)>", line \d+\n)(?:.*\n)*?)?'
    r"(?:SyntaxError|IndentationError|TabError)\b"
)
#: A frame inside the cell itself: the cell's code was running when it failed.
_CELL_FRAME = re.compile(r'File "<(?:kernel:\d+|cell \d+(?:\.\d+)?)>", line \d+, in ')


def cell_never_ran(cell: Mapping[str, Any]) -> bool:
    """Whether none of the cell's code executed, so it changed no namespace.

    Python compiles a whole cell before running any of it, and R parses one
    before evaluating any of it, so a cell that failed there did nothing. Read
    from the kernel's own report rather than re-parsed here: the daemon's
    parser need not be the kernel interpreter's. A SyntaxError raised *while*
    the cell ran (``eval("1 +")``) carries a frame in the cell and does not
    count. A cell cancelled before it started did not run either.
    """
    if str(cell.get("status") or "") not in {"error", "interrupted"}:
        return False
    error = str(cell.get("error") or "")
    if error.startswith("ParseError: "):  # r_worker.R: the parse failed
        return True
    if error.startswith("the cell was cancelled before it started"):
        return True
    return bool(_COMPILE_FAILURE.search(error)) and not _CELL_FRAME.search(error)


#: Code with none of these binds what it says for certain, and keeps it.
_UNSURE_CODE = {
    "python": re.compile(r"\b(?:del|except|case)\b|:="),
    "r": re.compile(r"\b(?:rm|remove)\s*\("),
}


def unsure_names(cell: Mapping[str, Any]) -> tuple[frozenset[str], frozenset[str]]:
    """The names that a cell may have deleted, and those it may not have bound.

    ``tmp = 1; del tmp`` leaves a helper behind that is not there. After ``case
    [angle]:`` there may be an ``angle`` or not, or still the one of an earlier cell.
    """

    code, language = str(cell.get("code") or ""), _namespace(cell)
    if not _UNSURE_CODE[language].search(code):
        return frozenset(), frozenset()
    if language == "r":
        return frozenset(_r_dependencies(code)[3]), frozenset()
    analyzer = _PythonDependencies()
    try:
        analyzer.visit(ast.parse(code))
    except (SyntaxError, ValueError, TypeError, MemoryError, RecursionError):
        return frozenset(), frozenset()
    return frozenset(analyzer.gone), frozenset(analyzer.perhaps)


def _namespace(cell: Mapping[str, Any]) -> str:
    """Python and R cells live in separate kernels, so separate namespaces."""
    language = str(cell.get("language") or "").strip().lower()
    if not language:
        language = str(cell.get("kernel_id") or "python").strip().lower()
    return "r" if language == "r" or language.startswith("r ") else "python"


class _CellBindings(ast.NodeVisitor):
    """How a cell binds its module-level names: by import, as a target, or else.

    Re-running ``import numpy as np`` binds the same module object again, so
    it must not supersede the previous binding and stale every cell that used
    ``np`` -- the agent re-imports its libraries in almost every cell. A name
    the cell also binds some other way is not an idempotent import.

    ``for i in ...`` and ``with open(p) as f`` leave ``i`` and ``f`` behind,
    but the next loop rebinds them without meaning the earlier value by it. A
    name a cell binds *only* as such a target is scratch, not a result.
    """

    def __init__(self) -> None:
        self.imports: dict[str, str] = {}
        self.targets: set[str] = set()
        self.other: set[str] = set()

    def visit_For(self, node: ast.For | ast.AsyncFor) -> None:  # noqa: N802
        self.targets.update(_target_names(node.target))
        self.visit(node.iter)
        for statement in (*node.body, *node.orelse):
            self.visit(statement)

    def visit_AsyncFor(self, node: ast.AsyncFor) -> None:  # noqa: N802
        self.visit_For(node)

    def visit_With(self, node: ast.With | ast.AsyncWith) -> None:  # noqa: N802
        for item in node.items:
            self.visit(item.context_expr)
            if item.optional_vars is not None:
                self.targets.update(_target_names(item.optional_vars))
        for statement in node.body:
            self.visit(statement)

    def visit_AsyncWith(self, node: ast.AsyncWith) -> None:  # noqa: N802
        self.visit_With(node)

    def visit_comprehension(self, node: ast.comprehension) -> None:
        # The target lives in the comprehension's own scope and never leaks.
        self.visit(node.iter)
        for condition in node.ifs:
            self.visit(condition)

    def visit_Import(self, node: ast.Import) -> None:  # noqa: N802
        for alias in node.names:
            if alias.asname:
                self.imports[alias.asname] = "import " + alias.name
            else:
                top = alias.name.split(".", 1)[0]
                self.imports[top] = "import " + top

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:  # noqa: N802
        module = "." * node.level + (node.module or "")
        for alias in node.names:
            if alias.name != "*":
                self.imports[alias.asname or alias.name] = (
                    f"from {module} import {alias.name}"
                )

    def visit_Name(self, node: ast.Name) -> None:  # noqa: N802
        if isinstance(node.ctx, (ast.Store, ast.Del)):
            self.other.add(node.id)

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:  # noqa: N802
        self.other.add(node.name)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:  # noqa: N802
        self.other.add(node.name)

    def visit_ClassDef(self, node: ast.ClassDef) -> None:  # noqa: N802
        self.other.add(node.name)

    def visit_Lambda(self, node: ast.Lambda) -> None:  # noqa: N802
        del node


def _cell_bindings(cell: Mapping[str, Any]) -> tuple[dict[str, str], set[str]]:
    """``(idempotent imports, scratch targets)`` of one Python cell."""
    if _namespace(cell) != "python":
        return {}, set()
    visitor = _CellBindings()
    try:
        visitor.visit(ast.parse(str(cell.get("code") or ""), mode="exec"))
    except (SyntaxError, ValueError, TypeError, MemoryError, RecursionError):
        return {}, set()
    imports = {
        name: target
        for name, target in visitor.imports.items()
        if name not in visitor.other and name not in visitor.targets
    }
    return imports, visitor.targets - visitor.other - set(visitor.imports)


#: Origins whose cells the agent appended in the order it ran them. A manual
#: REPL cell, a recovery replay and a row of unknown origin are not among them.
_AGENT_ORDERED = frozenset({"agent", "delegate"})


def compute_stale_cells(cells: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Project dependency-aware stale flags without altering immutable rows.

    A later named write/delete supersedes the prior value version.  Only Cells
    that consumed that old version (and their transitive consumers) become
    stale; the old producer and independent Cells remain valid historical
    results.  Staleness travels along the variable a consumer actually read:
    a producer that also wrote ``tmp`` does not stale the reader of its
    ``data`` when ``tmp`` is overwritten.  Loop and ``with`` targets and
    underscore temporaries are scratch: they neither supersede nor depend.

    A later unknown namespace mutation invalidates all earlier Cells because
    independence cannot be proven -- except when the agent ran that Cell in
    the course of its own ordered record, where every earlier result was
    already final and flagging all of them says nothing.  A manual or replayed
    Cell (and a row of unknown origin) keeps the conservative answer.

    Python and R are projected separately: an R ``wt <- ...`` cannot change a
    Python ``wt``. A cell none of whose code ran (`cell_never_ran`) neither
    reads nor writes, so a SyntaxError no longer counts as an unknown mutation
    of everything before it. Re-importing the module a name is already bound
    to is not a new value version. Nor does a background job share a variable
    with any other Cell.
    """

    results: list[dict[str, Any]] = [
        {"stale": False, "stale_reasons": []} for _ in cells
    ]
    namespaces: dict[str, list[int]] = {}
    for position, cell in enumerate(cells):
        if not ran_in_own_kernel(cell):
            namespaces.setdefault(_namespace(cell), []).append(position)
    for positions in namespaces.values():
        projected = _stale_in_one_namespace([cells[i] for i in positions], positions)
        for position, item in zip(positions, projected):
            results[position] = item
    return results


def _stale_in_one_namespace(
    cells: Sequence[Mapping[str, Any]], positions: Sequence[int]
) -> list[dict[str, Any]]:
    count = len(cells)
    edges: list[dict[int, set[str]]] = [dict() for _ in range(count)]
    producer: dict[str, int] = {}
    #: What the current producer of each name bound it to, when that was an
    #: import; a later import of the same target binds the same object.
    bound_import: dict[str, str | None] = {}
    external_consumers: dict[str, set[int]] = {}
    # ``roots_are_consumers`` distinguishes a superseded known producer from
    # pre-session/external consumers.  A producer itself remains a valid
    # historical result; only its downstream consumers become stale.
    invalidations: list[tuple[set[int], str, int, bool]] = []
    uncertain_at: list[int] = []
    never_ran = {index for index, cell in enumerate(cells) if cell_never_ran(cell)}
    #: Names whose latest binding was a loop/context target: nothing to read.
    leftover: set[str] = set()

    for index, cell in enumerate(cells):
        if index in never_ran:
            continue
        reads = normalize_string_list(cell.get("variable_reads"))
        writes = normalize_string_list(cell.get("variable_writes"))
        deletes = normalize_string_list(cell.get("variable_deletes"))
        imports, scratch = _cell_bindings(cell)
        for name in reads:
            if name.startswith("_") or name in leftover:
                continue
            source = producer.get(name)
            if source is None:
                external_consumers.setdefault(name, set()).add(index)
            elif source != index:
                edges[source].setdefault(index, set()).add(name)
        for name in sorted(set(writes) | set(deletes)):
            if name.startswith("_"):
                continue
            if name in scratch and name not in deletes:
                leftover.add(name)
                continue
            leftover.discard(name)
            target = None if name in deletes else imports.get(name)
            if target is not None and bound_import.get(name) == target:
                continue
            old = producer.get(name)
            if old is not None and old != index:
                invalidations.append(({old}, name, index, False))
            else:
                consumers = {
                    item for item in external_consumers.get(name, set()) if item < index
                }
                if consumers:
                    invalidations.append((consumers, name, index, True))
            external_consumers.pop(name, None)
            # A tombstone is still a namespace version: a later read/error is
            # downstream of this delete, and a subsequent write supersedes it.
            producer[name] = index
            bound_import[name] = target
        if (
            bool(cell.get("mutation_uncertain"))
            and str(cell.get("origin") or "") not in _AGENT_ORDERED
        ):
            uncertain_at.append(index)

    def label(index: int) -> str:
        revision = cells[index].get("state_revision")
        suffix = f" (S{revision})" if revision is not None else ""
        return _cell_id(cells[index], positions[index]) + suffix

    reasons: list[list[str]] = [[] for _ in range(count)]
    for roots, variable, invalidator, roots_are_consumers in invalidations:
        queue: list[int] = []
        seen: set[int] = set()
        #: A transitive consumer never read ``variable`` itself: name the stale
        #: cell it read from, so the reason is true of the cell it is shown on.
        via: dict[int, int] = {}
        if roots_are_consumers:
            # In record order: a set of positions iterates by their hashes, so
            # which stale cell a reason named moved with the number of cells
            # in front of it.
            queue.extend(sorted(root for root in roots if root < invalidator))
        else:
            for root in roots:
                queue.extend(
                    target
                    for target, names in edges[root].items()
                    if target < invalidator and variable in names
                )
        while queue:
            current = queue.pop(0)
            if current in seen or current >= invalidator:
                continue
            seen.add(current)
            for target in edges[current]:
                if target < invalidator and target not in seen and target not in queue:
                    via[target] = current
                    queue.append(target)
        if not seen:
            continue
        superseded = f"variable '{variable}' was superseded by {label(invalidator)}"
        for current in sorted(seen):
            reason = superseded
            if current in via:
                reason = f"depends on {label(via[current])}: {superseded}"
            if reason not in reasons[current]:
                reasons[current].append(reason)

    for invalidator in uncertain_at:
        if invalidator <= 0:
            continue
        reason = f"{label(invalidator)} may have mutated unknown namespace state"
        for current in range(invalidator):
            # A cell that never ran holds no state for anything to make stale.
            if current not in never_ran and reason not in reasons[current]:
                reasons[current].append(reason)

    return [{"stale": bool(items), "stale_reasons": items} for items in reasons]


__all__ = [
    "BACKGROUND_KERNEL_ID",
    "CellDependencyMetadata",
    "REPLAY_POLICIES",
    "VISIBILITIES",
    "analyze_code",
    "compute_stale_cells",
    "default_replay_policy",
    "default_visibility",
    "normalize_string_list",
    "ran_in_own_kernel",
]
