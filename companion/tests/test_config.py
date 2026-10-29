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
