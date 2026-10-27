from __future__ import annotations

import argparse
import asyncio
import logging
from pathlib import Path

from .actions import ActionPicker, Actions
from .config import load_config
from .dialogue import Dialogue
from .llm import create_model
from .lore import Lore
from .model_loader import ModelLoader, server_root
from .server import serve
from .speech import Player, Speech
from .tts import XttsEngine
from .vision import FrameGrabber, Sight, VisionModel
from .voice import VoiceInput


def model_loaders(config, args) -> list[ModelLoader]:
    """One loader per LM Studio-style server, keeping the dialogue (and vision) model loaded."""
    llm = config.llm
    if args.mock or llm.provider != "openai_compatible" or not llm.autoload:
        return []
    servers: dict[str, list[str]] = {server_root(llm.base_url): [llm.model]}
    vision = config.vision
    if vision.enabled and not args.no_vision and vision.model:
        servers.setdefault(server_root(vision.base_url or llm.base_url), []).append(vision.model)
    return [ModelLoader(root, models, llm.context_length, llm.unload_other_models)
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
    for noisy in ("TTS", "fsspec", "httpx", "httpx2"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    # dxcam logs every Desktop Duplication access loss (fullscreen switches) as a warning; vision
    # reports a missing frame itself.
    logging.getLogger("dxcam").setLevel(logging.ERROR)

    config = load_config(args.config)
    if args.mock:
        config.llm.provider = "mock"

    lore = Lore(Path(__file__).resolve().parents[1] / "lore")
    dialogue = Dialogue(create_model(config.llm), config.history_turns, lore)
    voice = None
    if config.voice.enabled and not args.no_voice:
        voice = VoiceInput(config.voice)
    speech = None
    if config.tts.enabled and not args.no_tts:
        engine = XttsEngine(config.tts.device, config.tts.accept_coqui_license, config.tts.temperature)
        speech = Speech(engine, Player(config.tts.output_device, config.tts.volume),
                        in_game=config.tts.output == "game")
    sight = None
    if config.vision.enabled and not args.no_vision and not args.mock:
        sight = Sight(FrameGrabber(), VisionModel(config.vision, config.llm), config.vision.wait_seconds)
    actions = None
    if config.actions_enabled and not args.mock:
        actions = Actions(ActionPicker(config.llm))
    try:
        asyncio.run(serve(config, dialogue, voice, speech, sight, actions, model_loaders(config, args)))
    except KeyboardInterrupt:
        pass
    finally:
        if voice is not None:
            voice.close()


if __name__ == "__main__":
    main()
