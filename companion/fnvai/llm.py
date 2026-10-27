"""Chat model clients.

Everything goes through the OpenAI-compatible chat API, which covers cloud
routers (OpenRouter, OpenAI) and local servers (Ollama, LM Studio, llama.cpp,
KoboldCpp) alike. Which one is used is purely a matter of base_url.
"""

from __future__ import annotations

from typing import Protocol

from openai import AsyncOpenAI

from .config import LLMConfig

Message = dict[str, str]


class ChatModel(Protocol):
    async def complete(self, messages: list[Message]) -> str: ...


class OpenAICompatibleModel:
    def __init__(self, config: LLMConfig):
        if not config.model:
            raise ValueError("llm.model is empty in config.yaml")
        self._config = config
        self._client = AsyncOpenAI(
            base_url=config.base_url,
            api_key=config.api_key or "missing-key",
            timeout=config.timeout_seconds,
        )

    async def complete(self, messages: list[Message]) -> str:
        extra = {}
        if self._config.reasoning_effort:
            # Passed raw: servers disagree on allowed values ("none" is LM Studio's off switch).
            extra["reasoning_effort"] = self._config.reasoning_effort
        response = await self._client.chat.completions.create(
            model=self._config.model,
            messages=messages,
            temperature=self._config.temperature,
            max_tokens=self._config.max_tokens,
            extra_body=extra or None,
        )
        choice = response.choices[0]
        text = (choice.message.content or "").strip()
        if not text:
            details = getattr(response.usage, "completion_tokens_details", None)
            if getattr(details, "reasoning_tokens", 0):
                raise RuntimeError(
                    f"the model spent its whole budget on hidden reasoning (finish_reason={choice.finish_reason}); "
                    "set llm.reasoning_effort: none in config.yaml")
            raise RuntimeError(f"the model returned an empty reply (finish_reason={choice.finish_reason})")
        return text


class MockModel:
    """Answers without a model, to test the game <-> companion plumbing."""

    async def complete(self, messages: list[Message]) -> str:
        heard = messages[-1]["content"] if messages else ""
        return f"mock: I heard you say: {heard}"


def create_model(config: LLMConfig) -> ChatModel:
    if config.provider == "mock":
        return MockModel()
    if config.provider == "openai_compatible":
        return OpenAICompatibleModel(config)
    raise ValueError(f"unknown llm.provider: {config.provider!r}")
