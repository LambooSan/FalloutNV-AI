import pytest

from fnvai.config import MODEL_ROLES, load_config


def write(tmp_path, text):
    path = tmp_path / "config.yaml"
    path.write_text(text, encoding="utf-8")
    return load_config(path)


def test_every_role_inherits_the_default_model(tmp_path):
    config = write(tmp_path, """
models:
  default: {base_url: "http://127.0.0.1:11434/v1", model: gemma, reasoning_effort: none}
""")
    assert set(config.models) == set(MODEL_ROLES)
    assert all(m.model == "gemma" and m.reasoning_effort == "none" for m in config.models.values())


def test_roles_override_only_what_they_set(tmp_path):
    config = write(tmp_path, """
models:
  default: {base_url: "http://127.0.0.1:11434/v1", model: gemma-12b, temperature: 0.8}
  actions: {model: gemma-e4b, temperature: 0.1}
  vision: {base_url: "http://other:1234/v1", model: qwen-vl}
  lore: {}
""")
    assert config.models["dialogue"].model == "gemma-12b"
    actions = config.models["actions"]
    assert (actions.model, actions.temperature, actions.base_url) == ("gemma-e4b", 0.1, "http://127.0.0.1:11434/v1")
    assert (config.models["vision"].model, config.models["vision"].base_url) == ("qwen-vl", "http://other:1234/v1")
    assert config.models["lore"].model == "gemma-12b"


def test_older_configs_with_llm_and_vision_model_still_work(tmp_path):
    config = write(tmp_path, """
llm: {base_url: "http://127.0.0.1:11434/v1", model: gemma, max_tokens: 200}
vision: {enabled: true, model: "", base_url: "", max_width: 960}
""")
    assert config.models["dialogue"].model == "gemma" and config.llm.model == "gemma"
    assert config.models["vision"].model == "gemma"  # empty legacy fields mean "same as llm"
    assert config.vision.max_width == 960

    with_vision_model = write(tmp_path, """
llm: {model: gemma}
vision: {model: llava}
""")
    assert with_vision_model.models["vision"].model == "llava"
    assert with_vision_model.models["dialogue"].model == "gemma"


def test_roles_name_a_provider_instead_of_an_address(tmp_path):
    config = write(tmp_path, """
providers:
  lan: {name: Ollama LAN, base_url: "http://10.0.0.5:11434/v1", context_length: 16384}
  openrouter: {api_key_env: MY_OPENROUTER_KEY}
models:
  default: {provider: local, model: gemma}
  actions: {provider: lan, model: small}
  vision: {model: qwen-vl}
  lore: {provider: openrouter, model: big}
""")
    dialogue, actions, lore = config.models["dialogue"], config.models["actions"], config.models["lore"]
    assert (dialogue.base_url, dialogue.api_key_env, dialogue.autoload) == ("http://localhost:11434/v1", "", True)
    assert (actions.base_url, actions.context_length, actions.autoload) == ("http://10.0.0.5:11434/v1", 16384, False)
    assert config.models["vision"].provider == "local"  # same provider as the default, own model
    assert (lore.base_url, lore.api_key_env) == ("https://openrouter.ai/api/v1", "MY_OPENROUTER_KEY")
    assert config.providers["lan"].name == "Ollama LAN" and config.providers["openrouter"].builtin


def test_an_unknown_provider_is_refused(tmp_path):
    with pytest.raises(ValueError, match="unknown provider 'lan'"):
        write(tmp_path, "models: {default: {provider: lan, model: x}}\n")
    with pytest.raises(ValueError, match="needs a base_url"):
        write(tmp_path, "providers: {lan: {name: LAN}}\n")


def test_rotation_slots_can_be_off_or_backups_and_name_their_own_provider(tmp_path):
    config = write(tmp_path, """
models:
  default:
    provider: local
    model: a
    rotation:
      - {model: b, enabled: false}
      - {provider: openrouter, model: c, backup: true}
  actions: {model: small}
""")
    a, b, c = config.models["dialogue"].entries()
    assert (a.enabled, a.backup, b.enabled, c.backup, c.base_url) == (True, False, False, True,
                                                                       "https://openrouter.ai/api/v1")
    assert [e.model for e in config.models["actions"].entries()] == ["small"]
