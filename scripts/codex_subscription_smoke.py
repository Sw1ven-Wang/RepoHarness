"""Opt-in Codex CLI subscription check with a fixed RepoHarness Docker task."""
import argparse
import asyncio
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

from RepoHarness.models import Assistant, Budget, Contract, ToolCall
from RepoHarness.service import RepoHarness, DEFAULT_COMPACTION, default_memory_profile, default_compact_profile
from RepoHarness.util import RepoError


GOAL = "Create main.py with a Python function answer() returning the integer 42."
SCHEMA = {
    "type": "object",
    "properties": {"content": {"type": "string"}},
    "required": ["content"],
    "additionalProperties": False,
}


def generate(folder):
    """Send only the public exercise. All login state stays with the CLI."""
    cli = shutil.which("codex")
    if not cli:
        raise RepoError("CODEX_CLI_MISSING")
    env = os.environ.copy()
    for key in ("CODEX_API_KEY", "OPENAI_API_KEY", "OPENAI_BASE_URL"):
        env.pop(key, None)
    options = dict(cwd=folder, env=env, capture_output=True, encoding="utf-8")
    login = subprocess.run([cli, "login", "status"], timeout=15, **options)
    if login.returncode or "Logged in using ChatGPT" not in login.stdout + login.stderr:
        raise RepoError("CODEX_CHATGPT_LOGIN_REQUIRED")
    (folder / "schema.json").write_text(json.dumps(SCHEMA), encoding="utf-8")
    result = subprocess.run(
        [cli, "exec", "--ephemeral", "--ignore-user-config", "--skip-git-repo-check",
         "--disable", "shell_tool", "--sandbox", "read-only", "--output-schema", "schema.json",
         "--json", "-"],
        input="A text-only exercise. Do not use tools or write files. Provide the complete Python "
              "source in the content property for this exercise: " + GOAL,
        timeout=120, **options,
    )
    if result.returncode:
        raise RepoError("CODEX_EXEC_FAILED")
    return parse_response(result.stdout)


def parse_response(transcript):
    events = [json.loads(line) for line in transcript.splitlines() if line.strip()]
    if (not events or events[-1].get("type") != "turn.completed"
            or any(event.get("type") == "turn.failed" for event in events)):
        raise RepoError("CODEX_INCOMPLETE_TURN")
    items = [e["item"] for e in events if e.get("type") == "item.completed"]
    # The CLI can reconnect and emit error notices before a completed turn.
    messages = [item["text"] for item in items
                if item["type"] == "agent_message" and item.get("phase") in (None, "final_answer")]
    if (len(messages) != 1 or not items or items[-1]["type"] != "agent_message"
            or any(item["type"] not in {"agent_message", "reasoning", "error"} for item in items)):
        raise RepoError("CODEX_UNEXPECTED_ITEMS")
    usage = events[-1].get("usage") or {}
    if not usage.get("output_tokens"):
        raise RepoError("CODEX_USAGE_MISSING")
    try:
        code = json.loads(messages[0])["content"]
    except (ValueError, KeyError, TypeError):
        raise RepoError("CODEX_INVALID_CONTENT") from None
    if not isinstance(code, str) or not code.strip() or len(code) > 4096:
        raise RepoError("CODEX_INVALID_CONTENT")
    return code, usage


class SmokeProvider:
    """One real generation, then a deterministic request for independent grading."""
    model = "codex-cli-default"
    billing = "chatgpt_plan"

    def __init__(self, folder):
        self.folder = folder
        self.generated = False

    async def complete(self, system, messages, tools, on_delta=None):
        if self.generated:
            return Assistant(text="Request independent verification.")
        self.generated = True
        code, usage = await asyncio.to_thread(generate, self.folder)
        return Assistant(tool_calls=[ToolCall(id="create-main", name="create",
                         arguments={"path": "main.py", "content": code})],
                         usage=usage, stop_reason="tool_calls")


async def run(image):
    contract = Contract.model_validate_json(
        (Path(__file__).resolve().parents[1] / "examples/answer.contract.json").read_bytes())
    with tempfile.TemporaryDirectory(prefix="repoharness-smoke-") as tmp:
        root = Path(tmp).resolve()
        (root / "cli").mkdir()
        (root / "task").mkdir()
        app = RepoHarness(root / "state", SmokeProvider(root / "cli"), "docker", image,
                          memory_profile=default_memory_profile(), context_compaction=DEFAULT_COMPACTION,
                          live_compact_profile=default_compact_profile())
        try:
            task = app.new_task(GOAL, root / "task", contract, Budget(model_calls=2, wall_seconds=180),
                                authorize_write=True)
            report = await app.execute(task["id"])
            delivery = report.get("delivery") or {}
            print(json.dumps({"state": report["state"], "reason": report["reason"],
                              "memory": app.memory.profile.implementation_revision,
                              "compaction": report["manifest"]["context_compaction"]["mode"],
                              "usage": report["usage"], "delivery": delivery.get("outcome"),
                              "checks": len(delivery.get("evidence_ids", []))}))
            return 0 if report["state"] == "SUCCEEDED" and delivery.get("outcome") == "VERIFIED" else 1
        finally:
            app.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--use-subscription", action="store_true", required=True)
    parser.add_argument("--image", required=True, help="Local Docker image pinned by digest")
    args = parser.parse_args()
    try:
        raise SystemExit(asyncio.run(run(args.image)))
    except (RepoError, OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError) as exc:
        raise SystemExit(getattr(exc, "code", type(exc).__name__)) from None
