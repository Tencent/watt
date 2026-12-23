from watt.i18n.validator import TranslationValidator


def test_translation_reference_check_distinguishes_keys_from_expressions(tmp_path, monkeypatch):
    validator = TranslationValidator
    monkeypatch.setattr(validator, "_project_root", lambda: tmp_path)
    monkeypatch.setattr(validator, "_all_translation_keys", lambda: {"ok", "rule_sound"})
    sample = tmp_path / "tool.py"
    sample.write_text(
        'self.t("ok")\nself.t("rule_" + token)\n# t("comment")\n'
        'self._context.translator("missing")\nt("not_" "here")\n', encoding="utf-8",
    )
    valid, issues = validator.validate_literal_references()
    assert not valid
    assert issues[0].endswith("2")
    assert {msg.split()[-1] for msg in issues[1:]} == {"missing", "not_here"}


def test_bilingual_resources_do_not_override_each_other():
    assert TranslationValidator.validate_tool_translations()[0]
    assert TranslationValidator.validate_unique_keys()[0]
    assert TranslationValidator.validate_tool_framework_overlap()[0]
    assert TranslationValidator.validate_literal_references()[0]
