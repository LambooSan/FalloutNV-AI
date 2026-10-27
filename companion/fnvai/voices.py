"""Reference clips for voice cloning, cut from the game's own voice acting.

Every NPC has a voice type (e.g. "MaleUniqueDocMitchell", "FemaleAdult01Default");
the game's lines for it live in Data\\Sound\\Voice\\<plugin>\\<voice type>\\*.ogg,
loose (localized voice-overs install there) or inside the voice BSAs. We pick a
few calm, mid-length dialogue lines, join them into one reference clip and cache it.
"""

from __future__ import annotations

import io
import logging
import re
from pathlib import Path

import numpy as np
import soundfile as sf

from .bsa import BsaArchive

log = logging.getLogger(__name__)

REFERENCE_RATE = 22050  # what XTTS works at
_CLIPS = 3
_MIN_SECONDS, _MAX_SECONDS = 4.0, 11.0
_GAP_SECONDS = 0.35

# Combat barks, pain and other shouted lines make a poor reference: the clone keeps shouting.
_UNSUITABLE = re.compile(
    r"^generic|attack|hit_|death|combat|flee|yield|alert|taunt|murder|assault|"
    r"steal|trespass|pickpocket|block|grunt|scream|dying|hurt|pain|noticecorpse|lostidle",
    re.IGNORECASE)

_VOICE_BSAS = ("Fallout - Voices1.bsa", "DeadMoney - Main.bsa", "HonestHearts - Main.bsa",
               "OldWorldBlues - Main.bsa", "LonesomeRoad - Main.bsa")
_PLUGINS = ("falloutnv.esm", "deadmoney.esm", "honesthearts.esm", "oldworldblues.esm", "lonesomeroad.esm")


def _mono(audio: np.ndarray) -> np.ndarray:
    return audio.mean(axis=1) if audio.ndim > 1 else audio


def _resample(audio: np.ndarray, rate: int, target: int) -> np.ndarray:
    if rate == target:
        return audio
    duration = audio.size / rate
    points = np.linspace(0, duration, int(duration * target), endpoint=False)
    return np.interp(points, np.arange(audio.size) / rate, audio).astype(np.float32)


class VoiceLibrary:
    def __init__(self, data_dir: Path, cache_dir: Path):
        self._data_dir = data_dir
        self._cache_dir = cache_dir / "voices"
        self._archives: list[BsaArchive] | None = None

    def _bsas(self) -> list[BsaArchive]:
        if self._archives is None:
            self._archives = []
            for name in _VOICE_BSAS:
                path = self._data_dir / name
                if path.exists():
                    try:
                        self._archives.append(BsaArchive(path))
                    except (OSError, ValueError):
                        log.warning("cannot read %s", name, exc_info=True)
        return self._archives

    def _lines(self, voice_type: str) -> list[tuple[str, int, callable]]:
        """(file name, size, loader) for every line of a voice type. Loose files win over BSAs."""
        lines: dict[str, tuple[str, int, callable]] = {}
        for archive in self._bsas():
            for plugin in _PLUGINS:
                for entry in archive.files_in(f"sound\\voice\\{plugin}\\{voice_type}"):
                    if entry.path.endswith(".ogg"):
                        name = entry.path.rsplit("\\", 1)[1]
                        lines[name] = (name, entry.size, lambda a=archive, e=entry: a.read(e))
        for plugin in _PLUGINS:
            folder = self._data_dir / "Sound" / "Voice" / plugin / voice_type
            if folder.is_dir():
                for path in folder.glob("*.ogg"):
                    lines[path.name.lower()] = (path.name, path.stat().st_size, path.read_bytes)
        return list(lines.values())

    def reference(self, voice_type: str) -> Path | None:
        """A WAV clip of this voice for cloning, built once and cached. None if the game has no lines for it."""
        cached = self._cache_dir / f"{voice_type.lower()}.wav"
        if cached.exists():
            return cached

        candidates = [line for line in self._lines(voice_type) if not _UNSUITABLE.search(line[0])]
        # Bigger files are longer lines; decode a shortlist and keep those of a useful length.
        candidates.sort(key=lambda line: -line[1])
        clips: list[np.ndarray] = []
        for _, _, load in candidates[: _CLIPS * 15]:
            try:
                audio, rate = sf.read(io.BytesIO(load()), dtype="float32")
            except (RuntimeError, OSError):
                continue
            audio = _mono(audio)
            if _MIN_SECONDS <= audio.size / rate <= _MAX_SECONDS:
                clips.append(_resample(audio, rate, REFERENCE_RATE))
        if not clips:
            log.warning("no usable voice lines for voice type %s", voice_type)
            return None

        # Prefer evenly spoken lines: closest to the median loudness of the shortlist.
        loudness = [float(np.sqrt(np.mean(c ** 2))) for c in clips]
        median = float(np.median(loudness))
        chosen = [clip for _, clip in sorted(zip(loudness, clips), key=lambda x: abs(x[0] - median))][:_CLIPS]

        gap = np.zeros(int(_GAP_SECONDS * REFERENCE_RATE), dtype=np.float32)
        joined = np.concatenate([part for clip in chosen for part in (clip, gap)])
        joined *= 0.9 / max(float(np.abs(joined).max()), 1e-6)
        self._cache_dir.mkdir(parents=True, exist_ok=True)
        sf.write(cached, joined, REFERENCE_RATE)
        log.info("voice reference for %s: %d lines, %.1fs", voice_type, len(chosen), joined.size / REFERENCE_RATE)
        return cached
