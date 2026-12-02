from __future__ import annotations

import logging
from dataclasses import dataclass, field, replace
from pathlib import Path

import yaml

from . import keys, presets, providers
from .conversation import ConversationConfig
from .initiative import InitiativeConfig
from .lines import GameLinesConfig
from .memory import MemoryConfig
from .rumors import RumorsConfig


@dataclass
class ServerConfig:
    # 127.0.0.1: only a game on this computer. 0.0.0.0 (or this computer's address): friends' games too,
    # through `fnvai relay`; they must then give `token`.
    host: str = "127.0.0.1"
    port: int = 8765
    # What a connection from another computer must open with. Required when `host` is not 127.0.0.1;
    # give it to the players you invite (python -m fnvai token makes one).
    token: str = ""
    # The game's Data folder on this computer, for voices and names when no game here tells it (a server
    # with only friends' games connected, e.g. on a VPS: copy the game's .esm and voice .bsa files there).
    data_dir: str = ""


@dataclass
class WebConfig:
    """The settings panel in the browser."""
    enabled: bool = True
    host: str = "127.0.0.1"
    port: int = 8766
    open_browser: bool = False  # open the panel when the companion starts
    language: str = "auto"      # the panel's own language: en, ru, or auto (the game's, else the browser's)


@dataclass
class LLMConfig:
    """One language model endpoint. Used per role, see MODEL_ROLES."""
    # A provider's id (see providers.py): its address, key and server settings are copied in below.
    # "openai_compatible": base_url and api_key_env are written here; "mock": no model at all.
    provider: str = providers.INLINE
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
    # More models taking turns with this one, request by request; a failing one hands over to the next.
    # Each entry sets only what differs from this model, e.g. [{model: other/model}].
    rotation: list[dict] = field(default_factory=list)
    # A rotation slot that is off is kept but never asked; a backup one only when the others failed.
    enabled: bool = True
    backup: bool = False

    @property
    def api_key(self) -> str:
        # Local servers usually ignore the key, but the client library requires one.
        return keys.get(self.api_key_env) if self.api_key_env else "not-needed"

    def entries(self) -> list[LLMConfig]:
        """This model and its rotation, each one complete."""
        return [replace(self, rotation=[])] + [
            replace(self, **{**_SLOT, **_own_address(_set(entry))}, rotation=[]) for entry in self.rotation]


_SLOT = {"enabled": True, "backup": False}  # a slot's own: never inherited from the model it rotates with


@dataclass
class VoiceConfig:
    enabled: bool = True
    input_device: str = ""  # "" = system default microphone; otherwise part of its name
    stt_model: str = "large-v3-turbo"
    stt_device: str = "cuda"  # or "cpu" (slower; use stt_model "small" there)
    stt_compute_type: str = "int8_float16"  # "int8" on cpu
    # How much louder (or quieter) than the player's usual level a line must be for NPCs to hear it as
    # shouted (or said under the breath). Measured against the player's own recent lines, so the
    # microphone's gain doesn't matter. 0 = NPCs never hear how loud anything is.
    loud_db: float = 8.0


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
    # Which engine voices NPCs: xtts, xtts_server, qwen, qwen_server, silero, edge, openai_compatible,
    # elevenlabs (see tts.py).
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
    # Russian stress marks before synthesis (водЫ, not вОды): "auto" (as the engine reads them: Qwen3-TTS
    # gets an acute accent, the others none), "acute", "plus", "upper" or "none". From RUAccent when it is
    # installed, and lore/stress.txt.
    stress: str = "auto"
    # Mark every word with RUAccent too (pip install ruaccent). Off: Qwen3-TTS read a mark on nearly every
    # word as noise (stray "ю"/"юй" sounds); the dialogue model's marks on homographs and lore/stress.txt
    # alone did much better.
    stress_model: bool = False
    xtts_server: dict = field(default_factory=dict)
    qwen: dict = field(default_factory=dict)
    qwen_server: dict = field(default_factory=dict)
    silero: dict = field(default_factory=dict)
    edge: dict = field(default_factory=dict)
    openai_compatible: dict = field(default_factory=dict)
    elevenlabs: dict = field(default_factory=dict)


# What each language model is used for. Every role inherits `models.default` and overrides what it
# sets, so one model can do everything (the default) or each job can get its own.
MODEL_ROLES = {
    "dialogue": "characters and their replies",
    "actions": "what NPCs physically do after speaking (a small, fast model is enough)",
    "lore": "world knowledge: writes and rewrites NPC bios on the panel's Characters page",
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
    initiative: InitiativeConfig = field(default_factory=InitiativeConfig)
    vision: VisionConfig = field(default_factory=VisionConfig)
    rumors: RumorsConfig = field(default_factory=RumorsConfig)
    memory: MemoryConfig = field(default_factory=MemoryConfig)
    game_lines: GameLinesConfig = field(default_factory=GameLinesConfig)
    language: str = "auto"
    history_turns: int = 10
    actions_enabled: bool = True  # NPCs may follow, stop, attack, trade or give caps after speaking
    model_preset: str = ""  # a preset's id: its models replace `models:` (see presets.py)
    providers: dict[str, providers.Provider] = field(default_factory=lambda: providers.catalog(None))


_LEGACY_VISION_MODEL_KEYS = ("base_url", "model", "api_key_env", "reasoning_effort")
log = logging.getLogger(__name__)


def _set(overrides: dict) -> dict:
    """What a role or rotation entry sets; an empty value means "inherit"."""
    return {k: v for k, v in overrides.items() if v not in ("", None) or k == "api_key_env"}


def _own_address(overrides: dict) -> dict:
    """A role or rotation entry with an address of its own doesn't inherit the key variable: the key for
    one server must not go to another. It gets the known service's key, or none."""
    if overrides.get("base_url") and "api_key_env" not in overrides:
        return {**overrides, "api_key_env": keys.service_key(overrides["base_url"])}
    if "api_key_env" in overrides and not overrides.get("base_url") and not overrides["api_key_env"]:
        return {k: v for k, v in overrides.items() if k != "api_key_env"}  # empty and same address: inherit
    return overrides


def served(entry: dict, catalog: dict[str, providers.Provider]) -> dict:
    """A model's settings with its provider's address, key and server settings filled in."""
    provider_id = entry.get("provider")
    if provider_id in (None, "", providers.INLINE, providers.MOCK):
        return entry
    provider = catalog.get(provider_id)
    if provider is None:
        raise ValueError(f"unknown provider {provider_id!r}: add it under providers: in config.yaml")
    entry = {**entry, **{k: getattr(provider, k) for k in providers.SERVED}}
    if isinstance(entry.get("rotation"), list):
        entry["rotation"] = [served(e, catalog) if isinstance(e, dict) else e for e in entry["rotation"]]
    return entry


def _model_configs(raw: dict) -> tuple[LLMConfig, dict[str, LLMConfig]]:
    """`models:` per role on top of `models.default`, providers filled in from `providers:`. Older configs
    had `llm:` (now the default) and a vision model inside `vision:`; both still work."""
    catalog = providers.catalog(raw.get("providers"))
    models = raw.get("models") or {}
    default = served({**(raw.get("llm") or {}), **(models.get("default") or {})}, catalog)
    legacy_vision = {k: v for k, v in (raw.get("vision") or {}).items()
                     if k in _LEGACY_VISION_MODEL_KEYS and v not in ("", None)}
    roles = {}
    for role in MODEL_ROLES:
        overrides = {**(legacy_vision if role == "vision" else {}), **(models.get(role) or {})}
        overrides = _own_address(_set(served(overrides, catalog)))
        if "model" in overrides or "base_url" in overrides:
            # A role with its own model doesn't rotate through the default's, nor take its slot flags.
            overrides = {"rotation": [], **_SLOT, **overrides}
        roles[role] = LLMConfig(**{**default, **overrides})
    return LLMConfig(**default), roles


def _preset_models(raw: dict) -> dict:
    """The models section: the one of the preset config.yaml points at, else its own."""
    preset_id = raw.get("model_preset")
    if preset_id:
        preset = presets.load(preset_id)
        if preset is not None:
            # Servers the preset brings along, unless config.yaml has its own of that name.
            own = {**(preset.get("providers") or {}), **(raw.get("providers") or {})}
            return {**raw, "models": preset["models"], "llm": {}, "providers": own}
        log.warning("model preset %r not found; using models: from config.yaml", preset_id)
    return raw


def load_config(path: Path | None) -> Config:
    if path is None or not path.exists():
        return Config()
    raw = _preset_models(yaml.safe_load(path.read_text(encoding="utf-8")) or {})
    default, models = _model_configs(raw)
    for model in models.values():
        model.entries()  # unknown keys in a rotation raise here
    vision = {k: v for k, v in (raw.get("vision") or {}).items() if k not in _LEGACY_VISION_MODEL_KEYS}
    return Config(
        server=ServerConfig(**raw.get("server", {})),
        web=WebConfig(**(raw.get("web") or {})),
        llm=default,
        models=models,
        voice=VoiceConfig(**raw.get("voice", {})),
        tts=TtsConfig(**raw.get("tts", {})),
        conversation=ConversationConfig(**raw.get("conversation", {})),
        initiative=InitiativeConfig(**(raw.get("initiative") or {})),
        vision=VisionConfig(**vision),
        rumors=RumorsConfig(**(raw.get("rumors") or {})),
        memory=MemoryConfig(**(raw.get("memory") or {})),
        game_lines=GameLinesConfig(**(raw.get("game_lines") or {})),
        language=str(raw.get("language", "auto")),
        history_turns=int(raw.get("history_turns", 10)),
        actions_enabled=bool(raw.get("actions_enabled", True)),
        model_preset=str(raw.get("model_preset") or ""),
        providers=providers.catalog(raw.get("providers")),
    )
