from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from watt.agent.errors import AgentError, ExitCode
from watt.agent.runner import HeadlessToolRunner
from watt.agent.runtime import AgentRuntime
from watt.agent.targeting import TargetResolver


GUID = "{00000000-0000-0000-0000-000000000003}"


@pytest.mark.parametrize("target", [[], "", {"mode": ""}, {"mode": None}, {"mode": "ids", "ids": [GUID, ""]}])
def test_invalid_target_never_becomes_a_selection(target):
    call = Mock()
    resolver = TargetResolver(lambda: SimpleNamespace(call=call))
    with pytest.raises(AgentError) as error:
        resolver.resolve(target)
    assert error.value.exit_code == ExitCode.PARAM_ERROR
    call.assert_not_called()


@pytest.mark.parametrize(("target", "field"), [
    ({"mode": "selection"}, "objects"),
    ({"mode": "project"}, "return"),
    ({"mode": "waql", "query": "$ from type Sound"}, "return"),
])
def test_target_query_distinguishes_empty_matches_from_invalid_response(target, field):
    call = Mock()
    resolver = TargetResolver(lambda: SimpleNamespace(call=call), wwise_version_getter=lambda: "2022.1")
    for rows in ([], [{"id": GUID}]):
        call.return_value = {field: rows}
        assert resolver.resolve(target) == rows

    for invalid in (None, {}, {field: None}, {field: {}}, {field: ["bad row"]}):
        call.return_value = invalid
        with pytest.raises(AgentError) as error:
            resolver.resolve(target)
        assert error.value.exit_code == ExitCode.TOOL_FAILED
        assert error.value.recoverable
        assert target["mode"] in error.value.message


@pytest.mark.parametrize("mode", ["ids", "paths"])
def test_explicit_roots_require_one_response_for_each_identity(mode):
    roots = [{"id": GUID, "path": r"\Actor-Mixer Hierarchy\A"},
             {"id": "{ABCDEF01-0000-0000-0000-000000000001}", "path": r"\Events\B"}]
    query = [row[mode[:-1]].strip("{}").lower() for row in roots]
    target = {"mode": mode, mode: query}
    call = Mock(return_value={"return": list(reversed(roots))})
    resolver = TargetResolver(lambda: SimpleNamespace(call=call))
    assert resolver.resolve(target, return_fields=["name"]) == roots
    assert {"id", mode[:-1]} <= set(call.call_args.kwargs["options"]["return"])
    for rows in ([], roots[:1], roots + roots[:1], [roots[0], roots[0]],
                 [roots[0], {"id": "extra", "path": r"\Other"}],
                 [roots[0], {**roots[1], "id": GUID.lower().strip("{}")}]):
        call.return_value = {"return": rows}
        with pytest.raises(AgentError) as error:
            resolver.resolve(target)
        assert error.value.exit_code == ExitCode.TOOL_FAILED
        if mode == "ids" and len(rows) < 2:
            assert resolver.resolve(target, allow_missing_ids=True) == rows
        else:
            with pytest.raises(AgentError):
                resolver.resolve(target, allow_missing_ids=True)
    call.return_value = {"error": "failed", "return": roots}
    with pytest.raises(AgentError):
        resolver.resolve(target)


def test_streaming_runner_propagates_failed_target_query(tmp_path):
    call = Mock(return_value=None)
    def dispatch(uri, args, **kwargs):
        if args["from"].get("ofType") == ["Project"]:
            return {"return": [{"id": "project", "filePath": str(tmp_path / "test.wproj")}]}
        return call(uri, args, **kwargs)

    runtime = AgentRuntime(artifact_dir=tmp_path)
    runtime.connection_manager = SimpleNamespace(client=SimpleNamespace(call=dispatch), wwise_version_year="2017")
    runtime.manager.update_client(runtime.connection_manager.client)
    params = {"target": {"mode": "ids", "ids": [GUID]}}
    try:
        runner = HeadlessToolRunner(runtime)
        with pytest.raises(AgentError) as error:
            runner.run_tool("check_streaming", params)
        assert error.value.code == "TOOL_FAILED"
        call.return_value = {"return": []}
        result = runner.run_tool("check_streaming", params)
        assert result["success"]
        row, = result["plan"]["coverage"]
        assert (row["guid"], row["reason"]) == (GUID, "object_not_found")
    finally:
        runtime.close()
