"""Exercise the terminal entry point against a real local Host."""
import json
import subprocess
import sys

import pytest

from RepoHarness.storage import Store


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
        sys.executable, '-m', 'RepoHarness', '--sandbox', 'local',
        '--state-root', str(state), '--script', str(script), 'tui',
        '--workspace', str(seed), '--allow-write',
    ], input='/runs\nCreate file\n/diff\nExplain\n/report\n/finish\n/quit\n',
       capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    for expected in ('⎿  create', '+hello', '● Created', '● Second',
                     'WAITING_USER', 'PARTIAL', 'Memory 2.1', 'live-experimental-v2', '任务 Token 预算', '500,000'):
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
        sys.executable, '-m', 'RepoHarness', '--sandbox', 'local',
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
    from RepoHarness.terminal_ui import Composer

    with create_pipe_input() as source, create_app_session(input=source, output=DummyOutput()):
        source.send_text(keys)
        assert await asyncio.wait_for(Composer(False).read(pending, '只读'), 3) == expected


def test_retry_asks_operator_and_resumes_same_task(tmp_path):
    workspace = tmp_path / 'workspace'
    workspace.mkdir()
    (workspace / 'notes.txt').write_text('existing')
    def call(uid, tool, **arguments):
        return {'tool_calls': [{'id': uid, 'name': tool, 'arguments': arguments}]}

    script = tmp_path / 'script.json'
    script.write_text(json.dumps([
        call('read', 'read', path='notes.txt'),
        call('miss', 'edit', path='notes.txt', old_text='missing', new_text='updated'),
        call('retry', 'edit', path='notes.txt', old_text='missing', new_text='updated'),
        call('correct', 'edit', path='notes.txt', old_text='existing', new_text='updated'),
        call('read-again', 'read', path='notes.txt'),
        call('again', 'edit', path='notes.txt', old_text='updated', new_text='final'),
        call('other', 'create', path='other.txt', content='needs approval'),
        {'text': 'Finished.'},
    ]))
    state = tmp_path / 'state'
    result = subprocess.run([
        sys.executable, '-m', 'RepoHarness', '--sandbox', 'local', '--state-root', str(state),
        '--script', str(script), 'tui', '--workspace', str(workspace),
    ], input='Update notes\n/approve\nReplace existing with updated.\n/allow-file\n/deny\n/quit\n',
       capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    assert result.stdout.count('需要批准  edit') == 2, result.stdout
    assert '需要你的意见 · edit notes.txt' in result.stdout and '需要批准  create' in result.stdout
    copy, = (state / 'workspaces').iterdir()
    assert (copy / 'notes.txt').read_text() == 'final'
    assert not (copy / 'other.txt').exists()


def test_model_question_preserves_contract(tmp_path):
    workspace = tmp_path / 'workspace'
    workspace.mkdir()
    script = tmp_path / 'script.json'
    script.write_text(json.dumps([{'text': 'ASK_USER: Which interface?'},
                                 {'text': 'ASK_USER: Which name?'}]))
    from pathlib import Path
    contract = Path(__file__).resolve().parents[1] / 'examples/answer.contract.json'
    state = tmp_path / 'state'
    result = subprocess.run([
        sys.executable, '-m', 'RepoHarness', '--sandbox', 'local', '--state-root', str(state),
        '--script', str(script), 'tui', '--workspace', str(workspace), '--contract', str(contract),
    ], input='Implement the contract\nFunction interface.\n/quit\n', capture_output=True,
       text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    assert '需要你的意见 · Which name?' in result.stdout, result.stdout
    store = Store(state)
    questions = [e for e in store.events() if e['type'] == 'user.question_requested']
    assert len(questions) == 2 and questions[0]['run_id'] == questions[1]['run_id']
    assert any(m.get('content') == 'Function interface.' for m in store.messages(questions[0]['run_id']))


def test_repeated_process_failure_asks_before_next_attempt(tmp_path):
    from RepoHarness.cli import dispatch, parser
    import asyncio

    workspace = tmp_path / 'workspace'
    workspace.mkdir()
    state = tmp_path / 'state'
    script = tmp_path / 'script.json'
    script.write_text(json.dumps([
        {'tool_calls': [{'id': str(i), 'name': 'process.run',
                         'arguments': {'argv': ['python', '-c', f'raise SystemExit({i})']}}]}
        for i in (1, 2)
    ]))
    args = parser().parse_args(['--sandbox', 'local', '--state-root', str(state),
                                '--script', str(script), 'tui', '--workspace', str(workspace),
                                '--allow-process'])
    from RepoHarness.tui import Terminal
    terminal = Terminal(args)
    asyncio.run(terminal.submit('Run verification', dispatch))
    assert terminal.waiting and not terminal.pending_key
    store = Store(state)
    question, = [e for e in store.events() if e['type'] == 'user.question_requested']
    assert 'process.run' in question['data']['question']
    assert len([e for e in store.events() if e['type'] == 'model.completed']) == 2


@pytest.mark.asyncio
async def test_model_effort_and_permission_settings(tmp_path):
    from RepoHarness.cli import dispatch, parser
    from RepoHarness.tui import Terminal

    args = parser().parse_args(['--provider', 'openai', '--model', 'initial',
                                '--state-root', str(tmp_path / 'state'), '--sandbox', 'local', 'tui'])
    term = Terminal(args)
    await term.submit('/model chosen', dispatch)
    await term.submit('/effort high', dispatch)
    assert (args.model, args.reasoning_effort) == ('chosen', 'high')
    await term.submit('/effort default', dispatch)
    assert args.reasoning_effort is None
    await term.submit('/permissions auto', dispatch)
    assert args.allow_write and args.allow_process

    args.provider = 'scripted'
    src = tmp_path / 'source'
    src.mkdir()
    args.workspace = src
    args.script = tmp_path / 'script.json'
    args.script.write_text(json.dumps([{'text': 'Ready.'}]))
    await term.submit('Start', dispatch)
    await term.submit('/permissions ask', dispatch)
    assert not args.allow_write and not args.allow_process
    with Store(args.state_root).connect() as conn:
        data = json.loads(conn.execute('select data from runs where id=?', (term.current,)).fetchone()[0])
    assert not data['authorization']['workspace_write'] and not data['authorization']['process']
    await term.submit('/permissions write', dispatch)
    assert args.allow_write and not args.allow_process


@pytest.mark.asyncio
async def test_switch_session_fold_and_continue(tmp_path, capsys):
    from RepoHarness.cli import dispatch, parser
    from RepoHarness.tui import Terminal

    workspace = tmp_path / 'project'
    workspace.mkdir()
    script = tmp_path / 'answers.json'
    script.write_text(json.dumps([{'text': 'First answer'}, {'text': 'Second answer'},
                                  {'text': 'Third answer'}]))
    args = parser().parse_args(['--sandbox', 'local', '--state-root', str(tmp_path / 'state'),
                                '--script', str(script), 'tui', '--workspace', str(workspace)])
    term = Terminal(args)
    await term.submit('Original request', dispatch)
    first = term.current
    await term.submit('Follow up', dispatch)
    await term.submit('/new', dispatch)
    await term.submit('Separate project', dispatch)
    second = term.current
    await term.submit('/sessions', dispatch)
    assert term.session_ids == [second, first]
    await term.submit('/sessions 2', dispatch)
    assert term.current == first and term.waiting
    capsys.readouterr()
    await term.submit('/history fold', dispatch)
    folded = capsys.readouterr().out
    assert '已折叠 1 轮' in folded and 'Follow up' in folded and 'Original request' not in folded
    await term.submit('/history expand', dispatch)
    assert 'Original request' in capsys.readouterr().out
    await term.submit('Third request', dispatch)
    store = Store(args.state_root)
    assert any(m.get('content') == 'Third answer' for m in store.messages(first))
    assert all(m.get('content') != 'Third request' for m in store.messages(second))
    reopened = Terminal(args)
    await reopened.submit('/sessions ' + first, dispatch)
    assert reopened.current == first and reopened.waiting


@pytest.mark.asyncio
async def test_reopen_legacy_with_live_defaults_and_approve(tmp_path):
    from RepoHarness.cli import dispatch, parser
    from RepoHarness.tui import Terminal
    from RepoHarness.util import RepoError

    project = tmp_path / 'project'
    project.mkdir()
    script = tmp_path / 'script'
    script.write_text(json.dumps([{'tool_calls': [{'id': 'create', 'name': 'create',
                                   'arguments': {'path': 'note', 'content': 'ok'}}]}]))
    common = ['--script', str(script), '--state-root', str(tmp_path / 'state'), '--sandbox', 'local']
    old = Terminal(parser().parse_args(common + ['--memory-v1', 'tui', '--workspace', str(project)]))
    await old.submit('Create note', dispatch)
    rid = old.current
    script.write_text(json.dumps([{'text': 'Created'}, {'text': 'Continued'}, {'text': 'New run'}]))
    term = Terminal(parser().parse_args(common + ['--context-compaction', 'live-additive',
                            'tui', '--workspace', str(project), '--allow-write', '--allow-process']))
    await term.submit('/sessions ' + rid, dispatch)
    assert term.pending_key and not term.args.allow_write
    store = Store(term.args.state_root)
    term.model.model = 'incompatible'
    with pytest.raises(RepoError) as rejected:
        await term.submit('/approve', dispatch)
    assert rejected.value.code == 'RUN_MODEL_CONFIGURATION_CHANGED'
    with store.connect() as conn:
        assert conn.execute('SELECT state FROM operations WHERE op_key=?', (term.pending_key,)).fetchone()[0] == 'WAITING_APPROVAL'
    del term.model.model
    await term.submit('/approve', dispatch)
    assert term.waiting and (store.root / 'workspaces' / rid / 'note').read_text() == 'ok'
    before = store.messages(rid)
    term.model.model = 'incompatible'
    with pytest.raises(RepoError):
        await term.submit('rejected', dispatch)
    assert store.messages(rid) == before
    with store.connect() as conn:
        assert conn.execute('SELECT state FROM runs WHERE id=?', (rid,)).fetchone()[0] == 'WAITING_USER'
    del term.model.model
    await term.submit('Follow up', dispatch)
    assert term.waiting and term.current == rid
    await term.submit('/new', dispatch)
    assert term.args.allow_write and term.args.allow_process
    await term.submit('New task', dispatch)
    with store.connect() as conn:
        assert json.loads(conn.execute('SELECT data FROM runs WHERE id=?', (term.current,)).fetchone()[0])['manifest']['context_compaction']['mode'] == 'live-additive'


@pytest.mark.asyncio
async def test_recent_sessions_history_pages_and_tool_details(tmp_path, capsys):
    from RepoHarness.cli import dispatch, parser
    from RepoHarness.tui import Terminal

    workspace = tmp_path / 'project'
    workspace.mkdir()
    script = tmp_path / 'script'
    script.write_text(json.dumps([
        {'tool_calls': [{'id': 'check', 'name': 'process.run',
                         'arguments': {'argv': ['python', '-c', 'print(1234)']}}]},
        *[{'text': 'OK'} for _ in range(7)],
    ]))
    term = Terminal(parser().parse_args(['--sandbox', 'local', '--state-root', str(tmp_path / 'state'),
                        '--script', str(script), 'tui', '--allow-process', '--workspace', str(workspace)]))
    await term.submit('Page one', dispatch)
    first = term.current
    for n in range(5):
        await term.submit(f'Follow up {n}', dispatch)
    capsys.readouterr()
    await term.submit('/history expand', dispatch)
    output = capsys.readouterr().out
    assert '历史页 1/2' in output and 'Page one' not in output
    await term.submit('/history older', dispatch)
    output = capsys.readouterr().out
    assert 'Page one' in output and 'process.run · /tool' in output
    import re
    detail = '/tool ' + re.search(r'process.run · /tool (\d+)', output)[1]
    await term.submit(detail, dispatch)
    output = capsys.readouterr().out
    assert 'print(1234)' in output and 'exit_code 0' in output
    await term.submit('/new', dispatch)
    await term.submit('Separate task', dispatch)
    await term.submit(detail, dispatch)
    assert '当前会话没有这条工具记录' in capsys.readouterr().out
    await term.submit('/sessions ' + first, dispatch)
    await term.submit('Latest activity', dispatch)
    await term.submit('/sessions', dispatch)
    assert term.session_ids[0] == first


@pytest.mark.parametrize('color', [True, False])
def test_diff_backgrounds(color, capsys):
    from RepoHarness.cli import parser
    from RepoHarness.tui import Terminal

    terminal = Terminal(parser().parse_args(['tui']))
    terminal.color = color
    patch = '--- a/test\n+++ b/test\n@@ -1,2 +1,2 @@\n context\n-old\n+new\n'
    terminal.show_diff(patch)
    output = capsys.readouterr().out
    if color:
        assert '\033[97;48;5;52m-old\033[K\033[0m\n' in output
        assert '\033[97;48;5;22m+new\033[K\033[0m\n' in output
        assert '\033[36m+++ b/test\033[0m\n' in output
        assert '\n context\n' in output
    else:
        assert output == patch


@pytest.mark.asyncio
async def test_live_log_folds_only_successful_inspections(capsys):
    from types import SimpleNamespace
    from RepoHarness.cli import parser
    from RepoHarness.tui import Terminal

    events = []
    for tool, result in [('read', {}), ('glob', {}), ('search', {}),
                         ('read', {'is_error': True, 'code': 'NOT_FOUND'}), ('edit', {})]:
        events.append({'sequence': len(events) + 1, 'type': 'tool.operation_finished',
                       'data': {'tool_name': tool, 'result': result}})

    async def execute(run_id, expose_control):
        return {'state': 'WAITING_APPROVAL'}

    def page(run_id, after, limit):
        return [row for row in events if row['sequence'] > after][:limit]

    terminal = Terminal(parser().parse_args(['tui']))
    app = SimpleNamespace(execute=execute, store=SimpleNamespace(events=page))
    assert (await terminal.execute(app, 'run'))['state'] == 'WAITING_APPROVAL'
    output = capsys.readouterr().out
    assert '另有 2 次读取或检索已折叠' in output
    assert '⎿  glob' not in output and '⎿  search' not in output
    assert '⎿  read · 失败：NOT_FOUND' in output and '⎿  edit' in output
    assert terminal.cursors['run'] == len(events)
