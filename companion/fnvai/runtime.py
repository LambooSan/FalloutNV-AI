"""Everything the companion runs on, built from config.yaml, and rebuilt in parts when it is saved.

Saving in the settings panel applies at once what can be swapped cheaply (models, conversation,
memory, rumours, language); a voice engine or speech recognizer whose settings changed loads anew in
the background; ports need a restart. The game session reads its parts from here, so a swap reaches
a game that is already connected.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, fields, replace
from pathlib import Path

from .actions import ActionPicker, Actions
from .config import MODEL_ROLES, Config, TtsConfig
from .dialogue import Dialogue
from .i18n import t
from .llm import create_model
from .lore import Lore
from .memory import Memories
from .model_loader import ModelLoader, server_root
from .providers import INLINE, MOCK
from .rumors import Rumors
from .party import Errands, Floor
from .speech import Player, Speech
from .store import Store
from .stress import Stresser
from .tts import create_engine
from .vision import FrameGrabber, Sight, VisionModel
from .voice import VoiceInput

log = logging.getLogger(__name__)

COMPANION_DIR = Path(__file__).resolve().parents[1]
CACHE_DIR = COMPANION_DIR / "cache"
# What only changes where a voice is heard: applied without loading the engine again.
_PLAYBACK = {"volume", "output", "output_device"}


@dataclass
class Flags:
    """Command-line switches; they hold across reloads."""
    mock: bool = False
    no_voice: bool = False
    no_tts: bool = False
    no_vision: bool = False


def roles_in_use(config: Config, flags: Flags) -> list[str]:
    roles = ["dialogue"]
    if config.actions_enabled and not flags.mock:
        roles.append("actions")
    if config.vision.enabled and not flags.no_vision and not flags.mock:
        roles.append("vision")
    return roles


def model_loaders(config: Config, flags: Flags) -> list[ModelLoader]:
    """One loader per LM Studio-style server, keeping every model a role in use needs loaded."""
    servers: dict[str, list] = {}
    for role in roles_in_use(config, flags):
        for model in config.models[role].entries():
            if model.provider != MOCK and model.enabled and model.autoload and model.model:
                servers.setdefault(server_root(model.base_url), []).append(model)
    return [ModelLoader(root, list(dict.fromkeys(m.model for m in models)), max(m.context_length for m in models),
                        all(m.unload_other_models for m in models))
            for root, models in servers.items()]


def _log_models(config: Config, flags: Flags) -> None:
    for role in roles_in_use(config, flags):
        for entry in config.models[role].entries():
            where = entry.provider if entry.provider not in (INLINE, MOCK) else entry.base_url
            state = " (off)" if not entry.enabled else " (backup)" if entry.backup else ""
            log.info("model for %s (%s): %s @ %s%s", role, MODEL_ROLES[role], entry.model or entry.provider,
                     where, state)


def _engine_settings(tts: TtsConfig) -> dict:
    return {f.name: getattr(tts, f.name) for f in fields(tts) if f.name not in _PLAYBACK}


class Runtime:
    def __init__(self, config: Config, dialogue: Dialogue, voice: VoiceInput | None = None,
                 speech: Speech | None = None, sight: Sight | None = None, actions: Actions | None = None,
                 loaders: list[ModelLoader] | None = None, status=None, flags: Flags | None = None):
        self.config = config
        self.dialogue = dialogue
        self.voice = voice
        self.speech = speech
        self.sight = sight
        self.actions = actions
        self.loaders = loaders or []
        self.status = status
        self.flags = flags or Flags()
        self.sessions: set = set()  # connected games; told when the config changes
        self.store: Store | None = None  # memories and rumours, cache/fnvai.db (None: in RAM only)
        self.floor = Floor()  # who each NPC talks with, across every connected game (party.py)
        self.errands = Errands()  # co-op: steps run in another player's game, waited for
        self.dead: dict[str, set[int]] = {}  # co-op world -> the host's ids of NPCs known dead there
        self._game: tuple | None = None  # (data_dir, send, game_audio) for a speech engine built later
        self._tasks: set[asyncio.Task] = set()

    # --- building ---------------------------------------------------------------------------------

    @staticmethod
    def prepared(config: Config, flags: Flags) -> Config:
        if flags.mock:
            config.models = {role: replace(model, provider=MOCK) for role, model in config.models.items()}
        return config

    @classmethod
    def build(cls, config: Config, flags: Flags) -> Runtime:
        config = cls.prepared(config, flags)
        _log_models(config, flags)
        memory, store = None, None
        if not flags.mock:
            store = Store(CACHE_DIR / "fnvai.db")
            store.import_legacy(CACHE_DIR / "memory", CACHE_DIR / "rumors.json")  # kept in files before
            memory = Memories(config.history_turns * 3, store, config.memory)
        dialogue = Dialogue(create_model(config.models["dialogue"]), config.history_turns,
                            Lore(COMPANION_DIR / "lore"), memory)
        runtime = cls(config, dialogue, flags=flags)
        runtime.store = store
        runtime.dialogue.rumors = runtime._rumors(config)
        runtime.dialogue.game_lines = config.game_lines
        runtime.voice = runtime._voice(config)
        runtime.speech = runtime._speech(config)
        runtime.sight = runtime._sight(config)
        runtime.actions = runtime._actions(config)
        runtime.loaders = model_loaders(config, flags)
        runtime._lend_recognizer()
        return runtime

    def _rumors(self, config: Config) -> Rumors | None:
        if config.rumors.enabled and config.actions_enabled and not self.flags.mock:  # the actions model writes them
            return Rumors(self.store, config.rumors)
        return None

    def _voice(self, config: Config) -> VoiceInput | None:
        return VoiceInput(config.voice) if config.voice.enabled and not self.flags.no_voice else None

    def _speech(self, config: Config, engine=None, player: Player | None = None) -> Speech | None:
        if not config.tts.enabled or self.flags.no_tts:
            return None
        if engine is None:
            engine = create_engine(config.tts)
            log.info("NPC voices: %s", config.tts.engine)
        if player is None:
            player = Player(config.tts.output_device, config.tts.volume)
        player.volume = config.tts.volume
        if config.tts.volume <= 0:
            log.warning("tts.volume is %s: NPC voices are synthesized and played, but silent", config.tts.volume)
        return Speech(engine, player, in_game=config.tts.output == "game",
                      stress=Stresser(COMPANION_DIR / "lore" / "stress.txt", use_model=config.tts.stress_model),
                      stress_mark=config.tts.stress)

    def _lend_recognizer(self) -> None:
        """An engine that hears its reference clips (Qwen3-TTS) uses the loaded Whisper, if there is one."""
        engine = self.speech.engine if self.speech is not None else None
        if engine is not None and hasattr(engine, "transcriber"):
            engine.transcriber = self.voice.recognizer if self.voice is not None else None

    def _sight(self, config: Config) -> Sight | None:
        if "vision" not in roles_in_use(config, self.flags):
            return None
        return Sight(FrameGrabber(), VisionModel(config.models["vision"], config.vision), config.vision.wait_seconds)

    def _actions(self, config: Config, keep: Actions | None = None) -> Actions | None:
        if "actions" not in roles_in_use(config, self.flags):
            return None
        picker = ActionPicker(config.models["actions"])
        if keep is not None:  # who follows whom stays as it was
            keep.use(picker)
            return keep
        return Actions(picker)

    # --- running ----------------------------------------------------------------------------------

    def _background(self, work) -> None:
        task = asyncio.create_task(work)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def start(self) -> None:
        """Models load in the background: text replies work while they warm up."""
        for loader in self.loaders:
            self._background(loader.ensure(force=True))
        if self.voice is not None:
            self._background(self.voice.load())
        if self.speech is not None:
            self._background(self.speech.load())

    def attach_game(self, data_dir: Path, send, game_audio: bool) -> None:
        self._game = (data_dir, send, game_audio)
        if self.speech is not None:
            self.speech.attach_game(data_dir, CACHE_DIR, send, game_audio)

    def game_data_dir(self) -> Path | None:
        """The game's Data folder on this computer: server.data_dir, else the one a game here reported."""
        if self.config.server.data_dir:
            return Path(self.config.server.data_dir)
        return self._game[0] if self._game else None

    def close(self) -> None:
        if self.voice is not None:
            self.voice.close()
        if self.speech is not None:
            self.speech.close()
        if self.store is not None:
            self.store.close()

    # --- config.yaml saved --------------------------------------------------------------------------

    def _models(self, config: Config) -> None:
        """Every role's model built anew: other models, or the same ones with a new key."""
        self.dialogue.use(create_model(config.models["dialogue"]))
        self.actions = self._actions(config, self.actions)
        self.sight = self._sight(config)
        self.loaders = model_loaders(config, self.flags)
        for loader in self.loaders:
            self._background(loader.ensure(force=True))

    async def keys_saved(self) -> str:
        """A key was typed in the panel: models take it from their next request."""
        self._models(self.config)
        return t("models took the new key", "модели взяли новый ключ")

    async def apply(self, new: Config) -> str:
        """Puts a saved config to work; returns what happened, for the panel."""
        old, new = self.config, self.prepared(new, self.flags)
        now, loading, restart = [], [], []

        if (old.models, old.providers, old.actions_enabled, old.vision) != (
                new.models, new.providers, new.actions_enabled, new.vision):
            self._models(new)
            _log_models(new, self.flags)
            now.append(t("models", "модели"))
        if (old.history_turns, old.memory) != (new.history_turns, new.memory):
            self.dialogue.memory.reconfigure(new.history_turns * 3, new.memory)
            now.append(t("memory", "память"))
        if (old.rumors, old.actions_enabled) != (new.rumors, new.actions_enabled):
            if self.dialogue.rumors is not None and new.rumors.enabled and new.actions_enabled:
                self.dialogue.rumors.config = new.rumors
            else:
                self.dialogue.rumors = self._rumors(new)
            now.append(t("rumours", "слухи"))
        if old.game_lines != new.game_lines:
            self.dialogue.game_lines = new.game_lines
            now.append(t("NPCs' own lines", "реплики NPC из игры"))
        if (old.conversation, old.initiative, old.language) != (new.conversation, new.initiative, new.language):
            now.append(t("conversation", "разговор"))

        if old.voice != new.voice and replace(old.voice, loud_db=new.voice.loud_db) == new.voice \
                and self.voice is not None:
            self.voice.loudness.threshold_db = new.voice.loud_db  # Whisper stays loaded
            now.append(t("shout threshold", "порог крика"))
        elif old.voice != new.voice:
            if self.voice is not None:
                self.voice.close()
            self.voice = self._voice(new)
            if self.voice is not None:
                self._background(self.voice.load())
                loading.append(t("speech recognition", "распознавание речи"))
            else:
                now.append(t("voice input off", "голос игрока выключен"))
        if old.tts != new.tts:
            if self.speech is not None:
                self.speech.interrupt()
            same_engine = (self.speech is not None and new.tts.enabled
                           and _engine_settings(old.tts) == _engine_settings(new.tts))
            previous = self.speech
            # The same sound output keeps its player (and its thread).
            player = previous.local_player if previous is not None and (
                old.tts.output_device == new.tts.output_device) else None
            if previous is not None:
                previous.close()  # a server it kept trying is the new Speech's business now
            self.speech = self._speech(new, previous.engine if same_engine else None, player)
            if self.speech is not None:
                if same_engine:
                    # The engine is the one already loaded, or loading: no second copy of the model.
                    self.speech.error = previous.error
                    self._background(self.speech.take_over(previous))
                    now.append(t("voice output", "вывод голоса"))
                else:
                    self._background(self.speech.load())
                    loading.append(t("NPC voices", "озвучка"))
                if self._game is not None:
                    self.speech.attach_game(self._game[0], CACHE_DIR, self._game[1], self._game[2])
                elif new.server.data_dir:  # only friends' games through fnvai relay
                    self.speech.attach_library(Path(new.server.data_dir), CACHE_DIR)
            else:
                now.append(t("NPC voices off", "озвучка выключена"))

        if (old.server, old.web) != (new.server, new.web):
            restart.append(t("game and panel ports", "порты игры и панели"))

        self._lend_recognizer()
        self.config = new
        for session in self.sessions:
            session.reconfigure()
        if self.status is not None:
            self.status.config, self.status.roles = new, roles_in_use(new, self.flags)
            self.status.voice, self.status.speech = self.voice, self.speech

        parts = []
        if now:
            parts.append(t("applied: ", "применено: ") + ", ".join(now))
        if loading:
            parts.append(t("loading: ", "загружается: ") + ", ".join(loading))
        if restart:
            parts.append(t("after a restart: ", "после перезапуска: ") + ", ".join(restart))
        summary = "; ".join(parts) or t("nothing changed", "ничего не изменилось")
        log.info("config.yaml saved: %s", summary)
        return summary
