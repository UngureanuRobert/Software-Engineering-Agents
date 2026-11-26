"""Removing disputed tests from a module by pytest node id (engineering_agents.analysis.testedit)."""

from __future__ import annotations

import ast

from engineering_agents.analysis.testedit import function_of, has_tests, remove_tests

MODULE = '''"""Tests for the new rounding."""

import pytest


@pytest.mark.parametrize("amount", ["1", "2"])
def test_rounds(amount):
    assert amount


def test_keeps_jpy_whole():
    assert 1624 == 1625  # a wrong expectation


class TestAllocate:
    def test_even(self):
        assert True

    async def test_odd(self):
        assert True


def helper():
    return 1
'''


def test_function_ids_drop_the_parametrization() -> None:
    assert function_of("tests/t.py::test_rounds[1]") == "tests/t.py::test_rounds"
    assert function_of("tests/t.py::TestAllocate::test_even") == "tests/t.py::TestAllocate::test_even"


def test_removes_a_function_with_its_decorators_and_a_method() -> None:
    text, removed = remove_tests(
        MODULE,
        ["tests/t.py::test_rounds[2]", "tests/t.py::TestAllocate::test_odd", "tests/t.py::test_missing"],
    )
    assert removed == ["tests/t.py::test_rounds", "tests/t.py::TestAllocate::test_odd"]
    ast.parse(text)
    assert "test_rounds" not in text and "parametrize" not in text and "test_odd" not in text
    assert "def test_keeps_jpy_whole" in text and "def test_even" in text and "def helper" in text
    assert "\n\n\n\n" not in text


def test_a_module_left_without_tests_is_detected() -> None:
    text, _ = remove_tests(
        MODULE,
        [
            "tests/t.py::test_rounds",
            "tests/t.py::test_keeps_jpy_whole",
            "tests/t.py::TestAllocate::test_even",
            "tests/t.py::TestAllocate::test_odd",
        ],
    )
    assert not has_tests(text) and has_tests(MODULE)
