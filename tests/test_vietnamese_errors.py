"""Errors and warnings a person reads are Vietnamese (CLI) and coded for the app (ADR-0011).

A new-user trial of 0.1.0 saw English mixed into Vietnamese messages: the missing-key error,
the keyring probe, the paid-command confirmation and the CLI's "error:" prefixes. These tests
pin the Vietnamese wording where it matters and keep the ``--json`` contract (``type`` names and
exit codes) unchanged.
"""

from __future__ import annotations

import json
import sys
from typing import Any

import pytest

from yomiflow.errors import code_of
from yomiflow.llm import keys
from yomiflow.llm.errors import MissingAPIKeyError


def _code(err: BaseException) -> str | None:
    found = code_of(err)
    return found[0] if found else None


def _py(code: str) -> list[str]:
    return [sys.executable, "-c", code]


# --------------------------------------------------------------------------- API keys
def test_missing_key_is_vietnamese_names_the_variable_and_is_coded() -> None:
    with pytest.raises(MissingAPIKeyError) as err:
        keys.resolve_key("YF_TEST_KEY", who="deepseek")
    text = str(err.value)
    assert text.startswith("chưa có khóa API cho deepseek")
    assert "YF_TEST_KEY" in text and "yomiflow secrets set YF_TEST_KEY" in text
    assert "no API key" not in text and " set " not in text.replace("secrets set", "")
    assert code_of(err.value) == ("api_key_missing", {"who": "deepseek", "env": "YF_TEST_KEY"})


@pytest.mark.parametrize(
    ("cmd", "code", "words"),
    [
        (_py("pass"), "api_key_cmd_no_output", "không in ra"),
        (_py("import sys; sys.exit(3)"), "api_key_cmd_failed", "mã thoát 3"),
        (["/nonexistent/yomiflow-key-helper"], "api_key_cmd_not_run", "không chạy được"),
    ],
)
def test_a_failing_key_command_is_vietnamese_and_coded(
    cmd: list[str], code: str, words: str
) -> None:
    with pytest.raises(MissingAPIKeyError) as err:
        keys.resolve_key(None, cmd, who="t")
    assert words in str(err.value)
    assert _code(err.value) == code


def test_an_empty_key_command_is_coded() -> None:
    with pytest.raises(MissingAPIKeyError) as err:
        keys.resolve_key(None, "   ", who="t")
    assert "trống" in str(err.value) and _code(err.value) == "api_key_cmd_empty"


def _json_rows(out: str) -> list[dict[str, Any]]:
    return [json.loads(line) for line in out.splitlines() if line.strip()]
