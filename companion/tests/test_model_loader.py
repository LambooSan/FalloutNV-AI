import json

import httpx

from fnvai.model_loader import ModelLoader, server_root


class FakeLmStudio:
    """Just enough of LM Studio's REST API to watch what the loader asks for."""

    def __init__(self, models):
        self.models = {m["id"]: m for m in models}
        self.calls = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api/v0/models":
            return httpx.Response(200, json={"data": list(self.models.values())})
        body = json.loads(request.content)
        self.calls.append((path, body))
        if path == "/api/v1/models/unload":
            self.models[body["instance_id"]].update(state="not-loaded", loaded_context_length=None)
        elif path == "/api/v1/models/load":
            self.models[body["model"]].update(state="loaded", loaded_context_length=body["context_length"])
        return httpx.Response(200, json={})


def model(id_, state="not-loaded", context=None, type_="vlm"):
    return {"id": id_, "type": type_, "state": state, "loaded_context_length": context}


def loader(server, models=("gemma",), unload_others=True):
    return ModelLoader("http://127.0.0.1:11434/v1", list(models), 8192, unload_others,
                       transport=httpx.MockTransport(server.handle))


def test_server_root():
    assert server_root("http://127.0.0.1:11434/v1") == "http://127.0.0.1:11434"
    assert server_root("http://host:1234/v1/") == "http://host:1234"


async def test_loads_a_model_that_is_not_loaded():
    server = FakeLmStudio([model("gemma")])
    await loader(server).ensure()
    assert server.calls == [("/api/v1/models/load", {"model": "gemma", "context_length": 8192})]


async def test_reloads_a_model_loaded_with_the_servers_huge_default_context():
    server = FakeLmStudio([model("gemma", "loaded", 262144)])
    await loader(server).ensure()
    assert [path for path, _ in server.calls] == ["/api/v1/models/unload", "/api/v1/models/load"]


async def test_leaves_a_correctly_loaded_model_alone_and_checks_rarely():
    server = FakeLmStudio([model("gemma", "loaded", 8192)])
    managed = loader(server)
    await managed.ensure()
    server.models["gemma"].update(state="not-loaded")  # unloaded right after the check...
    await managed.ensure()  # ...but the next check is a minute away
    assert server.calls == []
    await managed.ensure(force=True)
    assert server.calls[-1][0] == "/api/v1/models/load"


async def test_unloads_other_chat_models_but_not_embeddings_or_the_vision_model():
    server = FakeLmStudio([model("gemma", "loaded", 8192), model("qwen", "loaded", 8192, "llm"),
                           model("vision", "loaded", 8192), model("nomic", "loaded", 2048, "embeddings")])
    await loader(server, models=("gemma", "vision")).ensure()
    assert server.calls == [("/api/v1/models/unload", {"instance_id": "qwen"})]


async def test_servers_without_lm_studio_api_are_left_alone():
    calls = []

    def handle(request):
        calls.append(request.url.path)
        return httpx.Response(404)

    managed = ModelLoader("http://ollama:11434/v1", ["gemma"], 8192, True, transport=httpx.MockTransport(handle))
    await managed.ensure()
    await managed.ensure(force=True)
    assert calls == ["/api/v0/models"]  # asked once, then never again
