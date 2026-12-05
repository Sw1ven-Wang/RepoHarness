"""Inline terminal widgets. The transcript stays in the terminal's scrollback."""
from pathlib import Path

from prompt_toolkit.application import Application
from prompt_toolkit.buffer import Buffer
from prompt_toolkit.formatted_text import FormattedText
from prompt_toolkit.history import InMemoryHistory
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.layout import HSplit, Layout, Window
from prompt_toolkit.layout.controls import BufferControl, FormattedTextControl
from prompt_toolkit.output import ColorDepth
from prompt_toolkit.styles import Style
from wcwidth import wcwidth


from .providers import EFFORTS

APPROVAL_MODES = {
    'ask': (False, False), 'write': (True, False),
    'process': (False, True), 'auto': (True, True),
}

COMMANDS = {
    '/model': '查看模型，或 /model ID 切换',
    '/models': '列出当前服务的模型',
    '/effort': '设置思考强度',
    '/permissions': '设置写入和进程的自动审批',
    '/help': '查看快捷键和命令',
    '/new': '开始新任务',
    '/sessions': '列出会话，输入 /sessions 编号 切换',
    '/tool': '查看工具参数、执行结果和退出码',
    '/history': '折叠或展开当前会话的历史',
    '/runs': '列出运行记录',
    '/resume': '恢复运行',
    '/report': '查看验收状态和用量',
    '/diff': '查看工作区变更',
    '/approve': '批准当前操作一次',
    '/allow-file': '本次任务允许写入当前文件',
    '/deny': '拒绝当前操作',
    '/finish': '结束当前对话',
    '/quit': '退出 RepoHarness',
}
STYLE = Style.from_dict({
    'accent': '#d58d71 bold',
    'muted': 'ansibrightblack',
    'selected': '#d58d71 bold',
})


def fit(text, width):
    """Clip and pad by terminal cells, including wide CJK characters."""
    used = 0
    output = []
    for char in text:
        if not char.isprintable():
            char = "�"
        size = max(0, wcwidth(char))
        if used + size > width:
            break
        output.append(char)
        used += size
    return ''.join(output) + ' ' * (width - used)


def welcome(args, columns, accent):
    width = max(16, min(columns - 1, 88))
    inner = width - 4
    path = str(args.workspace.resolve())
    if path.startswith(str(Path.home()) + '/'):
        path = '~' + path[len(str(Path.home())):]
    title = ' RepoHarness v1.5.1 '
    if columns <= len(title) + 4:
        print(accent('RepoHarness'))
        return
    print(accent('╭─' + title + '─' * (width - len(title) - 3) + '╮'))
    model = f'{args.model or args.provider} · {args.sandbox}'
    if width >= 68:
        left = max(28, inner // 2)
        right = inner - left - 3
        rows = [
            ('         ┏━━━┳━━━┓', ''),
            ('        ╱   ╱   ╱┃', '开始工作'),
            (' ╲ ╱   ┏━━━┳━━━┓ ┃   ╲ ╱', '输入目标，或用 /sessions 切换会话'),
            ('  ◉    ┃ ●   ● ┃ ┃    ◉', '/history 折叠历史  ·  /diff 查看改动'),
            ('  ┗━━◉━┫       ┣━╋━◉━━┛', ''),
            ('       ┗━━━━━━━┛╱', ''),
            (model, ''),
            (path, '? 快捷帮助'),
        ]
        for index, (label, hint) in enumerate(rows):
            label = fit(label, left)
            if index < 6:
                label = accent(label)
            print(accent('│') + ' ' + label + accent(' │ ') + fit(hint, right) + ' ' + accent('│'))
    else:
        for label in (model, path):
            print(accent('│') + ' ' + fit(label, inner) + ' ' + accent('│'))
    print(accent('╰' + '─' * (width - 2) + '╯'))


class Composer:
    def __init__(self, color):
        self.history = InMemoryHistory()
        self.color = color

    async def read(self, pending, permissions, sessions=()):
        keys = KeyBindings()
        buffer = Buffer(history=self.history, multiline=True)
        selected = 0
        navigated = False

        def options():
            if pending and not buffer.text:
                items=[('/approve', '允许这一次'), ('/deny', '拒绝')]
                if pending == 'file':
                    items.append(('/allow-file','本次任务允许写入此文件'))
                return items
            command, space, prefix = buffer.text.partition(' ')
            if space and command == '/sessions':
                return [(f'/sessions {i}', title) for i, title in enumerate(sessions, 1)
                        if str(i).startswith(prefix)][:8]
            if space and command == '/history':
                return [(f'/history {value}', label) for value, label in [('fold','折叠'), ('expand','展开'), ('older','更早'), ('newer','更新')]
                        if value.startswith(prefix)]
            if space and command in {'/effort','/permissions'}:
                choices = ('default', *EFFORTS) if command == '/effort' else APPROVAL_MODES
                return [(f'{command} {value}', '') for value in choices if value.startswith(prefix)]
            if buffer.text.startswith('/') and not any(c.isspace() for c in buffer.text):
                return [(cmd, desc) for cmd, desc in COMMANDS.items() if cmd.startswith(buffer.text)]
            return []

        def reset(_):
            nonlocal selected, navigated
            selected, navigated = 0, False

        buffer.on_text_changed += reset

        @keys.add('up')
        @keys.add('down')
        def move(event):
            nonlocal selected, navigated
            direction = -1 if event.key_sequence[0].key == 'up' else 1
            items = options()
            if items:
                selected = (selected + direction) % len(items)
                navigated = True
            elif direction == -1:
                buffer.auto_up()
            else:
                buffer.auto_down()

        @keys.add('tab')
        def complete(event):
            items = options()
            if items:
                buffer.text = items[selected][0]
                buffer.cursor_position = len(buffer.text)

        @keys.add('enter')
        def submit(event):
            items = options()
            if items and (navigated or (pending and not buffer.text)):
                text = items[selected][0]
            else:
                text = buffer.text.strip()
            if text and not text.startswith('/'):
                buffer.append_to_history()
            event.app.exit(result=text)

        @keys.add('escape', 'enter')
        @keys.add('c-j')
        def newline(event):
            buffer.insert_text('\n')

        @keys.add('c-c')
        def clear(event):
            event.app.exit(result='')

        @keys.add('c-d')
        def exit_or_delete(event):
            if buffer.text:
                buffer.delete()
            else:
                event.app.exit(result='/quit')

        def menu():
            items = options()
            rows = []
            for index, (cmd, desc) in enumerate(items):
                mark = '❯' if index == selected else ' '
                style = 'class:selected' if index == selected else ''
                rows.append((style, f' {mark} {cmd:<10} {desc}\n'))
            if rows:
                style, last = rows[-1]
                rows[-1] = (style, last.rstrip('\n'))
            return FormattedText(rows)

        rule = lambda: Window(height=1, char='─', style='class:muted')
        editor = Window(BufferControl(buffer=buffer), wrap_lines=True,
                        get_line_prefix=lambda line, wrap: [('class:accent', '❯ ' if line == 0 and not wrap else '  ')])
        hint = '↑↓ 选择 · Enter 确认' if pending else f'{permissions}  ·  / 命令  ·  Alt+Enter 换行'
        layout = Layout(HSplit([
            rule(), editor, rule(),
            Window(FormattedTextControl(menu), height=lambda: len(options()), dont_extend_height=True),
            Window(FormattedTextControl('  ' + hint), height=1, style='class:muted'),
        ]), focused_element=editor)
        app = Application(layout=layout, key_bindings=keys, style=STYLE, full_screen=False,
                          color_depth=None if self.color else ColorDepth.DEPTH_1_BIT,
                          erase_when_done=True)
        return await app.run_async()
