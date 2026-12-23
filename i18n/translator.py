"""Translator

Handles translation logic and text retrieval.
"""
import inspect
import logging
import os
from typing import Dict, Optional

logger = logging.getLogger(__name__)

# Root directory of the project, used to shorten caller paths in logs
_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _get_caller_info(stack_level: int = 2) -> str:
    """Get caller source location for debugging missing translation keys.

    Args:
        stack_level: How many frames to go up (default 2 = caller of get/get_text).

    Returns:
        A string like 'ui/pages/home_page.py:123 in refresh_texts'
    """
    try:
        frame = inspect.stack()[stack_level]
        filepath = frame.filename
        # Make path relative to project root for readability
        if filepath.startswith(_PROJECT_ROOT):
            filepath = filepath[len(_PROJECT_ROOT):].lstrip(os.sep).replace(os.sep, '/')
        return f"{filepath}:{frame.lineno} in {frame.function}"
    except Exception:
        return "<unknown>"


class Translator:
    """Manages translations and provides text lookup"""

    def __init__(self):
        self._current_lang = 'zh'
        self._texts: Dict[str, Dict[str, str]] = {}

    def load_translations(self, lang: str, translations: Dict[str, str]):
        """Load translations for a specific language.

        Args:
            lang: Language code ('zh' or 'en')
            translations: Dictionary of key-value translation pairs
        """
        for key, value in translations.items():
            if key not in self._texts:
                self._texts[key] = {}
            self._texts[key][lang] = value

    def set_language(self, lang: str):
        """Set current language.

        Args:
            lang: Language code ('zh' or 'en')
        """
        if lang in ['zh', 'en']:
            self._current_lang = lang
            logger.info("[i18n] Language set to: %s", lang)
        else:
            logger.warning("[i18n] Invalid language code: '%s'", lang)

    def get_language(self) -> str:
        """Get current language."""
        return self._current_lang

    def get(self, key: str, default: str = '') -> str:
        """Get text for current language.

        Args:
            key: Text key
            default: Default value if key not found

        Returns:
            Translated text
        """
        if key in self._texts:
            text = self._texts[key].get(self._current_lang)
            if text is None:
                caller = _get_caller_info()
                logger.warning(
                    "[i18n] Missing '%s' translation for key: '%s' | caller: %s", self._current_lang, key, caller
                )
                return default
            return text
        caller = _get_caller_info()
        logger.warning("[i18n] Missing translation key: '%s' (lang=%s) | caller: %s", key, self._current_lang, caller)
        return default

    def get_text(self, key: str, lang: Optional[str] = None) -> str:
        """Get text for specified language.

        Args:
            key: Text key
            lang: Language code (default: current language)

        Returns:
            Translated text, falls back to key if not found
        """
        lang = lang or self._current_lang
        if key in self._texts:
            text = self._texts[key].get(lang)
            if text is None:
                caller = _get_caller_info()
                logger.warning("[i18n] Missing '%s' translation for key: '%s' | caller: %s", lang, key, caller)
                return key
            return text
        caller = _get_caller_info()
        logger.warning("[i18n] Missing translation key: '%s' (lang=%s) | caller: %s", key, lang, caller)
        return key

    def register_texts(self, texts: Dict[str, Dict[str, str]]):
        """Register additional texts.

        Args:
            texts: Dictionary of {key: {lang: text}}
        """
        for key, translations in texts.items():
            if key not in self._texts:
                self._texts[key] = {}
            self._texts[key].update(translations)
        logger.debug("[i18n] Registered %d additional texts", len(texts))

    def get_all_keys(self) -> list:
        """Get all translation keys."""
        return list(self._texts.keys())

    def has_translation(self, key: str, lang: Optional[str] = None) -> bool:
        """Check if a translation exists for a key.

        Args:
            key: Text key
            lang: Language code (default: current language)

        Returns:
            True if translation exists
        """
        lang = lang or self._current_lang
        return key in self._texts and lang in self._texts[key]
