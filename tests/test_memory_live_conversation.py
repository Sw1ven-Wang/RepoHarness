"""End-to-end, offline test of the coding defaults. Usage numbers are synthetic."""
import json

from RepoHarness.cli import context_options, parser
from RepoHarness.context import groups
from RepoHarness.models import Assistant, Budget, ToolCall
from RepoHarness.providers import ScriptedProvider
from RepoHarness.service import RepoHarness


async def test_twenty_turns_with_reads_restart_and_budgeted_replay(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    (source / "file.py").write_bytes("".join(
        f"# file TEST long session row {i} stable\n" for i in range(220)
    ).encode())
    requests = []

    def respond(system, messages, tools, i):
        groups(messages)
        assert json.loads(messages[0]["content"])["type"] == "memory_context_data"
        assert [m["content"] for m in messages[1:] if m["role"] == "user"] == requests
        number = len(requests)
        if i % 2 == 0:
            return Assistant(tool_calls=[ToolCall(id=f"test-{number}", name="read",
                             arguments={"path": "file.py", "lines": 500})], stop_reason="tool_calls",
                             usage={"input_tokens": 2200, "output_tokens": 90})
        assert messages[-1]["tool_call_id"] == f"test-{number}"
        return Assistant(text=f"Result {number} verified from source. " + "TEST historical message " * 90,
                         usage={"input_tokens": 3000, "output_tokens": 700})

    def start(args, manifest=None):
        return RepoHarness(tmp_path / "state", ScriptedProvider(handler=respond), "local",
                           **context_options(parser().parse_args(args), manifest))

    app = start(["run", "--workspace", str(source), "--goal", "demo"])
    try:
        for number in range(1, 21):
            requests.append(f"Read the source and check step {number}")
            if number == 1:
                run = app.new_task(requests[-1], source, conversation=True,
                                   budget=Budget(model_calls=40, tool_calls=20, wall_seconds=1800))
                rid = run["id"]
            else:
                if number == 11:
                    assert result["context"]["epoch_generation"] > 0
                    app.close()
                    app = start(["resume", rid], result["manifest"])
                app.submit_turn(rid, f"turn-{number}", requests[-1])
            result = await app.execute(rid)
            assert result["state"] == "WAITING_USER", (number, result["reason"])
            projection = app.store.get("projection", rid)
            b = projection["manifest"]["budget_breakdown"]
            assert b["estimated_input_total"] + b["reserved_output"] + b["safety_margin"] <= 24000
        trace = projection["live_compact"]
        assert trace["provider_view_tokens"] < trace["raw_history_tokens"]
        assert result["budget_used"]["model_calls"] == 40
        assert result["memory_cost"]["charged_tokens"] == 20 * (2200 + 90 + 3000 + 700)
        raw = app.store.messages(rid)
        assert len(raw) == 80
        assert [m["content"] for m in raw if m["role"] == "user"] == requests
        reads = [m for m in raw if m["role"] == "tool"]
        assert len(reads) == 20 and all("row 219" in m["content"] for m in reads)
    finally:
        app.close()
