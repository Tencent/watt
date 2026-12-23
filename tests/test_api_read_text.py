from watt.webui.api import ShellApi


def test_read_text_file_utf8(tmp_path):
    path = tmp_path / "note.txt"
    path.write_text("hello watt", encoding="utf-8")
    result = ShellApi().read_text_file(str(path))
    assert result["ok"] is True
    assert result["path"] == str(path)
    assert result["content"] == "hello watt"


def test_read_text_file_utf8_sig_strips_bom(tmp_path):
    path = tmp_path / "bom.csv"
    path.write_text("a,b", encoding="utf-8-sig")
    result = ShellApi().read_text_file(str(path))
    assert result["ok"] is True
    assert result["content"] == "a,b"
    assert not result["content"].startswith("\ufeff")


def test_read_text_file_rejects_directory(tmp_path):
    result = ShellApi().read_text_file(str(tmp_path))
    assert result["ok"] is False
    assert result["error"] == "not a file"


def test_read_text_file_rejects_missing(tmp_path):
    result = ShellApi().read_text_file(str(tmp_path / "missing.txt"))
    assert result["ok"] is False
    assert result["error"] == "not a file"


def test_read_text_file_rejects_empty_path():
    result = ShellApi().read_text_file("  ")
    assert result["ok"] is False
    assert result["error"] == "not a file"


def test_read_text_file_rejects_non_utf8(tmp_path):
    path = tmp_path / "binary.bin"
    path.write_bytes(b"\xff\xfe\x00\x01")
    result = ShellApi().read_text_file(str(path))
    assert result["ok"] is False
    assert result["error"] == "not utf-8 text"
