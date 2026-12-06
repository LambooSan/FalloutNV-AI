"""Chat model clients.

Everything goes through the OpenAI-compatible chat API, which covers cloud
routers (OpenRouter, OpenAI) and local servers (Ollama, LM Studio, llama.cpp,
KoboldCpp) alike. Which one is used is purely a matter of base_url (see providers.py).
"""

from __future__ import annotations

import logging
import time
from typing import Awaitable, Callable, Protocol, TypeVar

from openai import APIConnectionError, APIError, APIStatusError, APITimeoutError, AsyncOpenAI, BadRequestError

from .config import LLMConfig
from .providers import MOCK

Message = dict[str, str]
T = TypeVar("T")

log = logging.getLogger(__name__)


class ModelError(RuntimeError):
    """The model answered, but with nothing usable."""


def _where(error: APIError) -> str:
    try:
        url = error.request.url
        return f"{url.scheme}://{url.host}" + (f":{url.port}" if url.port else "")
    except AttributeError:
        return "the model server"


def describe_failure(error: BaseException) -> str | None:
    """One line for a model call that failed in a known way (server down, timeout, HTTP error, empty
    reply), or None for anything unexpected: that one deserves its traceback."""
    if isinstance(error, ModelError):
        return str(error)
    if isinstance(error, APITimeoutError):
        return f"no answer from {_where(error)} in time"
    if isinstance(error, APIConnectionError):
        cause = str(error.__cause__ or "")
        return f"cannot reach {_where(error)}" + (f" ({cause})" if cause else "")
    if isinstance(error, APIStatusError):
        return f"{_where(error)} answered {error.status_code}: {error.message}"
    return None


def log_failure(logger: logging.Logger, what: str, error: BaseException) -> None:
    reason = describe_failure(error)
    if reason is None:
        logger.error("%s", what, exc_info=error)
    else:
        logger.error("%s: %s", what, reason)


def log_timing(job: str, started: float, response) -> None:
    """One line per model call: where a slow reply spends its time."""
    usage = getattr(response, "usage", None)
    seconds = time.perf_counter() - started
    if usage is None:
        log.info("%s: %.1fs", job, seconds)
        return
    log.info("%s: %.1fs, %s prompt + %s reply tokens (%.0f tok/s overall)", job, seconds, usage.prompt_tokens,
             usage.completion_tokens, (usage.completion_tokens or 0) / max(seconds, 0.01))


class ChatModel(Protocol):
    async def complete(self, messages: list[Message]) -> str: ...


class Endpoint:
    """One model of a role: its settings, a client, and the request parameters its server turned down.

    Newer OpenAI models want max_completion_tokens and only their default temperature; some servers
    reject reasoning_effort. Each is found out from the first refusal and remembered."""

    def __init__(self, config: LLMConfig, timeout: float | None = None):
        self.config = config
        self.tag = ""  # " [model]" in log lines when the role rotates through several
        self._client = AsyncOpenAI(base_url=config.base_url, api_key=config.api_key or "missing-key",
                                   timeout=timeout or config.timeout_seconds)
        self._dropped: set[str] = set()
        self._max_tokens = "max_tokens"

    async def create(self, messages: list, temperature: float | None, max_tokens: int, extra: dict | None = None):
        while True:
            args = {"model": self.config.model, "messages": messages, self._max_tokens: max_tokens}
            if temperature is not None and "temperature" not in self._dropped:
                args["temperature"] = temperature
            body = dict(extra or {})
            if self.config.reasoning_effort and "reasoning_effort" not in self._dropped:
                # Passed raw: servers disagree on allowed values ("none" is LM Studio's off switch).
                body["reasoning_effort"] = self.config.reasoning_effort
            try:
                return await self._client.chat.completions.create(**args, extra_body=body or None)
            except BadRequestError as error:
                if not self._adapt(str(error)):
                    raise

    def _adapt(self, error: str) -> bool:
        text = error.lower()
        if self._max_tokens == "max_tokens" and "max_completion_tokens" in text:
            self._max_tokens = "max_completion_tokens"
        else:
            refused = next((p for p in ("temperature", "reasoning_effort") if p in text and p not in self._dropped), None)
            if refused is None:
                return False
            self._dropped.add(refused)
        log.info("%s turned down a request parameter, adjusted: %s", self.config.model, error)
        return True


def active_entries(config: LLMConfig) -> list[LLMConfig]:
    """The models of a role that may be asked: slots that are off are left out."""
    entries = [entry for entry in config.entries() if entry.enabled]
    if not entries:
        raise ValueError(f"every model in the rotation of {config.model or 'a role'} is turned off")
    return entries


class Rotation:
    """A role's model and its rotation taking turns, request by request. A request the model fails
    goes to the next one, then to the backups; only when every model failed does the error come out.
    Backups never lead a request, unless there is nothing else."""

    def __init__(self, config: LLMConfig, timeout: float | None = None):
        entries = active_entries(config)
        self.endpoints = [Endpoint(entry, timeout) for entry in entries]
        if len(self.endpoints) > 1:
            for endpoint in self.endpoints:
                endpoint.tag = f" [{endpoint.config.model}]"
        self._leads = [e for e in self.endpoints if not e.config.backup] or self.endpoints
        self._backups = [e for e in self.endpoints if e not in self._leads]
        self._next = 0

    def order(self) -> list[Endpoint]:
        """Who answers the next request, and who takes over if they fail."""
        start, self._next = self._next, (self._next + 1) % len(self._leads)
        return self._leads[start:] + self._leads[:start] + self._backups

    async def run(self, job: str, call: Callable[[Endpoint], Awaitable[T]]) -> T:
        order = self.order()
        for step, endpoint in enumerate(order):
            try:
                return await call(endpoint)
            except Exception as error:
                if step == len(order) - 1:
                    raise
                log.warning("%s: %s failed (%s), handing over to %s", job, endpoint.config.model,
                            describe_failure(error) or repr(error), order[step + 1].config.model)
        raise AssertionError("unreachable")


class OpenAICompatibleModel:
    def __init__(self, config: LLMConfig):
        if not all(entry.model for entry in active_entries(config)):
            raise ValueError("llm.model is empty in config.yaml")
        self._rotation = Rotation(config)

    async def complete(self, messages: list[Message]) -> str:
        return await self._rotation.run("reply", lambda endpoint: self._complete(endpoint, messages))

    @staticmethod
    async def _complete(endpoint: Endpoint, messages: list[Message]) -> str:
        started = time.perf_counter()
        response = await endpoint.create(messages, endpoint.config.temperature, endpoint.config.max_tokens)
        log_timing("reply" + endpoint.tag, started, response)
        return reply_text(response, "llm.reasoning_effort")


def reply_text(response, setting: str) -> str:
    """The reply's words. Nothing at all is an error that says why: a thinking model (Ollama's qwen3-vl
    among them) can spend the whole token budget on reasoning it doesn't show. Ollama doesn't count those
    tokens, so running out of budget with nothing written counts as that too. `setting`: the config key
    that turns the reasoning off for this caller."""
    choice = response.choices[0]
    text = (choice.message.content or "").strip()
    # Ollama and LM Studio hand the hidden reasoning back beside the reply: cut off while thinking, a model
    # leaves a stub ("A") that would pass for a reply.
    thought = getattr(choice.message, "reasoning", None) or getattr(choice.message, "reasoning_content", None)
    if not text or (thought and choice.finish_reason == "length"):
        details = getattr(response.usage, "completion_tokens_details", None)
        if getattr(details, "reasoning_tokens", 0) or choice.finish_reason == "length":
            raise ModelError(
                f"the model spent its whole budget on hidden reasoning (finish_reason={choice.finish_reason}); "
                f"set {setting}: none in config.yaml, or pick a model that doesn't think")
        raise ModelError(f"the model returned an empty reply (finish_reason={choice.finish_reason})")
    return text


class MockModel:
    """Answers without a model, to test the game <-> companion plumbing."""

    async def complete(self, messages: list[Message]) -> str:
        heard = messages[-1]["content"] if messages else ""
        return f"mock: I heard you say: {heard}"


def create_model(config: LLMConfig) -> ChatModel:
    if config.provider == MOCK:
        return MockModel()
    return OpenAICompatibleModel(config)  # every provider speaks the OpenAI chat API
