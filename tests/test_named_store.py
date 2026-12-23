import json

from watt.core.named_store import NamedStore


def _store(path, *, list_key=None):
    return NamedStore(
        path,
        to_dict=lambda item: dict(item),
        from_dict=lambda data: dict(data),
        name_of=lambda item: item["name"],
        list_key=list_key,
    )


def test_named_store_put_get_delete_roundtrip_json_list(tmp_path):
    path = tmp_path / "items.json"
    store = _store(path)
    store.put({"name": "alpha", "value": 1})
    store.put({"name": "beta", "value": 2})

    raw = json.loads(path.read_text(encoding="utf-8"))
    assert isinstance(raw, list)
    assert [item["name"] for item in raw] == ["alpha", "beta"]

    loaded = _store(path)
    assert loaded.names() == ["alpha", "beta"]
    assert loaded.get("alpha")["value"] == 1
    assert [item["name"] for item in loaded.all()] == ["alpha", "beta"]

    loaded.delete("alpha")
    assert _store(path).get("alpha") is None
    assert _store(path).names() == ["beta"]


def test_named_store_list_key_wraps_object(tmp_path):
    path = tmp_path / "property_snapshots.json"
    store = _store(path, list_key="snapshots")
    store.put({"name": "Gun", "value": -6})

    raw = json.loads(path.read_text(encoding="utf-8"))
    assert list(raw.keys()) == ["snapshots"]
    assert raw["snapshots"] == [{"name": "Gun", "value": -6}]

    loaded = _store(path, list_key="snapshots")
    assert loaded.get("Gun")["value"] == -6


def test_named_store_put_overwrites_same_name(tmp_path):
    path = tmp_path / "items.json"
    store = _store(path)
    store.put({"name": "alpha", "value": 1})
    store.put({"name": "alpha", "value": 9})
    assert store.get("alpha")["value"] == 9
    assert store.names() == ["alpha"]


def test_named_store_missing_or_corrupt_file_is_empty(tmp_path):
    missing = _store(tmp_path / "missing.json")
    assert missing.names() == []
    assert missing.all() == []

    corrupt = tmp_path / "corrupt.json"
    corrupt.write_text("{not json", encoding="utf-8")
    loaded = _store(corrupt)
    assert loaded.all() == []
