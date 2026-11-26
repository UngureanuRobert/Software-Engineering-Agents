"""Remove test functions from a Python test module by pytest node id (pure; used to set aside a disputed test)."""

from __future__ import annotations

import ast
import re

TEST_DEF = re.compile(r"^\s*(?:async\s+)?def\s+test", re.MULTILINE)


def function_of(nodeid: str) -> str:
    """``tests/x.py::Cls::test_a[p1]`` -> ``tests/x.py::Cls::test_a`` (every parametrization is one function)."""
    return nodeid.split("[", 1)[0]


def split_nodeid(nodeid: str) -> tuple[str, list[str]]:
    path, *names = function_of(nodeid).split("::")
    return path, names


def _find(body: list[ast.stmt], names: list[str]) -> ast.FunctionDef | ast.AsyncFunctionDef | None:
    head, rest = names[0], names[1:]
    for node in body:
        if rest and isinstance(node, ast.ClassDef) and node.name == head:
            return _find(node.body, rest)
        if not rest and isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and node.name == head:
            return node
    return None


def remove_tests(source: str, nodeids: list[str]) -> tuple[str, list[str]]:
    """The module without the given test functions (decorators included) and the node ids actually removed.
    Blank lines left behind are collapsed to two. Raises SyntaxError if the module does not parse."""
    tree = ast.parse(source)
    lines = source.splitlines(keepends=True)
    spans: list[tuple[int, int]] = []
    removed: list[str] = []
    for nodeid in nodeids:
        _, names = split_nodeid(nodeid)
        node = _find(tree.body, names) if names else None
        if node is None or node.end_lineno is None:
            continue
        start = min([d.lineno for d in node.decorator_list] + [node.lineno])
        spans.append((start - 1, node.end_lineno))
        removed.append(function_of(nodeid))
    for start, end in sorted(spans, reverse=True):
        del lines[start:end]
    text = re.sub(r"\n{4,}", "\n\n\n", "".join(lines))
    return text, removed


def has_tests(source: str) -> bool:
    return bool(TEST_DEF.search(source))
