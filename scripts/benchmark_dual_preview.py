"""Compare read-only previews on explicit Sound IDs in the same saved 2017 project."""
import argparse
from collections import Counter
import json
import math
from pathlib import Path
from statistics import median
import sys
from time import perf_counter
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from watt.agent.runner import HeadlessToolRunner
from watt.agent.runtime import AgentRuntime
from watt.tools.wwu_request import canonical_guid


def normalize(plan, ids):
    if plan.get("truncated"):
        raise ValueError("Incomplete preview")
    coverage = {}
    for row in plan["coverage"]:
        guid = canonical_guid(row["guid"])
        if guid in coverage:
            raise ValueError(f"Duplicate coverage: {guid}")
        coverage[guid] = (row["status"], row.get("reason", ""))
    if set(coverage) != set(ids):
        raise ValueError("Missing or unexpected Sound")
    changes = {}
    for row in plan["changes"]:
        key = canonical_guid(row["guid"]), row["property"]
        if key[0] not in coverage or key in changes or coverage[key[0]][0] == "skipped":
            raise ValueError(f"Unexpected, skipped or duplicate change: {key}")
        changes[key] = (row["old_value"], row["target_value"])
    return coverage, changes


def same_value(a, b):
    # Wwise exposes single-precision floats. Never coerce a flag to a number.
    if type(a) in (int, float) and type(b) in (int, float):
        return math.isclose(a, b, abs_tol=1e-5, rel_tol=0)
    return type(a) is type(b) and a == b


def compare(live, saved):
    a, x = live
    b, y = saved
    skipped = {key for key in a if "skipped" in (a[key][0], b[key][0])}
    delta = [key for key in sorted(x.keys() | y.keys()) if key[0] not in skipped
             and (key not in x or key not in y or not all(map(same_value, x[key], y[key])))]
    statuses = [key for key in a if key not in skipped and a[key][0] != b[key][0]]
    return {
        "comparable": len(a) - len(skipped), "skipped": len(skipped),
        "skip_reasons": dict(Counter(a[g][1] or b[g][1] for g in skipped)),
        "comparable_changes": sum(key[0] not in skipped for key in x),
        "status_differences": len(statuses), "change_differences": len(delta),
        "examples": [{"key": k, "waapi": x.get(k), "wwu": y.get(k)} for k in delta[:10]],
    }


def benchmark(runtime, project, ids, tool, repetitions):
    runner = HeadlessToolRunner(runtime)
    client = runtime.get_client()
    options = ({"threshold": 0.5, "check_zerolatency": True} if tool == "check_streaming"
               else {"check_selected": True, "check_children": False})
    runs, plans = [], {}

    def check_project():
        row, = client.call("ak.wwise.core.object.get", {"from": {"ofType": ["Project"]}},
                           options={"return": ["id", "filePath"]})["return"]
        if Path(row["filePath"]).resolve() != project or not row["id"]:
            raise ValueError("Connected project differs from the requested saved project")
        return row["id"]

    original = check_project()
    for i in range(repetitions + 1):
        for backend in ("waapi", "wwu"):
            offline = backend == "wwu"
            params = {"target": {"mode": "ids", "ids": ids}, "output": {"all": True},
                      "behavior": {"backend": backend, "dry_run": True, "apply_fix": False},
                      "tool_params": {**options, **({"project_file": str(project)} if offline else {})}}
            counts = Counter()
            call = client.call

            def read(uri, *args, **kwargs):
                if offline or uri != "ak.wwise.core.object.get":
                    raise RuntimeError(f"Unexpected WAAPI request: {uri}")
                counts[uri] += 1
                return call(uri, *args, **kwargs)

            with patch.object(client, "call", read):
                start = perf_counter()
                result = runner.run_tool(tool, params)
                elapsed = perf_counter() - start
            if not result["success"] or not result["dry_run"] or check_project() != original:
                raise RuntimeError(result["message"])
            now = normalize(result["plan"], ids)
            if backend in plans and now != plans[backend]:
                raise ValueError("Preview changed between iterations")
            plans[backend] = now
            runs.append(dict(backend=backend, round=i, ms=round(elapsed * 1000, 2),
                             calls=sum(counts.values()), changes=len(now[1])))
    return dict(tool=tool, targets=len(ids), runs=runs, comparison=compare(plans["waapi"], plans["wwu"]),
                median_ms={key: median(r["ms"] for r in runs if r["backend"] == key and r["round"])
                           for key in plans})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path)
    parser.add_argument("ids", type=Path, help="JSON array of GUIDs")
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--tool", choices=("check_streaming", "check_volume"), required=True)
    parser.add_argument("--rounds", type=int, default=3)
    args = parser.parse_args()
    ids = [canonical_guid(value) for value in json.loads(args.ids.read_text(encoding="utf-8-sig"))]
    if not ids or len(set(ids)) != len(ids) or args.rounds < 1 or not 1 <= args.port <= 65535:
        parser.error("Use a nonempty list of unique Sound IDs, a valid port and positive round count")
    runtime = AgentRuntime(connect_waapi=False, auto_export=False)
    try:
        runtime._ensure_connection_manager().set_preferred_port(args.port)
        if not runtime.connect_waapi():
            raise RuntimeError("Cannot connect to requested instance")
        report = benchmark(runtime, args.project.resolve(strict=True), ids, args.tool, args.rounds)
        print(json.dumps(report, indent=2))
        check = report["comparison"]
        return int(bool(check["change_differences"] or check["status_differences"] or check["skipped"]))
    finally:
        runtime.close()


if __name__ == "__main__":
    sys.exit(main())
