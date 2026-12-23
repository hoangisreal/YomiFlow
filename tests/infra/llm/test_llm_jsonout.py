"""Structured JSON extraction and schema-validated retry loop (llm/jsonout.py)."""

from __future__ import annotations

import logging

import pytest
from pydantic import BaseModel
from support.pipeline import make_runner

from yomiflow.infra.llm.jsonout import BadJSONError, ask_json, extract_json
from yomiflow.infra.llm.mock import MockProvider


class _Item(BaseModel):
    name: str
    count: int


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ('{"name": "Rin", "count": 2}', '{"name": "Rin", "count": 2}'),
        ("[1, 2, 3]", "[1, 2, 3]"),
        ('```json\n{"name": "Rin", "count": 2}\n```', '{"name": "Rin", "count": 2}'),
        ("```\n[1, 2]\n```", "[1, 2]"),
        ('Sure! Here it is:\n{"a": [1, 2]}\nHope that helps.', '{"a": [1, 2]}'),
        ('Prefix [{"x": 1}] suffix', '[{"x": 1}]'),
        ('truncated {"a": 1', '{"a": 1'),
        ("no braces at all", "no braces at all"),
    ],
)
def test_extract_json_strips_fences_and_surrounding_prose(raw: str, expected: str) -> None:
    assert extract_json(raw) == expected


def test_ask_json_returns_validated_model_on_first_try() -> None:
    mock = MockProvider(['```json\n{"name": "Rin", "count": 3}\n```'])
    got = ask_json(
        make_runner(mock),
        model="m",
        system="SYS",
        user="USR",
        schema=_Item,
        purpose="prescan.cast",
        thinking="low",
        max_output_tokens=512,
    )
    assert got == _Item(name="Rin", count=3)
    assert len(mock.calls) == 1
    req = mock.calls[0]
    assert req.json_mode is True
    assert req.temperature == 0.2
    assert req.thinking == "low"
    assert req.max_output_tokens == 512


def test_ask_json_repairs_invalid_json_and_validation_errors(
    caplog: pytest.LogCaptureFixture,
) -> None:
    mock = MockProvider(
        [
            "{not json",
            '{"name": "Rin", "count": "not-an-int"}',
            '{"name": "Rin", "count": 7}',
        ]
    )
    with caplog.at_level(logging.WARNING, logger="yomiflow.infra.llm.jsonout"):
        got = ask_json(
            make_runner(mock),
            model="m",
            system="SYS",
            user="USR",
            schema=_Item,
            purpose="prescan.map",
            repairs=2,
        )
    assert got == _Item(name="Rin", count=7)
    assert len(mock.calls) == 3
    # Each repair includes the previous bad assistant text plus schema feedback.
    second = mock.calls[1].messages
    assert second[-2].role == "assistant" and second[-2].content == "{not json"
    assert "Output was not valid" in second[-1].content
    third = mock.calls[2].messages
    assert third[-2].content == '{"name": "Rin", "count": "not-an-int"}'
    assert "count" in third[-1].content
    assert len([r for r in caplog.records if "JSON không hợp lệ" in r.message]) == 2


@pytest.mark.parametrize("repairs", [0, 2])
def test_ask_json_raises_bad_json_error_after_exhausting_repairs(repairs: int) -> None:
    mock = MockProvider(["still broken"] * (repairs + 1))
    with pytest.raises(BadJSONError, match=f"sau {repairs + 1} lần thử"):
        ask_json(
            make_runner(mock),
            model="m",
            system="SYS",
            user="USR",
            schema=_Item,
            purpose="prescan.reduce",
            repairs=repairs,
        )
    assert len(mock.calls) == repairs + 1


def test_ask_json_trims_huge_invalid_reply_on_retry() -> None:
    huge = '{"broken": "' + ("x" * 2000) + '"}'
    mock = MockProvider([huge, '{"name": "Rin", "count": 1}'])
    got = ask_json(
        make_runner(mock),
        model="m",
        system="SYS",
        user="USR",
        schema=_Item,
        purpose="prescan.reduce",
        max_echo_chars=200,
    )
    assert got == _Item(name="Rin", count=1)
    echoed = mock.calls[1].messages[-2].content
    assert "chars omitted" in echoed
    assert len(echoed) < 300
