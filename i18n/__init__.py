"""WATT Internationalization Module

Handles multi-language text loading and retrieval.

Refactored modular structure:
- loader.py: File loading logic
- translator.py: Translation logic
- validator.py: Translation validation
"""
import logging
import os
from typing import Dict, Optional

from .loader import TranslationLoader, get_resource_path
from .translator import Translator

__all__ = [
    "I18n", "TranslationLoader", "Translator", "get_language", "get_resource_path", "get_text",
    "register_texts", "set_language", "validate_translations",
]

log = logging.getLogger(__name__)


class I18n:
    """Internationalization manager for WATT"""

    _instance = None

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __init__(self):
        if not hasattr(self, '_initialized'):
            self._initialized = True
            self._loader = TranslationLoader()
            self._translator = Translator()
            self._load_texts()

    def _load_texts(self):
        """Load texts from JSON files using the loader"""
        # 检查环境变量来决定是否输出调试信息
        debug_mode = os.environ.get('WATT_DEBUG', '').lower() in ('1', 'true', 'yes')

        if debug_mode:
            log.debug("i18n: Initializing translation system...")

        # Load translations for both languages
        zh_translations = self._loader.load_language('zh')
        en_translations = self._loader.load_language('en')

        # Load into translator
        self._translator.load_translations('zh', zh_translations)
        self._translator.load_translations('en', en_translations)

        # Lightweight framework translation parity check without importing validator.py.
        if debug_mode:
            log.debug("i18n: Validating translations...")
        if set(zh_translations) != set(en_translations):
            log.warning("i18n: Translation validation failed - run validator to see detailed report")

        if debug_mode:
            log.debug("i18n: Translation system initialized successfully")

    def set_language(self, lang: str):
        """Set current language ('zh' or 'en')"""
        self._translator.set_language(lang)

    def get_language(self) -> str:
        """Get current language"""
        return self._translator.get_language()

    def get(self, key: str, default: str = '') -> str:
        """Get text for current language.

        Args:
            key: Text key
            default: Default value if key not found

        Returns:
            Translated text
        """
        return self._translator.get(key, default)

    def get_text(self, key: str, lang: Optional[str] = None) -> str:
        """Get text for specified language.

        Args:
            key: Text key
            lang: Language code (default: current language)

        Returns:
            Translated text
        """
        return self._translator.get_text(key, lang)

    def register_texts(self, texts: Dict[str, Dict[str, str]]):
        """Register additional texts.

        Args:
            texts: Dictionary of {key: {lang: text}}
        """
        self._translator.register_texts(texts)

    def validate_translations(self) -> str:
        """Generate and return a validation report.

        Returns:
            Formatted validation report
        """
        from .validator import TranslationValidator
        zh_translations = self._loader.load_language('zh')
        en_translations = self._loader.load_language('en')
        return TranslationValidator.generate_report(zh_translations, en_translations)


# Global instance
_i18n = I18n()


def get_text(key: str, lang: Optional[str] = None, *args) -> str:
    """Get translated text with optional formatting.

    Args:
        key: Text key
        lang: Language code (default: current language)
        *args: Format arguments

    Returns:
        Translated text
    """
    text = _i18n.get_text(key, lang)
    return text.format(*args) if args else text


def set_language(lang: str):
    """Set current language"""
    _i18n.set_language(lang)


def get_language() -> str:
    """Get current language"""
    return _i18n.get_language()


def register_texts(texts: Dict[str, Dict[str, str]]):
    """Register additional texts"""
    _i18n.register_texts(texts)


def validate_translations() -> str:
    """Get translation validation report"""
    return _i18n.validate_translations()
