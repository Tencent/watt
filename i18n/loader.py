"""Translation File Loader

Handles loading translation files from the modular structure.
"""
import json
import logging
import os
import sys
from typing import Dict

_logger = logging.getLogger(__name__)


def get_resource_path(relative_path: str) -> str:
    """Get absolute path to resource, works for dev and for PyInstaller.

    Args:
        relative_path: Path relative to the application root

    Returns:
        Absolute path to the resource
    """
    if hasattr(sys, '_MEIPASS'):
        base_path = sys._MEIPASS
    else:
        base_path = os.path.dirname(__file__)
    return os.path.join(base_path, relative_path)


class TranslationLoader:
    """Loads translation files from modular structure"""

    def __init__(self):
        self._i18n_dir = self._get_i18n_dir()

    def _get_i18n_dir(self) -> str:
        """Get the i18n directory path, supporting both dev and packaged environments.

        Returns:
            Path to i18n directory
        """
        if hasattr(sys, '_MEIPASS'):
            return os.path.join(sys._MEIPASS, 'i18n')
        else:
            return os.path.dirname(__file__)

    def load_language(self, lang: str) -> Dict[str, str]:
        """Load all translation files for a specific language.

        Translations are loaded from the modular directory structure:
        ``i18n/<lang>/*.json``.  Each JSON file is merged into a single
        flat dictionary.

        Args:
            lang: Language code ('zh' or 'en')

        Returns:
            Dictionary of translation key-value pairs
        """
        translations = {}
        lang_dir = os.path.join(self._i18n_dir, lang)

        _logger.debug("Loading translations from: %s", lang_dir)

        if not os.path.isdir(lang_dir):
            _logger.warning(
                "Translation directory not found for language '%s': %s",
                lang, lang_dir,
            )
            return translations

        for filename in sorted(os.listdir(lang_dir)):
            if not filename.endswith('.json'):
                continue
            filepath = os.path.join(lang_dir, filename)
            try:
                with open(filepath, 'r', encoding='utf-8') as f:
                    data = json.load(f)
                    translations.update(data)
                    _logger.debug("Loaded %d entries from %s", len(data), filename)
            except Exception as e:
                _logger.error("Failed to load %s: %s", filepath, e)

        _logger.debug("Total loaded for %s: %d entries", lang, len(translations))
        return translations
