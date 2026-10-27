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
class LLMConfig:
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
    """A separate model for looking at the game. Empty / null fields reuse the `llm:` settings,
    so one vision-capable model (e.g. Gemma 4) can do both jobs while testing."""
    enabled: bool = True
    base_url: str = ""
    model: str = ""
    api_key_env: str | None = None
    reasoning_effort: str | None = None
    max_width: int = 1280         # frames are scaled down to this before sending
    timeout_seconds: float = 20
    wait_seconds: float = 4       # how long a reply may wait for the description before going without


@dataclass
class TtsConfig:
    enabled: bool = True
    # XTTS-v2 weights are under the Coqui Public Model License (non-commercial use only).
    # Nothing is downloaded until this is set to true. https://coqui.ai/cpml
    accept_coqui_license: bool = False
    device: str = "cuda"
    temperature: float = 0.7  # lower = steadier, higher = more expressive (and more glitches)
    output: str = "game"  # "game": played by the plugin at the NPC; "companion": this computer's speakers
    output_device: str = ""  # "" = system default sound output (output: companion)
    volume: float = 1.0


@dataclass
class Config:
    server: ServerConfig = field(default_factory=ServerConfig)
    llm: LLMConfig = field(default_factory=LLMConfig)
    voice: VoiceConfig = field(default_factory=VoiceConfig)
    tts: TtsConfig = field(default_factory=TtsConfig)
    conversation: ConversationConfig = field(default_factory=ConversationConfig)
    vision: VisionConfig = field(default_factory=VisionConfig)
    language: str = "auto"
    history_turns: int = 10
    actions_enabled: bool = True  # NPCs may follow, stop, attack, trade or give caps after speaking


def load_config(path: Path | None) -> Config:
    if path is None or not path.exists():
        return Config()
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return Config(
        server=ServerConfig(**raw.get("server", {})),
        llm=LLMConfig(**raw.get("llm", {})),
        voice=VoiceConfig(**raw.get("voice", {})),
        tts=TtsConfig(**raw.get("tts", {})),
        conversation=ConversationConfig(**raw.get("conversation", {})),
        vision=VisionConfig(**raw.get("vision", {})),
        language=str(raw.get("language", "auto")),
        history_turns=int(raw.get("history_turns", 10)),
        actions_enabled=bool(raw.get("actions_enabled", True)),
    )
