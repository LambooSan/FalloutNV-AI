"""Voices a few NPC lines with the configured engine and times the synthesis.

    python tools/tts_check.py --data-dir D:/Game/FNVEE/Data
    python tools/tts_check.py --data-dir D:/Game/FNVEE/Data --engine silero

Uses tts settings from config.yaml (--engine picks another engine with its settings
from there). Writes the results to cache/tts_check/<engine>/*.wav to listen to.
"""

from __future__ import annotations

import argparse
import logging
import sys
import time
from pathlib import Path

import soundfile as sf

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fnvai.config import load_config  # noqa: E402
from fnvai.tts import ENGINES, OUTPUT_RATE, Voice, create_engine  # noqa: E402
from fnvai.voices import VoiceLibrary  # noqa: E402

COMPANION_DIR = Path(__file__).resolve().parents[1]
LINES = {  # voice type: (female, line)
    "MaleUniqueDocMitchell": (False, "Ну что, малыш, как самочувствие? Пули из головы я достал, но голова у тебя ещё побаливать будет."),
    "RobotVictor": (False, "Ну здорово, партнёр! Я тебя из той ямы на кладбище вытащил, так что ты мне, можно сказать, должен."),
    "FemaleAdult01Default": (True, "Слушай, гекконов у источника мы с тобой уже перебили. Теперь воду можно брать спокойно."),
    "MaleOld01": (False, "Пять динамитных шашек по двадцать три крышки — это сто пятнадцать. Заходи в салун, там и рассчитаемся."),
}


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", type=Path, default=COMPANION_DIR / "config.yaml")
    parser.add_argument("--data-dir", type=Path, required=True)
    parser.add_argument("--engine", choices=ENGINES, help="instead of tts.engine from the config")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    for noisy in ("TTS", "fsspec", "httpx", "httpx2"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    config = load_config(args.config).tts
    if args.engine:
        config.engine = args.engine
    engine = create_engine(config)
    try:
        engine.load()
    except Exception as error:
        print(f"{config.engine}: {error}")
        return 1

    library = VoiceLibrary(args.data_dir, COMPANION_DIR / "cache")
    out = COMPANION_DIR / "cache" / "tts_check" / config.engine
    out.mkdir(parents=True, exist_ok=True)
    for voice_type, (female, text) in LINES.items():
        voice = Voice(voice_type, female, library.reference(voice_type) if engine.clones else None)
        for attempt in (1, 2):  # the first call per voice also does per-voice setup (latents, clone)
            started = time.perf_counter()
            audio = engine.synthesize(text, voice, "ru")
            print(f"{voice_type:24} {time.perf_counter() - started:5.2f}s for {len(audio) / OUTPUT_RATE:4.1f}s of speech"
                  f" (try {attempt})")
        sf.write(out / f"{voice_type}.wav", audio, OUTPUT_RATE)
    if "torch" in sys.modules and sys.modules["torch"].cuda.is_available():
        torch = sys.modules["torch"]
        print(f"peak VRAM used: {torch.cuda.max_memory_allocated() / 2**30:.2f} GB")
    print(f"listen: {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
