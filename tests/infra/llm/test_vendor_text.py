"""A vendor's own words reach the user without a key, an account id or the request."""

import json
import time

import pytest

from yomiflow.infra.llm.errors import AccountError, call_of, http_error
from yomiflow.infra.llm.mock import MockProvider
from yomiflow.infra.llm.runtime import LLMRunner
from yomiflow.infra.llm.types import LLMRequest, Message
from yomiflow.infra.llm.vendor_text import MAX_CHARS, vendor_message
from yomiflow.shared.errors import code_of


@pytest.mark.parametrize(
    ("body", "said"),
    [
        ({"message": "Key limit exceeded"}, "Key limit exceeded"),
        ({"error": {"message": "No such model"}}, "No such model"),
        ({"error": "model not found"}, "model not found"),
        ('{"error": {"message": "No\\n such   model"}}', "No such model"),
        (b'[{"error": {"message": "Region not supported"}}]', "Region not supported"),
        (
            {"message": "Provider returned error", "metadata": {"raw": '{"error": "Too long"}'}},
            "Provider returned error: Too long",
        ),
        # Moderation answers carry the text that was sent: only the message is read.
        (
            {"message": "Flagged", "metadata": {"flagged_input": "a line of the book"}},
            "Flagged",
        ),
        ("<html><body>502 Bad Gateway</body></html>", ""),
        ('{"error": {"message": "cut o', ""),
        ({"error": {"code": 403}}, ""),
        (None, ""),
    ],
)
def test_only_the_vendors_sentence_is_kept(body: object, said: str) -> None:
    assert vendor_message(body) == said


@pytest.mark.parametrize(
    "secret",
    [
        "sk-****abcd",
        "sk-ant-api03-AbCdEf",
        "****abcd",
        "AIzaSyD-abc123",
        "org-9aB8c7D6",
        "Bearer abc.def",
        "someone@example.com",
        "a1b2c3d4e5f6a7b8c9d0e1f2a3b4",
    ],
)
def test_anything_key_like_is_masked(secret: str) -> None:
    assert vendor_message(f"Incorrect API key provided: {secret}, sorry") in {
        "Incorrect API key provided: ***, sorry",
        "Incorrect API key provided: *** sorry",
    }


def test_ordinary_names_are_not_masked() -> None:
    text = "key_limit_exceeded for model claude-sonnet-4-5-20250929 (user not found)"
    assert vendor_message(text) == text


def test_a_long_message_is_cut() -> None:
    assert len(vendor_message("x y " * 500)) <= MAX_CHARS + 1


def test_a_long_unbroken_body_does_not_stall_the_app() -> None:
    started = time.monotonic()
    assert len(vendor_message({"message": "a" * 64_000})) <= MAX_CHARS + 1
    assert time.monotonic() - started < 2  # 49 s before the text was cut first


def test_an_http_error_quotes_the_vendor_and_is_coded() -> None:
    err = http_error("openrouter", 403, "Key limit exceeded")
    assert isinstance(err, AccountError)
    assert "HTTP 403" in str(err) and "Key limit exceeded" in str(err)
    code, params = code_of(err) or ("", {})
    assert code == "llm_http_403"
    assert params == {"name": "openrouter", "status": 403, "said": "Key limit exceeded"}
    assert (code_of(http_error("x", 451)) or ("", {}))[0] == "llm_http"
    # Nothing a wrong key's answer says is worth the risk of quoting the key.
    assert "abcd" not in str(http_error("x", 401, "bad key abcd"))


def test_a_failed_call_says_which_call_it_was() -> None:
    def refuse(_request: LLMRequest) -> str:
        raise http_error("mock", 402)

    request = LLMRequest(model="m-1", messages=(Message(role="user", content="x"),))
    with pytest.raises(AccountError) as err:
        LLMRunner(MockProvider(responder=refuse)).complete(request, purpose="translate.scene")
    call = call_of(err.value)
    assert call is not None
    assert (call.provider, call.model, call.purpose) == ("mock", "m-1", "translate.scene")
    try:
        raise RuntimeError("wrapped") from err.value
    except RuntimeError as wrapped:
        assert call_of(wrapped) == call
    assert call_of(ValueError("no call")) is None
    assert json.dumps(call.model)
