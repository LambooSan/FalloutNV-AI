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
