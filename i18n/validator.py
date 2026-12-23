"""Translation Validator

Checks translation completeness and detects missing translations.
"""
import json
import logging
import ast
from collections import defaultdict
from pathlib import Path
from typing import Dict, List, Set, Tuple

log = logging.getLogger(__name__)


class TranslationValidator:
    """Validates translation completeness across framework and per-tool resources"""

    TOOL_KEY_PREFIXES = (
        "tool.",
        "add_note_",
        "auto_group_sfx_",
        "check_bus_",
        "check_concurrency_",
        "check_loudness_",
        "check_mono_",
        "check_positioning_",
        "check_streaming_",
        "check_volume_",
        "clean_redundant_",
        "export_list_",
        "file_drop_detect_",
        "find_bank_",
        "property_copy_",
        "scan_unreferenced_",
        "sound_position_preview_",
    )

    @staticmethod
    def validate(zh_translations: Dict[str, str],
                 en_translations: Dict[str, str]) -> Tuple[bool, List[str]]:
        """Validate that zh and en translations have matching keys.

        Args:
            zh_translations: Chinese translation dictionary
            en_translations: English translation dictionary

        Returns:
            Tuple of (is_valid, list_of_issues)
        """
        zh_keys = set(zh_translations.keys())
        en_keys = set(en_translations.keys())

        issues = []

        # Check for missing translations in English
        missing_in_en = zh_keys - en_keys
        if missing_in_en:
            issues.append(f"Missing {len(missing_in_en)} keys in English translations:")
            for key in sorted(missing_in_en)[:10]:  # Show first 10
                issues.append(f"  - {key}")
            if len(missing_in_en) > 10:
                issues.append(f"  ... and {len(missing_in_en) - 10} more")

        # Check for missing translations in Chinese
        missing_in_zh = en_keys - zh_keys
        if missing_in_zh:
            issues.append(f"Missing {len(missing_in_zh)} keys in Chinese translations:")
            for key in sorted(missing_in_zh)[:10]:
                issues.append(f"  - {key}")
            if len(missing_in_zh) > 10:
                issues.append(f"  ... and {len(missing_in_zh) - 10} more")

        is_valid = len(issues) == 0

        if is_valid:
            log.info("Validation passed: %d keys in both languages", len(zh_keys))
        else:
            log.warning("Validation failed: %d issues found", len(issues))
            for issue in issues:
                log.warning("  %s", issue)

        return is_valid, issues

    @staticmethod
    def find_empty_values(translations: Dict[str, str], lang: str) -> List[str]:
        """Find keys with empty translation values.

        Args:
            translations: Translation dictionary
            lang: Language name for reporting

        Returns:
            List of keys with empty values
        """
        empty_keys = [key for key, value in translations.items() if not value or not value.strip()]

        if empty_keys:
            log.warning("Found %d empty values in %s:", len(empty_keys), lang)
            for key in empty_keys[:10]:
                log.warning("  - %s", key)
            if len(empty_keys) > 10:
                log.warning("  ... and %d more", len(empty_keys) - 10)

        return empty_keys

    @staticmethod
    def _project_root() -> Path:
        return Path(__file__).resolve().parents[1]

    @staticmethod
    def _load_json(path: Path) -> Dict[str, str]:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}

    @classmethod
    def _iter_translation_files(cls, lang: str) -> List[Path]:
        """Return framework and tool-local translation files for a language."""
        root = cls._project_root()
        files = sorted((root / "i18n" / lang).glob("*.json"))
        files.extend(sorted((root / "tools").glob(f"*/i18n/{lang}.json")))
        return files

    @classmethod
    def find_duplicate_keys(cls, lang: str) -> Dict[str, List[str]]:
        """Find duplicate keys across framework and tool-local translation files."""
        root = cls._project_root()
        locations: Dict[str, List[str]] = defaultdict(list)

        for path in cls._iter_translation_files(lang):
            data = cls._load_json(path)
            for key in data:
                locations[key].append(str(path.relative_to(root)).replace("\\", "/"))

        return {
            key: refs
            for key, refs in sorted(locations.items())
            if len(refs) > 1
        }

    @classmethod
    def validate_unique_keys(cls) -> Tuple[bool, List[str]]:
        """Validate that every i18n key has exactly one owner per language."""
        issues: List[str] = []

        for lang in ("zh", "en"):
            duplicates = cls.find_duplicate_keys(lang)
            if not duplicates:
                continue
            issues.append(f"Duplicate {lang} translation keys: {len(duplicates)}")
            for key, refs in list(duplicates.items())[:20]:
                issues.append(f"  - {key}: {', '.join(refs)}")
            if len(duplicates) > 20:
                issues.append(f"  ... and {len(duplicates) - 20} more")

        return len(issues) == 0, issues

    @classmethod
    def validate_tool_framework_overlap(cls) -> Tuple[bool, List[str]]:
        """Validate that tool-local files do not redeclare framework keys."""
        root = cls._project_root()
        issues: List[str] = []

        for lang in ("zh", "en"):
            framework_keys: Set[str] = set()
            for path in sorted((root / "i18n" / lang).glob("*.json")):
                framework_keys.update(cls._load_json(path).keys())

            overlaps: List[str] = []
            for path in sorted((root / "tools").glob(f"*/i18n/{lang}.json")):
                data = cls._load_json(path)
                for key in sorted(set(data) & framework_keys):
                    overlaps.append(f"{path.relative_to(root).as_posix()}: {key}")

            if overlaps:
                issues.append(f"Tool-local files redeclare {len(overlaps)} {lang} framework keys:")
                issues.extend(f"  - {item}" for item in overlaps[:20])
                if len(overlaps) > 20:
                    issues.append(f"  ... and {len(overlaps) - 20} more")

        return len(issues) == 0, issues

    @classmethod
    def _all_translation_keys(cls) -> Set[str]:
        """Return the union of all framework and tool-local keys."""
        keys: Set[str] = set()
        for lang in ("zh", "en"):
            for path in cls._iter_translation_files(lang):
                keys.update(cls._load_json(path).keys())
        return keys

    @classmethod
    def validate_literal_references(cls) -> Tuple[bool, List[str]]:
        """Validate literal t('key') style references in Python sources."""
        root = cls._project_root()
        keys = cls._all_translation_keys()
        sources = list(root.glob("*.py"))
        for folder in ("tools", "ui", "core", "i18n"):
            sources.extend((root / folder).rglob("*.py"))

        missing: List[str] = []
        seen: Set[Tuple[str, int, str]] = set()
        for path in sources:
            if "__pycache__" in path.parts or path == Path(__file__).resolve():
                continue
            tree = ast.parse(path.read_text(encoding="utf-8-sig"), filename=str(path))
            for call in ast.walk(tree):
                if not isinstance(call, ast.Call) or not call.args:
                    continue
                name = call.func
                if not ((isinstance(name, ast.Name) and name.id == "t") or
                        (isinstance(name, ast.Attribute) and name.attr in {"t", "translator"})):
                    continue
                arg = call.args[0]
                # A dynamic key such as t("rule_" + name) has no literal key "rule_".
                if not isinstance(arg, ast.Constant) or not isinstance(arg.value, str):
                    continue
                key = arg.value
                item = (path.relative_to(root).as_posix(), call.lineno, key)
                if key not in keys and item not in seen:
                    seen.add(item)
                    missing.append(f"{item[0]}:{item[1]} {item[2]}")

        if not missing:
            return True, []

        issues = [f"Missing literal translation references: {len(missing)}"]
        issues.extend(f"  - {item}" for item in missing[:30])
        if len(missing) > 30:
            issues.append(f"  ... and {len(missing) - 30} more")
        return False, issues

    @classmethod
    def load_tool_translations(cls, lang: str) -> Dict[str, Dict[str, str]]:
        """Load per-tool translations grouped by tool id."""
        tools_dir = cls._project_root() / "tools"
        result: Dict[str, Dict[str, str]] = {}

        if not tools_dir.is_dir():
            return result

        for tool_dir in sorted(tools_dir.iterdir()):
            if not tool_dir.is_dir() or tool_dir.name.startswith("_"):
                continue
            lang_file = tool_dir / "i18n" / f"{lang}.json"
            if lang_file.is_file():
                result[tool_dir.name] = cls._load_json(lang_file)

        return result

    @classmethod
    def validate_tool_translations(cls) -> Tuple[bool, List[str], Dict[str, int]]:
        """Validate zh/en key parity for every tool-local i18n directory."""
        zh_tools = cls.load_tool_translations("zh")
        en_tools = cls.load_tool_translations("en")
        tool_ids = sorted(set(zh_tools) | set(en_tools))
        issues: List[str] = []
        stats: Dict[str, int] = {}

        for tool_id in tool_ids:
            zh_data = zh_tools.get(tool_id, {})
            en_data = en_tools.get(tool_id, {})
            stats[tool_id] = len(set(zh_data) | set(en_data))
            is_valid, tool_issues = cls.validate(zh_data, en_data)
            if not is_valid:
                issues.append(f"Tool '{tool_id}' translation mismatch:")
                issues.extend(f"  {issue}" for issue in tool_issues)

            empty_zh = cls.find_empty_values(zh_data, f"{tool_id}/zh")
            empty_en = cls.find_empty_values(en_data, f"{tool_id}/en")
            if empty_zh:
                issues.append(f"Tool '{tool_id}' has {len(empty_zh)} empty Chinese values")
            if empty_en:
                issues.append(f"Tool '{tool_id}' has {len(empty_en)} empty English values")

        return len(issues) == 0, issues, stats

    @classmethod
    def find_tool_keys_in_framework(cls, translations: Dict[str, str]) -> List[str]:
        """Find tool-owned keys that still live in framework translation files."""
        return sorted(
            key for key in translations
            if key.startswith(cls.TOOL_KEY_PREFIXES)
        )

    @classmethod
    def generate_report(cls,
                        zh_translations: Dict[str, str],
                        en_translations: Dict[str, str]) -> str:
        """Generate a detailed validation report.

        Args:
            zh_translations: Chinese framework translation dictionary
            en_translations: English framework translation dictionary

        Returns:
            Formatted report string
        """
        report_lines = []
        report_lines.append("=" * 60)
        report_lines.append("Translation Validation Report")
        report_lines.append("=" * 60)
        report_lines.append(f"Framework Chinese keys: {len(zh_translations)}")
        report_lines.append(f"Framework English keys: {len(en_translations)}")
        report_lines.append("")

        is_valid, issues = cls.validate(zh_translations, en_translations)

        if is_valid:
            report_lines.append("[OK] Framework translations are complete!")
        else:
            report_lines.append("[FAIL] Framework translation issues found:")
            report_lines.append("")
            for issue in issues:
                report_lines.append(issue)

        report_lines.append("")
        report_lines.append("Checking framework empty values...")
        report_lines.append("")

        empty_zh = cls.find_empty_values(zh_translations, "framework Chinese")
        empty_en = cls.find_empty_values(en_translations, "framework English")

        if not empty_zh and not empty_en:
            report_lines.append("[OK] No framework empty values found")

        framework_tool_keys = sorted(
            set(cls.find_tool_keys_in_framework(zh_translations))
            | set(cls.find_tool_keys_in_framework(en_translations))
        )
        report_lines.append("")
        if framework_tool_keys:
            report_lines.append("[FAIL] Tool-owned keys found in framework translations:")
            for key in framework_tool_keys[:30]:
                report_lines.append(f"  - {key}")
            if len(framework_tool_keys) > 30:
                report_lines.append(f"  ... and {len(framework_tool_keys) - 30} more")
        else:
            report_lines.append("[OK] Framework translations contain no tool-owned keys")

        tools_valid, tool_issues, tool_stats = cls.validate_tool_translations()
        report_lines.append("")
        report_lines.append(f"Tool i18n modules: {len(tool_stats)}")
        report_lines.append(f"Tool-local keys: {sum(tool_stats.values())}")
        if tools_valid:
            report_lines.append("[OK] Tool translations are complete!")
        else:
            report_lines.append("[FAIL] Tool translation issues found:")
            report_lines.extend(tool_issues)

        unique_valid, unique_issues = cls.validate_unique_keys()
        report_lines.append("")
        if unique_valid:
            report_lines.append("[OK] Translation keys are globally unique")
        else:
            report_lines.append("[FAIL] Duplicate translation keys found:")
            report_lines.extend(unique_issues)

        overlap_valid, overlap_issues = cls.validate_tool_framework_overlap()
        report_lines.append("")
        if overlap_valid:
            report_lines.append("[OK] Tool-local translations do not redeclare framework keys")
        else:
            report_lines.append("[FAIL] Tool-local translations redeclare framework keys:")
            report_lines.extend(overlap_issues)

        refs_valid, refs_issues = cls.validate_literal_references()
        report_lines.append("")
        if refs_valid:
            report_lines.append("[OK] Literal translation references are resolvable")
        else:
            report_lines.append("[FAIL] Missing literal translation references found:")
            report_lines.extend(refs_issues)

        report_lines.append("=" * 60)

        return "\n".join(report_lines)


def main() -> int:
    """Run translation validation from the command line."""
    try:
        from watt.i18n.loader import TranslationLoader
    except ImportError:
        from .loader import TranslationLoader

    loader = TranslationLoader()
    zh_translations = loader.load_language("zh")
    en_translations = loader.load_language("en")
    report = TranslationValidator.generate_report(zh_translations, en_translations)
    print(report)

    has_failures = "[FAIL]" in report
    return 1 if has_failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
