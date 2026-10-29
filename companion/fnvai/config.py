from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from .conversation import ConversationConfig


@dataclass
class ServerConfig:
    host: str = "127.0.0.1"
    port: int = 8765


@dataclass
class WebConfig:
    """The settings panel in the browser."""
    enabled: bool = True
    host: str = "127.0.0.1"
    port: int = 8766
    open_browser: bool = False  # open the panel when the companion starts


@dataclass
class LLMConfig:
    """One language model endpoint. Used per role, see MODEL_ROLES."""
    provider: str = "openai_compatible"  # or "mock"
    base_url: str = "https://openrouter.ai/api/v1"
    api_key_env: str = "OPENROUTER_API_KEY"
    model: str = ""
    temperature: float = 0.8
    max_tokens: int = 200
    timeout_seconds: float = 60
    # "none" turns off hidden reasoning on thinking models; empty = don't send the parameter.
    reasoning_effort: str = ""
    # LM Studio / Bionic: load the model (and the vision model) with this context, and reload it if the
    # server unloaded it or loaded it with its own default. Ignored by other servers.
    autoload: bool = True
    context_length: int = 8192
    unload_other_models: bool = True  # free GPU memory taken by other chat models on that server

    @property
    def api_key(self) -> str:
        # Local servers usually ignore the key, but the client library requires one.
        return os.environ.get(self.api_key_env, "") if self.api_key_env else "not-needed"


@dataclass
class VoiceConfig:
    enabled: bool = True
    input_device: str = ""  # "" = system default microphone; otherwise part of its name
    stt_model: str = "large-v3-turbo"
    stt_device: str = "cuda"  # or "cpu" (slower; use stt_model "small" there)
    stt_compute_type: str = "int8_float16"  # "int8" on cpu


@dataclass
class VisionConfig:
    """When and how NPCs look at the game. Which model does the looking is `models.vision`."""
    enabled: bool = True
    max_width: int = 1280         # frames are scaled down to this before sending
    timeout_seconds: float = 20
    wait_seconds: float = 4       # how long a reply may wait for the description before going without


@dataclass
class TtsConfig:
    enabled: bool = True
    # Which engine voices NPCs: xtts, xtts_server, silero, edge, openai_compatible, elevenlabs (see tts.py).
    # Each one's own settings go in the section of the same name below.
    engine: str = "xtts"
    # XTTS-v2 weights are under the Coqui Public Model License (non-commercial use only).
    # Nothing is downloaded until this is set to true. https://coqui.ai/cpml
    accept_coqui_license: bool = False
    device: str = "cuda"
    temperature: float = 0.7  # lower = steadier, higher = more expressive (and more glitches)
    output: str = "game"  # "game": played by the plugin at the NPC; "companion": this computer's speakers
    output_device: str = ""  # "" = system default sound output (output: companion)
    volume: float = 1.0
    xtts_server: dict = field(default_factory=dict)
    silero: dict = field(default_factory=dict)
    edge: dict = field(default_factory=dict)
    openai_compatible: dict = field(default_factory=dict)
    elevenlabs: dict = field(default_factory=dict)


# What each language model is used for. Every role inherits `models.default` and overrides what it
# sets, so one model can do everything (the default) or each job can get its own.
MODEL_ROLES = {
    "dialogue": "characters and their replies",
    "actions": "what NPCs physically do after speaking (a small, fast model is enough)",
    "lore": "world knowledge: bios for NPCs the lore files don't cover",
    "vision": "looking at the game (must accept images)",
}


@dataclass
class Config:
    server: ServerConfig = field(default_factory=ServerConfig)
    web: WebConfig = field(default_factory=WebConfig)
    llm: LLMConfig = field(default_factory=LLMConfig)  # models.default
    models: dict[str, LLMConfig] = field(default_factory=lambda: {role: LLMConfig() for role in MODEL_ROLES})
    voice: VoiceConfig = field(default_factory=VoiceConfig)
    tts: TtsConfig = field(default_factory=TtsConfig)
    conversation: ConversationConfig = field(default_factory=ConversationConfig)
    vision: VisionConfig = field(default_factory=VisionConfig)
    language: str = "auto"
    history_turns: int = 10
    actions_enabled: bool = True  # NPCs may follow, stop, attack, trade or give caps after speaking


_LEGACY_VISION_MODEL_KEYS = ("base_url", "model", "api_key_env", "reasoning_effort")


def _model_configs(raw: dict) -> tuple[LLMConfig, dict[str, LLMConfig]]:
    """`models:` per role on top of `models.default`. Older configs had `llm:` (now the default) and a
    vision model inside `vision:`; both still work."""
    models = raw.get("models") or {}
    default = {**(raw.get("llm") or {}), **(models.get("default") or {})}
    legacy_vision = {k: v for k, v in (raw.get("vision") or {}).items()
                     if k in _LEGACY_VISION_MODEL_KEYS and v not in ("", None)}
    roles = {}
    for role in MODEL_ROLES:
        overrides = {**(legacy_vision if role == "vision" else {}), **(models.get(role) or {})}
        roles[role] = LLMConfig(**{**default, **{k: v for k, v in overrides.items() if v not in ("", None)}})
    return LLMConfig(**default), roles


def load_config(path: Path | None) -> Config:
    if path is None or not path.exists():
        return Config()
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    default, models = _model_configs(raw)
    vision = {k: v for k, v in (raw.get("vision") or {}).items() if k not in _LEGACY_VISION_MODEL_KEYS}
    return Config(
        server=ServerConfig(**raw.get("server", {})),
        web=WebConfig(**(raw.get("web") or {})),
        llm=default,
        models=models,
        voice=VoiceConfig(**raw.get("voice", {})),
        tts=TtsConfig(**raw.get("tts", {})),
        conversation=ConversationConfig(**raw.get("conversation", {})),
        vision=VisionConfig(**vision),
        language=str(raw.get("language", "auto")),
        history_turns=int(raw.get("history_turns", 10)),
        actions_enabled=bool(raw.get("actions_enabled", True)),
    )
