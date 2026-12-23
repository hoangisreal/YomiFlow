"""Tests for the asynchronous Batch API adapters and SQLite-backed BatchRunner."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from yomiflow.infra.llm.batch import (
    BatchRequest,
    BatchResult,
    BatchRunner,
    BatchStatus,
    GeminiBatchAdapter,
    OpenAIBatchAdapter,
)
from yomiflow.infra.llm.profiles import ModelPrice
from yomiflow.infra.llm.types import LLMRequest, LLMResult, Message, Usage
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import open_db


class _FakeOpenAIBatchClient:
    def __init__(
        self,
        *,
        status: str = "completed",
        lines: list[dict[str, Any]] | None = None,
        error_lines: list[dict[str, Any]] | None = None,
    ):
        self.uploaded = b""
        self.uploaded_name = ""
        self.created_kwargs: dict[str, Any] = {}
        self._status = status
        self._lines = lines or []
        self._error_lines = error_lines or []
        self.files = SimpleNamespace(create=self._create_file, content=self._file_content)
        self.batches = SimpleNamespace(create=self._create_batch, retrieve=self._retrieve_batch)

    def _create_file(self, *, file: Any, purpose: str) -> Any:
        assert purpose == "batch"
        self.uploaded_name = getattr(file, "name", "")
        self.uploaded = file.read()
        return SimpleNamespace(id="file_in_1")

    def _create_batch(self, **kwargs: Any) -> Any:
        self.created_kwargs = kwargs
        return SimpleNamespace(id="batch_1")

    def _retrieve_batch(self, _remote_id: str) -> Any:
        return SimpleNamespace(
            status=self._status,
            request_counts=SimpleNamespace(completed=len(self._lines)),
            output_file_id="file_out_1" if self._lines else None,
            error_file_id="file_err_1" if self._error_lines else None,
            errors="boom fake-key-for-redaction-test" if self._status == "failed" else None,
        )

    def _file_content(self, file_id: str) -> Any:
        rows = self._error_lines if file_id == "file_err_1" else self._lines
        return SimpleNamespace(text="\n".join(json.dumps(x) for x in rows))


def test_openai_batch_adapter_roundtrip() -> None:
    lines = [
        {
            "custom_id": "ch1",
            "response": {
                "status_code": 200,
                "body": {
                    "model": "gpt-5",
                    "choices": [{"message": {"content": '{"ok": true}'}}],
                    "usage": {
                        "prompt_tokens": 1000,
                        "completion_tokens": 200,
                        "prompt_tokens_details": {
                            "cached_tokens": 600,
                            "cache_write_tokens": 100,
                        },
                    },
                },
            },
        },
        {
            "custom_id": "ch2",
            "error": {"message": "rate limit"},
            "response": {"status_code": 429, "body": {}},
        },
    ]
    client = _FakeOpenAIBatchClient(status="completed", lines=lines)
    adapter = OpenAIBatchAdapter(client)
    remote = adapter.submit(
        [
            BatchRequest(
                custom_id="ch1",
                request=LLMRequest(
                    model="gpt-5",
                    messages=(
                        Message(role="system", content="SYS"),
                        Message(role="user", content="USER"),
                    ),
                    json_mode=True,
                    max_output_tokens=500,
                ),
            )
        ]
    )
    assert remote == "batch_1"
    assert client.uploaded_name == "batch.jsonl"
    body = json.loads(client.uploaded.decode("utf-8").strip())
    assert body["custom_id"] == "ch1"
    assert body["body"]["max_completion_tokens"] == 500
    assert body["body"]["response_format"] == {"type": "json_object"}

    st = adapter.poll(remote)
    assert st.state == "completed" and st.completed_count == 2
    results = adapter.fetch(remote)
    assert len(results) == 2
    assert results[0].result is not None
    assert results[0].result.text == '{"ok": true}'
    assert results[0].result.usage.cache_hit_tokens == 600
    assert results[0].result.usage.cache_write_tokens == 100
    assert results[0].result.usage.cache_miss_tokens == 300
    assert results[1].result is None and "rate limit" in (results[1].error or "")


def test_gemini_batch_adapter_roundtrip() -> None:
    created: dict[str, Any] = {}

    def create(*, model: str, src: list[dict[str, Any]]) -> Any:
        created["model"] = model
        created["src"] = src
        return SimpleNamespace(name="batches/g1")

    def get(*, name: str) -> Any:
        assert name == "batches/g1"
        return SimpleNamespace(
            state=SimpleNamespace(name="JOB_STATE_SUCCEEDED"),
            dest=SimpleNamespace(
                inlined_responses=[
                    SimpleNamespace(
                        metadata={"custom_id": "c1"},
                        error=None,
                        response=SimpleNamespace(
                            text='{"ok": 1}',
                            usage_metadata=SimpleNamespace(
                                prompt_token_count=500,
                                cached_content_token_count=300,
                                candidates_token_count=100,
                                thoughts_token_count=40,
                            ),
                        ),
                    ),
                    SimpleNamespace(
                        metadata={"custom_id": "c2"},
                        error="safety block",
                        response=None,
                    ),
                ]
            ),
        )

    client = SimpleNamespace(batches=SimpleNamespace(create=create, get=get))
    adapter = GeminiBatchAdapter(client, model="gemini-3.8-flash")
    remote = adapter.submit(
        [
            BatchRequest(
                custom_id="c1",
                request=LLMRequest(
                    model="gemini-3.8-flash",
                    messages=(
                        Message(role="system", content="SYS"),
                        Message(role="user", content="HI"),
                    ),
                    json_mode=True,
                ),
            )
        ]
    )
    assert remote == "batches/g1"
    assert created["src"][0]["system_instruction"] == {"parts": [{"text": "SYS"}]}
    st = adapter.poll(remote)
    assert st.state == "completed"
    res = adapter.fetch(remote)
    assert res[0].result is not None
    assert res[0].result.usage.output_tokens == 140
    assert res[0].result.usage.cache_hit_tokens == 300
    assert res[1].result is None and res[1].error == "safety block"


def test_batch_error_file_expired_state_and_no_double_bill(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from yomiflow.infra.llm import keys

    secret = "fake-key-for-redaction-test"
    monkeypatch.setattr(keys, "_known", {secret})
    err_lines = [{"custom_id": "e1", "error": {"message": f"bad {secret}"}}]
    client = _FakeOpenAIBatchClient(status="completed", lines=[], error_lines=err_lines)
    adapter = OpenAIBatchAdapter(client)
    fetched = adapter.fetch("batch_1")
    assert len(fetched) == 1 and fetched[0].custom_id == "e1"
    assert secret not in (fetched[0].error or "")
    assert "***" in (fetched[0].error or "")

    gem_client = SimpleNamespace(
        batches=SimpleNamespace(
            create=lambda **_k: SimpleNamespace(name="b/1"),
            get=lambda **_k: SimpleNamespace(
                state=SimpleNamespace(name="JOB_STATE_EXPIRED"), error="expired"
            ),
        )
    )
    assert GeminiBatchAdapter(gem_client, model="gemini-3.8-flash").poll("b/1").state == "failed"

    db_path = tmp_path / "yomiflow.db"
    extra = {"m": ModelPrice(input=2.0, cached_input=0.2, output=4.0, batch_discount=0.25)}
    provider = _FakeBatchProvider(
        states=[BatchStatus("remote_42", "completed", completed_count=1)],
        results=[
            BatchResult(
                custom_id="r1",
                result=LLMResult(
                    provider="fake",
                    model="m",
                    text="OK",
                    usage=Usage(input_tokens=1_000_000, output_tokens=500_000),
                ),
            )
        ],
    )
    runner = BatchRunner(provider, extra_prices=extra, sleep=lambda _s: None)
    with open_db(db_path) as conn:
        jid = runner.submit(
            conn,
            [
                BatchRequest(
                    "r1", LLMRequest(model="m", messages=(Message(role="user", content="x"),))
                )
            ],
            volume_id=None,
            model="m",
            purpose="prescan.map",
        )
        st1, r1 = runner.wait_and_fetch(conn, jid, max_polls=2)
        assert st1.state == "completed" and len(r1) == 1
        # Calling wait_and_fetch again on a completed job must not re-fetch or double-bill.
        st2, r2 = runner.wait_and_fetch(conn, jid, max_polls=2)
        assert st2.state == "completed" and r2 == []
        assert conn.execute("SELECT COUNT(*) FROM llm_call").fetchone()[0] == 1
        assert conn.execute("SELECT cost_usd FROM llm_call").fetchone()[0] == pytest.approx(1.0)


class _FakeBatchProvider:
    name = "fake"

    def __init__(self, states: list[BatchStatus], results: list[BatchResult]) -> None:
        self._states = list(states)
        self._results = results
        self.polls = 0

    def submit(self, _requests: Any) -> str:
        return "remote_42"

    def poll(self, _remote_id: str) -> BatchStatus:
        st = self._states[min(self.polls, len(self._states) - 1)]
        self.polls += 1
        return st

    def fetch(self, _remote_id: str) -> list[BatchResult]:
        return list(self._results)


def test_batch_runner_persists_polls_and_bills_discounted_cost(tmp_path: Path) -> None:
    db_path = tmp_path / "yomiflow.db"
    extra = {"m": ModelPrice(input=2.0, cached_input=0.2, output=4.0)}
    provider = _FakeBatchProvider(
        states=[
            BatchStatus("remote_42", "in_progress", completed_count=0),
            BatchStatus("remote_42", "completed", completed_count=1),
        ],
        results=[
            BatchResult(
                custom_id="r1",
                result=LLMResult(
                    provider="fake",
                    model="m",
                    text="OK",
                    usage=Usage(input_tokens=1_000_000, output_tokens=500_000),
                ),
            )
        ],
    )
    sleeps: list[float] = []
    runner = BatchRunner(provider, extra_prices=extra, sleep=sleeps.append)
    with open_db(db_path) as conn:
        with pytest.raises(ValueError):
            runner.submit(conn, [], volume_id=None, model="m", purpose="prescan.map")
        jid = runner.submit(
            conn,
            [
                BatchRequest(
                    "r1", LLMRequest(model="m", messages=(Message(role="user", content="x"),))
                )
            ],
            volume_id=None,
            model="m",
            purpose="prescan.map",
        )
        assert repo.get_batch_job(conn, jid).status == "submitted"
        assert len(repo.list_batch_jobs(conn, status="submitted")) == 1
        status, results = runner.wait_and_fetch(conn, jid, poll_interval_s=0.1, max_polls=5)
        assert status.state == "completed" and len(results) == 1
        assert sleeps == [0.1]
        assert repo.get_batch_job(conn, jid).status == "completed"
        # Full price = 2.0 + 2.0 = 4.0; Batch 50% discount = 2.0.
        cost = conn.execute("SELECT cost_usd FROM llm_call").fetchone()[0]
        assert cost == pytest.approx(2.0)

        # Failed job updates status and returns empty results without billing.
        fail_provider = _FakeBatchProvider(
            states=[BatchStatus("remote_42", "failed", error="quota")],
            results=[],
        )
        fail_runner = BatchRunner(fail_provider, extra_prices=extra, sleep=sleeps.append)
        fid = fail_runner.submit(
            conn,
            [
                BatchRequest(
                    "r2", LLMRequest(model="m", messages=(Message(role="user", content="y"),))
                )
            ],
            volume_id=None,
            model="m",
            purpose="review.audit",
        )
        fst, fres = fail_runner.wait_and_fetch(conn, fid, max_polls=2)
        assert fst.state == "failed" and fres == []
        assert repo.get_batch_job(conn, fid).error == "quota"
