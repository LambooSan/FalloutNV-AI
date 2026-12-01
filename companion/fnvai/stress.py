"""Stress marks for Russian speech, so the voice says "водЫ" (of water) and not "вОды" (waters).

Speech models guess where the stress falls, and homographs (воды, замок, все/всё, стоит) trip them up.
Two sources mark it, both optional:

- RUAccent (pip install ruaccent): a model that reads the whole sentence, so it tells "нет воды" from
  "тёплые воды". Its model downloads once on first use.
- A hand-kept word list, lore/stress.txt: one word per line, "+" before the stressed vowel ("вод+ы").
  It wins over RUAccent, for names and words it gets wrong.

The mark is then written the way the engine understands: Qwen3-TTS reads a combining acute accent
after the vowel ("воды́").
"""

from __future__ import annotations

import logging
import re
import threading
from pathlib import Path

log = logging.getLogger(__name__)

_VOWELS = "аеёиоуыэюяАЕЁИОУЫЭЮЯ"
_ACUTE = "́"
_WORD = re.compile(r"[А-Яа-яЁё+́-]+")
MARKS = ("acute", "plus", "upper", "none")


def _plain(word: str) -> str:
    return word.replace("+", "").replace(_ACUTE, "")


_MARK = re.compile(rf"\+(?=[{_VOWELS}])|(?<=[А-Яа-яЁё])\+(?=[А-Яа-яЁё])")
# A mark the model put inside a word but not before a vowel ("т+ьма"): it only trips the voice up.
_STRAY = re.compile(rf"(?<=[А-Яа-яЁё])\+(?![{_VOWELS}])(?=[А-Яа-яЁё])")


def strip_marks(text: str) -> str:
    """The dialogue model's stress marks ("Нет вод+ы") out: for subtitles, history, memories, rumours.
    Also a stray one inside a word ("т+ьма"); a "+" outside words ("+5 к силе") stays."""
    return _MARK.sub("", text)


def _vowels(word: str) -> int:
    return sum(1 for ch in word if ch in _VOWELS)


# Words whose stress changes their meaning: the only ones where the dialogue model's own "+" is taken.
# It marks others too, despite the prompt, and often wrongly ("добр+ое +утро"); those are dropped.
HOMOGRAPHS = frozenset("""
воды дела замок замки замка замков стоит стоят дорога дороги парить мука муки атлас атласы белки кружки
полки хлопок ирис орган органы органа уже дома были пили плачу пропасть писать кругом духи гвоздики
ворота вести косит вина сорока засыпать насыпать правы руки ноги стрелки покрыта проклятый острота
знамя сложится углы трусы видение хаос языки хоры клубы ели ели пары паром
""".split())


# Homographs the model left unmarked, told apart by the word before them: "добрые вести" is news, "вести
# дела" is to lead (what the voice says by default); "без дела" is one deed, "как дела" many.
_BY_CONTEXT = [
    (re.compile(r"(?<=[ыи]е )(в)(ести)\b|(?<=[ыи]х )(в)(естей)\b", re.IGNORECASE),
     lambda m: f"{m.group(1) or m.group(3)}+{m.group(2) or m.group(4)}"),
    (re.compile(r"\b((?:без|до|для|из|от|у|кроме|после|вне|около|среди|ради) д)(ела)\b", re.IGNORECASE),
     lambda m: f"{m.group(1)}+{m.group(2)}"),
]


def _marked_words(text: str) -> dict[str, str]:
    """Homographs the dialogue model marked itself: {"воды": "вод+ы"}."""
    marked = {_plain(w).lower(): w.lower() for w in _WORD.findall(text) if _MARK.search(w)}
    return {plain: word for plain, word in marked.items() if plain in HOMOGRAPHS}


def load_dictionary(path: Path) -> dict[str, str]:
    """lore/stress.txt: "вод+ы" per line (# comments); the key is the word without its mark, lowercased."""
    words: dict[str, str] = {}
    if not path.exists():
        return words
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if "+" in line and " " not in line:
            words[_plain(line).lower()] = line.lower()
    return words


def _match_case(marked: str, original: str) -> str:
    """"вод+ы" written like "Воды" -> "Вод+ы"."""
    out, i = [], 0
    for ch in marked:
        if ch == "+":
            out.append(ch)
            continue
        source = original[i] if i < len(original) else ch
        out.append(ch.upper() if source.isupper() else ch)
        i += 1
    return "".join(out)


def render(text: str, mark: str) -> str:
    """Turns "+" before a vowel into what the engine reads."""
    text = _STRAY.sub("", text)
    if mark == "plus":
        return text
    if mark == "none":
        return text.replace("+", "")
    if mark == "upper":
        return re.sub(rf"\+([{_VOWELS}])", lambda m: m.group(1).upper(), text)
    return re.sub(rf"\+([{_VOWELS}])", lambda m: m.group(1) + _ACUTE, text)


class Stresser:
    def __init__(self, dictionary: Path | None = None, use_model: bool = True):
        self._dictionary_path = dictionary
        self._words: dict[str, str] = load_dictionary(dictionary) if dictionary else {}
        self._use_model = use_model
        self._model = None
        self._model_failed = False
        self._lock = threading.Lock()

    def reload(self) -> None:
        if self._dictionary_path:
            self._words = load_dictionary(self._dictionary_path)

    def _accentizer(self):
        """RUAccent, loaded on first use (blocking: seconds; the first time it downloads its model)."""
        if not self._use_model or self._model_failed:
            return None
        if self._model is None:
            try:
                from ruaccent import RUAccent
            except ImportError:
                self._model_failed = True
                log.info("stress: RUAccent not installed (pip install ruaccent); only lore/stress.txt is used")
                return None
            try:
                model = RUAccent()
                model.load(omograph_model_size="turbo3.1", use_dictionary=True, tiny_mode=False)
                self._model = model
                log.info("stress: RUAccent ready")
            except Exception as error:
                self._model_failed = True
                log.warning("stress: RUAccent failed to load (%s); only lore/stress.txt is used", error)
                return None
        return self._model

    def mark(self, text: str) -> str:
        """`text` with "+" before each stressed vowel it is sure of. Blocking: call from a worker thread.
        Marks already in `text` come from the dialogue model, which saw what the line means: they win over
        RUAccent's; the word list wins over both."""
        chosen = _marked_words(text)
        text = strip_marks(text)
        with self._lock:
            model = self._accentizer()
            if model is not None:
                try:
                    text = model.process_all(text)
                except Exception as error:
                    log.warning("stress: RUAccent failed on %r: %s", text[:60], error)
        chosen.update(self._words)
        if not chosen:
            return text

        def word(m: re.Match) -> str:
            found = m.group(0)
            mine = chosen.get(_plain(found).lower())
            return _match_case(mine, _plain(found)) if mine else found

        return _WORD.sub(word, text)

    def apply(self, text: str, language: str, mark: str) -> str:
        """Stress-marked `text` as the engine reads it; unchanged for other languages or mark "none"."""
        if language != "ru" or mark == "none" or not re.search("[А-Яа-яЁё]", text):
            return strip_marks(text)
        marked = self.mark(text)
        for pattern, replacement in _BY_CONTEXT:
            marked = pattern.sub(replacement, marked)
        # "ё" is always stressed, and a word of one vowel ("раз", "что") has nowhere else to put it: marks
        # there only give the voice something to trip over.
        marked = re.sub(r"\+(?=ё)", "", marked, flags=re.IGNORECASE)
        marked = _WORD.sub(lambda m: strip_marks(m.group(0)) if _vowels(m.group(0)) < 2 else m.group(0), marked)
        return render(marked, mark)
