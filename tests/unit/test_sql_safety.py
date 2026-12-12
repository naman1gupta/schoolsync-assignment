"""No SQL is built from strings: every execute()/copy()/sql.SQL() gets a literal (E3, CLAUDE.md "Never").

A static guard over our code. It can't prove a variable holds a literal, but it catches the usual mistakes:
f-strings, % formatting, .format() and + concatenation passed straight to a SQL call.
"""

from __future__ import annotations

import ast
from collections.abc import Iterator
from pathlib import Path

import pytest

from app.config import ROOT

SQL_CALLS = {"execute", "executemany", "copy", "SQL", "exec_driver_sql"}
CHECKED_DIRS = ("app", "scripts", "migrations")


def _is_literal(node: ast.expr) -> bool:
    if isinstance(node, ast.Constant):
        return True
    return isinstance(node, ast.BinOp) and _is_literal(node.left) and _is_literal(node.right)


def _is_composed_sql(node: ast.expr) -> bool:
    """sql.SQL(<literal>) (or SQL(<literal>)): psycopg's composition, whose .format() quotes what it inserts."""
    if not isinstance(node, ast.Call) or len(node.args) != 1 or not _is_literal(node.args[0]):
        return False
    func = node.func
    return (isinstance(func, ast.Attribute) and func.attr == "SQL") or (isinstance(func, ast.Name) and func.id == "SQL")


def _is_built_string(node: ast.expr) -> bool:
    if isinstance(node, ast.JoinedStr):
        return any(isinstance(part, ast.FormattedValue) for part in node.values)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add | ast.Mod):
        return not _is_literal(node)
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "format":
        return not _is_composed_sql(node.func.value)
    return False


def built_sql_calls(source: str, filename: str = "<string>") -> Iterator[str]:
    for node in ast.walk(ast.parse(source, filename)):
        if not isinstance(node, ast.Call) or not node.args:
            continue
        func = node.func
        name = func.attr if isinstance(func, ast.Attribute) else func.id if isinstance(func, ast.Name) else None
        if name in SQL_CALLS and _is_built_string(node.args[0]):
            yield f"{filename}:{node.lineno}"


@pytest.mark.parametrize(
    "code",
    [
        'conn.execute(f"SELECT * FROM {table}")',
        'conn.execute("SELECT * FROM %s" % table)',
        'conn.execute("SELECT * FROM {}".format(table))',
        'cur.execute("SELECT * FROM " + table)',
        'sql.SQL(f"DROP TABLE {name}")',
        'conn.execute("DROP TABLE {}".format(name))',
        "conn.execute(sql.SQL(text).format(sql.Identifier(name)))",
        'conn.execute(sql.SQL("DROP TABLE " + name).format())',
    ],
)
def test_the_guard_catches_built_sql(code: str) -> None:
    assert list(built_sql_calls(code))


@pytest.mark.parametrize(
    "code",
    [
        'conn.execute("SELECT 1 WHERE a = %s", (a,))',
        'conn.execute("SELECT 1 " "FROM t")',
        'conn.execute("SELECT 1 " + "FROM t")',
        'sql.SQL("SELECT * FROM {}").format(sql.Identifier(name))',
        'conn.execute(sql.SQL("DROP TABLE {}").format(sql.Identifier(name)))',
        "op.execute(statement)",
    ],
)
def test_the_guard_allows_literals_and_composed_sql(code: str) -> None:
    assert not list(built_sql_calls(code))


def test_no_formatted_sql_strings() -> None:
    offenders = [
        location
        for folder in CHECKED_DIRS
        for path in sorted((ROOT / folder).rglob("*.py"))
        for location in built_sql_calls(path.read_text(encoding="utf-8"), str(Path(path).relative_to(ROOT)))
    ]
    assert offenders == []
