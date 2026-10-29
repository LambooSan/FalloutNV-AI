from __future__ import annotations

import argparse
import asyncio
import logging
import webbrowser
from pathlib import Path

from .actions import ActionPicker, Actions
from .config import MODEL_ROLES, load_config
from .dialogue import Dialogue
from .llm import create_model
from .lore import Lore
from .model_loader import ModelLoader, server_root
from .server import serve
from .speech import Player, Speech
from .tts import create_engine
from .vision import FrameGrabber, Sight, VisionModel
from .voice import VoiceInput
from .web import LogBuffer, Status, start as start_web


def roles_in_use(config, args) -> list[str]:
    roles = ["dialogue"]
    if config.actions_enabled and not args.mock:
        roles.append("actions")
    if config.vision.enabled and not args.no_vision and not args.mock:
        roles.append("vision")
    return roles


def model_loaders(config, args) -> list[ModelLoader]:
    """One loader per LM Studio-style server, keeping every model a role in use needs loaded."""
    servers: dict[str, list] = {}
    for role in roles_in_use(config, args):
        model = config.models[role]
        if model.provider == "openai_compatible" and model.autoload and model.model:
            servers.setdefault(server_root(model.base_url), []).append(model)
    return [ModelLoader(root, [m.model for m in models], max(m.context_length for m in models),
                        all(m.unload_other_models for m in models))
            for root, models in servers.items()]


def main() -> None:
    parser = argparse.ArgumentParser(prog="fnvai", description="FNVAI companion process")
    parser.add_argument("--config", type=Path, default=Path("config.yaml"))
    parser.add_argument("--mock", action="store_true", help="answer without a model (plumbing test)")
    parser.add_argument("--no-voice", action="store_true", help="skip microphone and speech recognition")
    parser.add_argument("--no-tts", action="store_true", help="NPCs reply in text only")
    parser.add_argument("--no-vision", action="store_true", help="NPCs don't look at the game")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    log_buffer = LogBuffer()
    logging.getLogger().addHandler(log_buffer)
    for noisy in ("TTS", "fsspec", "httpx", "httpx2"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    # dxcam logs every Desktop Duplication access loss (fullscreen switches) as a warning; vision
    # reports a missing frame itself.
    logging.getLogger("dxcam").setLevel(logging.ERROR)

    config = load_config(args.config)
    if args.mock:
        for model in config.models.values():
            model.provider = "mock"
    for role in roles_in_use(config, args):
        model = config.models[role]
        logging.info("model for %s (%s): %s @ %s", role, MODEL_ROLES[role], model.model or model.provider,
                     model.base_url)

    lore = Lore(Path(__file__).resolve().parents[1] / "lore")
    dialogue = Dialogue(create_model(config.models["dialogue"]), config.history_turns, lore)
    voice = None
    if config.voice.enabled and not args.no_voice:
        voice = VoiceInput(config.voice)
    speech = None
    if config.tts.enabled and not args.no_tts:
        engine = create_engine(config.tts)
        logging.info("NPC voices: %s", config.tts.engine)
        speech = Speech(engine, Player(config.tts.output_device, config.tts.volume),
                        in_game=config.tts.output == "game")
    sight = None
    if config.vision.enabled and not args.no_vision and not args.mock:
        sight = Sight(FrameGrabber(), VisionModel(config.models["vision"], config.vision), config.vision.wait_seconds)
    actions = None
    if config.actions_enabled and not args.mock:
        actions = Actions(ActionPicker(config.models["actions"]))
    status = None
    if config.web.enabled:
        status = Status(config, args.config.resolve(), roles_in_use(config, args), voice, speech, log_buffer)
        if start_web(status, config.web.host, config.web.port) and config.web.open_browser:
            webbrowser.open(f"http://{config.web.host}:{config.web.port}")
    try:
        asyncio.run(serve(config, dialogue, voice, speech, sight, actions, model_loaders(config, args), status))
    except KeyboardInterrupt:
        pass
    finally:
        if voice is not None:
            voice.close()


if __name__ == "__main__":
    main()
