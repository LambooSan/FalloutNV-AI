import logging

import httpx
from openai import APIConnectionError, APIStatusError, APITimeoutError

from fnvai.llm import ModelError, describe_failure, log_failure

REQUEST = httpx.Request("POST", "http://localhost:1234/v1/chat/completions")


def test_connection_error_is_one_line():
    try:
        try:
            raise httpx.ConnectError("All connection attempts failed")
        except httpx.ConnectError as cause:
            raise APIConnectionError(request=REQUEST) from cause
    except APIConnectionError as error:
        assert describe_failure(error) == "cannot reach http://localhost:1234 (All connection attempts failed)"


def test_timeout_and_status():
    assert describe_failure(APITimeoutError(request=REQUEST)) == "no answer from http://localhost:1234 in time"
    response = httpx.Response(503, request=REQUEST)
    assert describe_failure(APIStatusError("overloaded", response=response, body=None)) == \
        "http://localhost:1234 answered 503: overloaded"


def test_known_failures_have_no_traceback(caplog):
    log = logging.getLogger("test")
    log_failure(log, "dialogue failed", ModelError("the model returned an empty reply"))
    assert caplog.records[-1].exc_info is None
    assert caplog.records[-1].getMessage() == "dialogue failed: the model returned an empty reply"
    try:
        raise KeyError("npc")
    except KeyError as error:
        log_failure(log, "dialogue failed", error)
    assert caplog.records[-1].exc_info is not None


def _response(content, finish_reason, reasoning=None):
    from types import SimpleNamespace
    message = SimpleNamespace(content=content, reasoning=reasoning)
    return SimpleNamespace(choices=[SimpleNamespace(message=message, finish_reason=finish_reason)],
                           usage=SimpleNamespace(completion_tokens=200))


def test_a_thinking_model_that_wrote_nothing_says_how_to_fix_it():
    """From the game: qwen3-vl:8b on Ollama spent all 200 tokens thinking and "saw" an empty string, every time."""
    import pytest

    from fnvai.llm import reply_text

    with pytest.raises(ModelError, match="models.vision.reasoning_effort: none"):
        reply_text(_response("", "length"), "models.vision.reasoning_effort")
    with pytest.raises(ModelError, match="empty reply"):
        reply_text(_response(None, "stop"), "llm.reasoning_effort")
    assert reply_text(_response("  a road at night  ", "stop"), "x") == "a road at night"
    # It "saw" "A": the budget ran out one letter into the answer, after the thinking.
    with pytest.raises(ModelError, match="hidden reasoning"):
        reply_text(_response("A", "length", reasoning="The user wants me to describe..."), "x")
    # A reply cut short without any thinking is still a reply.
    assert reply_text(_response("Долгая дорога", "length"), "x") == "Долгая дорога"
