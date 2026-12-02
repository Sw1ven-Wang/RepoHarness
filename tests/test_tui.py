"""Exercise the terminal entry point against a real local Host."""
import json
import subprocess
import sys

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
    for expected in ('↳ create', '+hello', 'agent › Created', 'agent › Second',
                     'WAITING_USER', 'PARTIAL'):
        assert expected in result.stdout
    store = Store(state)
    turns = [row for row in store.events() if row['type'] == 'conversation.waiting_user']
    assert len(turns) == 2 and turns[0]['run_id'] == turns[1]['run_id']
    assert not (seed / 'hello.txt').exists()
