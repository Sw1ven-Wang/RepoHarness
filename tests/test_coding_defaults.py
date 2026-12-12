"""Memory 2.1 with the versioned live projection, including real Host receipts."""
import json
import sqlite3

import pytest

from RepoHarness.cli import context_options, dispatch, parser
from RepoHarness.context import groups
from RepoHarness.memory.retrieval import sparse_channels
from RepoHarness.projection_epoch import EpochProjection
from RepoHarness.service import RepoHarness, default_memory_profile
from RepoHarness.util import RepoError, digest
from epoch_helpers import new_app, options, tool
from test_memory_v2_contracts import activate, proposal


def settings(*flags):
    return context_options(parser().parse_args([*flags, "run", "--workspace", ".", "--goal", "test"]))


def test_new_run_defaults_and_explicit_compatibility(tmp_path):
    opts = settings()
    assert opts["memory_profile"].implementation_revision == "2.1"
    assert opts["memory_profile"].mode == "lexical_only"
    assert opts["context_compaction"] == "live-experimental-v2"
    assert opts["live_compact_profile"]["preserve_reasoning"]
    assert opts["live_compact_profile"]["compact_closed_text"]
    assert settings("--memory-v1") == dict(memory_profile=None, context_compaction="legacy", live_compact_profile=None)
    assert settings("--context-compaction", "live-additive")["memory_profile"] is None
    assert settings("--context-compaction", "legacy")["memory_profile"] is not None
    args = parser().parse_args(["resume", "old"])
    assert context_options(args, {}) == settings("--memory-v1")
    path = tmp_path / "custom.json"
    path.write_text('{"mode":"lexical_only","recent_groups":7}')
    assert settings("--memory-profile", str(path))["memory_profile"]["recent_groups"] == 7


def test_preexisting_epoch_profile_has_unchanged_serialization():
    from RepoHarness.live_compact_state import configuration
    old = {"version": 2, "high_watermark": 0.75, "low_watermark": 0.6, "recent_groups": 3,
           "preserve_reasoning": True}
    assert configuration("live-experimental-v2", old) == {
        "mode": "live-experimental-v2", "profile": old, "profile_digest": digest(old)}


async def test_default_run_records_request_and_closes_all_connections(tmp_path, monkeypatch):
    source = tmp_path / "source"
    source.mkdir()
    script = tmp_path / "script.json"
    script.write_text('[{"text":"Ready"}]')
    args = parser().parse_args(["--sandbox", "local", "--state-root", str(tmp_path / "state"),
                                "--script", str(script), "run", "--workspace", str(source), "--goal", "test"])
    original = sqlite3.connect
    opened = []
    def tracked(*args, **kwargs):
        conn = original(*args, **kwargs)
        opened.append(conn)
        return conn
    monkeypatch.setattr(sqlite3, "connect", tracked)
    reports = []
    await dispatch(args, output=reports.append)
    report, = reports
    assert report["state"] == "PARTIAL" and report["budget_used"]["model_calls"] == 1
    assert report["manifest"]["memory_schema_version"] == 2
    assert report["manifest"]["context_compaction"]["mode"] == "live-experimental-v2"
    assert report["memory_cost"]["by_purpose"]["main"]["calls"] == 1
    assert report["memory_cost"]["total_token_budget"] == 500000
    assert report["memory_cost"]["charged_tokens"] == report["memory_cost"]["by_purpose"]["main"]["conservative_reserved_tokens"]
    assert opened
    for conn in opened:
        with pytest.raises(sqlite3.ProgrammingError):
            conn.execute("SELECT 1")


async def test_epoch_injects_real_retrieval_and_pins_only_visible_hits(tmp_path):
    app, run = new_app(tmp_path, memory_profile=default_memory_profile())
    claim = proposal(app, run, "CSV_EMPTY_HEADER diagnostic")
    activate(app, claim)
    later = app.new_task("Explain CSV_EMPTY_HEADER", tmp_path / "source")
    rid = later["id"]
    system, messages, manifest = await app.memory.prepare_context(rid, [])
    hit, = json.loads(messages[0]["content"])["retrieved_evidence"]
    assert hit["id"] == claim.claim_id and hit["grants_edit_authority"] is False
    assert manifest["selected_memory_ids_versions"] == [{"id": claim.claim_id, "version": claim.version}]
    assert manifest["serialized_request_digest"] == digest(app.memory.serialized(system, messages, []))
    assert manifest["budget_breakdown"]["retrieved_memory"] > 0
    _, without, empty = await app.memory.prepare_context(rid, [], memory_policy={"token_budget": 0})
    assert not json.loads(without[0]["content"])["retrieved_evidence"]
    assert not empty["selected_memory_ids_versions"]
    app.memory.repo.revoke(hit["version_digest"])
    assert not app.memory.response_current(manifest)
    app.close()


async def test_epoch_fits_ranked_hits_around_required_work(tmp_path, monkeypatch):
    app, run = new_app(tmp_path, memory_profile=default_memory_profile())
    async def search(*args, **kwargs):
        return [{"id": "huge", "version": 1, "text": "x" * 60000},
                {"id": "small", "version": 2, "text": "short"}], "test-trace"
    monkeypatch.setattr(app.memory, "search", search)
    _, messages, manifest = await app.memory.prepare_context(run["id"], [], policy={"max_tokens": 9000})
    assert manifest["selected_memory_ids_versions"] == [{"id": "small", "version": 2}]
    assert messages[-1]["content"] == run["data"]["goal"]
    b = manifest["budget_breakdown"]
    assert b["estimated_input_total"] + b["safety_margin"] + b["reserved_output"] <= 9000
    app.close()


async def test_active_read_preview_retains_raw_history_and_recoverable_bytes(tmp_path):
    app, run = new_app(tmp_path, memory_profile=default_memory_profile())
    rid = run["id"]
    await tool(app, rid, "big")
    raw = app.store.messages(rid)
    _, messages, manifest = await app.memory.prepare_context(rid, [], policy={"max_tokens": 9500})
    pair = groups(messages)[-1]
    assert pair[0] == raw[-2] and pair[1]["tool_call_id"] == raw[-1]["tool_call_id"]
    preview = json.loads(pair[1]["content"])
    assert preview["preview_only"] and preview["retrieve_with"] == "artifact.read"
    receipt = app.store.read_json(preview["artifact"])
    assert receipt["path"] == "file.py" and "public source line 489" in receipt["content"]
    assert app.store.read_blob(receipt["artifact"]) == (tmp_path / "source/file.py").read_bytes()
    assert app.store.messages(rid) == raw
    app.memory.admission(manifest)
    trace = app.store.get("projection", rid)["live_compact"]
    (app.store.artifact_root / preview["artifact"].split(":")[1]).write_bytes(b"damaged test receipt")
    with pytest.raises(RepoError, match="ARTIFACT_CORRUPTION"):
        EpochProjection(app.store, app.runtime).assert_current(rid, trace)
    app.close()


async def test_new_epoch_can_fit_closed_answers_and_recent_read_previews_together(tmp_path):
    opts = settings()
    app, run = new_app(tmp_path, memory_profile=opts["memory_profile"], live_profile=opts["live_compact_profile"])
    rid = run["id"]
    try:
        for n in range(6):
            if n >= 3:
                await tool(app, rid, n)
            reply = {"role": "assistant", "content": "old answer " * 2300 if n == 0 else f"Reply {n}"}
            if n == 1:
                reply["reasoning_content"] = ""
            app.store.append_message(rid, reply)
            app.runtime.wait_for_user(rid)
            app.submit_turn(rid, str(n), f"Check {n} again")
        raw = app.store.messages(rid)
        _, messages, manifest = await app.memory.prepare_context(rid, [], policy={"max_tokens": 16000})
        trace = app.store.get("projection", rid)["live_compact"]
        assert trace["epoch_generation"] == 1 and trace["bounded_read_artifacts"]
        assert [m for m in messages[1:] if m["role"] == "user"] == [m for m in raw if m["role"] == "user"]
        answers = [m for m in messages if m["role"] == "assistant" and not m.get("tool_calls")]
        assert json.loads(answers[0]["content"])["kind"] == "archived_assistant_text"
        assert answers[1:] == [m for m in raw if m["role"] == "assistant" and not m.get("tool_calls")][1:]
        assert manifest["serialized_request_digest"] and manifest["estimated_input_tokens"] < 16000
        epoch = EpochProjection(app.store, app.runtime)
        assert epoch.restore(rid, trace["projection_epoch_id"]) == raw == app.store.messages(rid)
        full, _ = epoch.replay(rid, epoch.live.snapshot(rid))
        assert [m for g in full for m in g if m["role"] == "tool"] == [m for m in raw if m["role"] == "tool"]
        await app.memory.prepare_context(rid, [], policy={"max_tokens": 16000})
        assert epoch.pointer(rid)["generation"] == 1
    finally:
        app.close()


async def test_epoch_rejects_messages_added_while_retrieving(tmp_path, monkeypatch):
    app, run = new_app(tmp_path, memory_profile=default_memory_profile())
    async def append_during_search(*args, **kwargs):
        app.store.append_message(run["id"], {"role": "user", "content": "Correction!"})
        return [], "trace"
    monkeypatch.setattr(app.memory, "search", append_during_search)
    with pytest.raises(RepoError, match="EPOCH_STALE"):
        await app.memory.prepare_context(run["id"], [])
    app.close()


async def test_one_correction_only_consumes_one_auxiliary_call_across_tool_steps(tmp_path):
    app, run = new_app(tmp_path, memory_profile=default_memory_profile())
    rid = run["id"]
    app.provider.responses = [{"text": '{"claims":[]}', "usage": {"input_tokens": 40, "output_tokens": 5}}] * 4
    try:
        app.store.append_message(rid, {"role": "user", "content": "Remember: keep unit tests."})
        await app.memory.prepare_context(rid, [])
        await app.memory.prepare_context(rid, [])
        for step in range(2):
            await tool(app, rid, step, arguments={"path": "file.py", "lines": 5})
            await app.memory.prepare_context(rid, [])
        assert app.provider.calls == app.runtime.run(rid)["data"]["budget_used"]["model_calls"] == 1
        job, = app.memory.repo.values("memory_jobs")
        assert job["state"] == "DONE" and job["attempts"] == 1
        app.store.append_message(rid, {"role": "user", "content": "更正：同时保留集成测试"})
        await app.memory.prepare_context(rid, [])
        assert app.provider.calls == 2
    finally:
        app.close()


async def test_failed_correction_releases_lease_for_next_user_message(tmp_path):
    app, run = new_app(tmp_path, memory_profile=default_memory_profile())
    rid = run["id"]
    app.provider.responses = [RepoError("OFFLINE_TEST"), {"text": '{"claims":[]}'}]
    try:
        for text in ["Remember: prefer pytest", "Remember: keep fixtures"]:
            app.store.append_message(rid, {"role": "user", "content": text})
            await app.memory.prepare_context(rid, [])
        rejected, = [job for job in app.memory.repo.values("memory_jobs") if job["state"] == "REJECTED"]
        assert not rejected["lease_until"] and rejected["error_code"] == "OFFLINE_TEST"
        assert app.provider.calls == 2
        assert sum(job["state"] == "DONE" for job in app.memory.repo.values("memory_jobs")) == 1
    finally:
        app.close()


@pytest.mark.parametrize("adapter", ["responses", "anthropic"])
async def test_epoch_preserves_native_assistants_and_tool_ids(tmp_path, adapter):
    from RepoHarness.chatgpt_provider import OpenAIResponsesProvider
    from RepoHarness.providers import AnthropicProvider
    from RepoHarness.models import ToolCall
    source = tmp_path / "seed"
    source.mkdir()
    (source / "file.py").write_text("value = 0\n" * 400)
    provider = OpenAIResponsesProvider if adapter == "responses" else AnthropicProvider
    model = provider("offline", client=object())
    opts = settings()
    opts["live_compact_profile"].update(high_watermark=0.2, low_watermark=0.1, recent_groups=1)
    app = RepoHarness(tmp_path / "state", model, "local", **opts)
    rid = app.new_task("Read file", source, conversation=True)["id"]
    for n in range(4):
        call = ToolCall(id=f"c{n}", name="read", arguments={"path": "file.py", "lines": 400})
        blocks = [{"type": "reasoning", "encrypted_content": f"opaque{n}"},
                  {"type": "function_call", "name": "read", "call_id": call.id,
                   "arguments": json.dumps(call.arguments)}]
        if adapter == "anthropic":
            blocks = [{"type": "tool_use", "name": "read", "id": call.id, "input": call.arguments}]
        app.store.append_message(rid, {"role": "assistant", "content": "", "native_blocks": blocks,
                                       "tool_calls": [call.model_dump(exclude_none=True)]})
        req = app.broker.register_call(rid, f"t{n}", call)
        app.broker.append_result(req, await app.broker.submit(req))
        app.runtime.wait_for_user(rid)
        app.submit_turn(rid, str(n), f"Next task {n}")
    raw = app.store.messages(rid)
    system, messages, manifest = await app.memory.prepare_context(rid, [])
    assert manifest["projection_epoch_id"]
    assert [m for m in messages if m["role"] == "assistant"] == [m for m in raw if m["role"] == "assistant"]
    assert [m["tool_call_id"] for m in messages if m["role"] == "tool"] == [f"c{i}" for i in range(4)]
    assert len(str(messages)) < len(str(raw))
    assert manifest["serialized_request_digest"] == digest(model.build_request(system, messages, [])[0])
    assert EpochProjection(app.store, app.runtime).restore(rid, manifest["projection_epoch_id"]) == raw
    app.close()


def test_anthropic_projection_rejects_mismatched_or_signed_blocks():
    from RepoHarness.context import known_anthropic_group
    call = {"id": "abc", "name": "read", "arguments": {"path": "a"}}
    block = {"id": "abc", "type": "tool_use", "name": "read", "input": {"path": "a"}}
    def paired(blocks):
        return known_anthropic_group([{"role": "assistant", "content": "", "tool_calls": [call],
                                       "native_blocks": blocks},
                                      {"role": "tool", "tool_call_id": "abc", "content": "{}"}])
    assert paired([block])
    for invalid in [[dict(block, id="other")], [dict(block, input={"path": "b"})],
                    [{"type": "thinking", "signature": "opaque"}, block]]:
        assert not paired(invalid)


def test_epoch_rejects_new_message_during_projection(tmp_path, monkeypatch):
    app, run = new_app(tmp_path)
    epoch = EpochProjection(app.store, app.runtime)
    original = epoch.replay
    def race(rid, records):
        app.store.append_message(rid, {"role": "user", "content": "Another requirement"})
        return original(rid, records)
    monkeypatch.setattr(epoch, "replay", race)
    with pytest.raises(RepoError, match="EPOCH_STALE"):
        epoch.project(run["id"], [], **options())
    app.close()


def test_report_includes_late_events_and_excludes_other_runs(tmp_path):
    app, run = new_app(tmp_path)
    rid = run["id"]
    with app.store.tx() as c:
        app.store.emit(c, rid, "model.completed", {"usage": {"input_tokens": 11, "output_tokens": 3}})
        c.executemany("INSERT INTO events(event_id,run_id,type,visibility,data,created) VALUES(?,?,'noise','DEV','{}',0)",
                      ((str(i), rid) for i in range(10000)))
        app.store.emit(c, rid, "model.failed", {"usage": {"prompt_tokens": 8, "completion_tokens": 1}})
        app.store.emit(c, "other", "model.completed", {"usage": {"input_tokens": 900}})
    assert app.agent.report(rid)["usage"] == {"usage_available": True, "input_tokens": 19, "output_tokens": 4}
    assert app.store.latest_run_event(rid, ("model.completed", "model.failed"))["type"] == "model.failed"
    app.close()


@pytest.mark.parametrize("partial, inputs, outputs, missing", [
    ({"input_tokens": 11}, 11, 0, "output_tokens"),
    ({"prompt_tokens": 11}, 11, 0, "output_tokens"),
    ({"output_tokens": 7}, 0, 7, "input_tokens"),
    ({"completion_tokens": 7}, 0, 7, "input_tokens"),
    ({"input_tokens": 0, "prompt_tokens": 0}, 0, 0, "output_tokens"),
])
def test_partial_usage_is_visible_but_does_not_settle(tmp_path, capsys, partial, inputs, outputs, missing):
    from types import SimpleNamespace
    from RepoHarness.tui import Terminal
    app, run = new_app(tmp_path, memory_profile=default_memory_profile())
    rid = run["id"]
    try:
        rows = [partial, {"input_tokens": 1, "output_tokens": False},
                {"output_tokens": 2, "completion_tokens": 3}, {"prompt_tokens": -1},
                {"prompt_tokens": 4, "completion_tokens": 5}]
        for index, usage in enumerate(rows):
            key = app.memory.repo.reserve(rid, "main", 120, 30, 8, 1000)
            app.memory.repo.settle(key, usage, 0)
            with app.store.tx() as c:
                app.store.emit(c, rid, "model.completed", {"usage": usage})
            if index == 0:
                first = app.agent.report(rid)
                assert first["usage"] == {
                    "input_tokens": inputs, "output_tokens": outputs,
                    "usage_available": False, "usage_complete": False, "unreported": [missing]}
                Terminal.report(SimpleNamespace(accent=str), first)
                expected = f"输入 {inputs}  输出 未报告" if missing == "output_tokens" else f"输入 未报告  输出 {outputs}"
                assert "Token（部分上报）· " + expected in capsys.readouterr().out
        report = app.agent.report(rid)
        assert report["usage"] == {"input_tokens": inputs + 4, "output_tokens": outputs + 5,
                                  "usage_available": True, "usage_complete": False}
        cost = report["memory_cost"]
        assert cost["known_total_tokens"] == 9 and cost["charged_tokens"] == 609
        assert not cost["usage_complete"]
    finally:
        app.close()


def test_report_flags_missing_usage_alongside_a_complete_pair(tmp_path):
    app, run = new_app(tmp_path)
    try:
        with app.store.tx() as c:
            app.store.emit(c, run["id"], "model.completed", {})
            app.store.emit(c, run["id"], "model.completed", {"usage": {"input_tokens": 0, "output_tokens": 7}})
        assert app.agent.report(run["id"])["usage"] == {
            "input_tokens": 0, "output_tokens": 7, "usage_available": True, "usage_complete": False}
    finally:
        app.close()


def test_malformed_usage_preserves_reserves_and_report_totals(tmp_path):
    app, run = new_app(tmp_path, memory_profile=default_memory_profile())
    rid = run["id"]
    rows = [{"input_tokens": -1, "output_tokens": 2},
            {"input_tokens": True, "output_tokens": 1},
            {"input_tokens": "40", "output_tokens": 3},
            {"input_tokens": 4, "prompt_tokens": 14, "completion_tokens": 1},
            {"input_tokens": 50}]
    try:
        for usage in rows:
            key = app.memory.repo.reserve(rid, "main", 120, 30, 8, 1000)
            app.memory.repo.settle(key, usage, 0)
            with app.store.tx() as c:
                app.store.emit(c, rid, "model.completed", {"usage": usage})
        result = app.agent.report(rid)
        cost = result["memory_cost"]
        assert cost["charged_tokens"] == 150 * len(rows) and cost["known_total_tokens"] == 0
        assert cost["by_purpose"]["main"]["unknown_usage_calls"] == len(rows)
        assert not result["usage"]["usage_available"]
        with pytest.raises(RepoError, match="MEMORY_TOKEN_BUDGET"):
            app.memory.repo.reserve(rid, "main", 220, 31, 8, 1000)
    finally:
        app.close()


def test_sparse_ranking_counts_each_document_once_per_term():
    items = {"z": {"text": "CSV_A parser"}, "a": {"text": "CSV_A parser"},
             "b": {"text": "parser"}, "c": {"text": "unrelated"}}
    channels = sparse_channels(items, "CSV_A parser parser")
    assert channels == {"exact": ["z", "a"], "bm25": ["a", "z", "b"]}
    assert sparse_channels({}, "empty") == {"exact": [], "bm25": []}
