"""Localized presentation messages for native dialogs and the startup console."""
from functools import lru_cache
import json
from pathlib import Path

LOCALES = Path(__file__).resolve().parent / "static" / "locales"


def request_language(accept_language: str) -> str:
    """The UI sends an explicit locale; unknown locales fall back to Chinese."""
    primary = accept_language.split(",", 1)[0].split(";", 1)[0].strip().lower().replace("_", "-")
    if primary == "zh-tw" or primary.startswith(("zh-tw-", "zh-hant")):
        return "zh-TW"
    return "en" if primary == "en" or primary.startswith("en-") else "zh-CN"


@lru_cache(maxsize=8)
def _dictionary(locale: str) -> dict:
    return json.loads((LOCALES / f"{locale}.json").read_text(encoding="utf-8"))


def message(key: str, locale: str = "zh-CN") -> str:
    locale = locale if locale in ("zh-CN", "zh-TW", "en") else "zh-CN"
    return _dictionary(locale).get(key, _dictionary("zh-CN").get(key, key))
