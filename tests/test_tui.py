"""Exercise the terminal entry point against a real local Host."""
import json
import subprocess
import sys

import pytest

from repo_code.storage import Store


def test_interactive_turns_and_diff(tmp_path):
    seed = tmp_path / 'seed'
    seed.mkdir()
    script = tmp_path / 'script.json'
    script.write_text(json.dumps([
        {'tool_calls': [{'id': 'create', 'name': 'create',
                         'arguments': {'path': 'hello.txt', 'content': 'hello\n'}}]},
        {'text': 'Created the file.'}, {'text': 'Second response.'},
    ]))
    state = tmp_path / 'state'
    result = subprocess.run([
        sys.executable, '-m', 'repo_code', '--sandbox', 'local',
        '--state-root', str(state), '--script', str(script), 'tui',
        '--workspace', str(seed), '--allow-write',
    ], input='/runs\nCreate file\n/diff\nExplain\n/report\n/finish\n/quit\n',
       capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    for expected in ('⎿  create', '+hello', '● Created', '● Second',
                     'WAITING_USER', 'PARTIAL'):
        assert expected in result.stdout
    store = Store(state)
    turns = [row for row in store.events() if row['type'] == 'conversation.waiting_user']
    assert len(turns) == 2 and turns[0]['run_id'] == turns[1]['run_id']
    assert not (seed / 'hello.txt').exists()

@pytest.mark.parametrize('decision,creates_file', [('/approve', True), ('/deny', False)])
def test_inline_approval(tmp_path, decision, creates_file):
    seed = tmp_path / 'seed'
    seed.mkdir()
    script = tmp_path / 'script.json'
    script.write_text(json.dumps([
        {'tool_calls': [{'id': 'write', 'name': 'create',
                         'arguments': {'path': 'calc.py', 'content': 'print(42)'}}]},
        {'text': 'Finished turn.'},
    ]))
    state = tmp_path / 'state'
    result = subprocess.run([
        sys.executable, '-m', 'repo_code', '--sandbox', 'local',
        '--state-root', str(state), '--script', str(script), 'tui', '--workspace', str(seed),
    ], input=f'Create calculator\n{decision}\n/quit\n', capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    preview, execution = result.stdout.split('输入 /approve 批准这一次操作，或 /deny 拒绝。')
    assert '需要批准  create' in preview and 'path  "calc.py"' in preview
    assert '● Finished turn.' in execution
    assert bool(list((state / 'workspaces').glob('*/calc.py'))) == creates_file


@pytest.mark.asyncio
@pytest.mark.parametrize('keys,pending,expected', [
    ('/di\t\r', False, '/diff'),
    ('first\x1b\rsecond\r', False, 'first\nsecond'),
    ('\x1b[B\r', True, '/deny'),
    ('\r', True, '/approve'),
    ('\x04', False, '/quit'),
])
async def test_composer_keys(keys, pending, expected):
    import asyncio
    from prompt_toolkit.application import create_app_session
    from prompt_toolkit.input import create_pipe_input
    from prompt_toolkit.output import DummyOutput
    from repo_code.terminal_ui import Composer

    with create_pipe_input() as source, create_app_session(input=source, output=DummyOutput()):
        source.send_text(keys)
        assert await asyncio.wait_for(Composer(False).read(pending, '只读'), 3) == expected
