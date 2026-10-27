"""Clones a few NPC voices from the game files and times the synthesis.

    python tools/tts_check.py --data-dir D:/Game/FNVEE/Data

Uses tts settings from config.yaml, including accept_coqui_license. Writes the
results to cache/tts_check/*.wav so you can listen to them.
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
from fnvai.tts import OUTPUT_RATE, XttsEngine  # noqa: E402
from fnvai.voices import VoiceLibrary  # noqa: E402

COMPANION_DIR = Path(__file__).resolve().parents[1]
LINES = {
    "MaleUniqueDocMitchell": "Ну что, малыш, как самочувствие? Пули из головы я достал, но голова у тебя ещё побаливать будет.",
    "RobotVictor": "Ну здорово, партнёр! Я тебя из той ямы на кладбище вытащил, так что ты мне, можно сказать, должен.",
    "FemaleAdult01Default": "Слушай, гекконов у источника мы с тобой уже перебили. Теперь воду можно брать спокойно.",
}


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", type=Path, default=COMPANION_DIR / "config.yaml")
    parser.add_argument("--data-dir", type=Path, required=True)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    for noisy in ("TTS", "fsspec", "httpx", "httpx2"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    config = load_config(args.config).tts
    engine = XttsEngine(config.device, config.accept_coqui_license, config.temperature)
    try:
        engine.load()
    except RuntimeError as error:
        print(error)
        return 1

    import torch

    library = VoiceLibrary(args.data_dir, COMPANION_DIR / "cache")
    out = COMPANION_DIR / "cache" / "tts_check"
    out.mkdir(parents=True, exist_ok=True)
    for voice, text in LINES.items():
        reference = library.reference(voice)
        for attempt in (1, 2):  # the first call per voice also computes its speaker latents
            started = time.perf_counter()
            audio = engine.synthesize(text, reference, "ru")
            print(f"{voice:24} {time.perf_counter() - started:5.2f}s for {len(audio) / OUTPUT_RATE:4.1f}s of speech"
                  f" (try {attempt})")
        sf.write(out / f"{voice}.wav", audio, OUTPUT_RATE)
    if torch.cuda.is_available():
        print(f"peak VRAM used by XTTS: {torch.cuda.max_memory_allocated() / 2**30:.2f} GB")
    print(f"listen: {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
