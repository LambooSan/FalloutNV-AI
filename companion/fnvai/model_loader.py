"""Keeps the chat model loaded the way we need it on an LM Studio-style server (LM Studio, Bionic).

Those servers load a model on first use with its default context (262k tokens
for Gemma 4), which fills the GPU and slows generation several times over, and
unload it again after an idle timeout. We check before replies (at most once a
minute) and (re)load each model we use with our context length. Servers without
LM Studio's REST API (OpenRouter, Ollama, ...) are left alone.
"""

from __future__ import annotations

import asyncio
import logging
import time

import httpx

log = logging.getLogger(__name__)

CHECK_EVERY_SECONDS = 60
_CHAT_TYPES = {"llm", "vlm"}


def server_root(base_url: str) -> str:
    """"http://127.0.0.1:11434/v1" -> "http://127.0.0.1:11434"."""
    root = base_url.rstrip("/")
    return root[: -len("/v1")] if root.endswith("/v1") else root


class ModelLoader:
    def __init__(self, base_url: str, models: list[str], context_length: int, unload_others: bool,
                 transport: httpx.AsyncBaseTransport | None = None):
        self._root = server_root(base_url)
        self._models = [m for m in dict.fromkeys(models) if m]
        self._context_length = context_length
        self._unload_others = unload_others
        self._client = httpx.AsyncClient(base_url=self._root, timeout=180, transport=transport)
        self._supported: bool | None = None  # unknown until the first check
        self._checked_at = 0.0
        self._lock = asyncio.Lock()

    async def ensure(self, force: bool = False) -> None:
        """Loads our models with our context if they aren't; cheap when they already are."""
        if self._supported is False or not self._models:
            return
        async with self._lock:
            if not force and time.monotonic() - self._checked_at < CHECK_EVERY_SECONDS:
                return
            try:
                await self._ensure()
            except httpx.HTTPError as error:
                log.warning("could not check models on %s: %s", self._root, error)
            self._checked_at = time.monotonic()

    async def _ensure(self) -> None:
        response = await self._client.get("/api/v0/models")
        if response.status_code == 404:
            self._supported = False
            log.info("%s has no LM Studio model API; models are not managed", self._root)
            return
        response.raise_for_status()
        self._supported = True
        listed = {m["id"]: m for m in response.json().get("data", [])}

        if self._unload_others:
            for model_id, model in listed.items():
                if (model.get("state") == "loaded" and model.get("type") in _CHAT_TYPES
                        and model_id not in self._models):
                    log.info("unloading %s to free GPU memory", model_id)
                    await self._post("/api/v1/models/unload", {"instance_id": model_id})

        for model_id in self._models:
            model = listed.get(model_id)
            if model is None:
                log.warning("model %s is not on %s; download it there first", model_id, self._root)
                continue
            loaded = model.get("state") == "loaded"
            context = model.get("loaded_context_length")
            if loaded and context == self._context_length:
                continue
            if loaded:
                log.info("%s is loaded with a %s-token context; reloading with %d",
                         model_id, context, self._context_length)
                await self._post("/api/v1/models/unload", {"instance_id": model_id})
            started = time.perf_counter()
            await self._post("/api/v1/models/load", {"model": model_id, "context_length": self._context_length})
            log.info("loaded %s with a %d-token context in %.1fs",
                     model_id, self._context_length, time.perf_counter() - started)

    async def _post(self, path: str, body: dict) -> None:
        response = await self._client.post(path, json=body)
        response.raise_for_status()
