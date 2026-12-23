"""Asynchronous Batch API runner for offline workloads (50% discount across major vendors).

Supports submitting independent requests (e.g. ``prescan.map``, ``review.audit``,
``refine --mode editor``), persisting ``batch_job`` state in SQLite for crash-safe resume,
polling completion, and recording discounted cost with ``cost_usd(..., batch=True)``.
"""

from __future__ import annotations

import io
import json
import sqlite3
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, Literal, Protocol

from yomiflow.infra.llm.keys import redact
from yomiflow.infra.llm.pricing import ExtraPrices, cost_usd
from yomiflow.infra.llm.types import LLMRequest, LLMResult, Usage
from yomiflow.infra.store import repo

BatchState = Literal["submitted", "in_progress", "completed", "failed", "cancelled"]


@dataclass(frozen=True, slots=True)
class BatchRequest:
    custom_id: str
    request: LLMRequest


@dataclass(frozen=True, slots=True)
class BatchStatus:
    remote_id: str
    state: BatchState
    completed_count: int = 0
    error: str | None = None


@dataclass(frozen=True, slots=True)
class BatchResult:
    custom_id: str
    result: LLMResult | None
    error: str | None = None


class BatchProvider(Protocol):
    name: str

    def submit(self, requests: Sequence[BatchRequest]) -> str: ...

    def poll(self, remote_id: str) -> BatchStatus: ...

    def fetch(self, remote_id: str) -> list[BatchResult]: ...


_OPENAI_STATE_MAP: dict[str, BatchState] = {
    "validating": "submitted",
    "in_progress": "in_progress",
    "finalizing": "in_progress",
    "completed": "completed",
    "failed": "failed",
    "expired": "failed",
    "cancelling": "cancelled",
    "cancelled": "cancelled",
}


class OpenAIBatchAdapter:
    """OpenAI Batch API adapter over an existing ``openai.OpenAI`` client."""

    def __init__(
        self, client: Any, *, name: str = "openai", completion_window: str = "24h"
    ) -> None:
        self._client = client
        self.name = name
        self._window = completion_window

    def submit(self, requests: Sequence[BatchRequest]) -> str:
        lines: list[str] = []
        for item in requests:
            req = item.request
            body: dict[str, Any] = {
                "model": req.model,
                "messages": [{"role": m.role, "content": m.content} for m in req.messages],
            }
            if req.max_output_tokens is not None:
                body["max_completion_tokens"] = req.max_output_tokens
            if req.temperature is not None:
                body["temperature"] = req.temperature
            if req.json_mode:
                body["response_format"] = {"type": "json_object"}
            lines.append(
                json.dumps(
                    {
                        "custom_id": item.custom_id,
                        "method": "POST",
                        "url": "/v1/chat/completions",
                        "body": body,
                    },
                    ensure_ascii=False,
                )
            )
        payload = io.BytesIO(("\n".join(lines) + "\n").encode("utf-8"))
        # OpenAI validates batch file uploads by extension; a bare BytesIO is rejected with 400.
        payload.name = "batch.jsonl"
        uploaded = self._client.files.create(file=payload, purpose="batch")
        batch = self._client.batches.create(
            input_file_id=uploaded.id,
            endpoint="/v1/chat/completions",
            completion_window=self._window,
        )
        return str(batch.id)

    def poll(self, remote_id: str) -> BatchStatus:
        batch = self._client.batches.retrieve(remote_id)
        raw_state = str(getattr(batch, "status", "in_progress"))
        state = _OPENAI_STATE_MAP.get(raw_state, "in_progress")
        counts = getattr(batch, "request_counts", None)
        completed = int(getattr(counts, "completed", 0) or 0) if counts is not None else 0
        error: str | None = None
        if state == "failed":
            errors = getattr(batch, "errors", None)
            error = redact(str(errors))[:500] if errors else f"batch {remote_id} failed"
        return BatchStatus(remote_id=remote_id, state=state, completed_count=completed, error=error)

    def _parse_jsonl(self, content: str) -> list[BatchResult]:
        results: list[BatchResult] = []
        for line in content.splitlines():
            if not line.strip():
                continue
            row = json.loads(line)
            cid = str(row.get("custom_id") or "")
            err = row.get("error")
            resp = row.get("response") or {}
            body = resp.get("body") or {}
            if err or int(resp.get("status_code") or 200) >= 400:
                results.append(
                    BatchResult(custom_id=cid, result=None, error=redact(str(err or body))[:500])
                )
                continue
            choices = body.get("choices") or []
            text = str(choices[0].get("message", {}).get("content") or "") if choices else ""
            u = body.get("usage") or {}
            details = u.get("prompt_tokens_details") or {}
            hit = int(details.get("cached_tokens") or 0)
            write = int(details.get("cache_write_tokens") or 0)
            prompt_tok = int(u.get("prompt_tokens") or 0)
            usage = Usage(
                input_tokens=prompt_tok,
                cache_hit_tokens=hit,
                cache_miss_tokens=max(prompt_tok - hit - write, 0),
                cache_write_tokens=write,
                output_tokens=int(u.get("completion_tokens") or 0),
            )
            results.append(
                BatchResult(
                    custom_id=cid,
                    result=LLMResult(
                        provider=self.name,
                        model=str(body.get("model") or ""),
                        text=text,
                        usage=usage,
                    ),
                )
            )
        return results

    def fetch(self, remote_id: str) -> list[BatchResult]:
        batch = self._client.batches.retrieve(remote_id)
        results: list[BatchResult] = []
        out_id = getattr(batch, "output_file_id", None)
        if out_id:
            results.extend(self._parse_jsonl(self._client.files.content(out_id).text))
        err_id = getattr(batch, "error_file_id", None)
        if err_id:
            results.extend(self._parse_jsonl(self._client.files.content(err_id).text))
        return results


_GEMINI_STATE_MAP: dict[str, BatchState] = {
    "JOB_STATE_PENDING": "submitted",
    "JOB_STATE_RUNNING": "in_progress",
    "JOB_STATE_SUCCEEDED": "completed",
    "JOB_STATE_FAILED": "failed",
    "JOB_STATE_EXPIRED": "failed",
    "JOB_STATE_CANCELLING": "cancelled",
    "JOB_STATE_CANCELLED": "cancelled",
}


class GeminiBatchAdapter:
    """Gemini Batch API adapter over an existing ``google.genai.Client``."""

    def __init__(self, client: Any, *, model: str, name: str = "gemini") -> None:
        self._client = client
        self._model = model
        self.name = name

    def submit(self, requests: Sequence[BatchRequest]) -> str:
        inlined: list[dict[str, Any]] = []
        for item in requests:
            req = item.request
            system = "\n\n".join(m.content for m in req.messages if m.role == "system")
            contents = [
                {
                    "role": "model" if m.role == "assistant" else "user",
                    "parts": [{"text": m.content}],
                }
                for m in req.messages
                if m.role != "system"
            ]
            entry: dict[str, Any] = {
                "contents": contents,
                "metadata": {"custom_id": item.custom_id},
            }
            if system:
                entry["system_instruction"] = {"parts": [{"text": system}]}
            gen_cfg: dict[str, Any] = {}
            if req.temperature is not None:
                gen_cfg["temperature"] = req.temperature
            if req.max_output_tokens is not None:
                gen_cfg["max_output_tokens"] = req.max_output_tokens
            if req.json_mode:
                gen_cfg["response_mime_type"] = "application/json"
            if gen_cfg:
                entry["generation_config"] = gen_cfg
            inlined.append(entry)
        job = self._client.batches.create(model=self._model, src=inlined)
        return str(job.name)

    def poll(self, remote_id: str) -> BatchStatus:
        job = self._client.batches.get(name=remote_id)
        raw = str(getattr(getattr(job, "state", None), "name", None) or getattr(job, "state", ""))
        state = _GEMINI_STATE_MAP.get(raw, "in_progress")
        error = redact(str(getattr(job, "error", "")))[:500] if state == "failed" else None
        return BatchStatus(remote_id=remote_id, state=state, error=error or None)

    def fetch(self, remote_id: str) -> list[BatchResult]:
        job = self._client.batches.get(name=remote_id)
        dest = getattr(job, "dest", None)
        responses = getattr(dest, "inlined_responses", None) or []
        results: list[BatchResult] = []
        for idx, item in enumerate(responses):
            meta = getattr(item, "metadata", None) or {}
            cid = str(meta.get("custom_id") or idx)
            err = getattr(item, "error", None)
            if err:
                results.append(
                    BatchResult(custom_id=cid, result=None, error=redact(str(err))[:500])
                )
                continue
            resp = getattr(item, "response", None)
            text = str(getattr(resp, "text", "") or "")
            u = getattr(resp, "usage_metadata", None)
            inp = int(getattr(u, "prompt_token_count", 0) or 0) if u else 0
            hit = int(getattr(u, "cached_content_token_count", 0) or 0) if u else 0
            out = int(getattr(u, "candidates_token_count", 0) or 0) if u else 0
            thoughts = int(getattr(u, "thoughts_token_count", 0) or 0) if u else 0
            usage = Usage(
                input_tokens=inp,
                cache_hit_tokens=hit,
                cache_miss_tokens=max(inp - hit, 0),
                output_tokens=out + thoughts,
                reasoning_tokens=thoughts,
            )
            results.append(
                BatchResult(
                    custom_id=cid,
                    result=LLMResult(provider=self.name, model=self._model, text=text, usage=usage),
                )
            )
        return results


class BatchRunner:
    """Persist, poll, and settle asynchronous Batch API jobs via SQLite ``batch_job``."""

    def __init__(
        self,
        provider: BatchProvider,
        *,
        extra_prices: ExtraPrices = None,
        vendor: str | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.provider = provider
        self.extra_prices = extra_prices
        self.vendor = vendor
        self._sleep = sleep

    def submit(
        self,
        conn: sqlite3.Connection,
        requests: Sequence[BatchRequest],
        *,
        volume_id: int | None,
        model: str,
        purpose: str,
    ) -> int:
        if not requests:
            raise ValueError("batch requests must not be empty")
        remote_id = self.provider.submit(requests)
        return repo.create_batch_job(
            conn,
            volume_id=volume_id,
            provider=self.provider.name,
            model=model,
            purpose=purpose,
            remote_id=remote_id,
            request_count=len(requests),
            status="submitted",
        )

    def wait_and_fetch(
        self,
        conn: sqlite3.Connection,
        job_id: int,
        *,
        poll_interval_s: float = 5.0,
        max_polls: int = 100,
    ) -> tuple[BatchStatus, list[BatchResult]]:
        job = repo.get_batch_job(conn, job_id)
        init_state: BatchState = (
            job.status  # type: ignore[assignment]
            if job.status in ("submitted", "in_progress", "completed", "failed", "cancelled")
            else "submitted"
        )
        # Never re-fetch or double-bill telemetry for an already settled job.
        if init_state in ("completed", "failed", "cancelled"):
            return (
                BatchStatus(
                    remote_id=job.remote_id,
                    state=init_state,
                    completed_count=job.completed_count,
                    error=job.error,
                ),
                [],
            )
        status = BatchStatus(
            remote_id=job.remote_id,
            state=init_state,
            completed_count=job.completed_count,
            error=job.error,
        )
        for attempt in range(max_polls):
            status = self.provider.poll(job.remote_id)
            repo.update_batch_job(
                conn,
                job_id,
                status=status.state,
                completed_count=status.completed_count,
                error=status.error,
            )
            if status.state in ("completed", "failed", "cancelled"):
                break
            if attempt + 1 < max_polls:
                self._sleep(poll_interval_s)
        if status.state != "completed":
            return status, []
        results = self.provider.fetch(job.remote_id)
        for item in results:
            if item.result is None:
                continue
            price = cost_usd(
                item.result.model or job.model,
                item.result.usage,
                extra=self.extra_prices,
                vendor=self.vendor,
                batch=True,
            )
            repo.record_llm_call(
                conn,
                volume_id=job.volume_id,
                purpose=job.purpose,
                provider=job.provider,
                model=item.result.model or job.model,
                input_tokens=item.result.usage.input_tokens,
                output_tokens=item.result.usage.output_tokens,
                cache_hit_tokens=item.result.usage.cache_hit_tokens,
                cache_miss_tokens=item.result.usage.cache_miss_tokens,
                reasoning_tokens=item.result.usage.reasoning_tokens,
                cost_usd=price,
                latency_ms=item.result.latency_ms,
                error=item.error,
            )
        return status, results
