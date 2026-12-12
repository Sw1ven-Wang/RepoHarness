import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from RepoHarness.providers import OpenAIProvider
from RepoHarness.storage import Store
from RepoHarness.util import RepoError
from RepoHarness.workspace import Workspace
from scripts.codex_subscription_smoke import parse_response


def test_diff_shows_empty_files_mode_binary_and_unterminated_lines(tmp_path, monkeypatch):
    folder = tmp_path / "source"
    folder.mkdir()
    ws = Workspace(folder, Store(tmp_path / "state"))
    (folder / "deleted").touch()
    (folder / "unchanged").write_bytes(b"stable")
    (folder / "text").write_bytes(b"old")
    (folder / "mode").write_bytes(b"unchanged contents")
    manifest = ws.manifest()
    manifest["files"]["mode"]["executable"] = not manifest["files"]["mode"]["executable"]
    baseline = ws.store.json_blob(manifest)
    (folder / "deleted").unlink()
    (folder / "created").touch()
    (folder / "text").write_bytes(b"new")
    (folder / "image").write_bytes(b"\x00\xff")
    original = ws.store.read_blob
    reads = []
    def log(key):
        reads.append(key)
        return original(key)
    monkeypatch.setattr(ws.store, "read_blob", log)
    patch_text = ws.diff(baseline)
    assert "deleted file: deleted" in patch_text and "new file: created" in patch_text
    assert "mode changed: mode" in patch_text and "Binary file changed: image" in patch_text
    assert "-old\n\\ No newline at end of file\n+new\n" in patch_text
    for name in ("mode", "unchanged"):
        assert reads.count(manifest["files"][name]["blob"]) == 1  # only the manifest verification


def test_diff_view_page_boundaries_match_full_output(tmp_path):
    folder = tmp_path / "source"
    folder.mkdir()
    ws = Workspace(folder, Store(tmp_path / "state"))
    baseline = ws.snapshot()
    for name in ("a", "b", "c"):
        (folder / name).write_bytes(("中文\n" * 15 + name).encode())
    (folder / "d").write_bytes(b"\xff")
    full = ws.diff_view(baseline)["diff"]
    offset, pages = 0, []
    while offset is not None:
        page = ws.diff_view(baseline, offset=offset, length=43)
        assert page["files"][-1]["text_diff"] == "BINARY_OR_ENCODING_METADATA_ONLY"
        pages.append(page["diff"])
        offset = page["next_offset"]
    assert "".join(pages) == full
    assert ws.diff_view(baseline, length=len(full))["next_offset"] is None
    assert not ws.diff_view(baseline, offset=len(full)+1)["diff"]


async def test_chat_stream_records_connection_recovery():
    import httpx
    from openai import APIConnectionError
    async def stream():
        delta = SimpleNamespace(content="OK", tool_calls=[])
        yield SimpleNamespace(choices=[SimpleNamespace(delta=delta, finish_reason="stop")])
    failed = APIConnectionError(request=httpx.Request("POST", "https://example.org"))
    create = AsyncMock(side_effect=[failed, stream()])
    provider = OpenAIProvider("test", client=SimpleNamespace(chat=SimpleNamespace(
        completions=SimpleNamespace(create=create))))
    provider.interactive_reconnect = True
    with patch("asyncio.sleep"):
        reply = await provider.complete("test", [], [])
    assert reply.text == "OK"
    assert provider.last_response_info["connection_retries"] == 1


def test_codex_smoke_uses_only_completed_final_message():
    message = {"type": "item.completed", "item": {"type": "agent_message", "phase": "final_answer",
               "text": json.dumps({"content": "def answer(): return 42"})}}
    done = {"type": "turn.completed", "usage": {"input_tokens": 123, "output_tokens": 9}}
    notice = {"type": "item.completed", "item": {"type": "error", "message": "reconnected"}}
    def parse(*events):
        return parse_response("\n".join(json.dumps(e) for e in events))
    code, usage = parse(notice, message, done)
    assert code == "def answer(): return 42" and usage == done["usage"]
    for events in ([message], [message, {"type": "turn.failed"}, done], [message, message, done],
                   [{"type": "item.completed", "item": {"type": "command_execution"}}, message, done],
                   [message, {"type": "turn.completed"}]):
        with pytest.raises(RepoError):
            parse(*events)
