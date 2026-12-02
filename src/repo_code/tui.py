"""Scrollback-based interactive terminal for the existing CLI operations."""
import argparse
import asyncio
import contextlib
import json
import os
import shutil
import sys
import time

from .terminal_ui import COMMANDS, Composer, welcome
from .util import RepoError


HELP = '\n'.join(f'  {cmd:<12}{description}' for cmd, description in COMMANDS.items())


def safe_text(value):
    return ''.join(ch for ch in str(value) if ch.isprintable() or ch in '\n\t')


class Terminal:
    def __init__(self, args):
        self.args = args
        self.current = None
        self.waiting = False
        self.model = None
        self.pending_key = None
        self.file_approval = False
        self.cursors = {}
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
        start = time.monotonic()
        if not self.interactive:
            print('✻ 处理中…', flush=True)
        self.waiting = False
        cursor = self.cursors.get(run_id, 0)

        def show_events():
            nonlocal cursor
            while rows := app.store.events(run_id, after=cursor, limit=100):
                for row in rows:
                    if row['type'] == 'tool.operation_finished':
                        self.clear_busy()
                        self.end_stream()
                        print('  ⎿  ' + safe_text(row['data']['tool_name']), flush=True)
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

    def show_approval(self, app, result):
        self.pending_key = None
        if result['state'] != 'WAITING_APPROVAL':
            return
        with contextlib.closing(app.store.connect()) as conn:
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
        usage = item['usage']
        if usage['usage_available']:
            print(f"Token · 输入 {usage['input_tokens']:,}  输出 {usage['output_tokens']:,}")
        print('工作区 ·', safe_text(item['workspace']))

    async def interact(self, dispatch):
        welcome(self.args, shutil.get_terminal_size().columns, self.accent)
        composer = Composer(self.color) if self.interactive else None
        permissions = '  ·  '.join([
            '允许写入' if self.args.allow_write else '写入需审批',
            '允许进程' if self.args.allow_process else '进程需审批',
        ])
        if self.args.web_search or self.args.search_provider:
            permissions += f"  ·  联网搜索已开启（{self.args.search_provider or 'openai'}）"
        while True:
            try:
                if composer:
                    line = await composer.read(('file' if self.file_approval else True) if self.pending_key else False, permissions)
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

    async def submit(self, line, dispatch):
        args = argparse.Namespace(**vars(self.args))
        def select_report(item):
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
            if self.pending_key:
                print('请先输入 /approve 或 /deny，或用 /new 开始新任务。')
                return
            args.command = 'turn' if self.waiting else 'run'
            args.run_id, args.goal = self.current, line
        else:
            command, *params = line.split()
            if command == '/new' and not params:
                self.current, self.model, self.waiting = None, None, False
                self.pending_key = None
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
            if self.color and line.startswith(('+', '-', '@@')):
                shade = '32' if line.startswith('+') else '31' if line.startswith('-') else '36'
                print(f'\033[{shade}m{line}\033[0m')
            else:
                print(line)

    @staticmethod
    def list_runs(rows):
        if not rows:
            print('暂无运行记录。')
        for row in rows:
            print(safe_text(row['id']), '·', safe_text(row['state']))
