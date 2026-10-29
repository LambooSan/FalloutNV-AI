import json
import urllib.request

import pytest
import yaml

from fnvai import web
from fnvai.config import Config, load_config


def test_old_config_comes_out_in_the_models_layout_and_saves_back(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text("llm: {base_url: 'http://127.0.0.1:11434/v1', model: gemma}\n"
                    "vision: {enabled: true, model: llava, max_width: 960}\n", encoding="utf-8")
    data = web.editable_config(path)
    assert data["models"]["default"]["model"] == "gemma"
    assert data["models"]["vision"] == {"model": "llava"}
    assert "model" not in data["vision"] and data["vision"]["max_width"] == 960

    data["models"]["actions"] = {"model": "gemma-e4b", "base_url": ""}
    web.save_config(path, data)
    config = load_config(path)
    assert config.models["actions"].model == "gemma-e4b"
    assert config.models["actions"].base_url == "http://127.0.0.1:11434/v1"  # empty = inherit
    assert config.models["vision"].model == "llava"
    assert (tmp_path / "config.yaml.bak").exists()


def test_a_config_the_companion_would_reject_is_not_written(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text("language: ru\n", encoding="utf-8")
    data = web.editable_config(path)
    data["voice"]["no_such_option"] = 1
    with pytest.raises(TypeError):
        web.save_config(path, data)
    assert path.read_text(encoding="utf-8") == "language: ru\n"
    assert not list(tmp_path.glob("*.new"))


def test_only_lore_yaml_files_can_be_touched(tmp_path, monkeypatch):
    monkeypatch.setattr(web, "LORE_DIR", tmp_path)
    (tmp_path / "npcs").mkdir()
    web.save_lore("npcs/a.yaml", "A: {bio: hi}\n")
    assert (tmp_path / "npcs" / "a.yaml").exists()
    for bad in ("../config.yaml", "npcs/../../x.yaml", "npcs/a.py", "C:/Windows/x.yaml"):
        with pytest.raises(ValueError):
            web.lore_path(bad)
    with pytest.raises(yaml.YAMLError):
        web.save_lore("npcs/a.yaml", "A: [unclosed\n")
    assert (tmp_path / "npcs" / "a.yaml").read_text(encoding="utf-8") == "A: {bio: hi}\n"


@pytest.fixture
def panel(tmp_path):
    status = web.Status(Config(), tmp_path / "config.yaml", ["dialogue"])
    server = web.start(status, "127.0.0.1", 0)
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()


def call(url, body=None, headers=None):
    request = urllib.request.Request(url, data=None if body is None else json.dumps(body).encode(),
                                     headers=headers or {})
    try:
        with urllib.request.urlopen(request) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as error:
        return error.code, error.read()


def test_panel_serves_the_page_and_status(panel):
    code, page = call(panel + "/")
    assert code == 200 and b"FNVAI" in page
    code, body = call(panel + "/api/status")
    assert code == 200 and json.loads(body)["game"]["connected"] is False


def test_writes_need_the_panel_header_and_a_local_host(panel):
    assert call(panel + "/api/lore/reload", {})[0] == 403
    assert call(panel + "/api/lore/reload", {}, {"X-FNVAI": "1", "Host": "evil.example"})[0] == 403
    code, body = call(panel + "/api/lore/reload", {}, {"X-FNVAI": "1"})
    assert code == 400 and "запускается" in json.loads(body)["error"]  # no game server in this test
