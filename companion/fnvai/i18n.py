"""The settings panel's language for what the companion tells it: errors, status details, what a save did.

The panel sends its language with every request (the X-FNVAI-Lang header) and the companion answers in
it. There is one panel user on localhost, so one module-level setting is enough; it also reaches work
the request hands to the event loop (applying a saved config). Messages are written in place, English
first: t("no memory", "нет памяти").
"""

from __future__ import annotations

LANGUAGES = ("en", "ru")

_current = "en"


def use(code: str | None) -> None:
    """Switches to a language code ("ru", "en-US", ...); unknown or empty codes leave it as it was."""
    global _current
    code = (code or "").strip().lower()[:2]
    if code in LANGUAGES:
        _current = code


def current() -> str:
    return _current


def t(en: str, ru: str) -> str:
    return ru if _current == "ru" else en


def panel_language(setting: str, game_language: str | None) -> str:
    """web.language from config.yaml as the panel opens in: en, ru, or auto (the game's language when it is
    one the panel speaks, else "" so the browser's language decides)."""
    setting = (setting or "auto").strip().lower()
    if setting in LANGUAGES:
        return setting
    game = (game_language or "").lower()[:2]
    return game if game in LANGUAGES else ""
