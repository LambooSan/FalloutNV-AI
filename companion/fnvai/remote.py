"""What crosses the network when a game is not on the companion's computer.

A game on the same computer talks to the companion directly: the companion records its microphone,
captures its window and leaves voice clips in a folder the plugin reads. A friend's game talks through
`fnvai relay` on their computer instead (relay.py), and those three travel inside the JSON lines:

- push-to-talk audio, in `ptt_stop`: {"rate": 16000, "pcm": base64 of 16-bit mono samples}
- the frame for vision, in `ptt_start`: base64 JPEG
- an NPC's voice clip, in `npc_audio`: base64 WAV instead of a path

Anyone who can reach the port could make NPCs speak and run console lines in the player's game, so a
connection from another computer must open with the session's token (server.token in config.yaml).
"""

from __future__ import annotations

import base64
import hmac
import io
import ipaddress
import secrets

import numpy as np

from .audio import SAMPLE_RATE

# One JSON line may carry a few seconds of audio or a frame: asyncio's 64 KiB default is far too small.
MAX_LINE = 32 * 1024 * 1024
RELAY_PROTOCOL = 1


def is_loopback(host: str | None) -> bool:
    """`host` (an address a connection came from, or one to listen on) is this computer only."""
    if not host:
        return False
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host.split("%")[0]).is_loopback
    except ValueError:
        return False


def token_matches(expected: str, given) -> bool:
    return bool(expected) and isinstance(given, str) and hmac.compare_digest(expected.encode(), given.encode())


def new_token() -> str:
    return secrets.token_urlsafe(24)


def encode_pcm(audio: np.ndarray, rate: int = SAMPLE_RATE) -> dict:
    """Float samples in -1..1 as 16-bit PCM: half the size of float32, all a voice needs."""
    pcm = (np.clip(audio, -1, 1) * 32767).astype("<i2")
    return {"rate": rate, "pcm": base64.b64encode(pcm.tobytes()).decode("ascii")}


def decode_pcm(data) -> np.ndarray | None:
    """The 16 kHz float32 samples `encode_pcm` packed, or None for anything else."""
    if not isinstance(data, dict) or not isinstance(data.get("pcm"), str):
        return None
    try:
        raw = base64.b64decode(data["pcm"], validate=True)
    except ValueError:
        return None
    audio = np.frombuffer(raw[:len(raw) - len(raw) % 2], dtype="<i2").astype(np.float32) / 32767
    rate = data.get("rate")
    if isinstance(rate, int) and rate != SAMPLE_RATE and rate > 0:
        from .audio import to_16k

        audio = to_16k(audio, rate)
    return audio


def encode_image(image, max_width: int = 1280) -> str:
    """A PIL image as base64 JPEG, no wider than `max_width` (vision models shrink it further anyway)."""
    if image.width > max_width:
        image = image.resize((max_width, round(image.height * max_width / image.width)))
    buffer = io.BytesIO()
    image.convert("RGB").save(buffer, "JPEG", quality=85)
    return base64.b64encode(buffer.getvalue()).decode("ascii")


def decode_image(data):
    """The PIL image in a base64 JPEG/PNG, or None."""
    if not isinstance(data, str) or not data:
        return None
    from PIL import Image

    try:
        image = Image.open(io.BytesIO(base64.b64decode(data, validate=True)))
        image.load()
        return image
    except Exception:
        return None


def encode_wav(audio: np.ndarray, rate: int) -> str:
    import soundfile as sf

    buffer = io.BytesIO()
    sf.write(buffer, np.clip(audio, -1, 1), rate, format="WAV", subtype="PCM_16")
    return base64.b64encode(buffer.getvalue()).decode("ascii")


def decode_wav(data) -> bytes | None:
    """The WAV file in a base64 string, or None if it isn't one."""
    if not isinstance(data, str):
        return None
    try:
        raw = base64.b64decode(data, validate=True)
    except ValueError:
        return None
    return raw if raw[:4] == b"RIFF" and raw[8:12] == b"WAVE" else None
