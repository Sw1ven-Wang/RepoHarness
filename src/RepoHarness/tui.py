"""Scrollback-based interactive terminal for the existing CLI operations."""
import argparse
import asyncio
import contextlib
import json
import os
import shutil
import sys
import time

from .terminal_ui import APPROVAL_MODES, COMMANDS, EFFORTS, Composer, welcome
from .storage import Store
from .util import RepoError


QUIET_TOOLS = {'read', 'search', 'glob', 'artifact.read', 'memory.read', 'memory.search',
               'history.search', 'history.expand', 'skill.search'}

HELP = '\n'.join(f'  {cmd:<12}{description}' for cmd, description in COMMANDS.items())


def safe_text(value):
    return ''.join(ch for ch in str(value) if ch.isprintable() or ch in '\n\t')


class Terminal:
    def __init__(self, args):
        self.args = args
        self.defaults = {key: getattr(args, key) for key in
                         ('model', 'reasoning_effort', 'allow_write', 'allow_process')}
        self.history_page = 0
        self.current = None
        self.waiting = False
        self.model = None
        self.pending_key = None
        self.file_approval = False
        self.cursors = {}
        self.session_ids = []
        self.session_choices = []
        self.session_models = {}
        self.folded = set()
        self.view_only = False
        self.streaming = False
        self.interactive = sys.stdin.isatty() and sys.stdout.isatty() and os.getenv('TERM') != 'dumb'
        self.busy = False
        self.color = sys.stdout.isatty() and 'NO_COLOR' not in os.environ and os.getenv('TERM') != 'dumb'

    def accent(self, text):
        return f'\033[38;5;173;1m{text}\033[0m' if self.color else text

    def clear_busy(self):
        if self.busy:
            print('\r\033[2K', end='', flush=True)
            self.busy = False

    def delta(self, text):
        self.clear_busy()
        if not self.streaming:
            print(self.accent('●'), end=' ')
        print(safe_text(text), end='', flush=True)
        self.streaming = True

    def end_stream(self):
        if self.streaming:
            print()
            self.streaming = False

    async def execute(self, app, run_id):
        self.pending_key = None
        self.current = run_id
        self.view_only = False
        self.session_models[run_id] = self.model
        start = time.monotonic()
        if not self.interactive:
            print('✻ 处理中…', flush=True)
        self.waiting = False
        cursor = self.cursors.get(run_id, 0)

        quiet_count = 0

        def finish_group():
            nonlocal quiet_count
            if quiet_count > 1:
                self.clear_busy()
                self.end_stream()
                print(f'  ▸ 另有 {quiet_count - 1} 次读取或检索已折叠 · /history expand 查看')
            quiet_count = 0

        def show_events():
            nonlocal cursor, quiet_count
            while rows := app.store.events(run_id, after=cursor, limit=100):
                for row in rows:
                    if row['type'] == 'tool.operation_finished':
                        data = row['data']
                        tool = data['tool_name']
                        result = data.get('result') or {}
                        if tool in QUIET_TOOLS and not result.get('is_error'):
                            quiet_count += 1
                            if quiet_count > 1:
                                continue
                        else:
                            finish_group()
                        self.clear_busy()
                        self.end_stream()
                        label = safe_text(tool)
                        if result.get('is_error'):
                            label += ' · 失败：' + safe_text(str(result.get('code') or '工具执行失败'))
                        print('  ⎿  ' + label, flush=True)
                    elif row['type'] == 'model.completed':
                        self.end_stream()
                cursor = rows[-1]['sequence']
                self.cursors[run_id] = cursor
                if len(rows) < 100:
                    break

        task = asyncio.create_task(app.execute(run_id, expose_control=True))
        try:
            while not task.done():
                await asyncio.wait({task}, timeout=0.25)
                show_events()
                if self.interactive and not self.streaming and not task.done():
                    elapsed = time.monotonic() - start
                    frame = '✶✳✻✽'[int(elapsed * 4) % 4]
                    print(f'\r{self.accent(frame)} 处理中… {int(elapsed)}s', end='', flush=True)
                    self.busy = True
            return await task
        finally:
            self.clear_busy()
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
            self.end_stream()
            finish_group()

    def show_approval(self, store, result):
        self.pending_key = None
        if result['state'] != 'WAITING_APPROVAL':
            return
        with contextlib.closing(store.connect()) as conn:
            row = conn.execute(
                "SELECT op_key,request FROM operations WHERE run_id=? AND state='WAITING_APPROVAL' ORDER BY rowid LIMIT 1",
                (result['run_id'],),
            ).fetchone()
        if row is None:
            print('待审批状态已变化。输入 /resume 刷新。')
            return
        request = json.loads(row['request'])
        self.pending_key = row['op_key']
        tool = safe_text(request['tool_name'])
        self.file_approval = tool in {'create','edit'}
        arguments = request['arguments']
        print(self.accent('╭─ 需要批准') + '  ' + tool)
        for name, value in arguments.items():
            if name == 'content' and isinstance(value, str):
                for number, line in enumerate(value.split('\n'), start=1):
                    print(f'│ {number:>4}  ' + safe_text(line))
            else:
                print('│ ' + safe_text(name) + '  ' +
                      safe_text(json.dumps(value, ensure_ascii=False)))
        if self.file_approval:
            print('│ /allow-file 本次任务允许创建或编辑此路径')
        print(self.accent('╰─') + ' 输入 /approve 批准这一次操作，或 /deny 拒绝。')

    def report(self, item):
        print(self.accent(safe_text(item['state'])), safe_text(item['run_id']))
        if item.get('reason'):
            print('原因 ·', safe_text(item['reason']))
        if context := item.get('context'):
            mode = context['compaction']
            compact = '关闭' if mode == 'legacy' else mode
            print(f"Memory {context['memory_revision'] or '版本未知'} · {context['retrieval_mode'] or '尚未检索'} · "
                  f"上次请求引用 {context['last_request_memory_hits']} 条记忆 · Live Compact {compact}")
            if context.get('epoch_generation') is not None:
                saved = context.get('history_tokens_saved_estimate') or 0
                print(f"压缩版本 {context['epoch_generation']} · 上次请求估算节省 {saved:,} 个历史 Token")
            cost = item.get('memory_cost', {})
            if 'total_token_budget' in cost and 'charged_tokens' in cost:
                total = cost['total_token_budget']
                limit = f"{total:,}" if total is not None else '不限'
                note = '' if cost.get('usage_complete') else '（含未确认用量的预留）'
                print(f"任务 Token 预算 · 已计入 {cost['charged_tokens']:,} / {limit}{note}")
        usage = item['usage']
        if usage.get('usage_complete') is False:
            def token_label(key):
                return '未报告' if key in usage.get('unreported', ()) else f"{usage[key]:,}"
            print(f"Token（部分上报）· 输入 {token_label('input_tokens')}  输出 {token_label('output_tokens')}")
        elif usage['usage_available']:
            print(f"Token · 输入 {usage['input_tokens']:,}  输出 {usage['output_tokens']:,}")
        print('工作区 ·', safe_text(item['workspace']))

    async def interact(self, dispatch):
        welcome(self.args, shutil.get_terminal_size().columns, self.accent)
        composer = Composer(self.color) if self.interactive else None
        while True:
            try:
                if composer:
                    line = await composer.read(('file' if self.file_approval else True) if self.pending_key else False, self.status_line(), self.session_choices)
                    if line:
                        print(self.accent('❯') + ' ' + safe_text(line))
                else:
                    line = input('❯ ').strip()
            except EOFError:
                return 0
            if not line:
                continue
            try:
                if line == '/quit':
                    return 0
                await self.submit(line, dispatch)
            except (RepoError, ValueError, OSError) as exc:
                self.end_stream()
                print('错误 ·', safe_text(exc))

    def status_line(self):
        parts = [safe_text(self.args.model or self.args.provider),
                 '思考 ' + (self.args.reasoning_effort or 'default'),
                 '允许写入' if self.args.allow_write else '写入需审批',
                 '允许进程' if self.args.allow_process else '进程需审批']
        if self.args.web_search or self.args.search_provider:
            parts.append(f"联网搜索已开启（{self.args.search_provider or 'openai'}）")
        if self.current:
            parts.insert(0, '会话 ' + self.current[-8:])
        return ' · '.join(parts)

    async def settings(self, command, params, dispatch):
        if command == '/models':
            if params:
                print('用法 · /models')
                return
            args = argparse.Namespace(**vars(self.args))
            args.command = 'models'
            def catalog(value):
                rows = value.get('data', []) if isinstance(value, dict) else value
                for row in rows:
                    print(safe_text(row.get('id') or row.get('slug', '')))
            try:
                await dispatch(args, output=catalog)
            except Exception as exc:
                print('模型列表读取失败 ·', safe_text(type(exc).__name__))
            return

        if command == '/permissions':
            if len(params) != 1 or params[0] not in APPROVAL_MODES:
                print(self.status_line())
                flags = self.defaults['allow_write'], self.defaults['allow_process']
                mode = next(name for name, value in APPROVAL_MODES.items() if value == flags)
                print('新会话默认权限 ·', mode)
                print('/permissions ask（逐次审批） · write（写入） · process（进程） · auto（写入和进程）')
                return
            if self.current and self.view_only:
                print('只读会话无法更改权限。')
                return
            write, process = APPROVAL_MODES[params[0]]
            if self.current:
                args = argparse.Namespace(**vars(self.args))
                args.command, args.run_id = 'permissions', self.current
                args.allow_write, args.allow_process = write, process
                await dispatch(args)
            self.defaults.update(allow_write=write, allow_process=process)
            self.args.allow_write, self.args.allow_process = write, process
            print('权限用于当前会话和随后新建的会话。')
            print(self.status_line())
            if self.pending_key:
                print('已显示的请求仍等你 /approve 或 /deny；新设置用于后续调用。')
            return

        if not params:
            print(self.status_line())
            print('/model 模型ID（/models 查看列表）' if command == '/model'
                  else '/effort default | ' + ' | '.join(EFFORTS))
            return
        if len(params) != 1:
            print('请输入一个设置值。')
            return
        if self.current:
            print('当前 Run 已固定模型配置。先 /new，然后选择模型和思考强度。')
            return
        value = params[0]
        if command == '/model':
            if self.args.provider == 'scripted':
                print('scripted 使用离线脚本。请用模型 Provider 启动后选择模型。')
                return
            self.args.model = self.defaults['model'] = value
        else:
            if value not in ('default', *EFFORTS):
                print('可用强度 · default | ' + ' | '.join(EFFORTS))
                return
            if value != 'default' and self.args.provider not in {'openai','deepseek','chatgpt-plan'}:
                print('当前 Provider 适配器不支持思考强度参数。')
                return
            self.args.reasoning_effort = self.defaults['reasoning_effort'] = None if value == 'default' else value
        print(self.status_line())

    def render_history(self, store):
        if self.interactive:
            print('\033[2J\033[H', end='')
        print(self.accent('会话') + ' · ' + safe_text(self.current))
        folded = self.current in self.folded
        with contextlib.closing(store.connect()) as conn:
            turns = [row[0] for row in conn.execute("""
                SELECT id FROM messages WHERE run_id=? AND json_extract(data,'$.role')='user'
                ORDER BY id DESC
            """, (self.current,))]
            size = 1 if folded else 5
            self.history_page = min(self.history_page, max(0, (len(turns) - 1) // size))
            offset = self.history_page * size
            start = turns[min(len(turns) - 1, offset + size - 1)] if turns else 0
            stop = turns[offset - 1] if offset else 2**63 - 1
            if folded and len(turns) > 1:
                print(f'▸ 已折叠 {len(turns) - 1} 轮历史 · /history 展开')
            hidden_calls = 0
            for row in conn.execute("""
                SELECT m.id,json_extract(m.data,'$.role') role,
                       CASE WHEN json_extract(m.data,'$.role') IN ('user','assistant')
                            THEN json_extract(m.data,'$.content') END content,
                       json_extract(o.request,'$.tool_name') tool
                FROM messages m LEFT JOIN operations o ON o.id=m.operation_id AND o.run_id=m.run_id
                WHERE m.run_id=? AND m.id>=? AND m.id<? ORDER BY m.id
            """, (self.current, start, stop)):
                if row['content']:
                    print(('❯ ' if row['role'] == 'user' else '● ') + safe_text(row['content']))
                if row['role'] == 'tool':
                    if folded:
                        hidden_calls += 1
                    else:
                        print(f"  ⎿  {safe_text(row['tool'] or '工具')} · /tool {row['id']}")
        if hidden_calls:
            print(f'▸ 已折叠 {hidden_calls} 次工具调用 · /history 展开')
        if not folded and len(turns) > size:
            print(f'历史页 {self.history_page + 1}/{(len(turns) + size - 1) // size} · /history older 或 newer')

    def show_tool(self, params):
        if not self.current or len(params) not in (1, 2) or any(
                not (x.isascii() and x.isdigit() and 0 < len(x) <= 18 and int(x) > 0) for x in params):
            print('用法 · /tool 记录编号 [页码]')
            return
        with contextlib.closing(Store(self.args.state_root).connect()) as conn:
            row = conn.execute("""
                SELECT o.request,o.state,json_extract(m.data,'$.content') result
                FROM messages m LEFT JOIN operations o ON o.id=m.operation_id AND o.run_id=m.run_id
                WHERE m.run_id=? AND m.id=? AND json_extract(m.data,'$.role')='tool'
            """, (self.current, int(params[0]))).fetchone()
        if not row:
            print('当前会话没有这条工具记录。')
            return
        request = json.loads(row['request'] or '{}')
        try:
            result = json.loads(row['result'])
        except (TypeError, ValueError):
            result = row['result']
        print(safe_text(request.get('tool_name', '工具')), '·', safe_text(row['state'] or ''))
        if isinstance(result, dict):
            for field in ('exit_code', 'code', 'stderr'):
                if field in result and result[field] != '':
                    print(field, safe_text(str(result[field])[:240]))
        details = safe_text(json.dumps({'arguments': request.get('arguments'), 'result': result},
                                       indent=2, ensure_ascii=False))
        limit = 2000
        pages = max(1, (len(details) + limit - 1) // limit)
        page = min(int(params[1]) if len(params) == 2 else 1, pages)
        print(details[(page - 1) * limit:page * limit])
        if pages > 1:
            print(f'第 {page}/{pages} 页 · /tool {params[0]} 页码')

    async def session_command(self, command, params, dispatch):
        store = Store(self.args.state_root)
        if command == '/history':
            if not self.current or len(params) > 1 or params and params[0] not in {'fold', 'expand', 'older', 'newer'}:
                print('先选择会话。用法 · /history [fold|expand|older|newer]')
                return
            fold = params == ['fold'] if params else self.current not in self.folded
            if params in (['older'], ['newer']):
                self.history_page = max(0, self.history_page + (1 if params == ['older'] else -1))
            else:
                self.history_page = 0
            if fold:
                self.folded.add(self.current)
            else:
                self.folded.discard(self.current)
            self.render_history(store)
            if self.pending_key:
                self.show_approval(store, {'run_id': self.current, 'state': 'WAITING_APPROVAL'})
            return

        with contextlib.closing(store.connect()) as conn:
            rows = conn.execute("""
                SELECT r.id, r.state, json_extract(r.data,'$.goal') AS title,
                       (SELECT substr(json_extract(m.data,'$.content'),1,64) FROM messages m
                        WHERE m.run_id=r.id AND json_extract(m.data,'$.role') IN ('user','assistant')
                        AND json_extract(m.data,'$.content')!='' ORDER BY m.id DESC LIMIT 1) preview
                FROM runs r
                WHERE json_extract(data,'$.visibility')='DEV'
                  AND (json_extract(data,'$.manifest.conversation_mode')=1
                       OR json_extract(data,'$.manifest.interactive_help')=1)
                ORDER BY (SELECT max(sequence) FROM events WHERE run_id=r.id) DESC, r.rowid DESC
            """).fetchall()
        if not params:
            self.session_ids = [row['id'] for row in rows]
            self.session_choices = [safe_text(' '.join(row['title'].split())[:40]) for row in rows]
            for index, row in enumerate(rows, 1):
                marker = '●' if row['id'] == self.current else ' '
                print(f"{marker} {index}  {safe_text(' '.join(row['title'].split())[:64])} · {row['state']}")
                if row['preview']:
                    print('     ' + safe_text(' '.join(row['preview'].split())))
            print('输入 /sessions 编号 切换' if rows else '暂无会话。输入目标开始。')
            return
        target = params[0]
        if len(params) == 1 and target.isascii() and target.isdigit() and len(target) < 10:
            index = int(target) - 1
            target = self.session_ids[index] if 0 <= index < len(self.session_ids) else ''
        if len(params) != 1 or target not in {row['id'] for row in rows}:
            print('找不到会话。输入 /sessions 查看编号。')
            return
        with contextlib.closing(store.connect()) as conn:
            row = conn.execute('SELECT state,data FROM runs WHERE id=?', (target,)).fetchone()
            cursor = conn.execute('SELECT MAX(sequence) FROM events WHERE run_id=?', (target,)).fetchone()[0]
        data = json.loads(row['data'])
        self.history_page = 0
        self.current, self.waiting, self.pending_key = target, False, None
        self.view_only = True
        self.model = self.session_models.get(target)
        self.cursors[target] = cursor or 0
        self.render_history(store)
        print('状态 ·', row['state'])
        if row['state'] in {'WAITING_USER', 'WAITING_APPROVAL'}:
            args = argparse.Namespace(**vars(self.args))
            config = data['model_config']
            if args.provider != 'scripted':
                args.model = config.get('model')
            args.reasoning_effort = config.get('reasoning_effort')
            args.max_output_tokens = config.get('max_tokens')
            args.temperature = config.get('temperature')
            args.thinking = config.get('thinking')
            if args.provider == 'openai':
                args.openai_api = config.get('wire_protocol', 'chat-completions')
            args.command, args.run_id = 'attach', target
            def selected(result):
                self.waiting = result['state'] == 'WAITING_USER'
                self.view_only = result['state'] not in {'WAITING_USER', 'WAITING_APPROVAL'}
                self.args.model, self.args.reasoning_effort = args.model, args.reasoning_effort
                if result.get('user_question'):
                    print('需要你的意见 ·', safe_text(result['user_question']))
            await dispatch(args, output=selected, terminal=self)
        else:
            print('输入 /new 开始新任务。')

    async def submit(self, line, dispatch):
        args = argparse.Namespace(**vars(self.args))
        def select_report(item):
            self.view_only = False
            self.current = item['run_id']
            self.waiting = item['state'] == 'WAITING_USER'
            if item.get('user_question'):
                print('需要你的意见 ·',safe_text(item['user_question']))
            elif self.waiting:
                print()
            else:
                self.report(item)

        renderer = select_report
        if line == '?':
            print(HELP)
            return
        if not line.startswith('/'):
            if self.view_only:
                print('当前会话仅供查看。输入 /new 开始新任务，或 /resume 恢复。')
                return
            if self.pending_key:
                print('请先输入 /approve 或 /deny，或用 /new 开始新任务。')
                return
            args.command = 'turn' if self.waiting else 'run'
            root = str(getattr(args, 'workspace', '') or '')
            if root and line.lower().startswith(root.lower() + ' '):
                line = '在当前任务副本根目录用相对路径操作，导出由用户完成。' + line[len(root):]
            args.run_id, args.goal = self.current, line
        else:
            command, *params = line.split()
            if command == '/tool':
                self.show_tool(params)
                return
            if command in {'/sessions', '/history'}:
                await self.session_command(command, params, dispatch)
                return
            if command in {'/models','/model','/effort','/permissions'}:
                await self.settings(command, params, dispatch)
                return
            if command == '/new' and not params:
                for key, value in self.defaults.items():
                    setattr(self.args, key, value)
                self.history_page = 0
                self.current, self.model, self.waiting = None, None, False
                self.pending_key = None
                self.view_only = False
                print('新任务 · 输入目标开始。')
                return
            if command == '/help' and not params:
                print(HELP)
                return
            if command == '/runs' and not params:
                args.command = 'list'
                renderer = self.list_runs
            elif command in {'/approve', '/deny', '/allow-file'} and not params:
                if not self.pending_key:
                    print('当前没有已显示的待审批操作。')
                    return
                args.command = 'resolve_approval'
                args.run_id, args.operation_key = self.current, self.pending_key
                args.deny = command == '/deny'
                args.allow_file = command == '/allow-file'
            elif command == '/finish' and not params and self.waiting:
                args.command, args.run_id = 'finish', self.current
            elif command == '/save-new' and len(params) == 1 and self.current and not self.pending_key:
                args.command, args.run_id, args.filename = 'save-new', self.current, params[0]
                renderer = print
            elif command in {'/resume', '/report', '/diff'} and len(params) <= 1:
                args.command = command[1:]
                args.run_id = params[0] if params else self.current
                if not args.run_id:
                    print('请先通过 /runs 查看 ID，或输入新任务。')
                    return
                if command == '/report':
                    renderer = self.report
                if command == '/diff':
                    renderer = self.show_diff
            else:
                print('命令或参数无效。输入 /help 查看用法。')
                return
        await dispatch(args, output=renderer, terminal=self)

    def show_diff(self, patch):
        if not patch:
            print('工作区没有变更。')
            return
        for line in safe_text(patch).splitlines():
            if self.color:
                if line.startswith(('--- a/', '+++ b/', '@@')):
                    line = f'\033[36m{line}\033[0m'
                elif line.startswith(('+', '-')):
                    background = 22 if line.startswith('+') else 52
                    line = f'\033[97;48;5;{background}m{line}\033[K\033[0m'
            print(line)

    @staticmethod
    def list_runs(rows):
        if not rows:
            print('暂无运行记录。')
        for row in rows:
            print(safe_text(row['id']), '·', safe_text(row['state']))
