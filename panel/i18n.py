"""Small translation helper.

English texts are the keys; `locales/<language>.json` maps them to other languages.
The panel page uses the same files (see `T()` in static/index.html).
"""

from __future__ import annotations

import contextvars
import json
import os
from functools import lru_cache
from pathlib import Path
from typing import Any

LOCALES = Path(__file__).resolve().parent.parent / "locales"
DEFAULT_LANG = os.environ.get("MODEMPANEL_LANG", "en").strip().lower() or "en"

_lang: contextvars.ContextVar[str] = contextvars.ContextVar("lang", default=DEFAULT_LANG)


@lru_cache(maxsize=1)
def catalogs() -> dict[str, dict[str, str]]:
    """{"tr": {"English text": "translation", ...}, ...}"""
    result: dict[str, dict[str, str]] = {}
    for path in sorted(LOCALES.glob("*.json")):
        try:
            result[path.stem] = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
    return result


def set_lang(lang: str | None) -> None:
    """Sets the language of the current request/task. Unknown values mean the default."""
    lang = (lang or "").strip().lower()
    _lang.set(lang if lang == "en" or lang in catalogs() else DEFAULT_LANG)


def t(text: str, **values: Any) -> str:
    """Translates an English text; `{name}` placeholders are filled from `values`."""
    text = catalogs().get(_lang.get(), {}).get(text, text)
    return text.format(**values) if values else text
