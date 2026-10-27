"""Working out which language the player's game is in."""

from __future__ import annotations

import re

# The plugin sends the localized name of the "Bottle Cap" item (Caps001).
# Prefixes rather than exact names, because fan translations vary the wording.
_CAPS_NAME_PREFIXES = {
    "крышк": "ru",
    "бутылочная крышк": "ru",
    "bottle cap": "en",
    "kronkorken": "de",
    "capsule": "fr",
    "tappo": "it",
    "chapa": "es",
    "kapsel": "pl",
    "víčk": "cs",
}

LANGUAGE_NAMES = {
    "ru": "Russian",
    "en": "English",
    "de": "German",
    "fr": "French",
    "it": "Italian",
    "es": "Spanish",
    "pl": "Polish",
    "cs": "Czech",
    "uk": "Ukrainian",
}

_CYRILLIC = re.compile(r"[Ѐ-ӿ]")


def detect_language(probe: dict | None, override: str = "auto") -> str:
    """Returns a language code such as "ru" or "en"."""
    if override and override != "auto":
        return override
    caps_name = ((probe or {}).get("caps_name") or "").strip().lower()
    for prefix, code in _CAPS_NAME_PREFIXES.items():
        if caps_name.startswith(prefix):
            return code
    # Unknown translation: fall back to the alphabet it is written in.
    if _CYRILLIC.search(caps_name):
        return "ru"
    return "en"


def language_name(code: str) -> str:
    return LANGUAGE_NAMES.get(code, code)
