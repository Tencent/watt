from types import SimpleNamespace

import pytest

from watt.tools.p4_asset_diff import tool as module


@pytest.mark.parametrize("setting,expected", [
    ("P4PORT=proxy.example:8666\r\n", "proxy.example:8666"),
    ("P4PORT=ssl:broker.example:1666", "ssl:broker.example:1666"),
    ("", "internal:1666"),
    ("P4PORT=proxy:1666\nP4CLIENT=other", ""),
    ("P4PORT=bad port", ""),
])
def test_port_pins_the_workspace_route_not_the_upstream_address(tmp_path, monkeypatch, setting, expected):
    commands = []

    def run(self, arguments, *, tagged=True, allow_failure=False):
        assert str(self.cwd) == str(tmp_path)
        commands.append((arguments, tagged))
        info = f"... clientRoot {tmp_path}\n... clientName audio\n... serverAddress internal:1666\n"
        return SimpleNamespace(stdout=info if arguments == ["info"] else setting, returncode=0)

    monkeypatch.setattr(module.P4Client, "_run", run)
    tool = module.P4AssetDiffTool()
    info = tool._p4_info_from_directory(str(tmp_path))
    assert tool._port_from_p4_info(info) == expected
    assert commands == [(["info"], True), (["set", "-q", "P4PORT"], False)]
