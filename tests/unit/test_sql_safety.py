"""No SQL is built from strings (E3; ADR 0001 decision 2): a static guard over app/, scripts/ and migrations/.

Four rules, each with forbidden and allowed examples below:

1. `sql.SQL(x)`: x is a string literal, or a module constant bound only to one. `sql.SQL(variable)` is as dangerous as
   an f-string: it marks whatever string it gets as trusted SQL. (A conditional of two literals is refused too: write
   `sql.SQL("a") if c else sql.SQL("b")`.)
2. `execute`, `executemany` and `copy`, on any object (so `op.execute` in migrations too): the first argument is
   SQL-safe. That is a string literal; a psycopg composition (`sql.SQL(<literal>)` and its `.format()` or `.join()`,
   `sql.Composed`, `sql.Identifier`, `sql.Placeholder`, `+` of those); a name every binding of which is SQL-safe (an
   assignment, or a for-loop over a literal list, or over a list name whose every element and `.append()` is
   SQL-safe; in the function, else a module constant); or a call to a function of the same module whose every
   `return` is SQL-safe.
3. `sql.Literal(...)` only where a parameter can't be used (DDL), with a comment on its line or the line above that
   says so (the word "DDL"). And `.format()` on a composition never gets a plain string: psycopg would quietly quote
   it as a Literal, a client-side value where a parameter belongs.
4. No dynamic SQL inside PostgreSQL: no string may hold a plpgsql `EXECUTE` (only a trigger's `EXECUTE FUNCTION`).

What an AST check can't see, and what covers it instead:
- Types. A `.format()` argument that is a variable may hold a plain string (which psycopg quotes as a Literal) rather
  than a `sql.Identifier`; only literal strings are caught. Covered by convention and review: format arguments are
  `sql.Identifier`, `sql.SQL(<literal>)` or `sql.Placeholder`, built next to the query.
- Values from elsewhere. A parameter, an attribute, or a function from another module is not traced, so rule 2
  refuses it. The guard errs towards refusing; a refused-but-safe query is rewritten so the guard can see it, never
  allowlisted.
- What an identifier names. `sql.Identifier` quotes anything, but can't prove the name is one we meant. Covered by the
  naming rule (clean tables are named only from surrogate ids and the `meaning` enum) and by
  tests/api/test_hostile_names.py, whose catalog snapshot shows hostile input created and dropped nothing.
- Code outside the three folders (the given seed/load_seed.py, the tests), calls the AST can't name
  (`getattr(conn, "execute")`, an aliased bound method), and names bound in nested functions (a function's walk
  includes them). We write none of these; review covers them.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path

import pytest

from app.config import ROOT

CHECKED_DIRS = ("app", "scripts", "migrations")
EXECUTES = frozenset({"execute", "executemany", "copy", "exec_driver_sql"})
COMPOSABLES = frozenset({"Composed", "Identifier", "Placeholder", "Literal"})
DYNAMIC_EXECUTE = re.compile(r"\bEXECUTE\b(?!\s+(FUNCTION|PROCEDURE)\b)")

Function = ast.FunctionDef | ast.AsyncFunctionDef
Scope = Function | ast.Module
Seen = frozenset[tuple[int, str]]


@dataclass(frozen=True)
class Binding:
    """What a name is bound to. With `element`, the name is each element of `value` (a for-loop over it)."""

    value: ast.expr
    scope: Scope
    element: bool = False


def _name(func: ast.expr) -> str | None:
    if isinstance(func, ast.Attribute):
        return func.attr
    if isinstance(func, ast.Name):
        return func.id
    return None


def _literal_text(node: ast.expr) -> bool:
    """A string literal: a constant, implicit or `+` concatenation of constants, or an f-string with no fields."""
    if isinstance(node, ast.Constant):
        return isinstance(node.value, str)
    if isinstance(node, ast.JoinedStr):
        return not any(isinstance(part, ast.FormattedValue) for part in node.values)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        return _literal_text(node.left) and _literal_text(node.right)
    return False


def _plain_string(node: ast.expr) -> bool:
    """Certainly a str, literal or built: what a composition's .format() must never get."""
    if isinstance(node, ast.JoinedStr):
        return True
    if isinstance(node, ast.Constant):
        return isinstance(node.value, str)
    return isinstance(node, ast.BinOp) and (_plain_string(node.left) or _plain_string(node.right))


class Guard:
    """The four rules over one module."""

    def __init__(self, source: str, path: str = "<string>") -> None:
        self.path = path
        self.tree = ast.parse(source, path)
        self.lines = source.splitlines()
        self.parents: dict[ast.AST, ast.AST] = {}
        self.functions: dict[str, Function] = {}
        for node in ast.walk(self.tree):
            for child in ast.iter_child_nodes(node):
                self.parents[child] = node
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                self.functions[node.name] = node

    def scope_of(self, node: ast.AST) -> Scope:
        while node in self.parents:
            node = self.parents[node]
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                return node
        return self.tree

    # -- bindings ----------------------------------------------------------------------------------------------

    def bindings(self, name: str, scope: Scope) -> list[Binding] | None:
        """Every binding of `name` seen from `scope`: in the function if it binds the name there, else at module level.
        None when the guard can't follow it: a parameter, an import, a builtin, or a binding by +=, :=, with, except
        or a comprehension."""
        if not isinstance(scope, ast.Module):
            arguments = scope.args
            parameters = [
                *arguments.posonlyargs,
                *arguments.args,
                *arguments.kwonlyargs,
                arguments.vararg,
                arguments.kwarg,
            ]
            if any(parameter is not None and parameter.arg == name for parameter in parameters):
                return None
            local = self._bound_in(name, scope, list(ast.walk(scope)))
            if local is None or local:
                return local
        return self._bound_in(name, self.tree, self.tree.body) or None

    def _bound_in(self, name: str, scope: Scope, nodes: Sequence[ast.AST]) -> list[Binding] | None:
        found: list[Binding] = []
        for node in nodes:
            if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == name for t in node.targets):
                found.append(Binding(node.value, scope))
            elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.target.id == name:
                if node.value is not None:
                    found.append(Binding(node.value, scope))
            elif isinstance(node, ast.For) and isinstance(node.target, ast.Name) and node.target.id == name:
                found.append(Binding(node.iter, scope, element=True))
            elif self._binds_otherwise(node, name):
                return None
        return found

    @staticmethod
    def _binds_otherwise(node: ast.AST, name: str) -> bool:
        if isinstance(node, ast.AugAssign | ast.NamedExpr | ast.comprehension):
            return isinstance(node.target, ast.Name) and node.target.id == name
        if isinstance(node, ast.withitem):
            return isinstance(node.optional_vars, ast.Name) and node.optional_vars.id == name
        if isinstance(node, ast.ExceptHandler):
            return node.name == name
        if isinstance(node, ast.Import | ast.ImportFrom):
            return any((alias.asname or alias.name.split(".")[0]) == name for alias in node.names)
        return False

    # -- rule 1 ------------------------------------------------------------------------------------------------

    def literal_argument(self, node: ast.expr) -> bool:
        """What sql.SQL may get: a literal, or a module constant bound only to one."""
        if _literal_text(node):
            return True
        if not isinstance(node, ast.Name):
            return False
        bindings = self._bound_in(node.id, self.tree, self.tree.body)
        return bool(bindings) and all(not b.element and _literal_text(b.value) for b in bindings or ())

    # -- rule 2 ------------------------------------------------------------------------------------------------

    def composable(self, node: ast.expr, scope: Scope, seen: Seen = frozenset()) -> bool:
        """A psycopg composition the guard can see all of."""
        if isinstance(node, ast.Call):
            name = _name(node.func)
            if name == "SQL":
                return len(node.args) == 1 and self.literal_argument(node.args[0])
            if name in COMPOSABLES:
                return True
            if name in ("format", "join") and isinstance(node.func, ast.Attribute):
                return self.composable(node.func.value, scope, seen)
            return self._helper_returns(node, seen, self.composable)
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            return self.composable(node.left, scope, seen) and self.composable(node.right, scope, seen)
        if isinstance(node, ast.IfExp):
            return self.composable(node.body, scope, seen) and self.composable(node.orelse, scope, seen)
        if isinstance(node, ast.Name):
            return self._name_is(node.id, scope, seen, self.composable)
        return False

    def safe(self, node: ast.expr, scope: Scope, seen: Seen = frozenset()) -> bool:
        """SQL-safe: a literal, or a composition the guard can see all of."""
        if _literal_text(node) or self.composable(node, scope, seen):
            return True
        if isinstance(node, ast.IfExp):
            return self.safe(node.body, scope, seen) and self.safe(node.orelse, scope, seen)
        if isinstance(node, ast.Name):
            return self._name_is(node.id, scope, seen, self.safe)
        if isinstance(node, ast.Call):
            return self._helper_returns(node, seen, self.safe)
        return False

    Test = Callable[[ast.expr, Scope, Seen], bool]

    def _helper_returns(self, call: ast.Call, seen: Seen, test: Test) -> bool:
        """A call to a function of this module whose every return passes `test`."""
        if not isinstance(call.func, ast.Name) or call.func.id not in self.functions:
            return False
        function = self.functions[call.func.id]
        key = (id(function), "<returns>")
        if key in seen:
            return False
        returns = [node.value for node in ast.walk(function) if isinstance(node, ast.Return)]
        return bool(returns) and all(v is not None and test(v, function, seen | {key}) for v in returns)

    def _name_is(self, name: str, scope: Scope, seen: Seen, test: Test) -> bool:
        key = (id(scope), name)
        if key in seen:
            return False
        bindings = self.bindings(name, scope)
        return bool(bindings) and all(self._binding_is(b, seen | {key}, test) for b in bindings or ())

    def _binding_is(self, binding: Binding, seen: Seen, test: Test) -> bool:
        if binding.element:
            return self._elements_are(binding.value, binding.scope, seen, test)
        return test(binding.value, binding.scope, seen)

    def _elements_are(self, iterable: ast.expr, scope: Scope, seen: Seen, test: Test) -> bool:
        """Every element of what a for-loop walks: a literal list or tuple, or a name bound only to such and grown
        only by .append() / .extend() of what passes too."""
        if isinstance(iterable, ast.List | ast.Tuple):
            return all(test(element, scope, seen) for element in iterable.elts)
        if not isinstance(iterable, ast.Name):
            return False
        bindings = self.bindings(iterable.id, scope)
        if not bindings or any(b.element or not isinstance(b.value, ast.List | ast.Tuple) for b in bindings):
            return False
        for binding in bindings:
            if not self._elements_are(binding.value, binding.scope, seen, test):
                return False
            for method, arguments in _method_calls(binding.scope, iterable.id):
                if method == "append" and len(arguments) == 1 and test(arguments[0], binding.scope, seen):
                    continue
                if (
                    method == "extend"
                    and len(arguments) == 1
                    and self._elements_are(arguments[0], binding.scope, seen, test)
                ):
                    continue
                return False
        return True

    # -- the four rules ----------------------------------------------------------------------------------------

    def offences(self) -> Iterator[str]:
        for node in ast.walk(self.tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and DYNAMIC_EXECUTE.search(node.value):
                yield f"{self.path}:{node.lineno}: plpgsql EXECUTE builds SQL inside PostgreSQL (rule 4)"
            if not isinstance(node, ast.Call):
                continue
            name, scope = _name(node.func), self.scope_of(node)
            if name == "SQL" and node.args and not self.literal_argument(node.args[0]):
                yield f"{self.path}:{node.lineno}: sql.SQL() of something that isn't a literal (rule 1)"
            elif (
                name in EXECUTES
                and isinstance(node.func, ast.Attribute)
                and node.args
                and not self.safe(node.args[0], scope)
            ):
                yield f"{self.path}:{node.lineno}: {name}() of SQL the guard can't see is safe (rule 2)"
            elif name == "Literal" and not self._says_ddl(node.lineno):
                yield f"{self.path}:{node.lineno}: sql.Literal() without a comment saying why: DDL (rule 3)"
            elif (
                name == "format"
                and isinstance(node.func, ast.Attribute)
                and any(_plain_string(arg) for arg in [*node.args, *(keyword.value for keyword in node.keywords)])
                and self.composable(node.func.value, scope)
            ):
                yield f"{self.path}:{node.lineno}: .format() of a plain string, quoted as a Literal (rule 3)"

    def _says_ddl(self, line: int) -> bool:
        return any("#" in text and "DDL" in text.split("#", 1)[1] for text in self.lines[max(0, line - 2) : line])


def _method_calls(scope: Scope, name: str) -> Iterator[tuple[str, list[ast.expr]]]:
    """(method, arguments) of every call of a method on `name` in `scope`, such as qs.append(x)."""
    for node in ast.walk(scope):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == name
        ):
            yield node.func.attr, node.args


def offences(source: str, path: str = "<string>") -> list[str]:
    return list(Guard(source, path).offences())


# -- the guard's own tests --------------------------------------------------------------------------------------

FORBIDDEN = {
    # rule 1: sql.SQL of anything but a literal
    "sql.SQL of a variable": "def f(text):\n    return sql.SQL(text)",
    "sql.SQL of an f-string": 'sql.SQL(f"DROP TABLE {name}")',
    "sql.SQL of a concatenation": 'sql.SQL("DROP TABLE " + name)',
    "sql.SQL of a call": "sql.SQL(load_query())",
    "sql.SQL of an attribute": "sql.SQL(self.query)",
    "SQL imported by name": "from psycopg.sql import SQL\nSQL(text)",
    "sql.SQL of a conditional": 'sql.SQL("a" if flag else "b")',
    "sql.SQL of a module constant that isn't a literal": 'TEXT = read("q.sql")\nsql.SQL(TEXT)',
    "sql.SQL of a module constant bound twice": 'TEXT = "SELECT 1"\nTEXT = TEXT + suffix\nsql.SQL(TEXT)',
    "sql.SQL of a local literal": 'def f():\n    text = "SELECT 1"\n    return sql.SQL(text)',
    # rule 2: execute of SQL the guard can't see is safe
    "an f-string": 'conn.execute(f"SELECT * FROM {table}")',
    "% formatting": 'conn.execute("SELECT * FROM %s" % table)',
    "str.format": 'conn.execute("SELECT * FROM {}".format(table))',
    "concatenation": 'cur.execute("SELECT * FROM " + table)',
    "a parameter": "def run(conn, query):\n    conn.execute(query)",
    "a name bound to a call": "def run(conn):\n    query = load()\n    conn.execute(query)",
    "a name bound twice, once unsafely": (
        'def run(conn, t):\n    q = "SELECT 1"\n    q = "SELECT " + t\n    conn.execute(q)'
    ),
    "a name grown with +=": 'def run(conn, t):\n    q = "SELECT 1"\n    q += t\n    conn.execute(q)',
    "a name bound by with": "def run(conn):\n    with open('q.sql') as q:\n        conn.execute(q)",
    "a loop over a parameter": "def run(conn, queries):\n    for q in queries:\n        conn.execute(q)",
    "a loop over a list holding a variable": (
        'def run(conn, t):\n    for q in ["SELECT 1", t]:\n        conn.execute(q)'
    ),
    "a loop over a list appended to unsafely": (
        'def run(conn, t):\n    qs = ["SELECT 1"]\n    qs.append(t)\n    for q in qs:\n        conn.execute(q)'
    ),
    "a loop over a list changed some other way": (
        'def run(conn, t):\n    qs = ["SELECT 1"]\n    qs.insert(0, t)\n    for q in qs:\n        conn.execute(q)'
    ),
    "a function from another module": "from x import build\nconn.execute(build())",
    "a same-module function returning a parameter": "def build(q):\n    return q\nconn.execute(build(x))",
    "executemany of a parameter": "def f(cur, text, rows):\n    cur.executemany(text, rows)",
    "copy of a parameter": "def f(cur, text):\n    cur.copy(text)",
    "op.execute of a parameter": "def upgrade(statement):\n    op.execute(statement)",
    "sql.SQL of a variable, then formatted": "conn.execute(sql.SQL(text).format(sql.Identifier(name)))",
    "str concatenation inside sql.SQL": 'conn.execute(sql.SQL("DROP TABLE " + name).format())',
    # rule 3: sql.Literal, and plain strings quoted as literals
    "sql.Literal with no comment": 'conn.execute(sql.SQL("SET x = {}").format(sql.Literal(v)))',
    "sql.Literal with a comment that doesn't say DDL": 'q = sql.SQL("{}").format(sql.Literal(v))  # quoted',
    ".format of a plain string": 'conn.execute(sql.SQL("SELECT {}").format("users"))',
    ".format of an f-string keyword": 'conn.execute(sql.SQL("SELECT {t}").format(t=f"x{y}"))',
    # rule 4: dynamic SQL inside PostgreSQL
    "plpgsql EXECUTE": (
        "op.execute(\"CREATE FUNCTION f() RETURNS void LANGUAGE plpgsql AS $$ BEGIN EXECUTE 'x'; END $$\")"
    ),
}

ALLOWED = {
    "a literal with parameters": 'conn.execute("SELECT 1 WHERE a = %s", (a,))',
    "implicit concatenation": 'conn.execute("SELECT 1 " "FROM t")',
    "+ of literals": 'conn.execute("SELECT 1 " + "FROM t")',
    "a composition": 'conn.execute(sql.SQL("DROP TABLE {}").format(sql.Identifier(name)))',
    "a module constant literal": 'Q = "SELECT 1"\nconn.execute(Q)',
    "sql.SQL of a module constant literal": 'Q = "SELECT {}"\nconn.execute(sql.SQL(Q).format(sql.Identifier(n)))',
    "a module constant composition": 'Q = sql.SQL("SELECT {}").format(sql.Identifier("t"))\nconn.execute(Q)',
    "a local composition": (
        'def f(conn, n):\n    q = sql.SQL("SELECT {}").format(sql.Identifier(n))\n    conn.execute(q)'
    ),
    "a loop over a module constant list": (
        'UP = ["CREATE TABLE t ()", "DROP TABLE u"]\ndef up():\n    for s in UP:\n        op.execute(s)'
    ),
    "a loop over a list grown with safe appends": (
        'def f(conn, n):\n    qs = [sql.SQL("A {}").format(sql.Identifier(n))]\n'
        '    qs.append(sql.SQL("B"))\n    for q in qs:\n        conn.execute(q)'
    ),
    "a same-module helper": (
        'def build(n):\n    return sql.SQL("SELECT {}").format(sql.Identifier(n))\nconn.execute(build(x))'
    ),
    "a conditional of two compositions": 'conn.execute(sql.SQL("A") if flag else sql.SQL("B"))',
    "a join of compositions": 'conn.execute(sql.SQL(", ").join([sql.Identifier(a), sql.Identifier(b)]))',
    "sql.Literal with a DDL comment": (
        "# DDL: SET DEFAULT takes no parameters, so the value is quoted here\n"
        'q = sql.SQL("ALTER TABLE t ALTER c SET DEFAULT {}").format(sql.Literal(v))'
    ),
    "a trigger's EXECUTE FUNCTION": (
        'op.execute("CREATE TRIGGER t BEFORE UPDATE ON x FOR EACH ROW EXECUTE FUNCTION f()")'
    ),
    "a placeholder": 'conn.execute(sql.SQL("SELECT {}").format(sql.Placeholder("a")), {"a": 1})',
    "an unrelated .copy()": "settings = defaults.copy()",
}


@pytest.mark.parametrize("code", FORBIDDEN.values(), ids=FORBIDDEN.keys())
def test_the_guard_refuses(code: str) -> None:
    assert offences(code)


@pytest.mark.parametrize("code", ALLOWED.values(), ids=ALLOWED.keys())
def test_the_guard_allows(code: str) -> None:
    assert offences(code) == []


def test_our_code_keeps_every_rule() -> None:
    found = [
        offence
        for folder in CHECKED_DIRS
        for path in sorted((ROOT / folder).rglob("*.py"))
        for offence in offences(path.read_text(encoding="utf-8"), str(Path(path).relative_to(ROOT)))
    ]
    assert found == []


def test_the_guard_reads_the_queries_we_run() -> None:
    """Not vacuous: it sees the execute() and sql.SQL() calls our code is made of."""
    calls = [
        _name(node.func)
        for folder in CHECKED_DIRS
        for path in (ROOT / folder).rglob("*.py")
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, ast.Call)
    ]
    assert calls.count("execute") > 50
    assert calls.count("SQL") > 80
