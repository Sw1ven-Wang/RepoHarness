"""Scrollback-based interactive terminal for the existing CLI operations."""
import argparse
import asyncio
import contextlib
import json
import os
import shutil
import sys

from .util import RepoError


HELP = """输入目标开始任务；在 WAITING_USER 状态下输入后续要求。
/new           切换到新任务
/finish        结束当前对话
/runs          查看运行列表
/report [ID]   查看验收状态和用量
/diff [ID]     查看工作区变更
/resume [ID]   恢复指定运行
/approve       批准当前显示的单次操作并继续
/deny          拒绝当前显示的操作并继续
/help          命令帮助
/quit          退出"""


def safe_text(value):
    return ''.join(ch for ch in str(value) if ch.isprintable() or ch in '\n\t')


class Terminal:
    def __init__(self, args):
        self.args = args
        self.current = None
        self.waiting = False
        self.model = None
        self.pending_key = None
        self.cursors = {}
        self.streaming = False
        self.color = sys.stdout.isatty() and 'NO_COLOR' not in os.environ and os.getenv('TERM') != 'dumb'

    def accent(self, text):
        return f'\033[1;36m{text}\033[0m' if self.color else text

    def delta(self, text):
        if not self.streaming:
            print(self.accent('agent ›'), end=' ')
        print(safe_text(text), end='', flush=True)
        self.streaming = True

    def end_stream(self):
        if self.streaming:
            print()
            self.streaming = False

    async def execute(self, app, run_id):
        self.pending_key = None
        self.current = run_id
        print(self.accent('运行中') + '  ' + safe_text(run_id), flush=True)
        self.waiting = False
        cursor = self.cursors.get(run_id, 0)

        def show_events():
            nonlocal cursor
            while rows := app.store.events(run_id, after=cursor, limit=100):
                for row in rows:
                    if row['type'] == 'tool.operation_finished':
                        self.end_stream()
                        print('  ↳ ' + safe_text(row['data']['tool_name']), flush=True)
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
            return await task
        finally:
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
        print(self.accent('需要批准'), safe_text(request['tool_name']))
        print(safe_text(json.dumps(request['arguments'], ensure_ascii=False, indent=2)))
        print('输入 /approve 批准这一次操作，或 /deny 拒绝。')

    def report(self, item):
        print(self.accent(safe_text(item['state'])), safe_text(item['run_id']))
        if item.get('reason'):
            print('原因 ·', safe_text(item['reason']))
        usage = item['usage']
        if usage['usage_available']:
            print(f"Token · 输入 {usage['input_tokens']:,}  输出 {usage['output_tokens']:,}")
        print('工作区 ·', safe_text(item['workspace']))

    async def interact(self, dispatch):
        print(self.accent('repo-code') + '  /  Agent Harness')
        print(safe_text(self.args.workspace.resolve()))
        print('模型 ·', safe_text(self.args.model or self.args.provider),
              ' 沙箱 ·', self.args.sandbox,
              ' 写入 ·', '开' if self.args.allow_write else '关',
              ' 进程 ·', '开' if self.args.allow_process else '关')
        print('输入任务目标，或输入 /help 查看命令。')
        if sys.stdin.isatty():
            try:
                import readline  # Enable terminal line editing and in-memory history.
            except ImportError:
                pass
        while True:
            print('─' * min(shutil.get_terminal_size().columns, 72))
            try:
                line = input(self.accent('› ')).strip()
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
            self.report(item)

        renderer = select_report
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
            elif command in {'/approve', '/deny'} and not params:
                if not self.pending_key:
                    print('当前没有已显示的待审批操作。')
                    return
                args.command = 'resolve_approval'
                args.run_id, args.operation_key = self.current, self.pending_key
                args.deny = command == '/deny'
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
                    renderer = lambda patch: print(safe_text(patch) or '工作区没有变更。')
            else:
                print('命令或参数无效。输入 /help 查看用法。')
                return
        await dispatch(args, output=renderer, terminal=self)

    @staticmethod
    def list_runs(rows):
        if not rows:
            print('暂无运行记录。')
        for row in rows:
            print(safe_text(row['id']), '·', safe_text(row['state']))
