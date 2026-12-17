"""Undefined-name detection for Python source (Mission 2.9.2): names that are read but that nothing defines, so running the code raises NameError.

Why this exists. A code model changed `apply_discount` to test `quantity >= 10` although `quantity` is not a parameter, a local or a module name anywhere. The file
compiled, the old review rules did not notice, and only the project's tests exposed it. Compiling cannot find this: Python resolves free names only when the line runs.

How it works. No tool such as pyflakes, ruff or pylint is installed here, and AETHER's own runtime is deliberately standard-library only, so this uses the standard
library's `symtable`, which is the compiler's own scope analysis (the same resolution Python performs: local, enclosing function, module global, built-in). A name that
`symtable` resolves as an implicit global, that the module never assigns, imports, defines or declares `global`, and that is not a built-in, is undefined. `ast` is then used
only to find the line numbers of the reads. It is not string matching on source text.

What it deliberately does NOT report (so a finding can be trusted):
  * anything it cannot decide: a module with `from x import *`, a module-level `__getattr__`, or a write through `globals()[...]` / `vars()` / `exec` / `setattr(module, ...)`
    that could define names dynamically makes the whole file "undecidable" and it reports nothing for it, with the reason;
  * names in annotations that are not evaluated (`from __future__ import annotations`, and string annotations);
  * names that are guarded (`try: ... except NameError`) are still reported if used unguarded elsewhere, but a read inside such a `try` is not (a deliberate probe);
  * built-ins, the module dunders (`__file__`, `__name__`, ...), `__class__` in methods and the class-body dunders.
It is a lint-grade check, not a proof: it cannot see names added by a framework at import time, and it checks one file at a time (an `import x` of a missing module is
the import check's job). Known undecidable constructs are reported as such, not guessed at."""

from __future__ import annotations

import ast
import builtins
import symtable
from dataclasses import dataclass

# Names Python itself provides without an import, beyond `dir(builtins)`.
MODULE_DUNDERS = frozenset({"__name__", "__file__", "__doc__", "__package__", "__spec__", "__loader__", "__builtins__", "__path__", "__cached__", "__annotations__", "__debug__",
                            "__dict__", "__class__", "__qualname__", "__module__", "__slots__", "__match_args__", "WindowsError"})   # WindowsError exists only on Windows; code that uses it is platform-guarded
BUILTIN_NAMES = frozenset(dir(builtins)) | MODULE_DUNDERS


@dataclass(frozen=True)
class UndefinedName:
    name: str
    line: int
    scope: str            # the function or class the read is in ("<module>" at the top level)


@dataclass(frozen=True)
class NameReport:
    undefined: tuple[UndefinedName, ...] = ()
    undecidable: str = ""   # why nothing could be decided for this file ("" when it was analysed)
    syntax_error: str = ""


def _scopes(table: symtable.SymbolTable):
    yield table
    for child in table.get_children():
        yield from _scopes(child)


def _dynamic_reason(tree: ast.AST) -> str:
    """Why the module's set of names cannot be known by reading it, or ''."""
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and any(alias.name == "*" for alias in node.names):
            return "it uses `from ... import *`, so the names it defines are not visible"
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == "__getattr__" and _is_module_level(tree, node):
            return "it defines a module-level `__getattr__`, so any attribute may resolve dynamically"
        if isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Name) and func.id in ("exec", "eval", "vars", "globals", "locals", "__import__"):
                # Reading globals() is common and harmless; WRITING through it (or exec/vars) is what defines names invisibly.
                if func.id == "exec" or (func.id == "vars" and not node.args):   # vars(obj) only reads
                    return f"it calls {func.id}(), which can define names at run time"
            if isinstance(func, ast.Name) and func.id == "setattr" and node.args and isinstance(node.args[0], ast.Name) and node.args[0].id in ("sys", "builtins"):
                return "it sets attributes on a module with setattr(), which can define names at run time"
        if isinstance(node, ast.Subscript) and isinstance(node.ctx, (ast.Store, ast.Del)) and isinstance(node.value, ast.Call):
            call = node.value
            if isinstance(call.func, ast.Name) and call.func.id in ("globals", "vars", "locals"):
                return "it writes through globals(), which defines names at run time"
        if isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Store) and isinstance(node.value, ast.Name) and node.value.id == "builtins":
            return "it assigns to the builtins module, which defines names at run time"
    return ""


def _is_module_level(tree: ast.AST, target: ast.AST) -> bool:
    return isinstance(tree, ast.Module) and any(stmt is target for stmt in tree.body)


def _defined_at_module(table: symtable.SymbolTable, tree: ast.AST) -> set[str]:
    """Every name that exists in the module namespace at some point: bound at module level (assignment, import, def, class, loop variable, `with`/`except` target, walrus,
    `match` capture) or bound inside a function that declares it `global`."""
    names = {s.get_name() for s in table.get_symbols() if s.is_assigned() or s.is_imported() or s.is_namespace() or s.is_parameter()}
    for scope in _scopes(table):
        if scope is table:
            continue
        for symbol in scope.get_symbols():
            if symbol.is_declared_global() and (symbol.is_assigned() or symbol.is_imported() or symbol.is_namespace()):
                names.add(symbol.get_name())
    for node in ast.walk(tree):   # `global x` followed by a `del` or an augmented assignment elsewhere still means the author expects `x` to exist
        if isinstance(node, ast.Global):
            names.update(node.names)
    return names


def _guarded_by_name_error(tree: ast.AST) -> set[int]:
    """Line numbers inside a `try:` body whose handlers catch NameError (or everything): a deliberate probe such as `try: unicode except NameError: unicode = str`."""
    lines: set[int] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Try):
            continue
        catches = False
        for handler in node.handlers:
            kinds = handler.type
            if kinds is None:
                catches = True
            else:
                caught = [kinds] if not isinstance(kinds, ast.Tuple) else list(kinds.elts)
                catches = catches or any(isinstance(k, ast.Name) and k.id in ("NameError", "Exception", "BaseException") for k in caught)
        if catches:
            for stmt in node.body:
                lines.update(range(stmt.lineno, (stmt.end_lineno or stmt.lineno) + 1))
    return lines


def _unresolved(symbol: symtable.Symbol) -> bool:
    """The compiler resolved this name to "look it up as a global at run time" (not a local, a parameter or an enclosing function's variable) and it is actually read."""
    return symbol.is_referenced() and symbol.is_global() and not (symbol.is_local() or symbol.is_free() or symbol.is_parameter())


def _scope_nodes(tree: ast.AST) -> dict[tuple[str, int], ast.AST]:
    """(name, first line) -> the ast node of every function and class, to map a symtable scope to the lines it covers."""
    found = {}
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            found[(node.name, node.lineno)] = node
            for decorator in node.decorator_list:   # symtable reports a decorated def at its `def` line in new versions and at the decorator line in older ones
                found.setdefault((node.name, decorator.lineno), node)
    return found


def _enclosing(nodes: dict, line: int) -> str:
    """The innermost function or class that contains this line, for a readable label ("<module>" if none)."""
    best, span = "<module>", None
    for (name, _), node in nodes.items():
        start, end = node.lineno, node.end_lineno or node.lineno
        if start <= line <= end and (span is None or end - start < span):
            best, span = name, end - start
    return best


def find_undefined(source: str, filename: str = "<source>") -> NameReport:
    """Undefined names in one Python source text, each with its line. Never raises: a text that does not compile reports the syntax error and nothing else."""
    try:
        tree = ast.parse(source, filename)
        table = symtable.symtable(source, filename, "exec")
    except SyntaxError as error:
        return NameReport(syntax_error=f"line {error.lineno}: {error.msg}")
    except (ValueError, RecursionError) as error:
        return NameReport(undecidable=f"the file could not be analysed ({type(error).__name__})")
    reason = _dynamic_reason(tree)
    if reason:
        return NameReport(undecidable=reason)
    defined = _defined_at_module(table, tree)
    guarded = _guarded_by_name_error(tree)
    nodes = _scope_nodes(tree)
    found: list[UndefinedName] = []

    def read_lines(name: str, scope_node: ast.AST) -> list[int]:
        """Lines in this scope's OWN body (not in nested functions or classes, which have their own tables) that read `name`."""
        lines = []
        stack = list(ast.iter_child_nodes(scope_node))
        while stack:
            node = stack.pop()
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
                # a nested scope's decorators, defaults and base classes are evaluated in THIS scope
                stack.extend(node.decorator_list if hasattr(node, "decorator_list") else [])
                if isinstance(node, ast.ClassDef):
                    stack.extend(node.bases)
                    stack.extend(k.value for k in node.keywords)
                if not isinstance(node, ast.ClassDef):
                    stack.extend(node.args.defaults)
                    stack.extend(d for d in node.args.kw_defaults if d is not None)
                    everything = [*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs, *([node.args.vararg] if node.args.vararg else []),
                                  *([node.args.kwarg] if node.args.kwarg else [])]
                    stack.extend(a.annotation for a in everything if a.annotation is not None)   # evaluated when the def runs, in THIS scope
                    if getattr(node, "returns", None) is not None:
                        stack.append(node.returns)
                continue
            if isinstance(node, ast.Name) and node.id == name and isinstance(node.ctx, ast.Load):
                lines.append(node.lineno)
            stack.extend(ast.iter_child_nodes(node))
        return sorted(lines)

    for scope in _scopes(table):
        if scope.get_type() == "module":
            owner: ast.AST | None = tree
            label = "<module>"
        else:
            owner = nodes.get((scope.get_name(), scope.get_lineno()))
            label = scope.get_name()
        for symbol in scope.get_symbols():
            name = symbol.get_name()
            if not _unresolved(symbol) or name in BUILTIN_NAMES or name in defined:
                continue
            if owner is None:   # a comprehension, lambda or generator scope: its reads are located through the enclosing function by name below
                continue
            lines = [line for line in read_lines(name, owner) if line not in guarded]
            for line in lines[:1]:
                found.append(UndefinedName(name, line, label))
    # Comprehensions and lambdas are scopes of their own in `symtable` but are not ast.FunctionDef nodes; their free reads show up as reads of the enclosing scope's ast,
    # so reconcile: any referenced-global name of a nested anonymous scope that is not defined anywhere is reported at its first read line in the file.
    reported = {u.name for u in found}
    for scope in _scopes(table):
        if scope.get_type() == "module" or scope.get_name() in {n for n, _ in nodes}:
            continue
        for symbol in scope.get_symbols():
            name = symbol.get_name()
            if name in reported or name in BUILTIN_NAMES or name in defined or not _unresolved(symbol):
                continue
            lines = [n.lineno for n in ast.walk(tree) if isinstance(n, ast.Name) and n.id == name and isinstance(n.ctx, ast.Load) and n.lineno not in guarded]
            if lines:
                found.append(UndefinedName(name, min(lines), _enclosing(nodes, min(lines))))
                reported.add(name)
    unique = {(u.name, u.line, u.scope): u for u in found}
    return NameReport(undefined=tuple(sorted(unique.values(), key=lambda u: (u.line, u.name))))
